/* =========================================================
   datamgmt.js — 数据管理页
   数据源：GET /api/data/status、POST /api/data/update、
           GET /api/data/update/log、POST /api/data/rebuild-panel、
           GET /api/data/rebuild-panel/status
   契约：ARCHITECTURE.md 第9节
   ========================================================= */
(function () {
  'use strict';

  const PY_CMD = '"C:\\Users\\Admin\\scoop\\apps\\python\\current\\python.exe" scripts/pull_industry_data.py';

  function esc(s) {
    return String(s == null ? '' : s)
      .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;');
  }

  function statCard(label, valueHtml, sub) {
    return '<div class="stat-card">' +
      '<div class="stat-label">' + esc(label) + '</div>' +
      '<div class="stat-value">' + valueHtml + '</div>' +
      (sub ? '<div class="stat-sub">' + sub + '</div>' : '') +
      '</div>';
  }

  /**
   * 通用轮询：每 intervalMs 调一次 tick()；tick 返回 true 表示停止。
   * root 脱离文档（用户切页）时自动停止。
   */
  function poll(root, tick, intervalMs) {
    const timer = setInterval(async function () {
      if (!root.isConnected) { clearInterval(timer); return; }
      let stop = false;
      try {
        stop = await tick();
      } catch (e) {
        stop = true;
        Q.toast('轮询失败: ' + ((e && e.message) || e), 'error');
      }
      if (stop) clearInterval(timer);
    }, intervalMs);
    return timer;
  }

  // 轮询句柄（防止重复渲染时开出多个并行轮询）
  let updateTimer = null;
  let rebuildTimer = null;

  // ---------- 数据更新：日志轮询（2s，running=false 停止） ----------
  function startUpdatePolling(root) {
    if (updateTimer) { clearInterval(updateTimer); updateTimer = null; }
    const btn = root.querySelector('#dm-btn-update');
    const logPre = root.querySelector('#dm-update-log');
    const hint = root.querySelector('#dm-update-hint');
    if (btn) { btn.disabled = true; btn.textContent = '更新进行中…'; }
    if (logPre) logPre.style.display = 'block';
    if (hint) hint.textContent = '正在更新，每2秒刷新日志…';

    updateTimer = poll(root, async function () {
      const r = await Q.api('/data/update/log?lines=100');
      if (logPre && r && Array.isArray(r.lines)) {
        logPre.textContent = r.lines.join('\n') || '(暂无日志输出)';
        logPre.scrollTop = logPre.scrollHeight;
      }
      if (r && r.running === false) {
        Q.toast('数据更新已结束', 'success');
        if (hint) hint.textContent = '更新已结束。';
        refresh(root);   // 重新拉取状态（会重建按钮状态）
        return true;     // 停止轮询
      }
      return false;
    }, 2000);
  }

  // ---------- 重建Panel：状态轮询（2s，running=false 停止） ----------
  function startRebuildPolling(root) {
    if (rebuildTimer) { clearInterval(rebuildTimer); rebuildTimer = null; }
    const btn = root.querySelector('#dm-btn-rebuild');
    const stat = root.querySelector('#dm-rebuild-status');
    if (btn) { btn.disabled = true; btn.textContent = '重建进行中…'; }
    if (stat) stat.innerHTML = '<span class="warn">Panel 重建中，请稍候…</span>';

    rebuildTimer = poll(root, async function () {
      const r = await Q.api('/data/rebuild-panel/status');
      if (r && r.running === false) {
        if (r.last_error) {
          if (stat) stat.innerHTML = '<span class="up">重建失败: ' + esc(r.last_error) + '</span>';
          Q.toast('Panel 重建失败: ' + r.last_error, 'error');
          if (btn) { btn.disabled = false; btn.textContent = '重建Panel'; }
          return true;
        }
        const m = r.meta;
        if (stat) {
          stat.innerHTML = m
            ? '<span class="down">重建完成</span> <span class="dim">构建于 ' +
              esc(m.built_at || '-') + '，共 ' + (m.n_codes == null ? '-' : m.n_codes) + ' 只标的</span>'
            : '<span class="dim">重建结束（未读到 meta）</span>';
        }
        Q.toast('Panel 重建完成', 'success');
        refresh(root);
        return true;
      }
      return false;
    }, 2000);
  }

  // ---------- 主渲染 ----------
  function render(root, st) {
    const panel = st.panel;
    const pullRunning = !!st.pull_running;
    const updateRunning = !!st.update_running;

    let html = '<div class="page-head"><h2>数据管理</h2>' +
      '<button class="btn-sm" id="dm-btn-refresh">刷新状态</button></div>';

    // 全量拉取进行中横幅
    if (pullRunning) {
      html += '<div class="banner banner-warn">全量数据拉取进行中（pull_full_market_data.py），' +
        '数据可能不完整，且「更新数据」在拉取结束前不可用。</div>';
    }

    // 数据概况卡片
    html += '<div class="stat-row">' +
      statCard('K线文件', String(st.kline_files == null ? '-' : st.kline_files)) +
      statCard('资产负债表', String(st.balance_files == null ? '-' : st.balance_files)) +
      statCard('利润表', String(st.income_files == null ? '-' : st.income_files)) +
      statCard('现金流量表', String(st.cashflow_files == null ? '-' : st.cashflow_files)) +
      statCard('Panel 宽表',
        panel ? '<span class="down">已构建</span>' : '<span class="warn">未构建</span>',
        panel
          ? esc((panel.built_at || '-')) + '<br/>' + (panel.n_codes == null ? '-' : panel.n_codes) +
            ' 只 · ' + esc(panel.start || '?') + ' ~ ' + esc(panel.end || '?')
          : '请点击下方「重建Panel」')
      +
      statCard('行业成分数据',
        st.industry_ready ? '<span class="badge badge-ok">已就绪</span>'
                          : '<span class="badge badge-warn">未就绪</span>') +
      '</div>';

    // 行业数据未就绪提示
    if (!st.industry_ready) {
      html += '<div class="banner banner-info">行业成分数据未就绪，「板块强势」页将按代码前缀板块聚合。' +
        '待全量拉取结束后（同账号并发登录会互踢），在项目根目录运行：<br/>' +
        '<code>' + esc(PY_CMD) + '</code></div>';
    }

    // 操作区：更新数据 + 重建Panel
    html += '<div class="grid-2">';

    html += '<div class="card"><div class="card-title">增量更新数据</div>' +
      '<div class="form-row">' +
      '<label><input type="checkbox" id="dm-chk-fin"' + '> 包含财务数据</label>' +
      '<button class="btn-primary" id="dm-btn-update"' +
      ((pullRunning || updateRunning) ? ' disabled' : '') + '>' +
      (updateRunning ? '更新进行中…' : '更新数据') + '</button>' +
      '<span class="dim" id="dm-update-hint">' +
      (pullRunning ? '全量拉取进行中，暂不可更新'
                   : (updateRunning ? '检测到更新进程正在运行' : '调用 scripts/update_daily.py 增量拉取')) +
      '</span></div>' +
      '<pre class="log" id="dm-update-log" style="display:none"></pre>' +
      '</div>';

    html += '<div class="card"><div class="card-title">重建 Panel 宽表</div>' +
      '<div class="form-row">' +
      '<button class="btn-primary" id="dm-btn-rebuild">重建Panel</button>' +
      '<span id="dm-rebuild-status" class="dim">将 kline 逐股文件重建为宽表缓存（后台执行）</span>' +
      '</div></div>';

    html += '</div>';

    // 最近更新状态（state.json）
    html += '<div class="grid-2">';
    html += '<div class="card"><div class="card-title">最近更新状态 <span class="sub">data/state.json</span></div>' +
      (st.last_update
        ? '<pre class="log">' + esc(JSON.stringify(st.last_update, null, 2)) + '</pre>'
        : '<div class="dim">暂无更新记录</div>') +
      '</div>';

    // 全量拉取日志尾部
    html += '<div class="card"><div class="card-title">全量拉取日志 <span class="sub">pull_full.log 尾部</span></div>' +
      ((st.log_tail && st.log_tail.length)
        ? '<pre class="log">' + esc(st.log_tail.join('\n')) + '</pre>'
        : '<div class="dim">暂无日志</div>') +
      '</div>';
    html += '</div>';

    root.innerHTML = html;

    // ---- 事件绑定 ----
    root.querySelector('#dm-btn-refresh').addEventListener('click', function () {
      refresh(root);
    });

    // 更新数据按钮
    const btnUpdate = root.querySelector('#dm-btn-update');
    btnUpdate.addEventListener('click', async function () {
      btnUpdate.disabled = true;
      const withFin = !!root.querySelector('#dm-chk-fin').checked;
      try {
        const r = await Q.api('/data/update', { method: 'POST', body: { with_financials: withFin } });
        if (!r || !r.started) {
          Q.toast('更新未启动: ' + ((r && r.reason) || '未知原因'), 'warn');
          btnUpdate.disabled = false;
          return;
        }
        Q.toast('数据更新已启动', 'success');
        startUpdatePolling(root);
      } catch (e) {
        Q.toast('启动更新失败: ' + ((e && e.message) || e), 'error');
        btnUpdate.disabled = false;
      }
    });

    // 重建Panel按钮（disabled 状态防双击）
    const btnRebuild = root.querySelector('#dm-btn-rebuild');
    btnRebuild.addEventListener('click', async function () {
      btnRebuild.disabled = true;
      try {
        const r = await Q.api('/data/rebuild-panel', { method: 'POST', body: {} });
        if (!r || !r.started) {
          Q.toast('Panel 重建未启动（可能已在进行中）', 'warn');
          startRebuildPolling(root); // 已在进行中则跟踪其状态
          return;
        }
        Q.toast('Panel 重建已启动', 'success');
        startRebuildPolling(root);
      } catch (e) {
        Q.toast('启动重建失败: ' + ((e && e.message) || e), 'error');
        btnRebuild.disabled = false;
      }
    });

    // 服务器报告更新进程已在运行 → 自动接管轮询
    if (updateRunning && !pullRunning) {
      startUpdatePolling(root);
    }

    // 检查 Panel 重建是否已在后台进行（容错：失败忽略）
    Q.api('/data/rebuild-panel/status').then(function (r) {
      if (root.isConnected && r && r.running) startRebuildPolling(root);
    }).catch(function () { /* 忽略 */ });
  }

  async function refresh(root) {
    let st;
    try {
      st = await Q.api('/data/status');
    } catch (e) {
      const msg = (e && e.message) ? e.message : String(e);
      Q.toast('数据状态加载失败: ' + msg, 'error');
      if (root.isConnected) {
        root.innerHTML = '<div class="page-head"><h2>数据管理</h2></div>' +
          '<div class="error-block">加载失败: ' + esc(msg) + '</div>';
      }
      return;
    }
    if (!root.isConnected) return;
    render(root, st || {});
  }

  function mount(el, params) {
    el.innerHTML = '<div class="loading"><div class="spinner"></div><span>加载数据状态…</span></div>';
    refresh(el);
  }

  Q.pages.data = { title: '数据管理', mount: mount };
})();
