# -*- coding: utf-8 -*-
"""
组合回测引擎：因子选股 + A股真实交易约束 的组合级模拟（契约见 ARCHITECTURE.md 第15节）。

与因子分层回测（qsys.backtest）的核心差异——A股真实约束：
    - 信号日 t 收盘算因子排名 → t+1 日以开盘价(open_adj)成交
    - t+1 开盘涨幅 ≥ 板别涨停阈值×0.98 → 涨停买不进，按排名顺延候选补足
    - 卖出时 t+1 开盘跌幅 ≤ -阈值×0.98 → 跌停卖不出，继续持有直到可卖
    - 当日无行情(NaN)=停牌：买不进(顺延)、卖不出(持有)
    - 等权建仓，持有期内不再平衡；成本=(cost_bps+slippage_bps)/1e4 买卖双边各收
    - 基准：benchmark 参数指定真实指数（qsys.index_data，数据缺失自动回退等权），
      默认 "equal" = 全市场等权日收益(panel.returns 行均值)的净值
    - v4（契约第29节）：universe_filter 股票池过滤（排名前剔除）、
      max_participation 成交量参与率约束（买入限额留现金、卖出受限挂队列次日续卖，
      队列中持仓估值继续用最新有效收盘）；约束按 capital（初始资金，元）折算成交额上限

本模块只在函数调用时才触碰 Panel，import 本身不加载任何数据。
"""

import json
import math
from datetime import datetime

import numpy as np
import pandas as pd

from qsys import data
from qsys import index_data as qidx
from qsys import universe as quniv
from qsys.factor import compute_factor, load_all_factors

# 组合回测结果落盘目录
RESULTS_DIR = data.DATA_ROOT / "portfolio_results"

# 年化交易日数
TRADING_DAYS = 252
# 涨跌停判定安全系数：开盘价距理论涨跌停价 98% 以内即视为触板（容忍取整误差）
LIMIT_SAFETY = 0.98
# 基准标注
BENCHMARK_LABEL = "等权基准(全市场)"


# ---------------------------------------------------------------------------
# JSON 安全工具（与 backtest.py 同风格）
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
# A股规则工具
# ---------------------------------------------------------------------------

def _limit_threshold(code):
    """按代码前缀返回涨跌停阈值：60/00主板0.10、30/68创业科创0.20、8/4北交0.30。

    其余前缀（001/002/003等深主板）按主板 0.10 处理。
    """
    c = str(code)
    if c.startswith("30") or c.startswith("68"):
        return 0.20
    if c.startswith("8") or c.startswith("4"):
        return 0.30
    return 0.10


def _signal_positions(dates, mode):
    """调仓信号日在 dates 中的下标列表。

    信号在 t 日收盘产生、t+1 日开盘执行，故信号日下标必须 < len(dates)-1。
    W/M 取每周/每月最后一个交易日（即下一交易日进入新周期的日子），D 为每日。
    """
    n = len(dates)
    if n < 2:
        return []
    mode = str(mode or "W").upper()
    if mode == "D":
        return list(range(n - 1))
    if mode not in ("W", "M"):
        raise ValueError(f"rebalance 只支持 D/W/M，收到 {mode!r}")
    key = dates.to_period("W" if mode == "W" else "M")
    return [k for k in range(n - 1) if key[k + 1] != key[k]]


def _ok(x):
    """价格有效性：有限且为正。"""
    return math.isfinite(x) and x > 0


# ---------------------------------------------------------------------------
# 统计工具
# ---------------------------------------------------------------------------

def _ann_from_nav(nav):
    """净值序列 -> 年化收益（复利）；样本不足返回 NaN。"""
    n = len(nav)
    if n < 2:
        return float("nan")
    g = float(nav.iloc[-1]) / float(nav.iloc[0])
    if g <= 0:
        return float("nan")
    return g ** (TRADING_DAYS / (n - 1)) - 1.0


def _max_dd(nav):
    """净值序列 -> 最大回撤（负数）。"""
    if len(nav) == 0:
        return float("nan")
    return float((nav / nav.cummax() - 1.0).min())


# ---------------------------------------------------------------------------
# 主入口
# ---------------------------------------------------------------------------

def run_portfolio_backtest(factor_name, start=None, end=None, top_n=50,
                           rebalance="W", cost_bps=15.0, slippage_bps=10.0,
                           save=True, universe_filter=True, benchmark="equal",
                           max_participation=0.1, capital=100_000_000.0):
    """组合回测。返回 JSON 安全 dict，字段严格遵守 ARCHITECTURE.md 第15/29节。

    参数：
        factor_name:  已注册因子名（因子值越大越优先买入，与分层回测 Qn 一致）
        start/end:    区间过滤（"20250101" 或 "2025-01-01"，None=不限）
        top_n:        目标持仓股票数
        rebalance:    调仓频率 D/W/M（周/月取周期最后一个交易日发信号）
        cost_bps:     单边成本（基点）
        slippage_bps: 单边滑点（基点）
        save:         True 时写 data/portfolio_results/{id}.json
        universe_filter: True（默认，v4 有意的行为改进）用 qsys.universe.tradeable_mask
                      在排名前剔除不可交易股（ST/退/次新/停牌零成交）
        benchmark:    "equal"=全市场等权；或指数代码（如 "000300.SH"），指数数据缺失
                      自动回退等权；结果 benchmark_label 标注实际使用的基准
        max_participation: 成交量参与率约束——单票买入金额上限=执行日成交额×参与率，
                      不足留现金；卖出同理受限，卖不完挂队列次日继续卖。
                      None 或 <=0 视为不限制
        capital:      初始资金（元，默认1亿）。仅用于把参与率约束折算到组合规模
                      （输出净值仍归一为 1.0 起点），不影响其余任何口径
    """
    top_n = int(top_n)
    if top_n < 1:
        raise ValueError("top_n 至少为 1")
    cost_bps = float(cost_bps)
    slippage_bps = float(slippage_bps)
    fee = (cost_bps + slippage_bps) / 1e4      # 单边费率，买卖双边各收一次
    rebalance = str(rebalance or "W").upper()
    universe_filter = bool(universe_filter)
    benchmark = str(benchmark or "equal")
    part = float(max_participation) if max_participation is not None else 0.0
    if part <= 0:
        part = float("inf")                    # 不限制
    capital = float(capital)
    if capital <= 0:
        raise ValueError("capital 必须为正数（元）")

    load_all_factors()
    panel = data.get_panel("stock")
    F = compute_factor(factor_name, panel)
    # 对齐到 panel 的全日期/全代码，防止因子自行裁剪过
    F = F.reindex(index=panel.dates, columns=panel.close.columns)

    # 股票池过滤（契约第29节）：不可交易处因子置 NaN，排名前剔除
    if universe_filter:
        F = F.where(quniv.tradeable_mask(panel))

    # 日期过滤（v1教训：必须先 str() 再 to_datetime，整数会被当纳秒时间戳）
    start_ts = pd.to_datetime(str(start)) if start else None
    end_ts = pd.to_datetime(str(end)) if end else None
    dates = panel.dates
    if start_ts is not None:
        dates = dates[dates >= start_ts]
    if end_ts is not None:
        dates = dates[dates <= end_ts]
    if len(dates) < 3:
        raise ValueError("区间内交易日不足（<3），请检查 start/end 或 panel 数据")

    sig_pos = _signal_positions(dates, rebalance)
    if not sig_pos:
        raise ValueError("区间内没有可执行的调仓信号日（区间过窄）")

    # 从首个信号日起算，去掉前置空仓段（M 频率下月中起点会有近一个月纯现金）
    i0 = sig_pos[0]
    dates = dates[i0:]
    sig_pos = [p - i0 for p in sig_pos]

    codes = list(panel.close.columns)
    # float32 足够价格精度，控制大区间下的内存占用
    CL = panel.close_adj.loc[dates].to_numpy(dtype=np.float32)    # 后复权收盘（估值）
    OP = panel.open_adj.loc[dates].to_numpy(dtype=np.float32)     # 后复权开盘（成交）
    CLraw = panel.close.loc[dates].to_numpy(dtype=np.float32)     # 原始收盘（展示）
    OPraw = panel.open.loc[dates].to_numpy(dtype=np.float32)      # 原始开盘（展示）
    AMT = panel.amount.loc[dates].to_numpy(dtype=np.float64)      # 成交额（元，参与率约束）
    FV = F.loc[dates].to_numpy(dtype=np.float32)
    thr = np.array([_limit_threshold(c) for c in codes], dtype=np.float64)
    n_days = len(dates)

    exec_of = {p + 1: p for p in sig_pos}   # 执行日下标 -> 信号日下标

    def _vol_limit(i, j):
        """执行日 i 该股的成交金额上限（元）：成交额×参与率；成交额无效为 0。"""
        a = float(AMT[i, j])
        if not math.isfinite(a) or a <= 0:
            return 0.0
        return a * part

    cash = capital                          # 以元为单位模拟，输出时净值除以 capital 归一
    holdings = {}                           # 列下标 -> 持仓 dict
    pending = set()                         # 卖出挂起队列（成交量约束卖不完的持仓下标）
    nav = np.full(n_days, capital, dtype=np.float64)
    hold_counts = np.zeros(n_days, dtype=np.int64)
    cash_frac = np.full(n_days, np.nan, dtype=np.float64)   # 每日现金占比（cash_drag）
    turnover_list = []                      # 每次调仓的换手率 (卖出额+买入额)/(2×调仓前市值)
    fill_ratios = []                        # 每个调仓执行日的成交达成率
    n_rebalances = 0

    for i in range(n_days):
        t = exec_of.get(i)
        if t is None and pending:
            # ---- 非调仓日：续卖挂起队列（停牌/跌停跳过，成交量上限内成交） ----
            for j in list(pending):
                pos = holdings[j]
                o = float(OP[i, j])
                if not _ok(o):
                    continue                              # 停牌，改日再卖
                ref = pos["last_adj"]
                if ref > 0 and (o / ref - 1.0) <= -thr[j] * LIMIT_SAFETY:
                    continue                              # 跌停卖不出
                v = pos["units"] * o
                sv = min(v, _vol_limit(i, j))
                if sv <= 0:
                    continue
                if sv >= v * (1.0 - 1e-9):                # 卖完，出队
                    cash += v * (1.0 - fee)
                    del holdings[j]
                    pending.discard(j)
                else:                                     # 部分成交，留在队列
                    cash += sv * (1.0 - fee)
                    pos["units"] -= sv / o
        if t is not None:
            # ---- 信号日 t 收盘因子排名（降序，NaN 天然排最后） ----
            row = FV[t].astype(np.float64)
            order = np.argsort(-row, kind="stable")
            valid_n = int(np.isfinite(row).sum())
            ranked = order[:valid_n]                      # 有效因子值的降序排名
            target = set(int(j) for j in ranked[:top_n])  # 理想目标持仓集合

            # 调仓前市值（换手率分母）：可交易的按今开盘估，停牌沿用最近有效价
            eq_pre = cash
            for j, pos in holdings.items():
                px = float(OP[i, j])
                eq_pre += pos["units"] * (px if _ok(px) else pos["last_adj"])

            # ---- 卖出：目标外持仓；停牌(NaN)/跌停 卖不出 → 继续持有；
            #      成交量受限卖不完 → 挂队列次日续卖 ----
            pending &= set(holdings.keys())               # 队列卫生
            sell_value = 0.0
            sell_intended = 0.0                           # 当日可交易的目标卖出额
            for j in list(holdings.keys()):
                if j in target:
                    pending.discard(j)                    # 重回目标池，撤销挂单继续持有
                    continue
                o = float(OP[i, j])
                if not _ok(o):
                    continue                              # 停牌卖不出
                ref = holdings[j]["last_adj"]             # 最近有效收盘（通常=t日收盘）
                if ref > 0 and (o / ref - 1.0) <= -thr[j] * LIMIT_SAFETY:
                    continue                              # 跌停卖不出
                v = holdings[j]["units"] * o
                sell_intended += v
                sv = min(v, _vol_limit(i, j))
                if sv >= v * (1.0 - 1e-9):                # 全部卖出
                    cash += v * (1.0 - fee)               # 卖出侧收成本+滑点
                    sell_value += v
                    del holdings[j]
                    pending.discard(j)
                else:                                     # 卖不完（含上限为0）→ 挂队列
                    if sv > 0:
                        cash += sv * (1.0 - fee)
                        sell_value += sv
                        holdings[j]["units"] -= sv / o
                    pending.add(j)

            # ---- 买入：按排名顺延候选补足空位；涨停/停牌买不进；
            #      挂起卖出的持仓不占目标席位、也不可回补 ----
            n_slots = top_n - (len(holdings) - len(pending))
            buys = []
            if n_slots > 0 and cash > 1e-12:
                held = set(holdings.keys())
                for j in ranked:
                    if len(buys) >= n_slots:
                        break
                    j = int(j)
                    if j in held:
                        continue
                    o = float(OP[i, j])
                    ref = float(CL[t, j])                 # t日收盘作为涨停判定基准
                    if not _ok(o) or not _ok(ref):
                        continue                          # 停牌/无昨收 → 顺延
                    if (o / ref - 1.0) >= thr[j] * LIMIT_SAFETY:
                        continue                          # 开盘触及涨停买不进 → 顺延
                    buys.append(j)
            buy_value = 0.0
            buy_intended = 0.0
            if buys:
                alloc = cash / len(buys)                  # 等权建仓（仅对新买入均分现金）
                for j in buys:
                    o = float(OP[i, j])
                    buy_intended += alloc
                    ba = min(alloc, _vol_limit(i, j))     # 单票买入金额上限，不足留现金
                    if ba <= 0:
                        continue
                    holdings[j] = {
                        "units": ba * (1.0 - fee) / o,     # 买入侧收成本+滑点
                        "entry_pos": i,
                        "entry_open_raw": float(OPraw[i, j]) if _ok(float(OPraw[i, j])) else None,
                        "entry_open_adj": o,
                        "last_adj": o,
                        "last_raw": float(OPraw[i, j]) if _ok(float(OPraw[i, j])) else None,
                    }
                    buy_value += ba
                    cash -= ba

            n_rebalances += 1
            if eq_pre > 0:
                turnover_list.append((sell_value + buy_value) / (2.0 * eq_pre))
            intended = sell_intended + buy_intended
            if intended > 0:
                fill_ratios.append((sell_value + buy_value) / intended)

        # ---- 收盘估值：持仓按 close_adj，停牌(NaN)沿用最近有效价 ----
        eq = cash
        for j, pos in holdings.items():
            c = float(CL[i, j])
            if _ok(c):
                pos["last_adj"] = c
            craw = float(CLraw[i, j])
            if _ok(craw):
                pos["last_raw"] = craw
            eq += pos["units"] * pos["last_adj"]
        nav[i] = eq
        hold_counts[i] = len(holdings)
        if eq > 0:
            cash_frac[i] = cash / eq

    # ------------------------------------------------------------------
    # 序列与统计
    # ------------------------------------------------------------------
    nav_s = pd.Series(nav / capital, index=dates)   # 归一到起点 1.0（口径与旧版一致）
    port_ret = nav_s.pct_change().fillna(0.0)
    dd = nav_s / nav_s.cummax() - 1.0

    # 基准：真实指数（qsys.index_data，数据缺失自动回退等权）；
    # 首日记 0，与组合净值同起点 1.0
    bench_ret_full, bench_label = qidx.benchmark_returns(benchmark, panel=panel)
    bench_ret = bench_ret_full.reindex(dates).astype(np.float64).fillna(0.0)
    if len(bench_ret):
        bench_ret.iloc[0] = 0.0
    bench_nav = (1.0 + bench_ret).cumprod()

    ann_ret = _ann_from_nav(nav_s)
    bench_ann = _ann_from_nav(bench_nav)
    r_act = port_ret.iloc[1:]                     # 首日无收益，剔除
    sd = float(r_act.std()) if len(r_act) > 1 else float("nan")
    ann_vol = sd * math.sqrt(TRADING_DAYS) if sd == sd else float("nan")
    sharpe = float(r_act.mean()) / sd * math.sqrt(TRADING_DAYS) if sd and sd > 0 else float("nan")
    max_dd = _max_dd(nav_s)
    calmar = ann_ret / abs(max_dd) if (ann_ret == ann_ret and max_dd == max_dd and max_dd < 0) else float("nan")
    win_rate = float((r_act > 0).mean()) if len(r_act) else float("nan")
    excess_ann = ann_ret - bench_ann if (ann_ret == ann_ret and bench_ann == bench_ann) else float("nan")
    avg_holdings = float(hold_counts[1:].mean()) if n_days > 1 else float(hold_counts.mean())
    avg_turnover = float(np.mean(turnover_list)) if turnover_list else float("nan")
    avg_fill_ratio = float(np.mean(fill_ratios)) if fill_ratios else float("nan")
    with np.errstate(all="ignore"):
        cash_drag = float(np.nanmean(cash_frac)) if np.isfinite(cash_frac).any() else float("nan")

    stats = {
        "ann_ret": _f(ann_ret),
        "ann_vol": _f(ann_vol),
        "sharpe": _f(sharpe),
        "max_dd": _f(max_dd),
        "calmar": _f(calmar),
        "win_rate": _f(win_rate),
        "excess_ann": _f(excess_ann),
        "avg_holdings": _f(avg_holdings),
        "avg_turnover_per_rebalance": _f(avg_turnover),
        "n_rebalances": int(n_rebalances),
        "avg_fill_ratio": _f(avg_fill_ratio),
        "cash_drag": _f(cash_drag),
    }

    # ---- 分年度：收益 / 超额 / 年内最大回撤 ----
    yearly = []
    for y in sorted(set(dates.year)):
        m = dates.year == y
        ret_y = float((1.0 + port_ret[m]).prod() - 1.0)
        bench_y = float((1.0 + bench_ret[m]).prod() - 1.0)
        yearly.append({
            "year": int(y),
            "ret": _f(ret_y),
            "excess": _f(ret_y - bench_y),
            "max_dd": _f(_max_dd(nav_s[m])),
        })

    # ---- 最新持仓（按浮动收益降序） ----
    latest = []
    for j, pos in holdings.items():
        code = codes[j]
        entry_adj = pos["entry_open_adj"]
        pnl = pos["last_adj"] / entry_adj - 1.0 if entry_adj > 0 else float("nan")
        latest.append({
            "code": code,
            "name": panel.name_of(code),
            "entry_date": _dstr(dates[pos["entry_pos"]]),
            "entry_price": _f(pos["entry_open_raw"]),
            "last_close": _f(pos["last_raw"]),
            "pnl_pct": _f(pnl),
        })
    latest.sort(key=lambda d: (d["pnl_pct"] is None, -(d["pnl_pct"] or 0.0)))

    # ---- 组装 JSON 安全结果 ----
    now = datetime.now()
    rid = f"pf_{factor_name}_{now.strftime('%Y%m%d_%H%M%S')}"
    result = {
        "id": rid,
        "factor": factor_name,
        "params": {
            "start": _dstr(start_ts) if start_ts is not None else None,
            "end": _dstr(end_ts) if end_ts is not None else None,
            "top_n": top_n,
            "rebalance": rebalance,
            "cost_bps": _f(cost_bps),
            "slippage_bps": _f(slippage_bps),
            "universe_filter": universe_filter,
            "benchmark": benchmark,
            "max_participation": _f(max_participation),
            "capital": _f(capital),
        },
        "run_at": now.strftime("%Y-%m-%d %H:%M:%S"),
        "n_days": int(n_days),
        "benchmark_label": bench_label,
        "dates": [d.strftime("%Y-%m-%d") for d in dates],
        "nav": _flist(nav_s),
        "benchmark_nav": _flist(bench_nav),
        "drawdown": _flist(dd),
        "stats": stats,
        "yearly": yearly,
        "latest_holdings": latest,
    }

    if save:
        RESULTS_DIR.mkdir(parents=True, exist_ok=True)
        path = RESULTS_DIR / f"{rid}.json"
        path.write_text(json.dumps(result, ensure_ascii=False), encoding="utf-8")

    return result


# ---------------------------------------------------------------------------
# 结果持久化访问（与 backtest.py 同模式）
# ---------------------------------------------------------------------------

def list_results():
    """读取 portfolio_results 目录所有结果的摘要，按 run_at 倒序。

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
        st = r.get("stats") or {}
        out.append({
            "id": r.get("id", path.stem),
            "factor": r.get("factor"),
            "run_at": r.get("run_at"),
            "params": r.get("params"),
            "ann_ret": st.get("ann_ret"),
            "excess_ann": st.get("excess_ann"),
            "sharpe": st.get("sharpe"),
            "max_dd": st.get("max_dd"),
        })
    out.sort(key=lambda d: d.get("run_at") or "", reverse=True)
    return out


def load_result(result_id):
    """按 id 加载完整组合回测结果；不存在/损坏/非法 id 返回 None。"""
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
