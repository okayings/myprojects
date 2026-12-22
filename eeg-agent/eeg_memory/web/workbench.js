const glyphs = {
  wave: '<path d="M2 12h4l2-5 4 10 3-13 3 8h4"/>',
  grid: '<rect x="3" y="3" width="7" height="7" rx="1"/><rect x="14" y="3" width="7" height="7" rx="1"/><rect x="3" y="14" width="7" height="7" rx="1"/><rect x="14" y="14" width="7" height="7" rx="1"/>',
  pulse: '<circle cx="12" cy="12" r="9"/><path d="M5 12h4l2-4 2 8 2-4h4"/>',
  chart: '<path d="M4 4v16h16M8 15v-3m4 3V7m4 8v-5m4 5V5"/>',
  file: '<path d="M13 3H6a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V10zm0 0v7h7M8 14h8m-8 3h6"/>',
  sliders: '<path d="M4 7h7m4 0h5M4 12h3m4 0h9M4 17h11m4 0h1"/><circle cx="13" cy="7" r="2"/><circle cx="9" cy="12" r="2"/><circle cx="17" cy="17" r="2"/>',
  user: '<circle cx="12" cy="8" r="3"/><path d="M5 20v-2a7 5 0 0 1 14 0v2"/>',
  play: '<path d="m8 5 11 7-11 7z"/>', stop: '<rect x="6" y="6" width="12" height="12" rx="2"/>',
  clock: '<circle cx="12" cy="12" r="9"/><path d="M12 7v5l3 2"/>',
  spark: '<path d="m12 3 2.5 6.5L21 12l-6.5 2.5L12 21l-2.5-6.5L3 12l6.5-2.5z"/>',
  shield: '<path d="m12 3 8 3v5c0 5-3 8-8 10-5-2-8-5-8-10V6z"/><path d="m8.5 12 2.5 2.5 4.5-5"/>',
  download: '<path d="M12 3v12m-4-4 4 4 4-4M5 16v4h14v-4"/>',
  close: '<path d="m6 6 12 12M18 6 6 18"/>', menu: '<path d="M4 6h16M4 12h16M4 18h16"/>',
  info: '<circle cx="12" cy="12" r="9"/><path d="M12 11v5m0-8h.01"/>',
};
const icon = (name) => `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${glyphs[name] || ''}</svg>`;
const byId = (id) => document.getElementById(id);
const esc = (text) => String(text).replace(/[&<>"']/g, (c) => ({'&':'&amp;', '<':'&lt;', '>':'&gt;', '"':'&quot;', "'":'&#39;'})[c]);
const clock = (seconds) => `${String(Math.floor(seconds / 60)).padStart(2, '0')}:${String(Math.floor(seconds % 60)).padStart(2, '0')}`;
const dateLabel = (value) => new Date(value).toLocaleString('zh-CN', {year:'numeric', month:'2-digit', day:'2-digit', hour:'2-digit', minute:'2-digit', hour12:false});
const CHANNELS = [
  {name:'Fp1', color:'#128573'}, {name:'Fp2', color:'#3e75ad'},
  {name:'C3', color:'#7b66ad'}, {name:'C4', color:'#b67142'},
];
const HZ = 256;
const RECORDED = {
  id:'I04-EEG-02', title:'离线情绪分析验证', subject:'I04 验证样例', origin:'真实离线样例',
  time:'2026-12-03T02:50:58.996932+00:00', positive:0.4532185809988831, evidence:'I04 / memory-next / emo-002 / analysis-prediction',
};
const defaults = {pet:true, notifications:true, memory:true, model:'deepseek-flash', budget:16};
const pages = {'agent-run':'Agent', overview:'工作台总览', capture:'脑电采集', analysis:'信号分析', clinical:'医护工作台', reports:'报告中心', agent:'助手设置', account:'账户中心'};
const emptyReplay = () => ({sources:null, history:null, selected:null, choice:null, file:null, pendingFile:null,
                           run:null, operation:null, runId:null, polling:false, error:''});
const emptyClinical = () => ({token:'', runId:null, record:'', mode:'emotion', view:null, polling:false, draft:null,
                              literature:null, report:null, memoryEnabled:false, memory:null,
                              captureSources:[], live:null, livePolling:false, livePreview:null, followCapture:false,
                              patientBindings:[], patientWorkflow:null, patientPolling:false, followWorkflow:false,
                              historyRequiresVerification:false});
const state = {
  page:'agent-run', account:null, auth:'login', verification:null, preferences:{...defaults},
  replayEnabled:false, replay:emptyReplay(),
  capture:{id:null, subject:'EEG-001', started:null, duration:0, window:5}, analyzing:false, result:null,
  reports:[], selected:RECORDED.id, petOpen:false, toast:null, message:'等待任务', generation:0, clinical:emptyClinical(),
  events:[{title:'工作台已就绪', detail:'可启动合成采集或查看离线样例。', time:new Date(), info:true}],
};

function loadLocal(key, fallback) {
  try { return JSON.parse(localStorage.getItem(key)) ?? fallback; } catch { return fallback; }
}

function saveLocal(key, value) {
  try { localStorage.setItem(key, JSON.stringify(value)); } catch { /* 页面内状态仍可使用。 */ }
}

function loadReports() {
  state.reports = loadLocal(`eeg-ui-reports:${state.account?.email ?? 'guest'}`, []);
  state.selected = RECORDED.id;
}

async function api(path, method = 'GET', body, operatorToken) {
  const binary = typeof Blob !== 'undefined' && body instanceof Blob;
  const headers = body === undefined ? {} : {'Content-Type':'application/json'};
  if (binary) headers['Content-Type'] = 'application/octet-stream';
  if (operatorToken) headers['X-EEG-Operator'] = operatorToken;
  const response = await fetch(`/api/${path}`, {
    method, headers,
    body:binary || body === undefined ? body : JSON.stringify(body),
  });
  const data = await response.json();
  if (!response.ok) {
    const error = new Error(typeof data.detail === 'string' ? data.detail : '请核对填写内容后重试。');
    error.status = response.status;
    throw error;
  }
  return data;
}

function go(page) {
  if (state.page === page) render();
  else location.hash = page;
}

function route(change) {
  const target = location.hash.slice(1);
  state.page = Object.hasOwn(pages,target) ? target : 'agent-run';
  byId('sidebar').classList.remove('open');
  document.querySelector('.mobile-menu').setAttribute('aria-expanded','false');
  render();
  if (['analysis','overview'].includes(state.page)) void loadReplayHistory();
  if (change) byId('content').focus({preventScroll:true});
  window.scrollTo(0,0);
}

function toast(message) {
  window.clearTimeout(state.toast);
  byId('toast').textContent = message;
  byId('toast').hidden = false;
  state.toast = window.setTimeout(() => { byId('toast').hidden = true; }, 3800);
}

function event(title, detail, info = false) {
  state.events.unshift({title, detail, time:new Date(), info});
  state.events = state.events.slice(0, 8);
  state.message = title;
  if (state.preferences.notifications) toast(title);
}

const currentDuration = () => state.capture.started === null ? state.capture.duration : Math.min(120, (performance.now() - state.capture.started) / 1000);
const phase = () => state.capture.started !== null ? '采集中' : state.analyzing ? '分析中' : state.result ? '分析完成' : state.capture.duration ? '已停止' : '待采集';
const allReports = () => [...state.reports, RECORDED];
const capturedReports = () => state.reports.length;
const button = (label, action, style = '', glyph = '', attrs = '') => `<button type="button" class="button ${style}" data-action="${action}" ${attrs}>${glyph ? icon(glyph) : ''}${label}</button>`;
const link = (label, page, style = '', glyph = '') => `<a class="button ${style}" href="#${page}">${glyph ? icon(glyph) : ''}${label}</a>`;
const badge = (label, color = '') => `<span class="badge ${color}">${label}</span>`;
const head = (title, description, action = '') => `<div class="page-head"><div><h1>${title}</h1><p>${description}</p></div>${action}</div>`;
const panelHead = (title, subtitle = '', action = '') => `<div class="panel-heading"><div><h2>${title}</h2>${subtitle ? `<p class="panel-sub">${subtitle}</p>` : ''}</div>${action}</div>`;
const panel = (title, content, subtitle = '', action = '') => `<section class="panel">${panelHead(title,subtitle,action)}${content}</section>`;

function renderNav() {
  const navLink = (page, title, glyph) => `<a class="nav-link" href="#${page}"${state.page === page ? ' aria-current="page"' : ''}>${icon(glyph)}${title}</a>`;
  byId('nav').innerHTML = `<div class="nav-section"><span class="nav-label">工作空间</span>${navLink('agent-run','Agent','spark')}${navLink('capture','脑电采集','pulse')}${navLink('analysis','信号分析','chart')}${navLink('overview','工作台总览','grid')}${navLink('clinical','医护工作台','shield')}${navLink('reports','报告中心','file')}</div><div class="nav-section"><span class="nav-label">偏好与账户</span>${navLink('agent','助手设置','sliders')}${navLink('account','账户中心','user')}</div>`;
  byId('breadcrumb').textContent = pages[state.page];
  const account = byId('account');
  account.innerHTML = `<span class="avatar">${state.account ? esc(Array.from(state.account.name)[0]) : icon('user')}</span><span class="account-name">${state.account ? esc(state.account.name) : '登录 / 注册'}</span>`;
  account.setAttribute('aria-label', state.account ? '打开账户中心' : '登录或注册');
}

function robot(large = false) {
  return `<span aria-hidden="true" class="robot ${large ? 'large' : ''} ${companionStatus().busy ? 'busy' : ''}"><span class="robot-head"><span class="robot-face"><i></i><i></i></span></span></span>`;
}

function companionStatus() {
  if (state.page === 'agent-run' && state.replay.run) {
    const status = state.replay.run.status;
    return {label:replayStates[status] || '查看 Agent 任务',busy:['queued','running'].includes(status)};
  }
  if (state.page === 'clinical') {
    const {live, patientWorkflow, followWorkflow, view} = state.clinical;
    if (live && ['created','recording'].includes(live.state)) {
      return {label:live.stop_requested ? '正在停采' : '脑电采集中',busy:true};
    }
    if (view?.status === 'memory_review_required') return {label:'记忆版本需复核',busy:false};
    if (followWorkflow && patientWorkflow) {
      const phase = patientWorkflow.state;
      const label = {verifying:'正在核验身份',analyzing:'正在分析情绪',completed:'联合分析完成',
                     awaiting_reconciliation:'会话等待接续',identity_blocked:'身份核验未通过',
                     registration_changed:'登记已变化'}[phase] || '联合会话需复核';
      return {label,busy:phase === 'verifying' || phase === 'analyzing'};
    }
    if (view) {
      const phase = view.analysis_status;
      return {label:{queued:'脑电任务排队',running:'正在分析脑电',succeeded:'脑电分析完成',
                     pending_review:'等待人工复核',failed:'分析失败'}[phase] || '请查看任务状态',
              busy:phase === 'queued' || phase === 'running'};
    }
  }
  return {label:state.message,busy:state.capture.started !== null || state.analyzing};
}

function refreshCompanion() {
  const launch = byId('companion')?.querySelector('.pet-launch');
  if (!launch) return;
  const status = companionStatus();
  launch.querySelector('small').textContent = status.label;
  launch.querySelector('.robot').classList.toggle('busy',status.busy);
}

function renderPet() {
  const pet = byId('companion');
  pet.hidden = !state.preferences.pet || state.page === 'account';
  pet.innerHTML = `${state.petOpen ? `<div class="pet-bubble" id="pet-feedback">${panelHead('操作反馈','当前浏览器会话',`<button class="icon-button" data-action="close-pet" aria-label="收起桌宠">${icon('close')}</button>`)}${activity(3)}${link('助手设置','agent','quiet','sliders')}</div>` : ''}<button type="button" class="pet-launch" data-action="pet" aria-label="${state.petOpen ? '收起' : '展开'} Agent 桌宠" aria-expanded="${state.petOpen}">${robot()}<span><strong>Agent 助手</strong><small>${esc(companionStatus().label)}</small></span></button>`;
}

function activity(limit = 3) {
  return `<ol class="activity">${state.events.slice(0,limit).map((e) => `<li><span class="event-mark ${e.info ? 'info' : ''}"></span><div><strong>${esc(e.title)}</strong><p>${esc(e.detail)}</p></div><time>${e.time.toLocaleTimeString('zh-CN',{hour:'2-digit',minute:'2-digit',hour12:false})}</time></li>`).join('')}</ol>`;
}

function tile(label, value, unit, note, glyph, style = '') {
  return `<div class="stat"><span class="tile-icon ${style}">${icon(glyph)}</span><span class="stat-label">${label}</span><div class="stat-value">${value}${unit ? `<em>${unit}</em>` : ''}</div><div class="stat-note">${note}</div></div>`;
}

function waveform(large = false) {
  const toggle = `<div class="segmented" aria-label="显示时窗">${[5,10,20].map((n) => `<button type="button" aria-pressed="${n === state.capture.window}" data-action="window" data-value="${n}" ${state.analyzing ? 'disabled' : ''}>${n} 秒</button>`).join('')}</div>`;
  return `<section class="panel wave-panel ${large ? 'large-wave' : ''}">${panelHead('EEG 信号预览','4 通道 · 256 Hz · 合成信号',toggle)}<div class="wave-area"><canvas id="waveform" role="img" aria-label="四通道合成 EEG 波形，单位微伏"></canvas></div><div class="plot-footer"><span>振幅 µV · 相对时间 s</span><span>${state.capture.started !== null ? '实时模拟采样' : state.capture.duration ? '采集回放' : '示例波形'}</span></div></section>`;
}

function sessionPanel() {
  const c = state.capture;
  return panel('当前会话', `<div class="session-title"><span class="tile-icon">${icon('user')}</span><div><strong>${esc(c.subject)}</strong><small>合成演示会话</small></div></div><ol class="session-steps"><li class="${c.duration || c.started !== null ? 'done' : ''}"><span>01</span><div><strong>采集信号</strong><small>${c.started !== null ? '正在模拟采样' : c.duration ? '已停止，可进行分析' : '创建一段合成 EEG'}</small></div></li><li class="${state.result ? 'done' : ''}"><span>02</span><div><strong>分析窗口</strong><small>计算逐通道 RMS</small></div></li><li class="${state.reports.some((report) => c.id && report.captureId === c.id) ? 'done' : ''}"><span>03</span><div><strong>生成报告</strong><small>预览并导出分析记录</small></div></li></ol><div class="actions">${link(c.duration ? '继续分析' : '开始采集',c.duration ? 'analysis' : 'capture','quiet','play')}</div>`);
}

function reportTable(limit = Infinity) {
  return `<div class="table-wrap"><table><thead><tr><th scope="col">报告</th><th scope="col">来源</th><th scope="col">操作</th></tr></thead><tbody>${allReports().slice(0,limit).map((r) => `<tr><td>${esc(r.title)}</td><td>${badge(esc(r.origin),r.channels ? 'neutral' : '')}</td><td><button type="button" class="table-button" data-action="report" data-id="${esc(r.id)}" aria-label="预览 ${esc(r.title)}">预览</button></td></tr>`).join('')}</tbody></table></div>`;
}

function overview() {
  if (state.replayEnabled) {
    return head('工作台总览','回看近期的 EEG 分析记录。',link('打开 Agent','agent-run','primary','spark')) +
      panel('最近分析',state.account ? `<div id="replay-history">${replayHistoryRows()}</div>` :
        link('登录后回看','account','quiet','user'));
  }
  const captureAction = state.capture.started !== null ? button('停止采集','stop','primary','stop') : link('新建采集','capture','primary','play');
  return `${head('脑电研究工作台','面向阿尔茨海默症研究的信号预览、分析与报告。',captureAction)}<div class="workspace-note">${icon('info')}<span>当前为合成信号演示。真实情绪结果可在分析页查看归档样例。</span></div><div class="stats">${tile('当前状态',phase(),'','合成 EEG 会话','pulse')}${tile('采集时长',`<span data-elapsed>${clock(currentDuration())}</span>`,'','单次最多 2 分钟','clock','amber')}${tile('本地报告',capturedReports(),'份','另有 1 份归档情绪样例','file')}</div><div class="split">${waveform()}${sessionPanel()}</div><div class="split equal">${panel('最近报告',reportTable(3),'',link('查看全部','reports','quiet'))}${panel('操作动态',activity(),'当前浏览器会话')}</div><div class="capability-line">${icon('shield')}<span>EEG 身份认证 · 待接入</span><span class="dot-divider">·</span><span>设备采集 · 待接入</span></div>`;
}

const replayNames = {native_emotion:'30 通道情绪脑电', raw_identity:'500 Hz 原始身份脑电',
                     prepared_identity:'已预处理的身份脑电', edf:'原始 EDF 脑电',
                     uploaded_edf:'本次导入的 EDF', uploaded_mat:'本次导入的 MAT'};
const replayStates = {queued:'等待执行',running:'正在分析',succeeded:'分析完成',failed:'分析失败',
                      waiting_input:'输入需核对',cancelled:'已取消',interrupted:'执行中断'};
const replayTools = {inspect_recording:'检查脑电输入',read_protocol:'核对处理配方',prepare_eeg:'准备模型输入',
                     measure_rms:'计算逐通道 RMS',feature_summary:'汇总信号结果',
                     emotion_classification:'执行情绪识别',subject_verification:'执行身份核验'};
const replayRoles = {data_processing:'数据处理 Agent',recognition_analysis:'识别分析 Agent'};
const replayPolicy = {
  native_emotion:['按原生配方准备 30 通道、250 Hz 的 10 秒窗口，交给冻结情绪模型。','该登记记录没有匹配的身份查询配方与模板。'],
  raw_identity:['对完整 500 Hz 记录滤波，按事件选窗，重采样至 300 Hz 并去均值。','该记录未登记为情绪模型的原生输入。'],
  prepared_identity:['校验既有 300 Hz 窗口和模板，复用窗口直接核验。','该记录未登记为情绪模型的原生输入。'],
  edf:['检查登记信号并选窗，计算逐通道 RMS。','该来源缺少冻结情绪与身份模型所需的输入配方。'],
  uploaded_edf:['检查本次信号的通道、单位及有效时间窗，计算逐通道 RMS。',
                '情绪识别缺少匹配的原生配方。身份核验缺少本次声明身份与可信模板。'],
  uploaded_mat:['按已确认的变量、方向和采样率检查信号，并选择合适的分析窗口。',
                '通用 MAT 配置用于信号分析。情绪与身份模型需要各自的受支持输入方案。'],
};

function replaySourceLabel(source) {
  return `${replayNames[source.kind] || '登记 EEG'} · ${source.record}`;
}

function replayInputChoices(replay) {
  return (replay.file ? replay.file.matches : replay.sources) ?? [];
}

function replayInputDetails(source) {
  if (!source) return '选择记录后可核对输入规格。';
  if (source.kind === 'uploaded_edf') {
    return `${source.channel_count} 通道 · ${source.sampling_hz} Hz · ${source.duration_s} 秒`;
  }
  const details = {native_emotion:'30 通道 · 250 Hz · 10 秒',
                   raw_identity:'500 Hz 原始信号 · 带事件信息',
                   prepared_identity:'18 通道 · 300 Hz · 4 秒',
                   edf:'原始 EDF · 采样率与通道将在分析时检查'}[source.kind];
  return details + (Number.isInteger(source.start_sample) ? ` · 窗口从第 ${source.start_sample} 点开始` : '');
}

function replayInput() {
  return panel('EEG 数据输入',`<label class="field">从电脑选择 EEG 文件
    <input id="replay-file" type="file" accept=".mat,.edf,.npy" aria-describedby="replay-file-help"></label>
    <p id="replay-file-help" class="panel-sub">EDF 可直接读取，新的 MAT 可配置后分析。NPY 支持已登记样例。文件留在本机。</p>
    <div id="replay-input-state">${replayInputState()}</div>`);
}

function matInputForm(file) {
  const variables = file.catalog.variables;
  const saved = file.settings;
  const selected = (field, value) => saved?.[field] === value ? ' selected' : '';
  const options = variables.map((item) =>
    `<option value="${esc(item.name)}"${selected('variable',item.name)}>${esc(item.name)} · ${item.shape.join(' × ')} · ${esc(item.dtype)}</option>`).join('');
  return `<form id="replay-mat-config">
    <label class="field">信号矩阵<select name="variable" required>
      ${variables.length === 1 ? '' : `<option value=""${saved ? '' : ' selected'} disabled>选择包含 EEG 的矩阵</option>`}${options}</select></label>
    <div class="field-grid">
      <label class="field">矩阵方向<select name="layout" required>
        <option value=""${saved ? '' : ' selected'} disabled>选择矩阵方向</option>
        <option value="channels_first"${selected('layout','channels_first')}>通道 × 样本</option>
        <option value="samples_first"${selected('layout','samples_first')}>样本 × 通道</option></select></label>
      <label class="field">采样率（Hz）<input name="sampling_hz" type="number" min="1" max="8192" step="1" value="${saved?.sampling_hz ?? ''}" required></label>
    </div>
    <label class="field">信号单位<select name="unit" required><option value=""${saved ? '' : ' selected'} disabled>选择单位</option>
      <option value="uV"${selected('unit','uV')}>µV</option><option value="mV"${selected('unit','mV')}>mV</option>
      <option value="V"${selected('unit','V')}>V</option>
      <option value="unknown"${selected('unit','unknown')}>单位不明，仅做质量检查</option></select></label>
    <label class="field">通道名称（可选）<input name="channel_names" value="${esc(saved?.channel_names.join(', ') ?? '')}" placeholder="例如 Fp1, Fp2, Cz">
      <small>按矩阵中的通道顺序填写，留空时使用 CH1、CH2 等。</small></label>
    ${file.catalog.format === 'v7.3' ? '<p class="panel-sub">v7.3 请按上方显示的存储维度选择方向。</p>' : ''}
    <p class="notice" id="mat-config-error" role="alert" hidden></p>
    <button type="submit" class="button primary">确认配置并进入 Agent</button></form>`;
}

function replayInputState() {
  const replay = state.replay;
  const file = replay.file;
  const fileStatus = file && {
    login:'已选中文件。登录后读取本次输入。',
    checking:'正在读取文件…',
    imported:'EDF 已通过读取检查，可作为本次 EEG 输入。',
    configure:'已读取 MAT 变量，请确认本次信号配置。',
    matched:file.matches.length === 1 ? '已匹配登记记录。' : `已匹配 ${file.matches.length} 条记录，请选择本次窗口。`,
    unmatched:'此 NPY 没有匹配的输入配方。可选择 EDF、MAT 或已登记的样例。',
    error:file.error,
  }[file.status];
  const summary = file ? `<div class="replay-file-summary"><div><strong>${esc(file.name)}</strong>
    <p role="status" id="replay-file-status">${esc(fileStatus)}</p></div>
    ${button('清除文件','replay-clear-file','quiet','close')}</div>` : '';
  if (!state.account) return summary + link('登录后核对并分析','account','primary','user');
  if (file?.status === 'configure') return summary + matInputForm(file);
  const choices = replayInputChoices(replay);
  const chosen = choices.find((source) => source.source === replay.choice);
  const options = choices.map((source) =>
    `<option value="${esc(source.source)}"${chosen === source ? ' selected' : ''}>${esc(replaySourceLabel(source))}</option>`).join('');
  const menu = choices.length ? `<form id="replay-select">
    <label class="field">${file?.status === 'imported' ? '本次 EEG 输入' : file ? '匹配的登记记录' : '从登记目录选择演示样例'}<select name="source" required>
      <option value=""${chosen ? '' : ' selected'} disabled>选择一条记录</option>${options}</select></label>
    <p class="panel-sub" id="replay-input-details">${esc(replayInputDetails(chosen))}</p>
    <button type="submit" class="button primary">确认输入并进入 Agent</button></form>` :
    file ? '' : replay.error ? `<p class="notice">${esc(replay.error)}</p>${button('重新加载目录','replay-reload','quiet')}` :
    `<p role="status">${replay.sources ? '没有可用的登记 EEG。' : '正在读取登记目录…'}</p>`;
  return summary + menu;
}

function renderReplayInput() {
  const target = byId('replay-input-state');
  if (target) target.innerHTML = replayInputState();
}

async function matchReplayFile(file) {
  const replay = state.replay;
  const match = {name:file.name, status:state.account ? 'checking' : 'login', matches:[]};
  replay.file = match;
  replay.choice = null;
  replay.pendingFile = state.account ? null : file;
  renderReplayInput();
  if (!state.account) return;
  try {
    if (!file.size) throw new Error('所选文件为空，请重新选择。');
    if (file.name.toLowerCase().endsWith('.edf')) {
      const {source} = await api('replay/inputs/edf','POST',file);
      if (state.replay !== replay || replay.file !== match) return;
      match.status = 'imported';
      match.matches = [source];
      match.sha256 = source.version;
      replay.choice = source.source;
      return;
    }
    const digest = await crypto.subtle.digest('SHA-256',await file.arrayBuffer());
    if (state.replay !== replay || replay.file !== match) return;
    const sha256 = Array.from(new Uint8Array(digest), (byte) => byte.toString(16).padStart(2,'0')).join('');
    const response = await api('replay/match','POST',{sha256});
    if (state.replay !== replay || replay.file !== match) return;
    match.sha256 = sha256;
    if (!response.sources.length && file.name.toLowerCase().endsWith('.mat')) {
      const catalog = await api('replay/inputs/mat','POST',file);
      if (state.replay !== replay || replay.file !== match) return;
      if (catalog.sha256 !== sha256) throw new Error('文件内容已变化，请重新选择。');
      match.status = 'configure';
      match.catalog = catalog;
      return;
    }
    match.matches = response.sources;
    match.status = match.matches.length ? 'matched' : 'unmatched';
    if (match.matches.length === 1) replay.choice = match.matches[0].source;
  } catch (error) {
    match.status = 'error';
    match.error = error.message;
  } finally {
    if (state.replay === replay && replay.file === match) renderReplayInput();
  }
}

async function loadReplaySources() {
  const replay = state.replay;
  if (!state.replayEnabled || !state.account || replay.sources || replay.loading) return;
  replay.loading = true;
  try {
    const data = await api('replay/sources');
    if (state.replay !== replay) return;
    replay.sources = data.sources;
    replay.error = '';
  } catch (error) {
    if (state.replay === replay) replay.error = error.message;
  } finally {
    replay.loading = false;
    if (state.replay === replay && state.page === 'capture' && !replay.file) renderReplayInput();
  }
}

async function loadReplayHistory() {
  const replay = state.replay;
  if (!state.replayEnabled || !state.account) return;
  try {
    const history = await api('replay/runs');
    if (state.replay !== replay) return;
    replay.history = history.runs;
    const target = byId('replay-history');
    if (target) target.innerHTML = replayHistoryRows();
  } catch {
    const target = byId('replay-history');
    if (state.replay === replay && target) target.textContent = '暂时无法读取历史任务。';
  }
}

function replayHistoryRows() {
  const history = state.replay.history;
  if (!history) return '<p>正在读取历史任务…</p>';
  if (!history.length) return '<p>当前账户还没有 Agent 分析记录。</p>';
  return `<ol class="replay-trace">${history.map((run) => `<li><div><strong>${esc(replaySourceLabel(run.source))}</strong>
    <small>${esc(replayStates[run.status] || run.status)} · ${esc(run.run_id)}</small></div>
    ${button('回看工具流','replay-open','quiet','chart',`data-id="${esc(run.run_id)}"`)}</li>`).join('')}</ol>`;
}

function replayResult(run) {
  const result = run?.result;
  if (!result) return '';
  const prediction = result.predictions?.[0];
  const verification = result.verifications?.[0];
  const measurement = result.measurements?.[0];
  const quality = result.recording_checks?.[0];
  if (prediction) return panel('情绪分析',`${score('中性',prediction.neutral_probability)}${score('积极',prediction.positive_probability)}
     <p class="panel-sub">产物 ${esc(prediction.artifact_id)}</p>`);
  if (verification) {
    const decision = {verified:'通过',rejected:'拒绝',unregistered:'未登记'}[verification.decision];
    return panel('身份核验',`<p><strong>${esc(decision)}</strong></p>${verification.score == null ? '' :
      `<p>相似度 ${verification.score.toFixed(4)} · 阈值 ${verification.threshold.toFixed(4)}</p>`}
      <p class="panel-sub">产物 ${esc(verification.artifact_id)}</p>`);
  }
  if (measurement) return panel('信号分析',rmsRows({channels:Object.entries(measurement.rms_uv).map(
    ([name,rms]) => ({name,rms}))}),`窗口 ${measurement.window.start_s}–${measurement.window.end_s} 秒`);
  if (quality) return panel('信号质量检查',`<p>${quality.channels.length} 通道 · ${quality.sampling_hz} Hz · ${quality.duration_s} 秒</p>
    <p class="panel-sub">单位未明确，本次只记录检查结果。</p>`);
  return '';
}

function replayExecution() {
  const replay = state.replay;
  const run = replay.run;
  const source = run?.source || replay.selected;
  if (!source) return panel('本次 EEG',`<p>选择 EEG 后，Agent 将检查输入、决定处理方式并调用兼容的工具。</p>${link('选择 EEG','capture','primary','pulse')}`);
  let body = `<div class="split equal">${panel('本次 EEG',`<p><strong>${esc(replaySourceLabel(source))}</strong></p>
    ${replay.file?.name ? `<p class="panel-sub">${esc(replay.file.name)}</p>` : ''}
    <p class="panel-sub">${source.kind.startsWith('uploaded_') ? '本次文件输入' : '本地登记回放'} · 版本 ${esc(source.version.slice(0,12))}</p>
    ${source.mat ? `<p class="panel-sub">矩阵 ${esc(source.mat.variable)} · ${source.sampling_hz} Hz · ${source.mat.unit === 'unknown' ? '单位不明' : esc(source.mat.unit)}</p>` : ''}
    <div class="actions">${link('更换输入','capture','quiet')}${!run ? button(replay.submitting ? '正在提交…' : '开始 Agent 分析','replay-start','primary','spark',replay.submitting ? 'disabled' : '') : ''}</div>
    ${replay.error ? `<p class="notice">${esc(replay.error)}</p>` : ''}`)}`;
  if (!run) return body + '</div>';
  const policy = replayPolicy[source.kind];
  const intake = source.quality ? `<p class="panel-sub">已检查前 ${source.quality.window_s} 秒 · 平直通道 ${source.quality.flat_channels}/${source.channel_count}</p>` : '';
  const explanation = source.kind === 'uploaded_mat' && source.mode === 'quality'
    ? '按已确认的矩阵与采样率做质量检查。电压单位确定后可计算 RMS。' : policy[0];
  body += panel('输入判断',`<p>${esc(explanation)}</p>${intake}<p class="panel-sub">${esc(policy[1])}</p>`,
    run.controller === 'offline_policy' ? '离线规则控制 · 本地工具执行' : '配置的 Agent 控制器');
  body += '</div>';
  const trace = run.trace.map((call) => {
    const tool = call.tool === 'prepare_eeg' && source.kind === 'prepared_identity' ? '复用并登记已有窗口'
      : call.tool === 'prepare_eeg' && source.kind === 'raw_identity' ? '滤波、事件选窗、重采样与去均值'
      : replayTools[call.tool] || call.tool;
    const stateText = {succeeded:'完成',running:'执行中',failed:'失败',interrupted:'已中断'}[call.state] || call.state;
    const evidence = call.evidence;
    const hints = [evidence.quality_pass === true ? '质量通过' : evidence.quality_pass === false ? '质量未通过' : '',
                   evidence.sampling_hz ? `${evidence.sampling_hz} Hz` : '',evidence.recipe || evidence.required_recipe,
                   evidence.artifact_id ? `产物 ${evidence.artifact_id}` : ''].filter(Boolean);
    return `<li><div><strong>${esc(tool)}</strong><small>${esc(replayRoles[call.role] || 'Agent')} · ${esc(call.tool)}${hints.length ? ' · '+esc(hints.join(' · ')) : ''}</small></div>${badge(esc(stateText),call.state === 'succeeded' ? 'neutral' : '')}</li>`;
  }).join('');
  body += panel('工具流',`${trace ? `<ol class="replay-trace">${trace}</ol>` : '<p>等待第一条工具调用。</p>'}
    ${['failed','waiting_input','interrupted'].includes(run.status) ? '<p class="notice">任务未生成当前结果。请核对输入配方及工具状态。</p>' : ''}`,
    `${esc(replayStates[run.status] || run.status)} · ${esc(run.run_id)}`);
  return body + replayResult(run);
}

function agentRun() {
  return head('Agent','从本次 EEG 输入到处理决策、工具调用与结果。')+
    (state.replayEnabled ? `<div id="replay-execution">${replayExecution()}</div>`
      : panel('脑电分析入口','<p>当前工作台未启用登记 EEG 回放服务。</p>'));
}

function renderReplayExecution() {
  const target = byId('replay-execution');
  if (target) target.innerHTML = replayExecution();
  refreshCompanion();
}

async function refreshReplay() {
  const replay = state.replay;
  if (!replay.runId || state.page !== 'agent-run' || replay.polling ||
      (replay.run && !['queued','running'].includes(replay.run.status))) return;
  replay.polling = true;
  try {
    const current = await api(`replay/runs/${replay.runId}`);
    if (state.replay !== replay) return;
    if (JSON.stringify(current) !== JSON.stringify(replay.run) || replay.error) {
      replay.run = current;
      replay.error = '';
      renderReplayExecution();
    }
  } catch (error) {
    if (state.replay === replay) { replay.error = error.message; renderReplayExecution(); }
  } finally {
    replay.polling = false;
  }
}

function capture() {
  if (state.replayEnabled) {
    void loadReplaySources();
    return head('脑电采集','选择 EEG 文件或登记记录作为本次输入。') +
      `<div id="replay-input">${replayInput()}</div>`;
  }
  const running = state.capture.started !== null;
  return `${head('脑电采集','为本次采集命名，开始观察信号。',link('进入分析','analysis','','chart'))}<div class="split">${waveform(true)}${panel('采集设置',`<form id="capture-form"><label class="field">会话编号<input name="subject" maxlength="24" value="${esc(state.capture.subject)}" required ${running ? 'readonly' : ''}></label><div class="source-summary">${icon('wave')}<div><strong>本地合成 EEG</strong><small>4 通道 · 256 Hz · 最长 120 秒</small></div></div><div class="actions">${running ? button('停止采集','stop','primary','stop') : `<button type="submit" class="button primary" ${state.analyzing ? 'disabled' : ''}>${icon('play')}开始采集</button>`}<span data-elapsed>${clock(currentDuration())}</span></div></form><p class="notice">启动新采集会清除当前未保存的分析结果。</p>`)}</div>`;
}

function score(label, value) {
  const percentage = (value * 100).toFixed(1);
  return `<div class="score-row"><div class="score-label"><span>${label}</span><strong>${percentage}%</strong></div><div class="meter" aria-hidden="true"><span style="width:${percentage}%"></span></div></div>`;
}

function rmsRows(result) {
  return `<div class="table-wrap"><table><thead><tr><th scope="col">通道</th><th scope="col">RMS (µV)</th></tr></thead><tbody>${result.channels.map((ch) => `<tr><td>${esc(ch.name)}</td><td>${ch.rms.toFixed(3)}</td></tr>`).join('')}</tbody></table></div>`;
}

function analysis() {
  const result = state.result;
  const running = state.capture.started !== null;
  const run = button(state.analyzing ? '分析中…' : '运行窗口分析','analyze','primary','chart',running || state.analyzing ? 'disabled' : '');
  const history = state.replayEnabled && state.account
    ? panel('Agent 分析记录',`<div id="replay-history">${replayHistoryRows()}</div>`) : '';
  return `${head('信号分析','回看 Agent 结果，或自主计算合成样例的窗口幅值。',run)}${history}<div class="split equal">${panel('窗口幅值', result ? `${rmsRows(result)}<p class="notice">${esc(result.subject)} · ${windowDetails(result)}</p><div class="actions" style="margin-top:12px">${button('生成报告','generate','primary','file')}</div>` : `<div class="empty">${icon('chart')}<strong>${running ? '采集正在进行' : '准备好分析信号'}</strong><p>${running ? '停止采集后即可分析。' : `将计算最近 ${state.capture.window} 秒的逐通道 RMS；未采集时使用示例窗口。`}</p></div>`, '浏览器计算 · 合成 EEG')}${panel('自主分析说明','<ol class="flow-list"><li>读取当前合成信号窗口</li><li>计算四通道 RMS 幅值</li><li>生成可导出的研究记录</li></ol>')}</div><details class="panel archive-panel"><summary><span>${icon('file')} 归档情绪样例 <small>I04 · emo-002</small></span>${badge('历史结果','neutral')}</summary><div class="archive-body"><div>${score('中性',1-RECORDED.positive)}${score('积极',RECORDED.positive)}</div><div><p>既有冻结模型的独立窗口预测，未对当前采集执行情绪推理。</p><p class="panel-sub">证据：${esc(RECORDED.evidence)}</p>${button('查看归档报告','report','quiet','file',`data-id="${RECORDED.id}"`)}</div></div></details>`;
}

function windowDetails(result) {
  const duration = `${result.window.toFixed(1)} 秒 · ${result.samples} 点 / 通道`;
  if (!Number.isInteger(result.sampleRate)) return `${duration} · 窗口样本索引未记录`;
  return `${duration} · 样本 [${result.firstSample}, ${result.endSample}) · ${result.sampleRate} Hz`;
}

function reportContent(report) {
  const title = esc(report.title);
  const capture = report.captureId ? `<p>采集 ID ${esc(report.captureId)}</p>` : '';
  const outcome = report.channels ? `<h3>窗口幅值</h3>${rmsRows(report)}<p>${windowDetails(report)}</p><h3>情绪分析</h3><p>该合成窗口未执行情绪模型。</p>` : `<h3>情绪分析</h3>${score('中性',1-report.positive)}${score('积极',report.positive)}<p>来源：${esc(report.evidence)}</p>`;
  return `<div class="report-body"><h2>${title}</h2><p>${esc(report.subject)} · ${esc(report.origin)} · ${dateLabel(report.time)}</p>${capture}${outcome}<h3>EEG 身份认证</h3><p>本报告无身份认证结果。</p><h3>报告状态</h3><p>研究记录 · 待复核</p></div>`;
}

function reports() {
  const report = allReports().find((r) => r.id === state.selected) || RECORDED;
  return `${head('报告中心','预览分析证据并导出本地 HTML 报告。',button('导出 HTML','export','primary','download'))}<div class="split equal">${panel('报告列表',reportTable(),'点击预览切换报告')}${panel('报告预览',reportContent(report),'', badge('待复核','neutral'))}</div>`;
}

function toggle(name, title, detail) {
  return `<label class="toggle-row"><span><strong>${title}</strong><small>${detail}</small></span><input type="checkbox" name="${name}" ${state.preferences[name] ? 'checked' : ''}></label>`;
}

function agent() {
  return `${head('助手设置','只保留当前工作台可用的反馈选项。')}${!state.account ? `<div class="notice status-banner">设置保存在当前浏览器，登录后可同步至本地账户。 ${link('登录 / 注册','account','quiet')}</div>` : ''}<div class="settings-grid">${panel('显示与通知',`<form id="preferences-form">${toggle('pet','显示 Agent 桌宠','在右下角查看当前操作状态。')}${toggle('notifications','显示任务通知','采集、分析或报告完成时提醒。')}<div class="actions settings-save"><button type="submit" class="button primary">保存设置</button></div></form>`)}${panel('助手预览',`<div class="pet-preview">${robot(true)}<div><strong>Agent 助手</strong><p class="panel-sub">${esc(state.message)}</p></div></div>${activity(2)}`)}</div>`;
}

function accountPage() {
  if (state.account) return `${head('账户中心','管理本地工作台账户与会话。')}<div class="account-box">${panel('账户信息',`<dl class="metadata"><div><dt>名称</dt><dd>${esc(state.account.name)}</dd></div><div><dt>邮箱</dt><dd>${esc(state.account.email)}</dd></div><div><dt>验证状态</dt><dd>${badge('本地已验证')}</dd></div></dl><div class="actions" style="margin-top:15px">${button('退出登录','logout','danger')}</div>`)}</div>`;
  const mode = state.auth;
  const registration = mode === 'register';
  const verification = mode === 'verify' && state.verification;
  const fields = verification ? `<div class="code-box"><span>本机演示验证码</span><output>${esc(state.verification.local_code)}</output></div><label class="field">验证码<input inputmode="numeric" name="code" pattern="[0-9]{6}" maxlength="6" autocomplete="one-time-code" required></label>` : `${registration ? '<label class="field">显示名称<input name="name" maxlength="40" autocomplete="name" required></label>' : ''}<label class="field">邮箱<input type="email" name="email" autocomplete="email" maxlength="254" value="${esc(state.verification?.email ?? '')}" required></label><label class="field">密码<input type="password" name="password" minlength="8" maxlength="128" autocomplete="${registration ? 'new-password' : 'current-password'}" required><small>至少 8 个字符</small></label>`;
  const title = verification ? '验证账户' : registration ? '创建账户' : '登录工作台';
  return `${head('账户中心','注册并验证本地账户，保存你的工作台偏好。')}<section class="panel auth-box">${panelHead(title,verification ? esc(state.verification.email) : '本地研究工作台')}<div class="auth-tabs">${button('登录','auth',mode === 'login' ? 'primary' : '', '', 'data-value="login"')}${button('注册','auth',registration ? 'primary' : '', '', 'data-value="register"')}</div><form id="auth-form">${fields}<div id="form-error" class="notice error" role="alert" hidden></div><button class="button primary" type="submit" style="margin-top:12px">${verification ? '提交验证' : registration ? '注册并获取验证码' : '登录'}</button></form>${verification ? '<p class="panel-sub">验证码有效期 10 分钟。当前为本地验证。</p>' : ''}</section>`;
}

function clinicalResult() {
  const view = state.clinical.view;
  if (!view) return '<p class="notice">提交任务后在此查看分析与状态版本。</p>';
  const phaseLabel = {queued:'排队',running:'分析中',pending_review:'等待审批',reviewing:'审批中',succeeded:'分析完成',
                      failed:'分析失败',cancelled:'已取消',waiting_input:'等待补充输入'}[view.analysis_status] || view.analysis_status;
  const observation = view.observation;
  const observationMarkup = observation ? `<p class="notice">${esc(observation.note)}</p>` : '<p>尚无状态说明。</p>';
  const measurement = view.evidence.measurements?.[0];
  const prediction = view.evidence.predictions?.[0];
  const verification = view.evidence.verifications?.[0];
  let evidence = '<p>等待数值证据。</p>';
  if (measurement) {
    evidence = `<p class="panel-sub">分析窗口 ${measurement.window.start_s}–${measurement.window.end_s} 秒</p>${rmsRows({channels:Object.entries(measurement.rms_uv).map(([name,rms]) => ({name,rms}))})}<p class="notice">证据 ${esc(measurement.evidence_id)}</p>`;
  } else if (prediction && typeof prediction.positive_probability === 'number') {
    evidence = `${score('积极',prediction.positive_probability)}${score('中性',1-prediction.positive_probability)}<p class="notice">产物 ${esc(prediction.artifact_id)}</p>`;
  } else if (verification) {
    const status = {verified:'核验通过',rejected:'核验拒绝'}[verification.decision] || '需复核';
    evidence = `<p><strong>${status}</strong></p><p class="notice">产物 ${esc(verification.artifact_id)}</p>`;
  }
  const origin = view.capture_source?.origin === 'edf_replay' ? 'EDF 回放' : view.capture_source?.origin === 'lsl_stream'
    ? (view.capture_source.input_kind === 'synthetic' ? 'LSL 合成测试流' : 'LSL 登记设备流') : '登记记录';
  const report = state.clinical.report;
  let reportMarkup = view.status === 'ready' ? button('生成研究报告','clinical-report','primary','file') : '';
  if (view.status === 'superseded') {
    reportMarkup = button('查看新窗口任务','clinical-follow-window','primary','chart');
    evidence = '<p>当前窗口已变更，等待新版本的数值证据。旧任务保留在历史记录中。</p>';
  }
  if (view.status === 'memory_review_required') {
    evidence = `<p class="notice">所引用的经验状态已变化或暂无法确认，结论与报告需复核。以下为原任务的数值证据。</p>${evidence}`;
  }
  if (report) {
    const reportStatus = report.context_revision === view.revision && view.status !== 'memory_review_required'
      ? report.status : 'superseded';
    const label = {draft:'待复核',reviewed:'已复核',declined:'已驳回',superseded:'已失效'}[reportStatus];
    const review = reportStatus === 'draft' ? button('确认复核','clinical-review','quiet') : '';
    reportMarkup += `<p>报告版本 ${report.version} · ${label}</p>${review}${button('下载 HTML','clinical-export','quiet','download')}`;
  }
  const version = view.revision === null ? '' : ` · 状态版本 ${view.revision}`;
  const context = view.revision === null ? '' : `<p class="notice">任务输入版本 ${view.input_revision}${view.revision !== view.input_revision ? ' · 历史上下文' : ''}</p>
    <h3>${observation?.kind === 'analysis_window_changed' ? '窗口调整说明' : '当前状态说明'}</h3>${observationMarkup}`;
  return `<p><strong>${esc(phaseLabel)}</strong>${version}</p><p class="panel-sub">${origin} · ${esc(view.record)}</p>
    ${context}<h3>脑电数值证据</h3>${evidence}<div class="actions">${reportMarkup}</div>`;
}

function clinicalLiterature() {
  const result = state.clinical.literature;
  if (!result) return '';
  if (result.status !== 'found') return `<p>${result.status === 'no_results' ? '没有检索到文献。' : '文献服务暂不可用。'}</p>`;
  return `<ul>${result.sources.map((item) => `<li>${esc(item.title)} · ${esc(item.source_id)}</li>`).join('')}</ul>`;
}

function clinicalMemory() {
  const result = state.clinical.memory;
  if (!result) return '';
  if (!result.items.length) {
    const note = {unavailable:'记忆服务暂不可用。',pending_index:'等待索引更新。'}[result.status] || '没有检索到可用经验。';
    return `<p>${note}</p>`;
  }
  return `<ul>${result.items.map((item) => `<li><p>${esc(item.text)}</p><p class="panel-sub">${esc(item.memory_id)} · ${esc(item.source_kind)} · ${dateLabel(item.event_time)}</p></li>`).join('')}</ul>`;
}

function patientWorkflowStatus() {
  const workflow = state.clinical.patientWorkflow;
  if (!workflow) return '';
  const phases = {verifying:'正在核验身份',verification_failed:'身份工具未完成',identity_blocked:'身份核验拒绝或未登记',
                  analyzing:'身份已核验，正在分析',completed:'联合分析完成',analysis_failed:'情绪分析未完成',
                  awaiting_reconciliation:'等待接续',registration_changed:'登记已变化',invalid_verification:'身份凭证已失效'};
  const decision = {verified:'通过',rejected:'拒绝',unregistered:'未登记'}[workflow.identity_decision] || '等待结果';
  const history = workflow.history_enabled ? '已开放' : '未开放';
  const action = ['awaiting_reconciliation','verifying','analyzing'].includes(workflow.state)
    ? button('接续会话','clinical-patient-resume','quiet') : '';
  return `<p><strong>${esc(phases[workflow.state] || workflow.state)}</strong> · 核验 ${decision} · 个体历史${history}</p>
    <p class="panel-sub">${esc(workflow.workflow_id)}</p>${action}`;
}

async function acceptPatientWorkflow(session, workflow) {
  if (session !== state.clinical) return;
  session.patientWorkflow = workflow;
  if (session.followWorkflow && workflow.emotion_run_id && workflow.emotion_run_id !== session.runId) {
    session.runId = workflow.emotion_run_id;
    session.record = workflow.emotion_record;
    session.mode = 'emotion';
    session.view = null;
    session.report = null;
    session.draft = null;
    render();
    await refreshClinical();
  }
  const target = byId('clinical-patient-status');
  if (target) target.innerHTML = patientWorkflowStatus();
  refreshCompanion();
}

async function refreshPatientWorkflow() {
  const session = state.clinical;
  const id = session.patientWorkflow?.workflow_id;
  if (state.page !== 'clinical' || !id || session.patientPolling) return;
  if (!['verifying','awaiting_reconciliation','analyzing'].includes(session.patientWorkflow.state)) return;
  session.patientPolling = true;
  try {
    const result = await api(`clinical/patient-workflows/${id}`,'GET',undefined,session.token);
    if (session.patientWorkflow?.workflow_id === id && JSON.stringify(result) !== JSON.stringify(session.patientWorkflow)) {
      await acceptPatientWorkflow(session, result);
    }
  } catch (error) {
    const target = byId('clinical-patient-status');
    if (target && session === state.clinical && session.patientWorkflow?.workflow_id === id) target.textContent = error.message;
  } finally {
    session.patientPolling = false;
  }
}

function clinicalCaptureStatus() {
  const {live,livePreview} = state.clinical;
  if (!live) return '';
  const status = {created:'准备连接',recording:'采集中',completed:'已封存',interrupted:'采集中断',failed:'采集失败'}[live.state] || live.state;
  const active = live.state === 'created' || live.state === 'recording';
  const analysis = live.analysis;
  const action = active ? button(live.stop_requested ? '正在停采' : '停止采集','clinical-stop','quiet','stop',live.stop_requested ? 'disabled' : '')
    : analysis?.run_id ? button('查看自动分析','clinical-capture-analysis','quiet','chart')
    : live.recording_ref && !analysis ? button('分析封存记录','clinical-use-capture','quiet','chart') : '';
  const handoff = {waiting_for_capture:'封存后自动计算 RMS',awaiting_dispatch:'正在登记自动分析',
                   insufficient_samples:'不足一整秒，未启动 RMS 分析',capture_unavailable:'采集未通过封存，未启动分析',
                   queued:'自动分析已排队',running:'正在自动分析',succeeded:'自动分析已完成',
                   pending_review:'自动分析等待复核',failed:'自动分析失败',cancelled:'自动分析已取消',
                   interrupted:'自动分析等待接续'}[analysis?.status];
  const waveform = livePreview?.traces.length ? `<canvas id="clinical-wave" class="clinical-wave" role="img" aria-label="已提交采样点的脑电波形"></canvas>
    <p class="panel-sub">${livePreview.sample_rate} Hz · µV · 每 ${livePreview.display_stride} 点绘制一个</p>` : '';
  const source = live.source.input_kind === 'synthetic' ? '合成测试流' : '登记设备流';
  return `<p><strong>${esc(status)}</strong> · ${source} · ${live.committed} 点／通道</p><p class="panel-sub">${esc(live.id)}</p>
    ${live.error ? `<p class="notice">${esc(live.error)}</p>` : ''}
    ${handoff ? `<p class="notice">${esc(handoff)}</p>` : ''}${waveform}<div class="actions">${action}</div>`;
}

function drawClinicalWave() {
  const canvas = byId('clinical-wave');
  const traces = state.clinical.livePreview?.traces;
  if (!canvas || !traces?.length) return;
  const width = canvas.clientWidth;
  const height = canvas.clientHeight;
  const ratio = Math.min(devicePixelRatio || 1, 2);
  canvas.width = width * ratio;
  canvas.height = height * ratio;
  const context = canvas.getContext('2d');
  context.setTransform(ratio,0,0,ratio,0,0);
  const lane = height / traces.length;
  const peak = Math.max(1, ...traces.flatMap((trace) => trace.uv.map(Math.abs)));
  traces.forEach((trace,index) => {
    const center = lane * (index + 0.5);
    context.fillStyle = '#365b50';
    context.fillText(trace.channel, 8, center);
    context.strokeStyle = CHANNELS[index % CHANNELS.length].color;
    context.beginPath();
    trace.uv.forEach((value,sample) => {
      const x = 52 + (width-64)*sample / Math.max(1, trace.uv.length-1);
      const y = center - 0.4*lane*value/peak;
      if (sample === 0) context.moveTo(x,y); else context.lineTo(x,y);
    });
    context.stroke();
  });
}

function renderClinicalCapture() {
  const target = byId('clinical-capture-status');
  if (!target) return;
  target.innerHTML = clinicalCaptureStatus();
  drawClinicalWave();
  refreshCompanion();
}

async function openCapturedAnalysis(session, focusResult = false) {
  const id = session.live?.analysis?.run_id;
  if (session !== state.clinical || !id) return;
  session.followCapture = false;
  session.followWorkflow = false;
  if (session.runId !== id) {
    session.runId = id;
    session.record = session.live.recording_ref;
    session.mode = 'rms';
    session.view = null;
    session.report = null;
    session.draft = null;
    render();
  }
  await refreshClinical();
  if (focusResult && session === state.clinical && session.runId === id) {
    byId('clinical-status')?.scrollIntoView({block:'center'});
  }
}

async function acceptClinicalCapture(session, current) {
  session.live = current;
  if (session.followCapture && current.analysis?.run_id) {
    await openCapturedAnalysis(session);
  } else {
    renderClinicalCapture();
  }
}

async function refreshClinicalCapture() {
  const session = state.clinical;
  const id = session.live?.id;
  if (state.page !== 'clinical' || !id || session.livePolling) return;
  const analysisActive = ['awaiting_dispatch','queued','running','reviewing','interrupted'].includes(session.live.analysis?.status);
  if (['completed','failed','interrupted'].includes(session.live.state) && !analysisActive) return;
  session.livePolling = true;
  try {
    const current = await api(`clinical/captures/${id}`, 'GET', undefined, session.token);
    if (state.clinical !== session || session.live.id !== id) return;
    if (current.committed > (session.livePreview?.committed ?? 0)) {
      const preview = await api(`clinical/captures/${id}/preview`, 'GET', undefined, session.token);
      if (state.clinical !== session || session.live.id !== id) return;
      session.livePreview = preview;
    }
    if (current.committed !== session.live.committed || current.state !== session.live.state
        || current.stop_requested !== session.live.stop_requested
        || JSON.stringify(current.analysis) !== JSON.stringify(session.live.analysis)) {
      await acceptClinicalCapture(session, current);
    }
  } catch (error) {
    const target = byId('clinical-capture-status');
    if (target && state.clinical === session && session.live.id === id) target.textContent = error.message;
  } finally {
    session.livePolling = false;
  }
}

function clinical() {
  const title = head('医护工作台','提交运行中的状态说明，并查看状态版本与分析证据。');
  if (!state.account) return title + panel('账户验证',link('登录工作台','account','primary','user'));
  if (!state.clinical.token) {
    return title + panel('操作者验证','<form id="clinical-access"><label class="field">本地操作者令牌<input name="token" type="password" autocomplete="off" required></label><button class="button primary" type="submit">打开医护工作台</button></form>');
  }
  const sources = state.clinical.captureSources;
  const live = sources.length ? panel('LSL 脑电采集',`<form id="clinical-capture">
    <label class="field">登记数据源<select name="source">${sources.map((source) => `<option value="${esc(source.source)}">${esc(source.source)} · ${source.channel_count} 通道 · ${source.sampling_hz} Hz</option>`).join('')}</select></label>
    <label class="field">最长采集时间（秒）<input name="duration" type="number" min="1" max="600" value="10" required></label>
    <label class="toggle-row"><span><strong>封存后自动分析</strong><small>计算末尾最多 10 个完整秒的逐通道 RMS，并显示结论。</small></span><input type="checkbox" name="auto_analyze" checked></label>
    <button type="submit" class="button primary">开始 LSL 采集</button></form><div id="clinical-capture-status" aria-live="off">${clinicalCaptureStatus()}</div>`) : '';
  const registrations = state.clinical.patientBindings;
  const patient = registrations.length ? panel('登记者联合分析',`<form id="clinical-patient">
    <label class="field">登记会话<select name="binding">${registrations.map((item) => `<option value="${esc(item.binding)}">${esc(item.registration_ref)} · ${item.provenance === 'synthetic_fixture' ? '合成登记测试' : '研究登记'}</option>`).join('')}</select></label>
    <button type="submit" class="button primary">核验身份并分析</button></form><div id="clinical-patient-status" role="status">${patientWorkflowStatus()}</div>`) : '';
  const memory = state.clinical.memoryEnabled ? panel('跨会话经验',`<form id="clinical-memory">
    <label class="field">情绪记录 ID<input name="record" maxlength="48" value="${esc(state.clinical.mode === 'emotion' ? state.clinical.record : '')}" required></label>
    <label class="field">任务角色<select name="role"><option value="data_processing">数据处理</option><option value="recognition_analysis">识别分析</option></select></label>
    <label class="field">检索内容<input name="query" maxlength="240" required></label><button type="submit" class="button quiet">检索本地经验</button></form>
    ${state.clinical.historyRequiresVerification ? '<p class="panel-sub">个体经验按通过核验的登记会话开放。</p>' : ''}<div id="clinical-memory-results" role="status">${clinicalMemory()}</div>`) : '';
  return `${title}${live}${patient}<div class="split equal">${panel('分析与状态输入',`<form id="clinical-run">
    <label class="field">登记记录或封存 ID<input name="record" maxlength="48" value="${esc(state.clinical.record)}" required></label>
    <label class="field">分析类型<select name="mode"><option value="emotion" ${state.clinical.mode === 'emotion' ? 'selected' : ''}>情绪识别</option><option value="rms" ${state.clinical.mode === 'rms' ? 'selected' : ''}>RMS 幅值</option><option value="identity" ${state.clinical.mode === 'identity' ? 'selected' : ''}>EEG 身份核验</option></select></label>
    <button type="submit" class="button primary">提交分析</button></form>
    ${state.clinical.runId && state.clinical.mode !== 'identity' ? '<form id="clinical-note"><label class="field">当前状态<textarea name="note" maxlength="1200" rows="4" required></textarea></label><button type="submit" class="button primary">登记状态</button></form>' : ''}
    ${state.clinical.runId && state.clinical.mode === 'rms' ? `<form id="clinical-window"><div class="field-grid">
    <label class="field">起始时间（秒）<input name="start_s" type="number" min="0" value="0" required></label>
    <label class="field">窗口长度（秒）<input name="window_s" type="number" min="1" max="60" value="5" required></label></div>
    <label class="field">调整原因<input name="note" maxlength="1200" required></label><button type="submit" class="button quiet">按新窗口重分析</button></form>` : ''}`)}
    ${panel('任务证据',`<div id="clinical-status" role="status">${clinicalResult()}</div>`)}</div>
    ${panel('背景文献',`<form id="clinical-search"><label class="field">主题<select name="topic"><option value="alzheimer-eeg">阿尔茨海默症脑电</option><option value="eeg-artifacts">脑电伪迹</option><option value="eeg-emotion">脑电情绪识别</option><option value="eeg-identity">脑电身份核验</option></select></label>
    <button type="submit" class="button quiet">检索 Crossref</button></form><div id="clinical-literature" role="status">${clinicalLiterature()}</div>`)}${memory}`;
}

function renderClinicalStatus() {
  const target = byId('clinical-status');
  if (target) target.innerHTML = clinicalResult();
  refreshCompanion();
}

async function refreshClinical() {
  const current = state.clinical;
  if (state.page !== 'clinical' || !current.runId || current.polling) return;
  current.polling = true;
  const id = current.runId;
  try {
    const view = await api(`clinical/runs/${id}`, 'GET', undefined, current.token);
    if (current !== state.clinical || id !== current.runId) return;
    const changed = JSON.stringify(current.view) !== JSON.stringify(view);
    current.view = view;
    if (changed) renderClinicalStatus();
  } catch (error) {
    const target = byId('clinical-status');
    if (current === state.clinical && id === current.runId && target) target.textContent = error.message;
  } finally {
    current.polling = false;
  }
}

const views = {'agent-run':agentRun, overview, capture, analysis, clinical, reports, agent, account:accountPage};

function render() {
  byId('environment-label').textContent = state.page === 'clinical' ? '本地分析' :
    state.replayEnabled ? '本地 EEG' : '合成演示';
  renderNav();
  byId('content').innerHTML = views[state.page]();
  renderPet();
  drawClinicalWave();
  drawWave();
}

// Use the same deterministic signal for capture preview and the numeric RMS tool.
function sample(time, channel) {
  const oscillation = Math.sin(Math.PI * 2 * (8.5 + channel * 1.5) * time + channel * .9);
  const envelope = .9 + .35 * Math.sin(Math.PI * 2 * .36 * time + channel * 1.1);
  const transient = 17 * Math.exp(-Math.pow((time % 5 - 1.6 - channel * .22) * 4,2));
  return 13 * oscillation * envelope + 6 * Math.sin(time * 3.6 + channel) + 2.7 * Math.sin(time * (118 + channel * 5)) + transient;
}

function drawWave() {
  const canvas = byId('waveform');
  if (!canvas) return;
  const width = canvas.clientWidth, height = canvas.clientHeight;
  if (!width || !height) return;
  const ratio = Math.min(devicePixelRatio || 1,2);
  if (canvas.width !== Math.round(width * ratio) || canvas.height !== Math.round(height * ratio)) {
    canvas.width = Math.round(width * ratio);
    canvas.height = Math.round(height * ratio);
  }
  const ctx = canvas.getContext('2d');
  ctx.setTransform(ratio,0,0,ratio,0,0);
  ctx.clearRect(0,0,width,height);
  const left = 48, right = width - 16, top = 13, bottom = height - 25, lane = (bottom-top)/CHANNELS.length;
  const seconds = state.capture.window;
  const elapsed = currentDuration();
  const start = state.capture.started !== null ? Math.max(0,elapsed-seconds) : Math.max(0,state.capture.duration-seconds);
  const end = state.capture.started !== null ? elapsed : state.capture.duration || seconds;
  const tick = seconds === 20 ? 4 : seconds === 10 ? 2 : 1;
  ctx.font = '11px Consolas, monospace';
  for (let time = 0; time <= seconds; time += tick) {
    const x = left + (right-left) * time/seconds;
    ctx.strokeStyle = '#e0ebe7';
    ctx.beginPath(); ctx.moveTo(x,top); ctx.lineTo(x,bottom); ctx.stroke();
    ctx.textAlign = time === seconds ? 'right' : 'left';
    ctx.fillStyle = '#4f6a66';
    ctx.fillText(`${(start+time).toFixed(0)}s`, x, bottom+15);
  }
  CHANNELS.forEach((ch,index) => {
    const center = top + lane * (index+.5);
    ctx.strokeStyle = '#dde9e5';
    ctx.beginPath(); ctx.moveTo(left,center); ctx.lineTo(right,center); ctx.stroke();
    ctx.fillStyle = ch.color;
    ctx.textAlign = 'left';
    ctx.fillText(ch.name,11,center+4);
    ctx.strokeStyle = ch.color;
    ctx.lineWidth = 1.15;
    ctx.beginPath();
    const steps = Math.min(seconds*HZ,Math.round((right-left)*1.8));
    for (let i=0; i<=steps; i+=1) {
      const t = start + seconds*i/steps;
      if (t > end) break;
      const x = left + (right-left)*i/steps;
      const y = center - sample(t,index) * lane/68;
      if (i === 0) ctx.moveTo(x,y); else ctx.lineTo(x,y);
    }
    ctx.stroke();
    ctx.lineWidth = 1;
  });
}

function startCapture(subject) {
  if (!subject.trim() || state.capture.started !== null || state.analyzing) return;
  Object.assign(state.capture, {id:crypto.randomUUID(), subject:subject.trim(), started:performance.now(), duration:0});
  state.result = null;
  event('采集已开始','合成 EEG · 4 通道 · 256 Hz');
}

function stopCapture() {
  if (state.capture.started === null) return;
  state.capture.duration = Math.max(1/HZ, currentDuration());
  state.capture.started = null;
  event('采集已停止',`合成样本 ${clock(state.capture.duration)}，可进入分析。`);
  render();
}

function analyze() {
  if (state.analyzing || state.capture.started !== null) return;
  const {id: captureId, subject, duration, window: selectedWindow} = state.capture;
  const generation = state.generation;
  state.analyzing = true;
  state.result = null;
  state.message = '正在分析窗口';
  render();
  window.setTimeout(() => {
    if (generation !== state.generation) return;
    const last = Math.max(1, Math.floor((duration || selectedWindow) * HZ));
    const first = Math.max(0,last - selectedWindow*HZ);
    const channels = CHANNELS.map((ch,index) => {
      let sum = 0;
      for (let i=first; i<last; i+=1) sum += sample(i/HZ,index)**2;
      return {name:ch.name, rms:Math.sqrt(sum/(last-first))};
    });
    state.result = {subject, captureId, origin:captureId ? '合成采集' : '合成示例',
                    firstSample:first, endSample:last, sampleRate:HZ,
                    window:(last-first)/HZ, samples:last-first, channels};
    state.analyzing = false;
    event('窗口分析完成','已计算 4 个通道的 RMS，可生成报告。');
    render();
  }, 320);
}

function generateReport() {
  if (!state.result) return;
  const report = {...state.result, id:crypto.randomUUID(), title:'合成 EEG 窗口分析', time:new Date().toISOString()};
  state.reports = [report,...state.reports].slice(0,20);
  saveLocal(`eeg-ui-reports:${state.account?.email ?? 'guest'}`,state.reports);
  state.selected = report.id;
  event('报告已生成','包含当前窗口的逐通道结果。');
  go('reports');
}

function exportReport() {
  const report = allReports().find((r) => r.id === state.selected) || RECORDED;
  const body = `<meta charset="utf-8"><meta name="viewport" content="width=device-width"><title>${esc(report.title)}</title><style>body{font:16px/1.65 system-ui,sans-serif;color:#16332d;margin:40px auto;max-width:760px;padding:0 20px}table{border-collapse:collapse}th,td{padding:6px 18px;text-align:left;border-bottom:1px solid #dfe8e4}.score-label{display:flex;gap:12px}</style><main>${reportContent(report)}</main>`;
  const url = URL.createObjectURL(new Blob([`<!doctype html><html lang="zh-CN">${body}</html>`],{type:'text/html;charset=utf-8'}));
  const a = document.createElement('a');
  a.href = url; a.download = `EEGAgent-${report.id}.html`; a.click();
  window.setTimeout(() => URL.revokeObjectURL(url),1000);
  event('报告已导出',report.title);
  renderPet();
}

async function setAccount(account) {
  const pendingFile = !state.account && account ? state.replay.pendingFile : null;
  if ((state.account?.email ?? null) !== (account?.email ?? null)) {
    state.generation += 1;
    state.capture = {id:null, subject:'EEG-001', started:null, duration:0, window:5};
    state.clinical = emptyClinical();
    state.replay = emptyReplay();
    state.result = null;
    state.analyzing = false;
    state.events = [{title:'工作台已就绪', detail:'当前账户的新会话。', time:new Date(), info:true}];
    state.message = '等待任务';
    state.petOpen = false;
  }
  state.account = account;
  state.preferences = account ? await api('preferences') : {...defaults,...loadLocal('eeg-ui-guest-prefs',{})};
  loadReports();
  if (pendingFile) void matchReplayFile(pendingFile);
}

async function startReplay() {
  const replay = state.replay;
  if (!replay.selected || replay.run || replay.submitting) return;
  replay.submitting = true;
  replay.error = '';
  renderReplayExecution();
  try {
    const body = {operation:replay.operation,source:replay.selected.source};
    if (replay.file?.sha256) body.file_sha256 = replay.file.sha256;
    const run = await api('replay/runs','POST',body);
    if (state.replay !== replay) return;
    replay.runId = run.run_id;
    replay.run = run;
  } catch (error) {
    if (state.replay === replay) replay.error = error.message;
  } finally {
    replay.submitting = false;
    if (state.replay === replay) renderReplayExecution();
  }
}

function confirmReplayInput(replay, selected) {
  state.replay = {...emptyReplay(), sources:replay.sources, selected, choice:selected.source,
                  file:replay.file, operation:crypto.randomUUID()};
  go('agent-run');
  if (selected.kind.startsWith('uploaded_')) void startReplay();
}

document.addEventListener('click', async (e) => {
  if (e.target.closest('a.skip')) { e.preventDefault(); byId('content').focus(); return; }
  const element = e.target.closest('[data-action]');
  if (!element) return;
  const {action, value, id} = element.dataset;
  const actions = {
    menu: () => element.setAttribute('aria-expanded', byId('sidebar').classList.toggle('open')),
    account: () => go('account'), auth: () => { state.auth=value; render(); },
    'replay-reload': () => loadReplaySources(),
    'replay-clear-file': () => {
      state.replay.file = null;
      state.replay.pendingFile = null;
      state.replay.choice = null;
      const input = byId('replay-file');
      if (input) input.value = '';
      renderReplayInput();
      input?.focus();
    },
    'replay-open': async () => {
      const replay = state.replay;
      const run = await api(`replay/runs/${id}`);
      if (state.replay !== replay) return;
      state.replay = {...emptyReplay(), sources:replay.sources, history:replay.history, selected:run.source,
                      run, runId:run.run_id};
      go('agent-run');
    },
    'replay-start': startReplay,
    pet: () => { state.petOpen=!state.petOpen; renderPet(); byId('companion').querySelector('.pet-launch').focus(); },
    'close-pet': () => { state.petOpen=false; renderPet(); byId('companion').querySelector('.pet-launch').focus(); },
    window: () => {
      if (state.analyzing) return;
      if (state.capture.window !== Number(value)) state.result = null;
      state.capture.window=Number(value);
      for (const control of document.querySelectorAll('[data-action="window"]')) control.setAttribute('aria-pressed', control === element);
      drawWave();
    },
    stop:stopCapture, analyze, generate:generateReport, export:exportReport,
    'clinical-stop': async () => {
      const session = state.clinical;
      const id = session.live.id;
      const result = await api(`clinical/captures/${id}/stop`,'POST',undefined,session.token);
      if (state.clinical === session && session.live.id === id) {
        await acceptClinicalCapture(session, result);
      }
    },
    'clinical-capture-analysis': () => openCapturedAnalysis(state.clinical, true),
    'clinical-use-capture': () => {
      state.clinical.record = state.clinical.live.recording_ref;
      state.clinical.mode = 'rms';
      render();
      byId('clinical-run').querySelector('[name="record"]').focus();
    },
    'clinical-patient-resume': async () => {
      const session = state.clinical;
      const id = session.patientWorkflow.workflow_id;
      session.followWorkflow = true;
      const workflow = await api(`clinical/patient-workflows/${id}/resume`,'POST',undefined,session.token);
      if (session.patientWorkflow?.workflow_id === id) await acceptPatientWorkflow(session, workflow);
    },
    'clinical-follow-window': async () => {
      const current = state.clinical;
      current.runId = current.view.lineage.latest_run_id;
      current.view = null;
      current.draft = null;
      renderClinicalStatus();
      await refreshClinical();
    },
    'clinical-report': async () => {
      const current = state.clinical;
      element.disabled = true;
      const previousRun = current.runId;
      const references = current.literature ? [current.literature.search_id] : [];
      try {
        const report = await api(`clinical/runs/${previousRun}/reports`,'POST',
                                 {operation:crypto.randomUUID(),literature_ids:references},current.token);
        if (current === state.clinical && current.runId === previousRun) {
          current.report = report;
          renderClinicalStatus();
        }
      } finally { element.disabled = false; }
    },
    'clinical-review': async () => {
      const current = state.clinical;
      const reviewed = await api(`clinical/reports/${current.report.report_id}/review`,'POST',
                                 {operation:crypto.randomUUID(),approved:true},current.token);
      if (current === state.clinical && current.report?.report_id === reviewed.report_id) {
        current.report = reviewed;
        renderClinicalStatus();
      }
    },
    'clinical-export': async () => {
      const {report,token} = state.clinical;
      const response = await fetch(`/api/clinical/reports/${report.report_id}/html`,{headers:{'X-EEG-Operator':token}});
      if (!response.ok) throw new Error('报告无法下载。');
      const url = URL.createObjectURL(await response.blob());
      const anchor = document.createElement('a');
      anchor.href = url;
      anchor.download = `EEGAgent-${report.report_id}.html`;
      anchor.click();
      window.setTimeout(() => URL.revokeObjectURL(url),1000);
    },
    report: () => { state.selected=id; go('reports'); },
    logout: async () => { await api('logout','POST'); await setAccount(null); state.auth='login'; state.verification=null; render(); toast('已退出登录'); },
  };
  try { await actions[action]?.(); } catch (error) { toast(error.message); }
});

document.addEventListener('submit', async (e) => {
  const form = e.target;
  if (!['replay-select','replay-mat-config','capture-form','auth-form','preferences-form','clinical-access','clinical-run','clinical-note','clinical-search','clinical-memory','clinical-capture','clinical-window','clinical-patient'].includes(form.id)) return;
  e.preventDefault();
  const data = Object.fromEntries(new FormData(form));
  const submit = form.querySelector('[type="submit"]');
  if (submit?.disabled) return;
  if (submit) submit.disabled = true;
  try {
    const context = state.clinical;
    if (form.id === 'replay-select') {
      const replay = state.replay;
      const selected = replayInputChoices(replay).find((source) => source.source === data.source);
      if (!selected) throw new Error('请选择一条 EEG 输入。');
      confirmReplayInput(replay, selected);
      return;
    } else if (form.id === 'replay-mat-config') {
      const replay = state.replay;
      const file = replay.file;
      const channelNames = String(data.channel_names || '').split(/[,，]/).map((item) => item.trim()).filter(Boolean);
      const notice = byId('mat-config-error');
      notice.hidden = true;
      try {
        const {source} = await api('replay/inputs/mat/configure','POST',{sha256:file.sha256, variable:data.variable,
          layout:data.layout, sampling_hz:Number(data.sampling_hz), unit:data.unit, channel_names:channelNames});
        if (state.replay === replay && replay.file === file) {
          file.settings = source.mat;
          confirmReplayInput(replay, source);
        }
      } catch (error) {
        if (state.replay === replay && replay.file === file) {
          notice.textContent = error.message;
          notice.hidden = false;
        }
      }
      return;
    } else if (form.id === 'clinical-access') {
      const session = await api('clinical/session','GET',undefined,data.token);
      if (context !== state.clinical) return;
      context.token = data.token;
      context.memoryEnabled = session.memory_enabled;
      context.captureSources = session.capture_sources;
      context.patientBindings = session.patient_bindings;
      context.historyRequiresVerification = session.history_requires_verification;
    } else if (form.id === 'clinical-patient') {
      const result = await api('clinical/patient-workflows','POST',{operation:crypto.randomUUID(),binding:data.binding},context.token);
      if (context !== state.clinical) return;
      context.followWorkflow = true;
      context.followCapture = false;
      context.runId = null;
      context.view = null;
      context.report = null;
      context.memory = null;
      render();
      await acceptPatientWorkflow(context, result);
      return;
    } else if (form.id === 'clinical-capture') {
      if (context.live && ['created','recording'].includes(context.live.state)) throw new Error('请先停止当前采集。');
      const source = context.captureSources.find((entry) => entry.source === data.source);
      const autoAnalyze = data.auto_analyze ? 'rms' : null;
      const result = await api('clinical/captures','POST',{operation:crypto.randomUUID(),source:data.source,
                               sample_count:Number(data.duration)*source.sampling_hz,auto_analyze:autoAnalyze},context.token);
      if (context !== state.clinical) return;
      context.followCapture = Boolean(autoAnalyze);
      context.livePreview = null;
      await acceptClinicalCapture(context, result);
      await refreshClinicalCapture();
      return;
    } else if (form.id === 'clinical-run') {
      const result = await api('clinical/runs','POST',{record:data.record, mode:data.mode, operation:crypto.randomUUID()},context.token);
      if (context !== state.clinical) return;
      context.followWorkflow = false;
      context.followCapture = false;
      context.runId = result.run_id;
      context.record = data.record;
      context.mode = data.mode;
      context.view = null;
      context.draft = null;
      context.report = null;
      render();
      await refreshClinical();
      return;
    } else if (form.id === 'clinical-note') {
      if (!context.view) throw new Error('正在读取状态版本，请稍后提交。');
      const revision = context.draft?.expected_revision ?? context.view.revision;
      const operation = context.draft?.operation ?? crypto.randomUUID();
      context.draft = {expected_revision:revision, operation};
      await api(`clinical/runs/${context.runId}/observation`,'POST',{...context.draft,note:data.note},context.token);
      if (context !== state.clinical) return;
      context.draft = null;
      form.reset();
      await refreshClinical();
      toast('状态已登记');
      return;
    } else if (form.id === 'clinical-window') {
      if (!context.view) throw new Error('正在读取状态版本，请稍后提交。');
      const result = await api(`clinical/runs/${context.runId}/window`,'POST',{
        operation:crypto.randomUUID(), expected_revision:context.view.revision, start_s:Number(data.start_s),
        window_s:Number(data.window_s), note:data.note,
      },context.token);
      if (context !== state.clinical) return;
      context.runId = result.run.run_id;
      context.view = null;
      context.draft = null;
      form.reset();
      renderClinicalStatus();
      await refreshClinical();
      toast('新窗口已排队');
      return;
    } else if (form.id === 'clinical-search') {
      const result = await api('clinical/literature','POST',{operation:crypto.randomUUID(),topic:data.topic},context.token);
      if (context !== state.clinical) return;
      context.literature = result;
      const target = byId('clinical-literature');
      if (target) target.innerHTML = clinicalLiterature();
      return;
    } else if (form.id === 'clinical-memory') {
      const workflow = context.patientWorkflow;
      const result = await api('clinical/memory/query','POST',{record:data.record,role:data.role,query:data.query,
                               workflow_id:workflow?.history_enabled && workflow.emotion_record === data.record ? workflow.workflow_id : null},context.token);
      if (context !== state.clinical) return;
      context.memory = result;
      const target = byId('clinical-memory-results');
      if (target) target.innerHTML = clinicalMemory();
      return;
    } else if (form.id === 'capture-form') {
      startCapture(data.subject);
    } else if (form.id === 'preferences-form') {
      const prefs = {...state.preferences, pet:!!data.pet, notifications:!!data.notifications};
      if (state.account) await api('preferences','PUT',prefs); else saveLocal('eeg-ui-guest-prefs',prefs);
      state.preferences = prefs;
      if (!prefs.pet) state.petOpen = false;
      toast('设置已保存');
    } else if (state.auth === 'register') {
      state.verification = await api('register','POST',data);
      state.auth = 'verify';
    } else if (state.auth === 'verify') {
      await api('verify','POST',{email:state.verification.email, code:data.code});
      state.verification = {email:state.verification.email};
      state.auth = 'login';
      toast('账户已验证，请登录');
    } else {
      const returnToCapture = Boolean(state.replay.pendingFile);
      await setAccount(await api('login','POST',data));
      state.verification = null;
      toast('登录成功');
      go(returnToCapture ? 'capture' : 'agent-run');
      return;
    }
    render();
  } catch (error) {
    if (form.id === 'clinical-note' && error.status === 409) {
      state.clinical.draft = null;
      await refreshClinical();
    }
    const notice = byId('form-error');
    if (form.id === 'auth-form' && notice) { notice.hidden=false; notice.textContent=error.message; }
    else toast(error.message);
  } finally {
    if (submit) submit.disabled = false;
  }
});

document.addEventListener('input', (event) => {
  if (event.target.form?.id !== 'clinical-note' || !state.clinical.view) return;
  const revision = state.clinical.draft?.expected_revision ?? state.clinical.view.revision;
  state.clinical.draft = {expected_revision:revision, operation:crypto.randomUUID()};
});

document.addEventListener('change', (event) => {
  const field = event.target;
  if (field.id === 'replay-file' && field.files?.length) {
    void matchReplayFile(field.files[0]);
  } else if (field.name === 'source' && field.form?.id === 'replay-select') {
    const replay = state.replay;
    replay.choice = field.value;
    const selected = replayInputChoices(replay).find((source) => source.source === field.value);
    byId('replay-input-details').textContent = replayInputDetails(selected);
  }
});

document.querySelectorAll('[data-icon]').forEach((el) => { el.innerHTML=icon(el.dataset.icon); });
window.addEventListener('hashchange',route);
window.addEventListener('resize',drawWave);
window.addEventListener('resize',drawClinicalWave);
window.setInterval(refreshClinical, 400);
window.setInterval(refreshClinicalCapture, 400);
window.setInterval(refreshPatientWorkflow, 400);
window.setInterval(refreshReplay, 450);
window.setInterval(() => {
  if (state.capture.started === null) return;
  const duration = currentDuration();
  if (duration >= 120) { stopCapture(); return; }
  document.querySelectorAll('[data-elapsed]').forEach((node) => { node.textContent=clock(duration); });
  drawWave();
}, 120);
state.replayEnabled = document.body.dataset.replayEnabled === 'true';
await setAccount(null);
route();
try { const session = await api('session'); state.replayEnabled = Boolean(session.replay_enabled);
  if (session.account) await setAccount(session.account);
  render();
  if (['analysis','overview'].includes(state.page)) void loadReplayHistory();
}
catch { toast('本地账户服务暂不可用。'); }
