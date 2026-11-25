import {renderFileViewer} from './file-viewer.js';
import {renderMarkdown} from './markdown-renderer.js';
import {esc, statusLabel} from './ui.js';
import {reviewProgress, turnProgress} from './annotation-state.js';

const OPTION_LABELS = {yes: 'Yes', no: 'No', unknown: 'Unknown'};
const VERDICT_LABELS = {
  a_better: 'A 轨迹好',
  b_better: 'B 轨迹好',
  both_good: 'A、B 都好',
  both_bad: 'A、B 都不好',
};
const HUMAN_RESULT_LABELS = {yes: '是（Yes）', no: '否（No）', unknown: '无法判断（Unknown）'};
const HUMAN_HISTORY_VERDICTS = {
  a_better: 'A 更好',
  b_better: 'B 更好',
  both_good: 'A、B 都好',
  both_bad: 'A、B 都不好',
};

function jsonText(value) {
  if (value === null || value === undefined || value === '') return '未记录';
  return typeof value === 'string' ? value : JSON.stringify(value, null, 2);
}

function optionButtons(turnIndex, checkpoint, side, current) {
  return `<div class="rubric-options" role="group" aria-label="运行 ${side.toUpperCase()} 的判断">
    ${Object.entries(OPTION_LABELS).map(([value, label]) => `<button type="button" class="rubric-option ${current === value ? 'selected' : ''}" data-rubric-turn="${turnIndex}" data-rubric-checkpoint="${esc(checkpoint.id)}" data-rubric-side="${side}" data-rubric-value="${value}" aria-pressed="${current === value}">${label}</button>`).join('')}
  </div>`;
}

function checkpointCard(turnIndex, checkpoint, side, current) {
  const criteriaKey = `${side}:${checkpoint.id}`;
  return `<article class="rubric-checkpoint ${checkpoint.critical ? 'critical' : ''}">
    <div class="checkpoint-heading"><span class="dimension-badge">${esc(checkpoint.dimension || 'general')}</span>${checkpoint.critical ? '<span class="critical-badge">关键项</span>' : ''}</div>
    <div class="checkpoint-question">${esc(checkpoint.question)}</div>
    ${optionButtons(turnIndex, checkpoint, side, current)}
    <details class="criteria-details" data-criteria-key="${esc(criteriaKey)}"><summary>查看判断标准</summary><dl><dt>Yes</dt><dd>${esc(checkpoint.yes_when || '未提供')}</dd><dt>No</dt><dd>${esc(checkpoint.no_when || '未提供')}</dd><dt>Unknown</dt><dd>${esc(checkpoint.unknown_when || '未提供')}</dd></dl></details>
  </article>`;
}

function toolMarkup(tool, index, side) {
  const status = tool.status || 'unknown';
  return `<details class="evidence-tool" data-tool-key="${esc(`${side}:${index}`)}">
    <summary><span class="tool-name">${esc(tool.tool)}</span><span class="tool-status status-${esc(status)}">${esc(status)}</span><span class="tool-title">${esc(tool.title || '')}</span></summary>
    <div class="tool-detail-grid"><div><div class="evidence-label">输入</div><pre>${esc(jsonText(tool.input))}</pre></div><div><div class="evidence-label">输出</div><pre>${esc(jsonText(tool.output))}</pre></div></div>
    ${tool.error ? `<div class="tool-error"><strong>错误：</strong>${esc(jsonText(tool.error))}</div>` : ''}
  </details>`;
}

function evidenceMarkup(side, evidence, run, turnIndex) {
  const label = side === 'left' ? 'A' : 'B';
  const changes = evidence?.changes || [];
  const inputFiles = evidence?.input_files || [];
  const tools = evidence?.tools || [];
  const attachments = evidence?.attachments || [];
  return `<details class="evidence-card run-${side}" data-evidence-side="${side}">
    <summary><span>本轮证据 · 运行 ${label}</span><span class="evidence-summary-meta">${tools.length} 次工具调用 · ${changes.length} 个文件变化</span></summary>
    <div class="evidence-content">
      <section class="evidence-section"><h4>Assistant 最终回复</h4><div class="evidence-assistant assistant-text" data-evidence-assistant="${side}"></div></section>
      <section class="evidence-section"><h4>工具调用</h4>${tools.length ? tools.map((tool, index) => toolMarkup(tool, index, side)).join('') : `<div class="evidence-empty">${evidence?.tools_recorded ? '本轮没有工具调用' : '轨迹未记录工具调用信息'}</div>`}</section>
      <section class="evidence-section"><h4>附件读取与输入文件</h4>
        <div class="evidence-inline"><span class="evidence-label">附件</span>${attachments.length ? attachments.map(path => `<span class="evidence-chip">${esc(path)}</span>`).join('') : '<span class="evidence-empty inline">本轮没有附件</span>'}</div>
        ${inputFiles.length ? `<div class="evidence-file-buttons">${inputFiles.map((file, index) => `<button type="button" class="ghost-button evidence-file-button ${index === 0 ? 'active' : ''}" data-evidence-input-side="${side}" data-evidence-path="${esc(file.path)}">${esc(file.path)}</button>`).join('')}</div><div class="evidence-file-preview" data-evidence-input-viewer="${side}"></div>` : '<div class="evidence-empty">本轮没有可预览的输入文件</div>'}
      </section>
      <section class="evidence-section"><h4>本轮文件变化</h4>
        ${changes.length ? `<div class="evidence-file-buttons">${changes.map((file, index) => `<button type="button" class="ghost-button evidence-file-button ${index === 0 ? 'active' : ''}" data-evidence-change-side="${side}" data-evidence-change-status="${esc(file.status)}" data-evidence-path="${esc(file.path)}">${esc(statusLabel(file.status))} · ${esc(file.path)}</button>`).join('')}</div><div class="evidence-file-preview" data-evidence-change-viewer="${side}"></div>` : `<div class="evidence-empty">${evidence?.changes_recorded ? '本轮没有文件变化' : '轨迹未记录本轮文件变化'}</div>`}
        <div class="snapshot-note">${evidence?.snapshot_recorded ? '已记录本轮工作区快照，可预览对应文件版本。' : '未记录本轮工作区快照；无法补推缺失的文件内容。'}</div>
      </section>
    </div>
  </details>`;
}

function verdictButtons(turnIndex, selected, prefix = 'turn') {
  return `<div class="verdict-options">${Object.entries(VERDICT_LABELS).map(([value, label]) => `<button type="button" class="verdict-option ${selected === value ? 'selected' : ''}" data-${prefix}-verdict="${value}" ${prefix === 'turn' ? `data-verdict-turn="${turnIndex}"` : ''} aria-pressed="${selected === value}">${label}</button>`).join('')}</div>`;
}

function rubricStatusMarkup(comparison, draft) {
  if (!draft.confirmed_revision) return draft.dirty ? '<span class="review-state editing">未确认修改</span>' : '<span class="review-state untouched">尚未确认</span>';
  if (draft.dirty) return `<span class="review-state editing">已修改，待重新确认 · 原版本 r${draft.confirmed_revision}</span>`;
  return `<span class="review-state confirmed">✓ 已确认 · r${draft.confirmed_revision}</span>`;
}

function historicalHumanSide(side, model, checkpoints, humanTurn) {
  const recorded = new Map((humanTurn?.sides?.[side] || []).map(item => [item.checkpoint_id, item]));
  return `<section class="human-history-side ${side === 'b' ? 'run-right' : 'run-left'}">
    <header><strong>运行 ${side.toUpperCase()} · ${esc(model)}</strong><span>人评 Rubric 结果</span></header>
    <div class="human-history-checkpoints">${checkpoints.map(checkpoint => {
      const item = recorded.get(checkpoint.id);
      const result = item?.result || '';
      return `<article class="human-history-checkpoint">
        <div class="human-history-question"><span class="dimension-badge">${esc(checkpoint.dimension || 'general')}</span>${esc(checkpoint.question)}</div>
        <div class="human-history-result ${result ? `result-${result}` : 'result-missing'}">${esc(HUMAN_RESULT_LABELS[result] || '未记录')}</div>
        ${item?.note ? `<div class="human-history-note">备注：${esc(item.note)}</div>` : ''}
      </article>`;
    }).join('')}</div>
  </section>`;
}

function historicalHumanMarkup(comparison, turn) {
  const payload = comparison.human_annotations || {};
  const battle = (payload.battles || []).find(item => item.status === 'available' || item.status === 'overall_only' || item.status === 'partial');
  if (!battle || battle.status !== 'available') {
    const message = battle?.message || payload.message || '当前对战没有已导入的逐轮、逐 Rubric 人评结果。';
    return `<section class="human-history-block"><div class="section-head"><div><h3 class="human-history-title">历史人评 Rubric 结果</h3><div class="section-note">只读显示已保存的人评；不会把缺失结果当成 Unknown。</div></div><span class="human-history-status">${esc(battle?.overall ? '仅有整场结论' : '无逐项记录')}</span></div><div class="panel human-history-unavailable">${esc(message)}</div></section>`;
  }
  const humanTurn = (battle.turns || []).find(item => Number(item.turn_index) === Number(turn.idx));
  if (!humanTurn) {
    return `<section class="human-history-block"><div class="section-head"><div><h3 class="human-history-title">历史人评 Rubric 结果</h3><div class="section-note">第 ${esc(String(turn.idx))} 轮</div></div><span class="human-history-status">未记录本轮</span></div><div class="panel human-history-unavailable">历史人评文件没有保存这一轮的逐项 Rubric 结果。</div></section>`;
  }
  const rubricTurn = turn.rubric;
  const checkpoints = rubricTurn?.checkpoints || [];
  const recordedCount = ['a', 'b'].reduce((sum, side) => sum + (humanTurn.sides?.[side] || []).length, 0);
  const expectedCount = checkpoints.length * 2;
  return `<section class="human-history-block">
    <div class="section-head"><div><h3 class="human-history-title">历史人评 Rubric 结果</h3><div class="section-note">第 ${esc(String(turn.idx))} 轮 · 只读显示导入的人评记录</div></div><span class="human-history-status">${recordedCount}/${expectedCount} 项已记录</span></div>
    <div class="human-history-verdict"><span>本轮人评结论</span><strong>${esc(HUMAN_HISTORY_VERDICTS[humanTurn.verdict] || '未记录')}</strong>${humanTurn.notes?.length ? `<div class="human-history-note">${humanTurn.notes.map(note => esc(note)).join('<br>')}</div>` : ''}</div>
    <div class="human-history-grid">${historicalHumanSide('a', comparison.left.model_id, checkpoints, humanTurn)}${historicalHumanSide('b', comparison.right.model_id, checkpoints, humanTurn)}</div>
  </section>`;
}

export function renderRubricReview(container, {comparison, turn, draft}) {
  if (!container) return;
  const openedEvidence = new Set([...container.querySelectorAll('[data-evidence-side][open]')].map(node => node.dataset.evidenceSide));
  const openedCriteria = new Set([...container.querySelectorAll('[data-criteria-key][open]')].map(node => node.dataset.criteriaKey));
  const openedTools = new Set([...container.querySelectorAll('[data-tool-key][open]')].map(node => node.dataset.toolKey));
  const rubricPayload = comparison.rubric || {};
  if (rubricPayload.status !== 'available' || !turn.rubric || !draft) {
    container.innerHTML = `<section class="section-block"><div class="section-head"><h2 class="section-title">Rubric 标注</h2></div><div class="panel rubric-unavailable"><strong>当前不能进行 Rubric 标注</strong><div>${esc(rubricPayload.message || '没有可用的统一 Rubric。')}</div></div></section>`;
    return;
  }

  const rubricTurn = turn.rubric;
  const target = draft.turns[turn.idx];
  const progress = turnProgress(draft, rubricTurn);
  const overallProgress = reviewProgress(draft, rubricPayload.rubric);
  const isLast = turn.idx === Math.max(...comparison.turns.map(item => item.idx));
  const overallEnabled = overallProgress.complete;
  const canConfirm = overallEnabled && Boolean(draft.overall_verdict) && (draft.dirty || !draft.confirmed_revision);
  container.innerHTML = `<section class="section-block rubric-block">
    <div class="section-head"><div><h2 class="section-title">本轮 Rubric Checklist</h2><div class="section-note">同一检查项分别判断运行 A 和运行 B；所有选择均可修改。</div></div>${rubricStatusMarkup(comparison, draft)}</div>
    <div class="rubric-progress"><span>本轮检查项 ${progress.selected}/${progress.total}</span><span>${progress.verdict ? '已选择单轮判定' : '尚未选择单轮判定'}</span></div>
    <div class="evidence-grid">${evidenceMarkup('left', turn.evidence?.left, comparison.left, turn.idx)}${evidenceMarkup('right', turn.evidence?.right, comparison.right, turn.idx)}</div>
    ${historicalHumanMarkup(comparison, turn)}
    <div class="rubric-grid">
      <section class="rubric-side run-left"><header><div><strong>运行 A Checklist</strong><span>${esc(comparison.left.model_id)}</span></div></header>${rubricTurn.checkpoints.map(item => checkpointCard(turn.idx, item, 'a', target.choices[item.id].a)).join('')}</section>
      <section class="rubric-side run-right"><header><div><strong>运行 B Checklist</strong><span>${esc(comparison.right.model_id)}</span></div></header>${rubricTurn.checkpoints.map(item => checkpointCard(turn.idx, item, 'b', target.choices[item.id].b)).join('')}</section>
    </div>
    <section class="turn-verdict"><div><h3>本轮轨迹判断</h3><p>根据本轮回复、工具证据和文件结果进行整体判断。</p></div>${verdictButtons(turn.idx, target.turn_verdict)}</section>
    ${isLast ? `<section class="overall-verdict ${overallEnabled ? '' : 'disabled'}"><div class="overall-head"><div><div class="eyebrow">整条轨迹最终判断</div><h3>哪条轨迹整体更好？</h3><p>${overallEnabled ? '所有轮次已经填写完整，可以给出整体判断。' : `请先完成所有轮次：当前 ${overallProgress.completedTurns}/${overallProgress.turnCount} 轮完整。`}</p></div><span class="overall-progress">${overallProgress.selected}/${overallProgress.total} 项</span></div><fieldset ${overallEnabled ? '' : 'disabled'}>${verdictButtons(turn.idx, draft.overall_verdict, 'overall')}</fieldset><div class="confirm-row"><div class="confirm-note">确认后追加写入独立标注文件；再次修改会生成新版本，不覆盖历史。</div><button type="button" class="primary-button confirm-review-button" data-confirm-review ${canConfirm ? '' : 'disabled'}>${draft.confirmed_revision ? '确认新版本' : '确认并保存'}</button></div></section>` : ''}
  </section>`;

  container.querySelectorAll('[data-evidence-side]').forEach(node => { node.open = openedEvidence.has(node.dataset.evidenceSide); });
  container.querySelectorAll('[data-criteria-key]').forEach(node => { node.open = openedCriteria.has(node.dataset.criteriaKey); });
  container.querySelectorAll('[data-tool-key]').forEach(node => { node.open = openedTools.has(node.dataset.toolKey); });
  container.querySelectorAll('[data-evidence-side][open]').forEach(node => hydrateEvidence(node, comparison, turn));
  container.querySelectorAll('[data-evidence-side]').forEach(node => node.addEventListener('toggle', () => {
    if (node.open) hydrateEvidence(node, comparison, turn);
  }));
}

function hydrateEvidence(details, comparison, turn) {
  if (details.dataset.hydrated === 'true') return;
  details.dataset.hydrated = 'true';
  const side = details.dataset.evidenceSide;
  const evidence = turn.evidence?.[side] || {};
  renderMarkdown(details.querySelector(`[data-evidence-assistant="${side}"]`), evidence.assistant || '轨迹未记录本轮 Assistant 最终回复');
  const firstInput = evidence.input_files?.[0];
  if (firstInput) renderEvidenceFile(details, comparison, turn.idx, side, firstInput.path, 'input', 'input');
  const firstChange = evidence.changes?.[0];
  if (firstChange) {
    renderEvidenceFile(details, comparison, turn.idx, side, firstChange.path, firstChange.status === 'deleted' ? 'before' : 'after', 'change');
  }
}

function renderEvidenceFile(details, comparison, turnIndex, side, path, version, kind) {
  const container = details.querySelector(`[data-evidence-${kind}-viewer="${side}"]`);
  if (!container) return;
  renderFileViewer(container, {
    run: side === 'left' ? comparison.left.id : comparison.right.id,
    turn: turnIndex,
    path,
    version,
  });
}

export function handleEvidenceFileClick(button, comparison, turn) {
  const details = button.closest('[data-evidence-side]');
  if (!details) return false;
  const kind = button.hasAttribute('data-evidence-input-side') ? 'input' : 'change';
  const side = kind === 'input' ? button.dataset.evidenceInputSide : button.dataset.evidenceChangeSide;
  const version = kind === 'input' ? 'input' : (button.dataset.evidenceChangeStatus === 'deleted' ? 'before' : 'after');
  button.parentElement.querySelectorAll('.evidence-file-button').forEach(item => item.classList.toggle('active', item === button));
  renderEvidenceFile(details, comparison, turn.idx, side, button.dataset.evidencePath, version, kind);
  return true;
}
