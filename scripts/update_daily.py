#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
每日增量更新脚本

在 pull_full_market_data.py 完成过一次全量首拉之后，每个交易日运行本脚本，
把 kline/*.parquet 增量更新到最新交易日，并按需刷新财务报表。

增量逻辑：
    - 标的清单：每次重新获取历史代码表（含最新一天），自动纳入新上市股票/新发ETF
    - K线：只拉最近 --lookback-days 个交易日的窗口（默认10个交易日，覆盖节假日/补录），
      与已有 parquet 按日期去重合并（upsert），不会重复或丢失历史数据
    - 复权因子：默认走SDK本地缓存（is_local=True），只有除权除息发生时才会变化，
      不需要每天全量从服务端刷新
    - 财务报表：默认不刷新（季报频率很低），加 --with-financials 时才拉取并按
      (报告期, 报表类型, 实际公告日, 公告日) 去重合并，保留不同公告版本

关于并发：实测过用线程池并发多个批次，AmazingData底层的tgw客户端不是线程安全的——
不仅 backward_factor 的共享本地缓存表会被并发写坏，更严重的是并发请求触发过一次
C扩展的 Segmentation Fault 进程崩溃。因此本脚本固定单线程串行执行。

用法：
    python update_daily.py                        # 只更新行情
    python update_daily.py --with-financials       # 顺带刷新财务报表（建议每周跑一次即可）
    python update_daily.py --lookback-days 20      # 拉更长的回补窗口（例如脚本停跑了几天）

建议用 Windows 计划任务(Task Scheduler)在每个交易日收盘后（如18:00）调用本脚本。
"""

import argparse
import json

import pandas as pd
from tqdm import tqdm

import ad_common as adc

STATE_FILE = adc.OUTPUT_ROOT / "state.json"


def load_state():
    if STATE_FILE.exists():
        return json.loads(STATE_FILE.read_text(encoding="utf-8"))
    return {}


def save_state(state):
    STATE_FILE.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")


def pull_kline_batch_incremental(market_data, batch, begin_date, end_date, logger):
    kline_dict = market_data.query_kline(
        code_list=batch,
        begin_date=begin_date,
        end_date=end_date,
        period=adc.ad.constant.Period.day.value,
    )
    frames = adc.build_kline_frames(kline_dict, batch)

    ok = 0
    for code, df in frames.items():
        if adc.upsert_kline_parquet(df, adc.KLINE_DIR / f"{code}.parquet"):
            ok += 1
    logger.info(f"K线增量批次完成：{ok}/{len(batch)} 只有更新")


def pull_factor_batch_incremental(base_data, batch, logger):
    factor_df = adc.fetch_backward_factor(base_data, batch, is_local=True)
    ok = 0
    for code in batch:
        path = adc.KLINE_DIR / f"{code}.parquet"
        if not path.exists():
            continue
        kdf = pd.read_parquet(path)
        kdf = adc.attach_factor_column(kdf, factor_df, code)
        kdf.to_parquet(path)
        ok += 1
    logger.info(f"复权因子增量合并完成：{ok}/{len(batch)} 只")


def run(lookback_days, with_financials, sleep_sec, batch_size):
    logger = adc.get_logger("update_daily", "update_daily.log")
    logger.info("=== 每日增量更新开始 ===")

    base_data, market_data, info_data, calendar = adc.get_data_objects()
    end_date = calendar[-1]

    idx = max(-lookback_days, -len(calendar))
    begin_date = calendar[idx]
    logger.info(f"增量窗口：{begin_date} ~ {end_date}")

    stock_codes, etf_codes = adc.get_universe(base_data, end_date)
    logger.info(f"股票代码 {len(stock_codes)} 只，ETF代码 {len(etf_codes)} 只（含新上市/新发行）")
    code_names = adc.fetch_code_names(base_data)
    adc.save_code_list(stock_codes, etf_codes, code_names)
    logger.info(f"证券简称 {len(code_names)} 条")

    stock_set = set(stock_codes)
    codes = stock_codes + etf_codes
    batches = list(adc.chunked(codes, batch_size))
    logger.info(f"共 {len(codes)} 只标的，分 {len(batches)} 批")

    pbar = tqdm(batches, desc="增量更新", unit="批")
    for i, batch in enumerate(pbar, start=1):
        pbar.set_postfix_str(f"{len(batch)} 只")
        logger.info(f"--- 批次 {i}/{len(batches)}（{len(batch)} 只）---")
        try:
            pull_kline_batch_incremental(market_data, batch, begin_date, end_date, logger)
        except Exception as e:
            logger.error(f"K线增量批次 {i} 失败: {e}")

        if with_financials:
            stock_batch = [c for c in batch if c in stock_set]
            if stock_batch:
                try:
                    adc.pull_financial_batch(
                        info_data, stock_batch, logger, adc.upsert_financial_parquet
                    )
                except Exception as e:
                    logger.error(f"财务增量批次 {i} 失败: {e}")

        try:
            pull_factor_batch_incremental(base_data, batch, logger)
        except Exception as e:
            logger.error(f"复权因子增量批次 {i} 失败: {e}")

        adc.sleep_between_batches(sleep_sec)

    state = load_state()
    state["last_update_date"] = end_date
    state["last_with_financials"] = with_financials
    save_state(state)

    logger.info("=== 每日增量更新完成 ===")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="每日增量更新A股+ETF行情/财务数据")
    parser.add_argument(
        "--lookback-days", type=int, default=10, help="回补最近N个交易日的K线窗口"
    )
    parser.add_argument(
        "--with-financials", action="store_true", help="同时刷新财务三大报表（默认不刷新）"
    )
    parser.add_argument("--sleep", type=float, default=0.3, help="批次间隔秒数")
    parser.add_argument("--batch-size", type=int, default=adc.BATCH_SIZE, help="每批标的数量")
    args = parser.parse_args()

    run(args.lookback_days, args.with_financials, args.sleep, args.batch_size)
