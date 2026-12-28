/* Local AI Hub frontend — dependency-free dark console */
const $ = (sel, root = document) => root.querySelector(sel);
const $$ = (sel, root = document) => Array.from(root.querySelectorAll(sel));

const CATEGORY_LABELS = { text: '文本', image: '图像', video: '视频', audio: '语音', upscale: '超分', '3d': '3D' };
const CATEGORY_ORDER = ['all', 'text', 'image', 'video', 'audio', 'upscale', '3d'];
const TIER_LABELS = { easy: '轻松', balanced: '中等', hard: '吃力', extreme: '榨干' };
const PAGE_META = {
  dashboard: ['总览', '本机硬件、四档位推荐与模型目录实时状态'],
  tiers: ['四档位方案', '轻松 / 中等 / 吃力 / 榨干 —— 逐品类模型与可复现启动命令'],
  models: ['模型目录', '精选模型：新模型、量化体积、许可与硬件适配'],
  local: ['本机扫描', '只读扫描本机模型资产，命中目录后自动用于「榨干」档位'],
  sync: ['在线更新', 'Supabase 目录快照同步与新模型升级推荐'],
};

const state = {
  view: 'dashboard',
  dashboard: null,
  tiers: null,
  activeTier: 'extreme',
  models: [],
  modelsLoaded: false,
  modelFilter: { category: 'all', q: '', installedOnly: false },
  local: null,
  localLoaded: false,
  syncStatus: null,
  fullRecs: null,
  syncResult: null,
  roots: null,
  rootsLoaded: false,
  rootsFormInitialized: false,
  rootsResult: null,
  launchMap: {},
  syncFormInitialized: false,
  scanning: false,
  dialogReturnFocus: null,
  toastTimer: null,
};

const esc = (value) => String(value ?? '')
  .replaceAll('&', '&amp;')
  .replaceAll('<', '&lt;')
  .replaceAll('>', '&gt;')
  .replaceAll('"', '&quot;')
  .replaceAll("'", '&#39;');

async function api(path, options = {}) {
  let token = '';
  try { token = sessionStorage.getItem('lah_api_token') || ''; } catch (_) { /* storage unavailable */ }
  const headers = { ...(options.headers || {}) };
  if (token) headers['X-API-Token'] = token;
  const res = await fetch(path, { ...options, headers });
  let body = null;
  try { body = await res.json(); } catch (_) { /* ignore */ }
  if (!res.ok) {
    const detail = body && (body.detail || body.message) ? (body.detail || body.message) : `HTTP ${res.status}`;
    const err = new Error(typeof detail === 'string' ? detail : JSON.stringify(detail));
    err.status = res.status;
    throw err;
  }
  return body;
}

function toast(msg) {
  const el = $('#toast');
  el.textContent = msg;
  el.classList.add('show');
  clearTimeout(state.toastTimer);
  state.toastTimer = setTimeout(() => el.classList.remove('show'), 3200);
}

function fitClass(fit) {
  if (!fit) return '';
  if (fit.fit === 'ideal' || fit.fit === 'good') return 'ok';
  if (fit.fit === 'extreme') return 'danger';
  if (fit.fit === 'tight') return 'warn';
  return '';
}

function commandButton(model) {
  if (!model.launch || !model.launch.length) return '';
  state.launchMap[model.id] = { title: model.name, commands: model.launch };
  return `<button class="btn ghost" data-command-model="${esc(model.id)}">启动命令</button>`;
}

function sourceLink(url, label = '来源 ↗') {
  if (!url || !/^https?:\/\//.test(url)) return '';
  return `<a class="btn ghost" href="${esc(url)}" target="_blank" rel="noopener noreferrer">${esc(label)}</a>`;
}

/* ---------------------------------------------------------------- init */
async function init() {
  // Tokens are accepted only in the URL fragment: fragments never leave the
  // browser, so access logs/reverse proxies cannot record the secret.
  const hashParams = new URLSearchParams(window.location.hash.replace(/^#/, ''));
  const tokenParam = hashParams.get('token');
  if (tokenParam) {
    try { sessionStorage.setItem('lah_api_token', tokenParam); } catch (_) { /* ignore */ }
    hashParams.delete('token');
    const restHash = hashParams.toString();
    window.history.replaceState(
      null,
      '',
      window.location.pathname + window.location.search + (restHash ? `#${restHash}` : ''),
    );
  }
  const params = new URLSearchParams(window.location.search);
  bindEvents();
  const initialView = params.get('view');
  const initialTier = params.get('tier');
  if (initialTier && ['easy', 'balanced', 'hard', 'extreme'].includes(initialTier)) {
    state.activeTier = initialTier;
  }
  const [dashboardRes, tiersRes, statusRes] = await Promise.allSettled([
    api('/api/v1/dashboard'),
    api('/api/v1/tiers'),
    api('/api/v1/catalog/status'),
  ]);
  const failed = [];
  if (dashboardRes.status === 'fulfilled') {
    state.dashboard = dashboardRes.value;
  } else {
    failed.push('总览');
  }
  if (tiersRes.status === 'fulfilled') {
    state.tiers = tiersRes.value;
  } else {
    failed.push('档位方案');
  }
  if (statusRes.status === 'fulfilled') {
    state.syncStatus = statusRes.value;
  } else {
    failed.push('同步状态');
  }
  if (state.dashboard) {
    const scan = state.dashboard.local_scan;
    state.local = {
      scanned_at: scan.scanned_at,
      count: scan.count,
      total_size_gb: scan.total_size_gb,
      by_category: {},
      items: [],
      installed_models: [],
      unmatched_count: 0,
      unmatched: [],
      installed_count_hint: scan.installed_count,
      never_scanned: scan.never_scanned,
    };
    renderAll();
  }
  if (initialView && ['dashboard', 'tiers', 'models', 'local', 'sync'].includes(initialView)) {
    switchView(initialView);
  } else if (state.dashboard) {
    syncUrl();
  }
  if (failed.length) {
    toast(`部分数据加载失败：${failed.join('、')}，其余功能仍可使用`);
  }
  if (!state.dashboard) {
    $('#hero-title').textContent = '无法连接到 Local AI Hub 服务';
  } else if (state.dashboard.local_scan.never_scanned) {
    scanLocal({ silent: true });
  }
}

function renderAll() {
  renderSidebar();
  renderDashboard();
  renderTiers();
  if (state.view === 'models') renderModels();
  if (state.view === 'local') renderLocal();
  if (state.view === 'sync') renderSync();
}

function bindEvents() {
  $$('.nav-item').forEach((btn) => btn.addEventListener('click', () => switchView(btn.dataset.view)));
  $$('[data-goto]').forEach((btn) => btn.addEventListener('click', () => switchView(btn.dataset.goto)));
  $('#btn-rescan').addEventListener('click', () => scanLocal());
  $('#btn-scan-now').addEventListener('click', () => scanLocal());
  $('#btn-quick-sync').addEventListener('click', () => syncCatalog());
  $('#btn-sync-manual').addEventListener('click', () => syncCatalog());
  $('#btn-catalog-reset').addEventListener('click', resetRemoteCatalog);
  $('#sync-form').addEventListener('submit', saveSupabase);
  $('#roots-form').addEventListener('submit', saveRoots);
  $('#tier-tabs').addEventListener('keydown', (event) => {
    if (!['ArrowRight', 'ArrowLeft', 'Home', 'End'].includes(event.key)) return;
    const tabs = $$('[role="tab"]', $('#tier-tabs'));
    if (!tabs.length) return;
    const current = tabs.findIndex((t) => t.dataset.tier === state.activeTier);
    let next = current < 0 ? 0 : current;
    if (event.key === 'ArrowRight') next = (current + 1) % tabs.length;
    else if (event.key === 'ArrowLeft') next = (current - 1 + tabs.length) % tabs.length;
    else if (event.key === 'Home') next = 0;
    else if (event.key === 'End') next = tabs.length - 1;
    event.preventDefault();
    const tierId = tabs[next].dataset.tier;
    selectTier(tierId);
    const focusEl = document.getElementById(`tier-tab-${tierId}`);
    if (focusEl) focusEl.focus();
  });
  $('#sb-clear-key').addEventListener('change', (event) => {
    if (event.target.checked) $('#sb-key').value = '';
  });
  $('#sb-clear-url').addEventListener('change', (event) => {
    if (event.target.checked) $('#sb-url').value = '';
  });

  // Event delegation for dynamic buttons
  document.addEventListener('click', (event) => {
    const tierEl = event.target.closest('[data-tier]');
    if (tierEl) {
      selectTier(tierEl.dataset.tier);
      return;
    }
    const cmdEl = event.target.closest('[data-command-model],[data-command-key]');
    if (cmdEl) {
      openCommandDialog(cmdEl.dataset.commandModel || cmdEl.dataset.commandKey);
      return;
    }
  });

  $('#model-search').addEventListener('input', (event) => {
    state.modelFilter.q = event.target.value;
    renderModels();
  });
  $('#installed-only').addEventListener('change', (event) => {
    state.modelFilter.installedOnly = event.target.checked;
    renderModels();
  });
  $('#category-chips').addEventListener('click', (event) => {
    const chip = event.target.closest('[data-category]');
    if (!chip) return;
    state.modelFilter.category = chip.dataset.category;
    renderModels();
  });

  $('#dialog-close').addEventListener('click', () => $('#command-dialog').close());
  $('#command-dialog').addEventListener('click', (event) => {
    if (event.target === $('#command-dialog')) $('#command-dialog').close();
  });
  $('#command-dialog').addEventListener('close', () => {
    const target = state.dialogReturnFocus;
    state.dialogReturnFocus = null;
    if (target && typeof target.focus === 'function') target.focus();
  });
  $('#dialog-copy').addEventListener('click', copyDialogCode);
  $('#dialog-download').addEventListener('click', downloadDialogScript);
}

function syncUrl() {
  const params = new URLSearchParams();
  params.set('view', state.view);
  if (state.view === 'tiers') params.set('tier', state.activeTier);
  const next = `${window.location.pathname}?${params.toString()}${window.location.hash}`;
  window.history.replaceState(null, '', next);
}

function switchView(view) {
  state.view = view;
  $$('.nav-item').forEach((b) => {
    const active = b.dataset.view === view;
    b.classList.toggle('active', active);
    if (active) b.setAttribute('aria-current', 'page');
    else b.removeAttribute('aria-current');
  });
  $$('.view').forEach((v) => v.classList.toggle('hidden', v.id !== `view-${view}`));
  const [title, subtitle] = PAGE_META[view] || ['', ''];
  $('#page-title').textContent = title;
  $('#page-subtitle').textContent = subtitle;
  syncUrl();
  if (view === 'dashboard') renderDashboard();
  if (view === 'tiers') renderTiers();
  if (view === 'models') ensureModels();
  if (view === 'local') ensureLocal();
  if (view === 'sync') ensureSyncView();
  window.scrollTo({ top: 0, behavior: 'smooth' });
}

/* ------------------------------------------------------------ sidebar */
function renderSidebar() {
  const d = state.dashboard;
  if (!d) return;
  $('#side-catalog-version').textContent = `v${d.catalog.version}`;
  $('#side-catalog-date').textContent = `更新于 ${d.catalog.updated_at}`;
  if (d.app && d.app.version) {
    const versionEl = $('#app-version');
    if (versionEl) versionEl.textContent = `v${d.app.version}`;
  }
  const dot = $('#side-conn-dot');
  const text = $('#side-supabase-state');
  if (d.supabase && d.supabase.configured) {
    dot.className = 'dot ok';
    text.textContent = d.supabase.last_sync ? `Supabase 已同步 · v${d.supabase.last_sync.version}` : 'Supabase 已配置';
  } else {
    dot.className = 'dot off';
    text.textContent = 'Supabase 未配置 · 本地目录';
  }
}

/* ---------------------------------------------------------- dashboard */
function renderDashboard() {
  const d = state.dashboard;
  if (!d) return;
  const hw = d.hardware;
  const acc = hw.accelerator || {};
  const mem = hw.memory || {};
  const disk = hw.model_disk || hw.data_disk || {};
  const env = d.environment || {};

  const title = acc.primary_gpu
    ? `${acc.primary_gpu} · ${acc.vram_total_gb} GB 显存 / ${Math.round(mem.total_gb)} GB 内存`
    : `CPU 模式 · ${Math.round(mem.total_gb || 0)} GB 内存`;
  $('#hero-title').textContent = title;
  $('#hero-desc').textContent = `四档位按 8GB 显存 / 16GB 内存参考机标定；当前机器识别为「${hw.profile.label}」。每档列出跑什么模型、为什么能跑、需要付出什么代价 —— 榨干档会把本机已装模型全部压上。已知限制：本版仅支持 NVIDIA CUDA；AMD/Intel 与 Apple Silicon（Metal/统一内存）按 CPU 模式规划，仅安排可驻留内存的模型；多 GPU 只取显存最大的一张，不合并显存。`;
  const tags = [
    `<span class="tag accent">${esc(hw.profile.label)}</span>`,
    `<span class="tag">${esc(hw.cpu.model)} · ${hw.cpu.physical_cores || '?'}C/${hw.cpu.logical_cores}T</span>`,
    acc.cuda_version ? `<span class="tag">CUDA ${esc(acc.cuda_version)}</span>` : '',
    acc.note ? `<span class="tag" title="${esc(acc.note)}">${esc(acc.note)}</span>` : '',
    disk.free_gb != null ? `<span class="tag">${hw.model_disk ? '模型盘' : '磁盘'} ${esc(disk.mount || '')} 可用 ${disk.free_gb} GB</span>` : '',
    hw.model_disk_note && hw.model_disk_source && hw.model_disk_source !== 'configured_root'
      ? `<span class="tag" title="${esc(hw.model_disk_note)}">${esc(hw.model_disk_note)}</span>` : '',
    `<span class="tag">目录 v${d.catalog.version} · ${d.catalog.downloadable ?? d.catalog.total} 可下载${d.catalog.local_only ? ` + ${d.catalog.local_only} 本机专属` : ''}</span>`,
  ].filter(Boolean);
  $('#hero-tags').innerHTML = tags.join('');

  const niceMax = (value, floor, step) => Math.max(floor, Math.ceil((Number(value) || 0) / step) * step);
  const vramTotal = Number(acc.vram_total_gb) || 0;
  const ramTotal = Number(mem.total_gb) || 0;
  const diskFree = Number(disk.free_gb) || 0;
  const diskTotal = Number(disk.total_gb) || 0;
  const gauges = [
    { label: '显存', value: vramTotal, max: niceMax(vramTotal, 8, 8), color: 'var(--cyan)', sub: acc.vram_free_gb != null ? `空闲 ${acc.vram_free_gb}G` : '显存总量' },
    { label: '内存', value: ramTotal, max: niceMax(ramTotal, 16, 16), color: 'var(--lime)', sub: `可用 ${mem.available_gb ?? '—'}G` },
    { label: '可用磁盘', value: diskFree, max: diskTotal > 0 ? Math.max(diskTotal, diskFree) : niceMax(diskFree, 100, 50), color: 'var(--violet)', sub: disk.mount ? `${disk.mount}${hw.model_disk ? ' · 模型盘' : ' · 数据盘'}${hw.model_disk_source === 'home' ? '（用户目录）' : hw.model_disk_source === 'largest_free_fallback' ? '（未配置，暂用最大空闲盘）' : ''}` : '数据盘' },
  ];
  $('#hero-gauges').innerHTML = gauges.map((g) => {
    const rawPct = Math.max(0, Math.min(100, (Number(g.value) / g.max) * 100));
    const pct = Math.max(4, rawPct);
    return `<div class="gauge">
      <div class="gauge-ring" role="progressbar" aria-valuemin="0" aria-valuemax="100" aria-valuenow="${Math.round(rawPct)}" aria-label="${esc(g.label)}占用" style="--value:${pct.toFixed(0)};--color:${g.color}">
        <span class="gauge-num">${Number(g.value).toFixed(1)}G</span>
      </div>
      <div class="gauge-label">${g.label}</div>
      <div class="gauge-sub">${esc(g.sub)}</div>
    </div>`;
  }).join('');

  const ext = d.tiers.find((t) => t.id === 'extreme') || d.tiers[d.tiers.length - 1];
  const hard = d.tiers.find((t) => t.id === 'hard');
  const localCount = d.local_scan.installed_count;
  const catalogStale = !!d.catalog.stale;
  const staleText = catalogStale ? `目录已过期 ${d.catalog.age_days ?? '?'} 天未更新` : '';
  $('#stat-grid').innerHTML = `
    <div class="card stat">
      <div class="stat-label">本机已匹配模型</div>
      <div class="stat-value">${localCount}<small>/ ${d.catalog.total} 个目录模型</small></div>
      <div class="stat-foot ${localCount ? 'good' : ''}">${d.local_scan.never_scanned ? '尚未扫描，正在自动扫描…' : `共 ${d.local_scan.total_size_gb} GB 本机资产`}</div>
    </div>
    <div class="card stat">
      <div class="stat-label">精选模型目录</div>
      <div class="stat-value">${d.catalog.total}<small>个模型 · ${d.catalog.categories} 类</small></div>
      <div class="stat-foot ${d.catalog_new_count ? 'good' : ''}">${d.catalog_new_count} 个新模型可关注</div>
    </div>
    <div class="card stat">
      <div class="stat-label">最高档位覆盖</div>
      <div class="stat-value">${ext.covered_categories}<small>/ ${ext.category_count} 类 · ${esc(ext.name)}</small></div>
      <div class="stat-foot ${hard && hard.covered_categories === hard.category_count ? 'good' : 'warn'}">吃力 ${hard ? hard.covered_categories : 0}/${hard ? hard.category_count : 6} · 榨干 ${ext.covered_categories}/${ext.category_count}</div>
    </div>
    <div class="card stat">
      <div class="stat-label">当前模型目录</div>
      <div class="stat-value">v${d.catalog.version}<small>${esc(d.catalog.updated_at)}</small></div>
      <div class="stat-foot ${catalogStale ? 'warn' : (d.supabase.configured ? 'good' : '')}">${catalogStale ? `${esc(staleText)} · 请更新目录或配置 Supabase 同步` : (d.supabase.configured ? 'Supabase 在线更新已配置' : 'Supabase 未配置 · 使用内置目录')}</div>
    </div>`;

  // Tier cards
  $('#tier-strip').innerHTML = d.tiers.map((t) => {
    const pressure = Math.max(0, Math.min(100, Number(t.pressure_percent ?? 50)));
    return `<div class="card tier-card" style="--tier-color:${esc(t.color)}" data-tier="${esc(t.id)}">
      <div class="tier-card-top">
        <div><div class="tier-name">${esc(t.name)}</div><div class="tier-en">${esc(t.id)}</div></div>
        <div style="display:flex;gap:4px;align-items:center;flex-wrap:wrap;justify-content:flex-end">
          ${t.may_write_disk ? '<span class="badge danger">可能写入磁盘</span>' : (t.memory_offload ? '<span class="badge">内存卸载 · 不写盘</span>' : '')}
          <span class="tier-risk">风险 ${esc(t.risk)}</span>
        </div>
      </div>
      <div class="tier-tagline">${esc(t.tagline)}</div>
      <div class="tier-meter" role="progressbar" aria-valuemin="0" aria-valuemax="100" aria-valuenow="${Math.round(pressure)}" aria-label="${esc(t.name)}档位固有压力" title="按档位预算推导的固有压力，不是本机实测负载"><i style="width:${pressure}%"></i></div>
      <div class="tier-meta"><span>${esc(t.pressure_label || '档位固有压力')} ${pressure}%</span><span>覆盖 ${t.covered_categories}/${t.category_count} 类</span><span>本机 ${t.local_ready_count} 项</span></div>
      <div class="tier-card-foot">
        <span class="tier-latency">${esc(t.latency)}</span>
        <span class="tier-go">查看方案 →</span>
      </div>
    </div>`;
  }).join('');

  // Local summary
  const ls = d.local_scan;
  if (ls.never_scanned) {
    $('#dash-local-summary').innerHTML = `<div class="muted small">尚未扫描。首次使用请先到「本机扫描」页的「模型与工具目录配置」填写模型根目录（或设置 <code>LAH_MODEL_ROOTS</code>），保存后会自动重扫；也可以直接点击右上角「扫描本机」发现默认目录里的 ComfyUI / GGUF / TTS / ASR 模型。</div>`;
  } else {
    const matched = ls.matched_model_names || [];
    const matchedText = matched.length
      ? `已匹配（${matched.length}）：${matched.map(esc).join(' · ')}`
      : '尚未命中模型目录；请确认模型根目录已配置后重新扫描。';
    $('#dash-local-summary').innerHTML = `
      <div class="mini-stat"><b>${ls.count ?? 0}</b><span>扫描模型单元</span></div>
      <div class="mini-stat"><b>${ls.total_size_gb ?? 0} GB</b><span>本机模型体积</span></div>
      <div class="mini-stat"><b>${ls.installed_count ?? 0}</b><span>命中目录模型</span></div>
      <div class="mini-stat"><b>${ls.scanned_at ? new Date(ls.scanned_at).toLocaleTimeString('zh-CN', { hour12: false }) : '—'}</b><span>最近扫描时间</span></div>
      <div class="mini-paths">${matchedText}</div>`;
  }

  // Recommendations
  const recs = d.new_recommendations || [];
  const staleNote = catalogStale
    ? `<div class="note-item danger" style="margin-bottom:10px">目录已过期：已 ${esc(d.catalog.age_days ?? '?')} 天未更新（阈值 ${esc(d.catalog.stale_after_days ?? 180)} 天），NEW 标记可能失真；请更新目录或配置 Supabase 同步。</div>`
    : '';
  $('#dash-recs').innerHTML = staleNote + (recs.length ? recs.map((r) => {
    const m = r.model;
    return `<div class="rec-item">
      <div>
        <div class="rec-name">${esc(m.name)} <span class="badge new">NEW</span></div>
        <div class="rec-why">${esc(r.why)}</div>
      </div>
      <div class="rec-side"><div class="rec-size">${m.size_gb} GB</div><div class="muted small">${esc(m.fit.fit_label)}</div></div>
    </div>`;
  }).join('') : `<div class="muted small">暂无符合条件的未安装新模型；可在模型目录查看已上架的新模型。</div>`);

  // Tools
  const tools = env.tools || [];
  $('#env-ready').textContent = `${env.ready_count || 0}/${tools.length} 项就绪`;
  $('#tool-grid').innerHTML = tools.map((t) => {
    const ok = t.status === 'ready';
    const sub = t.version ? `v${String(t.version).replace(/^v/i, '')}` : (t.path || t.hint || '');
    return `<div class="tool" title="${esc(t.hint || '')}">
      <span class="dot ${ok ? 'ok' : 'off'}"></span>
      <div style="min-width:0"><b>${esc(t.name)}</b><small>${esc(sub)}</small></div>
    </div>`;
  }).join('');
}

/* --------------------------------------------------------------- tiers */
function selectTier(tierId) {
  state.activeTier = tierId;
  if (state.view !== 'tiers') {
    switchView('tiers');
  } else {
    syncUrl();
    renderTiers();
  }
}

function renderTiers() {
  const data = state.tiers;
  if (!data) {
    $('#tier-tabs').innerHTML = '';
    $('#tier-banner').innerHTML = '<div class="empty-plan">档位方案加载失败或尚未加载，请检查服务日志后刷新页面重试。</div>';
    $('#plan-grid').innerHTML = '';
    $('#tier-notes').innerHTML = '';
    $('#tier-roster').classList.add('hidden');
    return;
  }
  const plans = data.tiers;
  const active = plans.find((p) => p.tier.id === state.activeTier) || plans[plans.length - 1];
  state.activeTier = active.tier.id;
  const color = active.tier.color;
  const summary = active.summary;

  $('#tier-tabs').innerHTML = plans.map((p) => {
    const t = p.tier;
    const active = p.tier.id === state.activeTier;
    return `<button type="button" role="tab" id="tier-tab-${esc(t.id)}" aria-selected="${active ? 'true' : 'false'}" aria-controls="tier-banner" tabindex="${active ? '0' : '-1'}" class="tier-tab ${active ? 'active' : ''}" style="--tier-color:${esc(t.color)}" data-tier="${esc(t.id)}">
      <span><b>${esc(t.name)}</b><small>${esc(t.english)} · ${esc(t.risk)}风险</small></span><i></i>
    </button>`;
  }).join('');
  $('#tier-banner').setAttribute('aria-labelledby', `tier-tab-${active.tier.id}`);

  const bannerStats = [
    [`${summary.covered_categories}/${summary.category_count}`, '品类覆盖'],
    [`${summary.local_ready_count}`, '本机就绪'],
    [`${summary.total_model_size_gb} GB`, '方案体积'],
    [`${summary.estimated_download_gb} GB`, '待下载'],
  ];
  const tierCommands = [];
  active.categories.forEach((cat) => {
    const p = cat.primary;
    if (p && p.launch && p.launch.length) {
      tierCommands.push(`# ${cat.name} · ${p.model.name}`, ...p.launch, '');
    }
  });
  state.launchMap[`tier:${active.tier.id}`] = {
    title: `${active.tier.name}档 · 全部启动命令`,
    commands: tierCommands.length ? tierCommands : ['# 当前档位暂无可执行命令'],
  };
  $('#tier-banner').setAttribute('style', `--tier-color:${color}`);
  $('#tier-banner').innerHTML = `
    <div class="tier-banner-head">
      <div>
        <div class="eyebrow" style="color:${esc(color)}">${esc(active.tier.english)} · RISK ${esc(active.tier.risk)} · ${esc(active.tier.latency)}</div>
        <h2 style="color:${esc(color)}">${esc(active.tier.name)} ${active.tier.may_write_disk ? '<span class="badge danger" style="vertical-align:middle;font-size:12px">可能写入磁盘</span>' : (active.tier.memory_offload ? '<span class="badge" style="vertical-align:middle;font-size:12px">内存卸载 · 不写盘</span>' : '')} <span style="color:var(--text);font-size:15px;font-weight:600">${esc(active.tier.tagline)}</span></h2>
        <p>${esc(active.tier.description)}</p>
      </div>
      <div class="tier-banner-stats">
        ${bannerStats.map(([v, l]) => `<div class="tier-stat"><b>${esc(v)}</b><span>${esc(l)}</span></div>`).join('')}
        <button class="btn ghost" type="button" data-command-key="tier:${esc(active.tier.id)}">复制本档全部命令</button>
      </div>
    </div>`;

  $('#plan-grid').innerHTML = active.categories.map((cat) => {
    const p = cat.primary;
    if (!p) {
      const nearest = (cat.nearest_unusable || [])[0];
      return `<div class="card plan-card">
        <div class="plan-head"><div><div class="plan-cat">${esc(cat.name)} · ${esc(cat.name_en)}</div></div><span class="badge">未安排</span></div>
        <div class="empty-plan">${esc(cat.note || '该档位下暂无满足条件的模型')}</div>
        ${nearest ? `<div class="plan-reason">最接近：${esc(nearest.model.name)}（${nearest.model.size_gb} GB）— ${esc((nearest.fit.reasons || [])[0] || '')}</div>` : ''}
      </div>`;
    }
    const m = p.model;
    const fit = p.fit;
    const badges = [
      p.installed ? '<span class="badge local">本机已有</span>' : '',
      m.badge === 'new' ? '<span class="badge new">NEW</span>' : '',
      `<span class="badge ${fitClass(fit)}">${esc(fit.fit_label)}</span>`,
    ].filter(Boolean).join(' ');
    const alts = (cat.alternatives || []).map((a) => `<b>${esc(a.model.name)}</b>（${a.model.size_gb} GB${a.installed ? ' · 本机' : ''}）`).join('、');
    const nearest = (!alts && cat.nearest_unusable && cat.nearest_unusable.length)
      ? `未入选：${cat.nearest_unusable.map((a) => `${esc(a.model.name)}（${esc((a.fit.reasons || [])[0] || '不满足')}）`).join('；')}`
      : '';
    return `<div class="card plan-card">
      <div class="plan-head">
        <div><div class="plan-cat">${esc(cat.name)} · ${esc(cat.name_en)}</div><div class="plan-model">${esc(m.name)}</div></div>
        <div style="display:flex;flex-direction:column;gap:4px;align-items:flex-end">${badges}</div>
      </div>
      <div class="plan-quant">${esc(m.quant)}</div>
      <div class="plan-specs">
        <span class="tag">${m.size_gb} GB</span>
        <span class="tag">${esc(m.runtime)}</span>
        <span class="tag">${esc(m.release)}</span>
        <span class="tag">${esc(m.license)}</span>
      </div>
      <div class="fit-line"><b>${esc(fit.fit_label)}</b> · 工作集约 ${fit.required_gb} GB / 可用 ${fit.usable_memory_gb} GB<br>
        ${fit.vram_cap_gb} GB 显存 + ${fit.ram_offload_gb} GB 内存卸载${fit.uses_disk_streaming ? ` + ${fit.disk_stream_gb} GB SSD 流式` : ''}
      </div>
      <div class="plan-reason">${esc((fit.reasons || []).join('；'))}${(p.local_paths && p.local_paths.length) ? `<br>本机命中：<code>${esc(p.local_paths[0])}</code>` : ''}</div>
      ${(fit.warnings || []).length ? `<div class="plan-reason" style="color:#e6b566">⚠ ${(fit.warnings || []).map((w) => esc(w)).join('<br>')}</div>` : ''}
      ${alts ? `<div class="plan-alt">备选：${alts}</div>` : ''}
      ${nearest ? `<div class="plan-alt">${nearest}</div>` : ''}
      <div class="plan-actions">${commandButton({ ...m, launch: p.launch })}${sourceLink(m.source_url)}</div>
    </div>`;
  }).join('');

  // Notes
  const basis = summary.planning_basis || {};
  const notes = [
    ...(summary.resource_note ? [{ text: summary.resource_note, cls: active.tier.may_write_disk ? 'danger' : '' }] : []),
    { text: `策略：${active.tier.strategy}`, cls: '' },
    ...(basis.ram_note || basis.disk_note ? [{ text: `规划基准：${basis.ram_note || ''}；${basis.disk_note || ''}`, cls: '' }] : []),
    ...(summary.warnings || []).map((w, idx) => ({ text: w, cls: idx === 0 ? '' : 'danger' })),
  ];
  $('#tier-notes').innerHTML = notes.map((n) => `<div class="note-item ${n.cls}">${esc(n.text)}</div>`).join('');

  // Roster for extreme
  let rosterEl = $('#tier-roster');
  const roster = active.all_local_roster || [];
  if (roster.length) {
    state.launchMap = state.launchMap || {};
    const rows = roster.map((r) => {
      const m = r.model;
      state.launchMap[m.id] = { title: m.name, commands: r.launch };
      return `<div class="local-row">
        <div>
          <div class="local-name">${esc(m.name)} <span class="badge">${esc(r.category_name)}</span></div>
          <div class="local-path">${esc((r.local_paths || [])[0] || '')}</div>
        </div>
        <div class="local-right">
          <span class="local-size">${r.local_size_gb ?? m.size_gb} GB</span>
          <span class="badge ${fitClass(r.fit)}">${esc(r.fit.fit_label)}</span>
          <button class="btn ghost" data-command-model="${esc(m.id)}" style="padding:5px 9px;font-size:11px">命令</button>
        </div>
      </div>`;
    }).join('');
    rosterEl.innerHTML = `
      <div class="section-head compact">
        <h3>本机全资产上阵 <span class="muted small" style="font-weight:400">${roster.length} 项 · 已匹配 ${active.all_local_total_gb} GB</span></h3>
        <span class="badge danger">榨干档专属</span>
      </div>
      <p class="muted small" style="margin:0 0 12px">这些就是扫描到的本机已装模型：它们全部属于「榨干」方案的可调度资产，不是只能跑一个。按阶段串行执行即可把整套栈用起来。</p>
      <div class="local-list">${rows}</div>`;
    rosterEl.classList.remove('hidden');
  } else {
    rosterEl.classList.add('hidden');
  }
}

/* -------------------------------------------------------------- models */
async function ensureModels() {
  if (state.modelsLoaded) return;
  try {
    const data = await api('/api/v1/models');
    state.models = data.models || [];
    state.modelsLoaded = true;
    renderModels();
  } catch (err) {
    toast('模型目录加载失败：' + err.message);
  }
}

function renderModels() {
  const f = state.modelFilter;
  let list = state.models;
  if (f.category !== 'all') list = list.filter((m) => m.category === f.category);
  if (f.installedOnly) list = list.filter((m) => m.installed);
  if (f.q.trim()) {
    const tokens = f.q.toLowerCase().split(/\s+/).filter(Boolean);
    list = list.filter((m) => {
      const hay = `${m.name} ${m.vendor} ${m.quant} ${m.description} ${(m.tags || []).join(' ')} ${(m.capabilities || []).join(' ')}`.toLowerCase();
      return tokens.every((t) => hay.includes(t));
    });
  }

  $('#category-chips').innerHTML = CATEGORY_ORDER.map((c) => {
    const label = c === 'all' ? '全部' : `${CATEGORY_LABELS[c] || c}`;
    const count = c === 'all' ? state.models.length : state.models.filter((m) => m.category === c).length;
    return `<button class="chip ${f.category === c ? 'active' : ''}" data-category="${c}">${label} ${count}</button>`;
  }).join('');
  $('#models-count').textContent = `显示 ${list.length} / ${state.models.length} 个模型 · 新模型按 release 与目录标记排序`;

  $('#model-grid').innerHTML = list.length ? list.map((m) => {
    state.launchMap[m.id] = { title: m.name, commands: m.launch || [] };
    const badges = [
      m.installed ? '<span class="badge local">本机已有</span>' : (m.downloadable === false ? '<span class="badge">仅本机权重</span>' : ''),
      m.is_new ? '<span class="badge new">NEW</span>' : '',
      `<span class="badge ${fitClass(m.fit)}">${esc(m.fit.fit_label)}</span>`,
    ].filter(Boolean).join(' ');
    const evalTier = TIER_LABELS[m.fit.evaluated_in_tier] || m.fit.evaluated_in_tier || '';
    const tierMatrix = ['easy', 'balanced', 'hard', 'extreme'].map((tid) => {
      const tf = (m.fit_by_tier || {})[tid];
      if (!tf) return `<span class="tier-fit muted">${TIER_LABELS[tid]} 未评估</span>`;
      return `<span class="tier-fit ${fitClass(tf)}" title="${esc((tf.reasons || []).join('；'))}">${TIER_LABELS[tid]} ${esc(tf.fit_label)}</span>`;
    }).join('');
    return `<div class="card model-card">
      <div class="model-card-top">
        <div>
          <div class="model-vendor">${esc(m.vendor)} · ${esc(CATEGORY_LABELS[m.category] || m.category)} · ${esc(m.release)}</div>
          <div class="model-name">${esc(m.name)}</div>
        </div>
        <div style="display:flex;flex-direction:column;gap:4px;align-items:flex-end">${badges}</div>
      </div>
      <div class="model-desc">${esc(m.description)}</div>
      <div class="model-meta">
        <span class="tag">${m.size_gb} GB</span>
        <span class="tag">${esc(m.quant)}</span>
        <span class="tag">${esc(m.runtime)}</span>
        <span class="tag">${esc(m.license)}</span>
      </div>
      <div class="tier-matrix">${tierMatrix}</div>
      <ul class="model-highlights">${(m.highlights || []).slice(0, 3).map((h) => `<li>${esc(h)}</li>`).join('')}</ul>
      ${(m.fit.warnings || []).length ? `<div class="model-desc" style="color:#e6b566">⚠ ${(m.fit.warnings || []).map((w) => esc(w)).join('；')}</div>` : ''}
      <div class="model-foot">
        <div class="model-score">编辑打分：质量 <b>${m.quality_score}</b> · 速度 <b>${m.speed_score}</b> · ${esc(m.fit.fit_label)}${evalTier ? ` · 按${esc(evalTier)}档最佳评估` : ''}</div>
        <div class="model-links">${commandButton(m)}${sourceLink(m.source_url)}</div>
      </div>
    </div>`;
  }).join('') : `<div class="card pad muted">没有匹配的模型，试试清空搜索或切换分类。</div>`;
}

/* --------------------------------------------------------------- local */
function invalidateAfterCatalogChange() {
  state.modelsLoaded = false;
  state.fullRecs = null;
  state.localLoaded = false;
  state.local = null;
}

function scanTruncationText(loc) {
  if (!loc || !loc.truncated) return '';
  const reasons = { root_limit: '根目录超过上限', item_limit: '条目超过上限', deadline: '扫描超时' };
  const reason = loc.truncated_reason ? `（${reasons[loc.truncated_reason] || loc.truncated_reason}）` : '';
  return ` · 结果已截断${reason}`;
}

async function ensureLocal() {
  if (state.localLoaded && state.local) renderLocal();
  await ensureRoots();
  if (state.localLoaded && state.local) return;
  try {
    state.local = await api('/api/v1/local-models');
    state.localLoaded = true;
    renderLocal();
  } catch (err) {
    toast('本机模型加载失败：' + err.message);
  }
}

async function ensureRoots() {
  if (state.rootsLoaded) {
    renderRootsForm();
    return;
  }
  try {
    state.roots = await api('/api/v1/settings/roots');
    state.rootsLoaded = true;
    renderRootsForm();
  } catch (err) {
    toast('目录配置加载失败：' + err.message);
  }
}

function renderRootsForm() {
  const r = state.roots;
  if (!r) return;
  if (!state.rootsFormInitialized) {
    $('#roots-model').value = (r.model_roots || []).join('\n');
    $('#roots-comfy').value = r.comfyui_dir || '';
    $('#roots-llama').value = r.llama_cpp_dir || '';
    $('#roots-tools').value = r.tools_root || '';
    state.rootsFormInitialized = true;
  }
  const locks = r.env_locks || [];
  $('#roots-config-source').textContent = locks.length
    ? `环境变量生效中：${locks.join(' / ')}（会覆盖表单对应项）`
    : `写入 ${r.config_file || 'local_overrides.json'}`;
  const resultEl = $('#roots-result');
  if (state.rootsResult) {
    resultEl.className = `sync-result show ${state.rootsResult.ok ? 'ok' : 'err'}`;
    resultEl.textContent = state.rootsResult.message;
  }
}

async function saveRoots(event) {
  event.preventDefault();
  const modelRoots = $('#roots-model').value.split(/\r?\n/).map((s) => s.trim()).filter(Boolean);
  const payload = {
    model_roots: modelRoots,
    comfyui_dir: $('#roots-comfy').value.trim(),
    llama_cpp_dir: $('#roots-llama').value.trim(),
    tools_root: $('#roots-tools').value.trim(),
  };
  const btn = $('#btn-save-roots');
  btn.disabled = true;
  btn.textContent = '保存并重扫…';
  let res;
  try {
    res = await api('/api/v1/settings/roots', {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    });
  } catch (err) {
    state.rootsResult = { ok: false, message: '保存失败：' + err.message };
    renderRootsForm();
    toast('保存失败：' + err.message);
    btn.disabled = false;
    btn.textContent = '保存并重扫';
    return;
  }
  state.roots = res;
  state.rootsLoaded = true;
  state.rootsFormInitialized = false;
  const scan = res.scan || {};
  state.rootsResult = {
    ok: true,
    message: `目录配置已保存并重扫：${scan.count ?? 0} 个模型单元 / ${scan.total_size_gb ?? 0} GB / 命中 ${scan.installed_count ?? 0} 个目录模型${(scan.errors || []).length ? ` / ${scan.errors.length} 条警告` : ''}`,
  };
  state.localLoaded = false;
  state.modelsLoaded = false;
  state.fullRecs = null;
  try {
    const [local, dashboard, tiers] = await Promise.all([
      api('/api/v1/local-models'),
      api('/api/v1/dashboard'),
      api('/api/v1/tiers'),
    ]);
    state.local = local;
    state.localLoaded = true;
    state.dashboard = dashboard;
    state.tiers = tiers;
    renderAll();
    renderRootsForm();
    toast('目录配置已保存，已重新扫描本机模型');
  } catch (err) {
    // The PUT already succeeded; do not report a save failure for a refresh error.
    state.rootsResult.message += '（已保存，但刷新数据失败，请手动刷新）';
    renderRootsForm();
    toast('目录配置已保存，但刷新数据失败，请手动刷新：' + err.message);
  } finally {
    btn.disabled = false;
    btn.textContent = '保存并重扫';
  }
}

function renderLocal() {
  const loc = state.local;
  if (!loc) return;
  const installed = loc.installed_models || [];
  const stats = [
    [`${loc.count ?? 0}`, '扫描模型单元', ''],
    [`${loc.total_size_gb ?? 0} GB`, '本机模型总体积', ''],
    [`${installed.length}`, '命中目录的模型', installed.length ? 'good' : 'warn'],
    [`${loc.unmatched_count ?? 0}`, '未匹配组件 / 文件', ''],
  ];
  $('#local-stats').innerHTML = stats.map(([v, l, cls]) => `<div class="card stat"><div class="stat-label">${l}</div><div class="stat-value">${esc(v)}</div><div class="stat-foot ${cls}">${loc.scanned_at ? `扫描于 ${new Date(loc.scanned_at).toLocaleString('zh-CN', { hour12: false })}${scanTruncationText(loc)}` : '尚未扫描'}</div></div>`).join('');

  $('#local-installed').innerHTML = installed.length ? installed.map((m) => `
    <div class="local-row">
      <div>
        <div class="local-name">${esc(m.model_name)} <span class="badge local">已匹配</span></div>
        <div class="local-path">${esc((m.matched_files || []).slice(0, 2).join(' · '))}</div>
      </div>
      <div class="local-right"><span class="local-size">${m.local_size_gb} GB</span><span class="muted small">${(m.matched_files || []).length} 个文件</span></div>
    </div>`).join('') : `<div class="muted small">还没有命中目录的模型。点击「开始扫描」或检查 LAH_MODEL_ROOTS 是否包含你的模型目录。</div>`;

  const unmatched = loc.unmatched || [];
  $('#local-unmatched-count').textContent = `共 ${loc.unmatched_count ?? unmatched.length} 项，显示前 ${unmatched.length} 项`;
  $('#local-unmatched').innerHTML = unmatched.length ? unmatched.map((it) => `
    <div class="local-row">
      <div><div class="local-name">${esc(it.name)} <span class="badge">${esc(it.category)}</span></div><div class="local-path">${esc(it.path)}</div></div>
      <div class="local-right"><span class="local-size">${it.size_gb} GB</span></div>
    </div>`).join('') : `<div class="muted small">没有未匹配项。</div>`;
}

const MAX_STARTUP_SCAN_RETRIES = 5;

async function scanLocal(opts = {}) {
  if (state.scanning) return;
  const startupRetry = Number.isInteger(opts.startupRetry) ? opts.startupRetry : 0;
  state.scanning = true;
  const btns = [$('#btn-rescan'), $('#btn-scan-now')];
  btns.forEach((b) => { if (b) { b.disabled = true; if (b.id === 'btn-scan-now') b.textContent = '扫描中…'; } });
  try {
    const local = await api('/api/v1/local-models/scan', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: '{}' });
    state.local = local;
    state.localLoaded = true;
    state.modelsLoaded = false;
    state.fullRecs = null;
    const [dashboard, tiers] = await Promise.all([api('/api/v1/dashboard'), api('/api/v1/tiers')]);
    state.dashboard = dashboard;
    state.tiers = tiers;
    state.syncStatus = await api('/api/v1/catalog/status');
    renderAll();
    if (!opts.silent) toast(`扫描完成：${local.count} 个单元 / ${local.total_size_gb} GB / 命中 ${(local.installed_models || []).length} 个目录模型${scanTruncationText(local)}`);
  } catch (err) {
    if (opts.silent && err.status === 409) {
      // A background startup scan is still running; retry quietly with a
      // bounded backoff instead of looping forever.
      if (startupRetry < MAX_STARTUP_SCAN_RETRIES) {
        const nextRetry = startupRetry + 1;
        setTimeout(() => scanLocal({ silent: true, startupRetry: nextRetry }), Math.min(1000 * nextRetry, 5000));
      } else {
        toast('后台扫描仍在进行，请稍后手动点击“开始扫描”');
      }
      return;
    }
    toast('扫描失败：' + err.message);
  } finally {
    state.scanning = false;
    btns.forEach((b) => { if (b) { b.disabled = false; if (b.id === 'btn-scan-now') b.textContent = '开始扫描'; } });
  }
}

/* ---------------------------------------------------------------- sync */
async function ensureSyncView() {
  renderSync();
  if (state.fullRecs) return;
  try {
    state.fullRecs = await api('/api/v1/recommendations/new');
    renderSync();
  } catch (err) {
    toast('推荐加载失败：' + err.message);
  }
}

function statusPill(status) {
  if (!status) return ['未配置', ''];
  if (status.configured) {
    return status.last_sync ? [`已同步 v${status.last_sync.version}`, 'ok'] : ['已配置 · 待同步', 'ok'];
  }
  return ['未配置 · 本地目录', 'err'];
}

function renderSync() {
  const st = state.syncStatus || (state.dashboard && state.dashboard.supabase) || {};
  const [pillText, pillCls] = statusPill(st);
  const pill = $('#sync-status-pill');
  pill.textContent = pillText;
  pill.className = `pill ${pillCls}`;

  const sourceEl = $('#sync-catalog-source');
  if (sourceEl) {
    const remoteActive = st.catalog_source === 'remote';
    sourceEl.textContent = `当前生效目录：${remoteActive ? '远程快照' : '内置目录'} · v${st.local_catalog_version ?? '—'}`
      + (st.cache_present ? ` · 远程缓存${remoteActive ? '已应用' : '待生效'}` : ' · 无远程缓存');
  }
  const resetBtn = $('#btn-catalog-reset');
  if (resetBtn) resetBtn.disabled = !st.cache_present;

  if (!state.syncFormInitialized) {
    $('#sb-url').value = st.url || '';
    $('#sb-auto').checked = !!st.auto_sync;
    state.syncFormInitialized = true;
  }

  const resultEl = $('#sync-result');
  if (state.syncResult) {
    resultEl.className = `sync-result show ${state.syncResult.updated ? 'ok' : (state.syncResult.status === 'error' ? 'err' : '')}`;
    resultEl.textContent = `[${state.syncResult.status}] ${state.syncResult.message}`;
  }

  const recs = state.fullRecs ? state.fullRecs.items : [];
  const meta = $('#rec-meta');
  if (state.fullRecs) {
    meta.textContent = `目录 v${state.fullRecs.catalog_version} · 截止月份 ${state.fullRecs.cutoff_month} · ${state.fullRecs.count} 个候选${state.fullRecs.catalog_stale ? ` · 目录已过期（${state.fullRecs.catalog_age_days ?? '?'} 天未更新）` : ''}`;
  }
  const list = recs.length ? recs.map((r) => {
    const m = r.model;
    return `<div class="rec-item">
      <div style="flex:1;min-width:0">
        <div class="rec-name">${esc(m.name)} <span class="badge new">NEW</span> <span class="badge">${esc(m.release)}</span> <span class="badge ${fitClass(m.fit)}">${esc(m.fit.fit_label)}</span></div>
        <div class="rec-why">${esc(r.why)} · ${esc(m.vendor)} · ${esc(m.quant)}</div>
      </div>
      <div class="rec-side">
        <div class="rec-size">${m.size_gb} GB</div>
        <div class="muted small">${esc(m.runtime)} · 质量 ${m.quality_score}</div>
      </div>
    </div>`;
  }).join('') : `<div class="muted small">暂无满足硬件条件且未安装的新模型推荐。更新目录到更高版本后会自动出现。</div>`;
  $('#sync-recs').innerHTML = list;
}

async function saveSupabase(event) {
  event.preventDefault();
  const url = $('#sb-url').value.trim();
  const anonKey = $('#sb-key').value.trim();
  const clearAnonKey = $('#sb-clear-key').checked;
  const clearUrl = $('#sb-clear-url').checked;
  const autoSync = $('#sb-auto').checked;
  const payload = { auto_sync: autoSync, clear_anon_key: clearAnonKey, clear_url: clearUrl };
  if (url && !clearUrl) payload.url = url;
  if (anonKey && !clearAnonKey) payload.anon_key = anonKey;
  try {
    const res = await api('/api/v1/settings/supabase', {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    });
    state.syncStatus = res;
    if (state.dashboard) state.dashboard.supabase = res;
    $('#sb-key').value = '';
    $('#sb-clear-key').checked = false;
    $('#sb-clear-url').checked = false;
    $('#sb-url').value = res.url || '';
    state.syncResult = { status: 'saved', updated: false, message: 'Supabase 配置已保存到本地数据目录的 settings.json（anon key 不会回显）。现在可以点击「立即拉取最新目录」。' };
    renderSync();
    renderSidebar();
    renderDashboard();
    toast('Supabase 配置已保存');
  } catch (err) {
    state.syncResult = { status: 'error', updated: false, message: '保存失败：' + err.message };
    renderSync();
    toast('保存失败：' + err.message);
  }
}

async function syncCatalog() {
  const buttons = [$('#btn-quick-sync'), $('#btn-sync-manual')].filter(Boolean);
  const labels = buttons.map((b) => b.textContent);
  buttons.forEach((b, i) => {
    b.disabled = true;
    b.textContent = i === 0 ? '同步中…' : '同步中…';
  });
  let res;
  try {
    res = await api('/api/v1/catalog/sync', { method: 'POST' });
  } catch (err) {
    state.syncResult = { status: 'error', updated: false, message: '同步失败：' + err.message };
    toast('同步失败：' + err.message);
    renderSync();
    return;
  } finally {
    buttons.forEach((b, i) => {
      b.disabled = false;
      b.textContent = labels[i];
    });
  }
  state.syncResult = res;
  const changeBits = [];
  if (res.updated && res.changes) {
    if (res.changes.added_count) changeBits.push(`新增 ${res.changes.added_count}`);
    if (res.changes.changed_count) changeBits.push(`修改 ${res.changes.changed_count}`);
    if (res.changes.removed_count) changeBits.push(`移除 ${res.changes.removed_count}`);
  }
  toast(changeBits.length ? `${res.message}（${changeBits.join(' / ')}）` : res.message);
  if (res.updated) {
    invalidateAfterCatalogChange();
  }
  // Refresh failures must never overwrite an already-completed sync result.
  const [dashboardRes, tiersRes, statusRes] = await Promise.allSettled([
    api('/api/v1/dashboard'),
    api('/api/v1/tiers'),
    api('/api/v1/catalog/status'),
  ]);
  const failed = [];
  if (dashboardRes.status === 'fulfilled') state.dashboard = dashboardRes.value;
  else failed.push('总览');
  if (tiersRes.status === 'fulfilled') state.tiers = tiersRes.value;
  else failed.push('档位方案');
  if (statusRes.status === 'fulfilled') state.syncStatus = statusRes.value;
  else failed.push('同步状态');
  renderAll();
  if (state.view === 'sync') ensureSyncView();
  if (failed.length) toast(`目录同步已完成，但刷新${failed.join('、')}失败，请稍后重试`);
}

async function resetRemoteCatalog() {
  if (!window.confirm('确定删除远程目录快照并恢复内置目录？')) return;
  const btn = $('#btn-catalog-reset');
  if (btn) btn.disabled = true;
  let res;
  try {
    res = await api('/api/v1/catalog/remote', { method: 'DELETE' });
  } catch (err) {
    state.syncResult = { status: 'error', updated: false, message: '恢复失败：' + err.message };
    toast('恢复失败：' + err.message);
    renderSync();
    if (btn) btn.disabled = false;
    return;
  }
  state.syncResult = res;
  invalidateAfterCatalogChange();
  toast(res.message);
  const [dashboardRes, tiersRes, statusRes] = await Promise.allSettled([
    api('/api/v1/dashboard'),
    api('/api/v1/tiers'),
    api('/api/v1/catalog/status'),
  ]);
  const failed = [];
  if (dashboardRes.status === 'fulfilled') state.dashboard = dashboardRes.value;
  else failed.push('总览');
  if (tiersRes.status === 'fulfilled') state.tiers = tiersRes.value;
  else failed.push('档位方案');
  if (statusRes.status === 'fulfilled') state.syncStatus = statusRes.value;
  else failed.push('同步状态');
  renderAll();
  if (state.view === 'sync') ensureSyncView();
  if (failed.length) toast(`已恢复内置目录，但刷新${failed.join('、')}失败，请稍后重试`);
}

/* ------------------------------------------------------------- dialog */
function isRemoteCatalogActive() {
  return !!(state.syncStatus && state.syncStatus.catalog_source === 'remote');
}

function openCommandDialog(modelId) {
  const entry = state.launchMap[modelId];
  if (!entry) return;
  const dlg = $('#command-dialog');
  state.dialogReturnFocus = document.activeElement;
  $('#dialog-title').textContent = entry.title;
  $('#dialog-code').textContent = (entry.commands || []).join('\n') || '暂无启动命令';
  const remote = isRemoteCatalogActive();
  const warning = $('#dialog-remote-warning');
  if (warning) warning.hidden = !remote;
  const downloadBtn = $('#dialog-download');
  if (downloadBtn) {
    downloadBtn.disabled = remote;
    downloadBtn.title = remote ? '远程目录命令不提供脚本下载，请先核对来源与参数' : '';
  }
  if (typeof dlg.showModal === 'function') dlg.showModal();
}

function downloadDialogScript() {
  if (isRemoteCatalogActive()) {
    toast('当前目录来自远程快照，已禁用脚本下载；请先核对命令来源');
    return;
  }
  const text = $('#dialog-code').textContent;
  const platform = (navigator.userAgentData && navigator.userAgentData.platform) || navigator.platform || navigator.userAgent || '';
  const isWindows = /win/i.test(platform);
  const ext = isWindows ? 'ps1' : 'sh';
  const header = isWindows
    ? '# Local AI Hub 启动脚本（PowerShell 5.1+）\n\n'
    : '#!/usr/bin/env bash\nset -euo pipefail\n\n';
  // PowerShell 5.1 decodes BOM-less UTF-8 as the active ANSI code page,
  // mangling Chinese comments and paths; prepend BOM only for .ps1.
  const bom = isWindows ? '\ufeff' : '';
  const blob = new Blob([bom + header + text + '\n'], { type: 'text/plain;charset=utf-8' });
  const url = URL.createObjectURL(blob);
  const link = document.createElement('a');
  link.href = url;
  link.download = `local-ai-hub-launch.${ext}`;
  document.body.appendChild(link);
  link.click();
  link.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
  toast(`已下载启动脚本（.${ext}）`);
}

async function copyDialogCode() {
  const text = $('#dialog-code').textContent;
  try {
    await navigator.clipboard.writeText(text);
    toast('已复制到剪贴板');
  } catch (_) {
    const ta = document.createElement('textarea');
    ta.value = text;
    document.body.appendChild(ta);
    ta.select();
    document.execCommand('copy');
    ta.remove();
    toast('已复制到剪贴板');
  }
}

window.addEventListener('DOMContentLoaded', init);