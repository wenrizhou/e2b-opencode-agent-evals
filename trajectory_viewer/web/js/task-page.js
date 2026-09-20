import {apiURL, fetchJSON} from './api.js';
import {renderSideBySideDiff} from './diff-viewer.js';
import {renderFileViewer} from './file-viewer.js';
import {renderMarkdown} from './markdown-renderer.js';
import {byId, esc, formatBytes, setQueryState, showToast, statusLabel} from './ui.js';

const params = new URLSearchParams(location.search);
const state = {
  items: [],
  search: '',
  kind: params.get('kind') || '',
  selectedId: params.get('id') || '',
  detail: null,
  turn: Number(params.get('turn') || 0),
  filePath: params.get('file') || '',
  changePath: params.get('change') || '',
  requestSeq: 0,
};

function currentItem() {
  return state.items.find(item => item.kind === state.kind && item.id === state.selectedId);
}

function currentTurn() {
  const detail = state.detail;
  if (!detail?.turns) return null;
  return detail.turns.find(turn => Number(turn.idx) === state.turn) || null;
}

function isTrajectory() {
  return state.detail?.kind === 'trajectory';
}

function setStatus(message, error = false) {
  const status = byId('page-status');
  status.hidden = false;
  status.className = `page-status${error ? ' error' : ''}`;
  status.textContent = message;
  byId('task-root').hidden = true;
}

function kindLabel(item) {
  return item.kind === 'trajectory' ? '完整轨迹' : '仅题目';
}

function renderItemList() {
  const query = state.search.trim().toLowerCase();
  const visible = state.items.filter(item => (
    !query || `${item.task_id} ${item.title || ''} ${item.first_user_message} ${item.model_id || ''}`.toLowerCase().includes(query)
  ));
  const mixed = new Set(state.items.map(item => item.kind)).size > 1;
  const taskCount = state.items.filter(item => item.kind === 'task').length;
  const trajCount = state.items.filter(item => item.kind === 'trajectory').length;
  byId('sidebar-meta').textContent = trajCount
    ? `${trajCount} 条完整轨迹`
    : `${taskCount} 道题目`;
  byId('task-list').innerHTML = visible.length
    ? visible.map(item => `
      <button class="task-item ${item.kind === state.kind && item.id === state.selectedId ? 'active' : ''}" data-browse-kind="${esc(item.kind)}" data-browse-id="${esc(item.id)}">
        <div class="task-title-row"><div class="task-title">${esc(item.task_id)}</div>${mixed ? `<span class="kind-badge ${esc(item.kind)}">${kindLabel(item)}</span>` : ''}</div>
        <div class="task-meta"><span>${esc((item.first_user_message || '').slice(0, 22))}</span><span>${item.kind === 'trajectory' ? esc(item.model_id || 'unknown') : `${item.input_file_count || 0} 个文件`}</span></div>
      </button>
    `).join('')
    : '<div class="empty-panel">没有匹配条目</div>';
}

function syncDetailSelection(reset = false) {
  if (!state.detail) return;
  const turn = currentTurn();
  if (reset || !turn) state.turn = Number(state.detail.turns?.[0]?.idx) || 1;
  const active = currentTurn();
  if (isTrajectory()) {
    const inputs = active?.input_files || [];
    const changes = active?.changes || [];
    if (reset || !inputs.some(file => file.path === state.filePath)) {
      state.filePath = inputs[0]?.path || '';
    }
    if (reset || !changes.some(file => file.path === state.changePath)) {
      state.changePath = changes[0]?.path || '';
    }
    return;
  }
  const files = state.detail.workspace_files || [];
  if (reset || !files.some(file => file.path === state.filePath)) {
    state.filePath = files[0]?.path || '';
  }
}

function persistQuery() {
  setQueryState({
    kind: state.kind,
    id: state.selectedId,
    turn: state.turn,
    file: state.filePath,
    change: isTrajectory() ? state.changePath : null,
  });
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

function rubricSection(detail, turn) {
  const rubricTurns = Array.isArray(detail.rubrics?.turns) ? detail.rubrics.turns : null;
  if (!rubricTurns) {
    return '<section class="section-block"><div class="section-head"><h2 class="section-title">本轮 Rubric</h2></div><div class="panel rubric-unavailable"><strong>该题目未包含 Rubric</strong><div>仍可正常查看问题、附件和预期产物。</div></div></section>';
  }
  const rubricTurn = rubricTurns.find(item => Number(item?.turn_index) === Number(turn.idx));
  const checkpoints = Array.isArray(rubricTurn?.checkpoints)
    ? rubricTurn.checkpoints.filter(item => item && typeof item === 'object')
    : [];
  if (!checkpoints.length) {
    return '<section class="section-block"><div class="section-head"><h2 class="section-title">本轮 Rubric</h2></div><div class="panel rubric-unavailable"><strong>本轮没有 Rubric 检查项</strong><div>该轮可能是空白轮次，或尚未配置检查项。</div></div></section>';
  }
  return `<section class="section-block rubric-block">
    <div class="section-head"><h2 class="section-title">本轮 Rubric</h2><div class="section-note">${checkpoints.length} 个检查项</div></div>
    <div class="panel task-rubric-list">
      ${checkpoints.map(checkpoint => {
        const flags = Array.isArray(checkpoint.review_flags)
          ? checkpoint.review_flags.filter(flag => typeof flag === 'string' && flag)
          : [];
        return `<article class="rubric-checkpoint">
          <div class="checkpoint-heading">
            <span class="dimension-badge">${esc(checkpoint.dimension || 'general')}</span>
            ${flags.map(flag => `<span class="review-flag-badge">${esc(flag)}</span>`).join('')}
          </div>
          <div class="checkpoint-question">${esc(checkpoint.question || '未提供检查问题')}</div>
          <dl class="task-rubric-criteria">
            <dt>Yes</dt><dd>${esc(checkpoint.yes_when || '未提供')}</dd>
            <dt>No</dt><dd>${esc(checkpoint.no_when || '未提供')}</dd>
            <dt>Unknown</dt><dd>${esc(checkpoint.unknown_when || '未提供')}</dd>
          </dl>
        </article>`;
      }).join('')}
    </div>
  </section>`;
}

function inputSection(turn) {
  const files = turn.input_files || [];
  if (!files.length) {
    return '<section class="section-block"><div class="section-head"><h2 class="section-title">本轮输入文件</h2></div><div class="panel empty-panel">本轮没有输入附件</div></section>';
  }
  return `<section class="section-block"><div class="section-head"><h2 class="section-title">本轮输入文件</h2><div class="section-note">${files.length} 个文件</div></div><div class="input-layout"><nav class="file-nav"><div class="file-nav-title">输入文件</div>${files.map(file => `<button class="file-item ${file.path === state.filePath ? 'active' : ''}" data-input-path="${esc(file.path)}"><span class="file-path">${esc(file.path)}</span><span class="muted small">${formatBytes(file.bytes)}</span></button>`).join('')}</nav><div class="file-detail" id="input-file-detail"></div></div></section>`;
}

function jsonText(value) {
  if (value === null || value === undefined || value === '') return '未记录';
  return typeof value === 'string' ? value : JSON.stringify(value, null, 2);
}

function toolsSection(evidence) {
  const tools = evidence?.tools || [];
  if (!tools.length) {
    return `<section class="section-block"><div class="section-head"><h2 class="section-title">工具调用</h2></div><div class="panel empty-panel">${evidence?.tools_recorded ? '本轮没有工具调用' : '轨迹未记录工具调用信息'}</div></section>`;
  }
  return `<section class="section-block"><div class="section-head"><h2 class="section-title">工具调用</h2><div class="section-note">${tools.length} 次</div></div>${tools.map((tool, index) => `<details class="evidence-tool"><summary><span class="tool-name">${esc(tool.tool)}</span><span class="tool-status status-${esc(tool.status || 'unknown')}">${esc(tool.status || 'unknown')}</span><span class="tool-title">${esc(tool.title || '')}</span></summary><div class="tool-detail-grid"><div><div class="evidence-label">输入</div><pre>${esc(jsonText(tool.input))}</pre></div><div><div class="evidence-label">输出</div><pre>${esc(jsonText(tool.output))}</pre></div></div>${tool.error ? `<div class="tool-error"><strong>错误：</strong>${esc(jsonText(tool.error))}</div>` : ''}</details>`).join('')}</section>`;
}

function fileResults(turn, run) {
  const changes = turn.changes || [];
  if (!changes.length) {
    return `<section class="section-block"><div class="section-head"><h2 class="section-title">文件结果</h2></div><section class="panel"><div class="panel-head"><span class="panel-title">本轮文件变更</span><span class="muted small">${esc(run.model_id || '')}</span></div><div class="empty-panel">${turn.evidence?.changes_recorded ? '本轮没有文件变更' : '轨迹未记录本轮文件变化'}</div><div class="snapshot-note">${turn.evidence?.snapshot_recorded ? '已记录本轮工作区快照。' : '未记录本轮工作区快照；无法补推缺失的文件内容。'}</div></section></section>`;
  }
  return `<section class="section-block"><div class="section-head"><h2 class="section-title">文件结果</h2></div><div class="changes-grid single"><section class="panel"><div class="panel-head"><span class="panel-title">本轮文件变更</span><span class="muted small">${esc(run.model_id || '')}</span></div><div class="change-chips">${changes.map(item => `<button class="change-chip ${item.path === state.changePath ? 'active' : ''}" data-change-path="${esc(item.path)}">${statusLabel(item.status)} · ${esc(item.path)}</button>`).join('')}</div><div id="browse-change-diff"></div><div class="snapshot-note">${turn.evidence?.snapshot_recorded ? '已记录本轮工作区快照，可预览对应文件版本。' : '未记录本轮工作区快照；无法补推缺失的文件内容。'}</div></section></div></section>`;
}

function renderTaskDefinition() {
  const detail = state.detail;
  const turn = currentTurn();
  if (!detail || !turn) return;
  const attachments = Array.isArray(turn.attachments) ? turn.attachments : [];
  const expected = Array.isArray(detail.expected_artifacts) ? detail.expected_artifacts : [];
  const root = byId('task-root');
  byId('page-status').hidden = true;
  root.hidden = false;
  root.innerHTML = `
    <header class="comparison-head">
      <div><div class="eyebrow">未运行题目</div><h1>题目详情</h1><div class="task-id">${esc(detail.task_id)}</div></div>
      <span class="task-definition-status">仅任务定义</span>
    </header>
    ${detail.turns.length > 1 ? `<div class="turn-row"><span class="turn-label">轮次</span>${detail.turns.map(item => `<button class="turn-button ${Number(item.idx) === state.turn ? 'active' : ''}" data-task-turn="${Number(item.idx)}">第 ${Number(item.idx)} 轮</button>`).join('')}</div>` : ''}
    <section class="query-card"><div class="eyebrow">User Query</div><div class="query-text">${esc(turn.user_message || '')}</div></section>
    <section class="task-definition-note"><strong>该题目尚未运行</strong><span>当前只有任务定义，因此没有模型回复、工具调用、文件修改或工作区快照。</span></section>
    ${rubricSection(detail, turn)}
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
  persistQuery();
  renderItemList();
  if (state.filePath) {
    renderFileViewer(byId('task-file-detail'), {
      taskEntryId: state.selectedId,
      path: state.filePath,
    });
  }
}

function renderTrajectory() {
  const detail = state.detail;
  const turn = currentTurn();
  const run = detail?.run;
  if (!detail || !turn || !run) return;
  const expected = Array.isArray(detail.expected_artifacts) ? detail.expected_artifacts : [];
  const root = byId('task-root');
  byId('page-status').hidden = true;
  root.hidden = false;
  root.innerHTML = `
    <header class="comparison-head">
      <div><div class="eyebrow">完整轨迹</div><h1>轨迹详情</h1><div class="task-id">${esc(detail.task_id)}</div></div>
      <span class="align-state">${esc(run.status || 'unknown')}</span>
    </header>
    <div class="run-grid single"><section class="run-card"><div class="run-top"><div class="run-name">本次运行</div></div><div class="run-model">${esc(run.model_id || 'unknown')}</div><div class="run-meta"><span>${esc(run.source_name || '')}</span><span>${run.turn_count || detail.turns.length} 轮</span><span>${run.snapshot_turn_count || 0} 个变化快照</span><span>${run.input_file_count || 0} 个输入文件</span></div></section></div>
    ${detail.turns.length > 1 ? `<div class="turn-row"><span class="turn-label">轮次</span>${detail.turns.map(item => `<button class="turn-button ${Number(item.idx) === state.turn ? 'active' : ''}" data-task-turn="${Number(item.idx)}">第 ${Number(item.idx)} 轮</button>`).join('')}</div>` : ''}
    <section class="query-card"><div class="eyebrow">User Query</div><div class="query-text">${esc(turn.user_query || turn.user_message || '')}</div></section>
    <div class="assistant-grid single"><section class="assistant-card"><div class="eyebrow">Assistant</div><div class="assistant-text" id="browse-assistant-text"></div></section></div>
    ${inputSection(turn)}
    ${fileResults(turn, run)}
    ${toolsSection(turn.evidence)}
    ${expected.length ? `<section class="section-block"><div class="section-head"><h2 class="section-title">预期产物</h2></div><div class="task-chip-list">${expected.map(path => `<span class="task-data-chip expected">${esc(path)}</span>`).join('')}</div></section>` : ''}
  `;
  renderMarkdown(byId('browse-assistant-text'), turn.assistant || '本轮没有采集到 Assistant 最终回复');
  persistQuery();
  renderItemList();
  if (state.filePath) {
    renderFileViewer(byId('input-file-detail'), {
      run: run.id,
      turn: state.turn,
      path: state.filePath,
      version: 'input',
    });
  }
  if (state.changePath) {
    renderSideBySideDiff(byId('browse-change-diff'), {
      mode: 'intra',
      run: run.id,
      turn: state.turn,
      path: state.changePath,
    });
  }
}

function renderDetail() {
  if (!state.detail) return;
  if (isTrajectory()) renderTrajectory();
  else renderTaskDefinition();
}

async function selectItem(kind, entryId, reset = false) {
  const seq = ++state.requestSeq;
  state.kind = kind;
  state.selectedId = entryId;
  renderItemList();
  setStatus(kind === 'trajectory' ? '正在读取轨迹…' : '正在读取题目…');
  try {
    const detail = await fetchJSON(apiURL('/api/browse/detail', {kind, id: entryId}));
    if (seq !== state.requestSeq) return;
    state.detail = detail;
    syncDetailSelection(reset);
    renderDetail();
  } catch (error) {
    setStatus(`加载失败：${error.message}`, true);
  }
}

async function loadItems() {
  try {
    const payload = await fetchJSON('/api/browse');
    state.items = payload.items || [];
    renderItemList();
    if (!state.items.length) {
      return setStatus('没有加载题目或轨迹。请通过 --tasks 传入题目，或通过 --data 传入轨迹。');
    }
    const selected = state.items.find(item => item.kind === state.kind && item.id === state.selectedId)
      || state.items[0];
    await selectItem(selected.kind, selected.id, selected.id !== state.selectedId || selected.kind !== state.kind);
  } catch (error) {
    setStatus(`列表加载失败：${error.message}`, true);
  }
}

byId('task-search').addEventListener('input', event => {
  state.search = event.target.value;
  renderItemList();
});

byId('reload-button').addEventListener('click', async () => {
  try {
    await fetchJSON('/api/reload', {method: 'POST'});
    showToast('已重新读取磁盘数据');
    await loadItems();
  } catch (error) {
    showToast(`刷新失败：${error.message}`);
  }
});

byId('task-list').addEventListener('click', event => {
  const item = event.target.closest('[data-browse-id]');
  if (item) selectItem(item.dataset.browseKind, item.dataset.browseId, true);
});

byId('task-root').addEventListener('click', event => {
  const turn = event.target.closest('[data-task-turn]');
  if (turn) {
    state.turn = Number(turn.dataset.taskTurn);
    state.filePath = '';
    state.changePath = '';
    syncDetailSelection(false);
    renderDetail();
    return;
  }
  const input = event.target.closest('[data-input-path]');
  if (input) {
    state.filePath = input.dataset.inputPath;
    renderDetail();
    return;
  }
  const change = event.target.closest('[data-change-path]');
  if (change) {
    state.changePath = change.dataset.changePath;
    renderDetail();
    return;
  }
  const file = event.target.closest('[data-task-file]');
  if (file) {
    state.filePath = file.dataset.taskFile;
    renderDetail();
  }
});

loadItems();
