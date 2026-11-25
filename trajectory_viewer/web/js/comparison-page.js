import {apiURL, fetchJSON} from './api.js';
import {
  createAnnotationDraft,
  hasAnyReviewValue,
  markConfirmed,
  reviewProgress,
  setCheckpointChoice,
  setOverallVerdict,
  setTurnVerdict,
  toSubmission,
} from './annotation-state.js';
import {renderFileViewer} from './file-viewer.js';
import {renderSideBySideDiff} from './diff-viewer.js';
import {renderMarkdown} from './markdown-renderer.js';
import {handleEvidenceFileClick, renderRubricReview} from './rubric-review.js';
import {byId, esc, formatBytes, setQueryState, showToast, statusLabel} from './ui.js';

const params = new URLSearchParams(location.search);
const state = {
  tasks: [],
  search: '',
  taskId: params.get('task') || '',
  left: params.get('left') || '',
  right: params.get('right') || '',
  comparison: null,
  turn: Number(params.get('turn')) || 0,
  inputPath: '',
  leftChange: '',
  rightChange: '',
  reviewDrafts: new Map(),
  reviewDraft: null,
  submittingReview: false,
  requestSeq: 0,
};

function currentTask() {
  return state.tasks.find(item => item.task_id === state.taskId);
}

function currentTurn() {
  return state.comparison?.turns.find(item => item.idx === state.turn) || null;
}

function runLabel(run) {
  return `${run.model_id || 'unknown'} · ${run.source_name || run.id}`;
}

function resetTurnState() {
  state.turn = 0;
  state.inputPath = '';
  state.leftChange = '';
  state.rightChange = '';
}

function setStatus(message, error = false) {
  const status = byId('page-status');
  const root = byId('comparison-root');
  status.hidden = false;
  status.className = `page-status${error ? ' error' : ''}`;
  status.textContent = message;
  root.hidden = true;
}

function renderTaskList() {
  const query = state.search.trim().toLowerCase();
  const visible = state.tasks.filter(item => (
    !query || `${item.title} ${item.task_id} ${item.first_user_message}`.toLowerCase().includes(query)
  ));
  byId('sidebar-meta').textContent = `${state.tasks.length} 个任务 · ${state.tasks.filter(item => item.runs.length >= 2).length} 个可对比`;
  byId('task-list').innerHTML = visible.length ? visible.map(item => {
    const taskDrafts = [...state.reviewDrafts.values()].filter(draft => draft?.task_id === item.task_id);
    const dirty = taskDrafts.some(draft => draft.dirty);
    const inProgress = taskDrafts.some(draft => !draft.confirmed_revision && hasAnyReviewValue(draft));
    const confirmed = Number(item.annotation?.confirmed_pairs) > 0 || taskDrafts.some(draft => draft.confirmed_revision && !draft.dirty);
    const reviewClass = dirty ? 'review-editing' : (confirmed ? 'review-confirmed' : (inProgress ? 'review-progress' : ''));
    const reviewLabel = dirty ? '待确认' : (confirmed ? '已完成' : (inProgress ? '标注中' : ''));
    return `
    <button class="task-item ${item.task_id === state.taskId ? 'active' : ''} ${item.runs.length < 2 ? 'disabled' : ''} ${reviewClass}" data-task-id="${esc(item.task_id)}" ${item.runs.length < 2 ? 'disabled' : ''}>
      <div class="task-title-row"><div class="task-title">${esc(item.title)}</div>${reviewLabel ? `<span class="task-review-label">${reviewLabel}</span>` : ''}</div><div class="task-meta"><span>${esc(item.runs[0]?.first_user_message || item.first_user_message || '').slice(0, 18)}</span><span>${item.runs.length} 个运行</span></div>
    </button>`;
  }).join('') : '<div class="empty-panel">没有匹配任务</div>';
}

function chooseTask(taskId) {
  const task = state.tasks.find(item => item.task_id === taskId && item.runs.length >= 2);
  if (!task) return;
  state.taskId = task.task_id;
  const runIds = task.runs.map(run => run.id);
  if (!runIds.includes(state.left)) state.left = runIds[0];
  if (!runIds.includes(state.right) || state.right === state.left) {
    state.right = runIds.find(id => id !== state.left) || '';
  }
  resetTurnState();
  renderTaskList();
  loadComparison();
}

async function loadTasks() {
  try {
    const payload = await fetchJSON('/api/comparison-tasks');
    state.tasks = payload.items || [];
    let task = state.tasks.find(item => item.task_id === state.taskId && item.runs.length >= 2);
    if (!task) task = state.tasks.find(item => item.runs.length >= 2);
    renderTaskList();
    if (!task) return setStatus('需要至少两条具有相同 task_id 的独立轨迹才能开始对比。');
    chooseTask(task.task_id);
  } catch (error) {
    setStatus(`轨迹列表加载失败：${error.message}`, true);
  }
}

async function loadComparison() {
  if (!state.left || !state.right || state.left === state.right) {
    return setStatus('请选择两个不同的运行。');
  }
  const seq = ++state.requestSeq;
  setStatus('正在对齐两个独立运行…');
  try {
    const payload = await fetchJSON(apiURL('/api/comparison', {left: state.left, right: state.right}));
    if (seq !== state.requestSeq) return;
    state.comparison = payload;
    const previousDraft = state.reviewDrafts.get(payload.comparison_id);
    if (previousDraft?.dirty && previousDraft.rubric_sha256 === payload.rubric?.sha256) {
      state.reviewDraft = previousDraft;
    } else {
      state.reviewDraft = createAnnotationDraft(payload);
      if (state.reviewDraft) state.reviewDrafts.set(payload.comparison_id, state.reviewDraft);
    }
    if (!payload.turns.some(item => item.idx === state.turn)) state.turn = payload.turns[0]?.idx || 0;
    const turn = currentTurn();
    if (!turn) return setStatus('两个运行没有可对齐的轮次。');
    state.inputPath = turn.input_files.some(item => item.path === state.inputPath)
      ? state.inputPath : (turn.input_files[0]?.path || '');
    state.leftChange = turn.changes.left.some(item => item.path === state.leftChange)
      ? state.leftChange : (turn.changes.left[0]?.path || '');
    state.rightChange = turn.changes.right.some(item => item.path === state.rightChange)
      ? state.rightChange : (turn.changes.right[0]?.path || '');
    renderComparison();
  } catch (error) {
    setStatus(`对比加载失败：${error.message}`, true);
  }
}

function runCard(side, run, runs) {
  return `<section class="run-card"><div class="run-top"><div class="run-name">运行 ${side === 'left' ? 'A' : 'B'}</div><select class="run-select" data-run-select="${side}" aria-label="选择运行 ${side}">${runs.map(item => `<option value="${esc(item.id)}" ${item.id === run.id ? 'selected' : ''} ${item.id === (side === 'left' ? state.right : state.left) ? 'disabled' : ''}>${esc(runLabel(item))}</option>`).join('')}</select></div><div class="run-model">${esc(run.model_id)}</div><div class="run-meta"><span>${esc(run.source_name)}</span><span>${run.turn_count} 轮</span><span>${run.snapshot_turn_count} 个变化快照</span><span>${run.input_file_count} 个输入文件</span></div></section>`;
}

function inputSection(turn) {
  if (!turn.input_files.length) {
    return '<section class="section-block"><div class="section-head"><h2 class="section-title">本轮共享输入文件</h2></div><div class="panel empty-panel">本轮没有新增输入附件</div></section>';
  }
  return `<section class="section-block"><div class="section-head"><h2 class="section-title">本轮共享输入文件</h2><div class="section-note">输入只展示一次，不进行一致性检查</div></div><div class="input-layout"><nav class="file-nav"><div class="file-nav-title">输入文件</div>${turn.input_files.map(file => `<button class="file-item ${file.path === state.inputPath ? 'active' : ''}" data-input-path="${esc(file.path)}"><span class="file-path">${esc(file.path)}</span><span class="muted small">${formatBytes(file.bytes)}</span></button>`).join('')}</nav><div class="file-detail" id="input-file-detail"></div></div></section>`;
}

function changePanel(side, title, run, changes, selected) {
  if (!changes.length) {
    return `<section class="panel"><div class="panel-head"><span class="panel-title">${esc(title)}</span><span class="muted small">${esc(run.model_id)}</span></div><div class="empty-panel">本轮没有文件变更</div></section>`;
  }
  return `<section class="panel"><div class="panel-head"><span class="panel-title">${esc(title)}</span><span class="muted small">${esc(run.model_id)}</span></div><div class="change-chips">${changes.map(item => `<button class="change-chip ${item.path === selected ? 'active' : ''}" data-change-side="${side}" data-change-path="${esc(item.path)}">${statusLabel(item.status)} · ${esc(item.path)}</button>`).join('')}</div><div id="${side}-change-diff"></div></section>`;
}

function fileResults(turn) {
  return `<section class="section-block"><div class="section-head"><h2 class="section-title">文件结果</h2></div><div class="changes-grid">${changePanel('left', '运行 A', state.comparison.left, turn.changes.left, state.leftChange)}${changePanel('right', '运行 B', state.comparison.right, turn.changes.right, state.rightChange)}</div></section>`;
}

function battleResultsSection(comparison) {
  const payload = comparison.battle_results || {};
  if (payload.status !== 'available' || !payload.battles?.length) {
    return `<section class="section-block battle-results-block"><div class="section-head"><h2 class="section-title">本场人评 / 机评结果</h2></div><div class="panel battle-results-unavailable">${esc(payload.message || '没有匹配到这两条轨迹的对战结果。')}</div></section>`;
  }
  return `<section class="section-block battle-results-block"><div class="section-head"><div><h2 class="section-title">本场人评 / 机评结果</h2><div class="section-note">按 task_id 和两条轨迹的 session.id 匹配</div></div><span class="battle-count">${payload.battles.length} 场匹配记录</span></div><div class="battle-results-list">${payload.battles.map(battle => {
    const reason = String(battle.machine_reason || '').trim();
    const judgeModel = String(battle.machine_judge_model || '').trim();
    const reasonA = String(battle.canonical_model_a || battle.model_a || '未记录');
    const reasonB = String(battle.canonical_model_b || battle.model_b || '未记录');
    return `<article class="battle-result-card"><div class="battle-result-meta"><span>对战 #${esc(String(battle.index ?? ''))}</span><span>UID ${esc(String(battle.uid ?? ''))}</span><span>判定器：${esc(String(battle.machine_decided_by || '未记录'))}</span></div><div class="battle-result-grid"><div><div class="battle-result-label">人评</div><strong>${esc(battle.human_label || '未记录')}</strong></div><div><div class="battle-result-label">机评</div><strong>${esc(battle.machine_label || '未记录')}</strong></div><div><div class="battle-result-label">一致性</div><strong class="${battle.exact_match ? 'battle-match' : 'battle-mismatch'}">${battle.exact_match ? '完全一致' : (battle.coarse_match ? '粗一致' : '不一致')}</strong></div></div>${reason ? `<details class="battle-reason"><summary><span>机评理由</span><span class="battle-reason-meta">${esc(judgeModel ? `裁判 ${judgeModel}` : '裁判未记录')} · 理由中 A = ${esc(reasonA)}，B = ${esc(reasonB)}</span></summary><p class="battle-reason-text">${esc(reason)}</p></details>` : ''}</article>`;
  }).join('')}</div></section>`;
}

function renderComparison() {
  const comparison = state.comparison;
  const turn = currentTurn();
  const task = currentTask();
  if (!comparison || !turn || !task) return;
  const root = byId('comparison-root');
  byId('page-status').hidden = true;
  root.hidden = false;
  root.innerHTML = `<header class="comparison-head"><div><h1>双轨迹对比</h1><div class="task-id">${esc(comparison.task_id)}</div></div><span class="align-state">${comparison.aligned ? '✓ 轮次已对齐' : '⚠ 存在未对齐轮次'}</span></header><div class="run-grid">${runCard('left', comparison.left, task.runs)}${runCard('right', comparison.right, task.runs)}</div>${battleResultsSection(comparison)}<div class="turn-row"><span class="turn-label">轮次</span>${comparison.turns.map(item => `<button class="turn-button ${item.idx === state.turn ? 'active' : ''}" data-turn="${item.idx}">第 ${item.idx} 轮</button>`).join('')}</div><section class="query-card"><div class="eyebrow">共享 User Query</div><div class="query-text">${esc(turn.user_query)}</div></section><div class="assistant-grid"><section class="assistant-card"><div class="eyebrow">运行 A · Assistant</div><div class="assistant-text" id="assistant-left-text"></div></section><section class="assistant-card"><div class="eyebrow">运行 B · Assistant</div><div class="assistant-text" id="assistant-right-text"></div></section></div>${inputSection(turn)}${fileResults(turn)}<div id="rubric-review-slot"></div>`;
  renderMarkdown(byId('assistant-left-text'), turn.assistant.left || '本轮没有采集到 Assistant 最终回复');
  renderMarkdown(byId('assistant-right-text'), turn.assistant.right || '本轮没有采集到 Assistant 最终回复');
  renderRubricReview(byId('rubric-review-slot'), {comparison, turn, draft: state.reviewDraft});
  setQueryState({
    task: state.taskId,
    left: state.left,
    right: state.right,
    turn: state.turn,
    result: null,
    left_file: null,
    right_file: null,
    cross_view: null,
  });

  if (state.inputPath) {
    renderFileViewer(byId('input-file-detail'), {
      run: state.left, turn: state.turn, path: state.inputPath, version: 'input',
    });
  }
  if (state.leftChange) {
    renderSideBySideDiff(byId('left-change-diff'), {
      mode: 'intra', run: state.left, turn: state.turn, path: state.leftChange,
    });
  }
  if (state.rightChange) {
    renderSideBySideDiff(byId('right-change-diff'), {
      mode: 'intra', run: state.right, turn: state.turn, path: state.rightChange,
    });
  }
}

function refreshReview() {
  renderRubricReview(byId('rubric-review-slot'), {
    comparison: state.comparison,
    turn: currentTurn(),
    draft: state.reviewDraft,
  });
  renderTaskList();
}

async function confirmReview() {
  if (state.submittingReview || !state.reviewDraft || !state.comparison) return;
  const progress = reviewProgress(state.reviewDraft, state.comparison.rubric?.rubric);
  if (!progress.complete || !state.reviewDraft.overall_verdict) {
    showToast('请先完成所有轮次和整体判断');
    return;
  }
  state.submittingReview = true;
  const button = byId('rubric-review-slot')?.querySelector('[data-confirm-review]');
  if (button) { button.disabled = true; button.textContent = '正在保存…'; }
  try {
    const payload = await fetchJSON('/api/annotation/confirm', {
      method: 'POST',
      headers: {'Accept': 'application/json', 'Content-Type': 'application/json'},
      body: JSON.stringify(toSubmission(state.reviewDraft, state.comparison)),
    });
    markConfirmed(state.reviewDraft, payload.annotation);
    state.comparison.annotation = payload.annotation;
    const task = currentTask();
    if (task && payload.task_status) task.annotation = payload.task_status;
    refreshReview();
    showToast(`已保存标注版本 r${payload.annotation.revision}`);
  } catch (error) {
    showToast(`保存失败：${error.message}`);
    refreshReview();
  } finally {
    state.submittingReview = false;
  }
}

byId('task-search').addEventListener('input', event => {
  state.search = event.target.value;
  renderTaskList();
});

byId('task-list').addEventListener('click', event => {
  const button = event.target.closest('[data-task-id]');
  if (button && !button.disabled) chooseTask(button.dataset.taskId);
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

byId('comparison-root').addEventListener('change', event => {
  const runSelect = event.target.closest('[data-run-select]');
  if (runSelect) {
    state[runSelect.dataset.runSelect] = runSelect.value;
    resetTurnState();
    loadComparison();
  }
});

byId('comparison-root').addEventListener('click', event => {
  const rubricChoice = event.target.closest('[data-rubric-checkpoint]');
  if (rubricChoice) {
    if (setCheckpointChoice(
      state.reviewDraft,
      Number(rubricChoice.dataset.rubricTurn),
      rubricChoice.dataset.rubricCheckpoint,
      rubricChoice.dataset.rubricSide,
      rubricChoice.dataset.rubricValue,
    )) refreshReview();
    return;
  }
  const turnVerdict = event.target.closest('[data-turn-verdict]');
  if (turnVerdict) {
    if (setTurnVerdict(state.reviewDraft, Number(turnVerdict.dataset.verdictTurn), turnVerdict.dataset.turnVerdict)) refreshReview();
    return;
  }
  const overallVerdict = event.target.closest('[data-overall-verdict]');
  if (overallVerdict) {
    if (setOverallVerdict(state.reviewDraft, overallVerdict.dataset.overallVerdict)) refreshReview();
    return;
  }
  if (event.target.closest('[data-confirm-review]')) {
    confirmReview();
    return;
  }
  const evidenceFile = event.target.closest('[data-evidence-path]');
  if (evidenceFile && handleEvidenceFileClick(evidenceFile, state.comparison, currentTurn())) return;
  const turnButton = event.target.closest('[data-turn]');
  if (turnButton) {
    state.turn = Number(turnButton.dataset.turn);
    state.inputPath = '';
    state.leftChange = '';
    state.rightChange = '';
    const turn = currentTurn();
    state.inputPath = turn.input_files[0]?.path || '';
    state.leftChange = turn.changes.left[0]?.path || '';
    state.rightChange = turn.changes.right[0]?.path || '';
    renderComparison();
    return;
  }
  const input = event.target.closest('[data-input-path]');
  if (input) {
    state.inputPath = input.dataset.inputPath;
    renderComparison();
    return;
  }
  const change = event.target.closest('[data-change-path]');
  if (change) {
    state[`${change.dataset.changeSide}Change`] = change.dataset.changePath;
    renderComparison();
  }
});

loadTasks();
