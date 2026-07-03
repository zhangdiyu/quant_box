# -*- coding: utf-8 -*-
"""webapp.jsonutil.clean_json 全类型测试。"""

import json
import math
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from webapp.jsonutil import clean_json


class TestScalars:
    def test_none(self):
        assert clean_json(None) is None

    def test_native_passthrough(self):
        assert clean_json("abc") == "abc"
        assert clean_json("") == ""
        assert clean_json(42) == 42
        assert clean_json(-1) == -1
        assert clean_json(1.5) == 1.5

    def test_bool_stays_bool(self):
        # bool 是 int 子类，必须保持 True/False 而非 1/0
        assert clean_json(True) is True
        assert clean_json(False) is False

    def test_float_nan_inf_to_none(self):
        assert clean_json(float("nan")) is None
        assert clean_json(float("inf")) is None
        assert clean_json(float("-inf")) is None
        assert clean_json(math.nan) is None


class TestNumpyTypes:
    def test_np_integers(self):
        v = clean_json(np.int64(7))
        assert v == 7 and type(v) is int
        assert type(clean_json(np.int32(-3))) is int

    def test_np_floats(self):
        # np.float64 是 Python float 的子类 → 走 float 分支原样返回（JSON 可序列化）
        v = clean_json(np.float64(2.25))
        assert v == 2.25 and isinstance(v, float)
        # np.float32 不是 float 子类 → 走 np.floating 分支转原生 float
        v32 = clean_json(np.float32(1.5))
        assert v32 == pytest.approx(1.5) and type(v32) is float

    def test_np_float_nan_inf(self):
        assert clean_json(np.float64("nan")) is None
        assert clean_json(np.float32("inf")) is None
        assert clean_json(np.float64("-inf")) is None

    def test_np_bool(self):
        v = clean_json(np.bool_(True))
        assert v is True

    def test_ndarray(self):
        out = clean_json(np.array([1.0, np.nan, 3.0]))
        assert out == [1.0, None, 3.0]
        out_i = clean_json(np.array([1, 2, 3], dtype=np.int64))
        assert out_i == [1, 2, 3]
        assert all(type(x) is int for x in out_i)


class TestPandasTypes:
    def test_timestamp(self):
        assert clean_json(pd.Timestamp("2024-03-05 15:00:00")) == "2024-03-05"
        assert clean_json(pd.Timestamp("2024-03-05")) == "2024-03-05"

    def test_series(self):
        s = pd.Series([1.5, np.nan, np.inf])
        assert clean_json(s) == [1.5, None, None]

    def test_index(self):
        idx = pd.Index([1, 2, 3])
        assert clean_json(idx) == [1, 2, 3]

    def test_datetime_index(self):
        idx = pd.date_range("2024-01-02", periods=2)
        assert clean_json(idx) == ["2024-01-02", "2024-01-03"]


class TestContainers:
    def test_dict_keys_to_str(self):
        # 非字符串键统一转 str；值递归清洗（注意 1 和 True 在 dict 里是同一个键，分开测）
        out = clean_json({1: np.nan, "b": np.int64(2)})
        assert out["1"] is None
        assert out["b"] == 2
        assert clean_json({True: "x"}) == {"True": "x"}
        assert clean_json({pd.Timestamp("2024-01-02"): 1}) == {"2024-01-02 00:00:00": 1}

    def test_list_tuple_set(self):
        assert clean_json([1, float("nan")]) == [1, None]
        assert clean_json((1, 2)) == [1, 2]
        assert sorted(clean_json({1, 2, 3})) == [1, 2, 3]

    def test_nested(self):
        obj = {
            "a": [np.float64("nan"), {"b": (np.int32(1), pd.Timestamp("2024-01-02"))}],
            "s": pd.Series([np.inf]),
        }
        out = clean_json(obj)
        assert out == {"a": [None, {"b": [1, "2024-01-02"]}], "s": [None]}


class TestFallback:
    def test_unknown_object_to_str(self):
        class Foo:
            def __str__(self):
                return "foo!"

        assert clean_json(Foo()) == "foo!"
        assert clean_json(Path("x/y")) == str(Path("x/y"))


class TestJsonSerializable:
    def test_output_always_json_dumpable(self):
        """清洗后的对象必须能被 json.dumps(allow_nan=False) 序列化。"""
        obj = {
            "f": np.float32("nan"), "i": np.int64(9), "b": np.bool_(False),
            "ts": pd.Timestamp("2025-12-31"),
            "arr": np.array([1.0, np.inf, -np.inf]),
            "series": pd.Series([np.nan, 1.0]),
            "nested": [{"k": (1, 2)}, {5, 6}],
            "other": object(),
        }
        text = json.dumps(clean_json(obj), allow_nan=False, ensure_ascii=False)
        assert "NaN" not in text and "Infinity" not in text
