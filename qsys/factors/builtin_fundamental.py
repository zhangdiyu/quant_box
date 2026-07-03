# -*- coding: utf-8 -*-
"""
内置基本面因子（12个，ARCHITECTURE.md 第28节，category="fundamental"）。

全部基于 qsys.fundamental 的 PIT 日频宽表：财务数据按公告日生效（防未来函数），
市值 = close × 总股本（公告日 PIT 股本）。除零/非正分母一律 NaN 防护。
"""

import numpy as np

from qsys import fundamental as fnd
from qsys.factor import factor

# A股一年约243个交易日，用于"4个季度前"的日频近似（yoy 宽表按季度阶梯更新）
YEAR_TDAYS = 243


def _f(field, panel):
    """基本面宽表对齐到 panel 的日期/代码。"""
    return fnd.get_fund(field).reindex(
        index=panel.dates, columns=panel.close.columns)


def _safe_div(num, den, positive=False):
    """宽表除法防护：分母为0（positive=True 时非正）或缺失 → NaN，清洗 inf。"""
    den = den.where(den > 0) if positive else den.where(den != 0)
    res = num / den
    return res.replace([np.inf, -np.inf], np.nan)


@factor(name="ep_ttm", category="fundamental",
        description="盈利收益率：归母净利润TTM/总市值（市盈率倒数），财务数据按公告日PIT生效，越大越便宜。")
def ep_ttm(panel):
    return _safe_div(_f("net_profit_ttm", panel), fnd.get_mktcap(panel))


@factor(name="bp", category="fundamental",
        description="账面市值比：归母净资产/总市值（市净率倒数），经典价值因子，越大越便宜。")
def bp(panel):
    return _safe_div(_f("equity", panel), fnd.get_mktcap(panel))


@factor(name="sp_ttm", category="fundamental",
        description="营收市值比：营业总收入TTM/总市值（市销率倒数），对亏损股仍有区分度的价值因子。")
def sp_ttm(panel):
    return _safe_div(_f("revenue_ttm", panel), fnd.get_mktcap(panel))


@factor(name="ocfp_ttm", category="fundamental",
        description="现金流市值比：经营现金流TTM/总市值（市现率倒数），衡量真金白银的估值水平。")
def ocfp_ttm(panel):
    return _safe_div(_f("ocf_ttm", panel), fnd.get_mktcap(panel))


@factor(name="roe_ttm", category="fundamental",
        description="净资产收益率TTM：归母净利润TTM/归母净资产（净资产非正置NaN），核心盈利质量因子。")
def roe_ttm(panel):
    return _safe_div(_f("net_profit_ttm", panel), _f("equity", panel),
                     positive=True)


@factor(name="roa_ttm", category="fundamental",
        description="总资产收益率TTM：归母净利润TTM/总资产，衡量全部资产的盈利效率。")
def roa_ttm(panel):
    return _safe_div(_f("net_profit_ttm", panel), _f("assets", panel),
                     positive=True)


@factor(name="gross_margin_ttm", category="fundamental",
        description="毛利率TTM：（营业总收入-营业成本）TTM/营业总收入TTM，衡量产品盈利能力与竞争壁垒。")
def gross_margin_ttm(panel):
    rev = _f("revenue_ttm", panel)
    return _safe_div(rev - _f("cost_ttm", panel), rev, positive=True)


@factor(name="debt_ratio_neg", category="fundamental",
        description="资产负债率取负：-总负债/总资产，杠杆越低因子值越大（低杠杆为优）。")
def debt_ratio_neg(panel):
    return -_safe_div(_f("liab", panel), _f("assets", panel), positive=True)


@factor(name="profit_yoy", category="fundamental",
        description="净利润TTM同比增速：（当期TTM-上年同期TTM）/|上年同期TTM|，成长因子。")
def profit_yoy(panel):
    return _f("net_profit_yoy", panel)


@factor(name="revenue_yoy", category="fundamental",
        description="营收TTM同比增速：（当期TTM-上年同期TTM）/|上年同期TTM|，收入端成长因子。")
def revenue_yoy(panel):
    return _f("revenue_yoy", panel)


@factor(name="profit_accel", category="fundamental",
        description="盈利加速度：净利润TTM同比相对4个季度前（约243个交易日）的变化，捕捉增速拐点。")
def profit_accel(panel):
    yoy = _f("net_profit_yoy", panel)
    return yoy - yoy.shift(YEAR_TDAYS)


@factor(name="size_neg", category="fundamental",
        description="市值因子取负：-ln(总市值)，小市值为大值（A股经典小市值效应）。")
def size_neg(panel):
    return -np.log(fnd.get_mktcap(panel))
