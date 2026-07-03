/* -*- coding: utf-8 -*- */
/*
 * portfolio.js —— 组合回测页（v2扩展，契约：ARCHITECTURE.md 第15节）
 * 依赖 common.js 的 window.Q 工具集，只按契约签名调用
 * Q.api / Q.el / Q.fmt / Q.chart / Q.toast / Q.pages / Q.navigate。
 * 接口：GET /api/factors、POST /api/portfolio/backtest、
 *       GET /api/portfolio/results、GET /api/portfolio/results/{rid}
 */
(function () {
  "use strict";

  var UP = "#e05555", DOWN = "#4caf7d";
  var NAV_COLOR = "#e05555";     // 组合净值：红（A股主角色）
  var BENCH_COLOR = "#7a8699";   // 基准：灰
  var DD_COLOR = "#4a9eff";      // 回撤：蓝

  var AXIS_LABEL = { color: "#8b98a8" };
  var SPLIT_LINE = { lineStyle: { color: "#232c38" } };

  // 指标解读统一文案（v3契约§24 TIP表，各页面复用同一份；配合 style.css 的 .q-tip）
  var TIP = {
    ic_mean: "因子值与次日收益的秩相关均值。|IC|>0.02可用，>0.04优秀，符号代表方向",
    ic_ir: "IC均值/IC标准差，预测稳定性。>0.3稳定，>0.5优秀",
    nw_t: "Newey-West调整t值，|t|>2统计显著（排除自相关虚增）",
    sharpe: "夏普比率=年化收益/年化波动。>1良好，>2优秀",
    max_dd: "最大回撤：净值从峰值的最大跌幅，衡量最坏情况",
    calmar: "卡玛比率=年化收益/最大回撤，>1良好",
    win_rate: "胜率：盈利交易占比。需结合盈亏比看",
    profit_factor: "盈亏比=总盈利/总亏损。>1.5良好",
    turnover: "换手率：持仓变动比例，越高成本侵蚀越大",
    excess: "相对基准的年化超额收益",
    ann_ret: "年化收益率（复利）",
    ann_vol: "年化波动率",
    exposure: "持仓时间占比",
    // 契约TIP表之外的本页补充文案
    holdings: "调仓期内平均持有股票数量，反映组合分散程度",
    n_rebalances: "回测区间内的调仓总次数，次数越多成本累计越高",
    // 收益归因（v4契约§33）
    alpha_ann: "α年化=剔除市场(MKT)和风格(SMB/MOM)暴露后的真实超额收益，是选股能力的核心证据",
    beta_mkt: "对等权市场组合的暴露。≈1为满仓随大盘，<1防御，>1放大市场波动",
    beta_smb: "小市值风格暴露(小减大)。显著为正说明收益部分来自押注小盘，而非纯选股",
    beta_mom: "动量风格暴露(强减弱)。显著为正说明收益依赖追涨风格的延续",
    r2: "三因子对组合日收益的解释度。越高说明收益越可被市场+风格解释，α占比越小",
    resid_sharpe: "对冲掉三因子暴露后剩余收益的年化夏普，衡量α的稳定性。>1优秀",
    ind_corr: "组合日收益与各行业等权日收益的相关系数top5，相关越高说明组合越集中押注该行业"
  };

  // 生成 q-tip 图标 HTML（tip 为空返回空串）
  function tipHTML(tip) {
    return tip ? ' <span class="q-tip" data-tip="' + esc(tip) + '">?</span>' : "";
  }

  // ---------- 小工具（页面私有） ----------

  function esc(s) {
    return String(s == null ? "" : s).replace(/[&<>"']/g, function (c) {
      return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c];
    });
  }

  function nf(v, d) {
    if (v == null || isNaN(v)) return "-";
    return Number(v).toFixed(d == null ? 2 : d);
  }

  function pctPlain(v, d) {
    if (v == null || isNaN(v)) return "-";
    return (v * 100).toFixed(d == null ? 1 : d) + "%";
  }

  function loadingHTML(msg) {
    return '<div class="loading" style="display:flex;align-items:center;justify-content:center;gap:10px;padding:40px;color:#8b98a8;">' +
      '<div class="spinner"></div><span>' + esc(msg || "加载中…") + "</span></div>";
  }

  function emptyHTML(msg) {
    return '<div class="empty" style="padding:28px;text-align:center;color:#8b98a8;">' + esc(msg || "暂无数据") + "</div>";
  }

  // ---------- 页面状态 ----------

  var state = {
    root: null,
    factors: [],
    charts: [],
    running: false,
    loadSeq: 0
  };

  function disposeCharts() {
    state.charts.forEach(function (c) { try { c.dispose(); } catch (e) { /* 忽略 */ } });
    state.charts = [];
  }

  function addChart(dom, option) {
    var c = Q.chart(dom, option);
    if (c) state.charts.push(c);
    return c;
  }

  function bindResize(rootEl) {
    var handler = function () {
      if (!rootEl.isConnected) { window.removeEventListener("resize", handler); return; }
      state.charts.forEach(function (c) { try { c.resize(); } catch (e) { /* 忽略 */ } });
    };
    window.addEventListener("resize", handler);
  }

  // ---------- 因子下拉 ----------

  async function loadFactors() {
    var sel = state.root.querySelector("#pf-factor");
    try {
      state.factors = await Q.api("/factors");
      var opts = ['<option value="">— 选择因子 —</option>'];
      // 按 category 分组显示
      var groups = {};
      (state.factors || []).forEach(function (f) {
        var cat = f.category || "other";
        (groups[cat] = groups[cat] || []).push(f);
      });
      Object.keys(groups).sort().forEach(function (cat) {
        opts.push('<optgroup label="' + esc(cat) + '">');
        groups[cat].forEach(function (f) {
          opts.push('<option value="' + esc(f.name) + '">' + esc(f.name) +
            (f.description ? " · " + esc(f.description) : "") + "</option>");
        });
        opts.push("</optgroup>");
      });
      sel.innerHTML = opts.join("");
    } catch (e) {
      Q.toast("因子列表加载失败：" + e.message, "error");
      sel.innerHTML = '<option value="">因子列表加载失败</option>';
    }
  }

  // ---------- 历史结果 ----------

  async function refreshHistory(selectId) {
    var sel = state.root.querySelector("#pf-hist");
    try {
      var list = await Q.api("/portfolio/results");
      var opts = ['<option value="">— 历史结果 —</option>'];
      (list || []).forEach(function (r) {
        var label = (r.factor || r.id) + "  " + (r.run_at || "") +
          "  年化=" + pctPlain(r.ann_ret) + " 超额=" + pctPlain(r.excess_ann);
        opts.push('<option value="' + esc(r.id) + '"' + (r.id === selectId ? " selected" : "") + ">" +
          esc(label) + "</option>");
      });
      sel.innerHTML = opts.join("");
    } catch (e) {
      Q.toast("历史结果加载失败：" + e.message, "error");
    }
  }

  async function loadHistoryResult(rid) {
    if (!rid) return;
    var box = state.root.querySelector("#pf-result");
    var seq = ++state.loadSeq;
    box.innerHTML = loadingHTML("加载历史结果 " + rid + " …");
    try {
      var res = await Q.api("/portfolio/results/" + encodeURIComponent(rid));
      if (seq !== state.loadSeq) return;
      renderResult(res);
    } catch (e) {
      if (seq !== state.loadSeq) return;
      Q.toast("加载失败：" + e.message, "error");
      box.innerHTML = emptyHTML("历史结果加载失败：" + e.message);
    }
  }

  // ---------- 运行回测 ----------

  async function runBacktest() {
    if (state.running) return;
    var root = state.root;
    var val = function (id) { return root.querySelector(id).value.trim(); };
    var factor = val("#pf-factor");
    if (!factor) {
      Q.toast("请先选择一个因子", "error");
      return;
    }
    var payload = {
      factor: factor,
      start: val("#pf-start") || null,
      end: val("#pf-end") || null,
      top_n: parseInt(val("#pf-topn"), 10) || 50,
      rebalance: val("#pf-rebalance") || "W",
      cost_bps: val("#pf-cost") === "" ? 15 : parseFloat(val("#pf-cost")),
      slippage_bps: val("#pf-slip") === "" ? 10 : parseFloat(val("#pf-slip"))
    };
    if (isNaN(payload.cost_bps)) payload.cost_bps = 15;
    if (isNaN(payload.slippage_bps)) payload.slippage_bps = 10;

    var btn = root.querySelector("#pf-run");
    var box = root.querySelector("#pf-result");
    state.running = true;
    btn.disabled = true;
    btn.textContent = "回测运行中…";
    var seq = ++state.loadSeq;
    box.innerHTML = loadingHTML("组合回测 " + payload.factor + " 运行中（逐调仓日模拟涨跌停/停牌约束，可能需要几十秒）…");
    try {
      var res = await Q.api("/portfolio/backtest", { method: "POST", body: payload });
      if (seq === state.loadSeq) renderResult(res);
      Q.toast("组合回测完成：" + (res && res.id ? res.id : payload.factor), "success");
      refreshHistory(res && res.id);
    } catch (e) {
      Q.toast("组合回测失败：" + e.message, "error");
      if (seq === state.loadSeq) box.innerHTML = emptyHTML("组合回测失败：" + e.message);
    } finally {
      state.running = false;
      btn.disabled = false;
      btn.textContent = "运行回测";
    }
  }

  // ---------- 结果渲染 ----------

  function statCard(label, valueHtml, tip) {
    return '<div class="card" style="flex:1 1 110px;padding:10px 12px;text-align:center;min-width:100px;">' +
      '<div style="font-size:12px;color:#8b98a8;">' + esc(label) + tipHTML(tip) + "</div>" +
      '<div style="font-size:18px;margin-top:4px;">' + valueHtml + "</div></div>";
  }

  function renderResult(res) {
    var box = state.root.querySelector("#pf-result");
    disposeCharts();
    if (!res || !res.dates || !res.dates.length) {
      box.innerHTML = emptyHTML("回测结果为空（可能数据不足）");
      return;
    }
    var st = res.stats || {};
    var p = res.params || {};

    box.innerHTML =
      '<div style="font-size:12px;color:#8b98a8;margin:4px 0 10px;">' +
        esc(res.id || "") + " · 因子 <b style='color:#d8dee6;'>" + esc(res.factor || "") + "</b>" +
        " · " + esc(res.run_at || "") + " · " + (res.n_days || 0) + " 个交易日" +
        " · top_n=" + esc(p.top_n) + " · 调仓=" + esc(p.rebalance) +
        " · 成本" + esc(p.cost_bps) + "bps+滑点" + esc(p.slippage_bps) + "bps" +
        " · 基准：" + esc(res.benchmark_label || "等权基准(全市场)") +
      "</div>" +
      '<div style="display:flex;gap:10px;flex-wrap:wrap;margin-bottom:12px;" id="pf-stats"></div>' +
      '<div style="margin-bottom:12px;">' +
        '<button class="btn" id="pf-attr-btn" style="padding:5px 16px;">收益归因</button>' +
        '<span style="font-size:12px;color:#8b98a8;margin-left:10px;">' +
          "三因子归因(MKT/SMB/MOM)：拆解组合收益中市场、市值、动量风格的贡献，看还剩多少真α" +
        "</span>" +
        '<div id="pf-attr" style="margin-top:10px;"></div>' +
      "</div>" +
      '<div class="card" style="padding:8px;margin-bottom:12px;">' +
        '<h3 style="margin:2px 4px 6px;font-size:14px;">组合净值 vs ' + esc(res.benchmark_label || "等权基准(全市场)") + "（下副图：回撤）</h3>" +
        '<div id="pf-nav-chart" style="height:420px;"></div></div>' +
      '<div style="display:flex;gap:12px;flex-wrap:wrap;margin-bottom:12px;">' +
        '<div class="card" style="flex:1 1 320px;padding:8px;overflow-x:auto;"><h3 style="margin:2px 4px 6px;font-size:14px;">分年度统计</h3><div id="pf-yearly"></div></div>' +
        '<div class="card" style="flex:1 1 420px;padding:8px;overflow-x:auto;"><h3 style="margin:2px 4px 6px;font-size:14px;">最新持仓（' +
          ((res.latest_holdings || []).length) + " 只，点击代码看个股）</h3><div id='pf-holdings'></div></div>" +
      "</div>";

    // 统计卡片：年化/超额/夏普/最大回撤/卡玛/胜率/平均持仓数/换手
    var pctHtml = function (v) { return v == null || isNaN(v) ? "-" : Q.fmt.pct(v); };
    state.root.querySelector("#pf-stats").innerHTML =
      statCard("年化收益", pctHtml(st.ann_ret), TIP.ann_ret) +
      statCard("超额年化", pctHtml(st.excess_ann), TIP.excess) +
      statCard("年化波动", st.ann_vol == null ? "-" : pctPlain(st.ann_vol), TIP.ann_vol) +
      statCard("夏普", nf(st.sharpe, 2), TIP.sharpe) +
      statCard("最大回撤", pctHtml(st.max_dd), TIP.max_dd) +
      statCard("卡玛", nf(st.calmar, 2), TIP.calmar) +
      statCard("日胜率", st.win_rate == null ? "-" : pctPlain(st.win_rate), TIP.win_rate) +
      statCard("平均持仓数", nf(st.avg_holdings, 1), TIP.holdings) +
      statCard("次均换手", st.avg_turnover_per_rebalance == null ? "-" : pctPlain(st.avg_turnover_per_rebalance), TIP.turnover) +
      statCard("调仓次数", st.n_rebalances == null ? "-" : String(st.n_rebalances), TIP.n_rebalances);

    renderNavChart(res);
    renderYearlyTable(res);
    renderHoldingsTable(res);

    // 收益归因按钮：只在有已保存结果 id 时可点（save=False 的临时结果无法归因）
    var attrBtn = state.root.querySelector("#pf-attr-btn");
    if (res.id) {
      attrBtn.addEventListener("click", function () { loadAttribution(res.id); });
    } else {
      attrBtn.disabled = true;
      attrBtn.title = "结果未保存，无法归因";
    }
  }

  // ---------- 收益归因（v4契约§33：GET /api/attribution/{id}） ----------

  async function loadAttribution(rid) {
    var box = state.root.querySelector("#pf-attr");
    var btn = state.root.querySelector("#pf-attr-btn");
    if (!box || !rid) return;
    var seq = state.loadSeq;
    btn.disabled = true;
    box.innerHTML = loadingHTML("归因计算中（构建SMB/MOM因子模拟组合并回归）…");
    try {
      var a = await Q.api("/attribution/" + encodeURIComponent(rid));
      if (seq !== state.loadSeq) return;
      renderAttribution(a);
    } catch (e) {
      if (seq !== state.loadSeq) return;
      Q.toast("收益归因失败：" + e.message, "error");
      box.innerHTML = emptyHTML("收益归因失败：" + e.message);
    } finally {
      if (btn.isConnected) btn.disabled = false;
    }
  }

  function renderAttribution(a) {
    var box = state.root.querySelector("#pf-attr");
    if (!a) { box.innerHTML = emptyHTML("归因结果为空"); return; }
    var pctHtml = function (v) { return v == null || isNaN(v) ? "-" : Q.fmt.pct(v); };

    var cards =
      statCard("α年化", pctHtml(a.alpha_ann), TIP.alpha_ann) +
      statCard("β 市场", nf(a.beta_mkt, 2), TIP.beta_mkt) +
      statCard("β 市值(SMB)", nf(a.beta_smb, 2), TIP.beta_smb) +
      statCard("β 动量(MOM)", nf(a.beta_mom, 2), TIP.beta_mom) +
      statCard("R²", a.r2 == null || isNaN(a.r2) ? "-" : pctPlain(a.r2), TIP.r2) +
      statCard("残差夏普", nf(a.resid_sharpe, 2), TIP.resid_sharpe);

    var top5 = a.industry_corr_top5 || [];
    var corrRows = top5.map(function (r) {
      return "<tr>" +
        '<td style="padding:3px 10px;">' + esc(r.industry_name) + "</td>" +
        '<td style="padding:3px 10px;text-align:right;">' + nf(r.corr, 3) + "</td></tr>";
    }).join("");
    var corrTable = top5.length
      ? '<table class="table" style="width:100%;border-collapse:collapse;font-size:12px;">' +
        '<thead><tr style="color:#8b98a8;text-align:left;border-bottom:1px solid #2a3340;">' +
        "<th style='padding:3px 10px;'>行业</th><th style='padding:3px 10px;text-align:right;'>相关系数</th></tr></thead>" +
        "<tbody>" + corrRows + "</tbody></table>" +
        (a.industry_mode === "board_fallback"
          ? '<div style="font-size:11px;color:#8b98a8;margin-top:4px;">行业成分数据未就绪，按板块聚合</div>' : "")
      : emptyHTML("无行业相关数据");

    box.innerHTML =
      '<div style="display:flex;gap:12px;flex-wrap:wrap;align-items:stretch;">' +
        '<div style="flex:2 1 480px;display:flex;gap:10px;flex-wrap:wrap;">' + cards + "</div>" +
        '<div class="card" style="flex:1 1 220px;padding:8px;">' +
          '<h3 style="margin:2px 4px 6px;font-size:13px;">行业相关 top5' + tipHTML(TIP.ind_corr) + "</h3>" +
          corrTable +
        "</div>" +
      "</div>" +
      '<div style="font-size:11px;color:#8b98a8;margin-top:6px;">' +
        "回归样本 " + esc(a.n_days || 0) + " 个交易日 · SMB/MOM为-ln市值/mom_20分5组多空模拟组合(前一日分组防未来) · " +
        "残差夏普基于对冲三因子暴露后的主动收益(保留α)" +
      "</div>";
  }

  // 净值 vs 基准 双线图 + 回撤面积副图（两个 grid 共享 dataZoom）
  function renderNavChart(res) {
    var dom = state.root.querySelector("#pf-nav-chart");
    var benchName = res.benchmark_label || "等权基准(全市场)";
    addChart(dom, {
      animation: false,
      tooltip: { trigger: "axis", axisPointer: { type: "cross" } },
      axisPointer: { link: [{ xAxisIndex: "all" }] },
      legend: { top: 0, data: ["组合净值", benchName, "回撤"], textStyle: { color: "#8b98a8" } },
      grid: [
        { left: 60, right: 20, top: 30, height: "54%" },
        { left: 60, right: 20, top: "72%", height: "16%" }
      ],
      xAxis: [
        { type: "category", gridIndex: 0, data: res.dates, axisLabel: { show: false }, axisLine: { lineStyle: { color: "#2a3340" } } },
        { type: "category", gridIndex: 1, data: res.dates, axisLabel: AXIS_LABEL, axisLine: { lineStyle: { color: "#2a3340" } } }
      ],
      yAxis: [
        { type: "value", gridIndex: 0, scale: true, name: "净值", axisLabel: AXIS_LABEL, splitLine: SPLIT_LINE },
        {
          type: "value", gridIndex: 1, name: "回撤",
          axisLabel: { color: "#8b98a8", formatter: function (v) { return (v * 100).toFixed(0) + "%"; } },
          splitLine: SPLIT_LINE
        }
      ],
      dataZoom: [
        { type: "inside", xAxisIndex: [0, 1] },
        { type: "slider", xAxisIndex: [0, 1], bottom: 4, height: 16, borderColor: "#2a3340", textStyle: { color: "#8b98a8" } }
      ],
      series: [
        {
          name: "组合净值", type: "line", xAxisIndex: 0, yAxisIndex: 0,
          data: res.nav || [], symbol: "none",
          lineStyle: { width: 2, color: NAV_COLOR }, itemStyle: { color: NAV_COLOR }, z: 5
        },
        {
          name: benchName, type: "line", xAxisIndex: 0, yAxisIndex: 0,
          data: res.benchmark_nav || [], symbol: "none",
          lineStyle: { width: 1.2, color: BENCH_COLOR }, itemStyle: { color: BENCH_COLOR }
        },
        {
          name: "回撤", type: "line", xAxisIndex: 1, yAxisIndex: 1,
          data: res.drawdown || [], symbol: "none",
          lineStyle: { width: 1, color: DD_COLOR }, itemStyle: { color: DD_COLOR },
          areaStyle: { color: "rgba(74,158,255,0.25)" }
        }
      ]
    });
  }

  // 分年度表格：年份/收益/超额/年内最大回撤
  function renderYearlyTable(res) {
    var box = state.root.querySelector("#pf-yearly");
    var yearly = res.yearly || [];
    if (!yearly.length) { box.innerHTML = emptyHTML("无分年度数据"); return; }
    var rows = yearly.map(function (y) {
      return "<tr>" +
        '<td style="padding:4px 10px;">' + esc(y.year) + "</td>" +
        '<td style="padding:4px 10px;">' + (y.ret == null ? "-" : Q.fmt.pct(y.ret)) + "</td>" +
        '<td style="padding:4px 10px;">' + (y.excess == null ? "-" : Q.fmt.pct(y.excess)) + "</td>" +
        '<td style="padding:4px 10px;">' + (y.max_dd == null ? "-" : Q.fmt.pct(y.max_dd)) + "</td></tr>";
    }).join("");
    box.innerHTML = '<table class="table" style="width:100%;border-collapse:collapse;font-size:13px;">' +
      '<thead><tr style="color:#8b98a8;text-align:left;border-bottom:1px solid #2a3340;">' +
      '<th style="padding:4px 10px;">年份</th><th style="padding:4px 10px;">收益</th>' +
      '<th style="padding:4px 10px;">超额</th><th style="padding:4px 10px;">最大回撤</th></tr></thead>' +
      "<tbody>" + rows + "</tbody></table>";
  }

  // 最新持仓表：代码/名称/买入日/买入价/最新价/浮动收益，点击跳个股页
  function renderHoldingsTable(res) {
    var box = state.root.querySelector("#pf-holdings");
    var items = res.latest_holdings || [];
    if (!items.length) { box.innerHTML = emptyHTML("期末无持仓"); return; }
    var rows = items.map(function (h) {
      return '<tr class="pf-hold-row" data-code="' + esc(h.code) + '" style="cursor:pointer;">' +
        '<td style="padding:3px 8px;color:#5bb1e8;">' + esc(h.code) + "</td>" +
        '<td style="padding:3px 8px;">' + esc(h.name || "") + "</td>" +
        '<td style="padding:3px 8px;">' + esc(h.entry_date || "-") + "</td>" +
        '<td style="padding:3px 8px;text-align:right;">' + nf(h.entry_price, 2) + "</td>" +
        '<td style="padding:3px 8px;text-align:right;">' + nf(h.last_close, 2) + "</td>" +
        '<td style="padding:3px 8px;text-align:right;">' + (h.pnl_pct == null ? "-" : Q.fmt.pct(h.pnl_pct)) + "</td></tr>";
    }).join("");
    box.innerHTML = '<div style="max-height:420px;overflow:auto;">' +
      '<table class="table" style="width:100%;border-collapse:collapse;font-size:12px;">' +
      '<thead><tr style="color:#8b98a8;text-align:left;border-bottom:1px solid #2a3340;">' +
      "<th style='padding:3px 8px;'>代码</th><th style='padding:3px 8px;'>名称</th>" +
      "<th style='padding:3px 8px;'>买入日</th><th style='padding:3px 8px;text-align:right;'>买入价</th>" +
      "<th style='padding:3px 8px;text-align:right;'>最新价</th><th style='padding:3px 8px;text-align:right;'>浮动收益</th></tr></thead>" +
      "<tbody>" + rows + "</tbody></table></div>";
    box.querySelectorAll(".pf-hold-row").forEach(function (tr) {
      tr.addEventListener("click", function () {
        Q.navigate("#/stock?code=" + encodeURIComponent(tr.dataset.code));
      });
      tr.addEventListener("mouseenter", function () { tr.style.background = "#243040"; });
      tr.addEventListener("mouseleave", function () { tr.style.background = ""; });
    });
  }

  // ---------- 挂载 ----------

  function mount(el, params) {
    params = params || {};
    state.root = el;
    state.loadSeq++;
    disposeCharts();

    el.appendChild(Q.el(
      '<div class="portfolio-page">' +
        '<div class="card" style="padding:10px 14px;margin-bottom:12px;display:flex;gap:12px;flex-wrap:wrap;align-items:flex-end;">' +
          '<label style="font-size:12px;color:#8b98a8;">因子<br>' +
            '<select id="pf-factor" style="min-width:220px;max-width:340px;"><option value="">加载中…</option></select></label>' +
          '<label style="font-size:12px;color:#8b98a8;">top_n<br>' +
            '<input id="pf-topn" type="number" value="50" min="1" max="500" style="width:70px;"></label>' +
          '<label style="font-size:12px;color:#8b98a8;">调仓频率<br>' +
            '<select id="pf-rebalance" style="width:110px;">' +
              '<option value="D">D 每日</option>' +
              '<option value="W" selected>W 每周</option>' +
              '<option value="M">M 每月</option>' +
            "</select></label>" +
          '<label style="font-size:12px;color:#8b98a8;">成本bps(单边)<br>' +
            '<input id="pf-cost" type="number" value="15" min="0" step="1" style="width:80px;"></label>' +
          '<label style="font-size:12px;color:#8b98a8;">滑点bps(单边)<br>' +
            '<input id="pf-slip" type="number" value="10" min="0" step="1" style="width:80px;"></label>' +
          '<label style="font-size:12px;color:#8b98a8;">开始<br>' +
            '<input id="pf-start" placeholder="20250101" style="width:100px;"></label>' +
          '<label style="font-size:12px;color:#8b98a8;">结束<br>' +
            '<input id="pf-end" placeholder="留空至今" style="width:100px;"></label>' +
          '<button class="btn" id="pf-run" style="padding:6px 18px;">运行回测</button>' +
          '<label style="font-size:12px;color:#8b98a8;">历史结果<br>' +
            '<select id="pf-hist" style="max-width:340px;"><option value="">— 历史结果 —</option></select></label>' +
        "</div>" +
        '<div style="font-size:12px;color:#8b98a8;margin-bottom:10px;">' +
          "规则：信号日t收盘因子排名 → t+1开盘价成交；涨停买不进按排名顺延、跌停/停牌卖不出继续持有；" +
          "等权建仓持有期内不再平衡；成本+滑点买卖双边各收。基准为等权基准(全市场)。" +
        "</div>" +
        '<div id="pf-result">' + emptyHTML("选择因子并运行组合回测，或从历史结果中选择") + "</div>" +
      "</div>"
    ));

    bindResize(el);

    el.querySelector("#pf-run").addEventListener("click", runBacktest);
    el.querySelector("#pf-hist").addEventListener("change", function (ev) {
      if (ev.target.value) loadHistoryResult(ev.target.value);
    });

    loadFactors();
    refreshHistory(params.result || null);

    // URL 参数 result=<id> 直接加载历史结果
    if (params.result) loadHistoryResult(params.result);
  }

  Q.pages.portfolio = { title: "组合回测", mount: mount };
})();
