#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
AmazingData 全量行情/财务数据抓取 - 公共模块

被 pull_full_market_data.py（全量首拉）和 update_daily.py（每日增量更新）共用。

数据落盘结构（每只标的一个文件，parquet 格式）：
    <AD_OUTPUT_DIR>/
        kline/{code}.parquet           日K线 OHLCV + 后复权因子(backward_factor)，股票+ETF
        balance_sheet/{code}.parquet   资产负债表，仅沪深A股
        income/{code}.parquet          利润表，仅沪深A股
        cash_flow/{code}.parquet       现金流量表，仅沪深A股
        code_list.csv                  最新一次抓取时的标的清单（code, type）
        state.json                     增量更新用的状态记录（update_daily.py 使用）
        logs/pull.log

环境变量：
    AD_USERNAME / AD_PASSWORD / AD_HOST / AD_PORT   AmazingData 登录凭证（必需）
    AD_OUTPUT_DIR   最终数据输出目录，默认 <项目根>/data
    AD_LOCAL_CACHE  AmazingData SDK 自身的本地缓存目录（hdf5），默认 <项目根>/ad_cache
"""

import logging
import os
import sys
import threading
import time
from pathlib import Path

import pandas as pd

import AmazingData as ad

BATCH_SIZE = 200
FULL_HISTORY_START_DATE = 20130101

_PROJECT_ROOT = Path(__file__).resolve().parent.parent
_output_path = Path(os.environ.get("AD_OUTPUT_DIR", "data"))
OUTPUT_ROOT = _output_path if _output_path.is_absolute() else _PROJECT_ROOT / _output_path
_cache_path = Path(os.environ.get("AD_LOCAL_CACHE", "ad_cache"))
LOCAL_CACHE = str(_cache_path if _cache_path.is_absolute() else _PROJECT_ROOT / _cache_path) + "//"

KLINE_DIR = OUTPUT_ROOT / "kline"
BALANCE_DIR = OUTPUT_ROOT / "balance_sheet"
INCOME_DIR = OUTPUT_ROOT / "income"
CASHFLOW_DIR = OUTPUT_ROOT / "cash_flow"
LOG_DIR = OUTPUT_ROOT / "logs"

FINANCIAL_TARGETS = {
    "balance_sheet": BALANCE_DIR,
    "income": INCOME_DIR,
    "cash_flow": CASHFLOW_DIR,
}


def ensure_dirs():
    for d in (KLINE_DIR, BALANCE_DIR, INCOME_DIR, CASHFLOW_DIR, LOG_DIR, Path(LOCAL_CACHE)):
        d.mkdir(parents=True, exist_ok=True)


def get_logger(name, logfile):
    ensure_dirs()
    # Windows控制台默认cp1252/gbk编码，直接打印中文日志会报UnicodeEncodeError
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    logger = logging.getLogger(name)
    logger.setLevel(logging.INFO)
    logger.handlers.clear()
    fmt = logging.Formatter("%(asctime)s [%(levelname)s] %(message)s")

    fh = logging.FileHandler(LOG_DIR / logfile, encoding="utf-8")
    fh.setFormatter(fmt)
    logger.addHandler(fh)

    sh = logging.StreamHandler(sys.stdout)
    sh.setFormatter(fmt)
    logger.addHandler(sh)
    return logger


def login():
    ad.login(
        username=os.environ["AD_USERNAME"],
        password=os.environ["AD_PASSWORD"],
        host=os.environ["AD_HOST"],
        port=int(os.environ["AD_PORT"]),
    )


def get_data_objects():
    """登录并返回 (base_data, market_data, info_data, calendar)"""
    login()
    base_data = ad.BaseData()
    calendar = base_data.get_calendar()
    market_data = ad.MarketData(calendar)
    info_data = ad.InfoData()
    return base_data, market_data, info_data, calendar


def get_universe(base_data, end_date, start_date=FULL_HISTORY_START_DATE):
    """全市场股票(沪深北A股，含历史退市) + ETF 历史代码表"""
    stock_codes = base_data.get_hist_code_list(
        security_type="EXTRA_STOCK_A",
        start_date=start_date,
        end_date=end_date,
        local_path=LOCAL_CACHE,
    )
    etf_codes = base_data.get_hist_code_list(
        security_type="EXTRA_ETF",
        start_date=start_date,
        end_date=end_date,
        local_path=LOCAL_CACHE,
    )
    return sorted(set(stock_codes)), sorted(set(etf_codes))


def fetch_code_names(base_data):
    """从银河每日证券信息提取当前股票和ETF简称，返回 {code: name}。"""
    names = {}
    for security_type in ("EXTRA_STOCK_A", "EXTRA_ETF"):
        try:
            info = base_data.get_code_info(security_type=security_type)
        except Exception:
            continue
        if info is None or len(info) == 0:
            continue
        df = info.copy()
        code_col = next(
            (c for c in ("code", "market_code", "MARKET_CODE", "wind_code")
             if c in df.columns),
            None,
        )
        symbol_col = next(
            (c for c in ("symbol", "name", "security_name", "SECURITY_NAME")
             if c in df.columns),
            None,
        )
        if symbol_col is None:
            continue
        codes = df[code_col].astype(str) if code_col else df.index.astype(str)
        for code, name in zip(codes, df[symbol_col]):
            code = str(code).upper().strip()
            name = "" if pd.isna(name) else str(name).strip()
            if code and name:
                names[code] = name
    return names


def save_code_list(stock_codes, etf_codes, names=None):
    """保存代码和简称；新接口缺名时保留旧文件中的名称。"""
    names = dict(names or {})
    path = OUTPUT_ROOT / "code_list.csv"
    if path.exists():
        try:
            old = pd.read_csv(path, dtype=str)
            if "name" in old.columns:
                for row in old[["code", "name"]].dropna().itertuples(index=False):
                    names.setdefault(str(row.code), str(row.name))
        except Exception:
            pass
    rows = (
        [(c, "stock", names.get(c, "")) for c in stock_codes]
        + [(c, "etf", names.get(c, "")) for c in etf_codes]
    )
    pd.DataFrame(rows, columns=["code", "type", "name"]).to_csv(
        path, index=False, encoding="utf-8-sig"
    )


def chunked(seq, size=BATCH_SIZE):
    seq = list(seq)
    for i in range(0, len(seq), size):
        yield seq[i : i + size]


def normalize_kline_df(df):
    """query_kline 返回的df是RangeIndex，日期在 kline_time 列里，这里改成以日期为index"""
    df = df.copy()
    df["kline_time"] = pd.to_datetime(df["kline_time"]).dt.normalize()
    df = df.set_index("kline_time").sort_index()
    df.index.name = "date"
    return df


def build_kline_frames(kline_dict, codes):
    """把K线dict转成 {code: df}，df已用日期做index，尚未合并复权因子"""
    out = {}
    for code in codes:
        raw = kline_dict.get(code)
        if raw is None or len(raw) == 0:
            continue
        out[code] = normalize_kline_df(raw)
    return out


def attach_factor_column(kdf, factor_df, code):
    """把复权因子DataFrame(index=日期,column=代码)里对应code的一列合并进kdf(index=日期)"""
    if factor_df is None or code not in getattr(factor_df, "columns", []):
        return kdf
    factor_series = factor_df[code].copy()
    factor_series.index = pd.to_datetime(factor_series.index).normalize()
    kdf = kdf.copy()
    kdf["backward_factor"] = factor_series.reindex(kdf.index).values
    return kdf


# get_backward_factor 底层是单一的共享本地缓存表（所有代码共用一份存储），
# 并发调用会互相覆盖导致数据丢失（曾实测复现）。用锁把该接口的调用串行化，
# K线(query_kline无本地缓存)和财务报表(每个代码独立缓存文件)不受影响，可以正常并发。
_factor_lock = threading.Lock()


def fetch_backward_factor(base_data, codes, is_local=False):
    with _factor_lock:
        return base_data.get_backward_factor(codes, local_path=LOCAL_CACHE, is_local=is_local)


def save_parquet(df, path: Path):
    if df is None or len(df) == 0:
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    df.to_parquet(path)
    return True


def upsert_kline_parquet(df_new, path: Path):
    """按日期index去重合并写入，用于增量更新"""
    if df_new is None or len(df_new) == 0:
        return False
    if path.exists():
        df_old = pd.read_parquet(path)
        df = pd.concat([df_old, df_new])
        df = df[~df.index.duplicated(keep="last")].sort_index()
    else:
        df = df_new.sort_index()
    path.parent.mkdir(parents=True, exist_ok=True)
    df.to_parquet(path)
    return True


def upsert_financial_parquet(df_new, path: Path):
    """增量保留不同公告版本；同一期、同一类型且公告日期相同才覆盖。"""
    if df_new is None or len(df_new) == 0:
        return False
    if path.exists():
        df_old = pd.read_parquet(path)
        df = pd.concat([df_old, df_new], ignore_index=True)
    else:
        df = df_new.reset_index(drop=True)
    key_cols = [c for c in ("REPORTING_PERIOD", "STATEMENT_TYPE",
                            "ACTUAL_ANN_DATE", "ANN_DATE") if c in df.columns]
    if key_cols:
        df = df.drop_duplicates(subset=key_cols, keep="last")
    path.parent.mkdir(parents=True, exist_ok=True)
    df.to_parquet(path, index=False)
    return True


def pull_financial_batch(info_data, batch, logger, upsert_fn):
    """三大财务报表；接口本身只支持沪深A股代码，ETF批次直接跳过"""
    for name, out_dir in FINANCIAL_TARGETS.items():
        func = getattr(info_data, f"get_{name}")
        try:
            result = func(batch, local_path=LOCAL_CACHE)
        except Exception as e:
            logger.error(f"{name} 批次调用失败: {e}")
            continue
        ok = 0
        for code, df in (result or {}).items():
            if upsert_fn(df, out_dir / f"{code}.parquet"):
                ok += 1
        if ok:
            # 每批仅一次，使已生成的基本面、股本 PIT 缓存知道有新公告。
            (out_dir / ".updated").touch()
        logger.info(f"{name} 批次完成：{ok}/{len(batch)} 只有数据")


def sleep_between_batches(seconds):
    if seconds > 0:
        time.sleep(seconds)
