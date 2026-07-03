# -*- coding: utf-8 -*-
# =============================================================================
#
#   ██████████████████████████████████████████████████████████████████████
#   ██                                                                  ██
#   ██   警  告 ：本 文 件 未 经 实 测 ！ 本 机 无 QMT 环 境 ！           ██
#   ██                                                                  ██
#   ██   这只是 xtquant 封装【骨架】，接口按官方文档编写但从未真实运行。   ██
#   ██   任何实盘下单前，必须先在 QMT 模拟账户上逐函数完整验证！          ██
#   ██   直接用于实盘造成的资金损失，概不负责。                          ██
#   ██                                                                  ██
#   ██████████████████████████████████████████████████████████████████████
#
# =============================================================================
"""
qsys.broker.qmt_adapter — 迅投 QMT (miniQMT) 实盘适配骨架（契约：ARCHITECTURE.md 第34节）。

xtquant 未安装时本模块仍可 import（全部函数调用时抛 RuntimeError 并给出安装提示）。

────────────────────────────────────────────────────────────────────────────
接入文档（在有 QMT 环境的机器上按以下步骤操作）
────────────────────────────────────────────────────────────────────────────

一、准备 QMT 客户端（miniQMT 模式）
  1. 向你的券商申请开通 QMT 权限，并说明需要开放 miniQMT（Python/xtquant 外接）功能
     —— 多数券商需单独申请，通常有资金门槛。
  2. 下载安装券商定制版 QMT 交易端（如"国金证券QMT交易端"、"中信建投QMT"等）。
  3. 登录 QMT 时在登录界面勾选/选择【极简模式】（即 miniQMT）。
     交易期间 QMT 客户端必须保持登录运行，xtquant 通过本地目录与其通信。

二、安装 xtquant（二选一，推荐 B）
  A. pip 安装（版本可能与客户端不匹配）：
       C:\\Users\\Admin\\scoop\\apps\\python\\current\\python.exe -m pip install xtquant
  B. 使用 QMT 自带版本（官方推荐，保证与客户端匹配）：
     把 QMT 安装目录下的 xtquant 包（一般在
       <QMT安装目录>\\bin.x64\\Lib\\site-packages\\xtquant
     ）整体复制到本机 Python 的 site-packages 目录：
       C:\\Users\\Admin\\scoop\\apps\\python\\current\\Lib\\site-packages\\
     注意：xtquant 仅支持 Windows，且对 Python 版本有要求（常见支持 3.6-3.12，
     本机 Python 3.13 可能不被支持——不支持时需为交易单独装一个兼容版本的 Python）。

三、配置账号（F:\\quant\\data\\broker\\qmt_config.json，UTF-8）：
  {
    "mini_path": "C:\\\\国金证券QMT交易端\\\\userdata_mini",   ← QMT安装目录下的 userdata_mini
    "account_id": "你的资金账号",
    "account_type": "STOCK",
    "session_id": 20260703                                    ← 任意正整数，同机多连接需不同
  }
  该文件含账号信息，勿提交到任何代码仓库。

四、连通性测试（QMT 极简模式已登录的前提下）：
  cd F:\\quant
  python -c "from qsys.broker import qmt_adapter as q; q.connect(); print(q.query_asset()); print(q.query_positions()); q.disconnect()"

五、代码口径：本系统代码格式 600519.SH / 000001.SZ / 830799.BJ，与 xtquant 一致，无需转换。

六、验证顺序（强制）：先模拟账户 → 小资金单笔实测 → 才可接入 generate_orders 的批量单。
────────────────────────────────────────────────────────────────────────────
"""

import json
import threading

from qsys import data

CONFIG_PATH = data.DATA_ROOT / "broker" / "qmt_config.json"

# ---- xtquant 可选导入：失败不报错，调用任何函数时统一抛 RuntimeError ----
try:
    from xtquant import xtconstant                      # noqa: F401
    from xtquant.xttrader import XtQuantTrader          # noqa: F401
    from xtquant.xttype import StockAccount            # noqa: F401
    _XT_AVAILABLE = True
    _XT_IMPORT_ERROR = None
except Exception as _e:  # ImportError 及 dll 加载失败等
    _XT_AVAILABLE = False
    _XT_IMPORT_ERROR = str(_e)

_INSTALL_HINT = (
    "xtquant 不可用，无法对接QMT。请按 qsys/broker/qmt_adapter.py 顶部接入文档操作："
    "①券商开通miniQMT权限并安装QMT客户端(极简模式登录) "
    "②安装xtquant(pip install xtquant 或复制QMT自带包到site-packages) "
    "③配置 data/broker/qmt_config.json(mini_path/account_id/session_id)。"
    "注意：本适配器未经实测（本机无QMT环境），实盘前必须先在模拟账户验证。"
)

_LOCK = threading.Lock()
_TRADER = None    # XtQuantTrader 实例
_ACCOUNT = None   # StockAccount 实例


def _require_xtquant():
    if not _XT_AVAILABLE:
        raise RuntimeError(f"import xtquant 失败({_XT_IMPORT_ERROR})。{_INSTALL_HINT}")


def is_available():
    """xtquant 是否可导入（不代表 QMT 已连接）。"""
    return _XT_AVAILABLE


def load_config():
    """读 data/broker/qmt_config.json；缺失/非法抛 RuntimeError（附配置说明）。"""
    if not CONFIG_PATH.exists():
        raise RuntimeError(
            f"缺少配置文件 {CONFIG_PATH}。请创建（UTF-8），内容示例："
            '{"mini_path": "C:\\\\...QMT...\\\\userdata_mini", '
            '"account_id": "资金账号", "account_type": "STOCK", "session_id": 20260703}'
        )
    try:
        with open(CONFIG_PATH, "r", encoding="utf-8") as f:
            cfg = json.load(f)
    except Exception as e:
        raise RuntimeError(f"读取 {CONFIG_PATH} 失败: {e}")
    for k in ("mini_path", "account_id", "session_id"):
        if not cfg.get(k):
            raise RuntimeError(f"qmt_config.json 缺少必填字段 {k}")
    cfg.setdefault("account_type", "STOCK")
    return cfg


def connect():
    """连接本机运行中的 QMT(miniQMT) 并订阅交易账号。重复调用幂等。

    未实测：流程按 xtquant 官方文档编写（start → connect → subscribe）。
    """
    _require_xtquant()
    global _TRADER, _ACCOUNT
    with _LOCK:
        if _TRADER is not None:
            return {"connected": True, "note": "已连接（复用现有会话）"}
        cfg = load_config()
        trader = XtQuantTrader(str(cfg["mini_path"]), int(cfg["session_id"]))
        trader.start()
        rc = trader.connect()
        if rc != 0:
            raise RuntimeError(
                f"QMT连接失败(connect返回{rc})。请确认QMT客户端已以【极简模式】登录，"
                f"且 mini_path 指向其 userdata_mini 目录: {cfg['mini_path']}"
            )
        account = StockAccount(str(cfg["account_id"]), str(cfg.get("account_type", "STOCK")))
        rc = trader.subscribe(account)
        if rc != 0:
            trader.stop()
            raise RuntimeError(f"订阅账号失败(subscribe返回{rc})，请核对资金账号/账号类型")
        _TRADER, _ACCOUNT = trader, account
        return {"connected": True, "account_id": str(cfg["account_id"])}


def disconnect():
    """断开并释放连接。"""
    global _TRADER, _ACCOUNT
    with _LOCK:
        if _TRADER is not None:
            try:
                _TRADER.stop()
            except Exception:
                pass
        _TRADER, _ACCOUNT = None, None
    return {"connected": False}


def _require_connected():
    _require_xtquant()
    if _TRADER is None or _ACCOUNT is None:
        raise RuntimeError("尚未连接QMT，请先调用 qmt_adapter.connect()")


def order_stock(code, side, shares, price=None):
    """委托下单（未实测！）。side: buy/sell；price=None 用最新价市价委托，否则限价。

    返回 {"order_id": int}；order_id<0 表示柜台拒单。
    """
    _require_connected()
    side = str(side or "").strip().lower()
    if side not in ("buy", "sell"):
        raise ValueError("side 必须是 buy 或 sell")
    shares = int(shares)
    if shares <= 0 or shares % 100 != 0:
        raise ValueError("shares 必须是100的正整数倍")
    order_type = xtconstant.STOCK_BUY if side == "buy" else xtconstant.STOCK_SELL
    if price is None:
        price_type, px = xtconstant.LATEST_PRICE, 0.0   # 最新价市价
    else:
        px = float(price)
        if not (px > 0):
            raise ValueError("price 必须大于0")
        price_type = xtconstant.FIX_PRICE               # 限价
    order_id = _TRADER.order_stock(
        _ACCOUNT, str(code), order_type, shares, price_type, px,
        "qsys", "paper2live",  # strategy_name, order_remark
    )
    if order_id is None or int(order_id) < 0:
        raise RuntimeError(f"下单被拒(order_id={order_id})，请在QMT客户端查看拒单原因")
    return {"order_id": int(order_id), "code": str(code), "side": side, "shares": shares}


def cancel_order(order_id):
    """撤单（未实测！）。返回 {"ok": bool}。"""
    _require_connected()
    rc = _TRADER.cancel_order_stock(_ACCOUNT, int(order_id))
    return {"ok": rc == 0, "rc": int(rc)}


def query_positions():
    """查询实盘持仓（未实测！）→ [{code,volume,can_use_volume,avg_price,market_value}]。"""
    _require_connected()
    out = []
    for p in (_TRADER.query_stock_positions(_ACCOUNT) or []):
        out.append({
            "code": getattr(p, "stock_code", None),
            "volume": getattr(p, "volume", None),
            "can_use_volume": getattr(p, "can_use_volume", None),
            "avg_price": getattr(p, "avg_price", None),
            "market_value": getattr(p, "market_value", None),
        })
    return out


def query_asset():
    """查询资金（未实测！）→ {"cash","frozen_cash","market_value","total_asset"}。"""
    _require_connected()
    a = _TRADER.query_stock_asset(_ACCOUNT)
    if a is None:
        raise RuntimeError("查询资金返回空，请确认QMT连接状态")
    return {
        "cash": getattr(a, "cash", None),
        "frozen_cash": getattr(a, "frozen_cash", None),
        "market_value": getattr(a, "market_value", None),
        "total_asset": getattr(a, "total_asset", None),
    }
