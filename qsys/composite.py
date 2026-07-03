# -*- coding: utf-8 -*-
"""
多因子合成（ARCHITECTURE.md 第30节）。

- factor_corr_matrix: 各因子截面rank后，逐对取共同有效样本的时序平均截面相关
- build_composite:    equal|ic|icir 加权合成，可选施密特正交；注册为因子 comp_{name}
- load_composites:    扫描 data/composites/*.json 重新注册（容错，router import时调用）

合成因子注册进 qsys.factor 的 _REGISTRY，compute 闭包内即时按配置合成，
因此现有 POST /api/backtest {"factor": "comp_xxx"} 可直接回测。

注意：本模块 import 不触碰 Panel；所有日期先 str() 再 pd.to_datetime；
除零一律 NaN 防护；输出宽表 float32。
"""

import json
import re
import sys
from datetime import datetime

import numpy as np
import pandas as pd

from qsys import data
from qsys import factor as qfactor
from qsys.factor import compute_factor, factor, get_factor

COMPOSITES_DIR = data.DATA_ROOT / "composites"
PREFIX = "comp_"                # 注册因子名前缀
DEFAULT_CORR_DAYS = 250        # corr 未指定区间时默认取最近N个交易日
IC_WINDOW = 120                # ic/icir 加权用的近段IC窗口
MIN_CROSS = 50                 # 截面最少有效样本（不足则该日跳过/记NaN）
WEIGHTINGS = ("equal", "ic", "icir")


# ---------------------------------------------------------------------------
# 小工具
# ---------------------------------------------------------------------------

def _to_ts(v):
    """任意日期输入 -> Timestamp（先 str 再 to_datetime）；空值返回 None。"""
    if v is None or str(v).strip() == "":
        return None
    return pd.to_datetime(str(v).strip())


def _slice_dates(df, start=None, end=None):
    s, e = _to_ts(start), _to_ts(end)
    if s is not None:
        df = df.loc[df.index >= s]
    if e is not None:
        df = df.loc[df.index <= e]
    return df


def _norm_name(name):
    """合成因子基础名：允许传入带 comp_ 前缀的名字，统一剥掉。"""
    name = str(name or "").strip()
    if name.lower().startswith(PREFIX):
        name = name[len(PREFIX):]
    if not re.fullmatch(r"[A-Za-z0-9_]{1,48}", name or ""):
        raise ValueError(f"非法合成因子名 {name!r}（只允许字母/数字/下划线，1-48位）")
    return name


def _norm_components(components):
    if isinstance(components, str):
        components = [s for s in re.split(r"[,\s]+", components) if s]
    comps, seen = [], set()
    for c in components or []:
        c = str(c).strip()
        if c and c not in seen:
            seen.add(c)
            comps.append(c)
    if len(comps) < 2:
        raise ValueError("components 至少需要2个不同因子")
    return comps


def _daily_rank_corr(A, B, min_n=MIN_CROSS):
    """逐日截面秩相关序列（共同有效样本上重新rank，向量化Spearman）。"""
    valid = A.notna() & B.notna()
    counts = valid.sum(axis=1)
    ar = A.where(valid).rank(axis=1)
    br = B.where(valid).rank(axis=1)
    am = ar.sub(ar.mean(axis=1), axis=0)
    bm = br.sub(br.mean(axis=1), axis=0)
    num = (am * bm).sum(axis=1)
    den = np.sqrt((am * am).sum(axis=1) * (bm * bm).sum(axis=1))
    corr = num / den.replace(0.0, np.nan)
    corr[counts < int(min_n)] = np.nan
    return corr


# ---------------------------------------------------------------------------
# 相关性矩阵
# ---------------------------------------------------------------------------

def factor_corr_matrix(names, start=None, end=None):
    """各因子截面rank后，逐对取共同有效样本的时序平均截面相关。

    start/end 均缺省时取最近 DEFAULT_CORR_DAYS 个交易日（性能考虑）。
    返回 {"names": [...], "matrix": [[...]], "start", "end", "n_days"}。
    """
    if isinstance(names, str):
        names = [s for s in re.split(r"[,\s]+", names) if s]
    names = _norm_components(names)
    panel = data.get_panel("stock")

    ranks = []
    for nm in names:
        F = compute_factor(nm, panel)          # 全量计算保证窗口期完整
        F = _slice_dates(F, start, end)
        if start is None and end is None:
            F = F.tail(DEFAULT_CORR_DAYS)
        ranks.append(F.rank(axis=1, pct=True))  # 截面rank（先rank再逐对配共同样本）

    n = len(names)
    matrix = [[1.0] * n for _ in range(n)]
    for i in range(n):
        for j in range(i + 1, n):
            a, b = ranks[i].align(ranks[j], join="inner")
            r = None
            if a.shape[0] and a.shape[1]:
                c = _daily_rank_corr(a, b).dropna()
                if len(c):
                    r = round(float(c.mean()), 4)
            matrix[i][j] = matrix[j][i] = r

    idx = ranks[0].index
    return {
        "names": names,
        "matrix": matrix,
        "start": str(idx[0].date()) if len(idx) else None,
        "end": str(idx[-1].date()) if len(idx) else None,
        "n_days": int(len(idx)),
    }


# ---------------------------------------------------------------------------
# ic / icir 定权
# ---------------------------------------------------------------------------

def _ic_weights(components, panel, weighting):
    """近 IC_WINDOW 日滚动IC（因子rank vs 次日收益rank逐日corr）均值定权。

    IC为负的因子 flip（取反）并记录。返回 (weights, flips, ic_stats)。
    """
    fwd = panel.returns.shift(-1)
    stats = {}
    for nm in components:
        F = compute_factor(nm, panel).tail(IC_WINDOW * 2)  # 近段即可，省算力
        ic = _daily_rank_corr(F, fwd.reindex(F.index)).dropna().tail(IC_WINDOW)
        mean = float(ic.mean()) if len(ic) else float("nan")
        std = float(ic.std(ddof=1)) if len(ic) > 1 else float("nan")
        stats[nm] = {"ic_mean": mean, "ic_std": std, "n": int(len(ic))}

    flips = [nm for nm in components
             if np.isfinite(stats[nm]["ic_mean"]) and stats[nm]["ic_mean"] < 0]

    raw = {}
    for nm in components:
        m, s = stats[nm]["ic_mean"], stats[nm]["ic_std"]
        if not np.isfinite(m):
            raw[nm] = 0.0
        elif weighting == "icir":
            raw[nm] = abs(m / s) if (np.isfinite(s) and s > 1e-12) else 0.0
        else:
            raw[nm] = abs(m)

    total = sum(raw.values())
    if total <= 1e-12:  # 全部无效IC → 退化为等权
        weights = {nm: round(1.0 / len(components), 6) for nm in components}
    else:
        weights = {nm: round(v / total, 6) for nm, v in raw.items()}
    return weights, flips, stats


# ---------------------------------------------------------------------------
# 合成计算（注册进 factor 框架的 compute 闭包最终落到这里）
# ---------------------------------------------------------------------------

def _schmidt_orthogonalize(mats, min_n=MIN_CROSS):
    """按顺序施密特正交：逐日截面对已入选因子回归取残差（numpy lstsq）。

    当日共同有效样本 < min_n 时跳过该日（保留原zscore值）。
    """
    if len(mats) <= 1:
        return mats
    idx, cols = mats[0].index, mats[0].columns
    arrs = [m.to_numpy(dtype=np.float64) for m in mats]
    out = [arrs[0]]
    for i in range(1, len(arrs)):
        y_all = arrs[i]
        res = y_all.copy()
        for t in range(y_all.shape[0]):
            y = y_all[t]
            X = np.column_stack([out[j][t] for j in range(i)])
            valid = np.isfinite(y) & np.all(np.isfinite(X), axis=1)
            nv = int(valid.sum())
            if nv < int(min_n):
                continue  # 样本不足，跳过当日正交
            Xa = np.column_stack([np.ones(nv), X[valid]])
            try:
                beta, *_ = np.linalg.lstsq(Xa, y[valid], rcond=None)
            except np.linalg.LinAlgError:
                continue
            res[t, valid] = y[valid] - Xa @ beta
        out.append(res)
    return [pd.DataFrame(a, index=idx, columns=cols) for a in out]


def compute_composite(panel, cfg):
    """按配置即时合成：截面zscore → flip → （可选）施密特正交 → 加权合成。"""
    comps = list(cfg["components"])
    weights = cfg.get("weights") or {c: 1.0 / len(comps) for c in comps}
    flips = set(cfg.get("flips") or [])

    base_idx, base_cols = None, None
    mats = []
    for c in comps:
        F = compute_factor(c, panel)
        if base_idx is None:
            base_idx, base_cols = F.index, F.columns
        else:
            F = F.reindex(index=base_idx, columns=base_cols)
        # float64 + inf→NaN：防 float32 溢出与 pct_change 除零产生的 inf 污染截面统计
        F = F.astype(np.float64).replace([np.inf, -np.inf], np.nan)
        mu = F.mean(axis=1)
        sd = F.std(axis=1).replace(0.0, np.nan)
        Z = F.sub(mu, axis=0).div(sd, axis=0)      # 逐日截面 zscore（无未来信息）
        if c in flips:
            Z = -Z
        mats.append(Z)

    if cfg.get("orthogonalize"):
        mats = _schmidt_orthogonalize(mats)

    # 加权合成：缺失分量不计入，按可用权重归一（全缺 → NaN）
    num = None
    den = None
    for c, Z in zip(comps, mats):
        w = float(weights.get(c, 0.0))
        avail = Z.notna()
        part = Z.fillna(0.0) * w
        wpart = avail.astype(np.float64) * w
        num = part if num is None else num + part
        den = wpart if den is None else den + wpart
    out = num / den.where(den > 1e-12)
    return out.astype(np.float32)


def _register_composite(cfg):
    """把配置注册为因子 comp_{name}（category='composite'，闭包即时合成）。"""
    comp_name = PREFIX + cfg["name"]
    desc = "合成: " + "+".join(cfg["components"]) + f" | {cfg.get('weighting', 'equal')}加权"
    if cfg.get("flips"):
        desc += " | flip:" + ",".join(cfg["flips"])
    if cfg.get("orthogonalize"):
        desc += " | 施密特正交"

    def _compute(panel, _cfg=cfg):
        return compute_composite(panel, _cfg)

    _compute.__name__ = comp_name
    factor(name=comp_name, category="composite", description=desc)(_compute)
    return comp_name


# ---------------------------------------------------------------------------
# 构建 / 持久化 / 列表 / 删除
# ---------------------------------------------------------------------------

def build_composite(name, components, weighting="equal", orthogonalize=False, save=True):
    """构建合成因子并注册。返回配置 dict（含注册后的因子名 factor）。"""
    name = _norm_name(name)
    components = _norm_components(components)
    weighting = str(weighting or "equal").lower()
    if weighting not in WEIGHTINGS:
        raise ValueError(f"weighting 必须是 {WEIGHTINGS} 之一，收到 {weighting!r}")
    for c in components:
        get_factor(c)  # 不存在则抛 KeyError
        if c.startswith(PREFIX):
            raise ValueError(f"不支持嵌套合成：{c}")

    if weighting == "equal":
        weights = {c: round(1.0 / len(components), 6) for c in components}
        flips, ic_stats = [], {}
    else:
        panel = data.get_panel("stock")
        weights, flips, ic_stats = _ic_weights(components, panel, weighting)

    cfg = {
        "name": name,
        "components": components,
        "weighting": weighting,
        "orthogonalize": bool(orthogonalize),
        "weights": weights,
        "flips": flips,
        "ic_stats": {k: {kk: (None if not np.isfinite(vv) else round(float(vv), 6))
                         if isinstance(vv, float) else vv
                         for kk, vv in v.items()}
                     for k, v in ic_stats.items()},
        "created_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    }
    comp_name = _register_composite(cfg)
    if save:
        COMPOSITES_DIR.mkdir(parents=True, exist_ok=True)
        (COMPOSITES_DIR / f"{name}.json").write_text(
            json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
    result = dict(cfg)
    result["factor"] = comp_name
    return result


def load_composites():
    """扫描 data/composites/*.json 重新注册（单个损坏只告警不中断）。返回成功数。"""
    if not COMPOSITES_DIR.is_dir():
        return 0
    n = 0
    for p in sorted(COMPOSITES_DIR.glob("*.json")):
        try:
            cfg = json.loads(p.read_text(encoding="utf-8"))
            cfg["name"] = _norm_name(cfg["name"])
            cfg["components"] = _norm_components(cfg["components"])
            _register_composite(cfg)
            n += 1
        except Exception as e:  # noqa: BLE001 —— 容错：坏文件不影响其他合成因子
            print(f"[composite] 加载 {p.name} 失败: {e}", file=sys.stderr)
    return n


def list_composites():
    """已保存的合成因子配置列表（含注册因子名 factor）。"""
    items = []
    if COMPOSITES_DIR.is_dir():
        for p in sorted(COMPOSITES_DIR.glob("*.json")):
            try:
                cfg = json.loads(p.read_text(encoding="utf-8"))
                cfg["factor"] = PREFIX + str(cfg.get("name", p.stem))
                items.append(cfg)
            except Exception as e:  # noqa: BLE001
                print(f"[composite] 读取 {p.name} 失败: {e}", file=sys.stderr)
    return items


def delete_composite(name):
    """删除配置文件并从因子注册表移除。接受带/不带 comp_ 前缀的名字。"""
    name = _norm_name(name)
    path = COMPOSITES_DIR / f"{name}.json"
    existed = path.exists()
    if existed:
        path.unlink()
    qfactor._REGISTRY.pop(PREFIX + name, None)
    return {"deleted": bool(existed), "name": name, "factor": PREFIX + name}
