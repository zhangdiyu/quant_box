---
name: factor-dev
description: 在 F:\quant 项目开发量化因子、跑回测、查行情数据、分析板块强度、更新数据时使用。涉及 A股因子编写(@factor装饰器)、IC/分层回测、Panel宽表数据访问、K线/技术指标查询、板块资金流强度、数据拉取与panel重建等场景均应加载本技能。
---

# factor-dev：F:\quant A股量化系统开发速查

本技能是 F:\quant 量化系统的零上下文上手手册。系统契约见 `F:\quant\ARCHITECTURE.md`（唯一契约，有分歧以它为准）。
运行任何命令时 **cwd 必须是 F:\quant**。Python 解释器完整路径：
`C:/Users/Admin/scoop/apps/python/current/python.exe`（bash 下 `/c/Users/Admin/scoop/apps/python/current/python.exe`）。
Web 服务端口 **8088**。数据可能仍在后台全量拉取中，所有读取必须容忍文件缺失/损坏。

## 1. 数据布局速查表

| 路径（F:\quant\data\ 下） | 内容 | 说明 |
|---|---|---|
| `kline/{code}.parquet` | 单标的日K | index=date(升序)；列 code,open,high,low,close,volume,amount,backward_factor |
| `balance_sheet/{code}.parquet` | 资产负债表(仅A股) | 含 MARKET_CODE,SECURITY_NAME,REPORTING_PERIOD,STATEMENT_TYPE,ANN_DATE + 科目列 |
| `income/{code}.parquet` | 利润表 | 同上结构（OPERA_REV,NET_PRO_EXCL_MIN_INT_INC,BASIC_EPS 等） |
| `cash_flow/{code}.parquet` | 现金流量表 | 同上结构 |
| `code_list.csv` | 标的清单 | 列 code,type（stock/etf） |
| `names.csv` | 名称表 | build_panel 生成，列 code,name |
| `panel/stock/{field}.parquet` | 宽表缓存 | index=date, columns=code, float32；field ∈ open,high,low,close,volume,amount,factor |
| `panel/stock/meta.json` | panel元信息 | {"built_at","n_codes","start","end","fields"} |
| `industry/base_info.parquet` | 行业指数基本信息 | pull_industry_data.py 生成，可能不存在 |
| `industry/constituents.parquet` | 行业成分 | 列 industry_code,industry_name,code |
| `backtest_results/{id}.json` | 回测结果持久化 | run_backtest(save=True) 写入 |
| `state.json` | 增量更新状态 | update_daily.py 维护 |
| `logs/` | 日志 | pull_full.log / update_daily.log / pull_industry.log |

## 2. Panel API 字段表（qsys.data）

```python
from qsys import data
panel = data.get_panel("stock")   # 进程级单例，懒加载；refresh=True 重新加载
```

| 属性/方法 | 类型 | 含义 |
|---|---|---|
| `panel.dates` | pd.DatetimeIndex | 交易日索引 |
| `panel.codes` | list[str] | 全部股票代码 |
| `panel.open / high / low / close` | DataFrame(date×code, float32) | 未复权价宽表 |
| `panel.volume / amount` | DataFrame | 成交量 / 成交额宽表 |
| `panel.factor` | DataFrame | 后复权因子（backward_factor，已ffill） |
| `panel.close_adj / open_adj` | DataFrame | 后复权价 = close*factor / open*factor（**因子计算一律用这个**） |
| `panel.returns` | DataFrame | 日收益 = close_adj.pct_change(fill_method=None) |
| `panel.name_of(code)` | str | 股票名称（可能为空串） |

其他常用 data API：

```python
data.list_codes(kind="all"|"stock"|"etf")  # -> DataFrame(code,type,name)
data.load_kline(code, adjust="none"|"qfq"|"hfq", limit=None)  # -> DataFrame|None（缺失/损坏返回None）
data.build_panel(kind="stock", force=False)  # 重建宽表缓存，返回meta
data.panel_meta(kind="stock")  # -> dict|None
```

qfq=前复权（图表展示用）；hfq=后复权（收益计算用）。

## 3. @factor 完整可运行示例

因子函数输入 `panel`（data.Panel），**必须返回 DataFrame(index=date, columns=code)**，
用宽表向量化写法（直接操作 DataFrame，不逐股循环）。

### 示例1：动量类（新建 `qsys/factors/user_mom_ex.py`）

```python
# -*- coding: utf-8 -*-
"""用户因子示例：10日动量。"""
from qsys.factor import factor


@factor(name="user_mom_10", category="momentum", description="10日动量：后复权收盘价10日涨幅")
def user_mom_10(panel):
    # close_adj 是 DataFrame(date x code)，pct_change 沿时间轴，天然无未来数据
    return panel.close_adj.pct_change(10)
```

### 示例2：rolling 复杂例子——量价相关性（新建 `qsys/factors/user_pv_corr.py`）

```python
# -*- coding: utf-8 -*-
"""用户因子示例：20日量价相关性 + 截面排名，演示 rolling/ewm/rank 常见宽表写法。"""
from qsys.factor import factor


@factor(name="user_pv_corr_20", category="volume",
        description="20日收益与成交额变化的滚动相关系数，取负（量价背离为强）")
def user_pv_corr_20(panel):
    ret = panel.returns                                   # 日收益宽表
    d_amt = panel.amount.pct_change(fill_method=None)     # 成交额日变化率
    # 逐列滚动相关：DataFrame.rolling(...).corr(other) 按列对齐计算
    corr = ret.rolling(20, min_periods=15).corr(d_amt)
    corr = corr.clip(-1, 1)          # rolling corr 在极端数据下可能越界，裁剪保护
    smoothed = corr.ewm(span=5).mean()                    # ewm 平滑
    return -smoothed.rank(axis=1, pct=True)               # 截面百分位排名（axis=1=横截面）
```

其他常用宽表片段：`close.rolling(250).max()`（滚动极值）、
`ret.rolling(20).std()`（滚动波动）、`df.rank(axis=1, pct=True)`（截面排名）、
`(close - close.rolling(20).mean()) / close.rolling(20).std()`（滚动zscore）。

## 4. 新因子文件命名规则与生效方式

- 文件放 `qsys/factors/` 目录；**用户因子必须命名 `user_*.py`**（内置因子 `builtin_*.py`，勿改）。
  `_` 前缀文件会被扫描器跳过。文件底部不执行任何代码。
- 同名因子重复注册会覆盖（支持热重载）。
- 写完后使其生效，二选一：
  1. Web 服务已运行时：`POST http://localhost:8088/api/factors/reload`
     ```bash
     curl -X POST http://localhost:8088/api/factors/reload
     ```
  2. 直接 CLI（内部会 load_all_factors()）：
     ```bash
     cd /f/quant && "/c/Users/Admin/scoop/apps/python/current/python.exe" -m qsys.cli backtest user_mom_10
     ```

## 5. CLI 命令速查

全部在 `F:\quant` 目录下执行（bash 写法；PowerShell 把路径换成 `C:/Users/Admin/scoop/apps/python/current/python.exe` 即可）：

```bash
PY="/c/Users/Admin/scoop/apps/python/current/python.exe"
cd /f/quant

$PY -m qsys.cli build-panel [--kind stock|etf] [--force]     # 重建宽表缓存
$PY -m qsys.cli list-factors                                  # 列出已注册因子
$PY -m qsys.cli backtest NAME [--start 20200101] [--end 20260101] \
    [--quantiles 5] [--horizon 1] [--cost-bps 0]              # 跑回测并保存结果
$PY -m qsys.cli serve [--port 8088] [--host 0.0.0.0]          # 启动Web服务

$PY scripts/pull_full_market_data.py                          # 全量拉取（需AD_*环境变量）
$PY scripts/update_daily.py [--with-financials]               # 每日增量更新
$PY scripts/pull_industry_data.py                             # 拉行业成分（须等全量拉取结束，同账号并发会互踢）
```

## 6. REST API 速查表（前缀 http://localhost:8088）

| 方法 | 路径 | 用途 |
|---|---|---|
| GET | /api/health | 服务/panel/因子数健康检查 |
| GET | /api/codes?q=&kind=all&limit=50 | 搜索标的（code前缀或name子串） |
| GET | /api/kline/{code}?adjust=qfq&limit=500&indicators=ma,macd | K线+技术指标 |
| GET | /api/analysis/{code}?lookback=250 | 缺口+支撑压力位+量价密集区 |
| GET | /api/market/overview | 市场总览（涨跌家数/成交额/广度等） |
| GET | /api/factors | 因子列表 |
| POST | /api/factors/reload | 热重载 qsys/factors/*.py |
| GET | /api/factors/{name}/snapshot?top=50 | 因子最新截面 top/bottom |
| POST | /api/backtest | 运行回测（body: factor,start,end,quantiles,horizon,cost_bps） |
| GET | /api/backtest/results | 历史回测结果摘要列表 |
| GET | /api/backtest/results/{rid} | 单个回测完整结果 |
| GET | /api/sectors/strength?window=20 | 板块强度排名（缓存10分钟） |
| GET | /api/sectors/{industry_code}/members | 板块成员明细（按flow_5d降序） |
| GET | /api/data/status | 数据文件数/panel元信息/拉取进程状态/日志尾部 |
| POST | /api/data/update | 触发每日增量更新（body: {"with_financials":false}） |
| GET | /api/data/update/log?lines=100 | 增量更新日志尾部+运行状态 |
| POST | /api/data/rebuild-panel | 后台重建panel（防抖） |
| GET | /api/data/rebuild-panel/status | panel重建状态 |

## 7. 回测指标解读标准

回测结果 JSON 关键字段：`ic`（series/mean/std/ir/t_stat/positive_ratio/decay/cum_series）、
`quantile_cum`（Q1..Qn+long_short 累计净值）、`quantile_stats`（ann_ret/sharpe/max_dd/win_rate）、
`turnover.mean`、`yearly`（分年度 ic_mean/ls_ann_ret/ls_sharpe）。

判断标准（契约规定）：

| 指标 | 阈值 | 结论 |
|---|---|---|
| \|IC均值\| | > 0.02 | 因子可用 |
| \|IC均值\| | > 0.04 | 因子良好 |
| ICIR（ic.ir） | > 0.3 | 因子稳定 |
| 分层净值 | Q1→Qn 单调递增（或递减） | 必要条件，不单调则IC再高也不可用 |

辅助判断：`positive_ratio` 越接近1方向越一致；`decay` 看IC随 horizon(1/5/10/20) 衰减速度，
衰减慢适合低频；`turnover.mean` 高则须结合 cost_bps 重跑验证费后收益；
`yearly` 各年度符号一致才算穿越周期。IC为负的因子取反使用即可（关注绝对值与单调性）。

## 8. 防未来函数守则

框架用 **t 日因子值对 t+horizon 日收益** 评估，因子内部只能用截至当日的数据：

1. **严禁 `shift(-n)`**（任何负数shift都是偷看未来）。
2. 禁止 `rolling` 的 `center=True`；禁止先全样本 `mean()/std()/rank()` 再回填到每日
   （全样本统计包含未来信息，标准化只能用 rolling/expanding 或**横截面**（axis=1）操作）。
3. 禁止 `fillna(method='bfill')` / `bfill()`（用未来值填过去）。
4. 财务数据必须按 **ANN_DATE（公告日）** 对齐，不能按 REPORTING_PERIOD（报告期）对齐。
5. `pct_change/rolling/ewm/expanding/ffill` 沿时间轴（axis=0）都是安全的；
   `rank/zscore` 沿横截面（axis=1）也是安全的。
6. 检验法：把输入数据截断到某日 T 重算，因子在 T 及之前的值应与全量数据算出的完全一致。

## 9. Web 页面 hash 路由 URL 列表

| URL | 页面 |
|---|---|
| http://localhost:8088/#/overview | 市场总览（涨跌家数、成交额、广度、涨幅/成交额榜） |
| http://localhost:8088/#/stock?code=600519 | 个股分析（K线+指标+缺口+支撑压力+量价密集区） |
| http://localhost:8088/#/factor | 因子实验室（因子列表/回测/IC图/分层净值/截面） |
| http://localhost:8088/#/factor?result=<id> | 直接打开某次回测结果 |
| http://localhost:8088/#/sector | 板块强度（得分排名/历史/成员资金流） |
| http://localhost:8088/#/data | 数据管理（文件统计/更新数据/重建panel/日志） |
