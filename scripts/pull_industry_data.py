#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
行业指数基本信息 + 成分股拉取脚本（ARCHITECTURE.md 第6节）

【必读】必须等全量拉取（pull_full_market_data.py）完全结束后再运行本脚本！
AmazingData 同一账号并发登录会互相踢下线，并发运行会把正在进行的全量拉取踢断线。

流程：
    1. 复用 ad_common 登录 -> InfoData
    2. get_industry_base_info 取行业列表（若返回含 level 字段则只保留一级行业，否则全拿）
    3. 逐行业 get_industry_constituent 拉成分股（串行、每次 sleep 0.5s、失败重试1次）

输出：
    data/industry/base_info.parquet          行业指数基本信息（原始全量）
    data/industry/constituents.parquet       columns: industry_code, industry_name, code
    data/industry/constituents_raw.parquet   （仅当成分列名无法适配时落盘原始数据）
    日志：data/logs/pull_industry.log

注意：成分接口返回结构未知，脚本会打印首个返回的 columns，并对常见候选列名做
鲁棒适配；实在找不到成分股代码列时，把原始数据存到 constituents_raw.parquet
并在日志中说明，供人工检查后调整候选列名再跑。

用法（cwd 任意）：
    python scripts/pull_industry_data.py
"""

import re
import sys
import time
from pathlib import Path

# 保证从任意 cwd 运行都能 import 到同目录的 ad_common
sys.path.insert(0, str(Path(__file__).resolve().parent))

import pandas as pd
from tqdm import tqdm

import ad_common as adc

INDUSTRY_DIR = adc.OUTPUT_ROOT / "industry"
BASE_INFO_PATH = INDUSTRY_DIR / "base_info.parquet"
CONSTITUENTS_PATH = INDUSTRY_DIR / "constituents.parquet"
RAW_PATH = INDUSTRY_DIR / "constituents_raw.parquet"

SLEEP_SEC = 0.5  # 每个行业请求之间的间隔

# 返回结构未知，各字段做候选列名适配（大小写均覆盖）
INDEX_CODE_CANDIDATES = [
    "INDEX_CODE", "INDUSTRY_CODE", "INDU_CODE", "index_code", "industry_code", "_KEY",
]
CON_CODE_CANDIDATES = [
    "CON_CODE", "SECURITY_CODE", "STOCK_CODE", "CONSTITUENT_CODE", "SEC_CODE",
    "CODE", "con_code", "security_code", "stock_code", "code",
]
INDEX_NAME_CANDIDATES = [
    "INDEX_NAME", "INDUSTRY_NAME", "INDU_NAME", "LEVEL1_NAME",
    "index_name", "industry_name",
]
LEVEL_CANDIDATES = ["LEVEL_TYPE", "LEVEL", "INDUSTRY_LEVEL", "level_type", "level"]
OUTDATE_CANDIDATES = ["OUTDATE", "OUT_DATE", "outdate", "out_date"]


def _to_frame(obj):
    """接口可能返回 DataFrame 或 dict[code -> DataFrame]，统一转成单个 DataFrame。

    dict 的 key 存入 _KEY 列（可能就是行业代码）；index（可能是日期）reset 成普通列。
    """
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


def _pick_col(df, candidates):
    """在 df 中按候选顺序找第一个存在的列名，找不到返回 None。"""
    for c in candidates:
        if c in df.columns:
            return c
    return None


def _normalize_stock_code(code):
    """成分股代码归一化成与 kline 一致的 'XXXXXX.SH/SZ/BJ' 格式。

    已带后缀的原样返回；纯6位数字按首位推断交易所；其余原样返回（由日志暴露）。
    """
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


def fetch_base_info(info_data, logger):
    """拉行业指数基本信息。参数签名不确定，逐级降级尝试。"""
    attempts = (
        dict(local_path=adc.LOCAL_CACHE, is_local=False),
        dict(local_path=adc.LOCAL_CACHE),
        dict(),
    )
    last_err = None
    for kwargs in attempts:
        try:
            return info_data.get_industry_base_info(**kwargs)
        except TypeError as e:
            last_err = e
            continue
        except Exception as e:
            logger.error(f"get_industry_base_info 调用失败: {e}，重试1次")
            time.sleep(1.0)
            try:
                return info_data.get_industry_base_info(**kwargs)
            except Exception as e2:
                last_err = e2
                break
    raise RuntimeError(f"get_industry_base_info 最终失败: {last_err}")


def fetch_constituent(info_data, industry_code, logger):
    """拉单个行业的成分股，失败重试1次。参数签名不确定，TypeError 时降级。"""
    attempts = (
        dict(local_path=adc.LOCAL_CACHE, is_local=False),
        dict(local_path=adc.LOCAL_CACHE),
        dict(),
    )
    for trial in (1, 2):
        for kwargs in attempts:
            try:
                return info_data.get_industry_constituent([industry_code], **kwargs)
            except TypeError:
                continue
            except Exception as e:
                logger.error(f"{industry_code} 第{trial}次拉取失败: {e}")
                break
        if trial == 1:
            time.sleep(1.0)
    return None


def build_industry_list(base_df, logger):
    """从基本信息表提取 (行业代码, 行业名) 列表；有 level 字段则只留一级行业。"""
    df = base_df
    level_col = _pick_col(df, LEVEL_CANDIDATES)
    if level_col is not None:
        try:
            df = df[pd.to_numeric(df[level_col], errors="coerce") == 1]
            logger.info(f"按 {level_col}==1 筛选一级行业：{len(df)} 行")
        except Exception as e:
            logger.warning(f"level 字段 {level_col} 筛选失败（{e}），使用全部行业")
            df = base_df
    else:
        logger.info("基本信息无 level 字段，使用全部行业")

    code_col = _pick_col(df, INDEX_CODE_CANDIDATES)
    if code_col is None:
        raise RuntimeError(f"基本信息中找不到行业代码列，实际columns: {list(base_df.columns)}")
    name_col = _pick_col(df, INDEX_NAME_CANDIDATES)

    pairs = []
    seen = set()
    for _, row in df.iterrows():
        code = str(row[code_col]).strip()
        if not code or code == "nan" or code in seen:
            continue
        seen.add(code)
        name = str(row[name_col]).strip() if name_col else code
        pairs.append((code, name if name and name != "nan" else code))
    return pairs


def adapt_constituent_frame(df, industry_code, industry_name, logger, printed_flag):
    """把单个行业的成分返回适配成 (标准rows, 原始df)。

    标准rows: [(industry_code, industry_name, code), ...]；适配失败返回 ([], df原始)。
    """
    if not printed_flag["done"]:
        printed_flag["done"] = True
        logger.info(f"成分接口首个返回 columns: {list(df.columns)}")
        print(f"[pull_industry] 首个成分返回 columns: {list(df.columns)}")

    # 剔除已调出的历史成分（OUTDATE 非空的行）
    out_col = _pick_col(df, OUTDATE_CANDIDATES)
    if out_col is not None:
        mask = df[out_col].isna() | df[out_col].astype(str).str.strip().isin(["", "nan", "NaT", "None"])
        df = df[mask]

    con_col = _pick_col(df, CON_CODE_CANDIDATES)
    if con_col is None:
        return [], df

    name_col = _pick_col(df, INDEX_NAME_CANDIDATES)
    rows = []
    for _, row in df.iterrows():
        code = _normalize_stock_code(row[con_col])
        if not code or code == "nan":
            continue
        name = industry_name
        if name_col is not None:
            v = str(row[name_col]).strip()
            if v and v != "nan":
                name = v
        rows.append((str(industry_code), name, code))
    return rows, None


def main():
    logger = adc.get_logger("pull_industry", "pull_industry.log")
    logger.info("=== 行业数据拉取开始 ===")
    logger.info("提醒：请确认全量拉取已结束（同账号并发登录会互踢）")
    INDUSTRY_DIR.mkdir(parents=True, exist_ok=True)

    try:
        adc.login()
    except KeyError as e:
        logger.error(f"缺少环境变量 {e}（需要 AD_USERNAME/AD_PASSWORD/AD_HOST/AD_PORT）")
        sys.exit(1)
    info_data = adc.ad.InfoData()

    # --- 1. 行业基本信息 ---
    base_raw = fetch_base_info(info_data, logger)
    base_df = _to_frame(base_raw)
    if base_df is None or len(base_df) == 0:
        logger.error("get_industry_base_info 返回为空，退出")
        sys.exit(1)
    logger.info(f"行业基本信息 {len(base_df)} 行，columns: {list(base_df.columns)}")
    try:
        base_df.to_parquet(BASE_INFO_PATH, index=False)
        logger.info(f"已写 {BASE_INFO_PATH}")
    except Exception as e:
        logger.error(f"写 base_info.parquet 失败: {e}")

    industries = build_industry_list(base_df, logger)
    logger.info(f"待拉取行业 {len(industries)} 个")

    # --- 2. 逐行业拉成分（串行 + sleep + 重试1次） ---
    all_rows = []
    raw_frames = []
    printed_flag = {"done": False}
    failed = []
    pbar = tqdm(industries, desc="行业拉取", unit="个")
    for i, (icode, iname) in enumerate(pbar, start=1):
        pbar.set_postfix_str(iname[:20])
        result = fetch_constituent(info_data, icode, logger)
        df = _to_frame(result)
        if df is None or len(df) == 0:
            logger.warning(f"[{i}/{len(industries)}] {icode} {iname}: 无返回数据")
            failed.append(icode)
        else:
            rows, raw = adapt_constituent_frame(df, icode, iname, logger, printed_flag)
            if rows:
                all_rows.extend(rows)
                pbar.set_postfix_str(f"{iname[:16]} {len(rows)}只")
                logger.info(f"[{i}/{len(industries)}] {icode} {iname}: {len(rows)} 只成分")
            else:
                raw = raw.copy()
                raw["_REQ_INDUSTRY_CODE"] = str(icode)
                raw["_REQ_INDUSTRY_NAME"] = str(iname)
                raw_frames.append(raw)
                logger.warning(
                    f"[{i}/{len(industries)}] {icode} {iname}: 未找到成分代码列"
                    f"（columns: {list(df.columns)}），原始数据将存 constituents_raw.parquet"
                )
        adc.sleep_between_batches(SLEEP_SEC)

    # --- 3. 落盘 ---
    if all_rows:
        out = pd.DataFrame(all_rows, columns=["industry_code", "industry_name", "code"])
        out = out.drop_duplicates().reset_index(drop=True)
        out.to_parquet(CONSTITUENTS_PATH, index=False)
        logger.info(
            f"已写 {CONSTITUENTS_PATH}：{len(out)} 行，"
            f"{out['industry_code'].nunique()} 个行业，样例code: {out['code'].head(3).tolist()}"
        )
    else:
        logger.error("没有任何行业成功适配出成分股，未生成 constituents.parquet")

    if raw_frames:
        try:
            raw_all = pd.concat(raw_frames, ignore_index=True)
            # 列类型可能混杂，统一转字符串保证可写parquet
            raw_all = raw_all.astype(str)
            raw_all.to_parquet(RAW_PATH, index=False)
            logger.warning(
                f"有 {len(raw_frames)} 个行业的成分列名无法适配，原始数据已存 {RAW_PATH}，"
                f"请人工检查列名后在 CON_CODE_CANDIDATES 中补充再跑"
            )
        except Exception as e:
            logger.error(f"写 constituents_raw.parquet 失败: {e}")

    if failed:
        logger.warning(f"以下行业拉取失败（重试后仍无数据）: {failed}")
    logger.info("=== 行业数据拉取结束 ===")


if __name__ == "__main__":
    main()
