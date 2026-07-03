# -*- coding: utf-8 -*-
"""
qsys.broker — 券商对接层（契约：ARCHITECTURE.md 第34节）。

- paper.py        模拟盘执行器（可直接使用）：目标持仓diff生成订单、按参考价成交、
                  持仓落盘 data/broker/paper_positions.json、逐笔写交易日志(note="paper")
- qmt_adapter.py  QMT/xtquant 实盘适配骨架（未经实测，本机无QMT环境，勿直接实盘）
"""

from qsys.broker.paper import (  # noqa: F401
    generate_orders,
    execute_paper,
    export_orders_csv,
    get_positions,
)
