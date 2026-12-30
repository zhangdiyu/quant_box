# -*- coding: utf-8 -*-
"""
基本面 PIT 日频宽表构建器（ARCHITECTURE.md 第28节契约）。

核心原则——PIT（Point-In-Time）正确性：
- 每条财务记录在**公告日**（ACTUAL_ANN_DATE 优先，缺失回退 ANN_DATE）生效，
  绝不按报告期末（REPORTING_PERIOD）生效——那是未来函数。
- 同一报告期的初报和修订逐个公告日生效，不用日后的更正改写历史。
- TTM = 当期累计 + 上年年报 - 上年同期累计（Q4 即年报值）；上年数据缺失该期 NaN。
  三个分量都公布后才可用。同比的分子、分母也必须按同一时点取数。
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
import weakref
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

# 进程级懒加载缓存：field -> (数据版本, DataFrame)
_CACHE = {}
_MKTCAP_CACHE = {}


def _pit_revision(*directories):
    """旧版缓存未保留修订。拉数批次结束时写入各表的更新时间。"""
    revision = ["pit-v2"]
    for directory in directories:
        try:
            revision.append((directory / ".updated").stat().st_mtime_ns)
        except FileNotFoundError:
            revision.append(0)
    return revision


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


def _dates(values):
    """统一 SDK 整数、含空值的浮点日期、ISO 日期或时间戳，按日处理。"""
    s = values.astype(str).str.strip().str.replace(r"\.0+$", "", regex=True)
    s = s.str.replace(r"^(\d{4})[-/](\d{2})[-/](\d{2})(?:[ T].*)?$", r"\1\2\3", regex=True)
    return pd.to_datetime(s.where(s.str.fullmatch(r"\d{8}")), format="%Y%m%d", errors="coerce")


def _prep(df, value_cols, *, shares=False):
    """按实际公告日重放各期报表，只合并同一日、同一报告期的重复记录。"""
    if df is None or len(df) == 0:
        return None
    try:
        df = df.reindex(columns=_META_COLS + value_cols).reset_index(drop=True)
        per = _dates(df["REPORTING_PERIOD"])
        ann = _dates(df["ACTUAL_ANN_DATE"]).fillna(_dates(df["ANN_DATE"]))
        consolidated = pd.to_numeric(df["STATEMENT_TYPE"], errors="coerce").eq(1).fillna(False)
        out = pd.DataFrame({"per": per, "ann": ann, "pref": consolidated})
        for c in value_cols:
            out[c] = pd.to_numeric(df[c], errors="coerce").astype("float64")
        out = out[per.dt.is_quarter_end & (ann >= per)]
        if shares:
            out = out[out["TOT_SHARE"].gt(0) & np.isfinite(out["TOT_SHARE"])]
        else:
            out = out[out["pref"]]
        if out.empty:
            return None
        out = out.sort_values(["ann", "per", "pref"]).drop_duplicates(["ann", "per"], keep="last")
        if shares:
            # 同期合并报表公布之前可使用普通报表，之后不再降级。
            out = out[out["pref"] == out.groupby("per")["pref"].cummax()].copy()
        out["year"] = out["per"].dt.year
        out["q"] = out["per"].dt.quarter
        return out
    except Exception:
        return None


def _flow_events(prep, col, *, with_yoy=False):
    """仅用截至每个公告日已知的累计值，计算最新报告期的 TTM 和同比。"""
    known = {}

    def ttm(k):
        current = known.get(k, np.nan)
        if k % 10 == 4:
            return current
        annual = (k // 10 - 1) * 10 + 4
        return current + known.get(annual, np.nan) - known.get(k - 10, np.nan)

    latest = 0
    values, growth = {}, {}
    for day, year, quarter, value in prep[["ann", "year", "q", col]].itertuples(
            index=False, name=None):
        key = year * 10 + quarter
        known[key] = value
        latest = max(latest, key)
        # 旧期修订可能改变最新一期的分量，故重新计算。一天多条以当日最终状态为准。
        values[day] = ttm(latest)
        if with_yoy:
            prev = ttm(latest - 10)
            growth[day] = (values[day] - prev) / abs(prev) if prev != 0 else np.nan
    return pd.Series(values), pd.Series(growth) if with_yoy else None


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
                out[fld], yoy = _flow_events(inc, col, with_yoy=fld != "cost_ttm")
                if yoy is not None:
                    out[fld.replace("_ttm", "_yoy")] = yoy
        # ---- 现金流量表：经营现金流 TTM ----
        cf = _prep(
            _read_statement(CF_DIR / f"{code}.parquet",
                            ["NET_CASH_FLOWS_OPERA_ACT"]),
            ["NET_CASH_FLOWS_OPERA_ACT"])
        if cf is not None:
            out["ocf_ttm"], _ = _flow_events(cf, "NET_CASH_FLOWS_OPERA_ACT")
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

    缓存齐全、版本匹配且 force=False 时直接返回 meta。逐股读三大报表（线程池并行 IO），
    事件按公告日生效 → ffill 成日频对齐 panel.dates → float32 落盘。
    """
    revision = _pit_revision(INCOME_DIR, CF_DIR, BS_DIR)
    if not force and META_PATH.exists():
        if all((FUND_DIR / f"{f}.parquet").exists() for f in FIELDS):
            try:
                with open(META_PATH, "r", encoding="utf-8") as fh:
                    meta = json.load(fh)
                    if meta.get("pit_revision") == revision:
                        return meta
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
            # 只填充没有事件的交易日。新报告的 TTM 缺分量时，不能沿用上期的值。
            wide = pd.DataFrame(
                {code: s.reindex(panel.dates, method="ffill") for code, s in series.items()},
                index=panel.dates, columns=codes, dtype="float32",
            )
        else:
            wide = pd.DataFrame(index=panel.dates, columns=codes, dtype="float32")
        wide.to_parquet(FUND_DIR / f"{fld}.parquet")
        _CACHE.pop(fld, None)  # 使懒加载缓存失效

    meta = {
        "pit_revision": revision,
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
    revision = _pit_revision(INCOME_DIR, CF_DIR, BS_DIR)
    cached = _CACHE.get(field)
    if cached is not None and cached[0] == revision:
        return cached[1]
    path = FUND_DIR / f"{field}.parquet"
    build_fund_panel()  # 同时校验旧版本和财报更新批次
    wide = pd.read_parquet(path)
    wide.index = pd.to_datetime(wide.index)
    wide = wide.sort_index().astype("float32")
    _CACHE[field] = revision, wide
    return wide


def get_mktcap(panel=None):
    """总市值宽表 = panel.close × 总股本（date x code, float64；非正置 NaN）。

    股本复用 qsys.neutralize.build_shares_table 的公告日 PIT 缓存。
    """
    from qsys import neutralize  # 延迟导入避免环形依赖
    if panel is None:
        panel = _get_panel_retry()
    close = panel.close
    sig = (id(close), tuple(_pit_revision(BS_DIR)))
    cached = _MKTCAP_CACHE.get(sig)
    if cached is not None and cached[0]() is close:
        return cached[1]
    shares = neutralize.build_shares_table().reindex(
        index=close.index, columns=close.columns)
    cap = close.astype("float64") * shares.astype("float64")
    cap = cap.where(cap > 0)
    _MKTCAP_CACHE.clear()
    _MKTCAP_CACHE[sig] = weakref.ref(close), cap
    return cap
