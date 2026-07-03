# -*- coding: utf-8 -*-
"""
股票池过滤：可交易性掩码（ST/退市风险、次新股、停牌、零成交）。

回测中启用过滤可显著提升结论可信度：实盘不会买ST股和上市几天的次新股，
停牌股也无法成交。本模块只依赖本地已有数据：
    - ST/退市标记：names.csv 的证券名称含 ST/*ST/退 判定（近似，无历史ST变更记录，
      用的是最新名称——已退市股名称含"退"会被全期剔除，属可接受的保守近似）
    - 上市天数：panel 中该股首个有效收盘价日期起算
    - 停牌/零成交：当日 close 为 NaN 或 volume<=0
"""

import numpy as np
import pandas as pd

from qsys import data

# 名称中含这些子串视为风险警示/退市（大小写不敏感）
_RISK_TOKENS = ("ST", "st", "退")


def risk_codes(codes=None):
    """返回名称含 ST/退 标记的代码集合。names.csv 缺失时返回空集。"""
    df = data.list_codes("stock")
    if codes is not None:
        codes = set(codes)
        df = df[df["code"].isin(codes)]
    bad = set()
    for code, name in zip(df["code"], df["name"]):
        s = str(name or "")
        if any(t in s for t in _RISK_TOKENS):
            bad.add(code)
    return bad


def tradeable_mask(panel=None, exclude_st=True, min_list_days=120, require_volume=True):
    """可交易掩码宽表 DataFrame(date x code, bool)。

    exclude_st:       剔除名称含 ST/退 的股票（整列False）
    min_list_days:    上市不足 N 个交易日的时期为 False（次新期）
    require_volume:   当日 close 为 NaN 或 volume<=0 为 False（停牌/无行情）
    """
    if panel is None:
        panel = data.get_panel("stock")
    close = panel.close
    mask = pd.DataFrame(True, index=close.index, columns=close.columns)

    if require_volume:
        mask &= close.notna() & (panel.volume > 0)

    if min_list_days and min_list_days > 0:
        # 每列从首个有效值起累计有效天数
        has = close.notna()
        age = has.cumsum()
        mask &= age >= int(min_list_days)

    if exclude_st:
        bad = risk_codes(close.columns)
        if bad:
            cols = [c for c in close.columns if c in bad]
            mask.loc[:, cols] = False

    return mask
