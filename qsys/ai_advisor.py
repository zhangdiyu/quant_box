# -*- coding: utf-8 -*-
"""
AI战法顾问（ARCHITECTURE.md 第48/49节 v8 契约）。

把王绍涵战法做成大模型顾问：把系统既有模块（signals/wshf/indicators/review/
live缓存）的结构化数据文本化为快照，连同战法 prompt 发给任意 OpenAI 兼容
chat/completions API，由模型按战法框架给出买卖点位与复盘研判。

- 配置存 data/ai_config.json（key 仅存本地 data/ 目录，不入 git）
- build_stock_context(code) / build_review_context(date) 生成分节文本快照（≤6000字）
- advise() 用 urllib 直连 {base_url}/chat/completions，模块级 Lock 串行防并发烧钱
- 所有网络错误结构化透出 {"ok": False, "reason": ...}，不抛出
"""

import json
import threading
import urllib.error
import urllib.request
from datetime import datetime

from qsys import data

__all__ = [
    "STRATEGY_PROMPT", "ADVISOR_INSTRUCTIONS",
    "get_config", "save_config",
    "build_stock_context", "build_review_context",
    "advise", "test_connection",
]

# ---------------------------------------------------------------------------
# Prompt 定义（契约§48，逐字使用）
# ---------------------------------------------------------------------------

STRATEGY_PROMPT = """你是一位深谙A股游资操盘手法的交易顾问，精通"王绍涵战法"——一套基于操盘资金行为的中线形态战法。

【形态五阶段】
① 放量破位洗盘：股价放量（≥1.5倍20日均量）跌破前期支撑（前20-30日低点），但15日内快速收复——这是操盘资金的洗盘动作，不是真破位。破位后的最低点是"形态低点"，全形态的生命线。
② 一阳穿多线：前30个交易日内必须出现放量洗盘破位，随后一根放量大阳线（涨幅≥4%）收盘一举站上所有主要均线（MA5/10/20/30/60）——形态确立，主力开始拉升。
③ 第一波（回本波）：穿线后第一波通常不回头，操盘资金在快速回本。回本目标位=形态低点×2（业内操盘资金回本的涨幅就是最低点拉翻倍）。第一波未到回本位前的回调不是买点。
④ 第一次回踩BBI：第一波后的大调整会砸到BBI线（(MA3+MA6+MA12+MA24)/4）。第一次回踩BBI且收盘守住（≥0.97×BBI）是全战法最关键的买点——之后将起最猛烈的主升浪。
⑤ 主升浪与尾声：主升浪后盘整一般杀到30日均线，再开启最后一波，之后形态结束。
【失效条件】收盘跌破形态低点，或连续10日收于MA60下方——形态失效，无条件离场。
【风控铁律】跌破形态低点止损；只做确定性利润，不赌超级大牛股；市场情绪退潮期降低仓位与预期。"""

ADVISOR_INSTRUCTIONS = """你将收到当前市场或个股的结构化数据快照（系统已按规则预判了形态阶段，仅供参考，你需独立复核）。严格按王绍涵战法框架分析：

【个股快照时】输出：
1. 阶段判定：当前处于战法哪个阶段（或无形态/已失效），引用数据中的具体日期和价格作依据；若与系统预判不一致，说明理由
2. 买卖点位（给具体数字）：
   - 有买点→入场价位区间+对应战法条目；无买点→明确"观察等待"，写清等什么（如"等回踩BBI至XX元附近且收盘守住"）
   - 止损位：形态低点或BBI，写明价格
   - 目标位：回本位(2×形态低点)及之后空间
3. 风险提示：追高风险/量能不配合/情绪周期不利等，指向数据里的证据

【市场复盘快照时】输出：
1. 情绪周期研判与仓位建议（退潮期只储备①②阶段标的不动手、冰点期等启动、发酵/高潮期正常执行战法）
2. 主线板块与值得进观察池的方向
3. 明日关注清单中哪些符合战法阶段、分别等什么触发条件

通用要求：使用规范Markdown排版，分节使用二级或三级标题，关键数字加粗，条件使用列表，适合网页直接渲染；不要输出HTML。语言精炼直接，像操盘手复盘笔记；数据不足处明说缺什么，不编造；最后一行固定为：以上为规则化分析，不构成投资建议。"""

# ---------------------------------------------------------------------------
# 配置存取（data/ai_config.json）
# ---------------------------------------------------------------------------

CONFIG_PATH = data.DATA_ROOT / "ai_config.json"

_DEFAULT_CONFIG = {
    "base_url": "https://api.openai.com/v1",
    "api_key": "",
    "model": "gpt-4o-mini",
}

MAX_CONTEXT_CHARS = 6000
REQUEST_TIMEOUT = 180  # 秒

# 串行锁：防并发重复调用大模型烧钱
_lock = threading.Lock()


def _load_config():
    """读原始配置（含明文 key），文件缺失/损坏时回默认值。"""
    cfg = dict(_DEFAULT_CONFIG)
    try:
        if CONFIG_PATH.exists():
            obj = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
            if isinstance(obj, dict):
                for k in _DEFAULT_CONFIG:
                    v = obj.get(k)
                    if isinstance(v, str):
                        cfg[k] = v
    except Exception:
        pass
    return cfg


def _mask_key(key):
    """API key 掩码：只回尾4位。"""
    key = str(key or "")
    if not key:
        return ""
    return "****" + key[-4:]


def get_config(mask=True):
    """当前配置。mask=True 时 api_key 只回尾4位掩码。"""
    cfg = _load_config()
    if mask:
        cfg["api_key"] = _mask_key(cfg["api_key"])
    return cfg


def save_config(d):
    """合并更新配置并落盘；api_key 传空串视为"不修改"。返回掩码后的新配置。"""
    if not isinstance(d, dict):
        raise ValueError("配置必须是对象")
    cfg = _load_config()
    for k in ("base_url", "model"):
        v = d.get(k)
        if isinstance(v, str) and v.strip():
            cfg[k] = v.strip()
    key = d.get("api_key")
    if isinstance(key, str) and key.strip():  # 留空=不修改
        cfg["api_key"] = key.strip()
    try:
        CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
        CONFIG_PATH.write_text(json.dumps(cfg, ensure_ascii=False, indent=2),
                               encoding="utf-8")
    except Exception as e:
        raise ValueError(f"配置写入失败: {e}")
    return get_config(mask=True)


# ---------------------------------------------------------------------------
# 文本化工具
# ---------------------------------------------------------------------------

def _sec(title, lines):
    """分节：【标题】 + 紧凑键值行。"""
    body = "\n".join(str(x) for x in lines if x)
    return f"【{title}】\n{body}" if body else f"【{title}】\n（无数据）"


def _num(v, d=2):
    """数值 → 字符串，None/NaN → '—'。"""
    try:
        f = float(v)
    except (TypeError, ValueError):
        return "—"
    if f != f or f in (float("inf"), float("-inf")):
        return "—"
    return f"{f:.{d}f}"


def _pct(v, d=1, sign=True):
    try:
        f = float(v)
    except (TypeError, ValueError):
        return "—"
    if f != f:
        return "—"
    return f"{f * 100:{'+' if sign else ''}.{d}f}%"


def _amt(v):
    """金额（元）→ 万/亿 文本。"""
    try:
        f = float(v)
    except (TypeError, ValueError):
        return "—"
    if f != f:
        return "—"
    a = abs(f)
    sign = "-" if f < 0 else ""
    if a >= 1e12:
        return f"{sign}{a / 1e12:.2f}万亿"
    if a >= 1e8:
        return f"{sign}{a / 1e8:.2f}亿"
    if a >= 1e4:
        return f"{sign}{a / 1e4:.2f}万"
    return f"{sign}{a:.0f}元"


def _clip(text):
    """总长控制在 MAX_CONTEXT_CHARS 内。"""
    if len(text) <= MAX_CONTEXT_CHARS:
        return text
    return text[:MAX_CONTEXT_CHARS - 12] + "\n……（超长截断）"


def _name_of(code):
    try:
        df = data.list_codes("all")
        m = dict(zip(df["code"], df["name"]))
        return m.get(code, "") or ""
    except Exception:
        return ""


# ---------------------------------------------------------------------------
# 个股快照
# ---------------------------------------------------------------------------

def _wshf_section(code):
    """王绍涵形态全量（qsys.wshf 可能尚不存在——并行开发中，ImportError 容错）。"""
    try:
        from qsys import wshf as qwshf
    except ImportError:
        return ["形态模块待载入（qsys.wshf 未部署），本节暂缺，请按其余数据独立判断形态阶段"]
    try:
        rep = qwshf.stock_wshf_report(code)
    except Exception as e:  # noqa: BLE001 —— 单节降级
        return [f"形态识别不可用：{e}"]
    ev = rep.get("events") or {}
    inv = "是（" + str(ev.get("invalid_date")) + "）" if ev.get("invalidated") else "否"
    return [
        f"系统预判阶段：{rep.get('stage')}（{rep.get('stage_name')}）",
        f"阶段说明：{rep.get('stage_desc')}",
        f"洗盘破位日 {ev.get('washout_date') or '—'}  形态低点 {_num(ev.get('washout_low'))}",
        f"一阳穿多线日 {ev.get('pierce_date') or '—'}  穿线收盘 {_num(ev.get('pierce_price'))}",
        f"首踩BBI日 {ev.get('bbi_touch_date') or '—'}  当日BBI {_num(ev.get('bbi_value_at_touch'))}"
        f"  当日收盘 {_num(ev.get('close_at_touch'))}",
        f"回踩前连续站上BBI最长 {ev.get('days_above_bbi_before_touch') if ev.get('days_above_bbi_before_touch') is not None else '—'} 天"
        f"  第一波高点 {_num(ev.get('wave_high'))}",
        f"回本位(2×形态低点) {_num(rep.get('target_2x'))}  距回本位空间 {_pct(rep.get('upside_to_target'))}",
        f"形态失效：{inv}",
    ]


def _fundamental_section(code):
    """优先使用当日银河缓存；没有缓存时回退本地PIT财报。"""
    today = datetime.now().strftime("%Y%m%d")
    cdir = data.DATA_ROOT / "live_cache"
    files = sorted(cdir.glob(f"fundamental_{code}_{today}*.json")) if cdir.is_dir() else []
    cats = {}
    for p in files:
        try:
            obj = json.loads(p.read_text(encoding="utf-8"))
            if obj.get("ok"):
                for name, items in (obj.get("categories") or {}).items():
                    cats.setdefault(name, items)
        except Exception:
            continue
    if not cats:
        try:
            from qsys import fundamental as qfund

            fields = qfund._stock_fields(code)
            labels = {
                "net_profit_ttm": "归母净利润TTM",
                "revenue_ttm": "营业收入TTM",
                "ocf_ttm": "经营现金流TTM",
                "equity": "归母净资产",
                "assets": "总资产",
                "liab": "总负债",
                "net_profit_yoy": "净利润同比",
                "revenue_yoy": "营收同比",
            }
            lines = []
            for key, label in labels.items():
                series = fields.get(key)
                if series is None or len(series.dropna()) == 0:
                    continue
                value = float(series.dropna().iloc[-1])
                date = series.dropna().index[-1].date()
                display = _pct(value, 1) if key.endswith("_yoy") else _amt(value)
                lines.append(f"{label} {display}（公告生效日 {date}）")
            if lines:
                return ["银河实时基本面未缓存，以下使用本地PIT财报："] + lines
        except Exception:
            pass
        return ["银河实时基本面未缓存，且本地财务报表暂无可用数据"]
    lines = []
    for name, items in cats.items():
        vals = ", ".join(
            f"{it.get('name')} {_num(it.get('value'), 4).rstrip('0').rstrip('.')}"
            for it in (items or [])[:14] if isinstance(it, dict)
        )
        if vals:
            lines.append(f"{name}: {vals}")
    return lines or ["当日基本面缓存为空"]


def build_stock_context(code):
    """文本化个股快照（分节标题+紧凑键值行，总长≤6000字）。"""
    from qsys import indicators as ind
    from qsys import signals as qsignals

    code = str(code).strip()
    df = data.load_kline(code, adjust="qfq")
    if df is None or len(df) == 0:
        raise ValueError(f"标的 {code} 无K线数据")
    df = df.dropna(subset=["close"])
    if len(df) < 30:
        raise ValueError(f"标的 {code} K线不足30根，无法构建快照")

    last = float(df["close"].iloc[-1])
    prev = float(df["close"].iloc[-2]) if len(df) >= 2 else last
    chg = last / prev - 1.0 if prev > 0 else None
    sections = []

    # ① 基本信息
    sections.append(_sec("基本信息", [
        f"代码 {code}  名称 {_name_of(code) or '—'}  数据截至 {df.index[-1].date()}",
        f"最新收盘 {_num(last)}  当日涨跌幅 {_pct(chg, 2)}（前复权口径）",
    ]))

    # ② 近60日K线关键统计
    try:
        w = df.tail(60)
        hi, lo = float(w["high"].max()), float(w["low"].min())
        hi_d, lo_d = w["high"].idxmax().date(), w["low"].idxmin().date()
        ret60 = last / float(w["close"].iloc[0]) - 1.0
        v5 = float(w["volume"].tail(5).mean())
        v20 = float(w["volume"].tail(20).mean())
        vratio = v5 / v20 if v20 > 0 else None
        sections.append(_sec("近60日K线", [
            f"区间最高 {_num(hi)}（{hi_d}）  区间最低 {_num(lo)}（{lo_d}）  区间涨幅 {_pct(ret60)}",
            f"量能对比：近5日均量/近20日均量 = {_num(vratio)}  当日成交额 {_amt(df['amount'].iloc[-1])}",
            f"现价距区间最高 {_pct(last / hi - 1.0)}  距区间最低 {_pct(last / lo - 1.0)}",
        ]))
    except Exception as e:  # noqa: BLE001
        sections.append(_sec("近60日K线", [f"统计失败：{e}"]))

    # ③ 均线与BBI最新值
    try:
        mas = ind.ma(df, periods=(5, 10, 20, 30, 60)).iloc[-1]
        bbiv = float(ind.bbi(df).iloc[-1])
        rel = "高于" if last >= bbiv else "低于"
        sections.append(_sec("均线与BBI", [
            "  ".join(f"MA{p} {_num(mas.get(f'MA{p}'))}" for p in (5, 10, 20, 30, 60)),
            f"BBI {_num(bbiv)}（收盘{rel}BBI {abs(last / bbiv - 1.0) * 100:.1f}%）",
        ]))
    except Exception as e:  # noqa: BLE001
        sections.append(_sec("均线与BBI", [f"计算失败：{e}"]))

    # ④ 系统信号报告摘要
    try:
        sig = qsignals.stock_signal_report(code)
        hits = [r for r in sig.get("rules") or [] if r.get("triggered")]
        adv = sig.get("advice") or {}
        sections.append(_sec("系统信号报告", [
            f"综合信号分 {sig.get('score')}  结论：{sig.get('verdict')}",
            "触发规则：" + ("; ".join(
                f"{r['name']}({r['weight']:+g})" for r in hits) if hits else "无"),
            f"建议价位：入场 {_num(adv.get('entry'))}  止损 {_num(adv.get('stop'))}"
            f"  目标 {_num(adv.get('target'))}  盈亏比 {_num(adv.get('rr_ratio'))}",
        ]))
    except Exception as e:  # noqa: BLE001
        sections.append(_sec("系统信号报告", [f"信号报告不可用：{e}"]))

    # ⑤ 王绍涵形态全量
    sections.append(_sec("王绍涵形态（系统预判）", _wshf_section(code)))

    # ⑥ 支撑与压力位
    try:
        sr = ind.support_resistance(df)
        sups = sr.get("supports") or []
        ress = sr.get("resistances") or []
        lines = ["支撑：" + ("; ".join(
            f"{_num(s['price'], 3)}(强度{s['strength']}, {s['label']})" for s in sups[:5])
            if sups else "无")]
        lines.append("压力：" + ("; ".join(
            f"{_num(r['price'], 3)}(强度{r['strength']}, {r['label']})" for r in ress[:5])
            if ress else "无"))
        sections.append(_sec("支撑与压力", lines))
    except Exception as e:  # noqa: BLE001
        sections.append(_sec("支撑与压力", [f"计算失败：{e}"]))

    # ⑦ 未回补缺口
    try:
        gaps = [g for g in ind.detect_gaps(df) if not g.get("filled")]
        lines = [
            f"{g['date']} {'向上' if g['kind'] == 'up' else '向下'}缺口"
            f" {_num(g['low'], 3)}~{_num(g['high'], 3)}（{_pct(g['pct'])}）"
            for g in gaps[-6:]
        ]
        sections.append(_sec("未回补缺口", lines or ["近一年无未回补缺口"]))
    except Exception as e:  # noqa: BLE001
        sections.append(_sec("未回补缺口", [f"检测失败：{e}"]))

    # ⑧ 当日基本面（缓存）
    sections.append(_sec("当日基本面（本地缓存）", _fundamental_section(code)))

    return _clip("\n\n".join(sections))


# ---------------------------------------------------------------------------
# 市场复盘快照
# ---------------------------------------------------------------------------

def build_review_context(date=None):
    """文本化 review.market_review 全量（≤6000字）。"""
    from qsys import review as qreview

    d = qreview.market_review(date=date or None)
    s = d.get("sentiment") or {}
    sections = []

    # 情绪温度计 + 周期
    sd = s.get("streak_dist") or {}
    sections.append(_sec("情绪周期与温度计", [
        f"复盘日期 {d.get('as_of')}  情绪周期：{s.get('cycle_stage') or '未判定'}",
        "依据：" + "；".join(s.get("cycle_evidence") or []) or None,
        f"情绪分 {s.get('score')}/100  涨停 {s.get('limit_up')} 家  跌停 {s.get('limit_down')} 家"
        f"  炸板 {s.get('broken_count')} 家（炸板率 {_pct(s.get('broken_rate'), sign=False)}）",
        f"连板分布：1板 {sd.get('1')} / 2板 {sd.get('2')} / 3板+ {sd.get('3+')}  最高 {s.get('max_streak')} 连板",
        f"涨停溢价 {_pct(s.get('limit_premium'), 2)}  1进2晋级率 {_pct(s.get('promote_rate_1to2'), sign=False)}"
        f"  2板+晋级率 {_pct(s.get('promote_rate_2plus'), sign=False)}",
        f"涨跌家数 {s.get('adv')}/{s.get('dec')}（比 { _num(s.get('adv_dec_ratio')) }）"
        f"  总成交 {_amt(s.get('total_amount'))}（近250日 {_pct(s.get('amount_pctile'), 0, sign=False)} 分位）",
    ]))

    # 近10日情绪时序
    ss = d.get("sentiment_series") or {}
    dates = ss.get("dates") or []
    lines = []
    for i in range(max(0, len(dates) - 10), len(dates)):
        prem = (ss.get("limit_premium") or [None] * len(dates))[i]
        sc = (ss.get("scores") or [None] * len(dates))[i]
        cnt = (ss.get("limit_counts") or [None] * len(dates))[i]
        lines.append(f"{dates[i]} 情绪分{_num(sc, 0)} 溢价{_pct(prem)} 涨停{cnt}家")
    sections.append(_sec("近10日情绪时序", lines))

    # 主线板块
    mls = d.get("main_lines") or []
    lines = []
    for m in mls:
        ls = m.get("leader_stock") or {}
        leader = (f"龙头 {ls.get('name') or ls.get('code')}({ls.get('code')}) {ls.get('streak')}连板"
                  if ls.get("code") else "今日无在板龙头")
        lines.append(
            f"{m.get('industry_name')}：今日涨停 {m.get('limit_up_today')} 家（5日 {m.get('limit_up_5d')} 家）"
            f" 5日涨幅 {_pct(m.get('ret_5d'))} 资金流强度 {_num(m.get('flow_ratio'))}"
            f" 主线天数 {m.get('days_as_leader')}  {leader}")
    sections.append(_sec("主线板块TOP5", lines))

    # 涨停梯队前20
    lines = [
        f"{r.get('name')}({r.get('code')}) {r.get('streak')}连板"
        f" 行业:{r.get('industry_name') or '—'} 收盘{_num(r.get('close'))} 成交{_amt(r.get('amount'))}"
        for r in (d.get("ladder") or [])[:20]
    ]
    sections.append(_sec("涨停梯队（前20）", lines))

    # 龙虎榜透视
    li = d.get("lhb_insight")
    if li:
        lines = ["净买入TOP：" + "; ".join(
            f"{r.get('name') or r.get('code')} {_amt(r.get('net_buy'))}"
            for r in (li.get("net_buy_top") or [])[:10])]
        inst = li.get("institution_active") or []
        if inst:
            lines.append("机构动向：" + "; ".join(
                f"{r.get('name') or r.get('code')} 买席{r.get('inst_buy_seats')}"
                f"卖席{r.get('inst_sell_seats')} 净{_amt(r.get('inst_net'))}" for r in inst[:8]))
        if li.get("as_of_note"):
            lines.append(f"备注：{li['as_of_note']}")
        sections.append(_sec("龙虎榜透视", lines))
    else:
        sections.append(_sec("龙虎榜透视", ["无当日龙虎榜数据"]))

    # 两融余额
    mt = d.get("margin_trend")
    if mt and (mt.get("balance") or []):
        bal = mt["balance"]
        sections.append(_sec("两融余额", [
            f"最新 {_amt(bal[-1])}（日变化 {_pct(mt.get('chg_1d'), 2)}），"
            f"20日前 {_amt(bal[0])} → 现 {_amt(bal[-1])}",
        ]))
    else:
        sections.append(_sec("两融余额", ["无两融数据"]))

    # 风格罗盘
    sc = d.get("style_compass")
    if sc:
        lines = []
        size = sc.get("size") or {}
        if size:
            lines.append("市值分组当日/5日：" + "  ".join(
                f"{lab}{_pct((size.get(k) or {}).get('ret_1d'))}/{_pct((size.get(k) or {}).get('ret_5d'))}"
                for k, lab in (("large", "大盘"), ("mid", "中盘"), ("small", "小盘"))))
        tops = sc.get("industry_top") or []
        bots = sc.get("industry_bottom") or []
        if tops:
            lines.append("行业最强：" + "; ".join(
                f"{r.get('industry_name')} {_pct(r.get('ret_1d'))}" for r in tops))
        if bots:
            lines.append("行业最弱：" + "; ".join(
                f"{r.get('industry_name')} {_pct(r.get('ret_1d'))}" for r in bots))
        sections.append(_sec("风格罗盘", lines))
    else:
        sections.append(_sec("风格罗盘", ["无风格数据"]))

    # 明日关注（全列）
    lines = [
        f"{r.get('name')}({r.get('code')}) 理由:{r.get('reason')}"
        f" 行业:{r.get('industry_name') or '—'} 连板{r.get('streak')} 收盘{_num(r.get('close'))}"
        for r in d.get("watch_tomorrow") or []
    ]
    sections.append(_sec("明日关注清单", lines or ["无明日关注（主线板块无数据时不生成）"]))

    # 口径说明
    sections.append(_sec("口径说明", d.get("notes") or []))

    return _clip("\n\n".join(sections))


# ---------------------------------------------------------------------------
# OpenAI 兼容 chat/completions 调用
# ---------------------------------------------------------------------------

def _chat(cfg, messages, timeout=REQUEST_TIMEOUT, extra=None):
    """urllib 直连 {base_url}/chat/completions。HTTP错误透出 status 与 body 摘要。"""
    url = str(cfg.get("base_url") or "").rstrip("/") + "/chat/completions"
    payload = {"model": cfg.get("model"), "messages": messages, "temperature": 0.3}
    if extra:
        payload.update(extra)
    req = urllib.request.Request(
        url,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "Authorization": "Bearer " + str(cfg.get("api_key") or ""),
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = json.loads(resp.read().decode("utf-8", errors="ignore"))
    except urllib.error.HTTPError as e:
        try:
            detail = e.read().decode("utf-8", errors="ignore")[:300]
        except Exception:
            detail = ""
        return {"ok": False, "reason": f"HTTP {e.code}: {detail or e.reason}"}
    except Exception as e:  # noqa: BLE001 —— URLError/timeout/JSON错误统一透出
        return {"ok": False, "reason": f"请求失败: {type(e).__name__}: {e}"}

    try:
        text = body["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError):
        snippet = json.dumps(body, ensure_ascii=False)[:300]
        return {"ok": False, "reason": f"响应格式异常: {snippet}"}
    usage = body.get("usage") or {}
    return {
        "ok": True,
        "text": text,
        "model": body.get("model") or cfg.get("model"),
        "usage": {
            "prompt_tokens": usage.get("prompt_tokens"),
            "completion_tokens": usage.get("completion_tokens"),
        },
    }


def advise(ctx_type, code=None, date=None, message=None, history=None):
    """AI战法点评。ctx_type: "stock"|"review"。返回结构化 dict，不抛网络异常。"""
    cfg = _load_config()
    if not cfg.get("api_key"):
        return {"ok": False, "reason": "未配置API Key，请到数据管理页填写"}

    try:
        if ctx_type == "stock":
            if not code:
                return {"ok": False, "reason": "type=stock 时必须提供 code"}
            context = build_stock_context(code)
        elif ctx_type == "review":
            context = build_review_context(date)
        else:
            return {"ok": False, "reason": f"未知快照类型: {ctx_type}（仅支持 stock/review）"}
    except Exception as e:  # noqa: BLE001 —— 数据侧错误结构化透出
        return {"ok": False, "reason": f"快照构建失败: {e}"}

    messages = [
        {"role": "system", "content": STRATEGY_PROMPT + "\n\n" + ADVISOR_INSTRUCTIONS},
        {"role": "user", "content": "以下是系统自动补充的当前数据上下文：\n\n" + context},
    ]
    for item in (history or [])[-8:]:
        if not isinstance(item, dict):
            continue
        role = str(item.get("role") or "").strip()
        content = str(item.get("content") or "").strip()
        if role in ("user", "assistant") and content:
            messages.append({"role": role, "content": content[:4000]})
    question = str(message or "").strip()
    if not question:
        question = "请根据以上个股K线、股票代码和基本面信息，给出完整的战法分析与买卖点。"
    messages.append({"role": "user", "content": question[:4000]})
    with _lock:  # 串行防并发烧钱
        result = _chat(cfg, messages)
    result["context_chars"] = len(context)
    return result


def test_connection():
    """发一条最小请求验证连通性。"""
    cfg = _load_config()
    if not cfg.get("api_key"):
        return {"ok": False, "reason": "未配置API Key，请到数据管理页填写"}
    messages = [{"role": "user", "content": "回复OK两个字"}]
    with _lock:
        return _chat(cfg, messages, timeout=30, extra={"max_tokens": 8})
