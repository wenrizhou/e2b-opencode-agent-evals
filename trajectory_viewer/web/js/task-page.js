import {apiURL, fetchJSON} from './api.js';
import {renderFileViewer} from './file-viewer.js';
import {byId, esc, setQueryState, showToast} from './ui.js';

const params = new URLSearchParams(location.search);
const state = {
  tasks: [],
  search: '',
  selectedId: params.get('id') || '',
  detail: null,
  turn: Number(params.get('turn')) || 0,
  filePath: params.get('file') || '',
  requestSeq: 0,
};

function setStatus(message, error = false) {
  const status = byId('page-status');
  status.hidden = false;
  status.className = `page-status${error ? ' error' : ''}`;
  status.textContent = message;
  byId('task-root').hidden = true;
}

function renderTaskList() {
  const query = state.search.trim().toLowerCase();
  const visible = state.tasks.filter(item => (
    !query || `${item.task_id} ${item.first_user_message}`.toLowerCase().includes(query)
  ));
  byId('sidebar-meta').textContent = `${state.tasks.length} 道题目`;
  byId('task-list').innerHTML = visible.length
    ? visible.map(item => `
      <button class="task-item ${item.id === state.selectedId ? 'active' : ''}" data-task-entry="${esc(item.id)}">
        <div class="task-title">${esc(item.task_id)}</div>
        <div class="task-meta"><span>${esc(item.first_user_message).slice(0, 22)}</span><span>${item.input_file_count} 个文件</span></div>
      </button>
    `).join('')
    : '<div class="empty-panel">没有匹配题目</div>';
}

function currentTurn() {
  return state.detail?.turns.find(turn => Number(turn.idx) === state.turn) || null;
}

function syncDetailSelection(reset = false) {
  if (!state.detail) return;
  if (reset || !currentTurn()) state.turn = Number(state.detail.turns[0]?.idx) || 1;
  const files = state.detail.workspace_files || [];
  if (reset || !files.some(file => file.path === state.filePath)) {
    state.filePath = files[0]?.path || '';
  }
}

function fileSection(files, attachments) {
  if (!files.length) {
    return '<section class="section-block"><div class="section-head"><h2 class="section-title">初始工作区文件</h2></div><div class="panel empty-panel">该题目没有输入文件</div></section>';
  }
  const attached = new Set(attachments);
  return `<section class="section-block">
    <div class="section-head"><h2 class="section-title">初始工作区文件</h2><div class="section-note">${files.length} 个只读文件</div></div>
    <div class="input-layout">
      <nav class="file-nav">
        <div class="file-nav-title">输入文件</div>
        ${files.map(file => `<button class="file-item ${file.path === state.filePath ? 'active' : ''}" data-task-file="${esc(file.path)}"><span class="file-path">${esc(file.path)}</span>${attached.has(file.path) ? '<span class="task-file-badge">本轮附件</span>' : ''}</button>`).join('')}
      </nav>
      <div class="file-detail" id="task-file-detail"></div>
    </div>
  </section>`;
}

function renderDetail() {
  const detail = state.detail;
  const turn = currentTurn();
  if (!detail || !turn) return;
  const root = byId('task-root');
  byId('page-status').hidden = true;
  root.hidden = false;
  const attachments = Array.isArray(turn.attachments) ? turn.attachments : [];
  const expected = Array.isArray(detail.expected_artifacts) ? detail.expected_artifacts : [];
  root.innerHTML = `
    <header class="comparison-head">
      <div><div class="eyebrow">未运行题目</div><h1>题目详情</h1><div class="task-id">${esc(detail.task_id)}</div></div>
      <span class="task-definition-status">仅任务定义</span>
    </header>
    ${detail.turns.length > 1 ? `<div class="turn-row"><span class="turn-label">轮次</span>${detail.turns.map(item => `<button class="turn-button ${Number(item.idx) === state.turn ? 'active' : ''}" data-task-turn="${Number(item.idx)}">第 ${Number(item.idx)} 轮</button>`).join('')}</div>` : ''}
    <section class="query-card"><div class="eyebrow">User Query</div><div class="query-text">${esc(turn.user_message || '')}</div></section>
    <section class="task-definition-note"><strong>该题目尚未运行</strong><span>当前只有任务定义，因此没有模型回复、工具调用、文件修改或工作区快照。</span></section>
    <section class="section-block">
      <div class="section-head"><h2 class="section-title">本轮附件</h2></div>
      <div class="task-chip-list">${attachments.length ? attachments.map(path => `<span class="task-data-chip">${esc(path)}</span>`).join('') : '<span class="muted">本轮没有附件</span>'}</div>
    </section>
    ${fileSection(detail.workspace_files || [], attachments)}
    <section class="section-block">
      <div class="section-head"><h2 class="section-title">预期产物</h2></div>
      <div class="task-chip-list">${expected.length ? expected.map(path => `<span class="task-data-chip expected">${esc(path)}</span>`).join('') : '<span class="muted">未声明预期产物</span>'}</div>
    </section>
  `;
  setQueryState({id: state.selectedId, turn: state.turn, file: state.filePath});
  renderTaskList();
  if (state.filePath) {
    renderFileViewer(byId('task-file-detail'), {
      taskEntryId: state.selectedId,
      path: state.filePath,
    });
  }
}

async function selectTask(entryId, reset = false) {
  const seq = ++state.requestSeq;
  state.selectedId = entryId;
  renderTaskList();
  setStatus('正在读取题目…');
  try {
    const detail = await fetchJSON(apiURL('/api/task', {id: entryId}));
    if (seq !== state.requestSeq) return;
    state.detail = detail;
    syncDetailSelection(reset);
    renderDetail();
  } catch (error) {
    setStatus(`题目加载失败：${error.message}`, true);
  }
}

async function loadTasks() {
  try {
    const payload = await fetchJSON('/api/tasks');
    state.tasks = payload.items || [];
    renderTaskList();
    if (!state.tasks.length) return setStatus('没有加载 sandbox_task.v1 题目。');
    const selected = state.tasks.find(item => item.id === state.selectedId) || state.tasks[0];
    await selectTask(selected.id, selected.id !== state.selectedId);
  } catch (error) {
    setStatus(`题目列表加载失败：${error.message}`, true);
  }
}

byId('task-search').addEventListener('input', event => {
  state.search = event.target.value;
  renderTaskList();
});

byId('reload-button').addEventListener('click', async () => {
  try {
    await fetchJSON('/api/reload', {method: 'POST'});
    showToast('已重新读取磁盘数据');
    await loadTasks();
  } catch (error) {
    showToast(`刷新失败：${error.message}`);
  }
});

byId('task-list').addEventListener('click', event => {
  const item = event.target.closest('[data-task-entry]');
  if (item) selectTask(item.dataset.taskEntry, true);
});

byId('task-root').addEventListener('click', event => {
  const turn = event.target.closest('[data-task-turn]');
  if (turn) {
    state.turn = Number(turn.dataset.taskTurn);
    renderDetail();
    return;
  }
  const file = event.target.closest('[data-task-file]');
  if (file) {
    state.filePath = file.dataset.taskFile;
    renderDetail();
  }
});

loadTasks();
