#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
全A股分红数据拉取脚本（ARCHITECTURE.md 第27节）

【必读】必须等其他拉取脚本（pull_full_market_data.py / update_daily.py 等）
完全结束后再运行本脚本！AmazingData 同一账号并发登录会互相踢下线。

流程：
    1. 复用 ad_common 登录 -> InfoData
    2. 读 data/code_list.csv 取全部 type==stock 的代码
       （get_dividend 接口文档标注仅支持沪深A，北交所代码默认跳过并记日志）
    3. 分批（每批200）串行调用 get_dividend（每批 sleep 0.5s、失败重试1次，
       签名不确定时 TypeError 逐级降级）
    4. 各批返回 concat 成一张长表，列名原样保存 data/extras/dividend.parquet；
       DataFrame 返回时按接口文档以 MARKET_CODE 标识代码，dict 返回则以 key
       展开为 code 列。首个返回的 columns 打印并写日志（供读取层适配核对）。

日志：data/logs/pull_dividend.log

用法（cwd 任意）：
    python F:/quant/scripts/pull_dividend.py [--include-bj]
"""

import argparse
import sys
import time
from pathlib import Path

# 保证从任意 cwd 运行都能 import 到同目录的 ad_common
sys.path.insert(0, str(Path(__file__).resolve().parent))

import pandas as pd

import ad_common as adc

EXTRAS_DIR = adc.OUTPUT_ROOT / "extras"
OUT_PATH = EXTRAS_DIR / "dividend.parquet"
CODE_LIST_PATH = adc.OUTPUT_ROOT / "code_list.csv"

BATCH_SIZE = 200
SLEEP_SEC = 0.5


def load_stock_codes(logger, include_bj=False):
    """读 code_list.csv 取 stock 代码；默认剔除北交所（接口文档标注仅沪深A）。"""
    if not CODE_LIST_PATH.exists():
        logger.error(f"{CODE_LIST_PATH} 不存在，请先完成全量拉取")
        sys.exit(1)
    df = pd.read_csv(CODE_LIST_PATH, encoding="utf-8-sig")
    codes = df.loc[df["type"] == "stock", "code"].astype(str).tolist()
    codes = sorted(set(c.strip() for c in codes if c and c.strip()))
    if not include_bj:
        n_before = len(codes)
        codes = [c for c in codes if c.upper().endswith((".SH", ".SZ"))]
        skipped = n_before - len(codes)
        if skipped:
            logger.info(f"接口仅支持沪深A，跳过 {skipped} 个非沪深代码（--include-bj 可强制包含）")
    if not codes:
        logger.error("没有可用的股票代码")
        sys.exit(1)
    return codes


def call_dividend(info_data, batch, logger, tag):
    """单批 get_dividend，签名不确定 TypeError 逐级降级，失败重试1次。"""
    attempts = (
        dict(local_path=adc.LOCAL_CACHE, is_local=False),
        dict(local_path=adc.LOCAL_CACHE),
        dict(),
    )
    for trial in (1, 2):
        for kwargs in attempts:
            try:
                return info_data.get_dividend(batch, **kwargs)
            except TypeError:
                continue
            except Exception as e:
                logger.error(f"{tag} 第{trial}次调用失败: {e}")
                break
        if trial == 1:
            time.sleep(1.0)
    return None


def _to_frame(obj, logger):
    """DataFrame 原样（index 非 RangeIndex 时 reset）；dict 展开为 code 列。"""
    if obj is None:
        return None
    if isinstance(obj, pd.DataFrame):
        if len(obj) == 0:
            return None
        if not isinstance(obj.index, pd.RangeIndex):
            obj = obj.reset_index()
        return obj
    if isinstance(obj, dict):
        frames = []
        for key, df in obj.items():
            if not isinstance(df, pd.DataFrame) or len(df) == 0:
                continue
            if not isinstance(df.index, pd.RangeIndex):
                df = df.reset_index()
            else:
                df = df.copy()
            df["code"] = str(key)
            frames.append(df)
        if not frames:
            return None
        return pd.concat(frames, ignore_index=True)
    logger.warning(f"未知返回类型 {type(obj)}，忽略")
    return None


def main():
    parser = argparse.ArgumentParser(description="全A股分红数据拉取")
    parser.add_argument("--include-bj", action="store_true",
                        help="强制包含北交所代码（接口文档标注仅沪深A，默认跳过）")
    args = parser.parse_args()

    logger = adc.get_logger("pull_dividend", "pull_dividend.log")
    logger.info("=== 分红数据拉取开始 ===")
    logger.info("提醒：请确认其他拉取脚本已结束（同账号并发登录会互踢）")
    EXTRAS_DIR.mkdir(parents=True, exist_ok=True)

    try:
        adc.login()
    except KeyError as e:
        logger.error(f"缺少环境变量 {e}（需要 AD_USERNAME/AD_PASSWORD/AD_HOST/AD_PORT）")
        sys.exit(1)
    info_data = adc.ad.InfoData()

    codes = load_stock_codes(logger, include_bj=args.include_bj)
    batches = list(adc.chunked(codes, BATCH_SIZE))
    logger.info(f"股票代码 {len(codes)} 只，共 {len(batches)} 批（每批 {BATCH_SIZE}）")

    frames = []
    printed_columns = False
    for i, batch in enumerate(batches, start=1):
        tag = f"批次[{i}/{len(batches)}]"
        raw = call_dividend(info_data, batch, logger, tag)
        df = _to_frame(raw, logger)
        if df is None:
            logger.warning(f"{tag}: 无返回数据")
        else:
            if not printed_columns:
                printed_columns = True
                logger.info(f"get_dividend 首个返回 columns: {list(df.columns)}")
                print(f"[pull_dividend] 首个返回 columns: {list(df.columns)}")
            frames.append(df)
            logger.info(f"{tag}: {len(df)} 行")
        adc.sleep_between_batches(SLEEP_SEC)

    if not frames:
        logger.error("没有任何批次返回数据，未写 dividend.parquet")
    else:
        df = pd.concat(frames, ignore_index=True)
        try:
            df.to_parquet(OUT_PATH, index=False)
        except Exception as e:
            logger.warning(f"直接写parquet失败（{e}），降级为全列字符串重写")
            try:
                df.astype(str).to_parquet(OUT_PATH, index=False)
            except Exception as e2:
                logger.error(f"dividend.parquet 写入最终失败: {e2}")
                logger.info("=== 分红数据拉取结束 ===")
                return
        logger.info(f"已写 {OUT_PATH}：{len(df)} 行，columns: {list(df.columns)}")

    logger.info("=== 分红数据拉取结束 ===")


if __name__ == "__main__":
    main()
