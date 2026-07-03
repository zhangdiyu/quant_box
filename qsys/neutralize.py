# -*- coding: utf-8 -*-
"""
中性化与严谨检验模块（ARCHITECTURE.md 第16节契约）。

- build_shares_table: 从 data/balance_sheet/{code}.parquet 逐股读 TOT_SHARE，
  按公告日 ANN_DATE 生效前向填充成日频宽表（对齐 panel.dates），
  缓存到 data/aux/shares.parquet（读一次约6000个文件，只在缓存缺失/force时重建）。
  同一报告期多条记录：合并报表 STATEMENT_TYPE=='1' 优先；
  同一公告日多条：取最新报告期；并剔除"后公告的旧报告期"事件（报告期须递增）。
- size_factor: ln(close * shares)，shares 缺失/非正的位置为 NaN。
- industry_dummies: 行业哑变量；行业成分数据缺失时回退板块（board fallback）。
- neutralize: 逐日截面 OLS（np.linalg.lstsq）取残差；当日有效样本<50 原样返回。
- newey_west_t: IC 序列均值的 Newey-West HAC t 统计量。

所有文件读取 try/except 容错：单个 parquet 缺失/损坏 → 跳过该股（该股 shares 为 NaN）。
本模块 import 自身不触碰任何数据文件。
"""

import math

import numpy as np
import pandas as pd

from qsys import data
from qsys import sector

# 股本日频宽表缓存路径。契约路径为 data/aux/，但 "aux" 是 Windows 保留设备名
# （Win10 下 mkdir 直接报 WinError 267），无法创建时回退 data/aux_win/。
AUX_DIR = data.DATA_ROOT / "aux"
AUX_DIR_FALLBACK = data.DATA_ROOT / "aux_win"
_SHARES_NAME = "shares.parquet"
SHARES_PATH = AUX_DIR / _SHARES_NAME  # 契约首选路径（供外部引用）
# 资产负债表目录（TOT_SHARE 来源）
BS_DIR = data.DATA_ROOT / "balance_sheet"


def _shares_cache_path(create=False):
    """股本缓存实际路径：已存在的优先；create=True 时返回首个可创建目录下的路径。

    契约目录不可用（Windows 保留名）时回退 aux_win；都不可用返回 None。
    """
    for d in (AUX_DIR, AUX_DIR_FALLBACK):
        p = d / _SHARES_NAME
        if p.exists():
            return p
        if create:
            try:
                d.mkdir(parents=True, exist_ok=True)
                return p
            except OSError:
                continue
    return None

# 当日有效截面样本数下限：低于此值不做中性化，该日因子值原样返回
MIN_CROSS_SECTION = 50


# ---------------------------------------------------------------------------
# 股本宽表
# ---------------------------------------------------------------------------

def _load_share_events(path):
    """单只股票的股本事件序列：index=公告日(Timestamp)，value=TOT_SHARE。

    读取/解析失败或无有效数据返回 None（容忍部分数据，不崩溃）。
    """
    cols = ["STATEMENT_TYPE", "REPORTING_PERIOD", "ANN_DATE", "TOT_SHARE"]
    try:
        df = pd.read_parquet(path, columns=cols)
    except Exception:
        return None
    try:
        df = df.dropna(subset=["ANN_DATE", "TOT_SHARE"])
        df = df[df["TOT_SHARE"] > 0]
        if len(df) == 0:
            return None
        # 日期先 str() 再 to_datetime（v1 教训：整数会被当纳秒时间戳）
        ann = pd.to_datetime(df["ANN_DATE"].astype(str), errors="coerce")
        period = pd.to_numeric(df["REPORTING_PERIOD"].astype(str), errors="coerce")
        df = pd.DataFrame({
            "ann": ann,
            "period": period,
            "pref": (df["STATEMENT_TYPE"].astype(str) == "1").astype(int),
            "share": df["TOT_SHARE"].astype("float64"),
        }).dropna(subset=["ann", "period"])
        if len(df) == 0:
            return None
        # 同一报告期多条 → 合并报表('1')优先
        df = df.sort_values(["period", "pref"]).drop_duplicates("period", keep="last")
        # 同一公告日多条 → 取最新报告期
        df = df.sort_values(["ann", "period"]).drop_duplicates("ann", keep="last")
        # 剔除"后公告的旧报告期"（如后来补披露的历史报表），保证生效序列不倒退
        df = df[df["period"] >= df["period"].cummax()]
        s = df.set_index("ann")["share"]
        return s if len(s) else None
    except Exception:
        return None


def build_shares_table(force=False):
    """总股本日频宽表（index=panel.dates, columns=code, float）。

    从 balance_sheet 逐股取 TOT_SHARE 按 ANN_DATE 生效、前向填充；
    缓存 data/aux/shares.parquet，缓存存在且 force=False 时直接读缓存对齐返回。
    """
    panel = data.get_panel("stock")

    cache = _shares_cache_path(create=False)
    if not force and cache is not None:
        try:
            wide = pd.read_parquet(cache)
            if len(wide):
                wide.index = pd.to_datetime(wide.index)
                wide = wide.sort_index()
                return wide.reindex(panel.dates, method="ffill")
        except Exception:
            pass  # 缓存损坏 → 重建

    series = {}
    for code in panel.codes:
        path = BS_DIR / f"{code}.parquet"
        if not path.exists():
            continue
        s = _load_share_events(path)
        if s is not None:
            series[str(code)] = s

    if series:
        wide = pd.DataFrame(series).sort_index().ffill()
        wide = wide.reindex(panel.dates, method="ffill")
    else:
        wide = pd.DataFrame(index=panel.dates, dtype="float32")
    wide = wide.astype("float32")

    try:
        cache = _shares_cache_path(create=True)
        if cache is not None:
            wide.to_parquet(cache)
    except Exception:
        pass  # 缓存写失败不影响本次使用

    return wide


# ---------------------------------------------------------------------------
# 风格/行业暴露
# ---------------------------------------------------------------------------

def size_factor(panel):
    """市值因子宽表 ln(close * shares)，与 panel.close 同形。

    shares 缺失或 close*shares<=0 的位置为 NaN（该股当日跳过中性化）。
    """
    close = panel.close
    shares = build_shares_table().reindex(index=close.index, columns=close.columns)
    cap = close.astype("float64") * shares.astype("float64")
    return np.log(cap.where(cap > 0))


def industry_dummies(codes):
    """行业哑变量 DataFrame(index=codes, columns=行业代码, 0/1)。

    优先 sector.load_industry_mapping()；行业数据缺失时回退
    sector.board_fallback_mapping()（按代码前缀分板块）。
    无法构建时返回 None。未匹配到行业的 code 整行为 0。
    """
    codes = [str(c) for c in codes]
    if not codes:
        return None
    mapping = sector.load_industry_mapping()
    if mapping is None:
        mapping = sector.board_fallback_mapping(codes)
    try:
        m = mapping.drop_duplicates(subset=["code"], keep="first")
        grp = pd.Series(m["industry_code"].astype(str).values,
                        index=m["code"].astype(str)).reindex(codes)
        d = pd.get_dummies(grp)
        if d.shape[1] == 0:
            return None
        d.index = pd.Index(codes)
        return d.astype("float64")
    except Exception:
        return None


# ---------------------------------------------------------------------------
# 中性化
# ---------------------------------------------------------------------------

def neutralize(F, panel, industry=True, size=True):
    """逐日截面 OLS 残差中性化。

    设计矩阵 = 截距 + 行业哑变量(industry=True) + ln市值(size=True)；
    np.linalg.lstsq 最小二乘取残差（哑变量含截距共线时最小范数解不影响残差）。
    当日有效样本 < MIN_CROSS_SECTION 时该日原样返回；
    size=True 且该股 ln市值缺失 → 该股当日置 NaN（跳过，不混入未中性化值）。
    """
    if not industry and not size:
        return F

    cols = [str(c) for c in F.columns]
    D = None
    if industry:
        dmy = industry_dummies(cols)
        if dmy is not None:
            D = dmy.reindex(index=cols).fillna(0.0).to_numpy(dtype="float64")
    S = None
    if size:
        S = size_factor(panel).reindex(index=F.index, columns=F.columns) \
            .to_numpy(dtype="float64")
    if D is None and S is None:
        return F

    Y = F.to_numpy(dtype="float64")
    out = Y.copy()
    for i in range(Y.shape[0]):
        y = Y[i]
        valid = np.isfinite(y)
        if S is not None:
            valid &= np.isfinite(S[i])
        idx = np.where(valid)[0]
        if idx.size < MIN_CROSS_SECTION:
            continue  # 样本不足，该日原样
        parts = [np.ones((idx.size, 1))]
        if D is not None:
            Dv = D[idx]
            keep = Dv.sum(axis=0) > 0  # 当日无成员的行业列剔除
            if bool(keep.any()):
                parts.append(Dv[:, keep])
        if S is not None:
            parts.append(S[i, idx].reshape(-1, 1))
        X = np.hstack(parts)
        yv = y[idx]
        try:
            beta = np.linalg.lstsq(X, yv, rcond=None)[0]
        except np.linalg.LinAlgError:
            continue  # 极端退化，该日原样
        out[i, idx] = yv - X @ beta
        # 有因子值但因 size 缺失被排除的股票 → 置 NaN（跳过该股）
        excl = np.isfinite(y) & ~valid
        if bool(excl.any()):
            out[i, excl] = np.nan

    return pd.DataFrame(out, index=F.index, columns=F.columns)


# ---------------------------------------------------------------------------
# Newey-West t 统计量
# ---------------------------------------------------------------------------

def newey_west_t(ic_series, lags=5):
    """IC 序列均值是否显著异于 0 的 Newey-West(HAC, Bartlett核) t 统计量。

    优先 statsmodels（常数回归 + HAC 协方差），失败时手写 HAC。
    样本不足/方差退化返回 nan（上层 JSON 化为 None）。
    """
    s = pd.Series(ic_series, dtype="float64").dropna()
    n = len(s)
    lags = max(int(lags), 0)
    if n < 2:
        return float("nan")
    try:
        import statsmodels.api as sm
        res = sm.OLS(s.to_numpy(), np.ones(n)).fit(
            cov_type="HAC", cov_kwds={"maxlags": lags})
        return float(res.tvalues[0])
    except Exception:
        pass
    # 手写 HAC：var(mean) = (gamma0 + 2*Σ w_k*gamma_k) / n，w_k = 1 - k/(L+1)
    x = s.to_numpy() - float(s.mean())
    gamma0 = float(np.mean(x * x))
    var = gamma0
    for k in range(1, min(lags, n - 1) + 1):
        w = 1.0 - k / (lags + 1.0)
        var += 2.0 * w * float(np.mean(x[k:] * x[:-k]))
    if not np.isfinite(var) or var <= 0:
        return float("nan")
    return float(s.mean() / math.sqrt(var / n))
