# -*- coding: utf-8 -*-
"""
王绍涵因子：放量破位洗盘 → 一阳穿多线 → 首次回踩BBI → 主升浪 → 杀30日线 形态战法。
契约：ARCHITECTURE.md §45（形态数学定义）/ §46（接口）。

五阶段确定性状态机（严格只用截至当日的数据，无未来函数）：
  ①washout  日t：low < min(low[排除近5日后的前20日]) 且 volume>=1.0×vma20（破位不缩量），
            随后15日内 close 收复破位日 close 才确认为"假破位洗盘"（确认日进入阶段1，
            确认之前不计任何分——避免前视）；washout_low=破位日起15日窗口内最低low
            （随行情滚动更新至窗口结束）。
  ②pierce   放量洗盘破位日后的30个交易日内：昨收<max(MA5,10,20,30,60)、今收>全部五条MA、
            阳线ret>=4%、volume>=1.5×vma20 → 形态确立（阶段2，第一波）。
            回本目标价 target = 2×washout_low（操盘资金回本位）。
  ③bbi_touch pierce后曾连续>=5日 close>BBI，之后首个 low<=BBI 且 close>=0.97×BBI 的日子
            → 阶段3（主升浪临界，战法核心买点）。
  ④主升浪   ③之后 close>BBI 且 BBI 5日斜率>0 → 阶段4。
  ⑤杀30日线 ④之后 low<=MA30（从阶段高点回撤触及30日线）→ 阶段5（最后一波观察区）。
  失效      穿线后 close<washout_low，或穿线后 close连续10日<MA60 → 清零重置；
            穿线前 close<washout_low 视为"洗盘加深"，以今日为新破位日重启收复窗口。
            同一股票失效后可开启新一轮。

单股（stock_wshf_report，前复权）与宽表（wshf_wide，后复权）共用同一 _detect 状态机，
口径完全一致：前/后复权只差一个常数比例，形态所有比较与比率均不受影响。
"""

import threading
import time

import numpy as np
import pandas as pd

from qsys import data

__all__ = ["stock_wshf_report", "wshf_wide", "wide_events", "event_flags"]

# ---------------------------------------------------------------------------
# §45 形态参数（全部可调常量）
# ---------------------------------------------------------------------------

BREAK_WIN = 20          # 破位参照窗口：排除近 BREAK_EXCL 日后的前 BREAK_WIN 日最低 low
BREAK_EXCL = 5
WASHOUT_VOL_MULT = 1.0  # 破位日量能倍数（volume >= N×vma20）。
                        # 注：契约初值1.5在基准案例002747（缩量阴跌式破位，破位日量比仅1.02）
                        # 下无法识别，按验证要求调参至1.0（破位日量不低于20日均量）。
RECOVER_WIN = 15        # 破位后收复窗口（15日内 close 收复破位日 close，假破位确认）
WASHOUT_LOW_WIN = 15    # washout_low = 破位日起该窗口内最低 low
PIERCE_WIN = 30         # 一阳穿多线前N个交易日内必须出现放量洗盘破位
PIERCE_MIN_RET = 0.04   # 穿线日最小阳线涨幅
PIERCE_VOL_MULT = 1.5   # 穿线日放量倍数
MA_PERIODS = (5, 10, 20, 30, 60)
BBI_ABOVE_DAYS = 5      # ③前置：pierce 后曾连续>=N日 close>BBI
BBI_TOUCH_TOL = 0.97    # 踩BBI当日 close >= TOL×BBI（砸到但未跌穿站稳）
BBI_SLOPE_WIN = 5       # ④主升浪：BBI N日斜率>0
KILL_MA = 30            # ⑤触及的均线
INVALID_MA60_DAYS = 10  # 失效：close 连续 N 日 < MA60
TARGET_MULT = 2.0       # 回本位 = N × washout_low
VMA_WIN = 20            # 量能均线窗口

# wshf_wide 连续打分参数（§46）
SCORE_WASHOUT_W, SCORE_WASHOUT_HL = 1.0, 20.0   # washout确认 权重 / 半衰期(日)
SCORE_PIERCE_W, SCORE_PIERCE_HL = 1.5, 10.0     # pierce 权重 / 半衰期(日)
SCORE_TOUCH_W, SCORE_TOUCH_DAYS = 2.5, 3        # ③首踩BBI 权重 / 近N日内(含当日)
SCORE_TREND_W = 0.5                             # close>BBI 且 BBI 5日斜率>0
SCORE_UPSIDE_W = 0.5                            # ×clip(target/close-1, 0, 1)

# 单股报告的指标预热行数（MA60/vma20/破位窗口等收敛所需）
_WARMUP = 150

DISCLAIMER = "形态识别为规则化历史统计，仅供研究参考，不构成投资建议"
ADVICE_NOTE = ("阶段③首次回踩BBI为该战法定义的主升浪临界买点；第一波目标为回本位=2×形态低点，"
               "第一波通常不回头；跌破形态低点或连续10日收于MA60下方则形态失效")

STAGE_INFO = {
    0: ("无形态", "未检测到有效的放量洗盘形态"),
    1: ("①洗盘确认", "放量破位后15日内收复破位日收盘；仅破位后30个交易日内出现穿线才有效"),
    2: ("②一阳穿多线", "形态确立，第一波拉升中：目标回本位=2×形态低点，通常不回头"),
    3: ("③首踩BBI·临界", "主升浪临界买点：砸到BBI未跌穿站稳（战法核心买点）"),
    4: ("④主升浪", "站上BBI且BBI五日斜率向上，主升浪进行中"),
    5: ("⑤杀30日线", "从阶段高点回撤触及30日线，最后一波观察区"),
}


# ---------------------------------------------------------------------------
# 核心状态机（单股与宽表共用；沿时间轴单层循环，循环体内全列向量化）
# ---------------------------------------------------------------------------

def _detect(close, low, high, volume):
    """五阶段形态状态机。

    入参为同形状的宽 DataFrame（index=date 升序, columns=code；单股时为1列），
    价格须为同一复权口径（qfq 或 hfq 均可，比较/比率不受常数比例影响）。

    返回 dict[str, np.ndarray]（全部 T×N）：
      stage(int8 0..5) / pierce / touch / target_hit / woconf / invalid (bool 当日事件)
      woidx / pidx / tidx (int 事件在时间轴上的行号，无=-1，仅形态存续期间有值)
      wolow / whigh (float32 形态低点 / 阶段高点，仅存续期间有值)
      score(float32 §46 连续打分)
    """
    T, N = close.shape
    it = np.int16 if T < 32000 else np.int32

    # ---- 预计算（rolling 全部向量化，转 numpy 后释放中间 DataFrame）----
    maxma = None
    ma30 = ma60 = None
    for p in MA_PERIODS:
        m = close.rolling(p, min_periods=p).mean().to_numpy(dtype=np.float32)
        maxma = m if maxma is None else np.maximum(maxma, m)  # 任一MA缺失→NaN（须全部存在）
        if p == KILL_MA:
            ma30 = m
        if p == MA_PERIODS[-1]:
            ma60 = m
    bbi_df = (close.rolling(3).mean() + close.rolling(6).mean()
              + close.rolling(12).mean() + close.rolling(24).mean()) / 4.0
    BBI = bbi_df.to_numpy(dtype=np.float32)
    SLOPE = (bbi_df > bbi_df.shift(BBI_SLOPE_WIN)).to_numpy()  # BBI 5日斜率>0
    del bbi_df
    vma = volume.rolling(VMA_WIN, min_periods=max(5, VMA_WIN // 2)).mean()
    VR = volume.div(vma.where(vma > 0)).to_numpy(dtype=np.float32)  # 量比
    del vma
    PLOW = (low.shift(BREAK_EXCL).rolling(BREAK_WIN, min_periods=BREAK_WIN).min()
            .to_numpy(dtype=np.float32))                            # 排除近5日的前20日最低
    RET = close.pct_change(fill_method=None).to_numpy(dtype=np.float32)
    C = close.to_numpy(dtype=np.float32)
    L = low.to_numpy(dtype=np.float32)
    H = high.to_numpy(dtype=np.float32)

    # ---- 每列状态 ----
    stage = np.zeros(N, dtype=np.int8)
    pending = np.zeros(N, dtype=bool)             # 破位已现，等待15日内收复确认
    pend_bidx = np.full(N, -1, dtype=np.int32)    # 破位日行号
    pend_bclose = np.full(N, np.nan, dtype=np.float32)
    pend_min = np.full(N, np.nan, dtype=np.float32)
    wo_bidx = np.full(N, -1, dtype=np.int32)      # 已确认形态的破位日
    wo_cidx = np.full(N, -1, dtype=np.int32)      # 收复确认日
    wo_low = np.full(N, np.nan, dtype=np.float32)
    p_idx = np.full(N, -1, dtype=np.int32)        # 穿线日
    t_idx = np.full(N, -1, dtype=np.int32)        # 首踩BBI日
    consec = np.zeros(N, dtype=np.int32)          # pierce 后 close>BBI 连续天数
    qualified = np.zeros(N, dtype=bool)           # 已满足"曾连续>=5日 close>BBI"
    wave_high = np.full(N, np.nan, dtype=np.float32)
    below60 = np.zeros(N, dtype=np.int32)         # 形态期间 close<MA60 连续天数
    target_reached = np.zeros(N, dtype=bool)      # 每轮形态的2×洗盘低点目标只触发一次

    def _reset(m):
        stage[m] = 0
        wo_bidx[m] = -1
        wo_cidx[m] = -1
        wo_low[m] = np.nan
        p_idx[m] = -1
        t_idx[m] = -1
        consec[m] = 0
        qualified[m] = False
        wave_high[m] = np.nan
        below60[m] = 0
        target_reached[m] = False

    # ---- 输出 ----
    out = {
        "stage": np.zeros((T, N), dtype=np.int8),
        "pierce": np.zeros((T, N), dtype=bool),
        "touch": np.zeros((T, N), dtype=bool),
        "target_hit": np.zeros((T, N), dtype=bool),
        "woconf": np.zeros((T, N), dtype=bool),
        "invalid": np.zeros((T, N), dtype=bool),
        "woidx": np.full((T, N), -1, dtype=it),
        "pidx": np.full((T, N), -1, dtype=it),
        "tidx": np.full((T, N), -1, dtype=it),
        "wolow": np.full((T, N), np.nan, dtype=np.float32),
        "whigh": np.full((T, N), np.nan, dtype=np.float32),
        "score": np.zeros((T, N), dtype=np.float32),
    }

    for t in range(T):
        c, l, h = C[t], L[t], H[t]
        valid = np.isfinite(c) & np.isfinite(l)
        bbi_t = BBI[t]
        ma60_t = ma60[t]

        # --- washout_low 在破位日起15日窗口内滚动更新（先于失效判定：窗口内新低
        #     属于洗盘的一部分，更新后 wo_low<=low<=close，窗口期内不会误判失效） ---
        m = (stage > 0) & valid & (t <= wo_bidx + WASHOUT_LOW_WIN)
        wo_low = np.where(m, np.fmin(wo_low, l), wo_low)

        # --- 失效 / 洗盘加深 判定（形态存续期间；停牌日冻结不判） ---
        # close<washout_low：穿线后(stage>=2)为硬失效；穿线前(stage==1)视为
        #   "洗盘加深"——同一轮洗盘的更深破位，重启 pending（破位日=今日，须再次
        #   在15日内收复今日close，量能条件豁免：价格已在形态低点下方）。
        # 连续10日<MA60：仅 stage>=2 生效——①阶段价格本就在均线系统下方等待穿线
        #   （当前给了30日穿线窗口），若此时套用会使形态几乎必死。
        act = stage > 0
        m60 = (stage >= 2) & valid & np.isfinite(ma60_t)
        below60 = np.where(m60, np.where(c < ma60_t, below60 + 1, 0), below60)
        brk_price = valid & np.isfinite(wo_low) & (c < wo_low)
        inv = act & ((brk_price & (stage >= 2)) | (below60 >= INVALID_MA60_DAYS))
        demote = (stage == 1) & brk_price
        out["invalid"][t] = inv
        if inv.any():
            _reset(inv)
        if demote.any():
            _reset(demote)
            pending[demote] = True
            pend_bidx[demote] = t
            pend_bclose[demote] = c[demote]
            pend_min[demote] = l[demote]

        # --- 阶段推进（先算所有转移条件，再统一落地，避免同日连跳） ---
        s45 = (stage == 4) & valid & np.isfinite(ma30[t]) & (l <= ma30[t])
        s34 = (stage == 3) & valid & np.isfinite(bbi_t) & (c > bbi_t) & SLOPE[t]
        # ③：用"昨日为止"的 qualified 状态（连续5日站上BBI须先于回踩完成）
        s23 = ((stage == 2) & valid & qualified & np.isfinite(bbi_t)
               & (l <= bbi_t) & (c >= BBI_TOUCH_TOL * bbi_t))
        in2 = (stage == 2) & valid & np.isfinite(bbi_t)
        consec = np.where(in2, np.where(c > bbi_t, consec + 1, 0), consec)
        qualified = qualified | (consec >= BBI_ABOVE_DAYS)
        if t >= 1:
            pmax, pc = maxma[t - 1], C[t - 1]
            s12 = ((stage == 1) & valid
                   & np.isfinite(pmax) & (pc < pmax)          # 昨收 < max(MA5..60)
                   & np.isfinite(maxma[t]) & (c > maxma[t])   # 今收 > 全部五条MA
                   & (RET[t] >= PIERCE_MIN_RET)               # 阳线 >= 4%
                   & (VR[t] >= PIERCE_VOL_MULT)               # 放量
                   & ((t - wo_bidx) <= PIERCE_WIN))           # 破位日后30日内
        else:
            s12 = np.zeros(N, dtype=bool)

        stage[s45] = 5
        stage[s34] = 4
        stage[s23] = 3
        t_idx[s23] = t
        stage[s12] = 2
        p_idx[s12] = t
        consec[s12] = 0     # 连续站上BBI从 pierce 次日起算（严格"pierce后"，防误判）
        qualified[s12] = False
        t_idx[s12] = -1
        wave_high[s12] = h[s12]

        # 穿线后首次触及“回本位=2×洗盘低点”；盘中最高价触及即记事件。
        target_hit = (
            (stage >= 2) & ~target_reached & valid
            & np.isfinite(h) & np.isfinite(wo_low)
            & (h >= TARGET_MULT * wo_low)
        )
        target_reached |= target_hit

        # 30日内未出现穿线 → 静默重置（非失效）
        tmo = (stage == 1) & ((t - wo_bidx) > PIERCE_WIN)
        if tmo.any():
            _reset(tmo)

        # 阶段高点（pierce 起持续跟踪）
        m = (stage >= 2) & np.isfinite(h)
        wave_high = np.where(m, np.fmax(wave_high, h), wave_high)

        # --- 洗盘破位 pending：先更新最低 → 判收复 → 判超时 → 收新破位 ---
        pm = pending & valid
        pend_min = np.where(pm, np.fmin(pend_min, l), pend_min)
        rec = pm & (stage == 0) & (t > pend_bidx) & (c >= pend_bclose)
        if rec.any():
            stage[rec] = 1
            wo_bidx[rec] = pend_bidx[rec]
            wo_cidx[rec] = t
            wo_low[rec] = pend_min[rec]
            p_idx[rec] = -1
            t_idx[rec] = -1
            consec[rec] = 0
            qualified[rec] = False
            wave_high[rec] = np.nan
            below60[rec] = 0
            pending[rec] = False
        pending[pending & ((t - pend_bidx) >= RECOVER_WIN)] = False
        nb = ((stage == 0) & valid & np.isfinite(PLOW[t]) & (l < PLOW[t])
              & (VR[t] >= WASHOUT_VOL_MULT))       # 更深的新破位会重启 pending 窗口
        if nb.any():
            pending[nb] = True
            pend_bidx[nb] = t
            pend_bclose[nb] = c[nb]
            pend_min[nb] = l[nb]

        # --- 输出快照 ---
        act = stage > 0
        out["stage"][t] = stage
        out["pierce"][t] = s12
        out["touch"][t] = s23
        out["target_hit"][t] = target_hit
        out["woconf"][t] = rec
        out["woidx"][t] = np.where(act, wo_bidx, -1)
        out["pidx"][t] = np.where(act, p_idx, -1)
        out["tidx"][t] = np.where(act, t_idx, -1)
        out["wolow"][t] = np.where(act, wo_low, np.nan)
        out["whigh"][t] = np.where(act, wave_high, np.nan)

        # --- §46 连续打分 ---
        sc = np.zeros(N, dtype=np.float32)
        dt_wo = np.maximum(t - wo_cidx, 0).astype(np.float32)
        sc += np.where(act, SCORE_WASHOUT_W * np.exp2(-dt_wo / SCORE_WASHOUT_HL), 0.0)
        hp = act & (p_idx >= 0)
        dt_p = np.maximum(t - p_idx, 0).astype(np.float32)
        sc += np.where(hp, SCORE_PIERCE_W * np.exp2(-dt_p / SCORE_PIERCE_HL), 0.0)
        sc += np.where(act & (t_idx >= 0) & ((t - t_idx) < SCORE_TOUCH_DAYS),
                       SCORE_TOUCH_W, 0.0)
        trend = hp & valid & np.isfinite(bbi_t) & (c > bbi_t) & SLOPE[t]
        sc += np.where(trend, SCORE_TREND_W, 0.0)
        with np.errstate(invalid="ignore", divide="ignore"):
            ups = TARGET_MULT * wo_low / np.where(c > 0, c, np.nan) - 1.0
        sc += np.where(act & np.isfinite(ups),
                       SCORE_UPSIDE_W * np.clip(ups, 0.0, 1.0), 0.0).astype(np.float32)
        out["score"][t] = sc

    return out


# ---------------------------------------------------------------------------
# 全市场宽表（因子 + screener 复用同一事件矩阵，进程内缓存）
# ---------------------------------------------------------------------------

_wide_lock = threading.Lock()
_wide_cache = {"key": None, "events": None}


def wide_events(panel=None):
    """全市场形态事件矩阵（dict of DataFrame，date×code）。

    keys: score / pierce / touch / stage / wolow(后复权) / woidx / pidx
    （woidx/pidx 为事件在 panel.dates 上的行号，-1=无）。
    结果按 panel(起止日,列数) 缓存，screener 与因子共享同一次计算。
    """
    if panel is None:
        panel = data.get_panel("stock")
    key = (str(panel.dates[0]), str(panel.dates[-1]), len(panel.codes))
    with _wide_lock:
        if _wide_cache["key"] == key and _wide_cache["events"] is not None:
            return _wide_cache["events"]
        t0 = time.time()
        close = panel.close_adj
        low = panel.low * panel.factor
        high = panel.high * panel.factor
        out = _detect(close, low, high, panel.volume)
        idx, cols = close.index, close.columns
        ev = {k: pd.DataFrame(out[k], index=idx, columns=cols)
              for k in ("score", "pierce", "touch", "target_hit",
                        "stage", "wolow", "woidx", "pidx")}
        ev["elapsed"] = round(time.time() - t0, 2)
        _wide_cache["key"] = key
        _wide_cache["events"] = ev
        return ev


def wshf_wide(panel):
    """§46 宽表因子值（DataFrame: date×code, float32）。供 @factor 注册与 screener 复用。"""
    return wide_events(panel)["score"]


# ---------------------------------------------------------------------------
# 单标的事件旗标（signals.py wshf_stage 规则的历史回放用）
# ---------------------------------------------------------------------------

def event_flags(df):
    """单标的形态事件旗标（与宽表同一状态机，口径一致）。

    df：单标的日K DataFrame（index=DatetimeIndex 升序，含 close/low/high/volume）。
    返回 DataFrame(index=df.index)，bool 列：
      pierce        当日一阳穿多线
      touch_recent  当日处于③首踩BBI或其后2日内
      invalid       当日触发形态失效
    """
    out = _detect(df[["close"]], df[["low"]], df[["high"]], df[["volume"]])
    tpos = np.arange(len(df)).reshape(-1, 1)
    tidx = out["tidx"]
    touch_recent = (tidx >= 0) & ((tpos - tidx) < SCORE_TOUCH_DAYS)
    return pd.DataFrame(
        {
            "pierce": out["pierce"][:, 0],
            "touch_recent": touch_recent[:, 0],
            "invalid": out["invalid"][:, 0],
        },
        index=df.index,
    )


# ---------------------------------------------------------------------------
# 单股形态阶段报告（个股页卡片 / GET /api/wshf/{code}）
# ---------------------------------------------------------------------------

_names_cache = {"ts": 0.0, "map": {}}


def _name_of(code):
    now = time.time()
    if now - _names_cache["ts"] > 600 or not _names_cache["map"]:
        try:
            df = data.list_codes("all")
            _names_cache["map"] = dict(zip(df["code"], df["name"]))
            _names_cache["ts"] = now
        except Exception:
            pass
    return _names_cache["map"].get(code, "") or ""


def _rnd(v, d=4):
    if v is None:
        return None
    try:
        v = float(v)
    except (TypeError, ValueError):
        return None
    return round(v, d) if np.isfinite(v) else None


def stock_wshf_report(code, lookback=500):
    """单股王绍涵形态阶段报告（契约§46）。数据不足/标的缺失时 raise ValueError。"""
    lookback = max(60, int(lookback))
    df = data.load_kline(code, adjust="qfq")
    if df is None or len(df) == 0:
        raise ValueError(f"标的 {code} 无K线数据")
    df = df[df["close"].notna()]
    if len(df) < 70:
        raise ValueError(f"标的 {code} K线不足70根，无法识别形态")
    df = df.iloc[-(lookback + _WARMUP):]

    out = _detect(df[["close"]], df[["low"]], df[["high"]], df[["volume"]])
    dates = df.index
    T = len(dates)
    closes = df["close"].to_numpy(dtype=np.float64)
    lows = df["low"].to_numpy(dtype=np.float64)

    stage = int(out["stage"][-1, 0])
    woidx = int(out["woidx"][-1, 0])
    pidx = int(out["pidx"][-1, 0])
    tidx = int(out["tidx"][-1, 0])
    wolow = float(out["wolow"][-1, 0])
    whigh = float(out["whigh"][-1, 0])

    # 形态失效：仅当"最近一轮形态"以失效收场（其后无新一轮确认）时报告
    invalidated, invalid_date = False, None
    if stage == 0:
        inv_days = np.nonzero(out["invalid"][:, 0])[0]
        conf_days = np.nonzero(out["woconf"][:, 0])[0]
        if len(inv_days) and (not len(conf_days) or conf_days[-1] < inv_days[-1]):
            k = int(inv_days[-1])
            invalidated = True
            invalid_date = str(dates[k].date())
            if k >= 1:  # 失效前一日的形态快照
                woidx = int(out["woidx"][k - 1, 0])
                pidx = int(out["pidx"][k - 1, 0])
                tidx = int(out["tidx"][k - 1, 0])
                wolow = float(out["wolow"][k - 1, 0])
                whigh = float(out["whigh"][k - 1, 0])

    # BBI 校验证据（用户强化要求）：标准公式 (MA3+MA6+MA12+MA24)/4，与报告同为前复权口径
    cs = df["close"]
    bbi_series = (cs.rolling(3).mean() + cs.rolling(6).mean()
                  + cs.rolling(12).mean() + cs.rolling(24).mean()) / 4.0
    bbi_at_touch = float(bbi_series.iloc[tidx]) if tidx >= 0 else None
    days_above = None
    if tidx >= 0 and 0 <= pidx < tidx:
        above = (cs > bbi_series).to_numpy()[pidx + 1:tidx]  # pierce次日起、回踩日前
        run = best = 0
        for a in above:
            run = run + 1 if a else 0
            best = max(best, run)
        days_above = int(best)  # 回踩前曾达到的最长连续 close>BBI 天数（须>=5才允许判③）

    events = {
        "washout_date": str(dates[woidx].date()) if woidx >= 0 else None,
        "washout_low": _rnd(wolow, 3),
        "pierce_date": str(dates[pidx].date()) if pidx >= 0 else None,
        "pierce_price": _rnd(closes[pidx], 3) if pidx >= 0 else None,
        "bbi_touch_date": str(dates[tidx].date()) if tidx >= 0 else None,
        "bbi_value_at_touch": _rnd(bbi_at_touch, 3),
        "close_at_touch": _rnd(closes[tidx], 3) if tidx >= 0 else None,
        "days_above_bbi_before_touch": days_above,
        "wave_high": _rnd(whigh, 3),
        "invalidated": bool(invalidated),
        "invalid_date": invalid_date,
    }

    last_close = float(closes[-1])
    target = TARGET_MULT * wolow if np.isfinite(wolow) else None
    upside = (target / last_close - 1.0) if (target and stage > 0 and last_close > 0) else None

    # 图表标记：窗口内所有轮次的 洗(破位日)/穿/踩（同一股票可多轮）
    start_i = max(0, T - lookback)
    markers = []
    for t in np.nonzero(out["woconf"][:, 0])[0]:
        b = int(out["woidx"][t, 0])
        if b >= start_i:
            markers.append({"date": str(dates[b].date()), "kind": "washout",
                            "price": _rnd(lows[b], 3), "label": "洗"})
    for t in np.nonzero(out["pierce"][:, 0])[0]:
        if t >= start_i:
            markers.append({"date": str(dates[t].date()), "kind": "pierce",
                            "price": _rnd(closes[t], 3), "label": "穿"})
    for t in np.nonzero(out["touch"][:, 0])[0]:
        if t >= start_i:
            markers.append({"date": str(dates[t].date()), "kind": "bbi_touch",
                            "price": _rnd(lows[t], 3), "label": "踩"})
    for t in np.nonzero(out["target_hit"][:, 0])[0]:
        if t >= start_i:
            target_price = TARGET_MULT * float(out["wolow"][t, 0])
            markers.append({"date": str(dates[t].date()), "kind": "target_hit",
                            "price": _rnd(target_price, 3), "label": "倍"})
    markers.sort(key=lambda m: m["date"])

    lines = []
    if stage > 0 and target is not None:
        lines.append({"price": _rnd(target, 3), "label": "回本位(2×低点)", "kind": "target"})
        lines.append({"price": _rnd(wolow, 3), "label": "形态低点", "kind": "floor"})

    stage_name, stage_desc = STAGE_INFO[stage]
    if invalidated:
        stage_desc = (f"前一形态已于 {invalid_date} 失效"
                      "（跌破形态低点或连续10日收于MA60下方），等待新一轮放量洗盘")

    return {
        "code": code,
        "name": _name_of(code),
        "as_of": str(dates[-1].date()),
        "stage": stage,
        "stage_name": stage_name,
        "stage_desc": stage_desc,
        "events": events,
        "target_2x": _rnd(target, 3),
        "upside_to_target": _rnd(upside, 4),
        "markers": markers,
        "lines": lines,
        "advice_note": ADVICE_NOTE,
        "disclaimer": DISCLAIMER,
    }
