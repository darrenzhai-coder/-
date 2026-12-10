/* 合同智能审核系统 · 前端逻辑（原生 JS，无 CDN、无构建步骤）
 * 后端契约见 docs/接口契约.md §10.6。
 */
'use strict';

const $ = (sel, root) => (root || document).querySelector(sel);
const $$ = (sel, root) => Array.from((root || document).querySelectorAll(sel));

/** 调用动效层（幂等）。动效层任何异常都不得影响审核功能本身。 */
function motionInit() {
  try {
    if (window.__motion && typeof window.__motion.init === 'function') window.__motion.init();
  } catch (e) { /* 动效失败不影响功能 */ }
}

/** 系统是否要求"减少动态效果"（用于把 smooth 滚动也降级为 auto）。 */
function prefersReduced() {
  try {
    return !!(window.__motion && window.__motion.prefersReduced && window.__motion.prefersReduced());
  } catch (e) {
    return false;
  }
}

const state = {
  capabilities: null,
  review: null,
  annotations: {}, // risk_key -> {verdict, note, error_type, suggested_keywords}
  busy: false,
  reviewOrigin: 'upload', // 'upload' = 本次提交；'history' = 从审核记录打开
};

const ERROR_TYPES = ['漏报', '误报', '等级错误', '建议不合适'];

/* ------------------------------------------------------------------ 工具 */
function esc(value) {
  return String(value === null || value === undefined ? '' : value)
    .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
}

function toast(message, isError) {
  const el = $('#toast');
  el.textContent = message;
  el.className = 'toast' + (isError ? ' err' : '');
  clearTimeout(toast._timer);
  toast._timer = setTimeout(() => el.classList.add('hidden'), 4200);
}

function pct(value) {
  if (value === null || value === undefined || value === '') return '—';
  const num = Number(value);
  if (Number.isNaN(num)) return esc(value);
  return num <= 1 ? (num * 100).toFixed(1) + '%' : String(num);
}

async function api(path, options) {
  const opts = Object.assign({ method: 'GET' }, options || {});
  const res = await fetch(path, opts);
  const type = res.headers.get('Content-Type') || '';
  let data = null;
  if (type.indexOf('application/json') >= 0) {
    try { data = await res.json(); } catch (e) { data = null; }
  } else {
    data = await res.text();
  }
  if (!res.ok) {
    const msg = (data && data.error) ? data.error : ('HTTP ' + res.status);
    const err = new Error(msg);
    err.status = res.status;
    err.payload = data;
    throw err;
  }
  return data;
}

function jsonPost(path, body, method) {
  return api(path, {
    method: method || 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body || {}),
  });
}

function badge(text, kind) {
  return '<span class="badge badge-' + (kind || 'muted') + '">' + esc(text) + '</span>';
}

/* ------------------------------------------------------- 启动：健康检查 */
async function bootstrap() {
  try {
    const health = await api('/api/health');
    $('#mode-badge').textContent = '服务正常 · v' + health.version;
    $('#mode-badge').className = 'badge badge-ok';
  } catch (e) {
    $('#mode-badge').textContent = '服务不可用';
    $('#mode-badge').className = 'badge badge-err';
    toast('无法连接后端：' + e.message, true);
  }
  try {
    const caps = await api('/api/capabilities');
    state.capabilities = caps;
    $('#store-badge').textContent = '存储：' + (caps.store === 'sqlite' ? 'SQLite' : '内存兜底');
    $('#store-badge').className = 'badge ' + (caps.store === 'sqlite' ? 'badge-ok' : 'badge-warn');
    const notes = [];
    if (!caps.loaders) {
      notes.push('文件加载器 contract_review.loaders 未就绪：当前只能粘贴文本或上传 .txt / .md（.docx/.pdf/图片会返回明确错误提示）。');
    }
    if (!caps.engine_ready) {
      notes.push('审核引擎未就绪（' + esc(caps.engine_error || '未知原因') + '）：提交审核将返回 503；集成期依赖 contract_review.offline_engine 到位后自动可用。');
    }
    if (caps.store === 'memory') {
      notes.push('存储降级为进程内内存字典（contract_review.store 未就绪）：重启后审核记录与反馈标注会丢失。');
    }
    if (notes.length) {
      const box = $('#capability-banner');
      box.className = 'banner' + (caps.engine_ready ? '' : ' err');
      box.innerHTML = '<strong>降级提示</strong><ul><li>' + notes.join('</li><li>') + '</li></ul>';
    }
  } catch (e) { /* 能力探测失败不阻断页面 */ }
  loadTemplates();
  loadHistory();
  loadMetrics();
}

/* --------------------------------------------------------------- 上传区 */
function switchTab(name) {
  $$('.tab').forEach((tab) => tab.classList.toggle('active', tab.dataset.tab === name));
  $$('.tab-panel').forEach((panel) => panel.classList.toggle('hidden', panel.dataset.panel !== name));
}

function bindDropzone() {
  const zone = $('#dropzone');
  const input = $('#file-input');
  input.addEventListener('change', () => {
    const file = input.files && input.files[0];
    $('#picked-file').textContent = file ? ('已选择：' + file.name + '（' + Math.round(file.size / 1024) + ' KB）') : '';
    if (file) $('#filename-input').value = file.name;
  });
  ['dragenter', 'dragover'].forEach((evt) =>
    zone.addEventListener(evt, (e) => { e.preventDefault(); zone.classList.add('dragover'); }));
  ['dragleave', 'drop'].forEach((evt) =>
    zone.addEventListener(evt, (e) => { e.preventDefault(); zone.classList.remove('dragover'); }));
  zone.addEventListener('drop', (e) => {
    const file = e.dataTransfer && e.dataTransfer.files && e.dataTransfer.files[0];
    if (!file) return;
    input.files = e.dataTransfer.files;
    $('#picked-file').textContent = '已选择：' + file.name;
    $('#filename-input').value = file.name;
  });
}

/**
 * 把后端错误对象拼成"人能照着做"的一句话。
 * 注意：后端返回的是 `details`（数组，可能多条）与 `hint`；早期前端只读了 `detail`（单数），
 * 导致"缺少 pytesseract 请执行 pip install…"这类**可执行的安装指引**永远到不了用户，
 * 用户只看到"审核失败：无法提取到合同文本（该文件需要 OCR）"这种死胡同提示。
 */
function errDetail(e) {
  const p = (e && e.payload) || {};
  const parts = [];
  if (Array.isArray(p.details)) parts.push(...p.details.filter(Boolean));
  if (p.detail) parts.push(p.detail);
  if (p.hint) parts.push(p.hint);
  const seen = new Set();
  const uniq = parts.map((s) => String(s).trim()).filter((s) => s && !seen.has(s) && seen.add(s));
  return uniq.length ? '（' + uniq.join('；') + '）' : '';
}

async function submitReview() {
  if (state.busy) return;
  const activeTab = ($('.tab.active') || {}).dataset ? $('.tab.active').dataset.tab : 'file';
  const templateId = $('#template-select').value;
  const status = $('#upload-status');
  const button = $('#submit-btn');

  let request;
  if (activeTab === 'file') {
    const file = $('#file-input').files && $('#file-input').files[0];
    if (!file) { toast('请先选择文件，或切换到「粘贴文本」', true); return; }
    const form = new FormData();
    form.append('file', file, file.name);
    if (templateId) form.append('template_id', templateId);
    request = { method: 'POST', body: form };
  } else {
    const text = $('#text-input').value.trim();
    if (!text) { toast('请粘贴合同文本', true); return; }
    request = {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ text: text, filename: $('#filename-input').value || 'pasted_contract.txt', template_id: templateId }),
    };
  }

  // P7：若此前正在看历史记录，本次提交会替换该视图，给一次提示
  const wasHistory = state.reviewOrigin === 'history';
  state.busy = true;
  button.disabled = true;
  button.textContent = '审核中…';
  showBusyBar();
  status.textContent = '审核中（离线模式秒级返回）…';
  try {
    const created = await api('/api/review', request);
    status.textContent = '审核完成：' + created.review_id;
    if (created.warnings && created.warnings.length) {
      toast('审核完成，但有 ' + created.warnings.length + ' 条警告', false);
    }
    await openReview(created.review_id, 'upload');
    if (wasHistory) toast('已切换到本次审核结果');
    loadHistory();
  } catch (e) {
    status.textContent = '';
    const detail = errDetail(e);
    toast('审核失败：' + e.message + detail, true);
    if (e.payload && e.payload.hint) status.textContent = e.payload.hint;
  } finally {
    state.busy = false;
    button.disabled = false;
    button.textContent = '开始审核';
    hideBusyBar();
  }
}

/* --------------------------------------------------------------- 结果渲染 */
async function openReview(reviewId, origin) {
  const record = await api('/api/review/' + encodeURIComponent(reviewId));
  state.review = record;
  state.reviewOrigin = origin === 'history' ? 'history' : 'upload';
  state.annotations = {};
  (record.feedback || []).forEach((item) => {
    state.annotations[item.risk_key] = {
      verdict: item.verdict,
      note: item.note || '',
      error_type: item.error_type || '',
      suggested_keywords: (item.suggested_keywords || []).join('，'),
      saved: true,
    };
  });
  renderOverview(record);
  renderElements(record);
  renderRisks(record);
  renderComparisons(record);
  renderCompliance(record);
  renderCrossClause(record);
  renderReviseHistory(record);
  renderResultToolbar(record);
  const root = $('#result-root');
  root.classList.remove('hidden');
  // 9) 模糊进入：结果区以"模糊 → 清晰"出现，替代生硬切换。
  //    先移除再加回，保证重复审核时动画可重放（读取 offsetWidth 强制重排）。
  root.classList.remove('blur-in');
  void root.offsetWidth;
  root.classList.add('blur-in');
  // 2) 滚动显现：结果区卡片进入视口时依次显现（.reveal 由 JS 添加，JS 失效时不会被隐藏）
  $$('#result-root > .card').forEach((card) => card.classList.add('reveal'));
  motionInit();
  // 顶栏是 sticky：靠 #result-root 的 scroll-margin-top 抵消遮挡（见 style.css）
  root.scrollIntoView({ behavior: prefersReduced() ? 'auto' : 'smooth', block: 'start' });
}

/** 结果区工具条：返回按钮文案 + 来源标识（本次提交 / 历史记录 · id）。 */
function renderResultToolbar(record) {
  const back = $('#result-back-btn');
  const info = $('#result-origin');
  if (back) back.textContent = state.reviewOrigin === 'history' ? '← 返回审核记录' : '← 返回上传';
  if (info) {
    info.textContent = state.reviewOrigin === 'history'
      ? ('历史记录 · ' + ((record && record.review_id) || ''))
      : '本次提交';
  }
}

/** 结果区当前是否可见。 */
function isResultVisible() {
  const root = $('#result-root');
  return !!root && !root.classList.contains('hidden');
}

/** 短暂高亮来源区域（返回历史记录时提示"回到这里了"）。 */
function flashHistory() {
  const table = $('#history-table');
  if (!table || !table.classList || typeof setTimeout !== 'function') return;
  table.classList.add('flash');
  setTimeout(() => table.classList.remove('flash'), 1200);
}

/** 关闭结果区，回到来源位置（历史 → 审核记录表；上传 → 上传卡片）。 */
function closeResult() {
  const root = $('#result-root');
  if (!root || root.classList.contains('hidden')) return false;
  const origin = state.reviewOrigin;
  root.classList.add('hidden');
  root.classList.remove('blur-in');
  state.review = null;
  const target = origin === 'history' ? $('#history-table') : $('#upload-card');
  if (target && typeof target.scrollIntoView === 'function') {
    target.scrollIntoView({ behavior: prefersReduced() ? 'auto' : 'smooth', block: 'start' });
  }
  if (origin === 'history') flashHistory();
  return true;
}

/** 审核中的不确定进度条（reduce 下动画关闭，仍有静态填充 + 文案）。 */
function showBusyBar() {
  hideBusyBar();
  const uploadCard = $('#upload-card');
  if (!uploadCard || !uploadCard.parentNode || typeof document.createElement !== 'function') return;
  const bar = document.createElement('div');
  bar.className = 'busy-bar';
  bar.id = 'busy-bar';
  bar.setAttribute('role', 'status');
  const track = document.createElement('span');
  track.className = 'busy-bar-track';
  const fill = document.createElement('span');
  fill.className = 'busy-bar-fill';
  track.appendChild(fill);
  const text = document.createElement('span');
  text.className = 'busy-text';
  text.textContent = '正在审核，请稍候…';
  bar.appendChild(track);
  bar.appendChild(text);
  uploadCard.parentNode.insertBefore(bar, uploadCard.nextSibling);
}

function hideBusyBar() {
  const bar = $('#busy-bar');
  if (bar && bar.parentNode && typeof bar.parentNode.removeChild === 'function') {
    bar.parentNode.removeChild(bar);
  }
}

function renderOverview(record) {
  const summary = record.risk_summary || {};
  $('#st-type').textContent = record.contract_type || '未识别';
  $('#st-confidence').textContent = '分类置信度 ' + pct(record.confidence);
  $('#st-state').textContent = record.state || '—';
  $('#st-state').className = record.state === 'DONE' ? 'pass' : 'fail';
  $('#st-mode').textContent = record.mode || '';
  $('#st-risks').innerHTML =
    '<span class="lv lv-高">高 ' + (summary.high || 0) + '</span> ' +
    '<span class="lv lv-中">中 ' + (summary.medium || 0) + '</span> ' +
    '<span class="lv lv-低">低 ' + (summary.low || 0) + '</span>';
  $('#st-redo').textContent = '打回次数 ' + (record.redo_count || 0) + ' · 条款 ' + ((record.envelopes && record.envelopes['文档解析与条款切分Agent'] && record.envelopes['文档解析与条款切分Agent'].output && record.envelopes['文档解析与条款切分Agent'].output.clauses || []).length);
  $('#st-id').textContent = record.review_id || '—';
  $('#st-time').textContent = (record.created_at || '') + ' · ' + (record.filename || '');
  const htmlUrl = '/api/review/' + encodeURIComponent(record.review_id) + '/report?format=html';
  $('#report-html-link').href = htmlUrl;
  $('#report-html-link-2').href = htmlUrl;
  $('#report-md-link').href = '/api/review/' + encodeURIComponent(record.review_id) + '/report?format=md';

  const warnings = record.warnings || [];
  const box = $('#warnings-box');
  if (warnings.length) {
    box.className = 'warn-box';
    box.innerHTML = '<strong>流程警告（' + warnings.length + '）</strong><ul><li>' +
      warnings.map(esc).join('</li><li>') + '</li></ul>';
  } else {
    box.className = 'warn-box hidden';
    box.innerHTML = '';
  }
}

function renderElements(record) {
  const tbody = $('#elements-table tbody');
  const rows = record.elements || [];
  tbody.innerHTML = rows.map((row) => {
    const value = row.value === null || row.value === undefined || row.value === ''
      ? '<span class="muted">未识别</span>' : esc(row.value);
    return '<tr><td>' + esc(row.label || row.field) + '</td><td>' + value + '</td><td class="muted">' +
      esc(row.position || '—') + '</td><td>' + pct(row.confidence) + '</td><td class="muted">' + esc(row.note || '') + '</td></tr>';
  }).join('');
  const extractor = record.extractor || {};
  const missing = extractor.missing_fields || [];
  $('#elements-missing').textContent = missing.length
    ? '缺失字段（ExtractorAgent.missing_fields）：' + missing.join('、')
    : (rows.length ? '' : '要素抽取结果为空（该 Agent 可能已降级）。');
}

function renderRisks(record) {
  const tbody = $('#risks-table tbody');
  const risks = record.risks || [];
  tbody.innerHTML = risks.map((risk, index) => {
    const key = risk.risk_key || (String(risk.clause_id || '?') + '|' + String(risk.risk_type || '?') + '|' + index);
    const anno = state.annotations[key] || {};
    const saved = anno.saved
      ? '<span class="anno-saved">已标注：' + (anno.verdict === 'correct' ? '正确' : '错误') + '</span>' : '';
    return '<tr data-risk-key="' + esc(key) + '">' +
      '<td><strong>' + esc(risk.clause_id || '—') + '</strong></td>' +
      '<td>' + esc(risk.risk_type || '—') + '</td>' +
      '<td><span class="lv lv-' + esc(risk.level || '低') + '">' + esc(risk.level || '—') + '</span></td>' +
      '<td>' + esc(risk.reason || '') +
        '<div class="cell-note">法律依据：' + esc(risk.legal_basis || '—') + '</div>' +
        '<div class="cell-note">修改建议：' + esc(risk.suggestion || '—') + '</div>' +
        (risk.original_text ? '<p class="orig-text">' + esc(risk.original_text) + '</p>' : '') +
      '</td>' +
      '<td>' + pct(risk.confidence) + '</td>' +
      '<td><div class="annotate">' +
        '<div class="anno-buttons">' +
          '<button class="anno-btn' + (anno.verdict === 'correct' ? ' on-correct' : '') + '" data-verdict="correct">正确</button>' +
          '<button class="anno-btn' + (anno.verdict === 'wrong' ? ' on-wrong' : '') + '" data-verdict="wrong">错误</button>' +
          '<button class="anno-btn" data-save="1">保存</button>' +
        '</div>' +
        '<select class="anno-error' + (anno.verdict === 'wrong' && !anno.error_type ? ' required' : '') + '"' +
          (anno.verdict === 'correct' ? ' disabled' : '') +
          ' title="错误类型（verdict=错误 时必填，供反馈学习 Agent 分类生成规则更新）">' +
          '<option value="">错误类型…</option>' +
          ERROR_TYPES.map((t) => '<option value="' + esc(t) + '"' + (anno.error_type === t ? ' selected' : '') + '>' + esc(t) + '</option>').join('') +
        '</select>' +
        '<input class="anno-note" type="text" placeholder="备注（必填建议：说明错误原因）" value="' + esc(anno.note || '') + '">' +
        '<input class="anno-keywords" type="text" placeholder="建议补充关键词（逗号分隔，可选）" value="' + esc(anno.suggested_keywords || '') + '">' +
        '<span class="anno-msg">' + saved + '</span>' +
      '</div></td></tr>';
  }).join('');
  $('#risks-empty').textContent = risks.length ? '' : '未识别到风险（或风险 Agent 已降级）。';
  bindAnnotationEvents();
}

function bindAnnotationEvents() {
  $$('#risks-table tbody tr').forEach((tr) => {
    const key = tr.dataset.riskKey;
    const note = $('.anno-note', tr);
    const errorSel = $('.anno-error', tr);
    const keywords = $('.anno-keywords', tr);
    $$('.anno-btn', tr).forEach((btn) => {
      btn.addEventListener('click', async () => {
        if (btn.dataset.save) { await saveAnnotation(tr, key); return; }
        const verdict = btn.dataset.verdict;
        state.annotations[key] = Object.assign({}, state.annotations[key] || {}, { verdict: verdict, saved: false });
        $$('.anno-btn[data-verdict]', tr).forEach((b) => {
          b.classList.toggle('on-correct', b.dataset.verdict === 'correct' && verdict === 'correct');
          b.classList.toggle('on-wrong', b.dataset.verdict === 'wrong' && verdict === 'wrong');
        });
        errorSel.classList.toggle('required', verdict === 'wrong');
        errorSel.disabled = verdict === 'correct';
        $('.anno-msg', tr).innerHTML = '<span class="hint">已选择「' + (verdict === 'correct' ? '正确' : '错误') +
          (verdict === 'wrong' ? '」，请选择错误类型后点「保存」' : '」，点「保存」写入反馈库') + '</span>';
      });
    });
    note.addEventListener('input', () => {
      state.annotations[key] = Object.assign({}, state.annotations[key] || {}, { note: note.value });
    });
    errorSel.addEventListener('change', () => {
      state.annotations[key] = Object.assign({}, state.annotations[key] || {}, { error_type: errorSel.value });
    });
    keywords.addEventListener('input', () => {
      state.annotations[key] = Object.assign({}, state.annotations[key] || {}, { suggested_keywords: keywords.value });
    });
  });
}

async function saveAnnotation(tr, key) {
  const anno = state.annotations[key] || {};
  const msg = $('.anno-msg', tr);
  if (!anno.verdict) { msg.innerHTML = '<span class="anno-err">请先选择「正确」或「错误」</span>'; return; }
  if (anno.verdict === 'wrong' && !anno.error_type) {
    msg.innerHTML = '<span class="anno-err">标注为错误时必须选择错误类型（漏报/误报/等级错误/建议不合适）</span>';
    return;
  }
  const risk = (state.review.risks || []).find((r) => (r.risk_key || '') === key) || {};
  msg.innerHTML = '<span class="hint">保存中…</span>';
  try {
    const res = await jsonPost('/api/review/' + encodeURIComponent(state.review.review_id) + '/feedback', {
      risk_key: key,
      risk_type: risk.risk_type || '',
      level: risk.level || '',
      verdict: anno.verdict,
      note: anno.note || '',
      error_type: anno.verdict === 'wrong' ? (anno.error_type || '') : '',
      suggested_keywords: anno.suggested_keywords || '',
    });
    state.annotations[key] = Object.assign({}, anno, { saved: true });
    msg.innerHTML = '<span class="anno-saved">已保存' +
      (anno.verdict === 'wrong' ? '（' + esc(anno.error_type) + '）' : '') +
      '（反馈库共 ' + res.total + ' 条）</span>';
    toast('标注已写入反馈库（含错误类型），可供反馈学习 Agent 消费');
  } catch (e) {
    const detail = e.payload && e.payload.error ? e.payload.error : e.message;
    msg.innerHTML = '<span class="anno-err">保存失败：' + esc(detail) + '</span>';
  }
}

function renderComparisons(record) {
  const rows = record.comparisons || [];
  const summary = record.comparison_summary || {};
  $('#compare-chips').innerHTML =
    badge('共 ' + rows.length + ' 项', 'brand') +
    badge('缺失 ' + (summary.missing_count === null || summary.missing_count === undefined ? '—' : summary.missing_count), 'warn') +
    badge('偏离 ' + (summary.deviated_count === null || summary.deviated_count === undefined ? '—' : summary.deviated_count), 'warn');
  $('#compare-table tbody').innerHTML = rows.map((item) =>
    '<tr><td><strong>' + esc(item.standard_clause_id || '—') + '</strong><span class="cell-note">' + esc(item.name || '') + '</span></td>' +
    '<td class="status-' + esc(item.status || '') + '">' + esc(item.status || '—') + '</td>' +
    '<td>' + esc(item.contract_clause || '（合同中未找到对应条款）') + '</td>' +
    '<td class="muted">' + esc(item.legal_basis || '—') + '</td>' +
    '<td>' + esc(item.suggestion || '—') + '</td></tr>'
  ).join('') || '<tr><td colspan="5" class="muted">无比对结果</td></tr>';
}

function renderCompliance(record) {
  const compliance = record.compliance || {};
  const issues = compliance.compliance_issues || [];
  const overall = compliance.overall_compliance || '（合规审查未执行或已降级）';
  const alert = compliance.risk_alert || '';
  let html = '<div class="compliance-head">' + badge('总体结论：' + overall, /不|否|违规/.test(overall) ? 'warn' : 'ok');
  if (alert) html += badge('风险提示：' + alert, 'err');
  html += badge('合规问题 ' + issues.length + ' 项', 'brand') + '</div>';
  if (issues.length) {
    html += '<table class="data-table"><thead><tr><th>条款</th><th>维度</th><th>问题</th><th>法律依据</th><th>建议</th></tr></thead><tbody>' +
      issues.map((item) =>
        '<tr><td>' + esc(item.clause_id || '—') + '</td><td>' + esc(item.dimension || '—') + '</td><td>' +
        esc(item.issue || '') + (item.severity ? ' <span class="lv lv-' + esc(item.severity) + '">' + esc(item.severity) + '</span>' : '') +
        '</td><td class="muted">' + esc(item.legal_basis || '—') + '</td><td>' + esc(item.suggestion || '—') + '</td></tr>'
      ).join('') + '</tbody></table>';
  }
  $('#compliance-box').innerHTML = html;
}

function renderCrossClause(record) {
  const cross = record.cross_clause || {};
  const conflicts = cross.conflicts || [];
  const summary = cross.summary || {};
  const source = cross.source === 'webapp.fallback' ? '内置启发式兜底' : 'contract_review.cross_clause';
  $('#cross-chips').innerHTML =
    badge('节点 ' + (summary.node_count || 0), 'brand') +
    badge('关联 ' + (summary.edge_count || 0), 'brand') +
    badge('冲突 ' + (summary.conflict_count === undefined ? conflicts.length : summary.conflict_count), conflicts.length ? 'err' : 'ok') +
    badge(source, 'muted');
  if (!conflicts.length) {
    $('#cross-list').innerHTML = '<p class="hint">未检测到跨条款冲突' +
      (cross.note ? '（' + esc(cross.note) + '）' : '') + '</p>';
    return;
  }
  $('#cross-list').innerHTML = conflicts.map((item) =>
    '<div class="conflict sev-' + esc(item.severity || '低') + '">' +
      '<h3>' + esc(item.type || '冲突') + ' <span class="lv lv-' + esc(item.severity || '低') + '">' + esc(item.severity || '低') + '</span></h3>' +
      '<div class="meta">涉及条款：' + esc((item.clauses || []).join(' ↔ ')) + '</div>' +
      '<div>' + esc(item.description || '') + '</div>' +
      '<div class="meta">法律依据：' + esc(item.legal_basis || '—') + '</div>' +
      '<div class="fix">建议：' + esc(item.suggestion || '—') + '</div>' +
    '</div>'
  ).join('');
}

function renderReviseHistory(record) {
  const history = record.revise_history || [];
  const box = $('#revise-history');
  if (!history.length) {
    box.innerHTML = '<p class="hint">尚无对话记录。输入修改要求（如「删除第 8 条的无限责任」），由多轮修改建议 Agent 给出条款改写与冲突提示。</p>';
    return;
  }
  box.innerHTML = history.map((entry) => {
    const out = entry.output || {};
    let agentHtml = '';
    if (out.clause_id || out.modified_text) {
      agentHtml += '<div><strong>' + esc(out.clause_id || '') + '</strong> 第 ' + esc(out.version || entry.version) + ' 版</div>';
      if (out.original_text) agentHtml += '<div class="cell-note">原文：' + esc(out.original_text) + '</div>';
      if (out.modified_text) agentHtml += '<div>改写：' + esc(out.modified_text) + '</div>';
      if (out.reason) agentHtml += '<div class="cell-note">理由：' + esc(out.reason) + '</div>';
      if (out.conflicts && out.conflicts.length) {
        agentHtml += '<div class="cell-note">新增冲突：' + out.conflicts.map((c) => esc((c.clause_id || '') + ' ' + (c.description || ''))).join('；') + '</div>';
      }
      if (out.need_clarification) agentHtml += '<div class="anno-err">需要澄清更多信息后才能定稿</div>';
    } else {
      agentHtml += '<div class="cell-note">Agent 未返回结构化改写（' + esc(entry.status || '') + '）' +
        (entry.errors && entry.errors.length ? '：' + esc(String(entry.errors[0])) : '') + '</div>';
    }
    return '<div class="bubble user"><span class="who">我 · 第 ' + esc(entry.version) + ' 轮</span>' + esc(entry.request) + '</div>' +
      '<div class="bubble agent"><span class="who">多轮修改建议Agent</span>' + agentHtml + '</div>';
  }).join('');
  box.scrollTop = box.scrollHeight;
}

async function sendRevise() {
  if (!state.review) return;
  const input = $('#revise-input');
  const request = input.value.trim();
  if (!request) { toast('请输入修改要求', true); return; }
  const status = $('#revise-status');
  status.textContent = '多轮修改建议 Agent 处理中…';
  try {
    const res = await jsonPost('/api/revise', { review_id: state.review.review_id, request: request });
    state.review.revise_history = res.history || [];
    renderReviseHistory(state.review);
    input.value = '';
    status.textContent = '';
  } catch (e) {
    status.textContent = '';
    const detail = errDetail(e);
    toast('修改建议生成失败：' + e.message + detail, true);
    if (e.payload && e.payload.hint) status.textContent = e.payload.hint;
  }
}

/* ----------------------------------------------------------- 反馈闭环 */
async function exportFeedback() {
  try {
    const res = await jsonPost('/api/feedback/export', {});
    // D-5：导出文件按 (review_id, risk_key) 去重，条数以文件为准；原始条数一并展示，避免"文件与提示不一致"
    const dedup = res.deduplicated || 0;
    const raw = res.total_raw || res.count;
    const detail = dedup > 0
      ? ('原始 ' + raw + ' 条 → 导出 ' + res.count + ' 条（同一标注目标只保留最新，去重 ' + dedup + ' 条）')
      : ('已导出 ' + res.count + ' 条');
    $('#feedback-status').textContent = detail + ' → ' + res.path;
    toast('反馈已导出为 §5.4 格式，可供 FeedbackAgent 消费');
  } catch (e) {
    toast('导出失败：' + e.message, true);
  }
}

async function learnFeedback() {
  const box = $('#learn-output');
  try {
    const res = await jsonPost('/api/feedback/learn', {});
    box.classList.remove('hidden');
    box.textContent = JSON.stringify(res.feedback, null, 2);
    toast('反馈学习 Agent 已消费 ' + res.consumed + ' 条标注');
  } catch (e) {
    box.classList.remove('hidden');
    box.textContent = '反馈学习失败：' + e.message + (errDetail(e)) +
      (e.payload && e.payload.hint ? '\n' + e.payload.hint : '');
    toast('反馈学习失败：' + e.message, true);
  }
}

/* ------------------------------------------------------------- 模板管理 */
async function loadTemplates() {
  try {
    const data = await api('/api/templates');
    const select = $('#template-select');
    const current = select.value;
    select.innerHTML = '<option value="">内置默认模板</option>' + (data.templates || []).map((item) =>
      '<option value="' + esc(item.template_id) + '">' + esc(item.name || item.template_id) +
      '（' + (item.clause_count || 0) + ' 条' + (item.source === 'builtin' ? '·内置' : '') + '）</option>'
    ).join('');
    if (current) select.value = current;
  } catch (e) { /* 忽略 */ }
}

async function uploadTemplate(file) {
  const form = new FormData();
  form.append('file', file, file.name);
  form.append('template_id', file.name.replace(/\.json$/i, ''));
  form.append('name', file.name);
  try {
    const res = await api('/api/templates', { method: 'POST', body: form });
    toast('模板已保存：' + res.template_id + '（' + res.clause_count + ' 条）');
    loadTemplates();
  } catch (e) {
    toast('模板上传失败：' + e.message, true);
  }
}

/* --------------------------------------------------------- 历史与指标 */
async function loadHistory() {
  try {
    const data = await api('/api/reviews?limit=50');
    const rows = data.reviews || [];
    $('#history-table tbody').innerHTML = rows.map((row) => {
      const s = row.risk_summary || {};
      return '<tr class="hover-lift"><td class="mono">' + esc(row.review_id) + '</td><td>' + esc(row.filename || '') + '</td><td>' +
        esc(row.contract_type || '未识别') + '</td><td>' + esc(row.state || '') + '</td><td>' +
        '<span class="lv lv-高">' + (s.high || 0) + '</span> <span class="lv lv-中">' + (s.medium || 0) + '</span> <span class="lv lv-低">' + (s.low || 0) + '</span>' +
        '</td><td class="muted">' + esc(row.created_at || '') + '</td>' +
        '<td><button class="ghost small" data-open="' + esc(row.review_id) + '">查看</button></td></tr>';
    }).join('');
    $('#history-empty').textContent = rows.length ? '' : '暂无审核记录';
    const errBox = $('#history-error');
    if (errBox) errBox.textContent = '';
    $$('#history-table button[data-open]').forEach((btn) =>
      btn.addEventListener('click', () => openReview(btn.dataset.open, 'history').catch((e) => toast(e.message, true))));
    motionInit();
  } catch (e) {
    // P4：加载失败必须可见，不能静默（否则 #history-empty 的"暂无审核记录"会误导用户）
    const errBox = $('#history-error');
    if (errBox) errBox.textContent = '加载失败：' + ((e && e.message) || e);
    const empty = $('#history-empty');
    if (empty) empty.textContent = '';  // 失败时不得再显示"暂无审核记录"（用户会以为真的没有记录）
  }
}

async function loadMetrics() {
  const box = $('#metrics-box');
  try {
    const m = await api('/api/metrics');
    const cls = m.classification || {};
    const el = (m.elements || {}).micro || {};
    const rk = m.risks || {};
    const pass = m.pass || {};
    const cell = (label, value, ok) =>
      '<div class="metric"><div class="k">' + label + '</div><div class="v ' + (ok === undefined ? '' : (ok ? 'pass' : 'fail')) + '">' + value + '</div></div>';
    // 8) 数字滚动：初值即终值（无 JS / 减少动效时数字依然正确），
    //    动效开启时由动效层自 0 递增，并配合 counter-bump 做一次数值跳变。
    const countCell = (label, value, ok) => {
      const num = Number(value);
      if (value === null || value === undefined || value === '' || Number.isNaN(num)) {
        return cell(label, esc(pct(value)), ok);
      }
      const isRatio = num <= 1;
      const target = isRatio ? num * 100 : num;
      const decimals = isRatio ? 1 : 0;
      const suffix = isRatio ? '%' : '';
      const text = target.toFixed(decimals) + suffix;
      return '<div class="metric"><div class="k">' + label + '</div><div class="v ' + (ok === undefined ? '' : (ok ? 'pass' : 'fail')) + '">' +
        '<span class="count-up" data-count="' + target.toFixed(decimals) + '" data-decimals="' + decimals + '" data-suffix="' + suffix + '">' + text + '</span>' +
        '</div></div>';
    };
    box.innerHTML = '<div class="metrics-grid">' +
      countCell('分类准确率', cls.accuracy, pass.classification) +
      countCell('要素 micro-F1', el.f1, pass.elements) +
      countCell('风险召回率', rk.recall, pass.risks) +
      countCell('风险精准率', rk.precision, pass.risks) +
      countCell('风险 F1', rk.f1) +
      cell('误报/漏报', (rk.fp || 0) + ' / ' + (rk.fn || 0)) +
      '</div><p class="hint">生成时间：' + esc(m.generated_at || '—') + ' · 模式：' + esc(m.mode || '—') + '</p>';
    motionInit();
  } catch (e) {
    box.innerHTML = '<p class="hint">' + esc(e.message) + (e.payload && e.payload.hint ? ' —— ' + esc(e.payload.hint) : '') + '</p>';
  }
}

/* --------------------------------------------------------------- 绑定 */
/* --------------------------------------------------------------------------
 * 启动遮罩撤除
 * --------------------------------------------------------------------------
 * 时序：页面 load 且至少展示 MIN_MS（避免"一闪而过"）→ 淡出 420ms → display:none。
 * 兜底：MAX_MS 硬上限，无论资源加载多慢都撤掉；另有 CSS 动画 3s 兜底。
 * reduce 模式下不淡出、立即撤除（不留动画）。
 * 淡出用**内联样式**，不进 CSS 的隐藏态静态校验（见 style.css 注释）。
 * -------------------------------------------------------------------------- */
(function initSplash() {
  const el = document.getElementById('splash');
  if (!el) return;
  const reduce = !!(window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches);
  const MIN_MS = reduce ? 600 : 1800;
  const MAX_MS = 4000;
  const started = Date.now();
  let dismissed = false;

  function dismiss() {
    if (dismissed) return;
    dismissed = true;
    el.style.pointerEvents = 'none';
    el.setAttribute('aria-hidden', 'true');
    if (reduce) { el.style.display = 'none'; return; }
    el.style.transition = 'opacity .7s ease';
    el.style.opacity = '0';
    setTimeout(() => { el.style.display = 'none'; }, 720);
  }

  function schedule() {
    const left = Math.max(0, MIN_MS - (Date.now() - started));
    setTimeout(dismiss, left);
  }

  if (document.readyState === 'complete') schedule();
  else window.addEventListener('load', schedule, { once: true });
  setTimeout(dismiss, MAX_MS);   // 硬兜底：不因任何资源卡住而永远遮挡
})();

document.addEventListener('DOMContentLoaded', () => {
  $$('.tab').forEach((tab) => tab.addEventListener('click', () => switchTab(tab.dataset.tab)));
  bindDropzone();
  $('#submit-btn').addEventListener('click', submitReview);
  $('#revise-btn').addEventListener('click', sendRevise);
  $('#revise-input').addEventListener('keydown', (e) => { if (e.key === 'Enter') sendRevise(); });
  $('#export-feedback-btn').addEventListener('click', exportFeedback);
  $('#learn-feedback-btn').addEventListener('click', learnFeedback);
  $('#refresh-history').addEventListener('click', loadHistory);
  $('#refresh-metrics').addEventListener('click', loadMetrics);
  $('#print-btn').addEventListener('click', () => {
    if (!state.review) { toast('请先完成一次审核', true); return; }
    window.open('/api/review/' + encodeURIComponent(state.review.review_id) + '/report?format=html', '_blank');
  });
  const tplInput = document.createElement('input');
  tplInput.type = 'file';
  tplInput.accept = '.json';
  tplInput.addEventListener('change', () => {
    if (tplInput.files && tplInput.files[0]) uploadTemplate(tplInput.files[0]);
    tplInput.value = '';
  });
  const tplBtn = document.createElement('button');
  tplBtn.className = 'ghost small';
  tplBtn.textContent = '上传模板 JSON';
  tplBtn.addEventListener('click', () => tplInput.click());
  $('#template-select').closest('.row').appendChild(tplBtn);

  // P1：结果区返回按钮；P6：回到顶部 + Esc 关闭
  $('#result-back-btn').addEventListener('click', () => { closeResult(); });
  $('#result-top-link').addEventListener('click', (e) => {
    if (e.preventDefault) e.preventDefault();
    if (typeof window.scrollTo === 'function') {
      window.scrollTo({ top: 0, behavior: prefersReduced() ? 'auto' : 'smooth' });
    }
  });
  document.addEventListener('keydown', (e) => {
    if (!e || e.key !== 'Escape') return;
    // 面板优先：设置面板打开时 Esc 只关面板，不动结果区
    if (isSettingsOpen()) { closeSettings(); return; }
    const tag = e.target && e.target.tagName ? String(e.target.tagName).toUpperCase() : '';
    if (tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT') {
      if (typeof e.target.blur === 'function') e.target.blur();  // 输入中按 Esc 先失焦，避免误关结果区
      return;
    }
    if (isResultVisible()) closeResult();
  });

  // 设置面板（契约 §11.4）
  $('#settings-btn').addEventListener('click', () => { openSettings(); });
  $('#settings-close').addEventListener('click', () => { closeSettings(); });
  $('#settings-save').addEventListener('click', () => { saveSettings(); });
  $('#settings-reset').addEventListener('click', () => { resetSettings(); });
  $('#settings-test').addEventListener('click', () => { testSettings(); });
  $('#set-api-key-clear').addEventListener('change', (e) => {
    if (e.target && e.target.checked) $('#set-api-key').value = '';
  });

  motionInit();
  bootstrap();
});

/* --------------------------------------------------------- 流程测试钩子
 * 与 window.__motion 并列（不合并）：供 test-dev 断言"查看 → 返回"闭环。
 * origin 以函数形式暴露（可调用），并附加 valueOf/toString，便于 `__ui.origin()`
 * 与 `__ui.origin == 'history'` 两种写法都能拿到当前来源。 */
(function () {
  function origin() { return state.reviewOrigin; }
  origin.valueOf = function () { return state.reviewOrigin; };
  origin.toString = function () { return state.reviewOrigin; };
  window.__ui = {
    closeResult: closeResult,
    isResultVisible: isResultVisible,
    origin: origin,
    setOrigin: function (value) {
      state.reviewOrigin = value === 'history' ? 'history' : 'upload';
      return state.reviewOrigin;
    },
  };
})();

/* ==========================================================================
 * 设置面板（契约 §11.4）
 * --------------------------------------------------------------------------
 * 设置项、接口与生效规则见 docs/接口契约.md §11；本层只负责表单与状态呈现，
 * 校验与生效完全由服务端（GET/PUT /api/settings）决定，字段级错误就地显示。
 * 测试钩子：window.__settings = { open, close, load, save, reset, test, isOpen }
 * ========================================================================== */
function isSettingsOpen() {
  const panel = $('#settings-panel');
  return !!panel && !panel.classList.contains('hidden');
}

function setSettingsStatus(text, kind) {
  const box = $('#settings-status');
  if (!box) return;
  box.textContent = text || '';
  box.className = 'hint' + (kind === 'ok' ? ' settings-status-ok' : kind === 'err' ? ' settings-status-err' : '');
}

function clearFieldErrors() {
  $$('.field-error').forEach((node) => { node.textContent = ''; });
}

function showFieldErrors(fields) {
  clearFieldErrors();
  Object.keys(fields || {}).forEach((key) => {
    const node = $('.field-error[data-error-for="' + key + '"]');
    if (node) node.textContent = fields[key];
  });
}

function renderReadonly(readonly) {
  const box = $('#settings-readonly');
  if (!box) return;
  const data = readonly || {};
  box.innerHTML = Object.keys(data).map((key) =>
    '<dt>' + esc(key) + '</dt><dd>' + esc(data[key]) + '</dd>').join('');
}

function fillSettingsForm(payload) {
  const settings = payload.settings || {};
  const setValue = (sel, value) => { const node = $(sel); if (node) node.value = value; };
  const setChecked = (sel, value) => { const node = $(sel); if (node) node.checked = !!value; };

  setValue('#set-mode', settings.mode || 'offline');
  setValue('#set-base-url', settings.base_url || '');
  setValue('#set-model', settings.model || '');
  setValue('#set-temperature', settings.temperature);
  setValue('#set-max-tokens', settings.max_tokens);
  setValue('#set-timeout', settings.agent_timeout);
  setValue('#set-timeout-retries', settings.timeout_retries);
  setValue('#set-redo-retries', settings.redo_max_retries);
  setChecked('#set-parallel', settings.parallel);
  setValue('#set-workers', settings.max_workers);
  setValue('#set-ocr', settings.enable_ocr || 'auto');
  setChecked('#set-compliance', settings.enable_compliance);

  // 提示词版本：选项来自注册表（payload.prompt_versions_available）
  const select = $('#set-prompt-version');
  if (select) {
    const versions = [];
    const available = payload.prompt_versions_available || {};
    Object.keys(available).forEach((agent) => {
      (available[agent] || []).forEach((v) => { if (versions.indexOf(v) < 0) versions.push(v); });
    });
    versions.sort();
    const current = settings.default_prompt_version || '';
    select.innerHTML = versions.map((v) =>
      '<option value="' + esc(v) + '"' + (v === current ? ' selected' : '') + '>' + esc(v) + '</option>').join('');
    if (current && versions.indexOf(current) < 0) {
      select.innerHTML += '<option value="' + esc(current) + '" selected>' + esc(current) + '（不在注册表）</option>';
    }
    if (current) select.value = current;  // 显式同步 value，避免仅靠 selected 属性
  }
  const availBox = $('#set-prompt-versions-available');
  if (availBox) {
    const available = payload.prompt_versions_available || {};
    const agents = Object.keys(available);
    availBox.textContent = agents.length
      ? ('各 Agent 可用版本：' + agents.map((a) => a.replace('Agent', '') + ' ' + (available[a] || []).join('/')).join('；'))
      : '提示词注册表不可用，无法列出各 Agent 版本。';
  }

  // API Key：只写不读（回显掩码与是否已设置）
  const keyInput = $('#set-api-key');
  if (keyInput) { keyInput.value = ''; keyInput.placeholder = '留空 = 保持不变'; }
  const clearBox = $('#set-api-key-clear');
  if (clearBox) clearBox.checked = false;
  const keyHint = $('#set-api-key-hint');
  if (keyHint) {
    keyHint.textContent = payload.api_key_set
      ? ('已保存 API Key：' + (payload.api_key_hint || '…') + '（留空保存则保持；勾选"清除"再保存则删除）')
      : '当前未设置 API Key（在线模式需要它；离线模式不需要）';
  }
  const modeHint = $('#set-mode-hint');
  if (modeHint) {
    modeHint.textContent = (settings.mode === 'llm')
      ? '在线模式：将调用外部模型服务，需要有效 API Key 与网络。'
      : '离线模式：使用内置规则引擎，不调用外部服务（有 Key 也强制离线）。';
  }
  renderReadonly(payload.readonly);
}

async function loadSettings() {
  try {
    const payload = await api('/api/settings');
    fillSettingsForm(payload);
    clearFieldErrors();
    setSettingsStatus('已加载当前设置', 'ok');
    return payload;
  } catch (e) {
    setSettingsStatus('加载设置失败：' + e.message, 'err');
    throw e;
  }
}

async function openSettings() {
  const panel = $('#settings-panel');
  if (!panel) return false;
  panel.classList.remove('hidden');
  if (panel.setAttribute) panel.setAttribute('aria-hidden', 'false');
  try {
    await loadSettings();
  } catch (e) { /* 状态位已提示 */ }
  motionInit();
  const first = $('#set-mode');
  if (first && typeof first.focus === 'function') first.focus();
  return true;
}

function closeSettings() {
  const panel = $('#settings-panel');
  if (!panel || panel.classList.contains('hidden')) return false;
  panel.classList.add('hidden');
  if (panel.setAttribute) panel.setAttribute('aria-hidden', 'true');
  return true;
}

function collectSettingsPatch() {
  const patch = {};
  const num = (sel) => { const node = $(sel); return node ? Number(node.value) : NaN; };
  const str = (sel) => { const node = $(sel); return node ? String(node.value) : ''; };
  const bool = (sel) => { const node = $(sel); return !!(node && node.checked); };

  patch.mode = str('#set-mode');
  patch.base_url = str('#set-base-url').trim();
  patch.model = str('#set-model').trim();
  patch.temperature = num('#set-temperature');
  patch.max_tokens = num('#set-max-tokens');
  patch.agent_timeout = num('#set-timeout');
  patch.timeout_retries = num('#set-timeout-retries');
  patch.redo_max_retries = num('#set-redo-retries');
  patch.parallel = bool('#set-parallel');
  patch.max_workers = num('#set-workers');
  patch.enable_ocr = str('#set-ocr');
  patch.enable_compliance = bool('#set-compliance');
  patch.default_prompt_version = str('#set-prompt-version');

  // API Key：留空 = 不传（保持不变）；勾选清除 = 传空串；填了值 = 传该值
  const clearBox = $('#set-api-key-clear');
  const typed = str('#set-api-key');
  if (clearBox && clearBox.checked) patch.api_key = '';
  else if (typed) patch.api_key = typed;
  return patch;
}

async function saveSettings() {
  setSettingsStatus('保存中…');
  clearFieldErrors();
  try {
    const payload = await jsonPost('/api/settings', collectSettingsPatch(), 'PUT');
    fillSettingsForm(payload);
    setSettingsStatus('已保存，下一次审核生效', 'ok');
    refreshBadges();
    return payload;
  } catch (e) {
    const fields = (e.payload && e.payload.fields) || null;
    if (fields) {
      showFieldErrors(fields);
      setSettingsStatus('保存失败：' + e.message + '（详见各字段下方提示）', 'err');
    } else {
      setSettingsStatus('保存失败：' + e.message, 'err');
    }
    throw e;
  }
}

async function resetSettings() {
  setSettingsStatus('恢复默认中…');
  clearFieldErrors();
  try {
    const payload = await jsonPost('/api/settings/reset', {});
    fillSettingsForm(payload);
    setSettingsStatus('已恢复默认设置', 'ok');
    refreshBadges();
    return payload;
  } catch (e) {
    setSettingsStatus('恢复默认失败：' + e.message, 'err');
    throw e;
  }
}

async function testSettings() {
  setSettingsStatus('测试连接中…');
  try {
    const result = await jsonPost('/api/settings/test-llm', {});
    if (result.ok) {
      setSettingsStatus(result.note
        ? ('连接测试通过：' + result.note + (result.latency_ms ? '（' + result.latency_ms + ' ms）' : ''))
        : ('连接测试通过（' + result.latency_ms + ' ms）'), 'ok');
    } else {
      setSettingsStatus('连接测试失败：' + (result.error || '未知错误'), 'err');
    }
    return result;
  } catch (e) {
    setSettingsStatus('连接测试失败：' + e.message, 'err');
    throw e;
  }
}

/** 保存/恢复默认后刷新顶栏徽标（模式可能已变）。 */
async function refreshBadges() {
  try {
    const health = await api('/api/health');
    const badge = $('#mode-badge');
    if (badge) {
      badge.textContent = '服务正常 · ' + (health.mode || '') + ' · v' + health.version;
      badge.className = 'badge badge-ok';
    }
  } catch (e) { /* 忽略 */ }
}

/* 设置面板测试钩子（与 __motion / __ui 并列，不合并） */
window.__settings = {
  open: openSettings,
  close: closeSettings,
  load: loadSettings,
  save: saveSettings,
  reset: resetSettings,
  test: testSettings,
  isOpen: isSettingsOpen,
};

/* ==========================================================================
 * 动效层（Web Motion Showcase 移植）
 * --------------------------------------------------------------------------
 * 来源与许可：改写自开源项目 **web-motion-showcase**（作者 holynova，ISC 许可，
 *   https://github.com/holynova/web-motion-showcase ，master 分支）。
 *   取用 9 条与"严肃法务工作台"气质相符的动效：fade-in-up / scroll-reveal /
 *   scroll-progress / scroll-shadow / hover-lift / button-ripple /
 *   sliding-indicator-tabs / count-up / blur-reveal。
 *   关键帧与实现已按本项目设计令牌改写（位移 20px→8px、时长 1.2s→0.5s、
 *   缓动统一 cubic-bezier(0.16,1,0.3,1)），**非逐字复制**；其余 51 条未采用。
 *
 * 约束：
 *   - 零依赖、无 CDN、无构建步骤；只操作 DOM 与 CSS 类，不触碰 /api/* 行为。
 *   - 只向 window 暴露约定的测试钩子 window.__motion = { init, prefersReduced, revealAll }。
 *   - 动态生成的按钮一律用事件委托（审核结果区是运行时渲染的）。
 *   - prefers-reduced-motion: reduce 时全部动画关闭，且内容立即可见
 *     （隐藏态只写在 CSS 的 no-preference 媒体查询内，JS 侧也不设置内联 opacity）。
 * ========================================================================== */
(function () {
  const REDUCED_QUERY = '(prefers-reduced-motion: reduce)';
  const COUNT_DURATION = 600;

  let scrollBound = false;
  let tabsBound = false;
  let rippleBound = false;
  let printBound = false;
  let observer = null;
  const counted = typeof WeakSet === 'function' ? new WeakSet() : null;

  /** 是否要求"减少动态效果"（每次实时读取，便于测试模拟切换）。 */
  function prefersReduced() {
    try {
      return typeof window !== 'undefined'
        && typeof window.matchMedia === 'function'
        && !!window.matchMedia(REDUCED_QUERY).matches;
    } catch (e) {
      return false;
    }
  }

  /* ---- 3) 滚动进度条（功能：报告很长，进度条提示阅读位置） ---- */
  function ensureProgressBar() {
    if (!document.body || typeof document.createElement !== 'function') return null;
    let bar = document.querySelector('.scroll-progress');
    if (!bar) {
      bar = document.createElement('div');
      bar.className = 'scroll-progress';
      bar.setAttribute('aria-hidden', 'true');
      const fill = document.createElement('div');
      fill.className = 'scroll-progress-fill';
      bar.appendChild(fill);
      document.body.appendChild(bar);
    }
    let fill = bar.querySelector('.scroll-progress-fill');
    if (!fill) {
      fill = document.createElement('div');
      fill.className = 'scroll-progress-fill';
      bar.appendChild(fill);
    }
    return fill;
  }

  function scrollMetrics() {
    const doc = document.documentElement || {};
    const scrollTop = Number(window.scrollY || window.pageYOffset || 0);
    const height = Number(doc.scrollHeight || 0);
    const view = Number(window.innerHeight || 0);
    const span = height - view;
    return { scrollTop: scrollTop, ratio: span > 0 ? Math.min(1, Math.max(0, scrollTop / span)) : 0 };
  }

  function bindScroll() {
    if (scrollBound || typeof window.addEventListener !== 'function') return;
    scrollBound = true;
    const fill = ensureProgressBar();
    const topbar = document.querySelector('.topbar');
    const onScroll = () => {
      const state = scrollMetrics();
      if (fill) fill.style.width = (state.ratio * 100).toFixed(2) + '%';
      // 4) 头部阴影渐变：离顶 >10px 渐显阴影，隔离滚动内容
      if (topbar) topbar.classList.toggle('is-scrolled', state.scrollTop > 10);
    };
    window.addEventListener('scroll', onScroll, { passive: true });
    window.addEventListener('resize', onScroll, { passive: true });
    onScroll();
  }

  /* ---- 7) 滑动指示器：按 offsetLeft/offsetWidth 把药丸滑到激活 Tab ---- */
  function ensureTabIndicator() {
    const bar = document.querySelector('.tabs');
    if (!bar || typeof document.createElement !== 'function') return;
    let pill = bar.querySelector('.tab-indicator');
    if (!pill) {
      pill = document.createElement('span');
      pill.className = 'tab-indicator';
      pill.setAttribute('aria-hidden', 'true');
      if (bar.firstChild && typeof bar.insertBefore === 'function') bar.insertBefore(pill, bar.firstChild);
      else bar.appendChild(pill);
    }
    if (typeof bar.classList.add === 'function') bar.classList.add('has-indicator');

    const place = () => {
      const active = bar.querySelector('.tab.active');
      if (!active || !pill.style) return;
      const width = Number(active.offsetWidth || 0);
      const left = Number(active.offsetLeft || 0);
      if (!width) return;
      pill.style.width = width + 'px';
      pill.style.transform = 'translateX(' + left + 'px)';
    };
    place();

    if (!tabsBound && typeof bar.addEventListener === 'function') {
      tabsBound = true;
      // 事件委托：切换 Tab 后等类名更新完再测量位置
      bar.addEventListener('click', () => {
        if (typeof requestAnimationFrame === 'function') requestAnimationFrame(place);
        else setTimeout(place, 0);
      });
      if (typeof window.addEventListener === 'function') window.addEventListener('resize', place, { passive: true });
    }
  }

  /* ---- 6) 按钮点击波纹（事件委托，覆盖运行时生成的按钮） ---- */
  function bindRipple() {
    if (rippleBound || typeof document.addEventListener !== 'function') return;
    rippleBound = true;
    document.addEventListener('click', (event) => {
      if (prefersReduced()) return;                       // 减少动效时不产生波纹元素
      const node = event && event.target;
      if (!node || typeof node.closest !== 'function') return;
      const target = node.closest('button, .link-btn');
      if (!target || target.disabled) return;
      if (target.classList && target.classList.contains('tab')) return;  // Tab 已有滑动指示器
      if (typeof document.createElement !== 'function' || typeof target.appendChild !== 'function') return;
      const rect = typeof target.getBoundingClientRect === 'function'
        ? target.getBoundingClientRect()
        : { width: 0, height: 0, left: 0, top: 0 };
      if (!rect.width && !rect.height) return;

      const ripple = document.createElement('div');
      ripple.className = 'ripple';
      // 复用源项目的 ripple-once 关键帧（scale 0→3.5）：基准直径取按钮长边 /3.5，
      // 使扩散终点刚好覆盖按钮，避免大按钮上波纹过小。
      const size = Math.max(8, Math.max(rect.width, rect.height) / 3.5);
      const x = Number(event.clientX || 0) - Number(rect.left || 0);
      const y = Number(event.clientY || 0) - Number(rect.top || 0);
      if (ripple.style) {
        ripple.style.width = size + 'px';
        ripple.style.height = size + 'px';
        ripple.style.left = (x > 0 ? x : rect.width / 2) + 'px';
        ripple.style.top = (y > 0 ? y : rect.height / 2) + 'px';
      }
      target.appendChild(ripple);
      setTimeout(() => {
        if (ripple.parentNode && typeof ripple.parentNode.removeChild === 'function') {
          ripple.parentNode.removeChild(ripple);
        }
      }, 640);
    });
  }

  /** 5) 悬停上浮：给主区卡片打标记（记录项在渲染模板里已带 .hover-lift）。 */
  function markHoverLift() {
    Array.from(document.querySelectorAll('main .card')).forEach((node) => {
      if (node.classList) node.classList.add('hover-lift');
    });
  }

  /* ---- 2) 滚动显现：IntersectionObserver 给 .reveal 加 .is-revealed ---- */
  function onIntersect(entries) {
    entries.forEach((entry) => {
      if (entry.isIntersecting && entry.target && entry.target.classList) {
        entry.target.classList.add('is-revealed');
        if (observer && typeof observer.unobserve === 'function') observer.unobserve(entry.target);
      }
    });
  }

  function observeReveals() {
    const nodes = Array.from(document.querySelectorAll('.reveal:not(.is-revealed)'));
    if (!nodes.length) return 0;
    // 减少动效或不支持 IntersectionObserver → 直接可见，绝不留在隐藏态
    if (prefersReduced() || typeof IntersectionObserver !== 'function') {
      nodes.forEach((node) => node.classList && node.classList.add('is-revealed'));
      return nodes.length;
    }
    if (!observer) observer = new IntersectionObserver(onIntersect, { threshold: 0.12, rootMargin: '0px 0px -40px 0px' });
    nodes.forEach((node) => observer.observe(node));
    return nodes.length;
  }

  /* ---- 8) 数字滚动：0 → data-count，结束做一次 counter-bump ---- */
  function finishCounter(node) {
    const target = parseFloat(node.getAttribute('data-count'));
    if (!isFinite(target)) return;
    const decimals = parseInt(node.getAttribute('data-decimals') || '0', 10) || 0;
    node.textContent = target.toFixed(decimals) + (node.getAttribute('data-suffix') || '');
  }

  function animateCounters() {
    const nodes = Array.from(document.querySelectorAll('.count-up'));
    nodes.forEach((node) => {
      if (counted && counted.has(node)) return;
      if (counted) counted.add(node);
      const target = parseFloat(node.getAttribute('data-count'));
      if (!isFinite(target)) return;
      const decimals = parseInt(node.getAttribute('data-decimals') || '0', 10) || 0;
      const suffix = node.getAttribute('data-suffix') || '';
      // 减少动效 / 无 rAF：直接落到终值（初值已是终值，此处仅确保一致）
      if (prefersReduced() || typeof requestAnimationFrame !== 'function') {
        node.textContent = target.toFixed(decimals) + suffix;
        return;
      }
      const start = typeof performance !== 'undefined' && performance.now ? performance.now() : Date.now();
      const step = (now) => {
        const elapsed = (now || Date.now()) - start;
        const progress = Math.min(elapsed / COUNT_DURATION, 1);
        const eased = 1 - Math.pow(1 - progress, 3);   // ease-out cubic（与源项目一致）
        node.textContent = (target * eased).toFixed(decimals) + suffix;
        if (progress < 1) {
          requestAnimationFrame(step);
        } else {
          node.textContent = target.toFixed(decimals) + suffix;
          if (node.classList) {
            node.classList.add('is-bumping');
            setTimeout(() => node.classList.remove('is-bumping'), 470);
          }
        }
      };
      requestAnimationFrame(step);
    });
    return nodes.length;
  }

  /** 让所有待显现内容立即显现（测试钩子；也用于打印/降级场景）。 */
  function revealAll() {
    const nodes = Array.from(document.querySelectorAll('.reveal'));
    nodes.forEach((node) => node.classList && node.classList.add('is-revealed'));
    if (observer && typeof observer.disconnect === 'function') observer.disconnect();
    Array.from(document.querySelectorAll('.count-up')).forEach(finishCounter);
    return nodes.length;
  }

  /** 幂等初始化：可反复调用（每次渲染后调用即可接管新节点）。 */
  function init() {
    ensureProgressBar();
    bindScroll();
    ensureTabIndicator();
    bindRipple();
    markHoverLift();
    bindPrint();
    observeReveals();
    animateCounters();
    return true;
  }

  /** 打印前让全部内容立即显现（CSS @media print 之外的浏览器兜底）。 */
  function bindPrint() {
    if (printBound || typeof window.addEventListener !== 'function') return;
    printBound = true;
    window.addEventListener('beforeprint', revealAll);
  }

  window.__motion = { init: init, prefersReduced: prefersReduced, revealAll: revealAll };
})();
