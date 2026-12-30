# 量化系统架构契约（v1）

本文档是系统所有模块的**唯一契约**。所有实现必须严格遵守这里定义的函数签名、
JSON 字段名、文件路径。有分歧时以本文档为准。

## 0. 环境

- Python: 当前运行环境中的 `python`
- 已安装：pandas, pyarrow, numpy, scipy, statsmodels, tables, fastapi, uvicorn, AmazingData(仅拉数脚本用)
- 运行 CLI / server 时 cwd 必须是项目根（`qsys`、`webapp` 均为顶层包）
- 所有 .py/.js/.html 文件一律 UTF-8 编码；`# -*- coding: utf-8 -*-` 头
- **禁止**在 qsys/webapp 中 import AmazingData 或做任何网络登录 —— web系统只读本地数据
  （唯一例外：scripts/ 下的拉数脚本；数据更新按钮以子进程方式调 scripts/update_daily.py）
- Web 服务端口：**8088**

## 1. 数据布局（已存在，由 scripts/ 拉取维护）

```
data\
├── kline/{code}.parquet         # 单标的日K：index=date(DatetimeIndex,升序),
│                                #   columns: code,open,high,low,close,volume,amount,backward_factor
├── balance_sheet/{code}.parquet # 资产负债表(仅A股)，含 MARKET_CODE,SECURITY_NAME,REPORTING_PERIOD,
│                                #   STATEMENT_TYPE,ANN_DATE + 科目列
├── income/{code}.parquet        # 利润表，同上结构（OPERA_REV,NET_PRO_EXCL_MIN_INT_INC,BASIC_EPS等）
├── cash_flow/{code}.parquet     # 现金流量表
├── code_list.csv                # columns: code,type  (type: stock|etf)
├── names.csv                    # (build_panel生成) columns: code,name
├── panel/stock/{field}.parquet  # (build_panel生成) 宽表: index=date, columns=code, float32
│                                #   field ∈ open,high,low,close,volume,amount,factor
├── panel/stock/meta.json        # {"built_at":"...","n_codes":N,"start":"YYYY-MM-DD","end":"...","fields":[...]}
├── industry/                    # (scripts/pull_industry_data.py 生成，可能不存在)
│   ├── base_info.parquet        # 行业指数基本信息
│   └── constituents.parquet     # columns: industry_code,industry_name,code
├── backtest_results/{id}.json   # 回测结果持久化
├── state.json                   # 增量更新状态
└── logs/                        # pull_full.log / update_daily.log
```

注意：全量拉取可能仍在进行，任何模块必须容忍**部分数据**：文件缺失→跳过该标的；
读单个 parquet 失败(损坏/写入中)→ try/except 跳过，不得崩溃。

## 2. qsys.data（已实现，其他模块直接用，勿改）

```python
from qsys import data

data.DATA_ROOT: Path            # <项目根>/data
data.list_codes(kind="all"|"stock"|"etf") -> pd.DataFrame   # columns: code,type,name(可能为空str)
data.load_kline(code, adjust="none"|"qfq"|"hfq", limit=None, *, asof=None) -> pd.DataFrame|None
    # 先截取到 asof（含），再复权。因子只用已知值前填，起初缺失则以首个有效因子为基准。
    # index=date; columns: open,high,low,close,volume,amount,backward_factor
    # qfq=前复权(price*factor/latest_factor, 用于图表), hfq=后复权(price*factor, 用于计算)
    # limit=N 只返回最后N行; 文件不存在/损坏返回 None
data.build_panel(kind="stock", force=False) -> dict         # 构建宽表缓存+names.csv, 返回meta
data.panel_meta(kind="stock") -> dict|None                  # 读 meta.json
class data.Panel:               # 通过 data.get_panel() 获取, 单例, 懒加载各字段
    .dates: pd.DatetimeIndex    .codes: list[str]
    .open .high .low .close .volume .amount .factor  -> 宽DataFrame(date x code, float32)
    .close_adj .open_adj  -> 后复权价 (close*factor)
    .returns -> 日收益宽表 close_adj.pct_change()
    .name_of(code) -> str
data.get_panel(kind="stock", refresh=False) -> Panel
```

## 3. qsys.factor 因子框架（已实现，勿改）

```python
from qsys.factor import factor, list_factors, get_factor, compute_factor, load_all_factors

@factor(name="mom_20", category="momentum", description="20日动量")
def mom_20(panel):                 # panel: data.Panel
    return panel.close_adj.pct_change(20)   # 必须返回 DataFrame(index=date, columns=code)

list_factors() -> list[dict]       # [{"name","category","description","builtin":bool,"module"}]
compute_factor(name, panel=None) -> pd.DataFrame
load_all_factors(reload=False)     # 扫描并 import qsys/factors/*.py（排除_前缀）
```

因子文件放 `qsys/factors/`，内置因子文件名 `builtin_*.py`（builtin=True），
用户因子 `user_*.py`。因子函数**只能用截至当日的数据**（框架回测时会用 t 日因子对 t+1 日收益，
因子内部严禁 shift(-1) 之类未来函数）。

## 4. qsys.indicators 技术指标（Agent A 实现）

所有函数第一个参数 `df`：单标的 DataFrame（index=DatetimeIndex 升序，
columns 含 open,high,low,close,volume,amount），返回与 df.index 对齐的结果。

```python
def ma(df, periods=(5,10,20,60)) -> pd.DataFrame        # 列名 MA5,MA10,...
def bbi(df) -> pd.Series                                 # name="BBI", (MA3+MA6+MA12+MA24)/4
def macd(df, fast=12, slow=26, signal=9) -> pd.DataFrame # 列 DIF,DEA,MACD (MACD=2*(DIF-DEA))
def kdj(df, n=9, m1=3, m2=3) -> pd.DataFrame             # 列 K,D,J；用ewm(com=m-1)平滑RSV
def rsi(df, periods=(6,12,24)) -> pd.DataFrame           # 列 RSI6,RSI12,RSI24；Wilder平滑
def boll(df, n=20, k=2) -> pd.DataFrame                  # 列 MID,UPPER,LOWER
def dmi(df, n=14, m=6) -> pd.DataFrame                   # 列 PDI,MDI,ADX,ADXR
def atr(df, n=14) -> pd.Series                           # name="ATR"
def vol_ma(df, periods=(5,10)) -> pd.DataFrame           # 列 VMA5,VMA10 (成交量均线)
def compute_indicators(df, names: list[str]) -> dict[str, list]
    # names里的合法值: "ma","bbi","macd","kdj","rsi","boll","dmi","atr","vol_ma"
    # 返回扁平 dict: {"MA5":[...],"BBI":[...],"DIF":[...]}，值为list，NaN→None（JSON安全）

def detect_gaps(df, min_gap_pct=0.005, lookback=250) -> list[dict]
    # 缺口: 向上缺口 low[t]>high[t-1]；向下 high[t]<low[t-1]；幅度>=min_gap_pct
    # 返回 [{"date":"YYYY-MM-DD","kind":"up"|"down","low":float,"high":float,
    #         "pct":float,"filled":bool,"filled_date":str|None}]
    # filled: 后续任一日价格区间完全穿越缺口区间
def support_resistance(df, lookback=250) -> dict
    # 综合: pivot高低点聚类(fractal 5日分型) + 未回补缺口边缘 + 成交量密集区 + MA60/MA120/前高前低
    # {"supports":[{"price":float,"strength":1..5,"kind":"pivot|gap|volume|ma|prev_low","label":str}],
    #  "resistances":[...同构...], "last_close":float}
    # supports 均 < last_close，resistances 均 > last_close，各自最多8条，按strength降序
def volume_profile(df, lookback=120, bins=24) -> list[dict]
    # 按典型价(h+l+c)/3分桶累计amount: [{"price_low":..,"price_high":..,"amount":..}]
```

实现要求：纯 pandas/numpy 向量化，禁止逐行循环（detect_gaps/分型允许必要的numpy循环）；
h==l 时除法保护；不足窗口期返回NaN。

## 5. qsys.backtest 回测引擎 + qsys.cli（Agent B 实现）

```python
def run_backtest(factor_name, start=None, end=None, quantiles=5, horizon=1,
                 cost_bps=0.0, min_stocks=100, save=True) -> dict
```
流程：`load_all_factors()` → `compute_factor(factor_name)` 得 F(date×code) →
按 end 截断因子输入，保留 start 前预热。前向收益 fwd = close_adj.shift(-horizon) / close_adj - 1，
先截断价格再算标签。截止日外的收益不可用于训练或评估。
- RankIC 序列：spearman(F_t, fwd_t)（用 scipy.stats.spearmanr 或 rank 后 corr）
- IC 衰减：horizon ∈ {1,5,10,20} 各算 IC 均值
- 分层仅按当日有价、有量、因子有效的股票排名，不按未来报价筛选。截面不足时不建新组。
- params.method = daily_sleeves_v2。每个交易日分配 1/horizon 给当日等权组，
  聚合最近 horizon 组的目标权重。只复利逐日收盘收益。停牌冻结，按前价估值至复牌。
- 换手按漂移后的原持仓与调仓后权重之差的绝对值求和，含建仓。成本按单边基点扣除。
  long_short = Qn 毛收益 - Q1 毛收益 - 两腿成本。这是收盘到收盘的研究口径，未模拟融券与涨跌停。
- 统计：ann_ret=(1+r).prod()**(252/n)-1, sharpe=mean/std*sqrt(252), max_dd, win_rate
- 分年度统计

返回 JSON-safe dict（float 用 round(6)，NaN→None）：
```json
{"id":"mom_20_20260703_153000","factor":"mom_20","params":{"start":,"end":,"quantiles":,"horizon":,"cost_bps":},
 "run_at":"...","n_days":N,"coverage":{"mean_stocks":..},
 "dates":["YYYY-MM-DD",...],
 "ic":{"series":[...],"mean":..,"std":..,"ir":..,"t_stat":..,"positive_ratio":..,
       "decay":{"1":..,"5":..,"10":..,"20":..},"cum_series":[...]},
 "quantile_cum":{"Q1":[...],"Q2":[...],...,"long_short":[...]},
 "quantile_stats":{"Q1":{"ann_ret":..,"sharpe":..,"max_dd":..,"win_rate":..},...,
                   "long_short":{...同构}},
 "turnover":{"mean":..},
 "yearly":[{"year":2014,"ic_mean":..,"ls_ann_ret":..,"ls_sharpe":..}]}
```
save=True 时写 `data/backtest_results/{id}.json`。另实现：
```python
def list_results() -> list[dict]   # 读目录所有json的摘要 [{"id","factor","run_at","params",
                                   #   "ic_mean","ic_ir","ls_ann_ret","ls_sharpe"}] 按run_at倒序
def load_result(result_id) -> dict|None
```

`qsys/cli.py`（`python -m qsys.cli <cmd>`，argparse）：
- `build-panel [--kind stock|etf] [--force]`
- `list-factors`
- `backtest NAME [--start 20200101] [--end ...] [--quantiles 5] [--horizon 1] [--cost-bps 0]`
  打印关键统计表格 + 保存路径 + 提示 `http://localhost:8088/#/factor?result=<id>`
- `serve [--port 8088] [--host 0.0.0.0]` → uvicorn.run("webapp.server:app",...)
cli 入口处 `sys.path.insert(0, str(Path(__file__).parents[1]))` 保证可从任意cwd运行。

## 6. qsys.sector 板块强度（Agent C 实现）

```python
def load_industry_mapping() -> pd.DataFrame|None
    # 读 data/industry/constituents.parquet → columns: industry_code,industry_name,code；无文件返回None
def board_fallback_mapping(codes: list[str]) -> pd.DataFrame
    # 无行业数据时按代码前缀分板块: 60x=沪主板,000/001=深主板,002/003=中小板,
    # 300/301=创业板,688/689=科创板,8xx/4xx=北交所；industry_code=板块名
def sector_strength(window=20) -> dict
```
算法（基于 Panel 宽表，纯本地行情，不依赖券商资金流）：
- 个股日资金流代理 mfv_t = amount_t * clv_t，clv=(2*close-high-low)/(high-low)，h==l时=0
- 板块日净流入 = Σ成员mfv；板块成交额 = Σ成员amount
- flow_5d = mfv近5日和；flow_ratio = flow_5d / amount近20日均值（强度归一）
- consec_inflow_days：从最新日往前数板块日净流入>0 的连续天数
- 板块等权日收益 = 成员 returns 均值；ret_5d/ret_20d 复利；rel_20d = 板块ret_20d − 全市场等权ret_20d
- breadth = 成员中 close>MA20 的比例（最新日）
- vol_expansion = 板块amount 5日均 / 60日均
- score = 0.2*z(ret_5d)+0.2*z(rel_20d)+0.25*z(flow_ratio)+0.15*z(consec/10 cap1)+0.1*z(breadth)+0.1*z(vol_expansion)
  （z=横截面zscore，clip±3）
成员<5只的板块剔除。返回：
```json
{"as_of":"YYYY-MM-DD","mode":"industry"|"board_fallback","window":20,
 "sectors":[{"industry_code":..,"industry_name":..,"score":..,"rank":1,
   "ret_5d":..,"ret_20d":..,"rel_20d":..,"flow_5d":..,"flow_ratio":..,
   "consec_inflow_days":..,"breadth":..,"vol_expansion":..,"n_members":..,
   "top_stocks":[{"code":..,"name":..,"ret_5d":..,"flow_5d":..}]}],   // top_stocks按flow_5d取前8
 "score_history":{"dates":[近60交易日],"series":{industry_name:[score...] 仅总分前10板块}}}
```
```python
def sector_members(industry_code) -> list[dict]
    # [{"code","name","close","ret_1d","ret_5d","ret_20d","flow_5d","amount_5d"}] 按flow_5d降序
```
另写 `scripts/pull_industry_data.py`：复用 scripts/ad_common.py 登录，
get_industry_base_info → 筛选申万一级(或全部)行业 → get_industry_constituent 逐行业拉成分 →
存 data/industry/base_info.parquet 和 constituents.parquet(industry_code,industry_name,code)。
串行执行、异常重试1次、日志到 data/logs/pull_industry.log。文件头注释注明：
必须等全量拉取结束后运行（同账号并发登录会互踢）。

## 7. 内置因子库（Agent D 实现，qsys/factors/builtin_*.py）

全部用 @factor 装饰器注册，**宽表向量化**（直接操作 panel 的 DataFrame，不逐股循环）。
禁止未来函数。按文件分组：

`builtin_price.py`（category="momentum"/"reversal"/"volatility"）:
- mom_20 / mom_60 / mom_120：N日动量 close_adj.pct_change(N)
- reversal_5：5日反转（-pct_change(5)）
- volatility_20：20日收益率标准差（低波取负值不做，保留原值）
- high_52w：close_adj / 250日rolling max − 1（接近新高为强）
- ma20_bias：close/MA20 − 1

`builtin_volume.py`（category="volume"/"liquidity"）:
- amount_ratio_5_20：5日均额/20日均额
- amihud_20：-|ret|/amount 的20日均值（负号使流动性好=大值）× 1e9 缩放
- clv_flow_5：Σ5日(amount*clv)/Σ20日amount，clv同sector定义
- turn_std_20：amount 20日变异系数(std/mean)取负

`builtin_technical.py`（category="technical"）:
- bbi_dev：close/BBI − 1（BBI=(MA3+MA6+MA12+MA24)/4，宽表实现）
- macd_hist：宽表 DIF-DEA（12,26 ewm），除以close归一
- rsi_14：宽表 Wilder RSI14
- boll_pos：(close−MA20)/(2*std20)，即%b的中心化
- kdj_j：宽表J值（RSV ewm平滑）

每个因子 description 写中文一句话（会显示在前端）。文件底部不执行任何代码。

## 8. webapp（Agent E 实现：webapp/__init__.py + webapp/server.py）

FastAPI；`app = FastAPI(title="Quant System")`；启动时 `load_all_factors()`；
`/static` 挂载 StaticFiles(directory=项目根/webapp/static)；GET `/` → RedirectResponse("/static/index.html")。
server.py 顶部把项目根插入 sys.path。所有endpoint加 try/except 返回 `{"error": str(e)}` + status 500。
JSON中不得出现NaN/Infinity（用工具函数清洗）。

Endpoints（全部前缀 /api）：
- `GET /api/health` → {"status":"ok","panel":panel_meta()或null,"factor_count":N}
- `GET /api/codes?q=&kind=all&limit=50` → [{"code","name","type"}]，q匹配code前缀或name子串
- `GET /api/kline/{code}?adjust=qfq&limit=500&indicators=ma,macd`
  → {"code","name","dates":[...],"ohlc":[[o,h,l,c],...],"volume":[...],"amount":[...],
     "indicators":{...compute_indicators输出...}}   # 404 if code无数据
- `GET /api/analysis/{code}?lookback=250`
  → {"code","name","last_close",
     "gaps":detect_gaps(未回补的+最近已回补5条),"levels":support_resistance(...),
     "volume_profile":volume_profile(...)}
- `GET /api/market/overview` → 用Panel最新2日+近60日：
  {"as_of","adv","dec","flat","median_ret","up_ma20_ratio","limit_up_approx"(ret>=0.095),
   "limit_down_approx","total_amount",
   "amount_series":{"dates":[60d],"values":[...]},
   "breadth_series":{"dates":[60d],"adv_ratio":[...]},   // 每日上涨家数占比
   "top_gainers":[{code,name,ret,amount}前20],"top_amount":[{code,name,ret,amount}前20]}
- `GET /api/factors` → list_factors()
- `POST /api/factors/reload` → 重新load_all_factors(reload=True)，返回{"count":N}
- `GET /api/factors/{name}/snapshot?top=50` → 最新截面
  {"date","top":[{code,name,value}],"bottom":[...]}
- `POST /api/backtest` body {"factor","start","end","quantiles","horizon","cost_bps"} → run_backtest完整结果
  （同步执行即可，加 threading.Lock 防并发重算）
- `GET /api/backtest/results` → list_results()
- `GET /api/backtest/results/{rid}` → load_result 或404
- `GET /api/sectors/strength?window=20` → sector_strength()（内存缓存10分钟，参数变化失效）
- `GET /api/sectors/{industry_code}/members` → sector_members()
- `GET /api/data/status` → {"kline_files","balance_files","income_files","cashflow_files",
   "panel":panel_meta(),"pull_running":bool,"update_running":bool,"industry_ready":bool,
   "last_update":state.json内容或null,"log_tail":[pull_full.log最后10行]}
   pull_running/update_running 检测：`wmic process get commandline` 输出中含
   pull_full_market_data.py / update_daily.py（subprocess调用，容错）
- `POST /api/data/update` body {"with_financials":false} →
   若 pull_running 或 update_running → {"started":false,"reason":"..."}
   否则 subprocess.Popen([PYTHON, "scripts/update_daily.py", ...], cwd=项目根,
   env=os.environ) 记录pid → {"started":true}。AD_*环境变量缺失时返回started:false+提示。
- `GET /api/data/update/log?lines=100` → {"running":bool,"lines":[update_daily.log尾部]}
- `POST /api/data/rebuild-panel` → 后台线程 build_panel(force=True)，双击防抖 → {"started":bool}
- `GET /api/data/rebuild-panel/status` → {"running":bool,"meta":panel_meta()}

PYTHON 使用 `sys.executable`。

## 9. 前端（Agent F1: 壳+总览+数据页；Agent F2: 个股+因子+板块页）

纯静态 SPA，无构建工具。深色主题（背景#0f1419，卡片#1a2129，文字#d8dee6，
涨#e05555 跌#4caf7d —— A股红涨绿跌！），CSS变量定义在 style.css。
ECharts 本地加载：`<script src="/static/vendor/echarts.min.js"></script>`。

文件：
```
static/index.html      # F1：<nav>5个tab + <div id="page">容器 + 按序加载所有js
static/css/style.css   # F1：主题、布局、卡片、表格、按钮、表单、loading、响应式
static/js/common.js    # F1：window.Q 工具集（契约如下）
static/js/overview.js  # F1：市场总览页
static/js/datamgmt.js  # F1：数据管理页
static/js/stock.js     # F2：个股分析页
static/js/factor.js    # F2：因子实验室页
static/js/sector.js    # F2：板块强度页
```

**common.js 契约（F1实现，F2只调用）**：
```js
window.Q = {
  api: async (path, opts) => {...},      // fetch('/api'+path)，非2xx或{error}时throw Error(msg)
  el: (html) => Element,                  // 模板字符串转DOM
  fmt: { pct:(v,d=2)=>"+1.23%"带色span字符串classe up/down, num:(v,d=2), amt:(v)=>"1.23亿/万" ,
         signColor:(v)=>"up"|"down"|"" },
  chart: (dom, option) => echartsInstance, // 应用深色主题默认(背景透明,轴线色#2a3340,文字#8b98a8)后setOption
  debounce: (fn, ms) => fn,
  pages: {},                              // 各页面js注册: Q.pages.overview = {title:"市场总览", mount(el){...}}
  navigate: (hash) => {},                 // 切页
  toast: (msg, type="info") => {}         // 右上角提示
};
```
index.html 底部路由逻辑：hashchange → 解析 `#/pageName?param=x` → 清空#page → 调 Q.pages[pageName].mount(el, params)。
默认 #/overview。nav顺序: overview(市场总览) stock(个股分析) factor(因子实验室) sector(板块强势) data(数据管理)。

**overview.js**：调 /api/market/overview。顶部stat卡片行（上涨/下跌家数、涨停约、中位涨幅、
总成交额、>MA20占比）；两张图（60日成交额柱状图、60日上涨家数占比折线）；
两张表（涨幅榜、成交额榜，点击行跳转 `#/stock?code=xxx`）。

**datamgmt.js**：调 /api/data/status 渲染数据概况卡片（各类文件数、panel构建时间、行业数据是否就绪）；
「更新数据」按钮（可勾选含财务）→POST /api/data/update→轮询 /api/data/update/log 显示日志尾部(2s间隔，
running=false停止)；「重建Panel」按钮同理；pull_running=true时显示"全量拉取进行中"横幅并禁用更新按钮；
industry_ready=false 时提示运行 pull_industry_data.py 的命令。

**stock.js**：顶部搜索框（输入→debounce→/api/codes 下拉选择）+复权切换(qfq/none)+
指标多选(MA/BBI/MACD/KDJ/RSI/BOLL)。主图：ECharts K线（candlestick红涨绿跌）+MA/BBI线+
未回补缺口用 markArea 半透明标注+支撑压力位 markLine 虚线(label显示价位和kind)+
成交量副图+选中震荡指标副图(MACD柱线/KDJ/RSI)。dataZoom联动。
右侧栏：支撑/压力位列表(强度星级)、缺口列表、量价密集区横向条形图。
url参数 code= 直接加载。

**factor.js**：左栏因子列表(按category分组，显示description，「重载因子」按钮→POST /api/factors/reload)；
中部回测表单(start/end/quantiles/horizon/cost_bps)+「运行回测」；
结果区：统计卡片(IC均值/ICIR/多空年化/夏普/最大回撤/胜率/换手)、
IC时序柱状图+累计IC折线(双y轴)、分层累计净值多折线图(Q1..Qn+long_short)、
IC衰减柱状图、分年度表格；「历史结果」下拉(/api/backtest/results)可加载旧结果对比查看；
「最新截面」表格(snapshot top/bottom各50，点击跳个股页)。
url参数 result=<id> 直接加载历史结果。

**sector.js**：调 /api/sectors/strength。mode=board_fallback 时顶部提示"行业成分数据未就绪，
当前按板块聚合"。左：得分排名表（板块名/得分/5日涨/20日超额/流入比/连续流入天数/广度，
得分渐变色背景）；右上：前10板块60日得分历史折线；右下：点击板块行→/api/sectors/{code}/members
成员表(资金流降序，点击跳个股页)。

所有页面：加载中显示 spinner；接口错误 Q.toast 显示并在页面显示错误占位。

## 10. Skill（Agent G 实现）

`.agents/skills/factor-dev/SKILL.md`，YAML frontmatter:
name: factor-dev；description 写清触发场景（本项目内开发量化因子/跑回测/查数据/看板块强度时用）。
正文包含：数据布局速查、Panel字段表、@factor完整示例（含常见宽表写法：pct_change/rolling/ewm/rank）、
新因子文件放哪、如何立即生效（POST /api/factors/reload 或 CLI）、CLI命令速查（含完整python路径）、
REST API速查表、回测结果字段解读（IC/ICIR/分层单调性判断标准：|IC|>0.02可用，>0.04良好，
ICIR>0.3稳定；分层需单调）、防未来函数守则、web页面URL导航。
另写 `README.md`：系统总览、启动方式、页面功能、数据管道说明、目录结构。
更新 `requirements.txt` 追加 fastapi/uvicorn。

## 11. 通用约束

- 每个agent只写自己负责的文件，不改别人的
- Python文件写完必须 `python -m py_compile` 验证（用第0节的完整python路径）
- 时间相关：pandas Timestamp 序列化为 "YYYY-MM-DD" 字符串
- 性能：Panel级运算注意内存（float32），单请求响应目标<3s（sector_strength等重计算加缓存）
- 不引入新第三方依赖（现有pandas/numpy/scipy/fastapi/uvicorn足够）

---

# v2 扩展契约（第二批模块）

## 12. 通用改动（已由主会话完成，agent勿改）

- `webapp/server.py` 启动时自动扫描 `webapp/routers/*.py`，每个文件须暴露
  `router = fastapi.APIRouter()`（路径自带 /api 前缀写全），server 自动 include。
  **新模块的endpoint一律写在自己的 router 文件里，禁止改 server.py**
- `index.html` nav 新增4个tab并加载新js：review(每日复盘)/scanner(扫描器)/
  portfolio(组合回测)/journal(交易日志)，页面js须注册 Q.pages.{review,scanner,portfolio,journal}
- 复用 v1 的 Q.* 前端契约、clean_json 约定（每个router文件自带一份 _clean 工具或
  from webapp.jsonutil import clean_json —— jsonutil 由主会话提供 clean_json(obj)）

## 13. 扫描器 qsys/screener.py + webapp/routers/screener.py + static/js/scanner.js

```python
def scan(date=None, force=False) -> dict   # date=None取panel最新日；结果缓存 data/screener/{date}.json
```
信号全部基于 Panel 宽表向量化（不逐股读文件）：
- vol_breakout 放量突破：amount > 2×20日均额 且 close > 前60日最高close(不含当日)
- bbi_cross_up 站上BBI：昨close<昨BBI 且 今close>今BBI（BBI宽表=(MA3+MA6+MA12+MA24)/4）
- macd_golden MACD金叉：DIF昨<DEA昨 且 DIF今>DEA今（宽表ewm）
- near_gap 接近缺口：距最近未回补缺口区间边缘<3%。缺口宽表向量化：
  up缺口日 low_t > high_{t-1}×(1+0.005)，缺口区间[high_{t-1}, low_t]；
  回补判定用未来low的反向cummin：rev_min_low = low[::-1].cummin()[::-1].shift(-1)，
  up缺口已回补 ⟺ rev_min_low_t <= 区间下沿（down缺口对称用rev_max_high）；只看近120日缺口
- inflow_streak 连续资金流入：mfv(=amount*clv)连续≥3日>0 且 5日flow_ratio进入截面前10%
- oversold_bounce 超跌反弹：RSI14<30(昨日) 且 今日阳线 且 amount>1.5×20日均额
- limit_up 今日涨停(近似)：按板别阈值 主板ret≥9.8%/创业科创≥19.8%/北交≥29% 且 close==high
- broken_limit 炸板(近似)：high达到涨停阈值但close未封住
返回：{"as_of","signals":{key:{"name":中文名,"desc":一句话,"stocks":[{code,name,close,ret,amount,
extra(信号专属字段如缺口价/连续天数)}...按amount降序≤80条]}},"counts":{key:总数}}
路由：GET /api/screener/scan?date=&force=false（缓存命中直接回；force=true重算）
GET /api/screener/dates → 已缓存的日期列表
前端 scanner.js：信号类型卡片（显示数量，点击展开表格），股票行点击跳 #/stock?code=；
顶部日期选择（默认最新）+「重新扫描」按钮。

## 14. 每日复盘 qsys/review.py + webapp/routers/review.py + static/js/review.js

```python
def market_review(date=None) -> dict   # 缓存同screener模式, data/review/{date}.json
```
- 情绪温度计：涨停数/跌停数(近似,板别阈值)、连板高度分布{1板:N,2板:N,3板+:N}
  （连板=连续涨停天数，宽表：涨停bool的连续计数）、炸板率=炸板/(封板+炸板)、
  涨跌家数比、总成交额及其近250日分位数、情绪分(0-100)=涨停数分位40%+涨跌比分位30%+成交额分位30%
- 近20日情绪分时序（折线）
- 板块轮动：调 sector.sector_strength()，取score_history近5日变化排名（今日score-5日前score）
  → {"risers":[...],"fallers":[...]}
- 涨停梯队：按连板数降序列表[{code,name,streak,close,amount}]≤50条
路由：GET /api/review?date=&force=false
前端 review.js：顶部情绪温度计大数字+色带、情绪分20日折线、涨停/连板统计卡片、
炸板率、板块轮动升降两列表、涨停梯队表（连板数用badge）。所有"近似"指标带角标注明。

## 15. 组合回测 qsys/portfolio.py + webapp/routers/portfolio.py + static/js/portfolio.js

```python
def run_portfolio_backtest(factor_name, start=None, end=None, top_n=50,
    rebalance="W",            # D/W/M 调仓频率（周/月取周期最后一个交易日发信号）
    cost_bps=15.0,            # 单边成本
    slippage_bps=10.0,        # 单边滑点
    save=True) -> dict
```
A股真实约束（这是与因子分层回测的核心差异，必须实现）：
- 信号日t收盘算因子排名 → t+1日以开盘价(open_adj)成交
- t+1开盘涨幅≥板别涨停阈值×0.98 → 视为涨停买不进，按排名顺延候选补足
- 卖出时t+1开盘跌幅≤-阈值×0.98 → 跌停卖不出，继续持有直到可卖
- 当日无行情(NaN)=停牌：买不进(顺延)，卖不出(持有)
- 等权建仓；持有期内不再平衡；成本=(cost_bps+slippage_bps)/1e4 双边各收
- 基准=全市场等权日收益(panel.returns行均值)，标注"等权基准(全市场)"
日期参数与 backtest.py 相同规则（先str再to_datetime）。
返回JSON：{"id","factor","params",...,"dates","nav":[...],"benchmark_nav":[...],
"drawdown":[...],"stats":{"ann_ret","ann_vol","sharpe","max_dd","calmar","win_rate",
"excess_ann","avg_holdings","avg_turnover_per_rebalance","n_rebalances"},
"yearly":[{"year","ret","excess","max_dd"}],
"latest_holdings":[{code,name,entry_date,entry_price,last_close,pnl_pct}]}
保存 data/portfolio_results/{id}.json；list_results()/load_result() 同backtest模式。
路由：POST /api/portfolio/backtest、GET /api/portfolio/results、GET /api/portfolio/results/{rid}
前端 portfolio.js：表单(因子下拉=GET /api/factors、top_n、调仓频率、成本滑点、区间)、
净值vs基准双线图+回撤面积副图、统计卡片、分年度表、最新持仓表。

## 16. 中性化与严谨检验 qsys/neutralize.py +（修改 qsys/backtest.py、factor.js —— 本模块独占这两个文件的修改权）

qsys/neutralize.py：
```python
def build_shares_table(force=False) -> pd.DataFrame  # 从balance_sheet逐股取TOT_SHARE，实际公告日优先，
    # 前向填充成日频宽表，缓存 data/aux/shares.parquet（读一次~6000个文件，只在缓存缺失/force时做）
def size_factor(panel) -> pd.DataFrame       # ln(close*shares)，shares缺失的股票为NaN
def industry_dummies(codes) -> pd.DataFrame|None  # 用sector.load_industry_mapping()；无行业数据回退board
def neutralize(F, panel, industry=True, size=True) -> pd.DataFrame
    # 逐日截面OLS残差（numpy lstsq，行业哑变量+ln市值），当日有效样本<50则该日原样返回
def newey_west_t(ic_series, lags=5) -> float  # statsmodels或手写HAC
```
backtest.py 修改（最小侵入）：run_backtest 增加参数 neutral: list = None（如["industry","size"]），
compute_factor后应用neutralize；ic结果增加 "nw_t_stat"(Newey-West) 和 "rolling_60": [60日滚动IC均值序列]；
params里记录neutral。
新增 sensitivity 接口（写在 webapp/routers/neutral.py）：
POST /api/backtest/sensitivity body {"factor","start","end","horizons":[1,5,10,20],"quantiles_list":[5,10]}
→ {"matrix":[{"horizon":1,"quantiles":5,"ic_mean":..,"ls_sharpe":..}...]}（复用run_backtest save=False，
串行执行并把中间结果缓存在内存防重复）
factor.js 修改：表单加"行业中性/市值中性"两个checkbox（POST时传neutral数组）；
结果区加 rolling IC 60日折线（有该字段才画）、NW-t显示在统计卡片；
加"参数敏感性"按钮→调sensitivity→ horizon×quantiles 的 ic_mean 表格热力着色。

## 17. 龙虎榜/两融 scripts/pull_flow_extras.py + qsys/extras.py + webapp/routers/extras.py

scripts/pull_flow_extras.py（参考pull_industry_data.py风格，复用ad_common，串行，
必须等其他拉取结束后运行）：对全部A股code_list调
get_long_hu_bang / get_block_trading / get_margin_summary（用begin_date/end_date模式近2年，
或is_local缓存模式——按接口文档二选一，注意这三个接口在示例里用的是is_local=False），
输出 data/extras/{long_hu_bang,block_trading,margin_summary}.parquet（多股合并成一张长表，
加code列；列名结构未知→打印首个返回的columns并原样保存+日志说明）。
qsys/extras.py：
```python
def lhb_by_date(date=None, limit=100) -> list[dict]    # 该日龙虎榜，文件缺失返回[]
def lhb_by_code(code, limit=20) -> list[dict]
def margin_summary_recent(code, days=60) -> list[dict]
def extras_ready() -> dict  # {"lhb":bool,"block":bool,"margin":bool}
```
列名未知：实现时动态取实际列，date/code列做启发式识别（含DATE/TRADE的列名、含CODE的列名），
其余列原样透传（前端动态渲染表头）。
路由：GET /api/extras/status、GET /api/extras/lhb?date=&code=、GET /api/extras/margin/{code}
前端：不新建页面——scanner.js顶部若extras_ready.lhb则加"今日龙虎榜"信号卡片(动态列表格)；
（stock.js的整合留待数据实际拉到后再做，本期不改stock.js）

## 18. 交易日志 qsys/journal.py + webapp/routers/journal.py + static/js/journal.js +（修改stock.js——本模块独占）

qsys/journal.py（存 data/journal.json，带文件锁threading.Lock）：
```python
def add_trade(t) -> dict      # t={code,side:"buy"|"sell",date:"YYYY-MM-DD",price,shares,note?} 
                              # 返回带自增id的记录；校验code存在、price/shares>0、side合法
def list_trades(code=None) -> list[dict]   # 按date升序
def delete_trade(trade_id) -> bool
def stats() -> dict
```
stats：FIFO配对成已平仓交易 → {"closed":[{code,name,entry_date,exit_date,entry_price,exit_price,
shares,pnl,pnl_pct,hold_days}],"open":[{code,name,entry_date,entry_price,shares,last_close,
float_pnl,float_pnl_pct}],"summary":{"n_closed","win_rate","avg_win_pct","avg_loss_pct",
"profit_factor","total_pnl","avg_hold_days"},"cum_pnl_series":{"dates":[...],"values":[...]}}
（last_close用data.load_kline(code, limit=1)）
路由：GET /api/journal/trades?code=、POST /api/journal/trades、DELETE /api/journal/trades/{tid}、
GET /api/journal/stats
前端 journal.js：录入表单(代码搜索复用/api/codes下拉、买/卖、日期、价格、数量、备注)、
统计卡片(胜率/盈亏比/总盈亏/平均持仓天数)、累计已实现盈亏折线、持仓中表格、已平仓表格、删除按钮。
stock.js 修改（仅此模块可改）：加载个股时并行GET /api/journal/trades?code=xxx，
有记录则在K线图加markPoint：买=红色向上箭头pin、卖=绿色向下pin，label显示价格。

## 19. v2 通用约束

- 所有新计算模块容忍panel部分数据；所有日期参数先str()再pd.to_datetime（v1的教训）
- 所有宽表信号计算注意float32；涨跌停阈值按代码前缀分板别（60/00主板0.10、30/68创业科创0.20、
  8/4北交0.30），封装成公用函数放各自模块内（不共享，避免跨文件依赖）
- 缓存目录 data/screener、data/review、data/portfolio_results、data/aux、data/extras 由模块自行mkdir
- 前端新页面遵循v1既有风格（卡片/表格/loading/toast），可参考已有页面js写法

---

# v3 扩展契约（信号/择时/新因子/指标tips）

## 20. WorldQuant 101 Alphas 精选（qsys/factors/wq_alphas.py）

实现 Kakushadze (2015)《101 Formulaic Alphas》中10个仅需日频量价数据的经典因子，
文件内自带算子工具（不新建公共模块）：cs_rank(截面rank,pct=True)、delay、delta、
ts_corr(rolling相关)、ts_rank、ts_max/ts_min、ts_argmax、stddev、signedpower、log等，
全部作用于宽表；vwap = amount/volume（元）。

必须实现（factor name → 公式）：
- wq_alpha001: rank(ts_argmax(signedpower(returns<0?stddev(returns,20):close, 2), 5)) - 0.5
- wq_alpha002: -1 * ts_corr(rank(delta(log(volume),2)), rank((close-open)/open), 6)
- wq_alpha003: -1 * ts_corr(rank(open), rank(volume), 10)
- wq_alpha006: -1 * ts_corr(open, volume, 10)
- wq_alpha012: sign(delta(volume,1)) * (-1 * delta(close,1))   （用复权价）
- wq_alpha026: -1 * ts_max(ts_corr(ts_rank(volume,5), ts_rank(high,5), 5), 3)
- wq_alpha041: sqrt(high*low) - vwap
- wq_alpha053: -1 * delta(((close-low)-(high-close))/(close-low), 9)
- wq_alpha054: -1 * (low-close)*open^5 / ((low-high)*close^5)
- wq_alpha101: (close-open) / (high-low+0.001)
细节：价格用复权口径(price*factor)保证跨除权正确（vwap/比值类因子复权因子自动抵消的可用原始价，
文件内注释说明口径选择）；log(volume)对0保护；除法分母加保护；category="worldquant"；
description 中文一句话说明该alpha捕捉什么（如 alpha101"日内动量：收盘相对开盘的强弱"）。

## 21. 最新论文因子（qsys/factors/paper_recent.py）

先用 WebSearch 检索 2023-2026 年 A股/横截面 选股因子研究（学术论文+国内券商金工），
筛选**仅需日频OHLCV+股本**可实现的因子实现6-8个。候选池（搜索无果时的保底清单，同样有效）：
- overnight_reversal 隔夜收益反转（Lou 2019拆解：隔夜=open/close_prev-1，20日累计取负）
- max_lottery 彩票效应MAX（Bali et al：近20日最大单日收益，取负）
- trend_ma_composite 趋势因子（Han-Zhou-Zhu：多周期MA(3,5,10,20,50,100,200)相对价格的复合）
- amplitude_20 振幅因子（国内金工：20日日均振幅(high-low)/close_prev 取负，高波妖股溢价消失）
- pv_corr_20 量价相关性（20日 close与volume 的rolling相关，负相关看多，取负）
- turnover_chg 换手率变化（需股本：qsys.neutralize.build_shares_table 的缓存宽表，
  turnover=volume/shares；近5日均换手/近60日均换手 取负）
- ivol_20 特质波动率（对全市场等权收益回归的残差20日std，取负；逐日横截面回归可简化为
  个股收益-beta*市场收益，beta用60日rolling cov/var）
- streak_reversal 连涨连跌反转（当前连续同向天数×方向，取负）
每个因子 docstring 注明出处（论文作者年份或研报来源，搜到的写真实来源，保底清单写经典出处）；
category="paper"；换手类因子在shares缓存缺失时返回全NaN并在docstring说明依赖。
验证：实现后至少对其中2个因子跑 run_backtest(start="20240101", save=False) 确认能出IC。

## 22. 个股信号引擎（qsys/signals.py + webapp/routers/signals.py + stock.js修改）

```python
def stock_signal_report(code, lookback=250) -> dict
```
确定性规则集（固定阈值，同数据必同输出），每条规则含 key/名称/方向/权重/当日是否触发/说明：
- macd_cross: MACD金叉+2/死叉-2（DIF上穿/下穿DEA）
- kdj_cross: KDJ低位金叉(K上穿D且J<30)+1.5 / 高位死叉(K下穿D且J>80)-1.5
- bbi_cross: 收盘上穿BBI+1.5 / 下穿-1.5
- breakout: 放量(>1.5×20日均额)突破60日最高收盘+2 / 跌破20日最低收盘-2
- near_support: 现价距强支撑(strength>=3)2%内+1 / near_resistance: 距强压力2%内-1
- rsi_extreme: RSI14<30 +1 / >80 -1
- flow_5d: 5日资金流(mfv)为正+0.5 / 为负-0.5
verdict：score=Σ触发权重 → >=3"强买入信号" / >=1.5"偏多" / <=-3"强卖出信号" / <=-1.5"偏空" / 其余"中性观望"
建议价位：entry=最新收盘；stop=max(最近支撑×0.99, entry-2×ATR14)；target=最近压力(无则entry+3×ATR)；
rr_ratio=(target-entry)/(entry-stop)（分母<=0时null）
历史信号（图表标注用）：逐日回放规则得score序列，|score|>=3 的日期生成
history_markers:[{date,side:"buy"|"sell",score,price(当日close)}]
返回：{"code","name","as_of","score","verdict","rules":[{key,name,direction,weight,triggered,desc}],
"advice":{entry,stop,target,rr_ratio},"history_markers":[...],
"disclaimer":"规则化技术信号仅供研究参考，不构成投资建议"}
路由：GET /api/signals/{code}?lookback=250（webapp/routers/signals.py，clean_json+try/except模式）

## 23. 个股择时回测（qsys/timing.py + 同routers/signals.py + stock.js修改）

```python
def run_timing_backtest(code, strategy="macd", params=None, start=None, end=None,
                        cost_bps=15.0, slippage_bps=10.0) -> dict
def list_strategies() -> list[dict]   # [{key,name,desc,params_schema:[{key,label,default}]}]
```
策略（全部长仓/满仓/信号次日开盘成交/T+1/双边成本滑点）：
- macd 金叉买死叉卖；kdj 低位金叉买高位死叉卖；bbi 上穿买下穿卖
- dual_ma 双均线（params fast=5,slow=20）
- boll 布林（收盘下穿下轨买，上穿上轨卖）
- signal_score 综合信号分（§22引擎，params buy_th=3,sell_th=-3）
- factor 因子择时（params factor_name,buy_pct=0.8,sell_pct=0.2：该股因子值相对自身
  近250日rolling分位，>=buy_pct买入，<=sell_pct卖出；factor取已注册因子在该股的列）
返回：{"code","name","strategy","strategy_name","params","dates","equity":[...],
"buyhold":[...],"trades":[{entry_date,entry_price,exit_date,exit_price,ret,hold_days}...未平仓的exit为null],
"stats":{"ann_ret","sharpe","max_dd","win_rate","profit_factor","n_trades","avg_hold_days",
"exposure"(持仓时间占比),"bh_ann_ret"(买入持有对照)},"position":"holding"|"empty"}
路由（并入 webapp/routers/signals.py）：GET /api/timing/strategies、POST /api/timing/backtest
（body=函数参数）。日期先str()再to_datetime。

stock.js 修改（本期该文件归本模块独占）：
1. 右侧栏顶部加"今日信号"卡片：verdict大字badge(买入类红/卖出类绿/中性灰)+score+
   触发规则列表(方向着色)+建议价位(entry/stop/target/盈亏比)+免责小字
2. 主图叠加信号B/S标记开关（默认开）：history_markers 用 arrow symbol
   （买红色向上箭头在low下方、卖绿色向下箭头在high上方），与交易日志的pin区分
3. 图下方新增"个股择时回测"区块：策略下拉(GET /api/timing/strategies动态渲染参数输入)+
   区间+成本+「运行」→ 净值vs买入持有双线图、stats卡片行（用§24的tips）、交易明细表
   （entry/exit/收益率红绿/持有天数）

### 23.1 择时稳健性验证

`POST /api/timing/validate` 对应 `qsys.timing_validation.validate_timing`。参数沿用择时回测，
策略默认 dual_ma，支持七种本地技术策略，另接收 train_days=504、test_days=126、
holdout_days=252、evaluate_holdout=false、expected_snapshot=null。

- 交易日按本地日线计。保留开始日前预热。每个训练截止日重算一次历史信号，与开发期对应前缀比对。
  该抽查能发现一部分前视偏差，无法验证数据提供方的历史版本。成交与普通择时共用次日开盘逻辑，
  无成交时顺延，反向信号可取消。期末未平仓按收盘估值，不虚扣卖出成本。
- 每折按训练期净累计收益减最大回撤选择参数，同分优先基准。候选只含基准和单参数上下扰动，
  双参数热力图仅供诊断。测试段仓位连续，末段可短于 test_days。各折收益可按时间复合。
- baseline、stressed、walk_forward 分别为固定参数、固定参数双倍成本、滚动选参结果。
  区间内的买入持有按首日开盘至末日收盘计算，跨折按前收接续。返回 folds、sensitivity、
  surface、warnings，以及综合信号分的 ablation。每条规则的收益贡献为基准减去删除后的收益，
  回撤改善为删除后的回撤幅度减去基准回撤幅度。
- 末段默认只用日历划界，holdout 为 null。selected_params 在此前的最后一个训练窗口确定。
  网页显式复核时固定截止日期，以 expected_snapshot 校验开发期行情和留出日历后才评估。
  本功能不限制重复查看，复核后再调参会破坏独立性。

## 24. 指标tips解读（style.css追加 + factor.js/portfolio.js修改，本模块独占这三个文件）

- style.css 末尾追加 `.q-tip` 组件：行内小"?"圆圈图标，hover 显示 data-tip 内容的
  CSS tooltip（::after absolute定位深色气泡，max-width 260px，z-index高）
- 统一文案（各页面复用同一份，定义为各js文件内的 TIP 常量对象）：
  ic_mean:"因子值与次日收益的秩相关均值。|IC|>0.02可用，>0.04优秀，符号代表方向"
  ic_ir:"IC均值/IC标准差，预测稳定性。>0.3稳定，>0.5优秀"
  nw_t:"Newey-West调整t值，|t|>2统计显著（排除自相关虚增）"
  sharpe:"夏普比率=年化收益/年化波动。>1良好，>2优秀"
  max_dd:"最大回撤：净值从峰值的最大跌幅，衡量最坏情况"
  calmar:"卡玛比率=年化收益/最大回撤，>1良好"
  win_rate:"胜率：盈利交易占比。需结合盈亏比看"
  profit_factor:"盈亏比=总盈利/总亏损。>1.5良好"
  turnover:"换手率：持仓变动比例，越高成本侵蚀越大"
  excess:"相对基准的年化超额收益"
  ann_ret:"年化收益率（复利）" ann_vol:"年化波动率" exposure:"持仓时间占比"
- factor.js：9张统计卡片全部加tips；因子列表选中时在表单上方显示该因子的
  description+category徽标（"因子功能"一目了然）；IC衰减图旁加一句解读文案
- portfolio.js：stats卡片全部加tips
（§23 stock.js 的择时stats卡片由信号模块agent用相同的.q-tip类实现，文案拷贝同一份TIP）

## 25. v3 通用约束

- 全量Panel可能正在重建（~9000只），读panel失败等60秒重试一次再报错
- 新因子文件禁止 import qsys.indicators（宽表自行实现）；禁止未来函数；除零/NaN防护
- stock.js 由§22/23模块独占修改；factor.js/portfolio.js/style.css 由§24模块独占修改

---

# v4 扩展契约（基本面/真实基准/合成/事件驱动/自动化/归因/测试/broker）

## 26. 已由主会话实现（agent直接用，勿改）

- `qsys/universe.py`：`tradeable_mask(panel=None, exclude_st=True, min_list_days=120, require_volume=True) -> DataFrame(date x code, bool)`；`risk_codes(codes=None) -> set`
- `qsys/index_data.py`：`list_available() -> [{code,name}]`；`load_index_kline(code, limit=None)`；`benchmark_returns(benchmark="equal"或指数代码, panel=None) -> (ret_series, label)`（指数缺失自动回退等权）；`COMMON_BENCHMARKS` = 000300.SH/000905.SH/000852.SH/000001.SH/399006.SZ/899050.BJ
- index.html 由主会话加 composite(多因子合成) tab 与 script 标签

## 27. 数据扩展脚本（scripts/pull_index_data.py, pull_dividend.py, pull_minutes.py + qsys/quality.py + webapp/routers/quality.py + qsys/factors/builtin_dividend.py）

全部参考 pull_industry_data.py 风格（复用ad_common、串行、日志到data/logs/）：
- pull_index_data.py：直接用 §26 六大指数代码，query_kline 日线 2013至今 → data/index/{code}.parquet（结构同个股K线，含close）；另拉 get_index_constituent(['000300.SH','000905.SH']) 存 data/index/constituents.parquet（列名自适应，参考pull_industry的做法）
- pull_dividend.py：全A股 get_dividend → data/extras/dividend.parquet（长表原样列名，打印首个返回columns，dict返回则加code列展开）
- pull_minutes.py：--code 600519.SH --days 30 --period 5m 按需拉分钟线 → data/minutes/{code}_{period}.parquet（覆盖写）
- qsys/quality.py：data_quality_report(force=False) -> dict 巡检：panel最新日期、逐股缺日率（对比全市场交易日，输出最差10只列表）、复权因子日跳变大于50%的异常清单、最新日零成交占比、财务文件覆盖率；结果缓存 data/quality_report.json
- routers/quality.py：GET /api/quality/report?force=false（clean_json+try/except模式）
- builtin_dividend.py：股息率因子 div_yield_12m（近12月每股分红合计/现价，用 data/extras/dividend.parquet 按登记日/除权日生效，列名启发式适配；数据缺失返回全NaN并在docstring说明）category="fundamental"

## 28. 基本面因子（qsys/fundamental.py + qsys/factors/builtin_fundamental.py）

fundamental.py —— PIT日频宽表构建器（防未来函数的关键）：
```python
def build_fund_panel(force=False) -> dict   # 缓存 data/fund_panel/{field}.parquet + meta.json
def get_fund(field) -> DataFrame            # 懒加载缓存，date x code, float32
```
财报增量保留同一报告期的不同公告。按实际公告日重放各版本，旧报告期修订可更新最新 TTM
和同比的分量，不能覆盖当时的历史结果。缺分量时保持缺失。基本面和股本缓存校验 pit-v2
与各财报目录 .updated 时间戳。无法还原原始数据中已覆盖的版本。
逐股读三大报表，筛 STATEMENT_TYPE==1 的合并报表，按公告日和报告期排序。
ACTUAL_ANN_DATE 优先，缺失用 ANN_DATE。按交易日向前填充。
TTM = 当期累计 + 上年年报 - 上年同期累计，Q4 直接取年报值。
net_profit_ttm(NET_PRO_EXCL_MIN_INT_INC), revenue_ttm(TOT_OPERA_REV缺失用OPERA_REV), ocf_ttm(NET_CASH_FLOWS_OPERA_ACT), equity(TOT_SHARE_EQUITY_EXCL_MIN_INT), assets(TOTAL_ASSETS), liab(TOTAL_LIAB), cost_ttm(LESS_OPERA_COST的TTM), net_profit_yoy(利润TTM同比), revenue_yoy(营收TTM同比)
市值：mktcap = panel.close × shares（shares用 qsys.neutralize.build_shares_table 缓存）

builtin_fundamental.py —— @factor注册12个，category="fundamental"：
ep_ttm(利润TTM/市值), bp(净资产/市值), sp_ttm(营收TTM/市值), ocfp_ttm(现金流TTM/市值), roe_ttm(利润TTM/净资产), roa_ttm(利润TTM/总资产), gross_margin_ttm((营收-成本)TTM/营收TTM), debt_ratio_neg(负债/资产取负), profit_yoy, revenue_yoy, profit_accel(利润同比的4季度变化), size_neg(-ln市值)
验证：build后对 ep_ttm/roe_ttm 跑 run_backtest(start="20220101", save=False) 打印IC；PIT自检：抽1只股票打印其某字段的变化日期，确认==公告日而非报告期末。

## 29. 回测引擎升级（EDIT qsys/backtest.py, qsys/portfolio.py, webapp/routers/portfolio.py —— 本模块独占这三个文件）

backtest.py：run_backtest 加参数 universe_filter=True（默认True，用 qsys.universe.tradeable_mask 把 F 中不可交易股置NaN；params记录该参数）。其余字段/逻辑不变。
portfolio.py：run_portfolio_backtest 加参数：
- universe_filter=True 同上（排名前剔除）
- benchmark="equal"：用 qsys.index_data.benchmark_returns，结果加 benchmark_label 字段
- max_participation=0.1：成交量约束——单票买入金额上限=次日成交额×参与率，实际买入取min(目标额,上限)，不足留现金；卖出同理受限，卖不完次日继续卖（挂起队列）；stats 加 avg_fill_ratio(平均成交达成率) 和 cash_drag(平均现金占比)
routers/portfolio.py：body透传全部新参数（universe_filter/benchmark/max_participation）。
验证：TestClient 分别跑 max_participation=1.0 和 0.05（因子用 amihud_20，start=20250101, top_n=20），打印两组 ann_ret/avg_fill_ratio 证明约束生效且有差异。

## 30. 多因子合成（qsys/composite.py + webapp/routers/composite.py + webapp/static/js/composite.js）

composite.py：
```python
def factor_corr_matrix(names, start=None, end=None) -> dict
    # 各因子截面rank后，逐对取共同有效样本的时序平均截面相关 → {"names":[...],"matrix":[[...]]}
def build_composite(name, components, weighting="equal", orthogonalize=False, save=True) -> dict
    # weighting: equal|ic|icir（ic/icir用近120日滚动IC均值定权，IC为负的因子自动取反，记录flips)
    # orthogonalize=True: 截面zscore后按components顺序施密特正交（逐日回归取残差）
    # 合成结果注册为因子 comp_{name}（category="composite"），配置存 data/composites/{name}.json
def load_composites()   # 扫描data/composites/*.json重新注册（容错）；routers/composite.py import时调用
def list_composites() / def delete_composite(name)
```
routers/composite.py：GET /api/composite/corr?names=a,b,c、POST /api/composite/build（body={name,components,weighting,orthogonalize}）、GET /api/composite/list、DELETE /api/composite/{name}。构建后用现有 POST /api/backtest {"factor":"comp_xxx"} 即可回测。
composite.js：Q.pages.composite={title:"多因子合成",mount}——因子多选器（按category分组checkbox，调GET /api/factors）、「计算相关性」→矩阵热力表格（|r|>0.7高亮警示）、合成表单（名称/加权方式select/正交checkbox）、「构建」→成功后展示已注册因子名并给出跳转因子实验室回测的链接按钮（#/factor）、已有合成因子列表+删除。参照其他页面范式（Q契约/loading/toast）。

## 31. 事件驱动回测（qsys/event_bt.py + EDIT qsys/timing.py —— timing.py本模块独占）

event_bt.py 单标的轻量事件驱动框架：
```python
class Strategy:
    params = {}
    def on_bar(self, ctx, bar): ...   # t日收盘后调用，bar含date/open/high/low/close/volume/amount
class Context:
    # ctx.position(0或1), ctx.buy(), ctx.sell(), ctx.entry_price, ctx.days_held,
    # ctx.set_stop(price), ctx.set_trailing_stop(pct), ctx.set_take_profit(price),
    # ctx.history(n) -> 截至当日的近n行df切片（严禁未来数据）
def run_event_backtest(code, strategy_key, params=None, start=None, end=None, cost_bps=15.0, slippage_bps=10.0) -> dict   # 返回结构与§23 timing一致
```
执行：buy/sell 于 t+1 开盘成交（涨跌停/停牌规则同§23）；stop/trailing/take_profit 在持仓期每日盘中检查，触发按触发价成交（跳空劣于触发价则按开盘价，保守）。内置两个策略：
- event_trailing 突破跟踪止损：突破lookback日最高收盘买入，移动止损trail_pct，params_schema={"lookback":60,"trail_pct":0.08}
- event_atr_stop ATR止损动量：站上MA20且创20日新高买入，止损=入场-2×ATR14，止盈=入场+4×ATR14，params_schema={"ma":20,"atr_n":14,"stop_mult":2,"profit_mult":4}
timing.py 修改（最小侵入）：list_strategies() 加这两项；run_timing_backtest 对这两个key转调 run_event_backtest。前端零改动（策略下拉动态渲染）。
验证：TestClient POST /api/timing/backtest 两个新策略各跑一次（600519.SH, start=20220101），打印n_trades/ann_ret/max_dd，确认止损单在trades明细中体现（有亏损被截断在~8%/2ATR附近）。

## 32. 自动化调度+推送（scripts/daily_pipeline.py + qsys/notify.py + webapp/routers/pipeline.py + scripts/setup_schedule.ps1 + EDIT webapp/static/js/datamgmt.js —— datamgmt.js本模块独占）

- daily_pipeline.py：串行执行 ①update_daily.py子进程（继承环境变量）②data.build_panel(force=True) ③screener.scan(force=True) ④review.market_review(force=True) ⑤quality.data_quality_report(force=True) ⑥notify.send(摘要：情绪分/涨停数/各信号命中数/质量异常数)。每步try/except记录并继续；日志data/logs/pipeline.log；结束写data/pipeline_status.json {"last_run","ok","steps":[{name,ok,msg,seconds}]}
- notify.py：读data/notify_config.json（不存在=禁用静默）；send(title,text)依次尝试dingtalk_webhook/wecom_webhook/feishu_webhook（markdown格式，urllib.request实现不新增依赖）和smtp配置；生成data/notify_config.example.json模板（空值，不含真实密钥）
- routers/pipeline.py：GET /api/pipeline/status（读status json+检测pipeline进程是否在跑）、POST /api/pipeline/run（Popen启动daily_pipeline.py，重入保护，AD_*缺失时返回started:false说明）
- setup_schedule.ps1：schtasks /Create 注册周一至五17:00跑daily_pipeline.py（任务名QuantDailyPipeline，注释说明需先把AD_*设为用户级环境变量：setx命令示例）；-Remove参数卸载；脚本开头注释使用说明，只生成命令并执行注册（用户手动运行此脚本时才注册）
- datamgmt.js 修改：新增"自动化流水线"卡片：GET /api/pipeline/status 展示上次运行时间+各步骤✓/✗+耗时；「立即运行」按钮（POST run后轮询status）；计划任务安装提示（powershell命令一行）；新增"数据质量"卡片：GET /api/quality/report 展示巡检结果（异常项红色）

## 33. 收益归因+walk-forward（qsys/attribution.py + webapp/routers/attribution.py + EDIT webapp/static/js/portfolio.js —— portfolio.js本模块独占）

attribution.py：
```python
def attribute_portfolio(result_id) -> dict
    # 读data/portfolio_results/{id}.json 的dates+nav→组合日收益r_p；
    # 解释变量：MKT=等权市场收益、SMB=size小减大多空(用-ln市值分5组Q1-Q5等权差，
    # 市值=close×shares)、MOM=mom_20分组多空；OLS: r_p ~ α+β1MKT+β2SMB+β3MOM
    # → {"alpha_ann","beta_mkt","beta_smb","beta_mom","r2","resid_sharpe",
    #    "industry_corr_top5":[{industry_name,corr}]}（对31个申万行业等权收益算相关取top5）
def walk_forward(factor_name, n_splits=4, **kw) -> dict
    # 时间等分n段：每段i>=2用第i-1段做IS、第i段做OOS各跑run_backtest(save=False)
    # → {"splits":[{"period","ic_is","ic_oos","ls_sharpe_is","ls_sharpe_oos"}],
    #    "oos_is_ratio": mean(|ic_oos|)/mean(|ic_is|)}
```
routers/attribution.py：GET /api/attribution/{result_id}、POST /api/walkforward。
portfolio.js 修改：结果区加「收益归因」按钮→归因卡片行（α年化/三个β/R²，各带q-tip解释：α=剔除市场和风格暴露后的真实超额）+行业相关top5小表。walk-forward不做UI（返回中说明API用法即可）。

## 34. 模拟盘/实盘对接（qsys/broker/包 + webapp/routers/broker.py）

- qsys/broker/__init__.py、paper.py、qmt_adapter.py
- paper.py：
```python
def generate_orders(factor_name, top_n=20, capital=1000000.0, universe_filter=True) -> list
    # 最新因子截面top_n目标持仓 vs data/broker/paper_positions.json 当前持仓
    # → [{code,name,side,shares(100整数倍),ref_price(最新收盘),amount}]
def execute_paper(orders) -> dict    # 按ref_price成交更新positions，并逐笔写入
    # qsys.journal.add_trade(note="paper")——交易日志页直接可见
def export_orders_csv(orders) -> str # data/broker/orders_{date}.csv（GBK编码方便Excel）
def get_positions() -> dict
```
- qmt_adapter.py：xtquant封装骨架（connect/order_stock/query_positions），顶部醒目注释**未经实测（本机无QMT环境）**+安装配置文档；import xtquant失败时函数抛RuntimeError提示安装
- routers/broker.py：POST /api/broker/orders/generate、POST /api/broker/orders/execute-paper、GET /api/broker/positions。无独立前端页。

## 35. 测试套件（tests/目录）

先安装 pytest 和 httpx。测试不依赖网络，不写入真实 data/ 目录。
- test_timing_validation.py、test_backtest_boundaries.py、test_fundamental_pit.py 覆盖时序验证、交易成本、停复牌和披露版本。
- tests/conftest.py：合成小panel fixture（构造10股×300日随机游走OHLCV的mock Panel对象，monkeypatch qsys.data.get_panel）
- test_indicators.py：ma/bbi/macd/kdj/rsi/boll手工小样本对拍；detect_gaps/support_resistance边界（空/3行/h==l）
- test_jsonutil.py：clean_json全类型
- test_journal.py：FIFO配对/部分成交/校验错误（monkeypatch存储路径到tmp_path）
- test_universe.py：tradeable_mask三开关逻辑（用conftest的mock panel+monkeypatch list_codes）
- test_factor_registry.py：load_all_factors数量>=34、meta结构、compute返回类型校验
- test_data.py：load_kline真实文件qfq口径（最后一日qfq==原始close）、limit参数
运行 pytest -q 全绿；EDIT README.md 加"开发与测试"一节（本模块独占README）。

## 36. v4 通用约束

- 独占编辑权：§29→backtest.py/portfolio.py/routers/portfolio.py；§31→timing.py；§32→datamgmt.js；§33→portfolio.js；§35→README.md；其余均为新文件
- 拉数脚本只写不跑（主会话统一串行执行）；验证用TestClient不重启8088
- 日期先str()再pd.to_datetime；float32；除零NaN防护；panel读取失败等60s重试一次

---

# v5 扩展契约（机构级复盘重构 + 龙头战法）

## 37. 机构级复盘重构（重写 qsys/review.py + webapp/static/js/review.js —— 本模块独占这两个文件；routers/review.py 不改）

对标机构交易员每日复盘框架，market_review(date=None, force=False) **函数签名与缓存模式保持不变**
（daily_pipeline依赖此签名），返回结构全面升级为：

```json
{"as_of": "...",
 "sentiment": {  // 保留v2全部字段（score/limit_up/limit_down/streak_dist/broken_rate/
                 // adv/dec/adv_dec_ratio/total_amount/amount_pctile），新增：
   "cycle_stage": "启动期|发酵期|高潮期|退潮期|冰点期",
   "cycle_evidence": ["高度5板且涨停数处近20日高位", ...],   // 规则判定依据，2-4条
   "limit_premium": 0.021,        // 涨停溢价：昨日涨停股今日平均收益（打板赚钱效应核心指标）
   "promote_rate_1to2": 0.35,     // 晋级率：昨日首板今日继续涨停占比
   "promote_rate_2plus": 0.5,     // 昨日2板及以上今日晋级占比
   "max_streak": 6                // 当日最高连板
 },
 "sentiment_series": {"dates":[...20日], "scores":[...], "limit_premium":[...], "limit_counts":[...]},
 "main_lines": [   // 主线板块 top5：按板块内近1日涨停家数+板块5日涨幅+资金流综合排序
   {"industry_code","industry_name","limit_up_today":N,"limit_up_5d":N,"ret_5d":..,
    "flow_ratio":..,"days_as_leader":N,   // 作为涨停数最多板块的连续天数
    "leader_stock":{"code","name","streak"}}],   // 该板块当前最高连板股
 "ladder": [...],   // 保留：涨停梯队（含industry_name字段——新增所属行业）
 "lhb_insight": {   // 龙虎榜透视（qsys.extras.lhb_by_date；无数据时null）
   "net_buy_top":[{"code","name","net_buy","reason"}...10条],   // 按席位买卖金额汇总净买入
   "institution_active":[{"code","name","inst_buy_seats","inst_sell_seats"}...],  // TRADER_NAME含"机构专用"
   "as_of_note":"龙虎榜为T日盘后披露"},
 "margin_trend": {"dates":[...20日],"balance":[...],"chg_1d":..},  // 两融余额（data/extras/margin_summary.parquet 沪深合计SUM_MARGIN_TRADE_BALANCE）
 "style_compass": { // 风格罗盘：市值三分组（close×shares，shares用neutralize缓存）等权收益
   "size":{"large":{"ret_1d":..,"ret_5d":..},"mid":{...},"small":{...}},
   "industry_top":[{"industry_name","ret_1d"}...3],"industry_bottom":[...3]},
 "watch_tomorrow": [  // 明日关注（自动生成≤15条）：主线板块最高连板+主线板块今日首板+
                      // 主线板块中今日放量突破（复用screener缓存的vol_breakout∩主线成员）
   {"code","name","industry_name","reason":"主线龙头/首板卡位/放量突破","streak":N,"close":..}],
 "notes": [...]  // 保留近似口径说明
}
```
情绪周期规则判定（写在代码注释里，输出evidence）：
高潮期=最高连板>=5且涨停数处近20日80%分位以上且溢价>0.01；退潮期=溢价<0或(炸板率>0.4且涨停数5日下降)；
冰点期=涨停数处近20日20%分位以下且溢价<0；启动期=溢价由负转正且涨停数回升且高度<=3；其余=发酵期。
优先级：冰点>退潮>高潮>启动>发酵。

review.js 全面重排（机构复盘动线，自上而下）：
① 顶栏：日期+情绪周期阶段大badge（各阶段配色：冰点蓝/启动青/发酵黄/高潮红/退潮紫）+evidence小字
② 赚钱效应四联卡：涨停溢价(大数字带色)/1进2晋级率/2板+晋级率/最高连板
③ 大盘温度：情绪分温度计+20日情绪分与涨停溢价双轴折线
④ 主线板块卡片行：每条显示板块名/今日涨停数/5日涨幅/持续天数badge/龙头股(点击跳个股)
⑤ 涨停梯队（保留，加行业列）+右侧龙虎榜透视两个小表（净买/机构动向；无数据显示提示）
⑥ 风格罗盘（大中小盘1日/5日收益六格）+两融余额20日小折线
⑦ 明日关注表：reason用不同色badge，行点击跳个股，右上角"复制代码列表"按钮
所有近似指标保留≈角标。空数据/接口错误逐区块降级不整页崩。

## 38. 龙头战法（qsys/leader.py + webapp/routers/leader.py + webapp/static/js/leader.js）

**核心思想**：龙头行业=近期涨停聚集+资金流入+相对强度领先的行业；行业龙头=行业内先涨、
涨幅领先、量能占比大、涨停次数多的个股。"大概率上涨"不做承诺，由历史月度回测的胜率实证回答。

qsys/leader.py：
```python
def industry_metrics_history(window=20) -> dict of DataFrame
    # 一次性算出全部时序矩阵（date × industry）：limit_up_count_5d(板块内近5日涨停家数),
    # ret_20d, rel_20d(相对全市场), flow_ratio(同sector定义), member_newhigh_ratio
    # (成员创60日新高占比)。行业mapping用 sector.load_industry_mapping()（None时board fallback）。
    # 涨停判定按板别阈值（复用各模块相同实现口径）。内存缓存。
def industry_leader_score(date=None) -> list
    # 某日行业龙头得分：0.3*z(limit_up_count_5d)+0.25*z(rel_20d)+0.2*z(flow_ratio)
    # +0.15*z(newhigh_ratio)+0.1*z(ret_5d)，clip±3 → 排序
    # [{"industry_code","industry_name","score","rank",各组件值,"n_members"}]
def stock_leader_score(industry_code, date=None, top=10) -> list
    # 行业内个股龙头分：0.3*行业内ret_20d分位+0.25*近10日涨停次数(cap3,/3归一)
    # +0.2*成交额5日行业占比分位+0.15*是否创60日新高+0.1*行业内超额ret_20d分位
    # → [{"code","name","score",组件明细,"streak"(当前连板),"close","ret_20d"}]
def leader_candidates(date=None, top_ind=3, top_stock=3) -> dict
    # 快照：top_ind个龙头行业各取top_stock只龙头股
    # {"as_of","industries":[{行业信息+leaders:[个股列表]}],
    #  "flat":[{code,name,industry_name,ind_rank,stock_rank,score,reason_tags:["行业第1","20日涨幅行业前5%","近10日3次涨停","创60日新高"中命中的]}]}
def run_leader_backtest(start=None, end=None, top_ind=3, top_stock=3,
                        cost_bps=30.0, benchmark="equal") -> dict
    # 月度调仓：每月首个交易日，用截至上月末数据算 leader_candidates → 等权买入
    # （月首开盘价成交；开盘涨停跳过顺延该行业下一名；停牌同理）→ 持有至当月最后交易日收盘
    # → 月收益。基准用 index_data.benchmark_returns 聚合成月度。
    # 返回：{"params","months":[{"month":"2024-01","stocks":[{code,name,industry_name,ret}],
    #   "ret":..,"bench_ret":..,"excess":..,"win":bool,"excess_win":bool}],
    #  "stats":{"n_months","win_rate"(月收益>0占比),"excess_win_rate","avg_month_ret",
    #   "avg_excess","ann_ret","ann_excess","max_dd"(月度净值口径),"best_month","worst_month"},
    #  "nav":{"months":[...],"strategy":[...],"benchmark":[...]},
    #  "yearly":[{"year","win_rate","avg_month_ret","excess"}]}
    # 全历史2013至今约160个月，industry_metrics_history一次算好后逐月查询，目标总耗时<60s
```
routers/leader.py：GET /api/leader/today?top_ind=3&top_stock=3（leader_candidates，10分钟缓存）、
GET /api/leader/industry/{code}/stocks?date=（stock_leader_score）、
POST /api/leader/backtest（run_leader_backtest，threading.Lock防并发，结果存
data/leader_results/{id}.json，另实现 GET /api/leader/results 列表 + GET /api/leader/results/{id}）。

leader.js（Q.pages.leader={title:"龙头掘金",mount}，index.html已由主会话加tab）双区布局：
① "今日龙头"区：龙头行业排行卡片（得分/组件雷达用简单柱状/成员数），点击展开该行业龙头股表
   （得分明细列+reason_tags badge+点击跳个股）；顶部"战法候选"汇总表（flat列表，
   reason_tags彩色badge），注明"候选=历史规律筛选，胜率见下方回测，不构成建议"
② "战法回测"区：参数表单(top_ind/top_stock/起止/成本)+「运行回测」（可能30-60s，loading提示）→
   统计卡：月胜率/超额月胜率/平均月收益/年化/年化超额/最大回撤（全带q-tip）→
   月度收益柱状图（正红负绿，叠加基准折线）→ 累计净值vs基准 →
   分年度表 → 月度明细可展开表（每月选股与各自收益）；历史结果下拉。

## 39. v5 通用约束

- v4的9个agent正在并行修改 backtest/portfolio/timing/datamgmt/portfolio.js 等文件，
  v5两模块**绝不触碰这些文件**；只写§37/38各自列出的文件
- market_review 签名/缓存路径不变；routers/review.py 不改（透传已足够）
- 涨停/板别阈值、mfv资金流等口径与既有模块一致（主板10创业科创20北交30，触发线9.8/19.8/29）
- 数据可能缺失的依赖（lhb/margin/industry/shares）全部优雅降级为null并在前端显示占位
- 日期先str()再to_datetime；解释器与TestClient验证约定同前

---

# v6 扩展契约（混合数据层：本地大数据 + API实时小查询 + 银河官方分析框架）

## 40. 设计原则（修订§0的一条禁令）

- 大规模计算（全市场回测/panel/扫描）一律走本地 parquet（不变）
- **小查询**（单票K线补最新、单票基本面90指标、单票技术56指标）走 AmazingData API 实时获取
- API调用安全模型（实测教训）：tgw非线程安全+同账号并发登录互踢 →
  ①服务进程**永不**直接 ad.login；所有API查询封装成**子进程**执行（scripts/live_query.py），
  子进程用完即退；②服务端用全局 threading.Lock 串行化所有子进程调用（同时最多1个）；
  ③检测到 pull/update/pipeline 脚本在运行时拒绝实时查询（返回degraded提示），防互踢
- §0 修订例外：`AmazingData.factor_analysis` 子包是**纯本地计算**（吃DataFrame不联网不登录），
  qsys 内允许 import（延迟import+容错）；AmazingData 其余部分仍禁止在服务进程内使用

## 41. 实时查询网关（qsys/live.py + scripts/live_query.py + webapp/routers/live.py）

scripts/live_query.py —— 自包含CLI（自己 ad.login，环境变量AD_*），**stdout只输出一行JSON**
（日志/SDK噪音全部走stderr或屏蔽），模式：
- `--mode kline --code 600519.SH --days 30`：query_kline 近N日 → {"ok":true,"mode":"kline","code":..,
  "rows":[{date,open,high,low,close,volume,amount}...]}
- `--mode fundamental --code X [--category 估值|盈利能力|...]`：产出90基本面指标。
  实现方式：从环境变量 `AD_FUNDAMENTAL_SKILL_DIR` 指向的相对目录加载 `run_fundamental_analysis.py`，
  优先以模块方式复用其计算函数（sys.path注入后import），拿到结构化结果转JSON：
  {"ok":true,"mode":"fundamental","code":..,"categories":{类别名:[{name,value,date?}...]}}；
  无法模块化复用时降级为subprocess跑原脚本+解析其文本输出（尽力结构化，兜底raw字段）
- `--mode technical --code X [--days 250]`：同法复用
  从环境变量 `AD_TECHNICAL_SKILL_DIR` 指向的相对目录加载 `run_technical_analysis.py` 的56指标
  → {"ok":true,"mode":"technical","code":..,"indicators":{指标名:最新值或{子字段:值}},"as_of":...}
- 失败输出 {"ok":false,"error":"..."}，退出码0（由调用方看ok字段）；--timeout自我保护

qsys/live.py：
```python
def live_available() -> dict   # {"available":bool,"reason":str}
    # env AD_*齐全 且 无 pull_full/update_daily/pull_industry/pull_flow_extras/
    # daily_pipeline/live_query 进程在跑（wmic检测复用server模式）
def run_live(mode, code, **kw) -> dict
    # 全局Lock串行 → subprocess跑live_query.py(完整python路径, cwd=项目根, 继承env,
    # timeout=120s) → 解析stdout最后一行JSON；异常/超时返回{"ok":false,...}
def live_kline_merge(code, days=30) -> dict
    # run_live("kline")成功后：与本地 load_kline 尾部按日期合并去重（内存合并用于响应），
    # 并upsert写回 data/kline/{code}.parquet（threading.Lock内做，防与他处冲突），
    # 返回 {"ok","merged_rows":N,"local_last":"...","live_last":"..."}
带磁盘缓存：fundamental/technical 结果按 (mode,code,交易日) 缓存 data/live_cache/{mode}_{code}_{date}.json，
当日命中直接返回（force=true绕过）；kline不缓存。
```
webapp/routers/live.py：
- GET /api/live/status → live_available() + 最近一次调用信息
- POST /api/live/kline/{code}/refresh body{"days":30} → live_kline_merge（成功后调用方重新拉K线接口即可看到新数据）
- GET /api/live/fundamental/{code}?category=&force=false
- GET /api/live/technical/{code}?force=false
全部：live不可用→200 {"ok":false,"reason":...}（前端友好降级，不用500）；clean_json出口。

## 42. 银河官方因子检验（qsys/official_factor.py + webapp/routers/official.py + EDIT webapp/static/js/factor.js —— factor.js本模块独占）

qsys/official_factor.py（进程内直接用 AmazingData.factor_analysis，延迟import+ImportError时
函数返回{"ok":false,"reason":"AmazingData未安装"}）：
```python
def run_official_report(factor_name, start=None, end=None, quantiles=5) -> dict
    # ①compute_factor拿本地因子宽表 + panel.close_adj收盘宽表（列取共同代码，区间过滤）
    # ②FactorPreProcessing: MAD去极值+ZSCORE标准化+中位数填NaN（跟skill文档示例参数）
    # ③IcAnalysis(spearmanr, ic_decay=20) / StratificationAnalysis(分层) /
    #   RegressionAnalysis(回归法) / FactorCrowdingAnalysis(拥挤度)——各自try/except独立降级
    # ④用框架自带的可视化/报告能力生成HTML（先探索AmazingData.factor_analysis有哪些
    #   report/plot方法——用dir()和源码.pyc旁的接口探测，skill的references或scripts目录
    #   `AD_FACTOR_RENDERER` 指向的相对路径下有示例代码可参考）；
    #   若框架无一键HTML，则把各分析对象的结果DataFrame/Series提出来，自己拼一个
    #   自包含HTML（内嵌ECharts或纯表格）写到 webapp/static/reports/{factor}_{ts}.html
    # 返回 {"ok":true,"factor","report_url":"/static/reports/xxx.html",
    #        "summary":{"ic_mean","ic_ir","crowding_latest"(有则),"regression_t"(有则)}}
def list_reports() -> list  # 扫描reports目录
```
routers/official.py：POST /api/official/report body{factor,start,end}（Lock防并发，可能较慢）、
GET /api/official/reports。
factor.js 修改（最小侵入）：因子选中信息条旁加「官方检验报告」按钮→POST（loading提示可能1-2分钟）
→成功后 window.open(report_url) 并 toast；「历史报告」小下拉（GET reports）。

## 43. 个股页实时数据整合（EDIT webapp/static/js/stock.js —— 本模块独占）

三处改动（全部防御式：/api/live/* 返回ok:false或404时显示占位/隐藏，不影响主功能）：
1. K线工具栏加「⟳更新最新」按钮：POST /api/live/kline/{code}/refresh → 成功toast(合并N行) →
   重新加载当前K线视图；live status不可用时按钮title显示原因并禁用
2. 右侧栏（今日信号卡下方）加「基本面速览」卡片：GET /api/live/fundamental/{code}?category=估值
   加载中显示spinner；渲染核心指标（PE/PB/PS/股息率/ROE等取返回里能识别的前10个，
   name-value两列小表）；「查看全部90项」展开按钮→无category全量请求→按类别折叠渲染；
   卡片头有刷新(force)按钮和数据时间
3. 指标区加「官方技术指标(56项)」折叠面板：GET /api/live/technical/{code}→按7大类分组渲染
   name-value网格；默认收起，点击才请求（懒加载）
注意stock.js已900+行（信号/择时/日志标注都在里面），用Edit精准插入，别破坏现有功能；
新增请求全部带loadSeq守卫防过期响应。

## 44. v6 通用约束

- 本轮独占：§42→factor.js；§43→stock.js；其余新文件。leader相关3文件归v5 agent，勿碰
- live_query.py 子进程会真实登录API：agent验证时**每次只跑一个**、确认无其他拉取进程后再跑
  （当前无拉取任务在运行，可以实测）；验证后清理live_cache测试文件可保留（当日缓存本来就要）
- ARCHITECTURE §0 的"禁止import AmazingData"按§40修订理解
- 其余约定（clean_json/日期str/UTF-8/TestClient不重启8088）同前

---

# v7 契约：王绍涵因子（放量洗盘-穿线-回踩BBI 形态战法）

## 45. 形态定义（所有实现统一用这套参数，常量放模块顶部可调）

基于用户提供的操盘手法总结，五阶段确定性形态（全部用前复权口径的本地日线）：
- **①放量破位洗盘 washout**：日t满足 low_t < min(low[t-25,t-5])（跌破排除近5日后的前20日最低）
  且 volume_t >= 1.5×vma20；且随后15日内 close 收复破位日 close（假破位确认，否则不算）。
  washout_low = 破位日起15日内最低 low。
- **②一阳穿多线 pierce**：washout 后 40 个交易日内，日p满足：昨日 close < max(MA5,10,20,30,60)，
  今日 close > 全部(MA5,10,20,30,60)，阳线 ret>=0.04，volume>=1.5×vma20。形态确立。
- **回本目标价 target = 2×washout_low**（操盘资金回本位=最低点翻倍；第一波通常不回头）。
- **③首次回踩BBI**：pierce 后曾连续>=5日 close>BBI，之后首个 low<=BBI 且 close>=0.97×BBI 的日子
  （砸到BBI但未跌穿站稳）→ 主升浪临界（战法核心买点）。
- **④主升浪**：③之后 close>BBI 且 BBI 5日斜率>0。
- **⑤盘整杀30日线**：④之后从阶段高点回撤触及MA30（low<=MA30）→ 最后一波观察区。
- **失效**：close < washout_low，或 close 连续10日 < MA60。失效后重置等待新①。

## 46. 实现（qsys/wshf.py + qsys/factors/user_wshf.py + EDIT qsys/signals.py、qsys/screener.py、
webapp/routers/signals.py、webapp/static/js/stock.js —— 本模块独占这些编辑）

qsys/wshf.py：
```python
def stock_wshf_report(code, lookback=500) -> dict   # 单股形态阶段报告（个股页卡片用）
    # {"code","name","as_of","stage":0..5(0=无形态),"stage_name","stage_desc",
    #  "events":{"washout_date","washout_low","pierce_date","pierce_price",
    #            "bbi_touch_date","wave_high","invalidated":bool,"invalid_date"},
    #  "target_2x":..,"upside_to_target":..,   # (target/close-1)
    #  "markers":[{date,kind:"washout"|"pierce"|"bbi_touch",price,label:"洗"|"穿"|"踩"}],
    #  "lines":[{price,label:"回本位(2×低点)"|"形态低点",kind:"target"|"floor"}],
    #  "advice_note":"阶段③为该战法定义的主升浪临界买点...","disclaimer":...}
def wshf_wide(panel) -> DataFrame    # 全市场宽表因子值（供factor注册与screener复用）
    # 连续打分：washout确认+1.0×指数衰减(半衰期20日) + pierce+1.5×衰减(10日)
    #  + 近3日内出现③首踩BBI +2.5 + (close>BBI且BBI5日斜率>0)+0.5
    #  + 0.5×clip(target/close-1, 0, 1)（距回本位空间）；无形态=0；失效清零
    # 事件逻辑允许沿时间轴的单层循环（列向量化），全市场目标<60s
```
user_wshf.py：@factor(name="wshf", category="pattern", description="王绍涵因子：放量洗盘→一阳穿多线→回踩BBI主升浪形态打分") 包 wshf_wide。
signals.py 修改：规则集加 "wshf_stage"（今日处于③或③后2日内 +2.5；今日=pierce日 +1.5；
今日触发失效 -2.0；desc写清）；接入现有score/verdict体系，历史回放同样纳入。
screener.py 修改：新增两个信号 wshf_pierce(今日一阳穿多线且有洗盘前置)、
wshf_bbi_touch(今日首次回踩BBI=主升浪临界)，复用 wshf_wide 的事件矩阵，desc中文。
routers/signals.py 修改：加 GET /api/wshf/{code}?lookback=500 → stock_wshf_report。
stock.js 修改：右侧栏"今日信号"卡下方加「王绍涵形态」卡片：阶段badge(0灰/①②青/③金色高亮/
④红/⑤橙/失效紫)+阶段说明+关键事件时间价格表+距回本位%+免责；
主图叠加：markers(洗/穿/踩 三种pin/箭头,与既有标记区分)+两条markLine(回本位金色虚线/形态低点灰色虚线)；
接口失败静默隐藏卡片。带loadSeq守卫。

## 47. 验证要求

- 用户示例（蓝思科技 300433.SZ，2026年3-4月洗盘、4月中穿线、后回踩BBI主升）作为**基准校验**：
  stock_wshf_report("300433.SZ") 必须识别出 2026-03~04 的washout与pierce（日期打印出来人工比对合理）
- wshf 因子注册后跑 run_backtest("wshf", start="20230101", save=False) 打印IC（事件型稀疏因子
  IC可能不高，如实报告）；另跑 screener.scan(force=True) 打印两个新信号今日命中数
- signals报告用300433验证wshf_stage规则出现在rules里；node --check stock.js；py_compile全部

---

# v8 契约：AI战法顾问（大模型指点买卖点位）

## 48. Prompt定义（qsys/ai_advisor.py 顶部常量，逐字使用）

STRATEGY_PROMPT（战法系统提示词）：
```
你是一位深谙A股游资操盘手法的交易顾问，精通"王绍涵战法"——一套基于操盘资金行为的中线形态战法。

【形态五阶段】
① 放量破位洗盘：股价放量（≥1.5倍20日均量）跌破前期支撑（前20-30日低点），但15日内快速收复——这是操盘资金的洗盘动作，不是真破位。破位后的最低点是"形态低点"，全形态的生命线。
② 一阳穿多线：洗盘后40个交易日内，一根放量大阳线（涨幅≥4%）收盘一举站上所有主要均线（MA5/10/20/30/60）——形态确立，主力开始拉升。
③ 第一波（回本波）：穿线后第一波通常不回头，操盘资金在快速回本。回本目标位=形态低点×2（业内操盘资金回本的涨幅就是最低点拉翻倍）。第一波未到回本位前的回调不是买点。
④ 第一次回踩BBI：第一波后的大调整会砸到BBI线（(MA3+MA6+MA12+MA24)/4）。第一次回踩BBI且收盘守住（≥0.97×BBI）是全战法最关键的买点——之后将起最猛烈的主升浪。
⑤ 主升浪与尾声：主升浪后盘整一般杀到30日均线，再开启最后一波，之后形态结束。
【失效条件】收盘跌破形态低点，或连续10日收于MA60下方——形态失效，无条件离场。
【风控铁律】跌破形态低点止损；只做确定性利润，不赌超级大牛股；市场情绪退潮期降低仓位与预期。
```

ADVISOR_INSTRUCTIONS（输出指导提示词）：
```
你将收到当前市场或个股的结构化数据快照（系统已按规则预判了形态阶段，仅供参考，你需独立复核）。严格按王绍涵战法框架分析：

【个股快照时】输出：
1. 阶段判定：当前处于战法哪个阶段（或无形态/已失效），引用数据中的具体日期和价格作依据；若与系统预判不一致，说明理由
2. 买卖点位（给具体数字）：
   - 有买点→入场价位区间+对应战法条目；无买点→明确"观察等待"，写清等什么（如"等回踩BBI至XX元附近且收盘守住"）
   - 止损位：形态低点或BBI，写明价格
   - 目标位：回本位(2×形态低点)及之后空间
3. 风险提示：追高风险/量能不配合/情绪周期不利等，指向数据里的证据

【市场复盘快照时】输出：
1. 情绪周期研判与仓位建议（退潮期只储备①②阶段标的不动手、冰点期等启动、发酵/高潮期正常执行战法）
2. 主线板块与值得进观察池的方向
3. 明日关注清单中哪些符合战法阶段、分别等什么触发条件

通用要求：语言精炼直接，像操盘手复盘笔记；数据不足处明说缺什么，不编造；最后一行固定为：以上为规则化分析，不构成投资建议。
```

## 49. 实现（qsys/ai_advisor.py + webapp/routers/ai.py + EDIT review.js、datamgmt.js —— 本模块独占这两个js；stock.js的按钮由主会话在wshf agent完成后添加，你不要碰stock.js）

qsys/ai_advisor.py：
- 配置 data/ai_config.json {"base_url":"https://api.openai.com/v1","api_key":"","model":"gpt-4o-mini"}；
  get_config(mask=True)（key只回尾4位）、save_config(d)（合并更新）
- build_stock_context(code) -> str：文本化个股快照（调既有模块拼装）：基本信息(名称/收盘/涨跌幅)、
  近60日K线关键统计(高低点/量能对比)、均线与BBI最新值、qsys.signals.stock_signal_report 摘要
  (verdict/score/触发规则/建议价位)、qsys.wshf.stock_wshf_report 全量(阶段/事件/回本位——若模块
  尚不存在则ImportError容错跳过该段并注明)、indicators.support_resistance 支撑压力、未回补缺口、
  live_cache当日基本面(有缓存才用，不现拉)。分节标题+紧凑键值行，总长控制在6000字内
- build_review_context(date=None) -> str：文本化 review.market_review 全量（情绪周期/赚钱效应/
  主线板块/涨停梯队前20/龙虎榜透视/风格罗盘/明日关注全列）
- advise(ctx_type, code=None, date=None) -> dict：组messages=[{"role":"system","content":
  STRATEGY_PROMPT+"\n\n"+ADVISOR_INSTRUCTIONS},{"role":"user","content":context}]，
  urllib POST {base_url}/chat/completions（Authorization Bearer, temperature=0.3, timeout=180s），
  返回 {"ok":true,"text":...,"model","usage":{prompt/completion tokens},"context_chars":N}；
  未配置key→{"ok":false,"reason":"未配置API Key，请到数据管理页填写"}；HTTP错误透出status与body摘要
- test_connection() -> dict：发一条"回复OK两个字"的最小请求验证连通

routers/ai.py：GET /api/ai/config、POST /api/ai/config、POST /api/ai/test、
POST /api/ai/advise body {"type":"stock"|"review","code":,"date":}（threading.Lock串行防并发烧钱）、
GET /api/ai/prompts（返回两段prompt原文供前端查看）。clean_json出口。

review.js 修改（最小侵入）：页头加「AI战法点评」按钮→POST /api/ai/advise {"type":"review"}→
loading("调用大模型分析中，约10-30秒")→响应text渲染在页顶可折叠卡片（white-space:pre-wrap，
带关闭按钮与"查看战法prompt"小链接弹出prompts）；未配置→toast提示并给出跳数据管理页链接。
datamgmt.js 修改（最小侵入）：加「AI模型配置」卡片：base_url/model 文本框、api_key密码框
（GET config显示掩码，留空提交=不修改key）、「保存」、「测试连接」（POST test显示结果）、
说明文字（兼容任何OpenAI格式API：OpenAI/DeepSeek/Moonshot/本地Ollama等，key仅存本地
data/目录不入git）。

验证：py_compile；TestClient：GET config(掩码)、POST config存假key、POST advise在假key下
返回ok:false且reason含HTTP错误（结构正确即可，无真实key不强求成功）、GET prompts；
build_stock_context("000001.SZ")与build_review_context()实际生成并打印前500字；
node --check两个js。
