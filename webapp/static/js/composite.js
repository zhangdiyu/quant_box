/* -*- coding: utf-8 -*- */
/*
 * composite.js —— 多因子合成页（ARCHITECTURE.md 第30节契约）
 * 依赖 common.js 的 window.Q 工具集（Q.api / Q.el / Q.toast / Q.pages / Q.navigate）。
 * 接口：GET /api/factors、GET /api/composite/corr、POST /api/composite/build、
 *       GET /api/composite/list、DELETE /api/composite/{name}
 */
(function () {
  "use strict";

  var UP_RGB = "224,85,85";    // 正相关（红）
  var DOWN_RGB = "76,175,125"; // 负相关（绿）
  var WARN_ABS = 0.7;          // |r|>0.7 高亮警示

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
    return '<div class="loading" style="display:flex;align-items:center;justify-content:center;gap:10px;padding:32px;color:#8b98a8;">' +
      '<div class="spinner"></div><span>' + esc(msg || "加载中…") + "</span></div>";
  }

  function emptyHTML(msg) {
    return '<div class="empty" style="padding:22px;text-align:center;color:#8b98a8;">' + esc(msg || "暂无数据") + "</div>";
  }

  function corrCellStyle(r, isDiag) {
    if (r == null || isNaN(r)) return "color:#8b98a8;";
    var alpha = Math.min(1, Math.abs(r)) * (isDiag ? 0.18 : 0.5);
    var rgb = r >= 0 ? UP_RGB : DOWN_RGB;
    var css = "background:rgba(" + rgb + "," + alpha.toFixed(3) + ");";
    if (!isDiag && Math.abs(r) > WARN_ABS) {
      css += "box-shadow:inset 0 0 0 2px #e8a838;font-weight:700;color:#ffd98a;";
    }
    return css;
  }

  // ---------- 页面状态 ----------

  var state = {
    root: null,
    factors: [],      // /api/factors 结果
    loadSeq: 0
  };

  function selectedNames() {
    var names = [];
    state.root.querySelectorAll(".cmp-fbox:checked").forEach(function (cb) {
      names.push(cb.value);
    });
    return names;
  }

  function updateCount() {
    var span = state.root.querySelector("#cmp-selcount");
    if (span) span.textContent = "已选 " + selectedNames().length + " 个";
  }

  // ---------- 因子多选器（按 category 分组 checkbox） ----------

  function renderFactorPicker() {
    var box = state.root.querySelector("#cmp-factors");
    if (!state.factors.length) {
      box.innerHTML = emptyHTML("无可用因子");
      return;
    }
    var groups = {};
    state.factors.forEach(function (f) {
      var cat = f.category || "custom";
      (groups[cat] = groups[cat] || []).push(f);
    });
    var html = Object.keys(groups).sort().map(function (cat) {
      var items = groups[cat].map(function (f) {
        return '<label style="display:flex;gap:6px;align-items:baseline;padding:2px 0;cursor:pointer;" title="' + esc(f.description || "") + '">' +
          '<input type="checkbox" class="cmp-fbox" value="' + esc(f.name) + '">' +
          '<span style="white-space:nowrap;">' + esc(f.name) + "</span>" +
          '<span style="color:#8b98a8;font-size:11px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">' + esc(f.description || "") + "</span>" +
          "</label>";
      }).join("");
      return '<details open style="margin-bottom:6px;">' +
        '<summary style="cursor:pointer;color:#5bb1e8;font-size:13px;padding:3px 0;">' + esc(cat) +
          ' <span style="color:#8b98a8;">(' + groups[cat].length + ")</span></summary>" +
        '<div style="padding-left:14px;font-size:12px;">' + items + "</div></details>";
    }).join("");
    box.innerHTML = html;
    box.querySelectorAll(".cmp-fbox").forEach(function (cb) {
      cb.addEventListener("change", updateCount);
    });
    updateCount();
  }

  async function loadFactors() {
    var box = state.root.querySelector("#cmp-factors");
    box.innerHTML = loadingHTML("加载因子列表…");
    var seq = ++state.loadSeq;
    try {
      var factors = await Q.api("/factors");
      if (seq !== state.loadSeq || !state.root.isConnected) return;
      state.factors = factors || [];
      renderFactorPicker();
    } catch (e) {
      if (seq !== state.loadSeq) return;
      Q.toast("因子列表加载失败：" + e.message, "error");
      box.innerHTML = emptyHTML("因子列表加载失败：" + e.message);
    }
  }

  // ---------- 相关性矩阵 ----------

  async function runCorr() {
    var names = selectedNames();
    var box = state.root.querySelector("#cmp-corr");
    if (names.length < 2) {
      Q.toast("请至少勾选2个因子再计算相关性", "warn");
      return;
    }
    if (names.length > 20) {
      Q.toast("因子过多（>20），计算会较慢，请精简", "warn");
    }
    box.innerHTML = loadingHTML("计算相关性矩阵（" + names.length + " 个因子）…");
    var data;
    try {
      data = await Q.api("/composite/corr?names=" + encodeURIComponent(names.join(",")));
    } catch (e) {
      Q.toast("相关性计算失败：" + e.message, "error");
      box.innerHTML = emptyHTML("相关性计算失败：" + e.message);
      return;
    }
    if (!state.root.isConnected) return;
    renderCorrMatrix(box, data);
  }

  function renderCorrMatrix(box, data) {
    var names = (data && data.names) || [];
    var m = (data && data.matrix) || [];
    if (!names.length || !m.length) {
      box.innerHTML = emptyHTML("无相关性数据");
      return;
    }
    var head = names.map(function (n) {
      return '<th style="padding:4px 6px;text-align:right;font-weight:400;color:#8b98a8;max-width:90px;overflow:hidden;text-overflow:ellipsis;">' + esc(n) + "</th>";
    }).join("");
    var rows = names.map(function (n, i) {
      var cells = names.map(function (_, j) {
        var r = m[i] ? m[i][j] : null;
        var warn = i !== j && r != null && Math.abs(r) > WARN_ABS;
        return '<td style="padding:4px 6px;text-align:right;' + corrCellStyle(r, i === j) + '"' +
          (warn ? ' title="|r|>0.7 高度相关，合成前建议正交或剔除"' : "") + ">" + nf(r, 2) + "</td>";
      }).join("");
      return '<tr><td style="padding:4px 6px;color:#5bb1e8;white-space:nowrap;">' + esc(n) + "</td>" + cells + "</tr>";
    }).join("");
    box.innerHTML =
      '<div style="color:#8b98a8;font-size:11px;margin-bottom:6px;">' +
        "区间 " + esc(data.start || "-") + " ~ " + esc(data.end || "-") + "（" + esc(data.n_days) + "个交易日）；" +
        '<span style="color:#ffd98a;">金框</span> = |r| &gt; 0.7 高度相关警示</div>' +
      '<div style="overflow-x:auto;">' +
      '<table class="table" style="border-collapse:collapse;font-size:12px;min-width:100%;">' +
      '<thead><tr style="border-bottom:1px solid #2a3340;"><th></th>' + head + "</tr></thead>" +
      "<tbody>" + rows + "</tbody></table></div>";
  }

  // ---------- 构建 ----------

  async function runBuild() {
    var root = state.root;
    var names = selectedNames();
    var nameInput = root.querySelector("#cmp-name");
    var name = (nameInput.value || "").trim();
    var weighting = root.querySelector("#cmp-weighting").value;
    var ortho = root.querySelector("#cmp-ortho").checked;
    var resultBox = root.querySelector("#cmp-build-result");
    var btn = root.querySelector("#cmp-build-btn");

    if (!name) { Q.toast("请填写合成因子名称", "warn"); nameInput.focus(); return; }
    if (!/^[A-Za-z0-9_]{1,48}$/.test(name.replace(/^comp_/i, ""))) {
      Q.toast("名称只允许字母/数字/下划线", "warn"); nameInput.focus(); return;
    }
    if (names.length < 2) { Q.toast("请至少勾选2个成分因子", "warn"); return; }

    btn.disabled = true;
    resultBox.innerHTML = loadingHTML("构建合成因子（" + weighting + " 加权" + (ortho ? " + 正交" : "") + "）…");
    var res;
    try {
      res = await Q.api("/composite/build", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ name: name, components: names, weighting: weighting, orthogonalize: ortho })
      });
    } catch (e) {
      btn.disabled = false;
      Q.toast("构建失败：" + e.message, "error");
      resultBox.innerHTML = emptyHTML("构建失败：" + e.message);
      return;
    }
    btn.disabled = false;
    if (!root.isConnected) return;
    Q.toast("合成因子 " + res.factor + " 构建成功", "success");

    var wRows = (res.components || []).map(function (c) {
      var w = res.weights ? res.weights[c] : null;
      var flipped = (res.flips || []).indexOf(c) >= 0;
      var ic = res.ic_stats && res.ic_stats[c] ? res.ic_stats[c].ic_mean : null;
      return '<tr style="border-bottom:1px solid #232c38;">' +
        '<td style="padding:3px 8px;">' + esc(c) + "</td>" +
        '<td style="padding:3px 8px;text-align:right;">' + nf(w, 4) + "</td>" +
        '<td style="padding:3px 8px;text-align:right;">' + (ic == null ? "-" : nf(ic, 4)) + "</td>" +
        '<td style="padding:3px 8px;text-align:center;">' + (flipped ? '<span style="color:#e8a838;">已取反</span>' : "-") + "</td>" +
        "</tr>";
    }).join("");
    resultBox.innerHTML =
      '<div style="padding:8px 0;">' +
        '<div style="margin-bottom:6px;">已注册因子：<b style="color:#6bd0a8;">' + esc(res.factor) + "</b>" +
          (res.orthogonalize ? ' <span style="color:#8b98a8;font-size:12px;">（施密特正交）</span>' : "") + "</div>" +
        '<div style="overflow-x:auto;"><table class="table" style="width:100%;border-collapse:collapse;font-size:12px;">' +
          '<thead><tr style="color:#8b98a8;border-bottom:1px solid #2a3340;">' +
            '<th style="padding:3px 8px;text-align:left;">成分</th>' +
            '<th style="padding:3px 8px;text-align:right;">权重</th>' +
            '<th style="padding:3px 8px;text-align:right;">近120日IC</th>' +
            '<th style="padding:3px 8px;text-align:center;">flip</th>' +
          "</tr></thead><tbody>" + wRows + "</tbody></table></div>" +
        '<button id="cmp-goto-factor" class="btn" style="margin-top:8px;cursor:pointer;">去因子实验室回测 →</button>' +
      "</div>";
    var goto = resultBox.querySelector("#cmp-goto-factor");
    if (goto) goto.addEventListener("click", function () { Q.navigate("#/factor"); });
    loadList();
  }

  // ---------- 已有合成因子列表 + 删除 ----------

  async function loadList() {
    var box = state.root.querySelector("#cmp-list");
    box.innerHTML = loadingHTML("加载合成因子列表…");
    var data;
    try {
      data = await Q.api("/composite/list");
    } catch (e) {
      Q.toast("合成因子列表加载失败：" + e.message, "error");
      box.innerHTML = emptyHTML("列表加载失败：" + e.message);
      return;
    }
    if (!state.root.isConnected) return;
    var items = (data && data.composites) || [];
    if (!items.length) {
      box.innerHTML = emptyHTML("暂无合成因子，勾选左侧因子构建一个");
      return;
    }
    var rows = items.map(function (it) {
      return '<tr style="border-bottom:1px solid #232c38;">' +
        '<td style="padding:4px 8px;color:#6bd0a8;white-space:nowrap;">' + esc(it.factor || ("comp_" + it.name)) + "</td>" +
        '<td style="padding:4px 8px;font-size:11px;color:#8b98a8;">' + esc((it.components || []).join(", ")) + "</td>" +
        '<td style="padding:4px 8px;text-align:center;">' + esc(it.weighting || "equal") + "</td>" +
        '<td style="padding:4px 8px;text-align:center;">' + (it.orthogonalize ? "是" : "否") + "</td>" +
        '<td style="padding:4px 8px;white-space:nowrap;color:#8b98a8;font-size:11px;">' + esc(it.created_at || "-") + "</td>" +
        '<td style="padding:4px 8px;text-align:center;">' +
          '<button class="btn cmp-del" data-name="' + esc(it.name) + '" style="cursor:pointer;color:#e05555;font-size:12px;">删除</button></td>' +
        "</tr>";
    }).join("");
    box.innerHTML =
      '<div style="overflow-x:auto;">' +
      '<table class="table" style="width:100%;border-collapse:collapse;font-size:13px;">' +
      '<thead><tr style="color:#8b98a8;text-align:left;border-bottom:1px solid #2a3340;">' +
        '<th style="padding:4px 8px;">因子名</th>' +
        '<th style="padding:4px 8px;">成分</th>' +
        '<th style="padding:4px 8px;text-align:center;">加权</th>' +
        '<th style="padding:4px 8px;text-align:center;">正交</th>' +
        '<th style="padding:4px 8px;">创建时间</th>' +
        '<th style="padding:4px 8px;text-align:center;">操作</th>' +
      "</tr></thead><tbody>" + rows + "</tbody></table></div>";

    box.querySelectorAll(".cmp-del").forEach(function (btn) {
      btn.addEventListener("click", async function () {
        var nm = btn.dataset.name;
        if (!window.confirm("确认删除合成因子 comp_" + nm + "？")) return;
        btn.disabled = true;
        try {
          await Q.api("/composite/" + encodeURIComponent(nm), { method: "DELETE" });
          Q.toast("已删除 comp_" + nm, "success");
        } catch (e) {
          btn.disabled = false;
          Q.toast("删除失败：" + e.message, "error");
          return;
        }
        loadList();
      });
    });
  }

  // ---------- 挂载 ----------

  function mount(el, params) {
    state.root = el;
    state.factors = [];
    state.loadSeq++;

    el.appendChild(Q.el(
      '<div class="composite-page">' +
        '<div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:8px;">' +
          '<h2 style="margin:0;font-size:16px;">多因子合成</h2>' +
          '<span style="color:#8b98a8;font-size:12px;">勾选成分因子 → 看相关性 → 构建 → 因子实验室回测 comp_xxx</span>' +
        "</div>" +
        '<div style="display:flex;gap:12px;align-items:flex-start;flex-wrap:wrap;">' +

          '<div class="card" style="flex:0 1 340px;min-width:280px;padding:10px 12px;">' +
            '<div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:6px;">' +
              '<h3 style="margin:0;font-size:14px;">因子多选</h3>' +
              '<span id="cmp-selcount" style="color:#8b98a8;font-size:12px;">已选 0 个</span>' +
            "</div>" +
            '<div id="cmp-factors" style="max-height:520px;overflow-y:auto;">' + loadingHTML("") + "</div>" +
            '<div style="display:flex;gap:8px;margin-top:8px;">' +
              '<button id="cmp-corr-btn" class="btn" style="cursor:pointer;">计算相关性</button>' +
              '<button id="cmp-clear-btn" class="btn" style="cursor:pointer;color:#8b98a8;">清空勾选</button>' +
            "</div>" +
          "</div>" +

          '<div style="flex:1 1 520px;min-width:0;display:flex;flex-direction:column;gap:12px;">' +
            '<div class="card" style="padding:10px 12px;">' +
              '<h3 style="margin:0 0 6px;font-size:14px;">相关性矩阵（截面rank时序平均相关）</h3>' +
              '<div id="cmp-corr">' + emptyHTML("勾选至少2个因子后点「计算相关性」") + "</div>" +
            "</div>" +
            '<div class="card" style="padding:10px 12px;">' +
              '<h3 style="margin:0 0 6px;font-size:14px;">构建合成因子</h3>' +
              '<div style="display:flex;gap:10px;flex-wrap:wrap;align-items:center;font-size:13px;">' +
                '<label>名称 <input id="cmp-name" type="text" placeholder="如 alpha_mix" ' +
                  'style="width:140px;background:#0f1419;color:#d8dee6;border:1px solid #2a3340;border-radius:4px;padding:4px 8px;"></label>' +
                '<label>加权 <select id="cmp-weighting" ' +
                  'style="background:#0f1419;color:#d8dee6;border:1px solid #2a3340;border-radius:4px;padding:4px 8px;">' +
                  '<option value="equal">equal 等权</option>' +
                  '<option value="ic">ic 近120日IC加权</option>' +
                  '<option value="icir">icir 近120日ICIR加权</option>' +
                "</select></label>" +
                '<label style="display:flex;align-items:center;gap:5px;"><input id="cmp-ortho" type="checkbox">施密特正交</label>' +
                '<button id="cmp-build-btn" class="btn" style="cursor:pointer;">构建</button>' +
              "</div>" +
              '<div style="color:#8b98a8;font-size:11px;margin-top:6px;">成分取左侧勾选的因子；注册名为 comp_名称；ic/icir 加权时负IC成分自动取反(flip)</div>' +
              '<div id="cmp-build-result"></div>' +
            "</div>" +
            '<div class="card" style="padding:10px 12px;">' +
              '<h3 style="margin:0 0 6px;font-size:14px;">已有合成因子</h3>' +
              '<div id="cmp-list">' + loadingHTML("") + "</div>" +
            "</div>" +
          "</div>" +

        "</div>" +
      "</div>"
    ));

    el.querySelector("#cmp-corr-btn").addEventListener("click", runCorr);
    el.querySelector("#cmp-build-btn").addEventListener("click", runBuild);
    el.querySelector("#cmp-clear-btn").addEventListener("click", function () {
      el.querySelectorAll(".cmp-fbox:checked").forEach(function (cb) { cb.checked = false; });
      updateCount();
    });

    loadFactors();
    loadList();
  }

  Q.pages.composite = { title: "多因子合成", mount: mount };
})();
