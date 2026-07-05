# -*- coding: utf-8 -*-
"""BBI主图策略全市场事件因子。"""

from qsys import bbi_main
from qsys.factor import factor


@factor(
    name="bbi_main",
    category="pattern",
    description="BBI主图事件强度：BBI回踩=2、520启动=1、超买回落卖点=-1",
)
def bbi_main_factor(panel):
    return bbi_main.wide_factor(panel)
