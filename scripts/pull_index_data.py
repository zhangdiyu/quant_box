#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
指数日K + 指数成分股拉取脚本（ARCHITECTURE.md 第27节）

【必读】必须等其他拉取脚本（pull_full_market_data.py / update_daily.py 等）
完全结束后再运行本脚本！AmazingData 同一账号并发登录会互相踢下线。

流程：
    1. 复用 ad_common 登录 -> BaseData/MarketData/InfoData
    2. query_kline 拉六大常用基准指数 2013 至今日线（§26 COMMON_BENCHMARKS）
       -> data/index/{code}.parquet（结构同个股K线：index=date，columns含
          open/high/low/close/volume/amount 等，指数无复权因子列）
    3. get_index_constituent(['000300.SH','000905.SH']) 拉沪深300/中证500成分
       -> data/index/constituents.parquet（标准化列：index_code,index_name,
          code,in_date,out_date；out_date 为空=当前在册。列名自适应，适配失败
          时原始数据存 constituents_raw.parquet 供人工核对）

日志：data/logs/pull_index.log

用法（cwd 任意）：
    python F:/quant/scripts/pull_index_data.py
"""

import re
import sys
import time
from datetime import datetime
from pathlib import Path

# 保证从任意 cwd 运行都能 import 到同目录的 ad_common
sys.path.insert(0, str(Path(__file__).resolve().parent))

import pandas as pd

import ad_common as adc

INDEX_DIR = adc.OUTPUT_ROOT / "index"
CONSTITUENTS_PATH = INDEX_DIR / "constituents.parquet"
RAW_PATH = INDEX_DIR / "constituents_raw.parquet"

SLEEP_SEC = 0.5

# §26 qsys/index_data.COMMON_BENCHMARKS 的六大基准（脚本不 import qsys，保持独立）
INDEX_CODES = {
    "000300.SH": "沪深300",
    "000905.SH": "中证500",
    "000852.SH": "中证1000",
    "000001.SH": "上证指数",
    "399006.SZ": "创业板指",
    "899050.BJ": "北证50",
}
CONSTITUENT_INDEXES = ["000300.SH", "000905.SH"]

# 成分返回列名候选（接口文档：INDEX_CODE/CON_CODE/INDATE/OUTDATE/INDEX_NAME，仍做冗余适配）
INDEX_CODE_CANDIDATES = ["INDEX_CODE", "index_code", "_KEY"]
CON_CODE_CANDIDATES = [
    "CON_CODE", "SECURITY_CODE", "STOCK_CODE", "CONSTITUENT_CODE",
    "SEC_CODE", "CODE", "con_code", "code",
]
INDEX_NAME_CANDIDATES = ["INDEX_NAME", "index_name"]
INDATE_CANDIDATES = ["INDATE", "IN_DATE", "indate", "in_date"]
OUTDATE_CANDIDATES = ["OUTDATE", "OUT_DATE", "outdate", "out_date"]


def _pick_col(df, candidates):
    for c in candidates:
        if c in df.columns:
            return c
    return None


def _normalize_index_kline(df):
    """指数K线整理成与个股 kline 一致：index=date(DatetimeIndex升序)。"""
    df = df.copy()
    if "kline_time" in df.columns:
        return adc.normalize_kline_df(df)
    if not isinstance(df.index, pd.DatetimeIndex):
        df.index = pd.to_datetime(df.index)
    df.index = df.index.normalize()
    df = df.sort_index()
    df.index.name = "date"
    return df


def pull_index_kline(market_data, logger):
    """六大指数日K，2013至今。整批拉一次，缺的逐个补拉（各重试1次）。"""
    end_date = int(datetime.now().strftime("%Y%m%d"))
    codes = list(INDEX_CODES)
    logger.info(f"拉取指数日K {codes}，{adc.FULL_HISTORY_START_DATE} ~ {end_date}")

    kline_dict = {}
    try:
        kline_dict = market_data.query_kline(
            code_list=codes,
            begin_date=adc.FULL_HISTORY_START_DATE,
            end_date=end_date,
            period=adc.ad.constant.Period.day.value,
        ) or {}
    except Exception as e:
        logger.error(f"指数K线整批拉取失败: {e}，将逐个重试")

    ok = 0
    for code in codes:
        raw = kline_dict.get(code)
        if raw is None or len(raw) == 0:
            # 逐个补拉，重试1次
            for trial in (1, 2):
                try:
                    single = market_data.query_kline(
                        code_list=[code],
                        begin_date=adc.FULL_HISTORY_START_DATE,
                        end_date=end_date,
                        period=adc.ad.constant.Period.day.value,
                    ) or {}
                    raw = single.get(code)
                    break
                except Exception as e:
                    logger.error(f"{code} 第{trial}次单独拉取失败: {e}")
                    if trial == 1:
                        time.sleep(1.0)
            adc.sleep_between_batches(SLEEP_SEC)
        if raw is None or len(raw) == 0:
            logger.error(f"{code} {INDEX_CODES[code]}: 无返回数据，跳过")
            continue
        try:
            df = _normalize_index_kline(raw)
            df.to_parquet(INDEX_DIR / f"{code}.parquet")
            ok += 1
            logger.info(
                f"{code} {INDEX_CODES[code]}: {len(df)} 行 "
                f"({df.index[0].date()} ~ {df.index[-1].date()})，已写 {code}.parquet"
            )
        except Exception as e:
            logger.error(f"{code} 落盘失败: {e}")
    logger.info(f"指数日K完成：{ok}/{len(codes)} 个")


def fetch_constituent(info_data, codes, logger):
    """拉指数成分，签名不确定时 TypeError 逐级降级，失败重试1次。"""
    attempts = (
        dict(local_path=adc.LOCAL_CACHE, is_local=False),
        dict(local_path=adc.LOCAL_CACHE),
        dict(),
    )
    for trial in (1, 2):
        for kwargs in attempts:
            try:
                return info_data.get_index_constituent(codes, **kwargs)
            except TypeError:
                continue
            except Exception as e:
                logger.error(f"get_index_constituent 第{trial}次失败: {e}")
                break
        if trial == 1:
            time.sleep(1.0)
    return None


def _to_frame(obj):
    """DataFrame 或 dict[code -> DataFrame] 统一转单个长表（dict key 存 _KEY 列）。"""
    if obj is None:
        return None
    if isinstance(obj, pd.DataFrame):
        return obj.reset_index() if len(obj) else None
    if isinstance(obj, dict):
        frames = []
        for key, df in obj.items():
            if not isinstance(df, pd.DataFrame) or len(df) == 0:
                continue
            df = df.reset_index()
            df["_KEY"] = str(key)
            frames.append(df)
        if not frames:
            return None
        return pd.concat(frames, ignore_index=True)
    return None


def _normalize_stock_code(code):
    """成分股代码归一化成 'XXXXXX.SH/SZ/BJ'（与 kline 一致）。"""
    s = str(code).strip()
    if re.fullmatch(r"\d{6}\.(SH|SZ|BJ|sh|sz|bj)", s):
        return s[:7] + s[7:].upper()
    if re.fullmatch(r"\d{6}", s):
        if s[0] == "6":
            return s + ".SH"
        if s[0] in ("0", "3"):
            return s + ".SZ"
        if s[0] in ("4", "8", "9"):
            return s + ".BJ"
    return s


def _clean_date(v):
    """INDATE/OUTDATE 转 'YYYY-MM-DD' 字符串；空/nan 返回空串。"""
    s = str(v).strip()
    if not s or s.lower() in ("nan", "nat", "none"):
        return ""
    try:
        ts = pd.to_datetime(s, errors="coerce")
        return "" if pd.isna(ts) else ts.strftime("%Y-%m-%d")
    except Exception:
        return s


def pull_constituents(info_data, logger):
    """沪深300/中证500成分股 -> constituents.parquet（含 in_date/out_date）。"""
    logger.info(f"拉取指数成分 {CONSTITUENT_INDEXES}")
    raw = fetch_constituent(info_data, CONSTITUENT_INDEXES, logger)
    df = _to_frame(raw)
    if df is None or len(df) == 0:
        logger.error("get_index_constituent 返回为空，未生成 constituents.parquet")
        return
    logger.info(f"成分接口返回 {len(df)} 行，columns: {list(df.columns)}")
    print(f"[pull_index] 成分返回 columns: {list(df.columns)}")

    con_col = _pick_col(df, CON_CODE_CANDIDATES)
    if con_col is None:
        try:
            df.astype(str).to_parquet(RAW_PATH, index=False)
            logger.warning(
                f"未找到成分代码列（columns: {list(df.columns)}），"
                f"原始数据已存 {RAW_PATH}，请人工核对后补充 CON_CODE_CANDIDATES 再跑"
            )
        except Exception as e:
            logger.error(f"写 constituents_raw.parquet 失败: {e}")
        return

    icode_col = _pick_col(df, INDEX_CODE_CANDIDATES)
    iname_col = _pick_col(df, INDEX_NAME_CANDIDATES)
    in_col = _pick_col(df, INDATE_CANDIDATES)
    out_col = _pick_col(df, OUTDATE_CANDIDATES)

    rows = []
    for _, row in df.iterrows():
        code = _normalize_stock_code(row[con_col])
        if not code or code == "nan":
            continue
        icode = str(row[icode_col]).strip() if icode_col else ""
        if not icode or icode == "nan":
            icode = ""
        iname = str(row[iname_col]).strip() if iname_col else ""
        if not iname or iname == "nan":
            iname = INDEX_CODES.get(icode, icode)
        rows.append((
            icode, iname, code,
            _clean_date(row[in_col]) if in_col else "",
            _clean_date(row[out_col]) if out_col else "",
        ))
    if not rows:
        logger.error("成分适配后为空，未生成 constituents.parquet")
        return
    out = pd.DataFrame(
        rows, columns=["index_code", "index_name", "code", "in_date", "out_date"]
    ).drop_duplicates().reset_index(drop=True)
    out.to_parquet(CONSTITUENTS_PATH, index=False)
    n_active = int((out["out_date"] == "").sum())
    logger.info(
        f"已写 {CONSTITUENTS_PATH}：{len(out)} 行（当前在册 {n_active}），"
        f"{out['index_code'].nunique()} 个指数，样例code: {out['code'].head(3).tolist()}"
    )


def main():
    logger = adc.get_logger("pull_index", "pull_index.log")
    logger.info("=== 指数数据拉取开始 ===")
    logger.info("提醒：请确认其他拉取脚本已结束（同账号并发登录会互踢）")
    INDEX_DIR.mkdir(parents=True, exist_ok=True)

    try:
        adc.login()
    except KeyError as e:
        logger.error(f"缺少环境变量 {e}（需要 AD_USERNAME/AD_PASSWORD/AD_HOST/AD_PORT）")
        sys.exit(1)

    base_data = adc.ad.BaseData()
    calendar = base_data.get_calendar()
    market_data = adc.ad.MarketData(calendar)
    info_data = adc.ad.InfoData()

    try:
        pull_index_kline(market_data, logger)
    except Exception as e:
        logger.error(f"指数日K拉取异常终止: {e}")
    adc.sleep_between_batches(SLEEP_SEC)
    try:
        pull_constituents(info_data, logger)
    except Exception as e:
        logger.error(f"指数成分拉取异常终止: {e}")

    logger.info("=== 指数数据拉取结束 ===")


if __name__ == "__main__":
    main()
