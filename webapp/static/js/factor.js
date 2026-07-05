/* -*- coding: utf-8 -*- */
/*
 * factor.js —— 因子实验室页（Agent F2）
 * 契约：ARCHITECTURE.md 第9节。依赖 common.js 的 window.Q 工具集，
 * 只按契约签名调用 Q.api / Q.el / Q.fmt / Q.chart / Q.toast / Q.pages / Q.navigate。
 * 接口：GET /api/factors、POST /api/factors/reload、POST /api/backtest、
 *       GET /api/backtest/results、GET /api/backtest/results/{rid}、
 *       GET /api/factors/{name}/snapshot
 */
(function () {
  "use strict";

  var UP = "#e05555", DOWN = "#4caf7d";
  var LS_COLOR = "#f0a94b"; // long_short 折线：亮色加粗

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
    t_stat: "IC均值的普通t统计量，|t|>2统计显著（未调整自相关，参考NW-t更严谨）",
    positive_ratio: "IC为正的交易日占比，>55%说明预测方向较稳定",
    ic_decay: "IC衰减：同一因子对未来1/5/10/20日收益的预测力变化。衰减慢=信号持续久、适合低频调仓"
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
    return Number(v).toFixed(d == null ? 4 : d);
  }

  function loadingHTML(msg) {
    return '<div class="loading" style="display:flex;align-items:center;justify-content:center;gap:10px;padding:40px;color:#8b98a8;">' +
      '<div class="spinner"></div><span>' + esc(msg || "加载中…") + "</span></div>";
  }

  function emptyHTML(msg) {
    return '<div class="empty" style="padding:28px;text-align:center;color:#8b98a8;">' + esc(msg || "暂无数据") + "</div>";
  }

  // Q1..Qn 灰→蓝渐变色
  function quantileColor(i, n) {
    var t = n <= 1 ? 1 : i / (n - 1);
    var a = [122, 134, 153], b = [76, 154, 255]; // #7a8699 → #4c9aff
    var c = a.map(function (x, k) { return Math.round(x + (b[k] - x) * t); });
    return "rgb(" + c[0] + "," + c[1] + "," + c[2] + ")";
  }

  var AXIS_LABEL = { color: "#8b98a8" };
  var SPLIT_LINE = { lineStyle: { color: "#232c38" } };

  // ---------- 页面状态 ----------

  var state = {
    root: null,
    factors: [],          // /api/factors 结果
    selectedFactor: null, // 当前选中因子名
    charts: [],           // 结果区 echarts 实例（重渲染时 dispose）
    running: false,
    loadSeq: 0
  };

  function disposeCharts() {
    state.charts.forEach(function (c) { try { c.dispose(); } catch (e) { /* 忽略 */ } });
    state.charts = [];
  }

  function addChart(dom, option) {
    var c = Q.chart(dom, option);
    state.charts.push(c);
    return c;
  }

  function bindResize(rootEl) {
    var handler = function () {
      if (!rootEl.isConnected) { window.removeEventListener("resize", handler); return; }
      state.charts.forEach(function (c) { try { c.resize(); } catch (e) { /* 忽略 */ } });
    };
    window.addEventListener("resize", handler);
  }

  // ---------- 因子信息条（选中因子的名称+category徽标+描述全文） ----------

  function factorMeta(name) {
    if (!name) return null;
    for (var i = 0; i < state.factors.length; i++) {
      if (state.factors[i].name === name) return state.factors[i];
    }
    return null;
  }

  function factorInfoHTML(f) {
    if (!f) return "";
    return '<div style="display:flex;gap:8px;align-items:baseline;flex-wrap:wrap;">' +
      '<b style="font-size:14px;color:#d8dee6;">' + esc(f.name) + "</b>" +
      '<span style="font-size:10px;padding:1px 8px;border-radius:9px;background:#243448;color:#5bb1e8;white-space:nowrap;">' +
        esc(f.category || "other") + "</span>" +
      (f.builtin ? '<span style="font-size:10px;color:#8b98a8;">内置</span>' : "") +
      '<span style="font-size:12px;color:#a8b4c2;">' + esc(f.description || "（无描述）") + "</span>" +
    "</div>";
  }

  // 回测表单上方的因子信息条：未选中时隐藏
  function renderFactorInfo() {
    var box = state.root && state.root.querySelector("#fx-factor-info");
    if (!box) return;
    var f = factorMeta(state.selectedFactor);
    if (!f) { box.style.display = "none"; box.innerHTML = ""; return; }
    box.style.display = "";
    box.innerHTML = factorInfoHTML(f);
  }

  // ---------- 左栏：因子列表 ----------

  function renderFactorList() {
    var box = state.root.querySelector("#fx-list");
    if (!state.factors.length) {
      box.innerHTML = emptyHTML("暂无因子（可点击上方重载）");
      return;
    }
    // 按 category 分组
    var groups = {};
    state.factors.forEach(function (f) {
      var cat = f.category || "other";
      (groups[cat] = groups[cat] || []).push(f);
    });
    var html = Object.keys(groups).sort().map(function (cat) {
      var items = groups[cat].map(function (f) {
        var active = f.name === state.selectedFactor;
        return '<div class="fx-item" data-name="' + esc(f.name) + '" ' +
          'style="padding:6px 8px;cursor:pointer;border-radius:4px;margin:2px 0;' +
          (active ? "background:#243448;" : "") + '">' +
          '<div style="font-size:13px;color:#d8dee6;">' + esc(f.name) +
          (f.builtin ? ' <span style="font-size:10px;color:#8b98a8;">内置</span>' : "") + "</div>" +
          '<div style="font-size:11px;color:#8b98a8;">' + esc(f.description || "") + "</div></div>";
      }).join("");
      return '<div style="margin-bottom:8px;">' +
        '<div style="font-size:11px;color:#8b98a8;text-transform:uppercase;padding:4px 2px;border-bottom:1px solid #232c38;">' +
        esc(cat) + "</div>" + items + "</div>";
    }).join("");
    box.innerHTML = html;
    box.querySelectorAll(".fx-item").forEach(function (item) {
      item.addEventListener("click", function () {
        state.selectedFactor = item.dataset.name;
        renderFactorList(); // 重绘高亮
        var cur = state.root.querySelector("#fx-cur-factor");
        if (cur) cur.textContent = state.selectedFactor;
        var snapBtn = state.root.querySelector("#fx-snap-btn");
        if (snapBtn) snapBtn.textContent = "加载 " + state.selectedFactor + " 最新截面";
        renderFactorInfo();
      });
    });
  }

  async function loadFactors() {
    var box = state.root.querySelector("#fx-list");
    box.innerHTML = loadingHTML("加载因子列表…");
    try {
      state.factors = await Q.api("/factors");
      renderFactorList();
      renderFactorInfo(); // 重挂载后恢复已选因子的信息条
    } catch (e) {
      Q.toast("因子列表加载失败：" + e.message, "error");
      box.innerHTML = emptyHTML("因子列表加载失败");
    }
  }

  async function reloadFactors(btn) {
    btn.disabled = true;
    var old = btn.textContent;
    btn.textContent = "重载中…";
    try {
      var r = await Q.api("/factors/reload", { method: "POST" });
      Q.toast("因子已重载，共 " + (r && r.count != null ? r.count : "?") + " 个", "success");
      await loadFactors();
    } catch (e) {
      Q.toast("重载失败：" + e.message, "error");
    } finally {
      btn.disabled = false;
      btn.textContent = old;
    }
  }

  // ---------- 历史结果 ----------

  async function refreshHistory(selectId) {
    var sel = state.root.querySelector("#fx-hist");
    try {
      var list = await Q.api("/backtest/results");
      var opts = ['<option value="">— 历史结果 —</option>'];
      (list || []).forEach(function (r) {
        var label = (r.factor || r.id) + "  " + (r.run_at || "") +
          "  IC=" + nf(r.ic_mean, 3) + " LS年化=" + (r.ls_ann_ret == null ? "-" : (r.ls_ann_ret * 100).toFixed(1) + "%");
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
    var box = state.root.querySelector("#fx-result");
    var seq = ++state.loadSeq;
    box.innerHTML = loadingHTML("加载历史结果 " + rid + " …");
    try {
      var res = await Q.api("/backtest/results/" + encodeURIComponent(rid));
      if (seq !== state.loadSeq) return;
      renderResult(res);
    } catch (e) {
      if (seq !== state.loadSeq) return;
      Q.toast("加载失败：" + e.message, "error");
      box.innerHTML = emptyHTML("历史结果加载失败：" + e.message);
    }
  }

  // ---------- 回测 ----------

  async function runBacktest() {
    if (state.running) return;
    if (!state.selectedFactor) {
      Q.toast("请先在左侧选择一个因子", "error");
      return;
    }
    var root = state.root;
    var btn = root.querySelector("#fx-run");
    var box = root.querySelector("#fx-result");
    var val = function (id) { return root.querySelector(id).value.trim(); };
    var payload = {
      factor: state.selectedFactor,
      start: val("#fx-start") || null,
      end: val("#fx-end") || null,
      quantiles: parseInt(val("#fx-quantiles"), 10) || 5,
      horizon: parseInt(val("#fx-horizon"), 10) || 1,
      cost_bps: parseFloat(val("#fx-cost")) || 0,
      stock_pool: val("#fx-stock-pool") || "all"
    };
    var neutral = [];
    if (root.querySelector("#fx-neu-ind") && root.querySelector("#fx-neu-ind").checked) neutral.push("industry");
    if (root.querySelector("#fx-neu-size") && root.querySelector("#fx-neu-size").checked) neutral.push("size");
    if (neutral.length) payload.neutral = neutral;

    state.running = true;
    btn.disabled = true;
    btn.textContent = "回测运行中…";
    var seq = ++state.loadSeq;
    box.innerHTML = loadingHTML("回测 " + payload.factor + " 运行中，全市场逐日截面计算，可能需要几十秒，请耐心等待…");
    try {
      var res = await Q.api("/backtest", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload)
      });
      if (seq === state.loadSeq) renderResult(res);
      Q.toast("回测完成：" + (res && res.id ? res.id : payload.factor), "success");
      refreshHistory(res && res.id);
    } catch (e) {
      Q.toast("回测失败：" + e.message, "error");
      if (seq === state.loadSeq) box.innerHTML = emptyHTML("回测失败：" + e.message);
    } finally {
      state.running = false;
      btn.disabled = false;
      btn.textContent = "运行回测";
    }
  }

  // ---------- 官方检验报告（v6契约§42：AmazingData官方框架，含拥挤度） ----------

  async function runOfficialReport() {
    if (!state.selectedFactor) {
      Q.toast("请先在左侧选择一个因子", "error");
      return;
    }
    var root = state.root;
    var btn = root.querySelector("#fx-official");
    if (btn.disabled) return;
    var val = function (id) { return root.querySelector(id).value.trim(); };
    var payload = {
      factor: state.selectedFactor,
      start: val("#fx-start") || null,
      end: val("#fx-end") || null,
      quantiles: parseInt(val("#fx-quantiles"), 10) || 5
    };
    btn.disabled = true;
    var old = btn.textContent;
    btn.textContent = "官方报告生成中…";
    Q.toast("官方检验报告生成中（预处理+IC/回归/分层/拥挤度全流程），约1-2分钟，请耐心等待…", "info");
    try {
      var res = await Q.api("/official/report", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload)
      });
      if (res && res.ok && res.report_url) {
        Q.toast("官方报告已生成：" + payload.factor, "success");
        window.open(res.report_url, "_blank");
        refreshOfficialReports();
      } else {
        Q.toast("官方报告未生成：" + ((res && res.reason) || "未知原因"), "error");
      }
    } catch (e) {
      Q.toast("官方报告生成失败：" + e.message, "error");
    } finally {
      btn.disabled = false;
      btn.textContent = old;
    }
  }

  async function refreshOfficialReports() {
    var sel = state.root && state.root.querySelector("#fx-official-hist");
    if (!sel) return;
    try {
      var res = await Q.api("/official/reports");
      var reports = (res && res.reports) || [];
      var opts = ['<option value="">— 官方历史报告 —</option>'];
      reports.forEach(function (r) {
        var label = (r.factor || r.file) + "  " + (r.created_at || "") +
          (r.ic_mean != null ? "  IC=" + nf(r.ic_mean, 3) : "");
        opts.push('<option value="' + esc(r.url) + '">' + esc(label) + "</option>");
      });
      sel.innerHTML = opts.join("");
    } catch (e) { /* 官方报告模块可选，静默降级 */ }
  }

  // ---------- 参数敏感性 ----------

  var SENS_HORIZONS = [1, 5, 10, 20];
  var SENS_QUANTILES = [5, 10];

  async function runSensitivity() {
    if (!state.selectedFactor) {
      Q.toast("请先在左侧选择一个因子", "error");
      return;
    }
    var root = state.root;
    var btn = root.querySelector("#fx-sens");
    if (btn.disabled) return;
    var card = root.querySelector("#fx-sens-card");
    var body = root.querySelector("#fx-sens-body");
    var val = function (id) { return root.querySelector(id).value.trim(); };
    var payload = {
      factor: state.selectedFactor,
      start: val("#fx-start") || null,
      end: val("#fx-end") || null,
      horizons: SENS_HORIZONS,
      quantiles_list: SENS_QUANTILES
    };
    payload.stock_pool = val("#fx-stock-pool") || "all";
    btn.disabled = true;
    var old = btn.textContent;
    btn.textContent = "敏感性计算中…";
    card.style.display = "";
    body.innerHTML = loadingHTML("参数敏感性：" + payload.factor + " 需运行 " +
      (SENS_HORIZONS.length * SENS_QUANTILES.length) + " 次完整回测，较慢（可能数分钟），请耐心等待…");
    try {
      var res = await Q.api("/backtest/sensitivity", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload)
      });
      renderSensitivity(payload.factor, (res && res.matrix) || []);
    } catch (e) {
      Q.toast("敏感性计算失败：" + e.message, "error");
      body.innerHTML = emptyHTML("敏感性计算失败：" + e.message);
    } finally {
      btn.disabled = false;
      btn.textContent = old;
    }
  }

  // ic_mean 红绿渐变背景（红=正、绿=负，A股配色），|值|越大越深
  function sensCellBg(v, maxAbs) {
    if (v == null || isNaN(v) || !maxAbs) return "";
    var a = 0.10 + 0.55 * Math.min(Math.abs(v) / maxAbs, 1);
    return v >= 0 ? "rgba(224,85,85," + a.toFixed(3) + ")" : "rgba(76,175,125," + a.toFixed(3) + ")";
  }

  function renderSensitivity(factorName, matrix) {
    var body = state.root.querySelector("#fx-sens-body");
    if (!matrix.length) {
      body.innerHTML = emptyHTML("敏感性结果为空");
      return;
    }
    var horizons = [], quants = [], cell = {};
    matrix.forEach(function (m) {
      if (horizons.indexOf(m.horizon) < 0) horizons.push(m.horizon);
      if (quants.indexOf(m.quantiles) < 0) quants.push(m.quantiles);
      cell[m.horizon + "_" + m.quantiles] = m;
    });
    horizons.sort(function (a, b) { return a - b; });
    quants.sort(function (a, b) { return a - b; });
    var maxAbs = 0;
    matrix.forEach(function (m) {
      if (m.ic_mean != null && Math.abs(m.ic_mean) > maxAbs) maxAbs = Math.abs(m.ic_mean);
    });
    var head = '<th style="padding:5px 12px;">持有期 \\ 分层数</th>' + quants.map(function (q) {
      return '<th style="padding:5px 12px;text-align:center;">' + esc(q) + "层</th>";
    }).join("");
    var rows = horizons.map(function (h) {
      var tds = quants.map(function (q) {
        var m = cell[h + "_" + q];
        if (!m) return '<td style="padding:5px 12px;text-align:center;">-</td>';
        return '<td style="padding:5px 12px;text-align:center;background:' + sensCellBg(m.ic_mean, maxAbs) + ';">' +
          '<div style="font-size:14px;">' + nf(m.ic_mean, 4) + "</div>" +
          '<div style="font-size:11px;color:#8b98a8;">SR ' + nf(m.ls_sharpe, 2) + "</div></td>";
      }).join("");
      return '<tr><td style="padding:5px 12px;color:#8b98a8;">' + esc(h) + "日</td>" + tds + "</tr>";
    }).join("");
    body.innerHTML =
      '<div style="font-size:12px;color:#8b98a8;margin-bottom:6px;">因子 <b style="color:#d8dee6;">' +
        esc(factorName) + "</b> · 单元格为 IC均值（下行为多空夏普 SR），背景红=正绿=负</div>" +
      '<div style="overflow-x:auto;"><table class="table" style="border-collapse:collapse;font-size:13px;">' +
      '<thead><tr style="color:#8b98a8;text-align:left;border-bottom:1px solid #2a3340;">' + head + "</tr></thead>" +
      "<tbody>" + rows + "</tbody></table></div>";
  }

  // ---------- 结果渲染 ----------

  function statCard(label, valueHtml, tip) {
    return '<div class="card" style="flex:1 1 110px;padding:10px 12px;text-align:center;min-width:100px;">' +
      '<div style="font-size:12px;color:#8b98a8;">' + esc(label) + tipHTML(tip) + "</div>" +
      '<div style="font-size:18px;margin-top:4px;">' + valueHtml + "</div></div>";
  }

  function renderResult(res) {
    var box = state.root.querySelector("#fx-result");
    disposeCharts();
    if (!res || !res.dates || !res.dates.length) {
      box.innerHTML = emptyHTML("回测结果为空（可能数据不足）");
      return;
    }
    var ic = res.ic || {};
    var qs = res.quantile_stats || {};
    var ls = qs.long_short || {};
    var to = res.turnover || {};
    var fMeta = factorMeta(res.factor); // 结果标题区因子信息条（"因子功能"一目了然）

    box.innerHTML =
      '<div style="font-size:12px;color:#8b98a8;margin:4px 0 10px;">' +
        esc(res.id || "") + " · 因子 <b style='color:#d8dee6;'>" + esc(res.factor || "") + "</b>" +
        " · " + esc(res.run_at || "") + " · " + (res.n_days || 0) + " 个交易日" +
        (res.coverage && res.coverage.mean_stocks != null ? " · 日均 " + Math.round(res.coverage.mean_stocks) + " 只" : "") +
        (res.params && res.params.stock_pool_name ? " · 股票池: " + esc(res.params.stock_pool_name) : "") +
        (res.params && res.params.neutral && res.params.neutral.length ? " · 中性化: " + esc(res.params.neutral.join("+")) : "") +
      "</div>" +
      (fMeta ? '<div class="card" style="padding:6px 12px;margin-bottom:10px;">' + factorInfoHTML(fMeta) + "</div>" : "") +
      '<div style="display:flex;gap:10px;flex-wrap:wrap;margin-bottom:12px;" id="fx-stats"></div>' +
      '<div class="card" style="padding:8px;margin-bottom:12px;"><h3 style="margin:2px 4px 6px;font-size:14px;">RankIC 时序 与 累计IC</h3><div id="fx-ic-chart" style="height:260px;"></div></div>' +
      '<div class="card" style="padding:8px;margin-bottom:12px;"><h3 style="margin:2px 4px 6px;font-size:14px;">分层累计净值</h3><div id="fx-q-chart" style="height:320px;"></div></div>' +
      '<div style="display:flex;gap:12px;flex-wrap:wrap;margin-bottom:12px;">' +
        '<div class="card" style="flex:1 1 300px;padding:8px;"><h3 style="margin:2px 4px 6px;font-size:14px;">IC 衰减' + tipHTML(TIP.ic_decay) + '</h3><div id="fx-decay-chart" style="height:220px;"></div></div>' +
        '<div class="card" style="flex:1 1 360px;padding:8px;overflow-x:auto;"><h3 style="margin:2px 4px 6px;font-size:14px;">分年度统计</h3><div id="fx-yearly"></div></div>' +
      "</div>";

    // 统计卡片：IC均值/ICIR/多空年化/夏普/最大回撤/胜率/换手
    var pctHtml = function (v) { return v == null || isNaN(v) ? "-" : Q.fmt.pct(v); };
    state.root.querySelector("#fx-stats").innerHTML =
      statCard("IC均值", nf(ic.mean, 4), TIP.ic_mean) +
      statCard("ICIR", nf(ic.ir, 3), TIP.ic_ir) +
      statCard("IC t值", nf(ic.t_stat, 2), TIP.t_stat) +
      (ic.nw_t_stat != null ? statCard("NW-t", nf(ic.nw_t_stat, 2), TIP.nw_t) : "") +
      statCard("IC>0占比", ic.positive_ratio == null ? "-" : (ic.positive_ratio * 100).toFixed(1) + "%", TIP.positive_ratio) +
      statCard("多空年化", pctHtml(ls.ann_ret), TIP.ann_ret) +
      statCard("多空夏普", nf(ls.sharpe, 2), TIP.sharpe) +
      statCard("最大回撤", pctHtml(ls.max_dd), TIP.max_dd) +
      statCard("胜率", ls.win_rate == null ? "-" : (ls.win_rate * 100).toFixed(1) + "%", TIP.win_rate) +
      statCard("日均换手", to.mean == null ? "-" : (to.mean * 100).toFixed(1) + "%", TIP.turnover);

    renderIcChart(res);
    renderQuantileChart(res);
    renderDecayChart(res);
    renderYearlyTable(res);
  }

  // IC 柱状 + 累计IC 折线（双 y 轴）+ 60日滚动IC 折线（结果含 rolling_60 才画，兼容旧结果）
  function renderIcChart(res) {
    var ic = res.ic || {};
    var dom = state.root.querySelector("#fx-ic-chart");
    var hasRoll = (ic.rolling_60 || []).some(function (v) { return v != null; });
    var legendData = ["RankIC", "累计IC"];
    if (hasRoll) legendData.push("60日滚动IC");
    addChart(dom, {
      animation: false,
      tooltip: { trigger: "axis", axisPointer: { type: "cross" } },
      legend: { top: 0, data: legendData, textStyle: { color: "#8b98a8" } },
      grid: { left: 56, right: 56, top: 28, bottom: 42 },
      xAxis: { type: "category", data: res.dates, axisLabel: AXIS_LABEL, axisLine: { lineStyle: { color: "#2a3340" } } },
      yAxis: [
        { type: "value", name: "IC", axisLabel: AXIS_LABEL, splitLine: SPLIT_LINE },
        { type: "value", name: "累计IC", axisLabel: AXIS_LABEL, splitLine: { show: false } }
      ],
      dataZoom: [
        { type: "inside", xAxisIndex: 0 },
        { type: "slider", xAxisIndex: 0, bottom: 4, height: 16, borderColor: "#2a3340", textStyle: { color: "#8b98a8" } }
      ],
      series: [
        {
          name: "RankIC", type: "bar", data: ic.series || [], yAxisIndex: 0, barWidth: "60%",
          itemStyle: { color: function (p) { return p.value != null && p.value >= 0 ? UP : DOWN; } }
        },
        {
          name: "累计IC", type: "line", data: ic.cum_series || [], yAxisIndex: 1,
          symbol: "none", lineStyle: { color: "#e8c46b", width: 2 }, itemStyle: { color: "#e8c46b" }
        }
      ].concat(hasRoll ? [{
        name: "60日滚动IC", type: "line", data: ic.rolling_60, yAxisIndex: 0,
        symbol: "none", connectNulls: false, z: 4,
        lineStyle: { color: "#5bb1e8", width: 2 }, itemStyle: { color: "#5bb1e8" }
      }] : [])
    });
  }

  // 分层累计净值：Q1..Qn 灰蓝渐变 + long_short 亮色加粗
  function renderQuantileChart(res) {
    var qc = res.quantile_cum || {};
    var qKeys = Object.keys(qc).filter(function (k) { return /^Q\d+$/.test(k); })
      .sort(function (a, b) { return parseInt(a.slice(1), 10) - parseInt(b.slice(1), 10); });
    var series = qKeys.map(function (k, i) {
      return {
        name: k, type: "line", data: qc[k] || [], symbol: "none",
        lineStyle: { width: 1.2, color: quantileColor(i, qKeys.length) },
        itemStyle: { color: quantileColor(i, qKeys.length) }
      };
    });
    if (qc.long_short) {
      series.push({
        name: "long_short", type: "line", data: qc.long_short, symbol: "none",
        lineStyle: { width: 2.5, color: LS_COLOR }, itemStyle: { color: LS_COLOR }, z: 5
      });
    }
    var dom = state.root.querySelector("#fx-q-chart");
    addChart(dom, {
      animation: false,
      tooltip: { trigger: "axis" },
      legend: { top: 0, textStyle: { color: "#8b98a8" }, type: "scroll" },
      grid: { left: 56, right: 20, top: 28, bottom: 42 },
      xAxis: { type: "category", data: res.dates, axisLabel: AXIS_LABEL, axisLine: { lineStyle: { color: "#2a3340" } } },
      yAxis: { type: "value", scale: true, axisLabel: AXIS_LABEL, splitLine: SPLIT_LINE },
      dataZoom: [
        { type: "inside", xAxisIndex: 0 },
        { type: "slider", xAxisIndex: 0, bottom: 4, height: 16, borderColor: "#2a3340", textStyle: { color: "#8b98a8" } }
      ],
      series: series
    });
  }

  // IC 衰减柱图（horizon 1/5/10/20）
  function renderDecayChart(res) {
    var decay = (res.ic && res.ic.decay) || {};
    var keys = Object.keys(decay).sort(function (a, b) { return parseInt(a, 10) - parseInt(b, 10); });
    var dom = state.root.querySelector("#fx-decay-chart");
    addChart(dom, {
      animation: false,
      tooltip: { trigger: "axis", axisPointer: { type: "shadow" } },
      grid: { left: 56, right: 20, top: 16, bottom: 28 },
      xAxis: {
        type: "category", data: keys.map(function (k) { return k + "日"; }),
        axisLabel: AXIS_LABEL, axisLine: { lineStyle: { color: "#2a3340" } }
      },
      yAxis: { type: "value", axisLabel: AXIS_LABEL, splitLine: SPLIT_LINE },
      series: [{
        type: "bar", barWidth: "45%",
        data: keys.map(function (k) { return decay[k]; }),
        itemStyle: { color: function (p) { return p.value != null && p.value >= 0 ? UP : DOWN; } },
        label: { show: true, position: "top", color: "#8b98a8", formatter: function (p) { return nf(p.value, 4); } }
      }]
    });
  }

  // 分年度表格
  function renderYearlyTable(res) {
    var box = state.root.querySelector("#fx-yearly");
    var yearly = res.yearly || [];
    if (!yearly.length) { box.innerHTML = emptyHTML("无分年度数据"); return; }
    var rows = yearly.map(function (y) {
      return "<tr>" +
        '<td style="padding:4px 10px;">' + esc(y.year) + "</td>" +
        '<td style="padding:4px 10px;">' + nf(y.ic_mean, 4) + "</td>" +
        '<td style="padding:4px 10px;">' + (y.ls_ann_ret == null ? "-" : Q.fmt.pct(y.ls_ann_ret)) + "</td>" +
        '<td style="padding:4px 10px;">' + nf(y.ls_sharpe, 2) + "</td></tr>";
    }).join("");
    box.innerHTML = '<table class="table" style="width:100%;border-collapse:collapse;font-size:13px;">' +
      '<thead><tr style="color:#8b98a8;text-align:left;border-bottom:1px solid #2a3340;">' +
      '<th style="padding:4px 10px;">年份</th><th style="padding:4px 10px;">IC均值</th>' +
      '<th style="padding:4px 10px;">多空年化</th><th style="padding:4px 10px;">多空夏普</th></tr></thead>' +
      "<tbody>" + rows + "</tbody></table>";
  }

  // ---------- 最新截面 ----------

  async function loadSnapshot() {
    if (!state.selectedFactor) {
      Q.toast("请先在左侧选择一个因子", "error");
      return;
    }
    var box = state.root.querySelector("#fx-snap-body");
    var btn = state.root.querySelector("#fx-snap-btn");
    btn.disabled = true;
    box.innerHTML = loadingHTML("计算 " + state.selectedFactor + " 最新截面…");
    try {
      var snap = await Q.api("/factors/" + encodeURIComponent(state.selectedFactor) + "/snapshot?top=50");
      renderSnapshot(snap);
    } catch (e) {
      Q.toast("截面加载失败：" + e.message, "error");
      box.innerHTML = emptyHTML("截面加载失败：" + e.message);
    } finally {
      btn.disabled = false;
    }
  }

  function snapTable(title, items) {
    var rows = (items || []).map(function (r, i) {
      return '<tr class="fx-snap-row" data-code="' + esc(r.code) + '" style="cursor:pointer;">' +
        '<td style="padding:3px 8px;color:#8b98a8;">' + (i + 1) + "</td>" +
        '<td style="padding:3px 8px;color:#5bb1e8;">' + esc(r.code) + "</td>" +
        '<td style="padding:3px 8px;">' + esc(r.name || "") + "</td>" +
        '<td style="padding:3px 8px;text-align:right;">' + nf(r.value, 4) + "</td></tr>";
    }).join("");
    return '<div style="flex:1 1 280px;min-width:260px;">' +
      '<div style="font-size:13px;color:#8b98a8;margin:4px 0;">' + esc(title) + "</div>" +
      '<div style="max-height:420px;overflow:auto;">' +
      '<table class="table" style="width:100%;border-collapse:collapse;font-size:12px;">' +
      '<thead><tr style="color:#8b98a8;text-align:left;border-bottom:1px solid #2a3340;">' +
      "<th style='padding:3px 8px;'>#</th><th style='padding:3px 8px;'>代码</th>" +
      "<th style='padding:3px 8px;'>名称</th><th style='padding:3px 8px;text-align:right;'>因子值</th></tr></thead>" +
      "<tbody>" + (rows || "") + "</tbody></table></div></div>";
  }

  function renderSnapshot(snap) {
    var box = state.root.querySelector("#fx-snap-body");
    if (!snap || (!(snap.top || []).length && !(snap.bottom || []).length)) {
      box.innerHTML = emptyHTML("截面为空（panel 可能未构建）");
      return;
    }
    box.innerHTML =
      '<div style="font-size:12px;color:#8b98a8;margin-bottom:4px;">截面日期：' + esc(snap.date || "-") + "</div>" +
      '<div style="display:flex;gap:16px;flex-wrap:wrap;">' +
        snapTable("因子值最高 Top", snap.top) +
        snapTable("因子值最低 Bottom", snap.bottom) +
      "</div>";
    // 点击行跳转个股页
    box.querySelectorAll(".fx-snap-row").forEach(function (tr) {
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
    if (params.factor) state.selectedFactor = params.factor;
    state.loadSeq++;
    disposeCharts();

    el.appendChild(Q.el(
      '<div class="factor-page" style="display:flex;gap:12px;align-items:flex-start;flex-wrap:wrap;">' +
        // 左栏：因子列表
        '<div class="card" style="flex:0 0 260px;width:260px;padding:10px 12px;">' +
          '<div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:6px;">' +
            '<h3 style="margin:0;font-size:14px;">因子列表</h3>' +
            '<button class="btn" id="fx-reload">重载因子</button>' +
          "</div>" +
          '<div id="fx-list" style="max-height:640px;overflow:auto;">' + loadingHTML("") + "</div>" +
        "</div>" +
        // 中部：因子信息条 + 表单 + 结果 + 截面
        '<div style="flex:1 1 640px;min-width:0;">' +
          '<div class="card" id="fx-factor-info" style="padding:6px 12px;margin-bottom:12px;display:none;"></div>' +
          '<div class="card" style="padding:10px 14px;margin-bottom:12px;display:flex;gap:12px;flex-wrap:wrap;align-items:flex-end;">' +
            '<div><div style="font-size:12px;color:#8b98a8;">当前因子</div>' +
              '<div id="fx-cur-factor" style="font-size:15px;min-width:110px;padding:4px 0;">（未选择）</div></div>' +
            '<label style="font-size:12px;color:#8b98a8;">开始<br><input id="fx-start" placeholder="20200101" style="width:100px;"></label>' +
            '<label style="font-size:12px;color:#8b98a8;">结束<br><input id="fx-end" placeholder="留空至今" style="width:100px;"></label>' +
            '<label style="font-size:12px;color:#8b98a8;">股票池<br><select id="fx-stock-pool" style="width:110px;">' +
              '<option value="all">全市场</option>' +
              '<option value="000300.SH">沪深300</option>' +
              '<option value="000905.SH">中证500</option>' +
            '</select></label>' +
            '<label style="font-size:12px;color:#8b98a8;">分层数<br><input id="fx-quantiles" type="number" value="5" min="2" max="20" style="width:64px;"></label>' +
            '<label style="font-size:12px;color:#8b98a8;">持有期<br><input id="fx-horizon" type="number" value="1" min="1" max="60" style="width:64px;"></label>' +
            '<label style="font-size:12px;color:#8b98a8;">成本bps<br><input id="fx-cost" type="number" value="0" min="0" step="1" style="width:72px;"></label>' +
            '<label style="font-size:12px;color:#8b98a8;padding:6px 0;white-space:nowrap;"><input type="checkbox" id="fx-neu-ind" style="vertical-align:-2px;"> 行业中性</label>' +
            '<label style="font-size:12px;color:#8b98a8;padding:6px 0;white-space:nowrap;"><input type="checkbox" id="fx-neu-size" style="vertical-align:-2px;"> 市值中性</label>' +
            '<button class="btn" id="fx-run" style="padding:6px 18px;">运行回测</button>' +
            '<button class="btn" id="fx-sens" title="对 持有期×分层数 各组合完整回测一遍，较慢">参数敏感性</button>' +
            '<button class="btn" id="fx-official" title="银河官方AmazingData框架检验：预处理+IC/回归/分层/拥挤度，生成HTML报告，约1-2分钟">官方检验报告</button>' +
            '<label style="font-size:12px;color:#8b98a8;">历史结果<br><select id="fx-hist" style="max-width:320px;"><option value="">— 历史结果 —</option></select></label>' +
            '<label style="font-size:12px;color:#8b98a8;">官方报告<br><select id="fx-official-hist" style="max-width:240px;"><option value="">— 官方历史报告 —</option></select></label>' +
          "</div>" +
          '<div id="fx-result">' + emptyHTML("选择因子并运行回测，或从历史结果中选择") + "</div>" +
          '<div class="card" id="fx-sens-card" style="padding:10px 14px;margin-top:12px;display:none;">' +
            '<h3 style="margin:0 0 6px;font-size:14px;">参数敏感性（IC均值：持有期 × 分层数）</h3>' +
            '<div id="fx-sens-body"></div>' +
          "</div>" +
          '<div class="card" style="padding:10px 14px;margin-top:12px;">' +
            '<div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:6px;">' +
              '<h3 style="margin:0;font-size:14px;">最新截面</h3>' +
              '<button class="btn" id="fx-snap-btn">加载最新截面</button>' +
            "</div>" +
            '<div id="fx-snap-body">' + emptyHTML("选择因子后点击加载（需 panel 已构建）") + "</div>" +
          "</div>" +
        "</div>" +
      "</div>"
    ));

    bindResize(el);

    el.querySelector("#fx-reload").addEventListener("click", function () { reloadFactors(el.querySelector("#fx-reload")); });
    el.querySelector("#fx-run").addEventListener("click", runBacktest);
    el.querySelector("#fx-sens").addEventListener("click", runSensitivity);
    el.querySelector("#fx-official").addEventListener("click", runOfficialReport);
    el.querySelector("#fx-snap-btn").addEventListener("click", loadSnapshot);
    el.querySelector("#fx-hist").addEventListener("change", function (ev) {
      if (ev.target.value) loadHistoryResult(ev.target.value);
    });
    el.querySelector("#fx-official-hist").addEventListener("change", function (ev) {
      if (ev.target.value) { window.open(ev.target.value, "_blank"); ev.target.value = ""; }
    });

    loadFactors();
    refreshHistory(params.result || null);
    refreshOfficialReports();

    // URL 参数 result=<id> 直接加载历史结果
    if (params.result) loadHistoryResult(params.result);
  }

  Q.pages.factor = { title: "因子实验室", mount: mount };
})();
