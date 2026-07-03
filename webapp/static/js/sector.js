/* -*- coding: utf-8 -*- */
/*
 * sector.js —— 板块强度页（Agent F2）
 * 契约：ARCHITECTURE.md 第9节。依赖 common.js 的 window.Q 工具集，
 * 只按契约签名调用 Q.api / Q.el / Q.fmt / Q.chart / Q.toast / Q.pages / Q.navigate。
 * 接口：GET /api/sectors/strength、GET /api/sectors/{industry_code}/members
 */
(function () {
  "use strict";

  var UP_RGB = "224,85,85";    // #e05555 涨/正分
  var DOWN_RGB = "76,175,125"; // #4caf7d 跌/负分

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

  function loadingHTML(msg) {
    return '<div class="loading" style="display:flex;align-items:center;justify-content:center;gap:10px;padding:40px;color:#8b98a8;">' +
      '<div class="spinner"></div><span>' + esc(msg || "加载中…") + "</span></div>";
  }

  function emptyHTML(msg) {
    return '<div class="empty" style="padding:28px;text-align:center;color:#8b98a8;">' + esc(msg || "暂无数据") + "</div>";
  }

  // 得分单元格背景：正分红、负分绿，透明度随 |score|/maxAbs 渐变
  function scoreBg(score, maxAbs) {
    if (score == null || isNaN(score) || !maxAbs) return "";
    var alpha = Math.min(1, Math.abs(score) / maxAbs) * 0.45;
    var rgb = score >= 0 ? UP_RGB : DOWN_RGB;
    return "background:rgba(" + rgb + "," + alpha.toFixed(3) + ");";
  }

  // ---------- 页面状态 ----------

  var state = {
    root: null,
    data: null,        // /api/sectors/strength 结果
    selectedCode: null,
    histChart: null,
    loadSeq: 0
  };

  function disposeCharts() {
    if (state.histChart) { try { state.histChart.dispose(); } catch (e) { /* 忽略 */ } state.histChart = null; }
  }

  function bindResize(rootEl) {
    var handler = function () {
      if (!rootEl.isConnected) { window.removeEventListener("resize", handler); return; }
      if (state.histChart) { try { state.histChart.resize(); } catch (e) { /* 忽略 */ } }
    };
    window.addEventListener("resize", handler);
  }

  // ---------- 排名表 ----------

  function renderTable() {
    var box = state.root.querySelector("#sec-table");
    var sectors = (state.data && state.data.sectors) || [];
    if (!sectors.length) {
      box.innerHTML = emptyHTML("暂无板块数据（可能行情数据不足）");
      return;
    }
    var maxAbs = 0;
    sectors.forEach(function (s) {
      if (s.score != null && Math.abs(s.score) > maxAbs) maxAbs = Math.abs(s.score);
    });

    var rows = sectors.map(function (s) {
      var active = s.industry_code === state.selectedCode;
      return '<tr class="sec-row" data-code="' + esc(s.industry_code) + '" data-name="' + esc(s.industry_name) + '" ' +
        'style="cursor:pointer;border-bottom:1px solid #232c38;' + (active ? "background:#243448;" : "") + '">' +
        '<td style="padding:5px 8px;color:#8b98a8;">' + esc(s.rank) + "</td>" +
        '<td style="padding:5px 8px;white-space:nowrap;">' + esc(s.industry_name) +
          ' <span style="color:#8b98a8;font-size:11px;">(' + esc(s.n_members) + ")</span></td>" +
        '<td style="padding:5px 8px;text-align:right;' + scoreBg(s.score, maxAbs) + '">' + nf(s.score, 2) + "</td>" +
        '<td style="padding:5px 8px;text-align:right;">' + Q.fmt.pct(s.ret_5d) + "</td>" +
        '<td style="padding:5px 8px;text-align:right;">' + Q.fmt.pct(s.rel_20d) + "</td>" +
        '<td style="padding:5px 8px;text-align:right;">' + nf(s.flow_ratio, 3) + "</td>" +
        '<td style="padding:5px 8px;text-align:right;">' + esc(s.consec_inflow_days == null ? "-" : s.consec_inflow_days) + "</td>" +
        '<td style="padding:5px 8px;text-align:right;">' + (s.breadth == null ? "-" : (s.breadth * 100).toFixed(0) + "%") + "</td>" +
        "</tr>";
    }).join("");

    box.innerHTML =
      '<div style="overflow-x:auto;">' +
      '<table class="table" style="width:100%;border-collapse:collapse;font-size:13px;">' +
      '<thead><tr style="color:#8b98a8;text-align:left;border-bottom:1px solid #2a3340;">' +
        '<th style="padding:5px 8px;">#</th>' +
        '<th style="padding:5px 8px;">板块</th>' +
        '<th style="padding:5px 8px;text-align:right;">得分</th>' +
        '<th style="padding:5px 8px;text-align:right;">5日涨</th>' +
        '<th style="padding:5px 8px;text-align:right;">20日超额</th>' +
        '<th style="padding:5px 8px;text-align:right;">流入比</th>' +
        '<th style="padding:5px 8px;text-align:right;">连流天</th>' +
        '<th style="padding:5px 8px;text-align:right;">广度</th>' +
      "</tr></thead><tbody>" + rows + "</tbody></table></div>";

    box.querySelectorAll(".sec-row").forEach(function (tr) {
      tr.addEventListener("click", function () {
        state.selectedCode = tr.dataset.code;
        renderTable(); // 重绘高亮
        loadMembers(tr.dataset.code, tr.dataset.name);
      });
      tr.addEventListener("mouseenter", function () { if (tr.dataset.code !== state.selectedCode) tr.style.background = "#20293480"; });
      tr.addEventListener("mouseleave", function () { tr.style.background = tr.dataset.code === state.selectedCode ? "#243448" : ""; });
    });
  }

  // ---------- 前10板块得分历史折线 ----------

  function renderHistory() {
    var box = state.root.querySelector("#sec-hist");
    var hist = (state.data && state.data.score_history) || {};
    var dates = hist.dates || [];
    var seriesMap = hist.series || {};
    var names = Object.keys(seriesMap);
    if (!dates.length || !names.length) {
      box.innerHTML = emptyHTML("无得分历史数据");
      return;
    }
    box.innerHTML = "";
    var palette = ["#e05555", "#f0a94b", "#e8c46b", "#6bd0a8", "#4caf7d",
                   "#5bb1e8", "#4c9aff", "#c77bd8", "#e88a5b", "#8b98a8"];
    var series = names.map(function (name, i) {
      return {
        name: name, type: "line", data: seriesMap[name], symbol: "none",
        lineStyle: { width: 1.4, color: palette[i % palette.length] },
        itemStyle: { color: palette[i % palette.length] }
      };
    });
    state.histChart = Q.chart(box, {
      animation: false,
      tooltip: { trigger: "axis" },
      legend: { top: 0, type: "scroll", textStyle: { color: "#8b98a8", fontSize: 11 } },
      grid: { left: 44, right: 16, top: 30, bottom: 24 },
      xAxis: {
        type: "category", data: dates,
        axisLabel: { color: "#8b98a8" }, axisLine: { lineStyle: { color: "#2a3340" } }
      },
      yAxis: {
        type: "value", scale: true,
        axisLabel: { color: "#8b98a8" }, splitLine: { lineStyle: { color: "#232c38" } }
      },
      series: series
    });
  }

  // ---------- 成员表 ----------

  async function loadMembers(code, name) {
    var box = state.root.querySelector("#sec-members");
    var title = state.root.querySelector("#sec-members-title");
    title.textContent = "成员明细 — " + (name || code);
    box.innerHTML = loadingHTML("加载 " + (name || code) + " 成员…");
    var seq = ++state.loadSeq;
    var members;
    try {
      members = await Q.api("/sectors/" + encodeURIComponent(code) + "/members");
    } catch (e) {
      if (seq !== state.loadSeq) return;
      Q.toast("成员加载失败：" + e.message, "error");
      box.innerHTML = emptyHTML("成员加载失败：" + e.message);
      return;
    }
    if (seq !== state.loadSeq || !state.root.isConnected) return;
    if (!members || !members.length) {
      box.innerHTML = emptyHTML("该板块无成员数据");
      return;
    }
    var rows = members.map(function (m) {
      return '<tr class="sec-mem-row" data-code="' + esc(m.code) + '" style="cursor:pointer;border-bottom:1px solid #232c38;">' +
        '<td style="padding:4px 8px;color:#5bb1e8;white-space:nowrap;">' + esc(m.code) + "</td>" +
        '<td style="padding:4px 8px;white-space:nowrap;">' + esc(m.name || "") + "</td>" +
        '<td style="padding:4px 8px;text-align:right;">' + nf(m.close, 2) + "</td>" +
        '<td style="padding:4px 8px;text-align:right;">' + Q.fmt.pct(m.ret_1d) + "</td>" +
        '<td style="padding:4px 8px;text-align:right;">' + Q.fmt.pct(m.ret_5d) + "</td>" +
        '<td style="padding:4px 8px;text-align:right;">' + Q.fmt.pct(m.ret_20d) + "</td>" +
        '<td style="padding:4px 8px;text-align:right;">' + Q.fmt.amt(m.flow_5d) + "</td>" +
        '<td style="padding:4px 8px;text-align:right;">' + Q.fmt.amt(m.amount_5d) + "</td>" +
        "</tr>";
    }).join("");
    box.innerHTML =
      '<div style="overflow-x:auto;max-height:420px;overflow-y:auto;">' +
      '<table class="table" style="width:100%;border-collapse:collapse;font-size:12px;">' +
      '<thead><tr style="color:#8b98a8;text-align:left;border-bottom:1px solid #2a3340;">' +
        '<th style="padding:4px 8px;">代码</th><th style="padding:4px 8px;">名称</th>' +
        '<th style="padding:4px 8px;text-align:right;">收盘</th>' +
        '<th style="padding:4px 8px;text-align:right;">1日</th>' +
        '<th style="padding:4px 8px;text-align:right;">5日</th>' +
        '<th style="padding:4px 8px;text-align:right;">20日</th>' +
        '<th style="padding:4px 8px;text-align:right;">5日净流</th>' +
        '<th style="padding:4px 8px;text-align:right;">5日成交</th>' +
      "</tr></thead><tbody>" + rows + "</tbody></table></div>";

    // 点击成员 → 跳个股页
    box.querySelectorAll(".sec-mem-row").forEach(function (tr) {
      tr.addEventListener("click", function () {
        Q.navigate("#/stock?code=" + encodeURIComponent(tr.dataset.code));
      });
      tr.addEventListener("mouseenter", function () { tr.style.background = "#243040"; });
      tr.addEventListener("mouseleave", function () { tr.style.background = ""; });
    });
  }

  // ---------- 数据加载 ----------

  async function loadStrength() {
    var root = state.root;
    var tableBox = root.querySelector("#sec-table");
    var histBox = root.querySelector("#sec-hist");
    tableBox.innerHTML = loadingHTML("计算板块强度中（首次可能需要数秒）…");
    histBox.innerHTML = loadingHTML("");
    var seq = ++state.loadSeq;
    try {
      var data = await Q.api("/sectors/strength?window=20");
      if (seq !== state.loadSeq || !root.isConnected) return;
      state.data = data;
    } catch (e) {
      if (seq !== state.loadSeq) return;
      Q.toast("板块强度加载失败：" + e.message, "error");
      tableBox.innerHTML = emptyHTML("板块强度加载失败：" + e.message);
      histBox.innerHTML = emptyHTML("");
      return;
    }

    // mode=board_fallback 提示条
    var banner = root.querySelector("#sec-banner");
    if (state.data && state.data.mode === "board_fallback") {
      banner.style.display = "block";
      banner.innerHTML = "行业成分数据未就绪，当前按板块（主板/创业板/科创板等）聚合。" +
        "可运行 scripts/pull_industry_data.py 拉取行业成分后刷新。";
    } else {
      banner.style.display = "none";
    }

    var asOf = root.querySelector("#sec-asof");
    if (state.data && state.data.as_of) asOf.textContent = "截至 " + state.data.as_of;

    renderTable();
    renderHistory();

    // 默认加载第一名板块成员
    var sectors = (state.data && state.data.sectors) || [];
    if (sectors.length) {
      state.selectedCode = sectors[0].industry_code;
      renderTable();
      loadMembers(sectors[0].industry_code, sectors[0].industry_name);
    }
  }

  // ---------- 挂载 ----------

  function mount(el, params) {
    state.root = el;
    state.data = null;
    state.selectedCode = null;
    state.loadSeq++;
    disposeCharts();

    el.appendChild(Q.el(
      '<div class="sector-page">' +
        '<div id="sec-banner" style="display:none;margin-bottom:12px;padding:8px 14px;border:1px solid #8a6d1f;' +
          'background:rgba(230,200,80,0.12);color:#e8c46b;border-radius:4px;font-size:13px;"></div>' +
        '<div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:8px;">' +
          '<h2 style="margin:0;font-size:16px;">板块强度排名</h2>' +
          '<span id="sec-asof" style="color:#8b98a8;font-size:12px;"></span>' +
        "</div>" +
        '<div style="display:flex;gap:12px;align-items:flex-start;flex-wrap:wrap;">' +
          '<div class="card" style="flex:1.2 1 480px;min-width:0;padding:10px 12px;">' +
            '<div id="sec-table">' + loadingHTML("") + "</div>" +
          "</div>" +
          '<div style="flex:1 1 420px;min-width:0;display:flex;flex-direction:column;gap:12px;">' +
            '<div class="card" style="padding:10px 12px;">' +
              '<h3 style="margin:0 0 6px;font-size:14px;">前10板块得分历史（60日）</h3>' +
              '<div id="sec-hist" style="height:300px;">' + emptyHTML("") + "</div>" +
            "</div>" +
            '<div class="card" style="padding:10px 12px;">' +
              '<h3 id="sec-members-title" style="margin:0 0 6px;font-size:14px;">成员明细</h3>' +
              '<div id="sec-members">' + emptyHTML("点击左侧板块行查看成员") + "</div>" +
            "</div>" +
          "</div>" +
        "</div>" +
      "</div>"
    ));

    bindResize(el);
    loadStrength();
  }

  Q.pages.sector = { title: "板块强势", mount: mount };
})();
