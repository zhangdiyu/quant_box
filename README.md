# F:\quant — A股本地量化系统

纯本地、只读数据的 A股量化研究系统：行情浏览 + 技术分析 + 因子回测 + 板块强度 + 数据管理。
数据由 scripts/ 下的拉数脚本落盘为 parquet，Web/CLI 系统只读本地文件，不做任何网络登录。

系统契约见 `ARCHITECTURE.md`（函数签名/JSON字段/路径的唯一标准）。
因子开发速查手册见 `.claude/skills/factor-dev/SKILL.md`。

## 架构图

```
                 +------------------------------+
                 |  AmazingData API (券商数据源) |
                 +--------------+---------------+
                                | 仅 scripts/ 联网
                +---------------v-----------------+
                |  scripts/                       |
                |   pull_full_market_data.py 全量  |
                |   update_daily.py        每日增量 |
                |   pull_industry_data.py  行业成分 |
                +---------------+-----------------+
                                | 落盘 parquet/csv/json
                +---------------v-----------------+
                |  data/                          |
                |   kline/ 财务三表 code_list.csv  |
                |   industry/  panel/(宽表缓存)    |
                |   backtest_results/  logs/      |
                +---------------+-----------------+
                                | 只读
        +-----------------------v------------------------+
        |  qsys/  (核心库)                                |
        |   data.py      Panel宽表/K线读取                 |
        |   factor.py    @factor注册/发现/计算             |
        |   factors/     builtin_*.py + user_*.py 因子库  |
        |   indicators.py 技术指标/缺口/支撑压力            |
        |   backtest.py  IC/分层回测引擎                   |
        |   sector.py    板块资金流强度                    |
        |   cli.py       命令行入口                        |
        +---------+----------------------+----------------+
                  |                      |
        +---------v----------+  +--------v-----------------+
        |  python -m qsys.cli |  |  webapp/ (FastAPI :8088) |
        |  build-panel        |  |   server.py  /api/*      |
        |  backtest / serve   |  |   static/    SPA前端     |
        +--------------------+  +--------------------------+
                                          |
                          浏览器 http://localhost:8088
              #/overview #/stock #/factor #/sector #/data
```

## 启动方式

```bash
cd /f/quant
"/c/Users/Admin/scoop/apps/python/current/python.exe" -m qsys.cli serve
# 可选参数: --port 8088 --host 0.0.0.0
```

打开 http://localhost:8088 （自动跳转到 `/static/index.html`，默认 `#/overview`）。
运行 CLI / server 时 cwd 必须是项目根 `F:\quant`。

首次使用前需先构建宽表缓存：

```bash
"/c/Users/Admin/scoop/apps/python/current/python.exe" -m qsys.cli build-panel
```

## 五个页面

| 页面 | 路由 | 功能 |
|---|---|---|
| 市场总览 | `#/overview` | 涨跌家数、涨停/跌停约数、中位涨幅、总成交额、>MA20占比；60日成交额与上涨占比图；涨幅榜/成交额榜（点击跳个股页） |
| 个股分析 | `#/stock?code=` | 搜索标的；K线（红涨绿跌）+MA/BBI/MACD/KDJ/RSI/BOLL；未回补缺口标注、支撑/压力位虚线（强度星级）、量价密集区；复权切换 |
| 因子实验室 | `#/factor` | 因子列表（按类别分组）、热重载；回测表单（区间/分层数/持有期/费率）；IC时序+累计IC、分层累计净值、IC衰减、分年度表；历史结果对比；最新截面 top/bottom |
| 板块强度 | `#/sector` | 板块综合得分排名（5日涨/20日超额/资金流入比/连续流入/广度/量能）；前10板块60日得分历史；板块成员资金流明细。无行业数据时按代码前缀板块聚合并提示 |
| 数据管理 | `#/data` | 各类数据文件统计、panel构建时间、行业数据就绪状态；一键增量更新（可含财务）+ 实时日志；重建Panel；全量拉取进行中时禁用更新 |

## 数据管道

四条管道的关系：**全量拉取**打底 → **每日增量**维护最新 → **行业数据**独立补充 → 任何K线数据变化后**重建panel**才对宽表/因子/板块生效。

| 管道 | 命令 | 说明 |
|---|---|---|
| 全量拉取 | `python scripts/pull_full_market_data.py` | 拉全市场日K+财务三表到 data/，耗时长，后台运行，日志 data/logs/pull_full.log。需 AD_* 环境变量 |
| 每日增量 | `python scripts/update_daily.py [--with-financials]` | 按 data/state.json 断点续传增量K线；也可在数据管理页一键触发（POST /api/data/update）。日志 data/logs/update_daily.log |
| 行业数据 | `python scripts/pull_industry_data.py` | 拉行业指数与成分到 data/industry/。**必须等全量拉取结束后运行**（同账号并发登录会互踢）。缺失时板块页自动降级为代码前缀板块 |
| 重建panel | `python -m qsys.cli build-panel --force` | 把 kline/*.parquet 合成 data/panel/stock/ 宽表缓存（float32）并刷新 names.csv；或在数据管理页点「重建Panel」 |

以上 `python` 均指 `C:/Users/Admin/scoop/apps/python/current/python.exe`。
全量拉取可能仍在进行中：系统所有模块都容忍部分数据（缺失/损坏文件自动跳过）。

## 开发与测试

pytest 测试套件位于 `tests/`（契约见 ARCHITECTURE.md 第35节），只测稳定模块，
不依赖网络、不写 `data/` 目录、可重复运行：

```bash
cd /f/quant
"/c/Users/Admin/scoop/apps/python/current/python.exe" -m pip install pytest   # 首次
"/c/Users/Admin/scoop/apps/python/current/python.exe" -m pytest -q            # 全量运行
"/c/Users/Admin/scoop/apps/python/current/python.exe" -m pytest tests/test_indicators.py -q  # 单文件
```

| 文件 | 被测模块 | 覆盖点 |
|---|---|---|
| `tests/conftest.py` | — | 公共 fixture：合成 MockPanel（10股×300日随机游走OHLCV，duck-typing 实现契约第2节 Panel 属性）、`patched_panel`（monkeypatch `qsys.data.get_panel`）、手工K线工厂 `ohlcv_factory` |
| `tests/test_indicators.py` | `qsys/indicators.py` | MA/BBI/BOLL/ATR/VMA 手工小样本对拍；MACD 恒等式与常数序列；KDJ/RSI 值域与走平边界（RSV/RSI=50）；detect_gaps 手工缺口（回补/未回补/阈值过滤）；support_resistance 与 volume_profile 的空表/3行/h==l 边界 |
| `tests/test_jsonutil.py` | `webapp/jsonutil.py` | clean_json 全类型：原生标量、NaN/Inf→None、numpy 标量/数组、pandas Timestamp/Series/Index、嵌套容器、未知对象转 str、`json.dumps(allow_nan=False)` 可序列化 |
| `tests/test_journal.py` | `qsys/journal.py` | FIFO 配对与部分成交拆分、汇总统计与累计盈亏序列、录入校验错误（code/side/date/price/shares）、增删查；`JOURNAL_PATH` monkeypatch 到 tmp_path，数据层依赖全部 mock |
| `tests/test_universe.py` | `qsys/universe.py` | tradeable_mask 三开关（exclude_st / min_list_days / require_volume）独立与组合逻辑、晚上市/停牌构造、risk_codes ST识别 |
| `tests/test_factor_registry.py` | `qsys/factor.py` | load_all_factors 注册数量≥34、meta 结构与排序、同名覆盖、compute_factor 返回类型校验（非 DataFrame 抛 TypeError）、防未来函数冒烟（截断末日重算） |
| `tests/test_data.py` | `qsys/data.py` | 真实文件 `data/kline/000001.SZ.parquet` 只读：qfq 最后一日==原始价、qfq/hfq 复权不变式、limit 截取、缺失代码返回 None（文件缺失自动 skip） |

约定：新增测试沿用 conftest 的合成 panel / monkeypatch 方式，禁止读写真实
`data/` 缓存（`test_data.py` 的只读真实文件用例除外）；本轮正被编辑的
`qsys/backtest.py`、`qsys/portfolio.py`、`qsys/timing.py` 暂不纳入测试。

## 目录结构

```
F:\quant\
├── ARCHITECTURE.md            # 架构契约（唯一标准）
├── README.md                  # 本文件
├── requirements.txt
├── .claude/skills/factor-dev/SKILL.md   # 因子开发速查手册
├── scripts/                   # 拉数脚本（唯一允许联网的模块）
│   ├── ad_common.py           # AmazingData 登录/公共封装
│   ├── pull_full_market_data.py
│   ├── update_daily.py
│   └── pull_industry_data.py
├── qsys/                      # 核心库（顶层包）
│   ├── data.py                # 数据访问层 / Panel宽表
│   ├── factor.py              # 因子注册框架
│   ├── factors/               # builtin_*.py 内置因子 + user_*.py 用户因子
│   ├── indicators.py          # 技术指标 / 缺口 / 支撑压力 / 量价密集区
│   ├── backtest.py            # 回测引擎（IC/分层/换手/成本）
│   ├── sector.py              # 板块强度
│   └── cli.py                 # 命令行入口（build-panel/list-factors/backtest/serve）
├── webapp/                    # FastAPI 服务（顶层包）
│   ├── server.py              # app + /api/* endpoints
│   └── static/                # 纯静态SPA（index.html + css/ + js/ + vendor/echarts）
└── data/                      # 本地数据（布局详见 ARCHITECTURE.md 第1节）
    ├── kline/  balance_sheet/  income/  cash_flow/
    ├── panel/stock/  industry/  backtest_results/
    ├── code_list.csv  names.csv  state.json
    └── logs/
```
