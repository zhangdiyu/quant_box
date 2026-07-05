#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
龙虎榜 / 大宗交易 / 融资融券汇总 拉取脚本（ARCHITECTURE.md 第17节）

【必读】必须等其他拉取脚本（pull_full_market_data.py / update_daily.py /
pull_industry_data.py）完全结束后再运行本脚本！AmazingData 同一账号并发登录
会互相踢下线，并发运行会把正在进行的拉取踢断线导致中断。

流程：
    1. 复用 ad_common 登录 -> InfoData
    2. 读 data/code_list.csv 取全部 type==stock 的代码
    3. 分批（每批200）串行调用（每批 sleep 0.5s、失败重试1次）：
       - get_long_hu_bang    龙虎榜
       - get_block_trading   大宗交易
       - get_margin_summary  融资融券成交汇总
       接口文档显示这三个接口示例用 is_local=False + local_path 缓存方案；
       签名不完全确定，TypeError 时逐级降级适配（含"接口不收code_list"的降级：
       get_margin_summary 文档显示为全市场按日汇总、无 code_list 参数，
       此时整市场只调一次，不再逐批）。
    4. 各批返回 concat 成一张长表（返回 dict 则以 key 为 code 列展开），
       列名原样保存 data/extras/{long_hu_bang,block_trading,margin_summary}.parquet；
       每类首个返回的 columns 打印并写日志（列结构未知，供后续读取层适配核对）。

日志：data/logs/pull_extras.log

用法（cwd 任意）：
    python scripts/pull_flow_extras.py [--only lhb|block|margin|all]
"""

import argparse
import sys
import time
from pathlib import Path

# 保证从任意 cwd 运行都能 import 到同目录的 ad_common
sys.path.insert(0, str(Path(__file__).resolve().parent))

import pandas as pd
from tqdm import tqdm

import ad_common as adc

EXTRAS_DIR = adc.OUTPUT_ROOT / "extras"
CODE_LIST_PATH = adc.OUTPUT_ROOT / "code_list.csv"

BATCH_SIZE = 200
SLEEP_SEC = 0.5  # 每批请求之间的间隔

# (任务key, InfoData方法名, 输出文件名)
TASKS = {
    "lhb": ("get_long_hu_bang", "long_hu_bang.parquet"),
    "block": ("get_block_trading", "block_trading.parquet"),
    "margin": ("get_margin_summary", "margin_summary.parquet"),
}


def load_stock_codes(logger):
    """读 code_list.csv，返回全部 stock 代码列表。"""
    if not CODE_LIST_PATH.exists():
        logger.error(f"{CODE_LIST_PATH} 不存在，请先完成全量拉取")
        sys.exit(1)
    df = pd.read_csv(CODE_LIST_PATH, encoding="utf-8-sig")
    codes = df.loc[df["type"] == "stock", "code"].astype(str).tolist()
    codes = sorted(set(c.strip() for c in codes if c and c.strip()))
    if not codes:
        logger.error("code_list.csv 中没有 stock 代码")
        sys.exit(1)
    return codes


def _to_frame(obj, logger):
    """接口可能返回 DataFrame 或 dict[code -> DataFrame]，统一转成单个长表。

    dict 展开时把 key 写入 code 列；DataFrame 非 RangeIndex 时 reset 成普通列
    （index 里可能藏着日期/代码信息），其余列名一律原样保留。
    """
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


def call_with_fallback(func, batch, logger):
    """按接口文档调用，签名不符时 TypeError 逐级降级。

    返回 (原始返回, used_codes)。used_codes=False 表示该接口不收 code_list
    （如 get_margin_summary 为全市场汇总），只需调用一次。
    带 code_list 的裸调用 func(batch) 不做尝试：若真实签名首参是 local_path，
    batch 会被误绑定且不报 TypeError，风险大于收益。
    """
    with_codes = (
        dict(local_path=adc.LOCAL_CACHE, is_local=False),
        dict(local_path=adc.LOCAL_CACHE),
    )
    for kwargs in with_codes:
        try:
            return func(batch, **kwargs), True
        except TypeError:
            continue
    without_codes = (
        dict(local_path=adc.LOCAL_CACHE, is_local=False),
        dict(local_path=adc.LOCAL_CACHE),
        dict(),
    )
    for kwargs in without_codes:
        try:
            return func(**kwargs), False
        except TypeError:
            continue
    raise TypeError(f"{getattr(func, '__name__', func)} 所有签名适配尝试均失败")


def fetch_batch(func, batch, logger, tag):
    """单批拉取，失败重试1次。返回 (原始返回|None, used_codes)。"""
    for trial in (1, 2):
        try:
            return call_with_fallback(func, batch, logger)
        except TypeError:
            raise  # 签名彻底不符，重试无意义
        except Exception as e:
            logger.error(f"{tag} 第{trial}次调用失败: {e}")
            if trial == 1:
                time.sleep(1.0)
    return None, True


def save_frames(frames, out_path, logger):
    """concat 各批结果并落盘，列名原样保留；类型混杂写失败时降级为字符串。"""
    if not frames:
        logger.error(f"{out_path.name}: 没有任何批次返回数据，未写文件")
        return
    df = pd.concat(frames, ignore_index=True)
    try:
        df.to_parquet(out_path, index=False)
    except Exception as e:
        logger.warning(f"{out_path.name} 直接写parquet失败（{e}），降级为全列字符串重写")
        try:
            df.astype(str).to_parquet(out_path, index=False)
        except Exception as e2:
            logger.error(f"{out_path.name} 写入最终失败: {e2}")
            return
    logger.info(f"已写 {out_path}：{len(df)} 行，columns: {list(df.columns)}")


def pull_one(info_data, key, codes, logger):
    """拉取一类数据（lhb/block/margin）。"""
    method_name, filename = TASKS[key]
    func = getattr(info_data, method_name, None)
    if func is None:
        logger.error(f"InfoData 没有 {method_name} 方法，跳过 {key}")
        return
    logger.info(f"--- {key} ({method_name}) 开始，共 {len(codes)} 只，每批 {BATCH_SIZE} ---")

    frames = []
    printed_columns = False
    batches = list(adc.chunked(codes, BATCH_SIZE))
    pbar = tqdm(batches, desc=f"{key} 拉取", unit="批")
    for i, batch in enumerate(pbar, start=1):
        tag = f"{key} 批次[{i}/{len(batches)}]"
        pbar.set_postfix_str(f"{len(batch)} 只")
        try:
            raw, used_codes = fetch_batch(func, batch, logger, tag)
        except TypeError as e:
            logger.error(f"{key}: {e}，跳过该数据类型")
            return
        df = _to_frame(raw, logger)
        if df is None:
            logger.warning(f"{tag}: 无返回数据")
        else:
            if not printed_columns:
                printed_columns = True
                logger.info(f"{key} 首个返回 columns: {list(df.columns)}")
                print(f"[pull_extras] {key} 首个返回 columns: {list(df.columns)}")
            frames.append(df)
            logger.info(f"{tag}: {len(df)} 行")
        if not used_codes:
            logger.info(f"{key}: 接口不接收 code_list（全市场汇总），只调用一次")
            break
        adc.sleep_between_batches(SLEEP_SEC)

    save_frames(frames, EXTRAS_DIR / filename, logger)


def main():
    parser = argparse.ArgumentParser(description="龙虎榜/大宗交易/两融汇总拉取")
    parser.add_argument(
        "--only", choices=["lhb", "block", "margin", "all"], default="all",
        help="只拉取指定类型，默认 all",
    )
    args = parser.parse_args()
    keys = list(TASKS) if args.only == "all" else [args.only]

    logger = adc.get_logger("pull_extras", "pull_extras.log")
    logger.info("=== 龙虎榜/大宗/两融数据拉取开始 ===")
    logger.info("提醒：请确认其他拉取脚本已结束（同账号并发登录会互踢）")
    EXTRAS_DIR.mkdir(parents=True, exist_ok=True)

    try:
        adc.login()
    except KeyError as e:
        logger.error(f"缺少环境变量 {e}（需要 AD_USERNAME/AD_PASSWORD/AD_HOST/AD_PORT）")
        sys.exit(1)
    info_data = adc.ad.InfoData()

    codes = load_stock_codes(logger)
    logger.info(f"股票代码 {len(codes)} 只，任务: {keys}")

    for key in keys:
        try:
            pull_one(info_data, key, codes, logger)
        except Exception as e:
            logger.error(f"{key} 拉取过程异常终止: {e}")

    logger.info("=== 龙虎榜/大宗/两融数据拉取结束 ===")


if __name__ == "__main__":
    main()
