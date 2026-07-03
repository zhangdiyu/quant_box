#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
按需拉取单标的分钟K线（ARCHITECTURE.md 第27节）

【必读】必须等其他拉取脚本（pull_full_market_data.py / update_daily.py 等）
完全结束后再运行本脚本！AmazingData 同一账号并发登录会互相踢下线。

流程：
    复用 ad_common 登录 -> MarketData -> query_kline 指定分钟周期
    -> data/minutes/{code}_{period}.parquet（覆盖写；index=完整时间戳升序，
       保留盘中时分，columns 为接口返回的K线原始列）

日志：data/logs/pull_minutes.log

用法（cwd 任意）：
    python F:/quant/scripts/pull_minutes.py --code 600519.SH --days 30 --period 5m
    python F:/quant/scripts/pull_minutes.py --code 600519.SH,000001.SZ --period 1m

参数：
    --code    必填，标的代码，逗号分隔可多只
    --days    回看自然日天数，默认 30
    --period  分钟周期，默认 5m，可选 1m/3m/5m/10m/15m/30m/60m/120m
"""

import argparse
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path

# 保证从任意 cwd 运行都能 import 到同目录的 ad_common
sys.path.insert(0, str(Path(__file__).resolve().parent))

import pandas as pd

import ad_common as adc

MINUTES_DIR = adc.OUTPUT_ROOT / "minutes"
SLEEP_SEC = 0.5

# "--period 5m" -> ad.constant.Period.min5
PERIOD_ATTR = {
    "1m": "min1", "3m": "min3", "5m": "min5", "10m": "min10",
    "15m": "min15", "30m": "min30", "60m": "min60", "120m": "min120",
}


def resolve_period(period_str, logger):
    """把 '5m' 等映射到 ad.constant.Period 枚举值。"""
    attr = PERIOD_ATTR.get(period_str)
    if attr is None:
        logger.error(f"不支持的周期 {period_str}，可选: {sorted(PERIOD_ATTR)}")
        sys.exit(1)
    enum = getattr(adc.ad.constant.Period, attr, None)
    if enum is None:
        logger.error(f"AmazingData Period 枚举缺少 {attr}，请检查SDK版本")
        sys.exit(1)
    return enum.value


def _normalize_minute_kline(df):
    """分钟K线整理：kline_time 作 index（保留时分，不做 normalize）。"""
    df = df.copy()
    if "kline_time" in df.columns:
        df["kline_time"] = pd.to_datetime(df["kline_time"])
        df = df.set_index("kline_time")
    elif not isinstance(df.index, pd.DatetimeIndex):
        df.index = pd.to_datetime(df.index)
    df = df.sort_index()
    df.index.name = "datetime"
    return df


def pull_one(market_data, code, begin_date, end_date, period_value, period_str, logger):
    """拉单只分钟线并覆盖写盘，失败重试1次。"""
    raw = None
    for trial in (1, 2):
        try:
            result = market_data.query_kline(
                code_list=[code],
                begin_date=begin_date,
                end_date=end_date,
                period=period_value,
            ) or {}
            raw = result.get(code)
            break
        except Exception as e:
            logger.error(f"{code} 第{trial}次拉取失败: {e}")
            if trial == 1:
                time.sleep(1.0)
    if raw is None or len(raw) == 0:
        logger.error(f"{code}: 无返回数据，跳过")
        return False
    df = _normalize_minute_kline(raw)
    out_path = MINUTES_DIR / f"{code}_{period_str}.parquet"
    df.to_parquet(out_path)  # 覆盖写
    logger.info(
        f"{code}: {len(df)} 根 {period_str} K线（{df.index[0]} ~ {df.index[-1]}），"
        f"已写 {out_path}"
    )
    return True


def main():
    parser = argparse.ArgumentParser(description="按需拉取单标的分钟K线")
    parser.add_argument("--code", required=True, help="标的代码，如 600519.SH（逗号分隔可多只）")
    parser.add_argument("--days", type=int, default=30, help="回看自然日天数，默认30")
    parser.add_argument("--period", default="5m", choices=sorted(PERIOD_ATTR),
                        help="分钟周期，默认5m")
    args = parser.parse_args()

    logger = adc.get_logger("pull_minutes", "pull_minutes.log")
    logger.info("=== 分钟线拉取开始 ===")
    logger.info("提醒：请确认其他拉取脚本已结束（同账号并发登录会互踢）")
    MINUTES_DIR.mkdir(parents=True, exist_ok=True)

    codes = sorted(set(c.strip() for c in args.code.split(",") if c.strip()))
    if not codes:
        logger.error("--code 参数为空")
        sys.exit(1)
    days = max(1, int(args.days))
    now = datetime.now()
    begin_date = int((now - timedelta(days=days)).strftime("%Y%m%d"))
    end_date = int(now.strftime("%Y%m%d"))
    period_value = resolve_period(args.period, logger)
    logger.info(f"标的 {codes}，周期 {args.period}，{begin_date} ~ {end_date}")

    try:
        adc.login()
    except KeyError as e:
        logger.error(f"缺少环境变量 {e}（需要 AD_USERNAME/AD_PASSWORD/AD_HOST/AD_PORT）")
        sys.exit(1)
    base_data = adc.ad.BaseData()
    market_data = adc.ad.MarketData(base_data.get_calendar())

    ok = 0
    for i, code in enumerate(codes, start=1):
        try:
            if pull_one(market_data, code, begin_date, end_date,
                        period_value, args.period, logger):
                ok += 1
        except Exception as e:
            logger.error(f"{code} 拉取异常: {e}")
        if i < len(codes):
            adc.sleep_between_batches(SLEEP_SEC)

    logger.info(f"=== 分钟线拉取结束：{ok}/{len(codes)} 只成功 ===")


if __name__ == "__main__":
    main()
