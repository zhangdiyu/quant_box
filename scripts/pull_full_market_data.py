#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
全量A股+ETF历史数据首拉脚本

拉取范围：
    - 标的：沪深北全部A股（含历史退市）+ 沪深ETF，通过 get_hist_code_list 获取
    - 行情：日K线 OHLCV（2013-01-01 至今）+ 后复权因子，每只标的一个 parquet 文件
    - 财务：资产负债表/利润表/现金流量表（仅A股），每只标的一个 parquet 文件

按 --batch-size（默认200）分批拉取，避免单次请求代码数过多。
已存在的文件默认跳过（脚本可安全中断后重跑），加 --force 强制重新拉取。

关于并发：实测过用线程池并发多个批次，AmazingData底层的tgw客户端不是线程安全的——
不仅 backward_factor 的共享本地缓存表会被并发写坏（曾复现丢数据），
更严重的是并发请求直接触发过一次C扩展的 Segmentation Fault 进程崩溃。
因此本脚本固定单线程串行执行，不提供 --workers 选项。

用法：
    python pull_full_market_data.py                  # 全量拉取股票+ETF
    python pull_full_market_data.py --only stock      # 只拉股票
    python pull_full_market_data.py --limit 400       # 只拉前400只，用于联调测试
    python pull_full_market_data.py --force           # 忽略已有文件，全部重新拉取
"""

import argparse

import pandas as pd

import ad_common as adc


def pull_kline_batch(market_data, batch, end_date, force, logger):
    pending = batch if force else [
        c for c in batch if not (adc.KLINE_DIR / f"{c}.parquet").exists()
    ]
    if not pending:
        logger.info("K线批次全部已存在，跳过")
        return

    kline_dict = market_data.query_kline(
        code_list=pending,
        begin_date=adc.FULL_HISTORY_START_DATE,
        end_date=end_date,
        period=adc.ad.constant.Period.day.value,
    )
    frames = adc.build_kline_frames(kline_dict, pending)

    ok = 0
    for code, df in frames.items():
        if adc.save_parquet(df, adc.KLINE_DIR / f"{code}.parquet"):
            ok += 1
    logger.info(f"K线批次完成：{ok}/{len(pending)} 只有数据")


def pull_factor_batch(base_data, batch, logger):
    factor_df = adc.fetch_backward_factor(base_data, batch, is_local=False)
    ok = 0
    for code in batch:
        path = adc.KLINE_DIR / f"{code}.parquet"
        if not path.exists():
            continue
        kdf = pd.read_parquet(path)
        kdf = adc.attach_factor_column(kdf, factor_df, code)
        kdf.to_parquet(path)
        ok += 1
    logger.info(f"复权因子合并完成：{ok}/{len(batch)} 只")


def run(only, limit, force, sleep_sec, batch_size):
    logger = adc.get_logger("pull_full", "pull_full.log")
    logger.info("=== 全量数据首拉开始 ===")

    base_data, market_data, info_data, calendar = adc.get_data_objects()
    end_date = calendar[-1]

    stock_codes, etf_codes = adc.get_universe(base_data, end_date)
    logger.info(f"股票代码 {len(stock_codes)} 只，ETF代码 {len(etf_codes)} 只")
    adc.save_code_list(stock_codes, etf_codes)

    stock_set = set(stock_codes)
    codes = []
    if only in ("stock", "all"):
        codes += stock_codes
    if only in ("etf", "all"):
        codes += etf_codes
    if limit:
        codes = codes[:limit]

    batches = list(adc.chunked(codes, batch_size))
    logger.info(f"共 {len(codes)} 只标的，分 {len(batches)} 批，每批 {batch_size} 只")

    for i, batch in enumerate(batches, start=1):
        logger.info(f"--- 批次 {i}/{len(batches)}（{len(batch)} 只）---")
        try:
            pull_kline_batch(market_data, batch, end_date, force, logger)
        except Exception as e:
            logger.error(f"K线批次 {i} 失败: {e}")

        stock_batch = [c for c in batch if c in stock_set]
        if stock_batch:
            try:
                adc.pull_financial_batch(info_data, stock_batch, logger, adc.save_parquet)
            except Exception as e:
                logger.error(f"财务批次 {i} 失败: {e}")

        try:
            pull_factor_batch(base_data, batch, logger)
        except Exception as e:
            logger.error(f"复权因子批次 {i} 失败: {e}")

        adc.sleep_between_batches(sleep_sec)

    logger.info("=== 全量数据首拉完成 ===")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="全量A股+ETF历史数据首拉")
    parser.add_argument(
        "--only", choices=["stock", "etf", "all"], default="all", help="只拉股票/ETF/全部"
    )
    parser.add_argument("--limit", type=int, default=0, help="只拉前N只标的，用于联调测试")
    parser.add_argument("--force", action="store_true", help="忽略已有文件，强制重新拉取")
    parser.add_argument("--sleep", type=float, default=0.3, help="批次间隔秒数，避免请求过快")
    parser.add_argument("--batch-size", type=int, default=adc.BATCH_SIZE, help="每批标的数量")
    args = parser.parse_args()

    run(args.only, args.limit, args.force, args.sleep, args.batch_size)
