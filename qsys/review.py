# -*- coding: utf-8 -*-
"""
机构级每日复盘模块（ARCHITECTURE.md 第37节 v5 契约）。

market_review(date=None, force=False) 签名/缓存模式与 v2 完全一致
（daily_pipeline 依赖），返回结构升级为机构交易员复盘框架：

- sentiment      情绪温度计（保留 v2 全部字段）+ 情绪周期判定 + 涨停溢价/晋级率
- sentiment_series 近20日情绪分/涨停溢价/涨停家数时序
- main_lines     主线板块 top5（涨停聚集 + 5日涨幅 + 资金流综合排序）
- ladder         涨停梯队（新增 industry_name）
- lhb_insight    龙虎榜透视（净买入 top / 机构动向；extras 无数据 → null）
- margin_trend   两融余额近20日（沪深合计；无数据 → null）
- style_compass  风格罗盘（市值三分组等权收益 + 行业涨跌 top/bottom）
- watch_tomorrow 明日关注（主线龙头 / 首板卡位 / 放量突破，≤15条）

情绪周期规则（优先级：冰点 > 退潮 > 高潮 > 启动 > 发酵）：
- 冰点期：涨停数处近20日20%分位以下 且 涨停溢价<0
- 退潮期：涨停溢价<0 或 (炸板率>0.4 且 涨停数较5日前下降)
- 高潮期：最高连板>=5 且 涨停数处近20日80%分位以上 且 涨停溢价>0.01
- 启动期：涨停溢价由负转正 且 涨停数回升 且 最高连板<=3
- 其余：发酵期

结果缓存 data/review/{date}.json，结果带 "schema":2；旧缓存无 schema
字段视为过期强制重算。涨停/炸板判定与 v2 同口径：涨停=涨幅达板别近似
触发线且收盘=最高（主板9.8%/创业科创19.8%/北交29%），炸板=盘中触线未封。
"""

import json
from pathlib import Path

import numpy as np
import pandas as pd

from qsys import data
from qsys import factor as qfactor
from qsys import sector as qsector

# 缓存目录（模块自行 mkdir）
CACHE_DIR = data.DATA_ROOT / "review"

# 结果结构版本：缓存中 schema != _SCHEMA 视为过期
_SCHEMA = 3

# 分位数回看窗口 / 情绪分时序长度
_PCTILE_WINDOW = 250
_SERIES_DAYS = 20
# 计算窗口：分位窗口 + 时序长度 + 余量（连板计数也在该窗口内）
_TAIL = _PCTILE_WINDOW + _SERIES_DAYS + 5

_NOTES = [
    "涨停/跌停/炸板为日线近似判定（板别阈值：主板10%/创业科创20%/北交30%，触发线9.8%/19.8%/29%）",
    "情绪分=涨停数近250日分位×40% + 涨跌家数比分位×30% + 总成交额分位×30%",
    "涨停溢价=昨日涨停股今日平均收益；晋级率=昨日N板股今日继续涨停占比（均基于近似涨停判定）",
    "主线板块=近1日涨停家数+5日涨幅+资金流强度综合排序；风格罗盘市值分组用财报总股本近似",
]


def _jf(v, nd=6):
    """JSON 安全 float：NaN/Inf/异常 -> None，其余 round(nd)。"""
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    if not np.isfinite(f):
        return None
    return round(f, nd)


def _limit_trigger(codes):
    """按代码前缀分板别的涨跌停近似触发线（Series，index=code）。

    60/00主板 9.8%、30/68创业科创 19.8%、8/4北交 29%（与 screener 同口径）。
    """
    trig = []
    for c in codes:
        s = str(c)
        if s.startswith(("30", "68")):
            trig.append(0.198)
        elif s.startswith(("8", "4")):
            trig.append(0.290)
        else:
            trig.append(0.098)
    return pd.Series(trig, index=pd.Index(codes))


def _resolve_date(panel, date):
    """入参日期 → panel 实际交易日（<=date 的最后一个）。先 str() 再 to_datetime。"""
    dates = panel.dates
    if len(dates) == 0:
        raise ValueError("panel 无数据，请先构建 panel")
    if date is None or str(date).strip() == "":
        return dates[-1]
    ts = pd.to_datetime(str(date).strip())
    valid = dates[dates <= ts]
    if len(valid) == 0:
        raise ValueError(f"日期 {date} 早于 panel 起始日 {dates[0].date()}")
    return valid[-1]


def _rolling_pctile(s, window=_PCTILE_WINDOW):
    """序列每个点在其近 window 日窗口内的分位（0-1）。"""
    return s.rolling(window, min_periods=60).rank(pct=True)


def _zscore(s):
    """截面 zscore（Series），std 退化时全 0，clip ±3。"""
    s = s.astype("float64")
    sd = s.std()
    if not np.isfinite(sd) or sd <= 0:
        return pd.Series(0.0, index=s.index)
    return ((s - s.mean()) / sd).clip(-3.0, 3.0).fillna(0.0)


def _industry_context(panel, codes):
    """行业分组上下文：(grp, name_map, members_of, ind_of_code, mode)。

    行业 mapping 无数据时 board fallback；成员<5只的板块剔除
    （口径与 qsys.sector 一致）。失败返回 None。
    """
    mapping = qsector.load_industry_mapping()
    mode = "industry"
    if mapping is None:
        mapping = qsector.board_fallback_mapping(codes)
        mode = "board_fallback"
    col_set = set(str(c) for c in codes)
    mapping = mapping[mapping["code"].astype(str).isin(col_set)]
    mapping = mapping.drop_duplicates(subset=["code"], keep="first")
    counts = mapping.groupby("industry_code")["code"].size()
    keep = counts[counts >= 5].index
    mapping = mapping[mapping["industry_code"].isin(keep)]
    if len(mapping) == 0:
        return None
    m_codes = mapping["code"].astype(str).tolist()
    grp = pd.Series(mapping["industry_code"].astype(str).values, index=m_codes)
    dedup = mapping.drop_duplicates(subset=["industry_code"], keep="first")
    name_map = dict(zip(dedup["industry_code"].astype(str),
                        dedup["industry_name"].astype(str)))
    members_of = {str(ic): g["code"].astype(str).tolist()
                  for ic, g in mapping.groupby("industry_code")}
    ind_of_code = dict(zip(m_codes, mapping["industry_name"].astype(str)))
    return {"grp": grp, "name_map": name_map, "members_of": members_of,
            "ind_of_code": ind_of_code, "mode": mode}


# ---------------------------------------------------------------------------
# 情绪周期判定
# ---------------------------------------------------------------------------

def _cycle_stage(prem, prem_prev, lu_pct20, lu_now, lu_prev, lu_5ago,
                 broken_rate, max_streak):
    """情绪周期规则判定 → (stage, evidence 2-4条人话)。

    优先级：冰点 > 退潮 > 高潮 > 启动 > 发酵（契约第37节）。
    """
    def _has(v):
        return v is not None and np.isfinite(v)

    pct_txt = f"{lu_pct20 * 100:.0f}%" if _has(lu_pct20) else "未知"
    prem_txt = f"{prem * 100:+.1f}%" if _has(prem) else "无样本"

    stage = "发酵期"
    lead = None
    if _has(lu_pct20) and lu_pct20 <= 0.2 and _has(prem) and prem < 0:
        stage = "冰点期"
        lead = f"涨停仅{lu_now}家（近20日{pct_txt}分位），溢价{prem_txt}，赚钱效应冻结"
    elif (_has(prem) and prem < 0) or (
            _has(broken_rate) and broken_rate > 0.4 and lu_now < lu_5ago):
        stage = "退潮期"
        if _has(prem) and prem < 0:
            lead = f"涨停溢价{prem_txt}，昨日打板今日平均亏钱，接力风险大"
        else:
            lead = (f"炸板率{broken_rate * 100:.0f}%且涨停数较5日前缩减"
                    f"（{lu_5ago}→{lu_now}家），分歧转一致向下")
    elif (max_streak >= 5 and _has(lu_pct20) and lu_pct20 >= 0.8
          and _has(prem) and prem > 0.01):
        stage = "高潮期"
        lead = f"最高{max_streak}连板打开空间，涨停{lu_now}家处近20日{pct_txt}分位高位"
    elif (_has(prem) and _has(prem_prev) and prem_prev < 0 and prem > 0
          and lu_now > lu_prev and max_streak <= 3):
        stage = "启动期"
        lead = f"涨停溢价由负转正（{prem_txt}），涨停家数回升（{lu_prev}→{lu_now}家）"

    evidence = []
    if lead:
        evidence.append(lead)
    evidence.append(f"今日涨停{lu_now}家，处近20日{pct_txt}分位，最高{max_streak}连板")
    if lead is None or "溢价" not in lead:
        if _has(prem):
            feel = "打板有肉" if prem > 0.01 else ("小赚" if prem > 0 else "亏钱")
            evidence.append(f"涨停溢价{prem_txt}（昨日涨停股今日平均收益），{feel}")
        else:
            evidence.append("昨日无涨停样本，溢价不可测")
    if _has(broken_rate) and broken_rate > 0.3 and (lead is None or "炸板" not in lead):
        evidence.append(f"炸板率{broken_rate * 100:.0f}%，封板分歧明显")
    if stage == "发酵期":
        evidence.append("赚钱效应尚在但未过热，题材轮动发酵阶段")
    return stage, evidence[:4]


# ---------------------------------------------------------------------------
# 主线板块
# ---------------------------------------------------------------------------

def _main_lines(panel, ctx, limit_up_b, streak_last, ret, amount,
                close, high, low, top_n=5):
    """主线板块 top5：近1日涨停家数 + 5日涨幅 + 资金流强度综合排序。"""
    grp = ctx["grp"]
    cols = list(grp.index)
    name_map = ctx["name_map"]
    members_of = ctx["members_of"]

    lu = limit_up_b[cols]
    # 日期×板块 涨停家数矩阵（days_as_leader 用全窗口）
    lu_by_ind = lu.T.groupby(grp).sum().T
    lu_today = lu_by_ind.iloc[-1]
    # 近5日板块内涨停家数（去重：一只股票只算一家）
    lu_5d = lu.iloc[-5:].any().groupby(grp).sum()

    # 板块5日等权累计涨幅
    sec_ret = ret[cols].T.groupby(grp).mean().T
    ret_5d = (1.0 + sec_ret.iloc[-5:].fillna(0.0)).prod() - 1.0

    # 资金流强度（同 sector 定义：5日净流入 / 20日板块日均成交额）
    t25 = 25
    _, mfv = qsector._clv_mfv(close[cols].iloc[-t25:], high[cols].iloc[-t25:],
                              low[cols].iloc[-t25:], amount[cols].iloc[-t25:])
    flow_5d = mfv.iloc[-5:].sum(min_count=1).groupby(grp).sum(min_count=1)
    sec_amt = amount[cols].iloc[-20:].T.groupby(grp).sum(min_count=1).T
    amt_mean20 = sec_amt.mean()
    flow_ratio = flow_5d.div(amt_mean20.where(amt_mean20 > 0))

    # days_as_leader：作为「当日涨停数最多板块」的连续天数（截至今日）
    vals = lu_by_ind.to_numpy()
    ind_cols = list(lu_by_ind.columns)
    top_of_day = []
    for i in range(vals.shape[0]):
        row = vals[i]
        mx = row.max() if row.size else 0
        top_of_day.append(ind_cols[int(row.argmax())] if mx > 0 else None)

    def _days_as_leader(ic):
        n = 0
        for t in reversed(top_of_day):
            if t == ic:
                n += 1
            else:
                break
        return n

    # 综合排序：z(今日涨停家数)+z(5日涨幅)+z(资金流强度)，无涨停活跃度的板块剔除
    score = _zscore(lu_today) + _zscore(ret_5d.reindex(lu_today.index)) \
        + _zscore(flow_ratio.reindex(lu_today.index))
    active = lu_today.add(lu_5d.reindex(lu_today.index), fill_value=0) > 0
    order = score[active].sort_values(ascending=False).index[:top_n]

    a_last = amount.iloc[-1]
    out = []
    for ic in order:
        ms = members_of.get(str(ic), [])
        st = streak_last.reindex(ms).fillna(0).astype(int)
        on = st[st >= 1]
        leader = None
        if len(on):
            best = on[on == on.max()].index
            lead_code = a_last.reindex(best).astype("float64").idxmax() \
                if len(best) > 1 else best[0]
            if not isinstance(lead_code, str) and pd.isna(lead_code):
                lead_code = best[0]
            leader = {"code": str(lead_code), "name": panel.name_of(lead_code),
                      "streak": int(on.get(lead_code, 1))}
        out.append({
            "industry_code": str(ic),
            "industry_name": name_map.get(str(ic), str(ic)),
            "limit_up_today": int(lu_today.get(ic, 0)),
            "limit_up_5d": int(lu_5d.get(ic, 0)),
            "ret_5d": _jf(ret_5d.get(ic), 4),
            "flow_ratio": _jf(flow_ratio.get(ic), 4),
            "days_as_leader": int(_days_as_leader(str(ic))),
            "leader_stock": leader,
        })
    return out


# ---------------------------------------------------------------------------
# 龙虎榜透视
# ---------------------------------------------------------------------------

def _lhb_insight(panel, as_of):
    """龙虎榜净买入 top10 + 机构动向；extras 无数据 → None。

    净买入=同一 code 全部席位行的 BUY_AMOUNT-SELL_AMOUNT 汇总（席位同时
    上买卖榜会出现重复行，按 席位+金额 去重防双计）；机构=TRADER_NAME
    含「机构专用」。复盘日无当日榜单时回退最近一期（注明日期）。
    """
    from qsys import extras as qextras

    recs = qextras.lhb_by_date(date=as_of, limit=None)
    note = "龙虎榜为T日盘后披露"
    if not recs:
        recs = qextras.lhb_by_date(date=None, limit=None)
        if not recs:
            return None
    df = pd.DataFrame(recs)
    need = {"MARKET_CODE", "TRADER_NAME", "BUY_AMOUNT", "SELL_AMOUNT"}
    if not need.issubset(df.columns):
        return None
    # 回退最近一期时校验日期不晚于复盘日
    if "TRADE_DATE" in df.columns:
        d0 = str(df["TRADE_DATE"].iloc[0])
        try:
            data_date = pd.to_datetime(d0).date()
            if str(data_date) != as_of:
                if data_date > pd.to_datetime(as_of).date():
                    return None
                note = f"复盘日无榜单，展示最近一期（{data_date}）；龙虎榜为T日盘后披露"
        except Exception:
            pass

    df = df.copy()
    df["MARKET_CODE"] = df["MARKET_CODE"].astype(str)
    df["TRADER_NAME"] = df["TRADER_NAME"].astype(str)
    buy = pd.to_numeric(df["BUY_AMOUNT"], errors="coerce").fillna(0.0)
    sell = pd.to_numeric(df["SELL_AMOUNT"], errors="coerce").fillna(0.0)
    df["_buy"], df["_sell"] = buy, sell
    # 同一席位同时上买/卖榜 → 两行相同金额，去重防双计
    df = df.drop_duplicates(subset=["MARKET_CODE", "TRADER_NAME", "_buy", "_sell"])
    df["_net"] = df["_buy"] - df["_sell"]

    name_of = {}
    reason_of = {}
    for code, g in df.groupby("MARKET_CODE"):
        nm = None
        if "SECURITY_NAME" in g.columns:
            s = g["SECURITY_NAME"].dropna()
            nm = str(s.iloc[0]) if len(s) else None
        name_of[code] = nm or panel.name_of(code)
        if "REASON_TYPE_NAME" in g.columns:
            r = g["REASON_TYPE_NAME"].dropna()
            reason_of[code] = str(r.iloc[0]) if len(r) else ""
        else:
            reason_of[code] = ""

    net = df.groupby("MARKET_CODE")["_net"].sum().sort_values(ascending=False)
    net_buy_top = [
        {"code": c, "name": name_of.get(c, ""), "net_buy": _jf(v, 0),
         "reason": reason_of.get(c, "")}
        for c, v in net.head(10).items()
    ]

    inst = df[df["TRADER_NAME"].str.contains("机构专用", na=False)]
    institution_active = []
    if len(inst):
        gb = inst.groupby("MARKET_CODE")
        stat = pd.DataFrame({
            "buy_seats": gb.apply(lambda g: int((g["_buy"] > g["_sell"]).sum()),
                                  include_groups=False),
            "sell_seats": gb.apply(lambda g: int((g["_sell"] > g["_buy"]).sum()),
                                   include_groups=False),
            "net": gb["_net"].sum(),
        }).sort_values("net", ascending=False)
        head = pd.concat([stat.head(6), stat.tail(4)]).drop_duplicates() \
            if len(stat) > 10 else stat
        institution_active = [
            {"code": str(c), "name": name_of.get(str(c), ""),
             "inst_buy_seats": int(r["buy_seats"]),
             "inst_sell_seats": int(r["sell_seats"]),
             "inst_net": _jf(r["net"], 0)}
            for c, r in head.iterrows()
        ]
    return {"net_buy_top": net_buy_top,
            "institution_active": institution_active,
            "as_of_note": note}


# ---------------------------------------------------------------------------
# 两融余额趋势
# ---------------------------------------------------------------------------

def _margin_trend(ts, days=20):
    """两融余额近 days 日（沪深 SUM_MARGIN_TRADE_BALANCE 合计）；无数据 → None。"""
    path = data.DATA_ROOT / "extras" / "margin_summary.parquet"
    if not path.exists():
        return None
    df = pd.read_parquet(path)
    need = {"TRADE_DATE", "EXCHANGE", "SUM_MARGIN_TRADE_BALANCE"}
    if not need.issubset(df.columns) or len(df) == 0:
        return None
    df = df[df["EXCHANGE"].astype(str).isin(["SSE", "SZSE"])]
    dt = pd.to_datetime(df["TRADE_DATE"].astype(str), format="%Y%m%d",
                        errors="coerce")
    df = df.assign(_d=dt).dropna(subset=["_d"])
    df = df[df["_d"] <= ts]
    if len(df) == 0:
        return None
    bal = df.groupby("_d")["SUM_MARGIN_TRADE_BALANCE"].sum().sort_index()
    bal = bal.tail(days)
    chg_1d = (bal.iloc[-1] / bal.iloc[-2] - 1.0) if len(bal) >= 2 else None
    return {
        "dates": [str(d.date()) for d in bal.index],
        "balance": [_jf(v, 0) for v in bal],
        "chg_1d": _jf(chg_1d, 6),
    }


# ---------------------------------------------------------------------------
# 风格罗盘
# ---------------------------------------------------------------------------

def _style_compass(panel, ts, ret, cadj, ctx):
    """市值三分组等权收益 + 行业1日涨跌 top/bottom（shares 缓存缺失时 size=None）。"""
    size = None
    try:
        from qsys import neutralize as qneu
        has_cache = any((d / "shares.parquet").exists()
                        for d in (qneu.AUX_DIR, qneu.AUX_DIR_FALLBACK))
        if has_cache:
            shares = qneu.build_shares_table()
            srow = shares.loc[:ts]
            if len(srow):
                srow = srow.iloc[-1]
                close_last = panel.close.loc[:ts].iloc[-1]
                cap = (close_last.astype("float64")
                       * srow.reindex(close_last.index).astype("float64"))
                cap = cap[cap > 0].dropna()
                if len(cap) >= 30:
                    tier = pd.qcut(cap.rank(method="first"), 3,
                                   labels=["small", "mid", "large"])
                    r1 = ret.iloc[-1]
                    r5 = (cadj.iloc[-1] / cadj.iloc[-6] - 1.0) \
                        if len(cadj) >= 6 else pd.Series(np.nan, index=cadj.columns)
                    size = {}
                    for lab in ("large", "mid", "small"):
                        ms = tier[tier == lab].index
                        size[lab] = {
                            "ret_1d": _jf(r1.reindex(ms).mean(), 5),
                            "ret_5d": _jf(r5.reindex(ms).mean(), 5),
                        }
    except Exception:
        size = None

    industry_top, industry_bottom = [], []
    try:
        if ctx is not None:
            grp = ctx["grp"]
            cols = list(grp.index)
            r1_ind = ret[cols].iloc[-1].groupby(grp).mean().dropna()
            r1_ind = r1_ind.sort_values(ascending=False)
            nm = ctx["name_map"]
            industry_top = [{"industry_name": nm.get(str(i), str(i)),
                             "ret_1d": _jf(v, 5)} for i, v in r1_ind.head(3).items()]
            industry_bottom = [{"industry_name": nm.get(str(i), str(i)),
                                "ret_1d": _jf(v, 5)} for i, v in r1_ind.tail(3).items()]
    except Exception:
        pass

    if size is None and not industry_top:
        return None
    return {"size": size, "industry_top": industry_top,
            "industry_bottom": industry_bottom}


# ---------------------------------------------------------------------------
# 明日关注
# ---------------------------------------------------------------------------

def _vol_breakout_codes(as_of):
    """screener 缓存的 vol_breakout 股票代码集合（缺缓存时现算并落缓存）。"""
    p = data.DATA_ROOT / "screener" / f"{as_of}.json"
    res = None
    if p.exists():
        try:
            res = json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            res = None
    if res is None:
        from qsys import screener as qscreener
        res = qscreener.scan(date=as_of)
    stocks = ((res.get("signals") or {}).get("vol_breakout") or {}).get("stocks") or []
    return [str(s["code"]) for s in stocks if s.get("code")]


def _watch_tomorrow(panel, as_of, main_lines, ctx, streak_last, close_last,
                    amount_last, limit=15):
    """明日关注：主线龙头 / 首板卡位 / 放量突破 三来源，去重 ≤limit 条。"""
    ind_of = ctx["ind_of_code"] if ctx else {}
    members_of = ctx["members_of"] if ctx else {}
    main_codes = set()
    for ml in main_lines:
        main_codes.update(members_of.get(ml["industry_code"], []))

    out, seen = [], set()

    def _add(code, reason, industry_name=None):
        code = str(code)
        if code in seen or len(out) >= limit:
            return
        seen.add(code)
        out.append({
            "code": code,
            "name": panel.name_of(code),
            "industry_name": industry_name or ind_of.get(code, ""),
            "reason": reason,
            "streak": int(streak_last.get(code, 0) or 0),
            "close": _jf(close_last.get(code), 3),
        })

    # ① 主线板块龙头（最高连板股）
    for ml in main_lines:
        ls = ml.get("leader_stock")
        if ls and ls.get("code"):
            _add(ls["code"], "主线龙头", ml["industry_name"])

    # ② 主线板块今日首板（按成交额降序，最多6条）
    firsts = streak_last[streak_last == 1]
    firsts = firsts[firsts.index.isin(main_codes)]
    if len(firsts):
        order = amount_last.reindex(firsts.index).astype("float64") \
            .sort_values(ascending=False)
        for code in order.index[:6]:
            _add(code, "首板卡位")

    # ③ 主线板块中的放量突破（复用 screener 缓存）
    try:
        vb = _vol_breakout_codes(as_of)
    except Exception:
        vb = []
    for code in vb:
        if code in main_codes:
            _add(code, "放量突破")
    return out


def _all_factor_snapshot(panel, ts, top_n=3):
    """全部注册因子的当日截面摘要；单因子失败不影响复盘其他区块。"""
    qfactor.load_all_factors()
    rows, errors = [], []
    for meta in qfactor.list_factors():
        name = meta["name"]
        try:
            values = qfactor.compute_factor(name, panel).loc[:ts].iloc[-1]
            values = pd.to_numeric(values, errors="coerce").replace([np.inf, -np.inf], np.nan)
            valid = values.dropna()
            top = valid.nlargest(top_n)
            bottom = valid.nsmallest(top_n)
            rows.append({
                "name": name,
                "category": meta.get("category") or "",
                "description": meta.get("description") or "",
                "coverage": int(len(valid)),
                "mean": _jf(valid.mean()) if len(valid) else None,
                "std": _jf(valid.std()) if len(valid) else None,
                "top": [
                    {"code": str(code), "name": panel.name_of(str(code)), "value": _jf(value)}
                    for code, value in top.items()
                ],
                "bottom": [
                    {"code": str(code), "name": panel.name_of(str(code)), "value": _jf(value)}
                    for code, value in bottom.items()
                ],
            })
        except Exception as e:
            errors.append({"name": name, "error": str(e)})
    return {"count": len(rows), "items": rows, "errors": errors}


# ---------------------------------------------------------------------------
# 主计算
# ---------------------------------------------------------------------------

def _compute(panel, ts):
    """在 ts 截面上计算复盘全量指标（宽表向量化，只切尾部 _TAIL 日）。"""
    close = panel.close.loc[:ts].tail(_TAIL)
    high = panel.high.loc[:ts].tail(_TAIL)
    low = panel.low.loc[:ts].tail(_TAIL)
    amount = panel.amount.loc[:ts].tail(_TAIL)
    factor = panel.factor.loc[:ts].tail(_TAIL)
    ret = panel.returns.loc[:ts].tail(_TAIL)
    cadj = panel.close_adj.loc[:ts].tail(_TAIL)
    # 盘中最高涨幅需要前收：多切一行再 shift
    prev_cadj = panel.close_adj.loc[:ts].tail(_TAIL + 1).shift(1).tail(_TAIL)
    if len(close) < 3:
        raise ValueError("panel 数据不足，无法复盘")

    as_of = str(ts.date())
    codes = list(close.columns)
    trig = _limit_trigger(codes)

    # --- 涨跌停宽表（近似判定，全窗口逐日） ---
    limit_up_b = ret.ge(trig) & (close == high)
    limit_dn_b = ret.le(-trig) & (close == low)
    with np.errstate(invalid="ignore", divide="ignore"):
        high_ret = (high * factor).div(prev_cadj.where(prev_cadj > 0)) - 1.0
    touched = high_ret.ge(trig)
    broken_b = touched & ~limit_up_b

    # --- 逐日市场级序列 ---
    lu_cnt = limit_up_b.sum(axis=1)
    ld_cnt = limit_dn_b.sum(axis=1)
    adv_cnt = (ret > 0).sum(axis=1)
    dec_cnt = (ret < 0).sum(axis=1)
    adv_dec_ratio = adv_cnt / dec_cnt.clip(lower=1)
    total_amt = amount.sum(axis=1)

    # --- 涨停溢价时序：昨日涨停集合 → 今日收益均值（全宽表向量化） ---
    prev_lu = limit_up_b.shift(1, fill_value=False)
    prem_ts = ret.where(prev_lu).mean(axis=1)

    # --- 情绪分：三项近250日分位加权（0-100） ---
    score_ts = 100.0 * (
        0.4 * _rolling_pctile(lu_cnt)
        + 0.3 * _rolling_pctile(adv_dec_ratio)
        + 0.3 * _rolling_pctile(total_amt)
    )
    tail_scores = score_ts.tail(_SERIES_DAYS)
    tail_prem = prem_ts.tail(_SERIES_DAYS)
    tail_lu = lu_cnt.tail(_SERIES_DAYS)
    sentiment_series = {
        "dates": [str(d.date()) for d in tail_scores.index],
        "scores": [_jf(v, 1) for v in tail_scores],
        "limit_premium": [_jf(v, 4) for v in tail_prem],
        "limit_counts": [int(v) for v in tail_lu],
    }

    # --- 连板矩阵与梯队（宽表向量化） ---
    cum = limit_up_b.cumsum()
    reset = cum.where(~limit_up_b).ffill().fillna(0)
    streak_mat = (cum - reset).astype(int)
    streak_last = streak_mat.iloc[-1]
    on_board = streak_last[streak_last >= 1]
    streak_dist = {
        "1": int((on_board == 1).sum()),
        "2": int((on_board == 2).sum()),
        "3+": int((on_board >= 3).sum()),
    }
    max_streak = int(on_board.max()) if len(on_board) else 0

    # --- 晋级率：昨日首板/2板+ 集合 → 今日继续涨停占比 ---
    prev_streak = streak_mat.iloc[-2] if len(streak_mat) >= 2 \
        else pd.Series(0, index=codes)
    today_lu = limit_up_b.iloc[-1]
    was_1 = prev_streak == 1
    was_2p = prev_streak >= 2
    n1, n2p = int(was_1.sum()), int(was_2p.sum())
    promote_1to2 = float((today_lu & was_1).sum()) / n1 if n1 > 0 else None
    promote_2plus = float((today_lu & was_2p).sum()) / n2p if n2p > 0 else None

    # --- 当日情绪温度计（保留 v2 全部字段） ---
    n_broken = int(broken_b.iloc[-1].sum())
    n_lu = int(lu_cnt.iloc[-1])
    denom = n_lu + n_broken
    broken_rate = (n_broken / denom) if denom > 0 else None
    n_adv, n_dec = int(adv_cnt.iloc[-1]), int(dec_cnt.iloc[-1])

    # --- 情绪周期判定 ---
    lu_pct20 = lu_cnt.rolling(20, min_periods=5).rank(pct=True).iloc[-1]
    prem_now = prem_ts.iloc[-1]
    prem_prev = prem_ts.iloc[-2] if len(prem_ts) >= 2 else np.nan
    lu_prev = int(lu_cnt.iloc[-2]) if len(lu_cnt) >= 2 else 0
    lu_5ago = int(lu_cnt.iloc[-6]) if len(lu_cnt) >= 6 else 0
    stage, evidence = _cycle_stage(
        prem=None if not np.isfinite(prem_now) else float(prem_now),
        prem_prev=None if not np.isfinite(prem_prev) else float(prem_prev),
        lu_pct20=None if not np.isfinite(lu_pct20) else float(lu_pct20),
        lu_now=n_lu, lu_prev=lu_prev, lu_5ago=lu_5ago,
        broken_rate=broken_rate, max_streak=max_streak,
    )

    sentiment = {
        "score": _jf(score_ts.iloc[-1], 1),
        "limit_up": n_lu,
        "limit_down": int(ld_cnt.iloc[-1]),
        "streak_dist": streak_dist,
        "broken_count": n_broken,
        "broken_rate": _jf(broken_rate, 4),
        "adv": n_adv,
        "dec": n_dec,
        "adv_dec_ratio": _jf(n_adv / max(n_dec, 1), 3),
        "total_amount": _jf(total_amt.iloc[-1], 0),
        "amount_pctile": _jf(_rolling_pctile(total_amt).iloc[-1], 4),
        # v5 新增
        "cycle_stage": stage,
        "cycle_evidence": evidence,
        "limit_premium": _jf(prem_now, 4),
        "promote_rate_1to2": _jf(promote_1to2, 4),
        "promote_rate_2plus": _jf(promote_2plus, 4),
        "max_streak": max_streak,
    }
    factor_last = factor.iloc[-1].replace([np.inf, -np.inf], np.nan)
    adjustment_factor = {
        "source": "AmazingData.get_backward_factor",
        "as_of": as_of,
        "covered": int(factor_last.notna().sum()),
        "total": int(len(factor_last)),
        "coverage_ratio": _jf(factor_last.notna().mean(), 4),
        "price_basis": "回测/复盘/量化因子统一使用后复权价格",
    }

    # --- 行业上下文（mapping 缺失时 board fallback；失败 None） ---
    try:
        ctx = _industry_context(panel, codes)
    except Exception:
        ctx = None

    # --- 主线板块（独立降级） ---
    main_lines = []
    if ctx is not None:
        try:
            main_lines = _main_lines(panel, ctx, limit_up_b, streak_last,
                                     ret, amount, close, high, low)
        except Exception:
            main_lines = []

    # --- 涨停梯队（含所属行业） ---
    a_last = amount.iloc[-1]
    c_last = close.iloc[-1]
    ind_of = ctx["ind_of_code"] if ctx else {}
    ladder_df = pd.DataFrame({
        "streak": on_board,
        "amount": a_last.reindex(on_board.index),
    }).sort_values(["streak", "amount"], ascending=[False, False])
    ladder = [
        {
            "code": str(code),
            "name": panel.name_of(code),
            "industry_name": ind_of.get(str(code), ""),
            "streak": int(row["streak"]),
            "close": _jf(c_last.get(code), 3),
            "amount": _jf(row["amount"], 0),
        }
        for code, row in ladder_df.head(50).iterrows()
    ]

    # --- 龙虎榜 / 两融 / 风格罗盘 / 明日关注（各自独立降级） ---
    try:
        lhb_insight = _lhb_insight(panel, as_of)
    except Exception:
        lhb_insight = None
    try:
        margin_trend = _margin_trend(ts)
    except Exception:
        margin_trend = None
    try:
        style_compass = _style_compass(panel, ts, ret, cadj, ctx)
    except Exception:
        style_compass = None
    watch_tomorrow = []
    if ctx is not None and main_lines:
        try:
            watch_tomorrow = _watch_tomorrow(panel, as_of, main_lines, ctx,
                                             streak_last, c_last, a_last)
        except Exception:
            watch_tomorrow = []
    try:
        factor_snapshot = _all_factor_snapshot(panel, ts)
    except Exception as e:
        factor_snapshot = {"count": 0, "items": [], "errors": [{"name": "*", "error": str(e)}]}

    return {
        "schema": _SCHEMA,
        "as_of": as_of,
        "sentiment": sentiment,
        "sentiment_series": sentiment_series,
        "main_lines": main_lines,
        "ladder": ladder,
        "lhb_insight": lhb_insight,
        "margin_trend": margin_trend,
        "style_compass": style_compass,
        "watch_tomorrow": watch_tomorrow,
        "factor_snapshot": factor_snapshot,
        "adjustment_factor": adjustment_factor,
        "notes": _NOTES,
    }


# ---------------------------------------------------------------------------
# 契约入口
# ---------------------------------------------------------------------------

def market_review(date=None, force=False):
    """每日复盘。date=None 取 panel 最新交易日；缓存 data/review/{date}.json。

    缓存结果带 "schema":2；旧缓存无此字段（v2 结构）视为过期强制重算。
    """
    panel = data.get_panel("stock")
    ts = _resolve_date(panel, date)
    as_of = str(ts.date())
    cache_path = CACHE_DIR / f"{as_of}.json"
    if cache_path.exists() and not force:
        try:
            cached = json.loads(cache_path.read_text(encoding="utf-8"))
            if isinstance(cached, dict) and cached.get("schema") == _SCHEMA:
                return cached
            # schema 不符 → 旧版本缓存，落到重算
        except Exception:
            pass  # 缓存损坏 → 重算覆盖

    result = _compute(panel, ts)
    try:
        CACHE_DIR.mkdir(parents=True, exist_ok=True)
        cache_path.write_text(
            json.dumps(result, ensure_ascii=False), encoding="utf-8"
        )
    except Exception:
        pass  # 缓存写失败不影响返回
    return result


def list_cached_dates():
    """已缓存复盘结果的日期列表（升序）。"""
    if not CACHE_DIR.is_dir():
        return []
    return sorted(p.stem for p in CACHE_DIR.glob("*.json"))
