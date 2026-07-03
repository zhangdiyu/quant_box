# F:\quant 量化系统架构契约（v1）

本文档是系统所有模块的**唯一契约**。所有实现必须严格遵守这里定义的函数签名、
JSON 字段名、文件路径。有分歧时以本文档为准。

## 0. 环境

- Python: `C:\Users\Admin\scoop\apps\python\current\python.exe`（3.13，bash 路径 `/c/Users/Admin/scoop/apps/python/current/python.exe`）
- 已安装：pandas, pyarrow, numpy, scipy, statsmodels, tables, fastapi, uvicorn, AmazingData(仅拉数脚本用)
- 项目根：`F:\quant`，运行 CLI / server 时 cwd 必须是项目根（`qsys`、`webapp` 均为顶层包）
- 所有 .py/.js/.html 文件一律 UTF-8 编码；`# -*- coding: utf-8 -*-` 头
- **禁止**在 qsys/webapp 中 import AmazingData 或做任何网络登录 —— web系统只读本地数据
  （唯一例外：scripts/ 下的拉数脚本；数据更新按钮以子进程方式调 scripts/update_daily.py）
- Web 服务端口：**8088**

## 1. 数据布局（已存在，由 scripts/ 拉取维护）

```
F:\quant\data\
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

data.DATA_ROOT: Path            # F:/quant/data
data.list_codes(kind="all"|"stock"|"etf") -> pd.DataFrame   # columns: code,type,name(可能为空str)
data.load_kline(code, adjust="none"|"qfq"|"hfq", limit=None) -> pd.DataFrame|None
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
前向收益 fwd = panel.returns.shift(-horizon)（horizon>1 时用 close_adj.pct_change(horizon).shift(-horizon)）→
逐日截面：剔除 F 或 fwd 为 NaN 的股票，当日有效股票数 < min_stocks 的日期跳过 →
- RankIC 序列：spearman(F_t, fwd_t)（用 scipy.stats.spearmanr 或 rank 后 corr）
- IC 衰减：horizon ∈ {1,5,10,20} 各算 IC 均值
- 分层：按 F_t 排名分 quantiles 组（Q1=因子值最小，Qn=最大），组内等权次日收益，
  日频复利累计；long_short = Qn - Q1（日收益差）
- 换手率：Qn 组相邻两日持仓集合变动比例 turnover_t = |新增|/组大小
- 成本：组日收益 - turnover_t * cost_bps/10000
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

PYTHON 常量 = `C:/Users/Admin/scoop/apps/python/current/python.exe`。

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

`F:\quant\.claude\skills\factor-dev\SKILL.md`，YAML frontmatter:
name: factor-dev；description 写清触发场景（本项目内开发量化因子/跑回测/查数据/看板块强度时用）。
正文包含：数据布局速查、Panel字段表、@factor完整示例（含常见宽表写法：pct_change/rolling/ewm/rank）、
新因子文件放哪、如何立即生效（POST /api/factors/reload 或 CLI）、CLI命令速查（含完整python路径）、
REST API速查表、回测结果字段解读（IC/ICIR/分层单调性判断标准：|IC|>0.02可用，>0.04良好，
ICIR>0.3稳定；分层需单调）、防未来函数守则、web页面URL导航。
另写 `F:\quant\README.md`：系统总览、启动方式、页面功能、数据管道说明、目录结构。
更新 `F:\quant\requirements.txt` 追加 fastapi/uvicorn。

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
def build_shares_table(force=False) -> pd.DataFrame  # 从balance_sheet逐股取TOT_SHARE按ANN_DATE生效，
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
