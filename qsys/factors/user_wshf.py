# -*- coding: utf-8 -*-
"""用户因子：王绍涵形态打分（契约 ARCHITECTURE.md §46，实现见 qsys/wshf.py）。"""

from qsys.factor import factor
from qsys import wshf


@factor(name="wshf", category="pattern",
        description="王绍涵因子：放量洗盘→一阳穿多线→回踩BBI主升浪形态打分")
def wshf_factor(panel):
    return wshf.wshf_wide(panel)
