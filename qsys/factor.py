# -*- coding: utf-8 -*-
"""
因子框架：注册、发现、计算。

因子 = 一个被 @factor 装饰的函数，输入 data.Panel，
返回 DataFrame(index=date, columns=code) 的因子值宽表。

因子只能使用截至当日的数据（回测框架自动用 t 日因子对齐 t+horizon 收益，
因子内部严禁 shift(-1) 等任何未来函数）。

因子文件放在 qsys/factors/ 下：
    builtin_*.py  内置因子（builtin=True）
    user_*.py     用户因子
load_all_factors() 会自动扫描导入。
"""

import importlib
import sys
from dataclasses import dataclass, field as dc_field
from pathlib import Path
from typing import Callable

from qsys import data

FACTORS_DIR = Path(__file__).parent / "factors"

_REGISTRY = {}


@dataclass
class FactorDef:
    name: str
    func: Callable
    category: str = "custom"
    description: str = ""
    module: str = ""

    @property
    def builtin(self):
        return self.module.startswith("builtin_")

    def meta(self):
        return {
            "name": self.name,
            "category": self.category,
            "description": self.description,
            "builtin": self.builtin,
            "module": self.module,
        }


def factor(name, category="custom", description=""):
    """因子注册装饰器。重复注册同名因子时覆盖（支持热重载）。"""

    def deco(func):
        module = getattr(func, "__module__", "") or ""
        _REGISTRY[name] = FactorDef(
            name=name, func=func, category=category,
            description=description, module=module.rsplit(".", 1)[-1],
        )
        return func

    return deco


def load_all_factors(reload=False):
    """扫描 qsys/factors/*.py 并导入（跳过 _ 前缀）。reload=True 时强制重新执行模块。"""
    if reload:
        _REGISTRY.clear()
    for path in sorted(FACTORS_DIR.glob("*.py")):
        if path.stem.startswith("_"):
            continue
        mod_name = f"qsys.factors.{path.stem}"
        try:
            if mod_name in sys.modules and reload:
                importlib.reload(sys.modules[mod_name])
            else:
                importlib.import_module(mod_name)
        except Exception as e:
            print(f"[factor] 加载 {path.name} 失败: {e}", file=sys.stderr)
    return len(_REGISTRY)


def list_factors():
    if not _REGISTRY:
        load_all_factors()
    return [d.meta() for d in sorted(_REGISTRY.values(), key=lambda d: (d.category, d.name))]


def get_factor(name):
    if not _REGISTRY:
        load_all_factors()
    if name not in _REGISTRY:
        raise KeyError(f"因子 {name} 未注册，现有: {sorted(_REGISTRY)}")
    return _REGISTRY[name]


def compute_factor(name, panel=None):
    """计算因子宽表。panel 缺省用 get_panel('stock')。"""
    fd = get_factor(name)
    if panel is None:
        panel = data.get_panel("stock")
    result = fd.func(panel)
    if not isinstance(result, data.pd.DataFrame):
        raise TypeError(f"因子 {name} 必须返回 DataFrame(date x code)，实际: {type(result)}")
    return result
