# -*- coding: utf-8 -*-
"""
内置价格类因子：动量 / 反转 / 波动率 / 新高距离 / 均线乖离。

全部基于 data.Panel 宽表向量化计算（DataFrame: index=date, columns=code），
只使用当日及以前的数据，严禁任何未来函数（shift(-N) 等）。
"""

import numpy as np

from qsys.factor import factor


def _safe_div(num, den):
    """宽表除法保护：分母为 0 或缺失时结果为 NaN，并清洗掉 inf。"""
    res = num / den.where(den != 0)
    return res.replace([np.inf, -np.inf], np.nan)


@factor(name="mom_20", category="momentum",
        description="20日动量：过去20个交易日的后复权累计收益率，衡量短期价格趋势强度。")
def mom_20(panel):
    return panel.close_adj.pct_change(20, fill_method=None)


@factor(name="mom_60", category="momentum",
        description="60日动量：过去60个交易日的后复权累计收益率，衡量中期价格趋势强度。")
def mom_60(panel):
    return panel.close_adj.pct_change(60, fill_method=None)


@factor(name="mom_120", category="momentum",
        description="120日动量：过去120个交易日的后复权累计收益率，衡量长期价格趋势强度。")
def mom_120(panel):
    return panel.close_adj.pct_change(120, fill_method=None)


@factor(name="reversal_5", category="reversal",
        description="5日反转：过去5个交易日收益率取负，短期跌得越多因子值越大（博弈超跌反弹）。")
def reversal_5(panel):
    return -panel.close_adj.pct_change(5, fill_method=None)


@factor(name="volatility_20", category="volatility",
        description="20日波动率：过去20个交易日日收益率的标准差，衡量近期价格波动大小。")
def volatility_20(panel):
    return panel.returns.rolling(20).std()


@factor(name="high_52w", category="momentum",
        description="52周新高距离：当前后复权价相对近250日最高价的偏离（越接近0越接近新高，趋势越强）。")
def high_52w(panel):
    c = panel.close_adj
    return _safe_div(c, c.rolling(250).max()) - 1


@factor(name="ma20_bias", category="momentum",
        description="20日均线乖离率：后复权收盘价相对20日均线的偏离幅度，正值代表价格站上均线。")
def ma20_bias(panel):
    c = panel.close_adj
    return _safe_div(c, c.rolling(20).mean()) - 1
