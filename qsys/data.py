# -*- coding: utf-8 -*-
"""
数据访问层：单标的K线读取 + 全市场宽表Panel构建/加载。

数据来源为 scripts/pull_full_market_data.py 落盘的 parquet 文件，
本模块只读本地数据，不做任何网络请求。全量拉取可能仍在进行中，
所有读取都必须容忍文件缺失或损坏（跳过，不崩溃）。
"""

import json
import os
import threading
from datetime import datetime
from pathlib import Path

import numpy as np
import pandas as pd

DATA_ROOT = Path(os.environ.get("AD_OUTPUT_DIR", "F:/quant/data"))
KLINE_DIR = DATA_ROOT / "kline"
PANEL_ROOT = DATA_ROOT / "panel"
NAMES_CSV = DATA_ROOT / "names.csv"
CODE_LIST_CSV = DATA_ROOT / "code_list.csv"

PANEL_FIELDS = ["open", "high", "low", "close", "volume", "amount", "factor"]
# kline parquet 里的列名 -> panel 字段名
_FIELD_SOURCE = {
    "open": "open", "high": "high", "low": "low", "close": "close",
    "volume": "volume", "amount": "amount", "factor": "backward_factor",
}


def list_codes(kind="all"):
    """标的清单 DataFrame(code, type, name)。name 缺失时为空字符串。"""
    if not CODE_LIST_CSV.exists():
        return pd.DataFrame(columns=["code", "type", "name"])
    df = pd.read_csv(CODE_LIST_CSV, dtype=str)
    if kind in ("stock", "etf"):
        df = df[df["type"] == kind]
    if NAMES_CSV.exists():
        names = pd.read_csv(NAMES_CSV, dtype=str)
        df = df.merge(names, on="code", how="left")
    if "name" not in df.columns:
        df["name"] = ""
    df["name"] = df["name"].fillna("")
    return df.reset_index(drop=True)


def load_kline(code, adjust="none", limit=None):
    """读单标的日K。adjust: none|qfq(前复权,图表用)|hfq(后复权,计算用)。失败返回None。"""
    path = KLINE_DIR / f"{code}.parquet"
    if not path.exists():
        return None
    try:
        df = pd.read_parquet(path)
    except Exception:
        return None
    if df is None or len(df) == 0:
        return None
    df = df.sort_index()
    if "backward_factor" not in df.columns:
        df["backward_factor"] = 1.0
    factor = df["backward_factor"].ffill().fillna(1.0)
    if adjust in ("qfq", "hfq"):
        scale = factor / factor.iloc[-1] if adjust == "qfq" else factor
        for col in ("open", "high", "low", "close"):
            df[col] = (df[col] * scale).round(4)
    if limit:
        df = df.iloc[-int(limit):]
    return df.drop(columns=["code"], errors="ignore")


def _extract_names(codes):
    """从财务报表 parquet 的 SECURITY_NAME 提取股票名称（ETF无财务数据，名称留空）。"""
    rows = []
    bs_dir = DATA_ROOT / "balance_sheet"
    for code in codes:
        path = bs_dir / f"{code}.parquet"
        if not path.exists():
            continue
        try:
            df = pd.read_parquet(path, columns=["SECURITY_NAME"])
            name = str(df["SECURITY_NAME"].dropna().iloc[-1]) if len(df) else ""
        except Exception:
            continue
        if name:
            rows.append((code, name))
    return pd.DataFrame(rows, columns=["code", "name"])


def build_panel(kind="stock", force=False):
    """把 kline/*.parquet 合成宽表缓存 panel/{kind}/{field}.parquet（float32）。

    返回 meta dict。已存在且非 force 时直接返回现有 meta。
    """
    panel_dir = PANEL_ROOT / kind
    meta_path = panel_dir / "meta.json"
    if meta_path.exists() and not force:
        return panel_meta(kind)

    codes_df = list_codes(kind)
    codes = codes_df["code"].tolist()
    collected = {f: {} for f in PANEL_FIELDS}
    for code in codes:
        path = KLINE_DIR / f"{code}.parquet"
        if not path.exists():
            continue
        try:
            df = pd.read_parquet(path)
        except Exception:
            continue
        if df is None or len(df) == 0:
            continue
        df = df[~df.index.duplicated(keep="last")].sort_index()
        for field, src in _FIELD_SOURCE.items():
            if src in df.columns:
                collected[field][code] = df[src]

    if not collected["close"]:
        raise RuntimeError(f"kline 目录下没有可用的 {kind} 数据，无法构建panel")

    panel_dir.mkdir(parents=True, exist_ok=True)
    n_codes, start, end = 0, None, None
    for field in PANEL_FIELDS:
        wide = pd.DataFrame(collected[field]).sort_index()
        if field == "factor":
            wide = wide.ffill()
        wide = wide.astype(np.float32)
        wide.to_parquet(panel_dir / f"{field}.parquet")
        if field == "close":
            n_codes = wide.shape[1]
            start, end = str(wide.index[0].date()), str(wide.index[-1].date())
        del wide
    del collected

    # 顺带刷新名称表（股票名来自财务报表；已有条目保留）
    if kind == "stock":
        names = _extract_names(codes)
        if NAMES_CSV.exists():
            old = pd.read_csv(NAMES_CSV, dtype=str)
            names = pd.concat([old, names]).drop_duplicates("code", keep="last")
        names.to_csv(NAMES_CSV, index=False, encoding="utf-8-sig")

    meta = {
        "built_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "kind": kind, "n_codes": int(n_codes),
        "start": start, "end": end, "fields": PANEL_FIELDS,
    }
    meta_path.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    return meta


def panel_meta(kind="stock"):
    meta_path = PANEL_ROOT / kind / "meta.json"
    if not meta_path.exists():
        return None
    try:
        return json.loads(meta_path.read_text(encoding="utf-8"))
    except Exception:
        return None


class Panel:
    """全市场宽表的懒加载容器。各字段为 DataFrame(index=date, columns=code, float32)。"""

    def __init__(self, kind="stock"):
        self.kind = kind
        self._dir = PANEL_ROOT / kind
        self._cache = {}
        self._names = None
        if not (self._dir / "meta.json").exists():
            raise FileNotFoundError(
                f"panel/{kind} 尚未构建，先运行: python -m qsys.cli build-panel --kind {kind}"
            )

    def _load(self, field):
        if field not in self._cache:
            self._cache[field] = pd.read_parquet(self._dir / f"{field}.parquet")
        return self._cache[field]

    @property
    def open(self):
        return self._load("open")

    @property
    def high(self):
        return self._load("high")

    @property
    def low(self):
        return self._load("low")

    @property
    def close(self):
        return self._load("close")

    @property
    def volume(self):
        return self._load("volume")

    @property
    def amount(self):
        return self._load("amount")

    @property
    def factor(self):
        return self._load("factor")

    @property
    def close_adj(self):
        if "close_adj" not in self._cache:
            self._cache["close_adj"] = self.close * self.factor
        return self._cache["close_adj"]

    @property
    def open_adj(self):
        if "open_adj" not in self._cache:
            self._cache["open_adj"] = self.open * self.factor
        return self._cache["open_adj"]

    @property
    def returns(self):
        if "returns" not in self._cache:
            self._cache["returns"] = self.close_adj.pct_change(fill_method=None)
        return self._cache["returns"]

    @property
    def dates(self):
        return self.close.index

    @property
    def codes(self):
        return list(self.close.columns)

    def name_of(self, code):
        if self._names is None:
            df = list_codes("all")
            self._names = dict(zip(df["code"], df["name"]))
        return self._names.get(code, "") or ""


_panel_lock = threading.Lock()
_panels = {}


def get_panel(kind="stock", refresh=False):
    """进程级单例。refresh=True 时丢弃缓存重新加载（panel重建后调用）。"""
    with _panel_lock:
        if refresh or kind not in _panels:
            _panels[kind] = Panel(kind)
        return _panels[kind]
