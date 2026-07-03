# -*- coding: utf-8 -*-
"""
基本面 PIT 日频宽表构建器（ARCHITECTURE.md 第28节契约）。

核心原则——PIT（Point-In-Time）正确性：
- 每条财务记录在**公告日**（ACTUAL_ANN_DATE 优先，缺失回退 ANN_DATE）生效，
  绝不按报告期末（REPORTING_PERIOD）生效——那是未来函数。
- 同一报告期多次披露 → 取公告日最新的一条，且以该（最新）公告日为生效日
  （只会延迟信息，不会泄漏未来）。
- TTM = 当期累计 + 上年年报 - 上年同期累计（Q4 即年报值）；上年数据缺失该期 NaN。
  TTM 的生效日 = max(当期公告日, 上年年报公告日)——上年年报若晚于当期披露
  （如年报晚于一季报），TTM 只能在两者都公开后才生效。
- 生效序列保证报告期单调不倒退：后公告的旧报告期事件（补披露/追溯调整）不覆盖新数据。

字段（date x code, float32，缓存 data/fund_panel/{field}.parquet + meta.json）：
    net_profit_ttm  归母净利润TTM   (NET_PRO_EXCL_MIN_INT_INC)
    revenue_ttm     营业总收入TTM   (TOT_OPERA_REV 缺失用 OPERA_REV)
    ocf_ttm         经营现金流TTM   (NET_CASH_FLOWS_OPERA_ACT)
    equity          归母净资产      (TOT_SHARE_EQUITY_EXCL_MIN_INT)
    assets          总资产          (TOTAL_ASSETS)
    liab            总负债          (TOTAL_LIAB)
    cost_ttm        营业成本TTM     (LESS_OPERA_COST)
    net_profit_yoy  净利润TTM同比
    revenue_yoy     营收TTM同比

市值：get_mktcap() = panel.close × 总股本（复用 qsys.neutralize.build_shares_table 缓存）。

容错：单个 parquet 缺失/损坏 → 跳过该股；本模块 import 自身不触碰任何数据文件。
"""

import json
import sys
import time
from concurrent.futures import ThreadPoolExecutor

import numpy as np
import pandas as pd

from qsys import data

FUND_DIR = data.DATA_ROOT / "fund_panel"
META_PATH = FUND_DIR / "meta.json"
INCOME_DIR = data.DATA_ROOT / "income"
CF_DIR = data.DATA_ROOT / "cash_flow"
BS_DIR = data.DATA_ROOT / "balance_sheet"

FIELDS = (
    "net_profit_ttm", "revenue_ttm", "ocf_ttm", "equity", "assets",
    "liab", "cost_ttm", "net_profit_yoy", "revenue_yoy",
)

_META_COLS = ["STATEMENT_TYPE", "REPORTING_PERIOD", "ANN_DATE", "ACTUAL_ANN_DATE"]

# 进程级懒加载缓存：field -> DataFrame(date x code, float32)
_CACHE = {}
# 市值缓存：(n_dates, last_date) -> DataFrame
_MKTCAP_CACHE = {}


def _get_panel_retry():
    """panel 读取失败等 60s 重试一次（v4 通用约束）。"""
    try:
        return data.get_panel("stock")
    except Exception:
        time.sleep(60)
        return data.get_panel("stock", refresh=True)


# ---------------------------------------------------------------------------
# 单股报表读取与 PIT 预处理
# ---------------------------------------------------------------------------

def _read_statement(path, value_cols):
    """读单张报表 parquet，只取所需列；缺列/损坏容错。返回 DataFrame 或 None。"""
    want = _META_COLS + value_cols
    try:
        return pd.read_parquet(path, columns=want)
    except Exception:
        pass
    try:  # 个别文件缺列时退回全量读再补列
        df = pd.read_parquet(path)
    except Exception:
        return None
    return df.reindex(columns=want)


def _prep(df, value_cols):
    """PIT 预处理：筛合并报表、解析报告期/公告日、同报告期取最新公告。

    返回 DataFrame(columns=[year, q, ann] + value_cols) 或 None。
    year/q 由 REPORTING_PERIOD 解析（月 3/6/9/12 → 季度 1..4，其余剔除）；
    ann = ACTUAL_ANN_DATE 优先，缺失回退 ANN_DATE。
    """
    if df is None or len(df) == 0:
        return None
    try:
        # STATEMENT_TYPE 可能是 str 或 int，统一转 str 比较
        df = df[df["STATEMENT_TYPE"].astype(str).str.strip() == "1"]
        if len(df) == 0:
            return None
        # 日期/报告期先 str() 再解析（整数直接 to_datetime 会被当纳秒时间戳）
        per = pd.to_numeric(df["REPORTING_PERIOD"].astype(str), errors="coerce")
        ann = pd.to_datetime(df["ACTUAL_ANN_DATE"].astype(str), errors="coerce")
        ann = ann.fillna(pd.to_datetime(df["ANN_DATE"].astype(str), errors="coerce"))
        out = pd.DataFrame({"per": per.values, "ann": ann.values})
        for c in value_cols:
            out[c] = pd.to_numeric(df[c], errors="coerce").values
        out = out.dropna(subset=["per", "ann"])
        if len(out) == 0:
            return None
        month = (out["per"] // 100 % 100).astype(int)
        out = out[month.isin([3, 6, 9, 12])]
        if len(out) == 0:
            return None
        out["year"] = (out["per"] // 10000).astype(int)
        out["q"] = ((out["per"] // 100 % 100).astype(int) // 3)
        # 同一报告期多次披露 → 取公告日最新（生效日也用该公告日，PIT 安全）
        out = out.sort_values(["per", "ann"]).drop_duplicates("per", keep="last")
        return out
    except Exception:
        return None


def _ttm(prep, col):
    """按报告期计算 TTM：(生效日, 报告期键, TTM值) 三个 ndarray。

    TTM = 当期累计 + 上年年报 - 上年同期累计；Q4 直接取年报累计值。
    生效日 = max(当期公告日, 上年年报公告日)，保证 TTM 只在成分都公开后可见。
    """
    y = prep["year"].to_numpy()
    q = prep["q"].to_numpy()
    key = y * 10 + q  # (year, quarter) 唯一键（_prep 已按报告期去重）
    vals = prep[col].to_numpy(dtype="float64")
    ann = prep["ann"].to_numpy(dtype="datetime64[ns]")
    s = pd.Series(vals, index=key)
    a = pd.Series(ann, index=key)
    prev_annual_key = (y - 1) * 10 + 4
    prev_same_key = (y - 1) * 10 + q
    pa = s.reindex(prev_annual_key).to_numpy()
    ps = s.reindex(prev_same_key).to_numpy()
    pa_ann = a.reindex(prev_annual_key).to_numpy()
    is_q4 = q == 4
    ttm = np.where(is_q4, vals, vals + pa - ps)
    eff = np.where(is_q4, ann, np.maximum(ann, pa_ann))  # NaT 传染 → 事件作废
    return eff, key, ttm


def _yoy(eff, key, ttm):
    """TTM 同比：(TTM - 上年同期TTM) / |上年同期TTM|；生效日取两期生效日较晚者。"""
    t = pd.Series(ttm, index=key)
    e = pd.Series(eff, index=key)
    prev_key = key - 10  # 上年同季度
    pt = t.reindex(prev_key).to_numpy()
    pe = e.reindex(prev_key).to_numpy()
    with np.errstate(invalid="ignore", divide="ignore"):
        yoy = (ttm - pt) / np.abs(pt)
    yoy = np.where(pt == 0, np.nan, yoy)
    return np.maximum(eff, pe), key, yoy


def _event_series(eff, key, vals):
    """事件列表 → PIT 事件序列 Series(index=生效日, value)。

    同一生效日多条取最新报告期；剔除报告期倒退事件（旧报告期不得覆盖新数据）。
    """
    ev = pd.DataFrame({"eff": eff, "per": key, "val": vals})
    ev = ev.dropna(subset=["eff", "val"])
    if len(ev) == 0:
        return None
    ev = ev.sort_values(["eff", "per"]).drop_duplicates("eff", keep="last")
    ev = ev[ev["per"] >= ev["per"].cummax()]
    if len(ev) == 0:
        return None
    return pd.Series(ev["val"].to_numpy(), index=pd.DatetimeIndex(ev["eff"]))


def _stock_fields(code):
    """单股全部字段的 PIT 事件序列：{field: Series(生效日 -> 值)}。全程容错。"""
    out = {}
    try:
        # ---- 利润表：净利润/营收/成本 TTM + 两个同比 ----
        inc = _prep(
            _read_statement(INCOME_DIR / f"{code}.parquet",
                            ["NET_PRO_EXCL_MIN_INT_INC", "TOT_OPERA_REV",
                             "OPERA_REV", "LESS_OPERA_COST"]),
            ["NET_PRO_EXCL_MIN_INT_INC", "TOT_OPERA_REV", "OPERA_REV",
             "LESS_OPERA_COST"])
        if inc is not None:
            # 营收：TOT_OPERA_REV 缺失回退 OPERA_REV（逐行）
            inc["_REV"] = inc["TOT_OPERA_REV"].fillna(inc["OPERA_REV"])
            for fld, col in (("net_profit_ttm", "NET_PRO_EXCL_MIN_INT_INC"),
                             ("revenue_ttm", "_REV"),
                             ("cost_ttm", "LESS_OPERA_COST")):
                eff, key, ttm = _ttm(inc, col)
                out[fld] = _event_series(eff, key, ttm)
                if fld == "net_profit_ttm":
                    out["net_profit_yoy"] = _event_series(*_yoy(eff, key, ttm))
                elif fld == "revenue_ttm":
                    out["revenue_yoy"] = _event_series(*_yoy(eff, key, ttm))
        # ---- 现金流量表：经营现金流 TTM ----
        cf = _prep(
            _read_statement(CF_DIR / f"{code}.parquet",
                            ["NET_CASH_FLOWS_OPERA_ACT"]),
            ["NET_CASH_FLOWS_OPERA_ACT"])
        if cf is not None:
            out["ocf_ttm"] = _event_series(*_ttm(cf, "NET_CASH_FLOWS_OPERA_ACT"))
        # ---- 资产负债表：时点值直接按公告日生效 ----
        bs = _prep(
            _read_statement(BS_DIR / f"{code}.parquet",
                            ["TOT_SHARE_EQUITY_EXCL_MIN_INT", "TOTAL_ASSETS",
                             "TOTAL_LIAB"]),
            ["TOT_SHARE_EQUITY_EXCL_MIN_INT", "TOTAL_ASSETS", "TOTAL_LIAB"])
        if bs is not None:
            eff = bs["ann"].to_numpy(dtype="datetime64[ns]")
            key = (bs["year"] * 10 + bs["q"]).to_numpy()
            for fld, col in (("equity", "TOT_SHARE_EQUITY_EXCL_MIN_INT"),
                             ("assets", "TOTAL_ASSETS"),
                             ("liab", "TOTAL_LIAB")):
                out[fld] = _event_series(eff, key, bs[col].to_numpy(dtype="float64"))
    except Exception:
        return {}
    return {k: v for k, v in out.items() if v is not None}


# ---------------------------------------------------------------------------
# 宽表构建 / 读取
# ---------------------------------------------------------------------------

def build_fund_panel(force=False):
    """构建基本面 PIT 日频宽表缓存 data/fund_panel/{field}.parquet + meta.json。

    缓存齐全且 force=False 时直接返回 meta。逐股读三大报表（线程池并行 IO），
    事件按公告日生效 → ffill 成日频对齐 panel.dates → float32 落盘。
    """
    if not force and META_PATH.exists():
        if all((FUND_DIR / f"{f}.parquet").exists() for f in FIELDS):
            try:
                with open(META_PATH, "r", encoding="utf-8") as fh:
                    return json.load(fh)
            except Exception:
                pass  # meta 损坏 → 重建

    t0 = time.time()
    panel = _get_panel_retry()
    codes = [str(c) for c in panel.codes]
    collected = {f: {} for f in FIELDS}
    n_ok = 0

    with ThreadPoolExecutor(max_workers=8) as pool:
        for code, fields in zip(codes, pool.map(_stock_fields, codes)):
            if fields:
                n_ok += 1
            for fld, s in fields.items():
                collected[fld][code] = s
            if n_ok and n_ok % 1000 == 0:
                print(f"[fundamental] 已处理 {n_ok} 只股票 "
                      f"({time.time() - t0:.0f}s)", file=sys.stderr)

    FUND_DIR.mkdir(parents=True, exist_ok=True)
    for fld in FIELDS:
        series = collected[fld]
        if series:
            # 先在事件日并集索引内逐列 ffill（各股事件日不同，直接 reindex(method=
            # 'ffill') 只按行取值，会把其他股票事件日行上的 NaN 带进来），再对齐交易日
            wide = pd.DataFrame(series).sort_index().ffill()
            wide = wide.reindex(panel.dates, method="ffill")
            wide = wide.reindex(columns=codes)
        else:
            wide = pd.DataFrame(index=panel.dates, columns=codes, dtype="float32")
        wide = wide.astype("float32")
        wide.to_parquet(FUND_DIR / f"{fld}.parquet")
        _CACHE.pop(fld, None)  # 使懒加载缓存失效

    meta = {
        "built_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "n_codes": len(codes),
        "n_with_data": n_ok,
        "start": str(panel.dates[0].date()) if len(panel.dates) else None,
        "end": str(panel.dates[-1].date()) if len(panel.dates) else None,
        "fields": list(FIELDS),
        "elapsed_sec": round(time.time() - t0, 1),
    }
    with open(META_PATH, "w", encoding="utf-8") as fh:
        json.dump(meta, fh, ensure_ascii=False, indent=2)
    return meta


def get_fund(field):
    """懒加载基本面宽表 DataFrame(date x code, float32)。缓存缺失时自动构建。"""
    if field not in FIELDS:
        raise KeyError(f"未知基本面字段 {field}，可选: {FIELDS}")
    cached = _CACHE.get(field)
    if cached is not None:
        return cached
    path = FUND_DIR / f"{field}.parquet"
    if not path.exists():
        build_fund_panel()
    wide = pd.read_parquet(path)
    wide.index = pd.to_datetime(wide.index)
    wide = wide.sort_index().astype("float32")
    _CACHE[field] = wide
    return wide


def get_mktcap(panel=None):
    """总市值宽表 = panel.close × 总股本（date x code, float64；非正置 NaN）。

    股本复用 qsys.neutralize.build_shares_table 的公告日 PIT 缓存。
    """
    from qsys import neutralize  # 延迟导入避免环形依赖
    if panel is None:
        panel = _get_panel_retry()
    sig = (len(panel.dates), str(panel.dates[-1]) if len(panel.dates) else "")
    cached = _MKTCAP_CACHE.get(sig)
    if cached is not None:
        return cached
    close = panel.close
    shares = neutralize.build_shares_table().reindex(
        index=close.index, columns=close.columns)
    cap = close.astype("float64") * shares.astype("float64")
    cap = cap.where(cap > 0)
    _MKTCAP_CACHE.clear()
    _MKTCAP_CACHE[sig] = cap
    return cap
