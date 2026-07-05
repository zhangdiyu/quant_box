# -*- coding: utf-8 -*-
"""
回测引擎：单因子 RankIC / IC衰减 / 分层组合 / 换手率与成本 分析。

流程（见 ARCHITECTURE.md 第5节）：
    compute_factor 得到因子宽表 F(date x code)，与前向收益 fwd 对齐——
    t 日因子值对应 fwd 的 t 日值，即 t+1..t+horizon 的收益（严禁未来函数），
    逐日截面计算 RankIC、分层组合收益、换手率与成本，输出 JSON 安全的
    结果 dict，save=True 时持久化到 data/backtest_results/{id}.json。

注意：本模块只在函数调用时才触碰 Panel，import 本身不加载任何数据，
panel 未构建时 import 依然安全。
"""

import json
import math
from datetime import datetime

import numpy as np
import pandas as pd

from qsys import data
from qsys import neutralize as qneu
from qsys import universe as quniv
from qsys import index_data
from qsys.factor import compute_factor, load_all_factors

# 回测结果落盘目录
RESULTS_DIR = data.DATA_ROOT / "backtest_results"

# IC 衰减考察的前向窗口
DECAY_HORIZONS = (1, 5, 10, 20)
# 年化交易日数
TRADING_DAYS = 252


# ---------------------------------------------------------------------------
# JSON 安全工具
# ---------------------------------------------------------------------------

def _f(v):
    """标量 -> JSON 安全 float：round(6)；NaN/inf/不可转换 -> None。"""
    if v is None:
        return None
    try:
        v = float(v)
    except (TypeError, ValueError):
        return None
    if math.isnan(v) or math.isinf(v):
        return None
    return round(v, 6)


def _flist(values):
    """序列 -> JSON 安全 float 列表。"""
    return [_f(v) for v in values]


def _dstr(ts):
    """时间 -> "YYYY-MM-DD" 字符串。"""
    return pd.Timestamp(ts).strftime("%Y-%m-%d")


# ---------------------------------------------------------------------------
# 计算子模块
# ---------------------------------------------------------------------------

def _forward_returns(panel, horizon):
    """t 日的前向收益宽表：t+1..t+horizon 的复利收益，shift(-horizon) 对齐到 t。

    horizon=1 时即 panel.returns.shift(-1)；horizon>1 用
    close_adj.pct_change(horizon).shift(-horizon)。
    """
    h = int(horizon)
    if h == 1:
        return panel.returns.shift(-1)
    return panel.close_adj.pct_change(h, fill_method=None).shift(-h)


def _rank_ic(F, R, min_stocks):
    """逐日截面 RankIC（秩相关）序列。返回 (ic Series, 每日有效股票数 Series)。

    先取 F/R 的共同有效样本，逐行 rank 后用向量化 Pearson 公式，
    数值上等价于逐日 scipy spearmanr，但整表向量化快得多。
    有效股票数 < min_stocks 的日期 IC 记 NaN。
    """
    valid = F.notna() & R.notna()
    counts = valid.sum(axis=1)
    fr = F.where(valid).rank(axis=1)
    rr = R.where(valid).rank(axis=1)
    fm = fr.sub(fr.mean(axis=1), axis=0)
    rm = rr.sub(rr.mean(axis=1), axis=0)
    num = (fm * rm).sum(axis=1)
    den = np.sqrt((fm * fm).sum(axis=1) * (rm * rm).sum(axis=1))
    ic = num / den.replace(0.0, np.nan)
    ic[counts < int(min_stocks)] = np.nan
    return ic, counts


def _quantile_groups(F, valid, counts, quantiles):
    """逐日把有效因子值按排名映射到 1..quantiles 组（Q1=因子值最小）。

    用 rank(method='first') + 整除映射代替逐日 qcut：天然规避重复值导致
    qcut 报错的问题（等价于 duplicates='drop' 防护），且各组规模均衡。
    """
    r = F.where(valid).rank(axis=1, method="first")
    q = np.ceil(r.div(counts.replace(0, np.nan).astype(float), axis=0) * int(quantiles))
    return q.clip(upper=int(quantiles))


def _turnover_series(mask):
    """持仓集合换手率：turnover_t = |新增成员| / 当日组大小。

    mask: bool 宽表（date x code），True 表示该日属于该组。
    首日无前置持仓，换手记 0（建仓成本不计入）。
    """
    prev = mask.shift(1, fill_value=False)
    added = (mask & ~prev).sum(axis=1)
    size = mask.sum(axis=1)
    t = (added / size.replace(0, np.nan)).fillna(0.0)
    if len(t):
        t.iloc[0] = 0.0
    return t


def _perf_stats(r):
    """日收益序列 -> {ann_ret, sharpe, max_dd, win_rate}（JSON 安全）。"""
    r = r.dropna()
    n = len(r)
    out = {"ann_ret": None, "sharpe": None, "max_dd": None, "win_rate": None}
    if n == 0:
        return out
    growth = float((1.0 + r).prod())
    if growth > 0:
        out["ann_ret"] = _f(growth ** (TRADING_DAYS / n) - 1.0)
    sd = float(r.std())
    if sd > 0:  # NaN > 0 为 False，n=1 时自动跳过
        out["sharpe"] = _f(float(r.mean()) / sd * math.sqrt(TRADING_DAYS))
    cum = (1.0 + r).cumprod()
    out["max_dd"] = _f(float((cum / cum.cummax() - 1.0).min()))
    out["win_rate"] = _f(float((r > 0).mean()))
    return out


# ---------------------------------------------------------------------------
# 主入口
# ---------------------------------------------------------------------------

def run_backtest(factor_name, start=None, end=None, quantiles=5, horizon=1,
                 cost_bps=0.0, min_stocks=100, save=True, neutral=None,
                 universe_filter=True, stock_pool="all"):
    """单因子回测。返回 JSON 安全 dict，字段严格遵守 ARCHITECTURE.md 第5/16/29节。

    参数：
        factor_name: 已注册因子名
        start/end:   区间过滤（"20200101" 或 "2020-01-01"，None=不限）
        quantiles:   分层组数（Q1=因子值最小，Qn=最大）
        horizon:     前向收益窗口（交易日）
        cost_bps:    单边换手成本（基点），按组换手率从组日收益中扣除
        min_stocks:  当日有效截面股票数下限，不足则跳过该日
        save:        True 时写 data/backtest_results/{id}.json
        neutral:     中性化维度列表，如 ["industry","size"]（第16节）；None=不中性化
        universe_filter: True（默认，v4 有意的行为改进）时用 qsys.universe.tradeable_mask
                     把不可交易股（ST/退市标记、次新、停牌/零成交）的因子值置 NaN，
                     使其不进入截面 IC 与分层；params 中记录该开关
        stock_pool:  "all"=全市场，或指数代码（如000300.SH、000905.SH）；
                     指数池按历史 in_date/out_date 过滤，避免幸存者偏差
    """
    quantiles = int(quantiles)
    horizon = int(horizon)
    cost_bps = float(cost_bps)
    min_stocks = int(min_stocks)
    if quantiles < 2:
        raise ValueError("quantiles 至少为 2")
    if horizon < 1:
        raise ValueError("horizon 至少为 1")

    load_all_factors()
    panel = data.get_panel("stock")
    F = compute_factor(factor_name, panel)
    # 对齐到 panel 的全日期/全代码，防止因子自行裁剪过
    F = F.reindex(index=panel.dates, columns=panel.close.columns)

    # 股票池过滤（契约第29节）：不可交易处的因子值置 NaN，排名/IC 前剔除
    universe_filter = bool(universe_filter)
    if universe_filter:
        F = F.where(quniv.tradeable_mask(panel))
    stock_pool = str(stock_pool or "all").strip()
    if stock_pool != "all":
        pool_mask = index_data.constituent_mask(
            stock_pool, panel.dates, panel.close.columns
        )
        F = F.where(pool_mask)

    # 区间过滤只作用在因子端；前向收益先在全量日期上算好再对齐，
    # 这样 end 附近的 fwd 仍能用到 end 之后的真实行情
    # 注意必须先转str：pd.to_datetime(20240101) 会把整数当纳秒时间戳解析成1970年
    start_ts = pd.to_datetime(str(start)) if start else None
    end_ts = pd.to_datetime(str(end)) if end else None
    if start_ts is not None:
        F = F.loc[F.index >= start_ts]
    if end_ts is not None:
        F = F.loc[F.index <= end_ts]

    # 中性化（契约第16节）：逐日截面 OLS 残差，行业哑变量/ln市值
    neutral = [str(x) for x in neutral] if neutral else None
    if neutral:
        F = qneu.neutralize(F, panel,
                            industry="industry" in neutral,
                            size="size" in neutral)

    fwd = _forward_returns(panel, horizon).reindex(F.index)

    # 逐日截面：剔除 F 或 fwd 为 NaN 的股票；有效数 < min_stocks 的日期跳过
    valid = F.notna() & fwd.notna()
    counts = valid.sum(axis=1)
    keep = counts >= min_stocks
    if not bool(keep.any()):
        raise ValueError(
            f"因子 {factor_name} 在指定区间内没有满足 min_stocks={min_stocks} "
            f"的交易日（区间过窄或数据尚未拉全）"
        )
    F = F.loc[keep]
    fwd = fwd.loc[keep]
    valid = valid.loc[keep]
    counts = counts.loc[keep]
    dates = F.index

    # ---- RankIC 序列与统计 ----
    ic, _ = _rank_ic(F, fwd, min_stocks)
    ic_valid = ic.dropna()
    n_ic = len(ic_valid)
    ic_mean = float(ic_valid.mean()) if n_ic else float("nan")
    ic_std = float(ic_valid.std()) if n_ic > 1 else float("nan")
    if n_ic > 1 and ic_std > 0:
        ir = ic_mean / ic_std
        t_stat = ir * math.sqrt(n_ic)
    else:
        ir = t_stat = float("nan")
    pos_ratio = float((ic_valid > 0).mean()) if n_ic else float("nan")

    # ---- IC 衰减：horizon ∈ {1,5,10,20} 各自的 IC 均值 ----
    decay = {}
    for h in DECAY_HORIZONS:
        if h == horizon:
            decay[str(h)] = _f(ic_mean)
            continue
        fwd_h = _forward_returns(panel, h).reindex(dates)
        ic_h, _ = _rank_ic(F, fwd_h, min_stocks)
        decay[str(h)] = _f(ic_h.mean())

    # ---- 分层组合 ----
    q = _quantile_groups(F, valid, counts, quantiles)
    Rv = fwd.where(valid)
    group_labels = ["Q%d" % g for g in range(1, quantiles + 1)]

    net_ret, turn = {}, {}
    for g, label in enumerate(group_labels, start=1):
        mask = q == g
        raw = Rv.where(mask).mean(axis=1).fillna(0.0)  # 组内等权次日收益
        t = _turnover_series(mask)
        net_ret[label] = raw - t * cost_bps / 1e4      # 成本按组自身换手扣除
        turn[label] = t

    ls = net_ret[group_labels[-1]] - net_ret[group_labels[0]]  # long_short = Qn - Q1

    quantile_cum = {label: _flist((1.0 + net_ret[label]).cumprod())
                    for label in group_labels}
    quantile_cum["long_short"] = _flist((1.0 + ls).cumprod())

    quantile_stats = {label: _perf_stats(net_ret[label]) for label in group_labels}
    quantile_stats["long_short"] = _perf_stats(ls)

    # ---- 分年度统计 ----
    yearly = []
    for y in sorted(set(dates.year)):
        m = dates.year == y
        st = _perf_stats(ls[m])
        yearly.append({
            "year": int(y),
            "ic_mean": _f(ic[m].mean()),
            "ls_ann_ret": st["ann_ret"],
            "ls_sharpe": st["sharpe"],
        })

    # ---- 组装 JSON 安全结果 ----
    now = datetime.now()
    rid = f"{factor_name}_{now.strftime('%Y%m%d_%H%M%S')}"
    result = {
        "id": rid,
        "factor": factor_name,
        "params": {
            "start": _dstr(start_ts) if start_ts is not None else None,
            "end": _dstr(end_ts) if end_ts is not None else None,
            "quantiles": quantiles,
            "horizon": horizon,
            "cost_bps": _f(cost_bps),
            "neutral": list(neutral) if neutral else None,
            "universe_filter": universe_filter,
            "stock_pool": stock_pool,
            "stock_pool_name": (
                "全市场" if stock_pool == "all"
                else index_data.COMMON_BENCHMARKS.get(stock_pool, stock_pool)
            ),
        },
        "run_at": now.strftime("%Y-%m-%d %H:%M:%S"),
        "n_days": int(len(dates)),
        "coverage": {"mean_stocks": _f(counts.mean())},
        "dates": [d.strftime("%Y-%m-%d") for d in dates],
        "ic": {
            "series": _flist(ic),
            "mean": _f(ic_mean),
            "std": _f(ic_std),
            "ir": _f(ir),
            "t_stat": _f(t_stat),
            "positive_ratio": _f(pos_ratio),
            "nw_t_stat": _f(qneu.newey_west_t(ic)),
            "rolling_60": _flist(ic.rolling(60, min_periods=60).mean()),
            "decay": decay,
            "cum_series": _flist(ic.fillna(0.0).cumsum()),
        },
        "quantile_cum": quantile_cum,
        "quantile_stats": quantile_stats,
        "turnover": {"mean": _f(turn[group_labels[-1]].mean())},
        "yearly": yearly,
    }

    if save:
        RESULTS_DIR.mkdir(parents=True, exist_ok=True)
        path = RESULTS_DIR / f"{rid}.json"
        path.write_text(json.dumps(result, ensure_ascii=False), encoding="utf-8")

    return result


# ---------------------------------------------------------------------------
# 结果持久化访问
# ---------------------------------------------------------------------------

def list_results():
    """读取 backtest_results 目录所有结果的摘要，按 run_at 倒序。

    单个文件损坏/写入中一律跳过，不崩溃。
    """
    out = []
    if not RESULTS_DIR.exists():
        return out
    for path in RESULTS_DIR.glob("*.json"):
        try:
            r = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            continue
        if not isinstance(r, dict):
            continue
        ic = r.get("ic") or {}
        ls = (r.get("quantile_stats") or {}).get("long_short") or {}
        out.append({
            "id": r.get("id", path.stem),
            "factor": r.get("factor"),
            "run_at": r.get("run_at"),
            "params": r.get("params"),
            "ic_mean": ic.get("mean"),
            "ic_ir": ic.get("ir"),
            "ls_ann_ret": ls.get("ann_ret"),
            "ls_sharpe": ls.get("sharpe"),
        })
    out.sort(key=lambda d: d.get("run_at") or "", reverse=True)
    return out


def load_result(result_id):
    """按 id 加载完整回测结果；不存在/损坏/非法 id 返回 None。"""
    rid = str(result_id)
    if "/" in rid or "\\" in rid or ".." in rid:
        return None
    path = RESULTS_DIR / f"{rid}.json"
    if not path.exists():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None
