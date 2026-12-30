# -*- coding: utf-8 -*-
"""
命令行入口：python -m qsys.cli <command>

子命令：
    build-panel   构建/重建全市场宽表缓存
    list-factors  列出已注册因子
    backtest      运行单因子回测并打印统计表
    validate-timing 验证一个或多个标的的择时策略
    serve         启动 Web 服务（uvicorn，默认端口 8088）

也可从任意 cwd 直接以文件方式运行（入口处已把项目根插入 sys.path）。
"""

import argparse
import json
import sys
from pathlib import Path

# 保证直接运行 qsys/cli.py 时也能 import qsys / webapp
_PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

# Windows 控制台可能是 cp1252/gbk，强制 UTF-8 输出防止中文打印崩溃
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass


# ---------------------------------------------------------------------------
# 格式化工具（None 安全）
# ---------------------------------------------------------------------------

def _pct(v, d=2, sign=True):
    """小数 -> 百分比字符串；None -> "-"。"""
    if v is None:
        return "-"
    flag = "+" if sign else ""
    return f"{v * 100:{flag}.{d}f}%"


def _num(v, d=4):
    """数值 -> 定宽小数字符串；None -> "-"。"""
    if v is None:
        return "-"
    return f"{v:.{d}f}"


# ---------------------------------------------------------------------------
# 子命令实现
# ---------------------------------------------------------------------------

def cmd_build_panel(args):
    """build-panel：把 kline/*.parquet 合成宽表缓存。"""
    from qsys import data
    print(f"开始构建 panel/{args.kind}（force={args.force}）...")
    meta = data.build_panel(kind=args.kind, force=args.force)
    print(json.dumps(meta, ensure_ascii=False, indent=2))


def cmd_list_factors(args):
    """list-factors：扫描 qsys/factors/ 并列出已注册因子。"""
    from qsys.factor import list_factors
    rows = list_factors()
    if not rows:
        print("（无已注册因子，请检查 qsys/factors/ 目录）")
        return
    print(f"{'因子名':<18}{'分类':<12}{'内置':<6}描述")
    print("-" * 64)
    for r in rows:
        builtin = "是" if r.get("builtin") else "否"
        print(f"{r['name']:<18}{r['category']:<12}{builtin:<6}{r.get('description', '')}")
    print(f"\n共 {len(rows)} 个因子")


def _print_backtest(res):
    """打印回测关键统计表。"""
    ic = res["ic"]
    p = res["params"]
    dates = res["dates"]
    print("=" * 68)
    print(f"回测结果  因子: {res['factor']}   id: {res['id']}")
    print("=" * 68)
    print(f"区间: {dates[0]} ~ {dates[-1]}   交易日: {res['n_days']}   "
          f"平均截面股票数: {_num(res['coverage']['mean_stocks'], 0)}")
    print(f"参数: quantiles={p['quantiles']}  horizon={p['horizon']}  "
          f"cost_bps={p['cost_bps']}")
    print(f"\nRankIC均值: {_num(ic['mean'])}   标准差: {_num(ic['std'])}   "
          f"ICIR: {_num(ic['ir'])}   t值: {_num(ic['t_stat'], 2)}   "
          f"正IC占比: {_pct(ic['positive_ratio'], sign=False)}")
    decay = ic.get("decay") or {}
    print("IC衰减: " + "  ".join(f"h{k}={_num(decay.get(k))}" for k in ("1", "5", "10", "20")))
    print(f"Qn组平均换手率: {_pct(res['turnover']['mean'], sign=False)}")

    print(f"\n{'分组':<12}{'年化收益':>12}{'夏普':>10}{'最大回撤':>12}{'胜率':>10}")
    print("-" * 60)
    for label, s in res["quantile_stats"].items():
        print(f"{label:<12}{_pct(s['ann_ret']):>12}{_num(s['sharpe'], 2):>10}"
              f"{_pct(s['max_dd']):>12}{_pct(s['win_rate'], sign=False):>10}")

    if res.get("yearly"):
        print(f"\n{'年份':<8}{'IC均值':>10}{'多空年化':>12}{'多空夏普':>10}")
        print("-" * 44)
        for row in res["yearly"]:
            print(f"{row['year']:<8}{_num(row['ic_mean']):>10}"
                  f"{_pct(row['ls_ann_ret']):>12}{_num(row['ls_sharpe'], 2):>10}")


def cmd_backtest(args):
    """backtest NAME：运行回测，打印统计表 + 保存路径 + 前端URL。"""
    from qsys import backtest
    res = backtest.run_backtest(
        args.name, start=args.start, end=args.end,
        quantiles=args.quantiles, horizon=args.horizon,
        cost_bps=args.cost_bps, save=True,
    )
    _print_backtest(res)
    print(f"\n结果已保存: {backtest.RESULTS_DIR / (res['id'] + '.json')}")
    print(f"网页查看: http://localhost:8088/#/factor?result={res['id']}")


def cmd_validate_timing(args):
    """每个标的一行 JSON，便于批量比较，出错时保留其余标的的结果。"""
    from qsys.timing_validation import validate_timing
    params = json.loads(args.params)
    failed = False
    for code in args.codes:
        try:
            report = validate_timing(
                code, args.strategy, params, args.start, args.end,
                cost_bps=args.cost_bps, slippage_bps=args.slippage_bps,
                train_days=args.train_days, test_days=args.test_days,
                holdout_days=args.holdout_days, evaluate_holdout=args.evaluate_holdout)
            print(json.dumps(report, ensure_ascii=False, allow_nan=False))
        except (ValueError, TypeError, KeyError, OverflowError) as exc:
            print(f"{code}: {exc}", file=sys.stderr)
            failed = True
    if failed:
        sys.exit(1)


def cmd_serve(args):
    """serve：启动 FastAPI Web 服务。"""
    import os
    import uvicorn
    os.chdir(_PROJECT_ROOT)  # webapp 静态目录等按项目根解析
    uvicorn.run("webapp.server:app", host=args.host, port=args.port)


# ---------------------------------------------------------------------------
# argparse
# ---------------------------------------------------------------------------

def _build_parser():
    parser = argparse.ArgumentParser(
        prog="python -m qsys.cli",
        description="A股量化系统命令行工具",
    )
    sub = parser.add_subparsers(dest="command", metavar="<command>", required=True)

    sp = sub.add_parser("build-panel", help="构建全市场宽表缓存")
    sp.add_argument("--kind", choices=["stock", "etf"], default="stock", help="标的类型")
    sp.add_argument("--force", action="store_true", help="已存在时强制重建")
    sp.set_defaults(func=cmd_build_panel)

    sp = sub.add_parser("list-factors", help="列出已注册因子")
    sp.set_defaults(func=cmd_list_factors)

    sp = sub.add_parser("backtest", help="运行单因子回测")
    sp.add_argument("name", metavar="NAME", help="因子名（见 list-factors）")
    sp.add_argument("--start", default=None, help="起始日期，如 20200101")
    sp.add_argument("--end", default=None, help="结束日期")
    sp.add_argument("--quantiles", type=int, default=5, help="分层组数（默认5）")
    sp.add_argument("--horizon", type=int, default=1, help="前向收益窗口（默认1日）")
    sp.add_argument("--cost-bps", dest="cost_bps", type=float, default=0.0,
                    help="单边换手成本（基点，默认0）")
    sp.set_defaults(func=cmd_backtest)

    sp = sub.add_parser("validate-timing", help="滚动验证择时策略，输出 JSON Lines")
    sp.add_argument("codes", nargs="+", help="例如 510050.SH 510300.SH")
    sp.add_argument("--strategy", default="dual_ma")
    sp.add_argument("--params", default="{}", help="策略参数 JSON 对象")
    sp.add_argument("--start")
    sp.add_argument("--end")
    sp.add_argument("--cost-bps", type=float, default=15.)
    sp.add_argument("--slippage-bps", type=float, default=10.)
    sp.add_argument("--train-days", type=int, default=504)
    sp.add_argument("--test-days", type=int, default=126)
    sp.add_argument("--holdout-days", type=int, default=252)
    sp.add_argument("--evaluate-holdout", action="store_true", help="显式查看留出期，查看后勿再用其调参")
    sp.set_defaults(func=cmd_validate_timing)

    sp = sub.add_parser("serve", help="启动Web服务")
    sp.add_argument("--port", type=int, default=8088, help="端口（默认8088）")
    sp.add_argument("--host", default="0.0.0.0", help="监听地址（默认0.0.0.0）")
    sp.set_defaults(func=cmd_serve)

    return parser


def main(argv=None):
    args = _build_parser().parse_args(argv)
    try:
        args.func(args)
    except (KeyError, ValueError, FileNotFoundError, RuntimeError) as e:
        print(f"错误: {e}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
