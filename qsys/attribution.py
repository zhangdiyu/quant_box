# -*- coding: utf-8 -*-
"""
收益归因 + walk-forward 检验（ARCHITECTURE.md 第33节契约）。

attribute_portfolio(result_id)：
    读 data/portfolio_results/{id}.json 的 dates+nav 得组合日收益 r_p，
    对三因子做 OLS（numpy lstsq）：r_p ~ α + β1*MKT + β2*SMB + β3*MOM
    - MKT = 全市场等权日收益（panel.returns 行均值）
    - SMB = -ln市值 分5组（Q1=因子值最小=大市值，Q5=小市值），
      小市值组减大市值组的等权日收益差（即契约"size小减大"多空；
      市值 = close × shares，shares 用 qsys.neutralize.build_shares_table 缓存）
    - MOM = mom_20 因子同法分5组，高动量组减低动量组
    分组用 t-1 日因子值、取 t 日收益（防未来函数）。
    alpha_ann = 截距 × 252；resid_sharpe = 残差序列年化夏普——残差取
    r_p − Σβ·因子（保留 α 的对冲后主动收益，含截距的纯OLS残差均值恒为0无意义）。
    industry_corr_top5：申万行业（无行业数据时回退板块）等权日收益与
    组合日收益的相关系数 top5。

walk_forward(factor_name, n_splits=4, **kw)：
    区间内交易日等分 n 段，段 i(>=2) 用第 i-1 段做 IS、第 i 段做 OOS，
    各跑 run_backtest(save=False)，输出 IS/OOS 的 ic 均值与多空夏普对比，
    以及 oos_is_ratio = mean(|ic_oos|) / mean(|ic_is|)（<0.5 说明明显过拟合）。

本模块 import 自身不触碰任何数据；所有返回 JSON 安全（NaN/Inf → None）。
"""

import math

import numpy as np
import pandas as pd

from qsys import data
from qsys import neutralize as qneu
from qsys import portfolio as qportfolio
from qsys import sector
from qsys.backtest import run_backtest
from qsys.factor import compute_factor, load_all_factors

# 年化交易日数
TRADING_DAYS = 252
# 因子模拟组合分组数（契约固定 5 组）
N_GROUPS = 5
# 当日有效截面样本数下限：不足则该日因子收益记 NaN
MIN_CROSS_SECTION = 50
# 归因回归最少样本天数
MIN_REG_DAYS = 30


# ---------------------------------------------------------------------------
# JSON 安全工具
# ---------------------------------------------------------------------------

def _f(v, nd=6):
    """标量 -> JSON 安全 float：round(nd)；NaN/Inf/异常 -> None。"""
    if v is None:
        return None
    try:
        v = float(v)
    except (TypeError, ValueError):
        return None
    if math.isnan(v) or math.isinf(v):
        return None
    return round(v, nd)


def _dstr(ts):
    """时间 -> "YYYY-MM-DD" 字符串。"""
    return pd.Timestamp(ts).strftime("%Y-%m-%d")


# ---------------------------------------------------------------------------
# 因子模拟组合日收益（分组多空）
# ---------------------------------------------------------------------------

def _factor_ls_returns(F, rets, quantiles=N_GROUPS, min_stocks=MIN_CROSS_SECTION):
    """因子模拟多空日收益：t-1 日因子值分组，t 日 最高组−最低组 等权收益差。

    F/rets 均为宽表(date x code)。F 内部先 shift(1) 防未来函数。
    当日共同有效样本 < min_stocks 的日期记 NaN。返回 pd.Series(index=rets.index)。
    """
    Fp = F.shift(1)
    valid = Fp.notna() & rets.notna()
    counts = valid.sum(axis=1)
    r = Fp.where(valid).rank(axis=1, method="first")
    q = np.ceil(r.div(counts.replace(0, np.nan).astype(float), axis=0) * int(quantiles))
    q = q.clip(upper=int(quantiles))
    top = rets.where(q == int(quantiles)).mean(axis=1)
    bot = rets.where(q == 1).mean(axis=1)
    ls = top - bot
    ls[counts < int(min_stocks)] = np.nan
    return ls


# ---------------------------------------------------------------------------
# 契约函数：组合收益归因
# ---------------------------------------------------------------------------

def attribute_portfolio(result_id):
    """对一份组合回测结果做三因子归因 + 行业相关分析。

    返回：{"result_id","factor","n_days","alpha_ann","beta_mkt","beta_smb",
           "beta_mom","r2","resid_sharpe","industry_corr_top5":[{industry_name,corr}],
           "industry_mode":"industry"|"board_fallback"}
    结果不存在时抛 ValueError（路由层转 404/500）。
    """
    res = qportfolio.load_result(result_id)
    if res is None:
        raise ValueError(f"组合回测结果不存在：{result_id}")
    dates_raw = res.get("dates") or []
    nav_raw = res.get("nav") or []
    if len(dates_raw) < 3 or len(dates_raw) != len(nav_raw):
        raise ValueError(f"结果 {result_id} 的 dates/nav 数据不完整")

    idx = pd.to_datetime([str(d) for d in dates_raw])
    nav = pd.Series([np.nan if v is None else float(v) for v in nav_raw], index=idx)
    r_p = nav.pct_change().dropna()
    if len(r_p) < MIN_REG_DAYS:
        raise ValueError(f"组合日收益样本过少（{len(r_p)} 天），无法归因")

    panel = data.get_panel("stock")
    rets = panel.returns

    # ---- 三因子日收益序列 ----
    mkt = rets.mean(axis=1)                                   # MKT：等权市场
    size_neg = -qneu.size_factor(panel)                       # -ln(close*shares)
    smb = _factor_ls_returns(size_neg, rets)                  # SMB：小减大
    load_all_factors()
    mom_f = compute_factor("mom_20", panel)
    mom_f = mom_f.reindex(index=panel.dates, columns=rets.columns)
    mom = _factor_ls_returns(mom_f, rets)                     # MOM：高动量减低动量

    # panel.returns 在极端数据（如0价）下可能产生 ±Inf，dropna 不会剔除 → 先转 NaN
    df = pd.DataFrame({"rp": r_p, "mkt": mkt, "smb": smb, "mom": mom}) \
        .replace([np.inf, -np.inf], np.nan).dropna()
    if len(df) < MIN_REG_DAYS:
        raise ValueError(f"因子/组合收益共同有效样本过少（{len(df)} 天），无法归因")

    # ---- OLS: rp ~ α + β·[MKT,SMB,MOM]（numpy lstsq）----
    y = df["rp"].to_numpy(dtype="float64")
    X = np.column_stack([
        np.ones(len(df)),
        df["mkt"].to_numpy(dtype="float64"),
        df["smb"].to_numpy(dtype="float64"),
        df["mom"].to_numpy(dtype="float64"),
    ])
    beta = np.linalg.lstsq(X, y, rcond=None)[0]
    fitted = X @ beta
    resid_ols = y - fitted
    ss_res = float(np.sum(resid_ols ** 2))
    ss_tot = float(np.sum((y - y.mean()) ** 2))
    r2 = 1.0 - ss_res / ss_tot if ss_tot > 0 else float("nan")

    # 残差序列取"对冲因子暴露后的主动收益"（保留 α；纯OLS残差均值恒为0）
    active = y - X[:, 1:] @ beta[1:]
    a_std = float(np.std(active, ddof=1)) if len(active) > 1 else float("nan")
    resid_sharpe = (float(np.mean(active)) / a_std * math.sqrt(TRADING_DAYS)) \
        if (a_std and a_std > 0 and not math.isnan(a_std)) else float("nan")

    # ---- 行业等权日收益 vs 组合日收益 相关系数 top5 ----
    mapping = sector.load_industry_mapping()
    industry_mode = "industry"
    if mapping is None:
        mapping = sector.board_fallback_mapping(panel.codes)
        industry_mode = "board_fallback"
    mapping = mapping.drop_duplicates(subset=["code"], keep="first")
    col_set = set(rets.columns)
    mapping = mapping[mapping["code"].astype(str).isin(col_set)]

    corr_rows = []
    if len(mapping):
        cols = mapping["code"].astype(str).tolist()
        grp = pd.Series(mapping["industry_code"].astype(str).values, index=cols)
        dedup = mapping.drop_duplicates(subset=["industry_code"], keep="first")
        name_map = dict(zip(dedup["industry_code"].astype(str),
                            dedup["industry_name"].astype(str)))
        # 只在组合区间上算，宽表转置 groupby 聚合成 日期×行业 小矩阵
        sub = rets.loc[rets.index.isin(df.index), cols].replace([np.inf, -np.inf], np.nan)
        sec_ret = sub.T.groupby(grp).mean().T
        rp_aligned = df["rp"].reindex(sec_ret.index)
        for ic_code in sec_ret.columns:
            c = _f(sec_ret[ic_code].corr(rp_aligned), 4)
            if c is not None:
                corr_rows.append({
                    "industry_name": name_map.get(str(ic_code), str(ic_code)),
                    "corr": c,
                })
        corr_rows.sort(key=lambda d: d["corr"], reverse=True)

    return {
        "result_id": str(result_id),
        "factor": res.get("factor"),
        "n_days": int(len(df)),
        "alpha_ann": _f(beta[0] * TRADING_DAYS),
        "beta_mkt": _f(beta[1]),
        "beta_smb": _f(beta[2]),
        "beta_mom": _f(beta[3]),
        "r2": _f(r2),
        "resid_sharpe": _f(resid_sharpe),
        "industry_corr_top5": corr_rows[:5],
        "industry_mode": industry_mode,
    }


# ---------------------------------------------------------------------------
# 契约函数：walk-forward 检验
# ---------------------------------------------------------------------------

def walk_forward(factor_name, n_splits=4, **kw):
    """时间等分 n 段做 walk-forward：段 i(>=2) 用前一段 IS、本段 OOS 各跑回测。

    kw 可传 start/end（先框定总区间再切分）及 run_backtest 的
    quantiles/horizon/cost_bps/min_stocks/neutral（原样透传，save 强制 False）。
    返回：{"factor","n_splits","splits":[{"period","is_period","oos_period",
           "ic_is","ic_oos","ls_sharpe_is","ls_sharpe_oos"}],"oos_is_ratio"}
    """
    n_splits = int(n_splits)
    if n_splits < 2:
        raise ValueError("n_splits 至少为 2（才有 IS/OOS 对比）")

    start = kw.pop("start", None)
    end = kw.pop("end", None)
    kw.pop("save", None)  # 强制不落盘

    panel = data.get_panel("stock")
    dates = panel.dates
    # 日期先 str() 再 to_datetime（v1 教训：整数会被当纳秒时间戳）
    if start:
        dates = dates[dates >= pd.to_datetime(str(start))]
    if end:
        dates = dates[dates <= pd.to_datetime(str(end))]
    if len(dates) < n_splits * 30:
        raise ValueError(
            f"区间内交易日过少（{len(dates)} 天），无法等分 {n_splits} 段做检验"
        )

    seg_idx = np.array_split(np.arange(len(dates)), n_splits)
    bounds = [(_dstr(dates[s[0]]), _dstr(dates[s[-1]])) for s in seg_idx]

    def _extract(r):
        ls = (r.get("quantile_stats") or {}).get("long_short") or {}
        return (r.get("ic") or {}).get("mean"), ls.get("sharpe")

    splits = []
    for i in range(1, n_splits):
        is_s, is_e = bounds[i - 1]
        oos_s, oos_e = bounds[i]
        r_is = run_backtest(factor_name, start=is_s, end=is_e, save=False, **kw)
        r_oos = run_backtest(factor_name, start=oos_s, end=oos_e, save=False, **kw)
        ic_is, sh_is = _extract(r_is)
        ic_oos, sh_oos = _extract(r_oos)
        splits.append({
            "period": f"IS {is_s}~{is_e} / OOS {oos_s}~{oos_e}",
            "is_period": [is_s, is_e],
            "oos_period": [oos_s, oos_e],
            "ic_is": _f(ic_is),
            "ic_oos": _f(ic_oos),
            "ls_sharpe_is": _f(sh_is),
            "ls_sharpe_oos": _f(sh_oos),
        })

    abs_is = [abs(s["ic_is"]) for s in splits if s["ic_is"] is not None]
    abs_oos = [abs(s["ic_oos"]) for s in splits if s["ic_oos"] is not None]
    ratio = None
    if abs_is and abs_oos:
        m_is = float(np.mean(abs_is))
        if m_is > 0:
            ratio = _f(float(np.mean(abs_oos)) / m_is)

    return {
        "factor": str(factor_name),
        "n_splits": n_splits,
        "splits": splits,
        "oos_is_ratio": ratio,
    }
