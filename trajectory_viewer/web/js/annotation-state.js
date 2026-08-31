const CHECKPOINT_VALUES = new Set(['yes', 'no', 'unknown']);
const VERDICT_VALUES = new Set(['a_better', 'b_better', 'both_good', 'both_bad']);

function blankTurn(rubricTurn) {
  return {
    turn_index: rubricTurn.turn_index,
    choices: Object.fromEntries(rubricTurn.checkpoints.map(item => [item.id, {a: '', b: ''}])),
    turn_verdict: '',
  };
}

export function createAnnotationDraft(comparison) {
  const rubricPayload = comparison.rubric || {};
  const rubric = rubricPayload.status === 'available' ? rubricPayload.rubric : null;
  if (!rubric) return null;
  const draft = {
    comparison_id: comparison.comparison_id,
    task_id: comparison.task_id,
    rubric_sha256: rubricPayload.sha256,
    turns: Object.fromEntries(rubric.turns.map(turn => [turn.turn_index, blankTurn(turn)])),
    overall_verdict: '',
    confirmed_revision: 0,
    confirmed_at: '',
    dirty: false,
  };
  const saved = comparison.annotation;
  if (!saved || saved.rubric_sha256 !== rubricPayload.sha256) return draft;
  (saved.turns || []).forEach(turn => {
    const target = draft.turns[turn.turn_index];
    if (!target) return;
    (turn.rubric_results || []).forEach(result => {
      if (!target.choices[result.checkpoint_id]) return;
      if (CHECKPOINT_VALUES.has(result.a)) target.choices[result.checkpoint_id].a = result.a;
      if (CHECKPOINT_VALUES.has(result.b)) target.choices[result.checkpoint_id].b = result.b;
    });
    if (VERDICT_VALUES.has(turn.turn_verdict)) target.turn_verdict = turn.turn_verdict;
  });
  if (VERDICT_VALUES.has(saved.overall_verdict)) draft.overall_verdict = saved.overall_verdict;
  draft.confirmed_revision = Number(saved.revision) || 0;
  draft.confirmed_at = saved.confirmed_at || '';
  return draft;
}

export function turnProgress(draft, rubricTurn) {
  if (!draft || !rubricTurn) return {selected: 0, total: 0, verdict: false, complete: false};
  const target = draft.turns[rubricTurn.turn_index];
  const total = rubricTurn.checkpoints.length * 2;
  const selected = rubricTurn.checkpoints.reduce((count, checkpoint) => {
    const choice = target?.choices[checkpoint.id] || {};
    return count + Number(CHECKPOINT_VALUES.has(choice.a)) + Number(CHECKPOINT_VALUES.has(choice.b));
  }, 0);
  const verdict = VERDICT_VALUES.has(target?.turn_verdict);
  return {selected, total, verdict, complete: selected === total && verdict};
}

export function reviewProgress(draft, rubric) {
  if (!draft || !rubric) return {selected: 0, total: 0, completedTurns: 0, turnCount: 0, complete: false};
  const turns = rubric.turns.map(turn => turnProgress(draft, turn));
  return {
    selected: turns.reduce((sum, item) => sum + item.selected, 0),
    total: turns.reduce((sum, item) => sum + item.total, 0),
    completedTurns: turns.filter(item => item.complete).length,
    turnCount: turns.length,
    complete: turns.every(item => item.complete),
  };
}

export function setCheckpointChoice(draft, turnIndex, checkpointId, side, value) {
  const choice = draft?.turns?.[turnIndex]?.choices?.[checkpointId];
  if (!choice || !['a', 'b'].includes(side) || !CHECKPOINT_VALUES.has(value)) return false;
  if (choice[side] === value) return false;
  choice[side] = value;
  draft.overall_verdict = '';
  draft.dirty = true;
  return true;
}

export function setTurnVerdict(draft, turnIndex, value) {
  const turn = draft?.turns?.[turnIndex];
  if (!turn || !VERDICT_VALUES.has(value) || turn.turn_verdict === value) return false;
  turn.turn_verdict = value;
  draft.overall_verdict = '';
  draft.dirty = true;
  return true;
}

export function setOverallVerdict(draft, value) {
  if (!draft || !VERDICT_VALUES.has(value) || draft.overall_verdict === value) return false;
  draft.overall_verdict = value;
  draft.dirty = true;
  return true;
}

export function toSubmission(draft, comparison) {
  const rubric = comparison.rubric.rubric;
  return {
    left: comparison.left.id,
    right: comparison.right.id,
    rubric_sha256: draft.rubric_sha256,
    turns: rubric.turns.map(rubricTurn => {
      const turn = draft.turns[rubricTurn.turn_index];
      return {
        turn_index: rubricTurn.turn_index,
        rubric_results: rubricTurn.checkpoints.map(checkpoint => ({
          checkpoint_id: checkpoint.id,
          a: turn.choices[checkpoint.id].a,
          b: turn.choices[checkpoint.id].b,
        })),
        turn_verdict: turn.turn_verdict,
      };
    }),
    overall_verdict: draft.overall_verdict,
  };
}

export function markConfirmed(draft, annotation) {
  draft.dirty = false;
  draft.confirmed_revision = Number(annotation.revision) || 0;
  draft.confirmed_at = annotation.confirmed_at || '';
}

export function hasAnyReviewValue(draft) {
  if (!draft) return false;
  return Object.values(draft.turns).some(turn => (
    Boolean(turn.turn_verdict) || Object.values(turn.choices).some(choice => choice.a || choice.b)
  ));
}

