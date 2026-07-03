/* -*- coding: utf-8 -*- */
/*
 * leader.js —— 龙头掘金页（v5扩展，契约：ARCHITECTURE.md 第38节）
 * 双区布局：① 今日龙头（行业排行卡片+展开个股表+战法候选汇总表）
 *          ② 战法回测（月度胜率实证：统计卡/月度柱状/净值/分年度/月度明细/历史结果）
 * 依赖 common.js 的 window.Q 契约接口。
 * 接口：GET /api/leader/today、GET /api/leader/industry/{code}/stocks、
 *       POST /api/leader/backtest、GET /api/leader/results、GET /api/leader/results/{id}
 */
(function () {
  "use strict";

  var UP = "#e2504c", DOWN = "#35b47e";       // A股：涨红跌绿
  var BENCH_COLOR = "#7a8699";
  var BAR_COLORS = ["#e2504c", "#4c9aff", "#e8a838", "#8b7cf6", "#38bdf0"];
  var AXIS_LABEL = { color: "#8b98a8" };
  var SPLIT_LINE = { lineStyle: { color: "#232c38" } };

  // q-tip 统一文案（v3契约§24风格，本页专属指标自拟）
  var TIP = {
    win_rate_m: "月胜率：历史上每月按此法选股并持有一个月，收益为正的月份占比。>50%说明策略月度赚钱概率占优",
    excess_win_rate: "超额月胜率：月收益跑赢基准的月份占比，剔除大盘普涨普跌的影响，比绝对胜率更能说明选股能力",
    avg_month_ret: "平均月收益：全部回测月份收益的算术平均（已扣双边成本）",
    avg_excess: "平均月超额：每月收益减基准月收益后的均值",
    ann_ret: "年化收益率：月度净值按复利折算的年化（(期末净值)^(12/月数)-1）",
    ann_excess: "年化超额：策略年化收益 − 基准年化收益",
    max_dd: "最大回撤：月度净值从峰值的最大跌幅（月度口径，日内回撤会更深）",
    ind_score: "行业龙头分：近5日涨停家数/20日超额/资金流强度/新高占比/5日涨幅的横截面zscore加权(0.3/0.25/0.2/0.15/0.1)",
    stk_score: "个股龙头分：行业内20日涨幅分位0.3 + 近10日涨停次数0.25 + 5日量能占比分位0.2 + 创60日新高0.15 + 行业内超额分位0.1"
  };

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

  function tagBadge(t) {
    var colors = {
      "行业第1": "#e2504c",
      "20日涨幅行业前5%": "#e8a838",
      "近10日3次涨停": "#8b7cf6",
      "创60日新高": "#4c9aff"
    };
    var c = colors[t] || "#7a8699";
    return '<span style="display:inline-block;padding:1px 7px;margin:1px 3px 1px 0;border-radius:9px;' +
      "font-size:11px;color:" + c + ";border:1px solid " + c + "55;background:" + c + "18;\">" + esc(t) + "</span>";
  }

  function streakBadge(n) {
    if (!n || n <= 0) return '<span class="dim">-</span>';
    return '<span style="display:inline-block;min-width:34px;text-align:center;padding:1px 6px;border-radius:9px;' +
      'font-size:11px;color:#e2504c;border:1px solid #e2504c66;background:#e2504c1a;">' + n + "连板</span>";
  }

  // ---------- 页面状态 ----------

  var state = { root: null, charts: [], running: false, loadSeq: 0, today: null };

  function disposeCharts() {
    state.charts.forEach(function (c) { try { c.dispose(); } catch (e) { /* 忽略 */ } });
    state.charts = [];
  }

  function addChart(dom, option) {
    var c = Q.chart(dom, option);
    if (c) state.charts.push(c);
    return c;
  }

  function bindStockLinks(box) {
    box.querySelectorAll("[data-code]").forEach(function (tr) {
      tr.addEventListener("click", function () {
        Q.navigate("#/stock?code=" + encodeURIComponent(tr.dataset.code));
      });
      tr.addEventListener("mouseenter", function () { tr.style.background = "#243040"; });
      tr.addEventListener("mouseleave", function () { tr.style.background = ""; });
    });
  }

  // =====================================================================
  // ① 今日龙头
  // =====================================================================

  async function loadToday() {
    var box = state.root.querySelector("#ld-today");
    var seq = ++state.loadSeq;
    box.innerHTML = loadingHTML("识别龙头行业与龙头股（首次访问需构建全历史矩阵，约10-20秒）…");
    try {
      var res = await Q.api("/leader/today?top_ind=5&top_stock=3");
      if (seq !== state.loadSeq || !box.isConnected) return;
      state.today = res;
      renderToday(res);
    } catch (e) {
      if (seq !== state.loadSeq) return;
      Q.toast("今日龙头加载失败：" + e.message, "error");
      box.innerHTML = emptyHTML("今日龙头加载失败：" + e.message);
    }
  }

  function renderToday(res) {
    var box = state.root.querySelector("#ld-today");
    if (!res || !res.industries || !res.industries.length) {
      box.innerHTML = emptyHTML("暂无龙头行业数据（行业成分或行情数据不足）");
      return;
    }
    var fallbackNote = res.mode === "board_fallback"
      ? '<span style="color:#e8a838;font-size:12px;margin-left:10px;">⚠ 行业成分数据未就绪，当前按板块聚合</span>' : "";

    box.innerHTML =
      '<div style="display:flex;align-items:baseline;gap:10px;flex-wrap:wrap;margin-bottom:8px;">' +
        '<h2 style="margin:0;font-size:16px;">今日龙头</h2>' +
        '<span style="font-size:12px;color:#8b98a8;">截至 ' + esc(res.as_of || "-") + "</span>" + fallbackNote +
      "</div>" +
      '<div class="card" style="padding:10px 12px;margin-bottom:12px;">' +
        '<h3 style="margin:2px 4px 8px;font-size:14px;">战法候选（前3龙头行业 × 前3龙头股）' + tipHTML(TIP.stk_score) + "</h3>" +
        '<div id="ld-flat"></div>' +
        '<div style="font-size:11px;color:#8b98a8;margin-top:8px;">' +
          "候选 = 历史规律筛选，胜率见下方回测，不构成投资建议。涨停按板别阈值(9.8%/19.8%/29%)近似判定，不要求收盘封板。" +
        "</div>" +
      "</div>" +
      '<h3 style="margin:0 0 8px;font-size:14px;">龙头行业排行（点击行业卡片展开该行业前10龙头股）' + tipHTML(TIP.ind_score) + "</h3>" +
      '<div id="ld-inds" style="display:flex;gap:10px;flex-wrap:wrap;margin-bottom:6px;"></div>' +
      '<div id="ld-ind-stocks"></div>';

    renderFlatTable(res);
    renderIndustryCards(res);
  }

  function renderFlatTable(res) {
    var box = state.root.querySelector("#ld-flat");
    var flat = (res.flat || []).filter(function (f) { return f.ind_rank <= 3; });
    if (!flat.length) { box.innerHTML = emptyHTML("无候选"); return; }
    var rows = flat.map(function (f) {
      return '<tr data-code="' + esc(f.code) + '" style="cursor:pointer;">' +
        '<td style="padding:4px 8px;">' + esc(f.industry_name) + ' <span class="dim" style="font-size:11px;">行业#' + esc(f.ind_rank) + "</span></td>" +
        '<td style="padding:4px 8px;color:#5bb1e8;">' + esc(f.code) + "</td>" +
        '<td style="padding:4px 8px;">' + esc(f.name || "") + "</td>" +
        '<td style="padding:4px 8px;text-align:center;">#' + esc(f.stock_rank) + "</td>" +
        '<td style="padding:4px 8px;text-align:right;">' + nf(f.score, 3) + "</td>" +
        '<td style="padding:4px 8px;text-align:right;">' + nf(f.close, 2) + "</td>" +
        '<td style="padding:4px 8px;text-align:right;">' + Q.fmt.pct(f.ret_20d) + "</td>" +
        '<td style="padding:4px 8px;text-align:center;">' + streakBadge(f.streak) + "</td>" +
        '<td style="padding:4px 8px;">' + (f.reason_tags || []).map(tagBadge).join("") + "</td></tr>";
    }).join("");
    box.innerHTML = '<div style="overflow-x:auto;"><table class="table" style="width:100%;border-collapse:collapse;font-size:12px;">' +
      '<thead><tr style="color:#8b98a8;text-align:left;border-bottom:1px solid #2a3340;">' +
      "<th style='padding:4px 8px;'>行业</th><th style='padding:4px 8px;'>代码</th><th style='padding:4px 8px;'>名称</th>" +
      "<th style='padding:4px 8px;text-align:center;'>行业内名次</th><th style='padding:4px 8px;text-align:right;'>龙头分</th>" +
      "<th style='padding:4px 8px;text-align:right;'>现价</th><th style='padding:4px 8px;text-align:right;'>20日涨幅</th>" +
      "<th style='padding:4px 8px;text-align:center;'>连板</th><th style='padding:4px 8px;'>入选理由</th></tr></thead>" +
      "<tbody>" + rows + "</tbody></table></div>";
    bindStockLinks(box);
  }

  function renderIndustryCards(res) {
    var box = state.root.querySelector("#ld-inds");
    var inds = res.industries || [];
    // 组件小柱状：按展示行业内的最大绝对值归一
    var comps = [
      { key: "limit_up_count_5d", label: "5日涨停家数", fmt: function (v) { return v == null ? "-" : String(v); } },
      { key: "rel_20d", label: "20日超额", fmt: function (v) { return pctPlain(v); } },
      { key: "flow_ratio", label: "资金流强度", fmt: function (v) { return nf(v, 3); } },
      { key: "newhigh_ratio", label: "新高占比", fmt: function (v) { return pctPlain(v); } },
      { key: "ret_5d", label: "5日涨幅", fmt: function (v) { return pctPlain(v); } }
    ];
    var maxAbs = {};
    comps.forEach(function (c) {
      var m = 0;
      inds.forEach(function (d) { var v = Math.abs(d[c.key] || 0); if (v > m) m = v; });
      maxAbs[c.key] = m || 1;
    });

    box.innerHTML = inds.map(function (d, i) {
      var bars = comps.map(function (c, j) {
        var v = d[c.key];
        var w = Math.round(Math.min(Math.abs(v || 0) / maxAbs[c.key], 1) * 100);
        return '<div style="display:flex;align-items:center;gap:6px;font-size:11px;margin:2px 0;">' +
          '<span style="width:72px;color:#8b98a8;flex:none;">' + c.label + "</span>" +
          '<div style="flex:1;height:7px;background:#141b24;border-radius:4px;overflow:hidden;">' +
            '<div style="width:' + w + "%;height:100%;background:" + BAR_COLORS[j % BAR_COLORS.length] + 'aa;"></div></div>' +
          '<span style="width:52px;text-align:right;flex:none;">' + c.fmt(v) + "</span></div>";
      }).join("");
      return '<div class="card ld-ind-card" data-ind="' + esc(d.industry_code) + '" data-name="' + esc(d.industry_name) + '"' +
        ' style="flex:1 1 240px;min-width:220px;max-width:340px;padding:10px 12px;cursor:pointer;">' +
        '<div style="display:flex;align-items:baseline;gap:8px;">' +
          '<span style="display:inline-block;min-width:22px;text-align:center;border-radius:50%;font-size:12px;' +
            "background:" + (i < 3 ? "#e2504c" : "#3a4656") + ';color:#fff;">' + d.rank + "</span>" +
          '<b style="font-size:14px;color:#d8dee6;">' + esc(d.industry_name) + "</b>" +
          '<span style="margin-left:auto;font-size:15px;color:' + (d.score >= 0 ? UP : DOWN) + ';">' + nf(d.score, 3) + "</span>" +
        "</div>" +
        '<div style="font-size:11px;color:#8b98a8;margin:3px 0 6px;">成员 ' + esc(d.n_members) + " 只 · 20日涨幅 " + pctPlain(d.ret_20d) + "</div>" +
        bars +
        "</div>";
    }).join("");

    box.querySelectorAll(".ld-ind-card").forEach(function (card) {
      card.addEventListener("click", function () {
        expandIndustry(card.dataset.ind, card.dataset.name);
      });
    });
  }

  async function expandIndustry(indCode, indName) {
    var box = state.root.querySelector("#ld-ind-stocks");
    var seq = ++state.loadSeq;
    box.innerHTML = loadingHTML("加载「" + indName + "」龙头股…");
    try {
      var res = await Q.api("/leader/industry/" + encodeURIComponent(indCode) + "/stocks?top=10");
      if (seq !== state.loadSeq || !box.isConnected) return;
      var stocks = res.stocks || [];
      if (!stocks.length) { box.innerHTML = emptyHTML("该行业暂无有效个股数据"); return; }
      var rows = stocks.map(function (s) {
        var tags = [];
        if (s.rank === 1) tags.push("行业第1");
        if (s.ret_20d_qtile != null && s.ret_20d_qtile >= 0.95) tags.push("20日涨幅行业前5%");
        if ((s.limit_cnt_10d || 0) >= 3) tags.push("近10日3次涨停");
        if (s.is_newhigh) tags.push("创60日新高");
        return '<tr data-code="' + esc(s.code) + '" style="cursor:pointer;">' +
          '<td style="padding:4px 8px;text-align:center;">' + s.rank + "</td>" +
          '<td style="padding:4px 8px;color:#5bb1e8;">' + esc(s.code) + "</td>" +
          '<td style="padding:4px 8px;">' + esc(s.name || "") + "</td>" +
          '<td style="padding:4px 8px;text-align:right;"><b>' + nf(s.score, 3) + "</b></td>" +
          '<td style="padding:4px 8px;text-align:right;">' + nf(s.close, 2) + "</td>" +
          '<td style="padding:4px 8px;text-align:right;">' + Q.fmt.pct(s.ret_20d) + "</td>" +
          '<td style="padding:4px 8px;text-align:right;">' + pctPlain(s.ret_20d_qtile, 0) + "</td>" +
          '<td style="padding:4px 8px;text-align:center;">' + (s.limit_cnt_10d || 0) + "</td>" +
          '<td style="padding:4px 8px;text-align:right;">' + pctPlain(s.amt_share_qtile, 0) + "</td>" +
          '<td style="padding:4px 8px;text-align:center;">' + (s.is_newhigh ? '<span class="up">是</span>' : '<span class="dim">否</span>') + "</td>" +
          '<td style="padding:4px 8px;text-align:center;">' + streakBadge(s.streak) + "</td>" +
          '<td style="padding:4px 8px;">' + tags.map(tagBadge).join("") + "</td></tr>";
      }).join("");
      box.innerHTML = '<div class="card" style="padding:10px 12px;margin-bottom:8px;">' +
        '<h3 style="margin:2px 4px 8px;font-size:14px;">「' + esc(indName) + "」龙头股 top10（点击行看个股）</h3>" +
        '<div style="overflow-x:auto;"><table class="table" style="width:100%;border-collapse:collapse;font-size:12px;">' +
        '<thead><tr style="color:#8b98a8;text-align:left;border-bottom:1px solid #2a3340;">' +
        "<th style='padding:4px 8px;text-align:center;'>名次</th><th style='padding:4px 8px;'>代码</th><th style='padding:4px 8px;'>名称</th>" +
        "<th style='padding:4px 8px;text-align:right;'>龙头分</th><th style='padding:4px 8px;text-align:right;'>现价</th>" +
        "<th style='padding:4px 8px;text-align:right;'>20日涨幅</th><th style='padding:4px 8px;text-align:right;'>涨幅分位</th>" +
        "<th style='padding:4px 8px;text-align:center;'>10日涨停</th><th style='padding:4px 8px;text-align:right;'>量能分位</th>" +
        "<th style='padding:4px 8px;text-align:center;'>60日新高</th><th style='padding:4px 8px;text-align:center;'>连板</th>" +
        "<th style='padding:4px 8px;'>标签</th></tr></thead>" +
        "<tbody>" + rows + "</tbody></table></div></div>";
      bindStockLinks(box);
      box.scrollIntoView({ behavior: "smooth", block: "nearest" });
    } catch (e) {
      if (seq !== state.loadSeq) return;
      Q.toast("龙头股加载失败：" + e.message, "error");
      box.innerHTML = emptyHTML("龙头股加载失败：" + e.message);
    }
  }

  // =====================================================================
  // ② 战法回测
  // =====================================================================

  async function refreshHistory(selectId) {
    var sel = state.root.querySelector("#ld-hist");
    if (!sel) return;
    try {
      var list = await Q.api("/leader/results");
      var opts = ['<option value="">— 历史结果 —</option>'];
      (list || []).forEach(function (r) {
        var label = (r.id || "") + "  月胜率=" + pctPlain(r.win_rate, 0) +
          " 超额胜率=" + pctPlain(r.excess_win_rate, 0) + " 年化=" + pctPlain(r.ann_ret);
        opts.push('<option value="' + esc(r.id) + '"' + (r.id === selectId ? " selected" : "") + ">" + esc(label) + "</option>");
      });
      sel.innerHTML = opts.join("");
    } catch (e) {
      Q.toast("历史结果加载失败：" + e.message, "error");
    }
  }

  async function loadHistoryResult(rid) {
    if (!rid) return;
    var box = state.root.querySelector("#ld-bt-result");
    var seq = ++state.loadSeq;
    box.innerHTML = loadingHTML("加载历史结果 " + rid + " …");
    try {
      var res = await Q.api("/leader/results/" + encodeURIComponent(rid));
      if (seq !== state.loadSeq) return;
      renderBacktest(res);
    } catch (e) {
      if (seq !== state.loadSeq) return;
      Q.toast("加载失败：" + e.message, "error");
      box.innerHTML = emptyHTML("历史结果加载失败：" + e.message);
    }
  }

  async function runBacktest() {
    if (state.running) return;
    var root = state.root;
    var val = function (id) { return root.querySelector(id).value.trim(); };
    var payload = {
      start: val("#ld-start") || null,
      end: val("#ld-end") || null,
      top_ind: parseInt(val("#ld-topind"), 10) || 3,
      top_stock: parseInt(val("#ld-topstk"), 10) || 3,
      cost_bps: val("#ld-cost") === "" ? 30 : parseFloat(val("#ld-cost"))
    };
    if (isNaN(payload.cost_bps)) payload.cost_bps = 30;

    var btn = root.querySelector("#ld-run");
    var box = root.querySelector("#ld-bt-result");
    state.running = true;
    btn.disabled = true;
    btn.textContent = "回测运行中…";
    var seq = ++state.loadSeq;
    box.innerHTML = loadingHTML("月度胜率回测运行中：逐月用截至上月末数据选股→月首开盘买入→月末收盘卖出，" +
      "全历史约160个月，预计30-60秒，请耐心等待…");
    try {
      var res = await Q.api("/leader/backtest", { method: "POST", body: payload });
      if (seq === state.loadSeq) renderBacktest(res);
      Q.toast("龙头战法回测完成：" + (res && res.id ? res.id : ""), "success");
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

  function statCard(label, valueHtml, tip) {
    return '<div class="card" style="flex:1 1 120px;padding:10px 12px;text-align:center;min-width:110px;">' +
      '<div style="font-size:12px;color:#8b98a8;">' + esc(label) + tipHTML(tip) + "</div>" +
      '<div style="font-size:18px;margin-top:4px;">' + valueHtml + "</div></div>";
  }

  function renderBacktest(res) {
    var box = state.root.querySelector("#ld-bt-result");
    disposeCharts();
    if (!res || !res.months || !res.months.length) {
      box.innerHTML = emptyHTML("回测结果为空（区间内无可交易月份或数据不足）");
      return;
    }
    var st = res.stats || {};
    var p = res.params || {};
    var pctHtml = function (v) { return v == null || isNaN(v) ? "-" : Q.fmt.pct(v); };

    box.innerHTML =
      '<div style="font-size:12px;color:#8b98a8;margin:4px 0 10px;">' +
        esc(res.id || "") + " · " + esc(res.run_at || "") +
        " · " + esc(st.n_months || 0) + " 个月" +
        " · top_ind=" + esc(p.top_ind) + " × top_stock=" + esc(p.top_stock) +
        " · 双边成本" + esc(p.cost_bps) + "bps · 基准：" + esc(res.benchmark_label || "等权基准(全市场)") +
        (p.mode === "board_fallback" ? ' · <span style="color:#e8a838;">按板块聚合(行业数据缺失)</span>' : "") +
      "</div>" +
      '<div style="display:flex;gap:10px;flex-wrap:wrap;margin-bottom:12px;" id="ld-bt-stats"></div>' +
      '<div style="display:flex;gap:12px;flex-wrap:wrap;margin-bottom:12px;">' +
        '<div class="card" style="flex:1 1 460px;padding:8px;"><h3 style="margin:2px 4px 6px;font-size:14px;">月度收益（正红负绿，折线=基准月收益）</h3>' +
          '<div id="ld-month-chart" style="height:280px;"></div></div>' +
        '<div class="card" style="flex:1 1 460px;padding:8px;"><h3 style="margin:2px 4px 6px;font-size:14px;">累计净值 vs 基准（月度）</h3>' +
          '<div id="ld-nav-chart" style="height:280px;"></div></div>' +
      "</div>" +
      '<div style="display:flex;gap:12px;flex-wrap:wrap;margin-bottom:12px;">' +
        '<div class="card" style="flex:1 1 320px;padding:8px;overflow-x:auto;"><h3 style="margin:2px 4px 6px;font-size:14px;">分年度统计</h3><div id="ld-yearly"></div></div>' +
        '<div class="card" style="flex:2 1 480px;padding:8px;overflow-x:auto;"><h3 style="margin:2px 4px 6px;font-size:14px;">月度明细（点击月份行展开当月选股）</h3><div id="ld-months"></div></div>' +
      "</div>" +
      '<div style="font-size:11px;color:#8b98a8;margin-top:4px;">' +
        "口径说明：信号=上月末数据；月首开盘买入（开盘涨停/停牌顺延该行业下一名候选）；月末收盘卖出；" +
        "个股收益扣双边成本；基准月收益按日收益复利（含月首隔夜跳空，与策略开盘买入口径有微小差异）。" +
        "历史胜率不代表未来，不构成投资建议。" +
      "</div>";

    var bw = st.best_month || {}, ww = st.worst_month || {};
    state.root.querySelector("#ld-bt-stats").innerHTML =
      statCard("月胜率", st.win_rate == null ? "-" : pctPlain(st.win_rate, 1), TIP.win_rate_m) +
      statCard("超额月胜率", st.excess_win_rate == null ? "-" : pctPlain(st.excess_win_rate, 1), TIP.excess_win_rate) +
      statCard("平均月收益", pctHtml(st.avg_month_ret), TIP.avg_month_ret) +
      statCard("平均月超额", pctHtml(st.avg_excess), TIP.avg_excess) +
      statCard("年化收益", pctHtml(st.ann_ret), TIP.ann_ret) +
      statCard("年化超额", pctHtml(st.ann_excess), TIP.ann_excess) +
      statCard("最大回撤", pctHtml(st.max_dd), TIP.max_dd) +
      statCard("最佳月 " + esc(bw.month || ""), pctHtml(bw.ret)) +
      statCard("最差月 " + esc(ww.month || ""), pctHtml(ww.ret));

    renderMonthChart(res);
    renderNavChart(res);
    renderYearlyTable(res);
    renderMonthsTable(res);
  }

  function renderMonthChart(res) {
    var dom = state.root.querySelector("#ld-month-chart");
    var months = res.months || [];
    var x = months.map(function (m) { return m.month; });
    var bars = months.map(function (m) {
      var v = m.ret == null ? 0 : m.ret;
      return { value: +(v * 100).toFixed(3), itemStyle: { color: v >= 0 ? UP : DOWN } };
    });
    var bench = months.map(function (m) { return m.bench_ret == null ? null : +(m.bench_ret * 100).toFixed(3); });
    addChart(dom, {
      animation: false,
      tooltip: {
        trigger: "axis",
        valueFormatter: function (v) { return v == null ? "-" : v.toFixed(2) + "%"; }
      },
      legend: { top: 0, data: ["策略月收益", "基准月收益"], textStyle: { color: "#8b98a8" } },
      grid: { left: 48, right: 16, top: 30, bottom: 42 },
      xAxis: { type: "category", data: x, axisLabel: AXIS_LABEL },
      yAxis: {
        type: "value", splitLine: SPLIT_LINE,
        axisLabel: { color: "#8b98a8", formatter: "{value}%" }
      },
      dataZoom: [
        { type: "inside" },
        { type: "slider", bottom: 4, height: 14, borderColor: "#2a3340", textStyle: { color: "#8b98a8" } }
      ],
      series: [
        { name: "策略月收益", type: "bar", data: bars, barMaxWidth: 12 },
        { name: "基准月收益", type: "line", data: bench, symbol: "none", lineStyle: { width: 1.2, color: BENCH_COLOR }, itemStyle: { color: BENCH_COLOR } }
      ]
    });
  }

  function renderNavChart(res) {
    var dom = state.root.querySelector("#ld-nav-chart");
    var nav = res.nav || {};
    var benchName = res.benchmark_label || "基准";
    addChart(dom, {
      animation: false,
      tooltip: { trigger: "axis" },
      legend: { top: 0, data: ["龙头战法", benchName], textStyle: { color: "#8b98a8" } },
      grid: { left: 52, right: 16, top: 30, bottom: 42 },
      xAxis: { type: "category", data: nav.months || [], axisLabel: AXIS_LABEL },
      yAxis: { type: "value", scale: true, splitLine: SPLIT_LINE, axisLabel: AXIS_LABEL },
      dataZoom: [
        { type: "inside" },
        { type: "slider", bottom: 4, height: 14, borderColor: "#2a3340", textStyle: { color: "#8b98a8" } }
      ],
      series: [
        { name: "龙头战法", type: "line", data: nav.strategy || [], symbol: "none", lineStyle: { width: 2, color: UP }, itemStyle: { color: UP }, z: 5 },
        { name: benchName, type: "line", data: nav.benchmark || [], symbol: "none", lineStyle: { width: 1.2, color: BENCH_COLOR }, itemStyle: { color: BENCH_COLOR } }
      ]
    });
  }

  function renderYearlyTable(res) {
    var box = state.root.querySelector("#ld-yearly");
    var yearly = res.yearly || [];
    if (!yearly.length) { box.innerHTML = emptyHTML("无分年度数据"); return; }
    var rows = yearly.map(function (y) {
      return "<tr>" +
        '<td style="padding:4px 10px;">' + esc(y.year) + ' <span class="dim" style="font-size:11px;">(' + esc(y.n_months) + "月)</span></td>" +
        '<td style="padding:4px 10px;">' + (y.win_rate == null ? "-" : pctPlain(y.win_rate, 0)) + "</td>" +
        '<td style="padding:4px 10px;">' + (y.avg_month_ret == null ? "-" : Q.fmt.pct(y.avg_month_ret)) + "</td>" +
        '<td style="padding:4px 10px;">' + (y.excess == null ? "-" : Q.fmt.pct(y.excess)) + "</td></tr>";
    }).join("");
    box.innerHTML = '<table class="table" style="width:100%;border-collapse:collapse;font-size:13px;">' +
      '<thead><tr style="color:#8b98a8;text-align:left;border-bottom:1px solid #2a3340;">' +
      '<th style="padding:4px 10px;">年份</th><th style="padding:4px 10px;">月胜率</th>' +
      '<th style="padding:4px 10px;">平均月收益</th><th style="padding:4px 10px;">年度超额</th></tr></thead>' +
      "<tbody>" + rows + "</tbody></table>";
  }

  function renderMonthsTable(res) {
    var box = state.root.querySelector("#ld-months");
    var months = (res.months || []).slice().reverse();   // 最近月份在前
    if (!months.length) { box.innerHTML = emptyHTML("无月度明细"); return; }
    var rows = months.map(function (m, i) {
      var stocks = m.stocks || [];
      var detail = stocks.length
        ? stocks.map(function (s) {
            return '<span class="ld-mstk" data-code="' + esc(s.code) + '" style="display:inline-block;margin:2px 10px 2px 0;cursor:pointer;">' +
              '<span style="color:#5bb1e8;">' + esc(s.code) + "</span> " + esc(s.name || "") +
              ' <span class="dim" style="font-size:11px;">' + esc(s.industry_name || "") + "</span> " +
              Q.fmt.pct(s.ret) + "</span>";
          }).join("")
        : '<span class="dim">当月无可买入候选（全部涨停/停牌顺延失败）</span>';
      return '<tr class="ld-mrow" data-i="' + i + '" style="cursor:pointer;border-bottom:1px solid #1e2733;">' +
          '<td style="padding:4px 10px;">' + esc(m.month) + ' <span class="dim" style="font-size:11px;">▾</span></td>' +
          '<td style="padding:4px 10px;">' + Q.fmt.pct(m.ret) + "</td>" +
          '<td style="padding:4px 10px;">' + Q.fmt.pct(m.bench_ret) + "</td>" +
          '<td style="padding:4px 10px;">' + Q.fmt.pct(m.excess) + "</td>" +
          '<td style="padding:4px 10px;text-align:center;">' + (m.win ? '<span class="up">胜</span>' : '<span class="down">负</span>') + "</td>" +
          '<td style="padding:4px 10px;text-align:center;">' + (m.excess_win ? '<span class="up">胜</span>' : '<span class="down">负</span>') + "</td>" +
          '<td style="padding:4px 10px;text-align:center;">' + stocks.length + "</td></tr>" +
        '<tr class="ld-mdetail" data-i="' + i + '" style="display:none;background:#141b24;">' +
          '<td colspan="7" style="padding:6px 14px;font-size:12px;">' + detail + "</td></tr>";
    }).join("");
    box.innerHTML = '<div style="max-height:460px;overflow:auto;">' +
      '<table class="table" style="width:100%;border-collapse:collapse;font-size:12px;">' +
      '<thead><tr style="color:#8b98a8;text-align:left;border-bottom:1px solid #2a3340;">' +
      "<th style='padding:4px 10px;'>月份</th><th style='padding:4px 10px;'>策略收益</th><th style='padding:4px 10px;'>基准</th>" +
      "<th style='padding:4px 10px;'>超额</th><th style='padding:4px 10px;text-align:center;'>绝对</th>" +
      "<th style='padding:4px 10px;text-align:center;'>超额</th><th style='padding:4px 10px;text-align:center;'>选股数</th></tr></thead>" +
      "<tbody>" + rows + "</tbody></table></div>";
    box.querySelectorAll(".ld-mrow").forEach(function (tr) {
      tr.addEventListener("click", function () {
        var d = box.querySelector('.ld-mdetail[data-i="' + tr.dataset.i + '"]');
        if (d) d.style.display = d.style.display === "none" ? "" : "none";
      });
    });
    box.querySelectorAll(".ld-mstk").forEach(function (sp) {
      sp.addEventListener("click", function (ev) {
        ev.stopPropagation();
        Q.navigate("#/stock?code=" + encodeURIComponent(sp.dataset.code));
      });
    });
  }

  // =====================================================================
  // 挂载
  // =====================================================================

  function mount(el, params) {
    params = params || {};
    state.root = el;
    state.loadSeq++;
    disposeCharts();

    el.appendChild(Q.el(
      '<div class="leader-page">' +
        '<div id="ld-today" style="margin-bottom:18px;"></div>' +
        '<div style="display:flex;align-items:baseline;gap:10px;margin-bottom:8px;">' +
          '<h2 style="margin:0;font-size:16px;">战法回测（月度胜率实证）</h2>' +
          '<span style="font-size:12px;color:#8b98a8;">"大概率上涨"由历史胜率回答，而非承诺</span>' +
        "</div>" +
        '<div class="card" style="padding:10px 14px;margin-bottom:12px;display:flex;gap:12px;flex-wrap:wrap;align-items:flex-end;">' +
          '<label style="font-size:12px;color:#8b98a8;">龙头行业数<br>' +
            '<input id="ld-topind" type="number" value="3" min="1" max="10" style="width:70px;"></label>' +
          '<label style="font-size:12px;color:#8b98a8;">每行业股数<br>' +
            '<input id="ld-topstk" type="number" value="3" min="1" max="10" style="width:70px;"></label>' +
          '<label style="font-size:12px;color:#8b98a8;">开始<br>' +
            '<input id="ld-start" placeholder="留空=全历史2013" style="width:120px;"></label>' +
          '<label style="font-size:12px;color:#8b98a8;">结束<br>' +
            '<input id="ld-end" placeholder="留空至今" style="width:100px;"></label>' +
          '<label style="font-size:12px;color:#8b98a8;">双边成本bps<br>' +
            '<input id="ld-cost" type="number" value="30" min="0" step="5" style="width:80px;"></label>' +
          '<button class="btn" id="ld-run" style="padding:6px 18px;">运行回测</button>' +
          '<span style="font-size:11px;color:#8b98a8;">全历史约160个月，需30-60秒</span>' +
          '<label style="font-size:12px;color:#8b98a8;margin-left:auto;">历史结果<br>' +
            '<select id="ld-hist" style="max-width:360px;"><option value="">— 历史结果 —</option></select></label>' +
        "</div>" +
        '<div id="ld-bt-result">' + emptyHTML("设置参数并运行回测，或从历史结果中选择") + "</div>" +
      "</div>"
    ));

    el.querySelector("#ld-run").addEventListener("click", runBacktest);
    el.querySelector("#ld-hist").addEventListener("change", function (ev) {
      if (ev.target.value) loadHistoryResult(ev.target.value);
    });

    loadToday();
    refreshHistory(params.result || null);
    if (params.result) loadHistoryResult(params.result);
  }

  Q.pages.leader = { title: "龙头掘金", mount: mount };
})();
