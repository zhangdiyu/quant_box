# -*- coding: utf-8 -*-
"""
内置量能/流动性类因子：量比 / Amihud非流动性 / CLV资金流 / 成交额稳定性。

全部基于 data.Panel 宽表向量化计算（DataFrame: index=date, columns=code），
只使用当日及以前的数据，严禁任何未来函数。
"""

import numpy as np

from qsys.factor import factor


def _safe_div(num, den):
    """宽表除法保护：分母为 0 或缺失时结果为 NaN，并清洗掉 inf。"""
    res = num / den.where(den != 0)
    return res.replace([np.inf, -np.inf], np.nan)


@factor(name="amount_ratio_5_20", category="volume",
        description="量比因子：近5日平均成交额与近20日平均成交额之比，衡量近期放量程度。")
def amount_ratio_5_20(panel):
    amt = panel.amount
    return _safe_div(amt.rolling(5).mean(), amt.rolling(20).mean())


@factor(name="amihud_20", category="liquidity",
        description="Amihud非流动性（取负）：|日收益|/成交额 的20日均值乘以-1e9，值越大代表流动性越好。")
def amihud_20(panel):
    amt = panel.amount.where(panel.amount > 0)
    illiq = _safe_div(panel.returns.abs(), amt)
    return -(illiq.rolling(20).mean() * 1e9)


@factor(name="clv_flow_5", category="volume",
        description="CLV资金流：近5日(成交额×收盘位置系数)之和除以近20日成交额之和，衡量资金净流入强度。")
def clv_flow_5(panel):
    h, l, c = panel.high, panel.low, panel.close
    rng = h - l
    # clv=(2*close-high-low)/(high-low)；high==low 时定义为0，价格缺失日保持NaN
    clv = _safe_div(2 * c - h - l, rng)
    clv = clv.mask(rng == 0, 0.0)
    mfv = panel.amount * clv
    return _safe_div(mfv.rolling(5).sum(), panel.amount.rolling(20).sum())


@factor(name="turn_std_20", category="liquidity",
        description="成交额稳定性：成交额20日变异系数(标准差/均值)取负，成交越平稳因子值越大。")
def turn_std_20(panel):
    amt = panel.amount
    return -_safe_div(amt.rolling(20).std(), amt.rolling(20).mean())
