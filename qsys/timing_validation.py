"""择时策略的时间顺序检验。只读日线，默认保留最后一段，不保存结果或交易。"""
import hashlib
import math
import re

import numpy as np
import pandas as pd

from qsys import data, index_data, signals, timing


def _integer(value, name, lo, hi):
    if isinstance(value, bool) or not str(value).isdecimal() or not lo <= int(value) <= hi:
        raise ValueError(f"{name} 必须为 {lo} 到 {hi} 之间的整数")
    return int(value)


def _ordered(strategy, p):
    if strategy == "dual_ma":
        return 0 < p["fast"] < p["slow"] <= 10000
    if strategy == "signal_score":
        return p["sell_th"] < p["buy_th"]
    return True


def _candidates(strategy, params):
    """先放基准参数。同分时保留基准，邻域仅单变量变动，离散周期至少动一格。"""
    if not isinstance(params, dict):
        raise ValueError("params 必须为对象")
    schema = timing._STRATEGIES[strategy]["params_schema"]
    base = {p["key"]: p["default"] for p in schema}
    if params.keys() - base.keys():
        raise ValueError("未知策略参数")
    base.update(params)
    for key, value in base.items():
        if strategy == "dual_ma":
            base[key] = _integer(value, key, 1, 10000)
        else:
            if isinstance(value, bool) or value is None or not math.isfinite(float(value)):
                raise ValueError(f"{key} 必须为有限数字")
            base[key] = float(value)

    if not _ordered(strategy, base):
        raise ValueError("快线必须小于慢线，卖出阈值必须小于买入阈值")
    out = [base]
    for key, value in base.items():
        step = max(1, math.floor(value * .1 + .5)) if strategy == "dual_ma" else abs(value) * .1
        for sign in (-1, 1):
            x = value + sign * step
            p = {**base, key: x}
            if math.isfinite(x) and _ordered(strategy, p) and p not in out:
                out.append(p)
    return out


def _diagnostics(strategy, candidates):
    """追加两个参数同时变化的组合供热力图使用，不扩大选参范围。"""
    if len(candidates[0]) != 2:
        return candidates
    a, b = candidates[0]
    cases = list(candidates)
    for x in sorted({p[a] for p in candidates}):
        for y in sorted({p[b] for p in candidates}):
            point = {a: x, b: y}
            if _ordered(strategy, point) and point not in cases:
                cases.append(point)
    return cases


def _prices(raw):
    """截止日内按当时已知的因子后复权；开头缺因子时以首次发布为基准。"""
    df = raw.copy()
    for field in ("open", "close", "high", "low"):
        if field not in df or not np.isfinite(df[field]).all() or (df[field] <= 0).any():
            raise ValueError(f"行情字段 {field} 缺失或无效，请检查K线")
    factor = data.effective_backward_factor(df)
    for field in ("open", "close", "high", "low"):
        df[field] = df[field] * factor
    return df


def _directions(df, code, strategy, candidates):
    """收盘后的目标状态。前一交易日收盘决定下一开盘，跨折不重置仓位。"""
    if strategy in ("signal_score", "bbi_main") and (
            "volume" not in df or not np.isfinite(df["volume"]).all()):
        raise ValueError("该策略需要有效的成交量")
    if strategy == "signal_score":
        if "amount" not in df or not np.isfinite(df["amount"]).all():
            raise ValueError("综合信号分需要有效的成交额")
        parts = signals.compute_rule_contributions(df, strict=True)
        score = parts.sum(axis=1)
        choices = [timing._to_signal(score >= p["buy_th"], score <= p["sell_th"])
                   for p in candidates]
    else:
        parts = None
        func = timing._STRATEGIES[strategy]["func"]
        choices = [func(df, p, code) for p in candidates]
    raw = np.array([s.to_numpy(dtype=float) for s in choices])
    if not np.isin(raw, (-1, 0, 1)).all():
        raise ValueError("策略产生了非法信号")
    return raw, parts


def _targets(raw):
    # 信号为零表示维持上一目标；首个有效信号前为空仓。
    return pd.DataFrame(raw.T).replace(0, np.nan).ffill().fillna(-1).to_numpy().T


def _play(df, target, start, stop, cost):
    # 首日按截至昨收已知的目标开仓。此后的调仓和普通择时共用同一成交引擎。
    pending = int(target[start-1]) if start else 0
    return timing._execute(df.iloc[start:stop], target[start:stop], cost, pending=pending)


def _growth_dd(ret):
    nav = np.cumprod(np.r_[1., 1. + np.asarray(ret, dtype=float)])
    return float(nav[-1] - 1.), timing._max_drawdown(nav)


def _stats(frame, play, lo=0, hi=None):
    daily, positions, trades = play
    part = frame.iloc[lo:hi]
    ret, dd = _growth_dd(daily[lo:hi])
    closes = part.close.to_numpy(dtype=float)
    base = frame.close.iloc[lo - 1] if lo else part.open.iloc[0]
    bh, bh_dd = _growth_dd(closes / np.r_[base, closes[:-1]] - 1.)
    start, end = str(part.index[0].date()), str(part.index[-1].date())
    losses = worst = entries = 0
    for t in trades:
        entries += int(start <= t["entry_date"] <= end)
        if t["exit_date"] and start <= t["exit_date"] <= end:
            losses = losses + 1 if t["ret"] < 0 else 0
            worst = max(worst, losses)
    return dict(start=start, end=end, n_days=len(part), total_return=ret, max_dd=dd,
                bh_return=bh, bh_max_dd=bh_dd, dd_reduction=bh_dd-dd, excess_return=ret-bh,
                n_trades=entries, exposure=float(positions[lo:hi].mean()),
                worst_losing_streak=worst)


def _select(df, targets, start, stop, cost):
    """训练期固定目标为扣费累计收益减去最大回撤，不根据测试段更换目标。"""
    def score(i):
        daily, _, _ = _play(df, targets[i], start, stop, cost)
        ret, dd = _growth_dd(daily)
        return ret - dd
    return max(range(len(targets)), key=score)


def _ablation(df, parts, params, start, cost, baseline):
    """固定参数逐条去掉可回放规则，比较同一时间段的净收益和回撤。"""
    labels = {r[0]: r[1] for r in signals.RULE_DEFS}
    rows = []
    for key in parts:
        score = parts.drop(columns=key).sum(axis=1)
        s = timing._to_signal(score >= params["buy_th"], score <= params["sell_th"])
        target = _targets(s.to_numpy()[None, :])[0]
        ret, dd = _growth_dd(_play(df, target, start, len(df), cost)[0])
        rows.append(dict(rule=key, label=labels[key], dd_reduction=dd-baseline["max_dd"],
                         return_contribution=baseline["total_return"]-ret))
    return rows


def validate_timing(code, strategy="dual_ma", params=None, start=None, end=None,
                    cost_bps=15., slippage_bps=10., train_days=504, test_days=126,
                    holdout_days=252, evaluate_holdout=False, expected_snapshot=None):
    """滚动选参、收益与回撤归因、成本压力和可选的最后留出期评估。"""
    code = str(code).strip().upper()
    strategy = str(strategy).strip().lower()
    if not re.fullmatch(r"[0-9]{6}\.(SH|SZ|BJ)", code):
        raise ValueError("标的代码示例 510300.SH")
    if strategy not in timing._STRATEGIES or strategy == "factor":
        raise ValueError("稳健性验证仅支持本地单标的技术策略，不支持因子或事件策略")
    if not isinstance(evaluate_holdout, bool):
        raise ValueError("evaluate_holdout 必须为布尔值")
    train = _integer(train_days, "train_days", 60, 10000)
    test = _integer(test_days, "test_days", 20, 2500)
    reserve = _integer(holdout_days, "holdout_days", 20, 2500)
    cost = timing._side_cost(cost_bps, slippage_bps)
    if cost * 2 >= 1:
        raise ValueError("双倍压力情景下单边成本需小于10000基点")
    candidates = _candidates(strategy, {} if params is None else params)
    raw = data.load_kline(code, adjust="none")
    source = "kline"
    if raw is None:
        raw = index_data.load_index_kline(code)
        source = "index"
    if raw is None or raw.empty:
        raise ValueError(f"{code} 没有本地日线")
    if not isinstance(raw.index, pd.DatetimeIndex) or raw.index.hasnans or not raw.index.is_unique:
        raise ValueError("日线日期必须有效且唯一")
    raw = raw.sort_index()
    if end:
        raw = raw.loc[:pd.Timestamp(str(end))]
    begin = int(raw.index.searchsorted(pd.Timestamp(str(start)))) if start else 0
    last = len(raw) - reserve
    first = begin + train
    if last - first < test:
        raise ValueError(f"区间内至少需要 {train + test + reserve} 根日线，当前 {len(raw)-begin} 根")
    # 保留历史预热。留出期仅使用日期索引划界，价格不进入选参、诊断和滚动验证。
    dev = _prices(raw.iloc[:last])
    # 复核请求固定开发期行情与留出日历。未揭示时不读取留出价格做指纹。
    snapshot = hashlib.sha256(pd.util.hash_pandas_object(dev).values.tobytes()
                              + raw.index[last:].asi8.tobytes()).hexdigest()
    if expected_snapshot is not None and snapshot != expected_snapshot:
        raise ValueError("行情或交易日历已更新，请重新进行稳健性验证")
    cases = _diagnostics(strategy, candidates)
    n = len(candidates)
    sig, parts = _directions(dev, code, strategy, cases)
    targets = _targets(sig)
    path = np.full(last, -1.)
    folds = []
    starts = range(first, last, test)
    for cut in starts:
        # 在训练截止日重新计算全部候选；若后续数据改变历史信号，直接拒绝给出结果。
        past = dev.iloc[:cut]
        known, prev_parts = _directions(past, code, strategy, cases)
        if not np.array_equal(known, sig[:, :cut]) or (
                parts is not None and not prev_parts.equals(parts.iloc[:cut])):
            raise ValueError(f"前缀检查失败，{past.index[-1].date()} 或之前的信号受后续数据影响")
        winner = _select(past, _targets(known[:n]), cut-train, cut, cost)
        stop = min(cut + test, last)
        # cut-1 收盘首次选定参数，cut 开盘执行；下一折无缝接续。
        path[cut-1:stop-1] = targets[winner, cut-1:stop-1]
        folds.append(dict(train_start=str(dev.index[cut-train].date()),
                          train_end=str(dev.index[cut-1].date()),
                          start=str(dev.index[cut].date()), end=str(dev.index[stop-1].date()),
                          params=candidates[winner]))

    period = dev.iloc[first:]
    rolling = _play(dev, path, first, last, cost)
    for i, fold in enumerate(folds):
        fold["stats"] = _stats(period, rolling, i*test, (i+1)*test)
    walk = _stats(period, rolling)
    grid = [dict(params=p, stats=_stats(period, _play(dev, t, first, last, cost)))
            for p, t in zip(cases, targets)]
    sensitivity = grid[:n]
    surface = [dict(params=row["params"], total_return=row["stats"]["total_return"],
                    max_dd=row["stats"]["max_dd"]) for row in grid] if len(grid) > n else []
    baseline = sensitivity[0]["stats"]
    stress = _stats(period, _play(dev, targets[0], first, last, 2*cost))
    ablation = _ablation(dev, parts, candidates[0], first, cost, baseline) if parts is not None else []
    final = candidates[_select(dev, targets[:n], last-train, last, cost)]
    holdout = None
    warnings = []
    if evaluate_holdout:
        full = _prices(raw)
        frozen, _ = _directions(full, code, strategy, [final])
        if not np.array_equal(frozen[0, :last], sig[candidates.index(final)]):
            raise ValueError("留出期改变了开发期信号，拒绝评估")
        holdout = _stats(full.iloc[last:], _play(full, _targets(frozen)[0], last, len(full), cost))
        warnings.append("留出期已经查看，再据此调参将失去独立验证意义。")
    if len(candidates) == 1:
        warnings.append("没有可扰动的有效参数，仅验证固定规则。")
    if walk["n_trades"] < 30:
        warnings.append("滚动样本外开仓不足30次，结果可能由少数交易主导。")
    if walk["dd_reduction"] <= 0:
        warnings.append("滚动策略的最大回撤未优于同期买入持有。")
    elif walk["excess_return"] < 0:
        warnings.append("滚动策略降低了最大回撤，但累计收益落后于买入持有。")
    if walk["total_return"] < baseline["total_return"]:
        warnings.append("滚动选参的累计收益低于原始固定参数。")
    if baseline["total_return"] > 0 and stress["total_return"] <= 0:
        warnings.append("固定参数在双倍成本下由盈转亏或持平。")
    if baseline["total_return"] > 0 and any(r["stats"]["total_return"] <= 0 for r in sensitivity):
        warnings.append("邻近参数使固定策略收益不再为正，注意过拟合。")
    if (raw.attrs.get("missing_backward_factor") or "backward_factor" not in raw
            or not raw["backward_factor"].iloc[:last].notna().any()):
        warnings.append("无复权因子，结果可能未计分红或受除权影响。")
    checked = raw if evaluate_holdout else dev
    if "volume" in checked and not (np.isfinite(checked.volume) & (checked.volume > 0)).all():
        warnings.append("存在无成交日，未成交指令顺延，反向信号可取消。")
    return dict(code=code, source=source, strategy=strategy, params=candidates[0], snapshot=snapshot,
                train_days=train, test_days=test, holdout_days=reserve,
                cost_bps=float(cost_bps), slippage_bps=float(slippage_bps),
                development_end=str(dev.index[-1].date()), holdout_start=str(raw.index[last].date()),
                holdout_end=str(raw.index[-1].date()), checks=dict(prefix_count=len(folds)),
                baseline=baseline, stressed=stress, walk_forward=walk, folds=folds,
                sensitivity=sensitivity, surface=surface, ablation=ablation, selected_params=final,
                holdout=holdout, warnings=warnings)
