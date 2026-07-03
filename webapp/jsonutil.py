# -*- coding: utf-8 -*-
"""JSON清洗工具：供 webapp/routers/*.py 复用（NaN/inf→None、numpy/pandas类型→原生）。"""

import math

import numpy as np
import pandas as pd


def clean_json(obj):
    """递归清洗为JSON安全对象。"""
    if obj is None:
        return None
    if isinstance(obj, (str, bool, int)):
        return obj
    if isinstance(obj, float):
        return None if (math.isnan(obj) or math.isinf(obj)) else obj
    if isinstance(obj, (np.integer,)):
        return int(obj)
    if isinstance(obj, (np.floating,)):
        v = float(obj)
        return None if (math.isnan(v) or math.isinf(v)) else v
    if isinstance(obj, (np.bool_,)):
        return bool(obj)
    if isinstance(obj, (pd.Timestamp,)):
        return obj.strftime("%Y-%m-%d")
    if isinstance(obj, dict):
        return {str(k): clean_json(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple, set)):
        return [clean_json(v) for v in obj]
    if isinstance(obj, (pd.Series, pd.Index, np.ndarray)):
        return [clean_json(v) for v in obj.tolist()]
    return str(obj)
