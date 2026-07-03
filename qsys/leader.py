# -*- coding: utf-8 -*-
"""
龙头战法模块（ARCHITECTURE.md 第38节契约）。

核心思想：
- 龙头行业 = 近期涨停聚集 + 资金流入 + 相对强度领先的行业；
- 行业龙头 = 行业内先涨、涨幅领先、量能占比大、涨停次数多的个股；
- "大概率上涨"不做承诺，由 run_leader_backtest 的历史月度胜率实证回答。

性能设计（160个月逐月回测的关键）：
- industry_metrics_history() 一次性向量化算出全历史「日期×行业」时序矩阵
  （近5日涨停家数 / ret_5d / ret_20d / rel_20d / flow_ratio / 成员创60日新高占比），
  以及个股级「日期×code」的涨停bool矩阵、近10日涨停次数矩阵、创60日新高bool矩阵，
  全部模块级缓存（按 panel 末日失效）；
- 回测逐月只做行内查询与小截面计算（zscore/rank），单月开销毫秒级。

口径说明：
- 涨停判定：日收益 >= 板别近似触发线（主板9.8% / 创业科创19.8% / 北交29%）。
  与 screener.limit_up 信号的差异：screener 额外要求 close==high 以区分「封板」
  与「炸板」；龙头战法关心的是"强度事件"（当日打到过涨停幅度即视为强势），
  且回测口径需要与信号口径一致的可向量化定义，故只用涨幅阈值、不看 close==high。
- 资金流代理 mfv = amount * clv（同 qsys.sector 定义），flow_ratio 同 sector 口径；
- 行业 mapping 用 sector.load_industry_mapping()，缺失时 board fallback；
- 小行业稳健性：成员数 < 8 的行业在 industry_leader_score 阶段整体剔除
  （行业内分位数在成员过少时无意义）；矩阵构建阶段保留成员>=5的行业（与sector一致）。
- stock_leader_score 的第5项「行业内超额ret_20d分位」：超额=个股ret_20d−行业等权ret_20d，
  在同一行业内减去同一常数不改变排序，故该分位与第1项 ret_20d 分位数值相同——
  按契约保留该组件与权重（两者合计等价于 0.4*ret_20d 分位），输出中分别给出。

回测规则（run_leader_backtest）：
- 每月首个交易日，用截至上月末（信号日=上月最后一个交易日）的数据选股；
- 月首开盘价买入：开盘涨幅 >= 板别精确阈值×0.98 视为开盘涨停买不进，
  顺延该行业下一名候选；开盘价缺失（停牌）同理顺延；
- 持有至当月最后一个交易日收盘卖出（月末停牌用月内最后有效收盘价）；
- 每只个股收益扣双边成本 2×cost_bps/1e4；月收益=当月所选个股净收益等权均值；
- 基准：index_data.benchmark_returns 的日收益按月复利聚合。
  注：基准月收益含月首隔夜跳空（close-to-close），策略为月首开盘买入，口径有
  微小差异，对胜率统计影响可忽略，前端已注明。

所有日期参数：先 str() 再 pd.to_datetime（历史教训）。返回 JSON 安全。
"""

import threading

import numpy as np
import pandas as pd

from qsys import data
from qsys import index_data as qidx
from qsys import sector

# ---------------------------------------------------------------------------
# 常量
# ---------------------------------------------------------------------------

# 行业龙头得分权重（契约固定）
_IND_WEIGHTS = {
    "limit_up_count_5d": 0.30,
    "rel_20d": 0.25,
    "flow_ratio": 0.20,
    "newhigh_ratio": 0.15,
    "ret_5d": 0.10,
}

# 个股龙头得分权重（契约固定）
_STK_WEIGHTS = {
    "ret_20d_qtile": 0.30,
    "limit_cnt": 0.25,     # 近10日涨停次数 cap3 /3 归一
    "amt_share_qtile": 0.20,
    "newhigh": 0.15,
    "excess_qtile": 0.10,
}

_MIN_MEMBERS_MATRIX = 5    # 矩阵构建阶段的成员下限（与 sector 一致）
_MIN_MEMBERS_SCORE = 8     # industry_leader_score 阶段剔除小行业
_NEWHIGH_WIN = 60          # 创新高窗口
_WARMUP = 70               # 回测信号日至少需要的历史交易日数
_LIMIT_SAFETY = 0.98       # 开盘涨停判定安全系数（与 portfolio 一致）

# ---------------------------------------------------------------------------
# 工具
# ---------------------------------------------------------------------------


def _jf(v, nd=6):
    """JSON 安全 float：NaN/Inf/异常 -> None，其余 round(nd)。"""
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    if not np.isfinite(f):
        return None
    return round(f, nd)


def _ji(v, default=0):
    """JSON 安全 int。"""
    try:
        f = float(v)
    except (TypeError, ValueError):
        return default
    if not np.isfinite(f):
        return default
    return int(f)


def _limit_levels(codes):
    """按代码前缀分板别的涨停阈值（本模块自带，不跨模块共享——v2约束）。

    返回 (exact, trigger)：exact 精确阈值 0.10/0.20/0.30；
    trigger 近似触发线 0.098/0.198/0.290（日线只能近似判定）。
    """
    exact, trig = [], []
    for c in codes:
        s = str(c)
        if s.startswith(("30", "68")):
            e, t = 0.20, 0.198
        elif s.startswith(("8", "4")):
            e, t = 0.30, 0.290
        else:  # 60/00 主板（其余前缀兜底按主板）
            e, t = 0.10, 0.098
        exact.append(e)
        trig.append(t)
    idx = pd.Index(codes)
    return pd.Series(exact, index=idx), pd.Series(trig, index=idx)


def _clv_mfv(close, high, low, amount):
    """mfv = amount * clv，clv=(2c-h-l)/(h-l)，h==l 时 0，clip[-1,1]（同 sector 口径）。"""
    rng = high - low
    clv = (2.0 * close - high - low).div(rng)
    clv = clv.replace([np.inf, -np.inf], np.nan).clip(-1.0, 1.0)
    flat = (rng == 0) & close.notna() & high.notna() & low.notna()
    clv = clv.mask(flat, 0.0)
    return amount * clv


def _z(s):
    """横截面 zscore（Series），clip±3，NaN/退化填0。"""
    s = pd.to_numeric(s, errors="coerce")
    sd = s.std()
    if not np.isfinite(sd) or sd <= 0:
        return pd.Series(0.0, index=s.index)
    return ((s - s.mean()) / sd).clip(-3.0, 3.0).fillna(0.0)


def _pos_of_date(dates, date):
    """date（None=最新）-> panel.dates 中 <= date 的最后位置。找不到抛 ValueError。"""
    if date is None:
        return len(dates) - 1
    ts = pd.to_datetime(str(date))
    pos = int(dates.searchsorted(ts, side="right")) - 1
    if pos < 0:
        raise ValueError(f"日期 {date} 早于数据起点 {dates[0].date()}")
    return pos


# ---------------------------------------------------------------------------
# 全历史时序矩阵（模块级缓存，性能核心）
# ---------------------------------------------------------------------------

_hist_lock = threading.Lock()
_hist_cache = {}   # key=(window, panel_end, n_codes) -> dict


def industry_metrics_history(window=20):
    """一次性算出全部「日期×行业」时序矩阵 + 个股级涨停/新高矩阵，模块级缓存。

    返回 dict（键 -> DataFrame，除注明外 index=panel.dates）：
      行业级（columns=industry_code）：
        limit_up_count_5d / ret_5d / ret_20d / rel_20d / flow_ratio / member_newhigh_ratio
      个股级（columns=code）：
        lim(bool 当日涨停) / lim_cnt_10d(int8 近10日涨停次数) / newhigh(bool 创60日新高)
      元信息：mode / window / name_map / members_of / n_members / industries
    """
    window = max(int(window), 5)
    panel = data.get_panel("stock")
    key = (window, str(panel.dates[-1].date()), len(panel.codes))
    with _hist_lock:
        cached = _hist_cache.get(key)
        if cached is not None:
            return cached
        hist = _build_history(panel, window)
        _hist_cache.clear()   # panel 更新后旧缓存全部失效
        _hist_cache[key] = hist
        return hist


def _build_history(panel, window):
    """全历史向量化构建（首次 ~10-20s，之后走缓存）。全程 float32 控内存。"""
    mapping = sector.load_industry_mapping()
    mode = "industry"
    if mapping is None:
        mapping = sector.board_fallback_mapping(panel.codes)
        mode = "board_fallback"

    # 成员过滤：panel 中存在、去重、成员>=5 的行业保留（评分阶段再按>=8过滤）
    col_set = set(panel.close.columns)
    mapping = mapping[mapping["code"].astype(str).isin(col_set)]
    mapping = mapping.drop_duplicates(subset=["code"], keep="first")
    counts = mapping.groupby("industry_code")["code"].size()
    counts.index = counts.index.astype(str)
    keep = counts[counts >= _MIN_MEMBERS_MATRIX].index
    mapping = mapping[mapping["industry_code"].astype(str).isin(keep)]
    if len(mapping) == 0:
        raise RuntimeError("行业映射为空，无法构建龙头战法时序矩阵")

    grp = pd.Series(mapping["industry_code"].astype(str).values,
                    index=mapping["code"].astype(str).tolist())
    dedup = mapping.drop_duplicates(subset=["industry_code"], keep="first")
    name_map = dict(zip(dedup["industry_code"].astype(str),
                        dedup["industry_name"].astype(str)))
    members_of = {str(ic): g["code"].astype(str).tolist()
                  for ic, g in mapping.groupby("industry_code")}
    n_members = {ic: len(ms) for ic, ms in members_of.items()}

    # 收益矩阵清洗：个别标的存在 0 价/复权异常导致的 ±Inf 收益（如部分北交所股），
    # 会污染等权均值并使 float32 累乘溢出 —— 先去 Inf；聚合口径再截断极端值
    # （新股首日等 >300% 的收益对"行业强度"无增量信息，反而扭曲等权均值）。
    rets = panel.returns.replace([np.inf, -np.inf], np.nan)
    rets_agg = rets.clip(-0.9, 3.0)
    cadj = panel.close_adj
    amount = panel.amount

    # --- 个股级：涨停 bool / 近10日涨停次数 / 创60日新高 ---
    _, trig = _limit_levels(list(rets.columns))
    lim = rets.ge(trig, axis=1)                       # NaN 比较自然为 False
    limf = lim.astype("float32")
    lim_cnt_10d = limf.rolling(10, min_periods=1).sum().astype("int8")

    roll_max = cadj.rolling(_NEWHIGH_WIN, min_periods=_NEWHIGH_WIN).max()
    newhigh = cadj.ge(roll_max) & cadj.notna()
    del roll_max

    # --- 行业级聚合（转置后按 code->industry 分组；未映射 code 自动丢弃） ---
    ind_lim_cnt = limf.T.groupby(grp).sum().T                     # 日涨停家数
    limit_up_count_5d = ind_lim_cnt.rolling(5, min_periods=1).sum()
    del limf

    sec_ret = rets_agg.T.groupby(grp).mean().T                    # 行业等权日收益
    sec_amount = amount.T.groupby(grp).sum(min_count=1).T

    mfv = _clv_mfv(panel.close, panel.high, panel.low, amount)
    sec_mfv = mfv.T.groupby(grp).sum(min_count=1).T
    del mfv

    nh_f = newhigh.astype("float32").where(cadj.notna())
    member_newhigh_ratio = nh_f.T.groupby(grp).mean().T
    del nh_f

    # --- 行业级时序指标（小矩阵，date×~31）---
    # 用 float64 的 log1p 累加代替 float32 cumprod：13年全历史累乘会精度漂移
    # 甚至溢出，log 域相减取窗口收益数值稳定
    sec_log = np.log1p(sec_ret.fillna(0.0).astype("float64").clip(lower=-0.99)).cumsum()
    ret_5d = np.expm1(sec_log - sec_log.shift(5))
    ret_20d = np.expm1(sec_log - sec_log.shift(window))

    mkt_ret = rets_agg.mean(axis=1).astype("float64").fillna(0.0)  # 全市场等权
    mkt_log = np.log1p(mkt_ret.clip(lower=-0.99)).cumsum()
    mkt_ret_20d = np.expm1(mkt_log - mkt_log.shift(window))
    rel_20d = ret_20d.sub(mkt_ret_20d, axis=0)

    flow_5d = sec_mfv.rolling(5, min_periods=1).sum()
    amt_mean = sec_amount.rolling(window, min_periods=5).mean()
    flow_ratio = flow_5d.div(amt_mean.where(amt_mean > 0))

    return {
        "mode": mode,
        "window": window,
        "industries": list(sec_ret.columns),
        "name_map": name_map,
        "members_of": members_of,
        "n_members": n_members,
        # 行业级
        "limit_up_count_5d": limit_up_count_5d,
        "ret_5d": ret_5d,
        "ret_20d": ret_20d,
        "rel_20d": rel_20d,
        "flow_ratio": flow_ratio,
        "member_newhigh_ratio": member_newhigh_ratio,
        # 个股级
        "lim": lim,
        "lim_cnt_10d": lim_cnt_10d,
        "newhigh": newhigh,
    }


# ---------------------------------------------------------------------------
# 行业龙头得分
# ---------------------------------------------------------------------------

def _industry_scores_at(hist, pos):
    """内部：矩阵行位置 pos 处的行业龙头得分列表（降序）。"""
    if pos < hist["window"] + 5:
        return []
    n_members = hist["n_members"]
    keep = [ic for ic in hist["industries"]
            if n_members.get(ic, 0) >= _MIN_MEMBERS_SCORE]
    if not keep:
        return []

    comp = {
        "limit_up_count_5d": hist["limit_up_count_5d"].iloc[pos][keep],
        "rel_20d": hist["rel_20d"].iloc[pos][keep],
        "flow_ratio": hist["flow_ratio"].iloc[pos][keep],
        "newhigh_ratio": hist["member_newhigh_ratio"].iloc[pos][keep],
        "ret_5d": hist["ret_5d"].iloc[pos][keep],
    }
    score = sum(_IND_WEIGHTS[k] * _z(v) for k, v in comp.items())
    score = score.sort_values(ascending=False)

    ret_20d_row = hist["ret_20d"].iloc[pos]
    name_map = hist["name_map"]
    out = []
    for rank, ic in enumerate(score.index, start=1):
        out.append({
            "industry_code": str(ic),
            "industry_name": name_map.get(str(ic), str(ic)),
            "score": _jf(score[ic], 4),
            "rank": rank,
            "limit_up_count_5d": _ji(comp["limit_up_count_5d"].get(ic)),
            "rel_20d": _jf(comp["rel_20d"].get(ic)),
            "flow_ratio": _jf(comp["flow_ratio"].get(ic)),
            "newhigh_ratio": _jf(comp["newhigh_ratio"].get(ic)),
            "ret_5d": _jf(comp["ret_5d"].get(ic)),
            "ret_20d": _jf(ret_20d_row.get(ic)),
            "n_members": int(n_members.get(ic, 0)),
        })
    return out


def industry_leader_score(date=None):
    """某日行业龙头得分（成员<8的行业剔除后做横截面zscore加权），降序列表。"""
    hist = industry_metrics_history()
    panel = data.get_panel("stock")
    pos = _pos_of_date(panel.dates, date)
    return _industry_scores_at(hist, pos)


# ---------------------------------------------------------------------------
# 个股龙头得分
# ---------------------------------------------------------------------------

def _stock_scores_at(hist, panel, industry_code, pos, top=10):
    """内部：行位置 pos 处某行业内的个股龙头得分（降序，top=None 返回全部）。

    行内查询设计：先按行 iloc 切大矩阵（几行×全code，开销极小），再选成员列，
    避免对 6000+ 列的宽表做列切片拷贝——这是回测 480 次调用不超时的关键。
    """
    ic = str(industry_code)
    members = hist["members_of"].get(ic, [])
    if not members or pos < hist["window"] + 1:
        return []

    cadj = panel.close_adj
    c_now = cadj.iloc[pos][members]
    c_prev = cadj.iloc[pos - 20][members]
    ret_20d = (c_now.div(c_prev.where(c_prev > 0)) - 1.0).replace(
        [np.inf, -np.inf], np.nan)

    lo = max(0, pos - 4)
    amt_5d = panel.amount.iloc[lo:pos + 1][members].sum(min_count=1)

    lim_cnt = hist["lim_cnt_10d"].iloc[pos][members].astype("float64")
    nh = hist["newhigh"].iloc[pos][members].astype("float64")

    ind_ret20 = hist["ret_20d"][ic].iloc[pos] if ic in hist["ret_20d"].columns else np.nan
    excess = ret_20d - (ind_ret20 if np.isfinite(ind_ret20) else 0.0)

    valid = c_now.notna() & ret_20d.notna()
    q_ret = ret_20d.where(valid).rank(pct=True)
    q_amt = amt_5d.where(valid).rank(pct=True)
    # 行业内减常数不改变排序 -> q_ex 数值上等于 q_ret（见模块docstring口径说明）
    q_ex = excess.where(valid).rank(pct=True)

    score = (
        _STK_WEIGHTS["ret_20d_qtile"] * q_ret
        + _STK_WEIGHTS["limit_cnt"] * (lim_cnt.clip(upper=3.0) / 3.0)
        + _STK_WEIGHTS["amt_share_qtile"] * q_amt
        + _STK_WEIGHTS["newhigh"] * nh
        + _STK_WEIGHTS["excess_qtile"] * q_ex
    ).where(valid)

    # 连板（连续涨停天数，按本模块涨停口径）：取近30行涨停bool算尾部连续True
    slo = max(0, pos - 29)
    lim_arr = hist["lim"].iloc[slo:pos + 1][members].to_numpy()
    rev = lim_arr[::-1]
    not_lim = ~rev
    first_false = np.argmax(not_lim, axis=0)
    streak = np.where(not_lim.any(axis=0), first_false, rev.shape[0])
    streak_s = pd.Series(streak, index=members)

    close_row = panel.close.iloc[pos][members]
    amt_total = amt_5d.where(valid).sum()
    amt_share = amt_5d.div(amt_total if amt_total and amt_total > 0 else np.nan)

    order = score.dropna().sort_values(ascending=False).index
    if top is not None:
        order = order[:int(top)]

    out = []
    for rank, c in enumerate(order, start=1):
        out.append({
            "code": str(c),
            "name": panel.name_of(str(c)),
            "rank": rank,
            "score": _jf(score.get(c), 4),
            "close": _jf(close_row.get(c), 4),
            "ret_20d": _jf(ret_20d.get(c)),
            "ret_20d_qtile": _jf(q_ret.get(c), 4),
            "limit_cnt_10d": _ji(lim_cnt.get(c)),
            "amt_share_qtile": _jf(q_amt.get(c), 4),
            "amt_share": _jf(amt_share.get(c), 4),
            "is_newhigh": bool(nh.get(c, 0.0) >= 1.0),
            "excess_qtile": _jf(q_ex.get(c), 4),
            "streak": _ji(streak_s.get(c)),
        })
    return out


def stock_leader_score(industry_code, date=None, top=10):
    """行业内个股龙头得分（契约§38），降序 top 条。"""
    hist = industry_metrics_history()
    panel = data.get_panel("stock")
    pos = _pos_of_date(panel.dates, date)
    return _stock_scores_at(hist, panel, industry_code, pos, top=top)


# ---------------------------------------------------------------------------
# 今日候选快照
# ---------------------------------------------------------------------------

def _reason_tags(stk):
    """个股 reason_tags：命中的规则标签列表（契约给定文案）。"""
    tags = []
    if stk.get("rank") == 1:
        tags.append("行业第1")
    q = stk.get("ret_20d_qtile")
    if q is not None and q >= 0.95:
        tags.append("20日涨幅行业前5%")
    if (stk.get("limit_cnt_10d") or 0) >= 3:
        tags.append("近10日3次涨停")
    if stk.get("is_newhigh"):
        tags.append("创60日新高")
    return tags


def leader_candidates(date=None, top_ind=3, top_stock=3):
    """快照：top_ind 个龙头行业各取 top_stock 只龙头股（契约§38返回结构）。"""
    top_ind = max(int(top_ind), 1)
    top_stock = max(int(top_stock), 1)
    hist = industry_metrics_history()
    panel = data.get_panel("stock")
    pos = _pos_of_date(panel.dates, date)

    inds = _industry_scores_at(hist, pos)
    industries, flat = [], []
    for ind in inds[:top_ind]:
        leaders = _stock_scores_at(hist, panel, ind["industry_code"], pos, top=top_stock)
        item = dict(ind)
        item["leaders"] = leaders
        industries.append(item)
        for stk in leaders:
            flat.append({
                "code": stk["code"],
                "name": stk["name"],
                "industry_name": ind["industry_name"],
                "ind_rank": ind["rank"],
                "stock_rank": stk["rank"],
                "score": stk["score"],
                "close": stk["close"],
                "ret_20d": stk["ret_20d"],
                "streak": stk["streak"],
                "reason_tags": _reason_tags(stk),
            })
    return {
        "as_of": str(panel.dates[pos].date()),
        "mode": hist["mode"],
        "industries": industries,
        "flat": flat,
    }


# ---------------------------------------------------------------------------
# 月度胜率回测
# ---------------------------------------------------------------------------

def run_leader_backtest(start=None, end=None, top_ind=3, top_stock=3,
                        cost_bps=30.0, benchmark="equal"):
    """龙头战法月度回测（规则见模块 docstring），返回契约§38结构。

    每月首个交易日用截至上月末的数据选股，月首开盘买入（开盘涨停/停牌顺延该
    行业下一名候选），月末收盘卖出，个股收益扣双边成本；胜率给绝对/超额两口径。
    """
    top_ind = max(int(top_ind), 1)
    top_stock = max(int(top_stock), 1)
    cost = 2.0 * float(cost_bps) / 1e4          # 双边成本合计

    panel = data.get_panel("stock")
    hist = industry_metrics_history()
    dates = panel.dates
    codes = list(panel.close.columns)
    col_idx = {c: k for k, c in enumerate(codes)}

    start_ts = pd.to_datetime(str(start)) if start else None
    end_ts = pd.to_datetime(str(end)) if end else None

    # 月度分组：每月首/末交易日位置
    pos_s = pd.Series(np.arange(len(dates)), index=dates)
    g = pos_s.groupby(dates.to_period("M"))
    firsts, lasts = g.first(), g.last()

    exact, _ = _limit_levels(codes)
    exact_np = exact.to_numpy(dtype=np.float64)
    OP = panel.open_adj.to_numpy(dtype=np.float32, copy=False)
    CA = panel.close_adj.to_numpy(dtype=np.float32, copy=False)

    bench_daily, bench_label = qidx.benchmark_returns(benchmark, panel)
    # 等权基准同样受个别 ±Inf 异常收益污染，清洗+截断（日频等权|ret|>50%必为脏数据）
    bench_daily = (pd.to_numeric(bench_daily, errors="coerce")
                   .replace([np.inf, -np.inf], np.nan)
                   .clip(-0.5, 0.5)
                   .reindex(dates))

    months = []
    for per in firsts.index:
        fp, lp = int(firsts[per]), int(lasts[per])
        sig = fp - 1                       # 信号日=上月最后一个交易日
        if sig < _WARMUP:
            continue
        if start_ts is not None and dates[fp] < start_ts:
            continue
        if end_ts is not None and dates[fp] > end_ts:
            continue
        if end_ts is not None:
            # 区间尾部截断到 end 之前的最后一个交易日
            cap = int(dates.searchsorted(end_ts, side="right")) - 1
            lp = min(lp, cap)
        if lp <= fp - 1:
            continue

        inds = _industry_scores_at(hist, sig)
        picked = []
        for ind in inds[:top_ind]:
            cands = _stock_scores_at(hist, panel, ind["industry_code"], sig, top=None)
            got = 0
            for stk in cands:
                if got >= top_stock:
                    break
                k = col_idx.get(stk["code"])
                if k is None:
                    continue
                op = float(OP[fp, k])
                prev_c = float(CA[sig, k])
                if not np.isfinite(op) or op <= 0 or not np.isfinite(prev_c) or prev_c <= 0:
                    continue                                   # 月首停牌/无数据 -> 顺延
                if op / prev_c - 1.0 >= exact_np[k] * _LIMIT_SAFETY:
                    continue                                   # 开盘涨停买不进 -> 顺延
                seg = CA[fp:lp + 1, k]
                fin = np.isfinite(seg)
                if not fin.any():
                    continue
                sell_px = float(seg[fin][-1])                  # 月末停牌用月内最后有效收盘
                ret = sell_px / op - 1.0 - cost
                picked.append({
                    "code": stk["code"],
                    "name": stk["name"],
                    "industry_name": ind["industry_name"],
                    "ret": _jf(ret),
                })
                got += 1

        rets_valid = [p["ret"] for p in picked if p["ret"] is not None]
        m_ret = float(np.mean(rets_valid)) if rets_valid else 0.0
        b_seg = bench_daily.iloc[fp:lp + 1].fillna(0.0)
        b_ret = float((1.0 + b_seg).prod() - 1.0)
        months.append({
            "month": str(per),
            "stocks": picked,
            "ret": _jf(m_ret),
            "bench_ret": _jf(b_ret),
            "excess": _jf(m_ret - b_ret),
            "win": bool(m_ret > 0),
            "excess_win": bool(m_ret - b_ret > 0),
        })

    params = {
        "start": str(start) if start else None,
        "end": str(end) if end else None,
        "top_ind": top_ind, "top_stock": top_stock,
        "cost_bps": float(cost_bps), "benchmark": str(benchmark),
        "mode": hist["mode"],
    }
    if not months:
        return {"params": params, "benchmark_label": bench_label,
                "months": [], "stats": {"n_months": 0},
                "nav": {"months": [], "strategy": [], "benchmark": []}, "yearly": []}

    r = np.array([m["ret"] or 0.0 for m in months], dtype=np.float64)
    b = np.array([m["bench_ret"] or 0.0 for m in months], dtype=np.float64)
    ex = r - b
    n = len(r)

    nav = np.cumprod(1.0 + r)
    bnav = np.cumprod(1.0 + b)
    dd = nav / np.maximum.accumulate(nav) - 1.0

    ann_ret = float(nav[-1] ** (12.0 / n) - 1.0) if nav[-1] > 0 else None
    ann_bench = float(bnav[-1] ** (12.0 / n) - 1.0) if bnav[-1] > 0 else None
    best_i, worst_i = int(np.argmax(r)), int(np.argmin(r))

    stats = {
        "n_months": n,
        "win_rate": _jf(float((r > 0).mean())),
        "excess_win_rate": _jf(float((ex > 0).mean())),
        "avg_month_ret": _jf(float(r.mean())),
        "avg_excess": _jf(float(ex.mean())),
        "ann_ret": _jf(ann_ret),
        "ann_excess": _jf(None if ann_ret is None or ann_bench is None
                          else ann_ret - ann_bench),
        "max_dd": _jf(float(dd.min())),
        "best_month": {"month": months[best_i]["month"], "ret": _jf(r[best_i])},
        "worst_month": {"month": months[worst_i]["month"], "ret": _jf(r[worst_i])},
    }

    yearly = []
    ycur = None
    for i, m in enumerate(months):
        y = int(m["month"][:4])
        if ycur is None or y != ycur["year"]:
            ycur = {"year": y, "rets": [], "bens": []}
            yearly.append(ycur)
        ycur["rets"].append(r[i])
        ycur["bens"].append(b[i])
    yearly_out = []
    for yr in yearly:
        rr, bb = np.array(yr["rets"]), np.array(yr["bens"])
        yearly_out.append({
            "year": yr["year"],
            "n_months": len(rr),
            "win_rate": _jf(float((rr > 0).mean())),
            "avg_month_ret": _jf(float(rr.mean())),
            "excess": _jf(float(np.prod(1 + rr) - np.prod(1 + bb))),
        })

    return {
        "params": params,
        "benchmark_label": bench_label,
        "months": months,
        "stats": stats,
        "nav": {
            "months": [m["month"] for m in months],
            "strategy": [_jf(v, 4) for v in nav],
            "benchmark": [_jf(v, 4) for v in bnav],
        },
        "yearly": yearly_out,
    }
