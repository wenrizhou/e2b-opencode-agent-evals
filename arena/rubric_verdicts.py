"""Validate complete per-rubric judge output against a frozen task's rubric order."""
from __future__ import annotations


JUDGMENTS = ('是', '否', '无法判断')
CONFIDENCES = ('高', '中', '低')
OUTCOMES = ('A比B好', 'B比A好', 'A和B都好', 'A和B都不好')
INSUFFICIENT_EVIDENCE_PREFIX = (
    '证据不足，当前四分类结果仅为待复核的暂定记录，不代表已证实双方都不好。'
)


def _object(value, fields, path):
    if not isinstance(value, dict) or set(value) != set(fields):
        raise ValueError(path + ' must contain exactly: ' + ', '.join(fields))


def _list(value, path):
    if not isinstance(value, list):
        raise ValueError(path + ' must be an array')


def _positive_integer(value, path):
    if type(value) is not int or value < 1:
        raise ValueError(path + ' must be a positive integer')


def _text(value, path):
    if not isinstance(value, str) or not value.strip():
        raise ValueError(path + ' must be a nonempty string')


def _choice(value, choices, path):
    if not isinstance(value, str) or value not in choices:
        raise ValueError(path + ' must be one of: ' + ', '.join(choices))


def _validate_expected(expected_rubrics):
    _list(expected_rubrics, 'expected_rubrics')
    if not expected_rubrics:
        raise ValueError('expected_rubrics must not be empty')
    seen = set()
    for position, turn in enumerate(expected_rubrics):
        path = 'expected_rubrics[' + str(position) + ']'
        _object(turn, ('turn_index', 'rubric_indices'), path)
        _positive_integer(turn['turn_index'], path + '.turn_index')
        if turn['turn_index'] in seen:
            raise ValueError(path + '.turn_index is duplicated')
        seen.add(turn['turn_index'])
        indices = turn['rubric_indices']
        _list(indices, path + '.rubric_indices')
        if not indices:
            raise ValueError(path + '.rubric_indices must not be empty')
        for index in indices:
            _positive_integer(index, path + '.rubric_indices item')
        if indices != list(range(1, len(indices) + 1)):
            raise ValueError(path + '.rubric_indices must be numbered consecutively from 1')


def validate_rubric_verdict(verdict, expected_rubrics) -> dict:
    """Return a valid verdict unchanged, or raise ValueError with its failing path.

    expected_rubrics is an ordered list of dictionaries containing turn_index and
    rubric_indices. Evidence quality and natural-language references in reason
    require semantic review; structural validation cannot establish either.
    """
    _validate_expected(expected_rubrics)
    _object(verdict, ('rubric_judgments', 'evidence_sufficient', 'confidence',
                      'result', 'reason'), 'verdict')
    turns = verdict['rubric_judgments']
    _list(turns, 'rubric_judgments')
    if len(turns) != len(expected_rubrics):
        raise ValueError('rubric_judgments must cover every expected turn exactly once')
    for position, (turn, expected) in enumerate(zip(turns, expected_rubrics)):
        path = 'rubric_judgments[' + str(position) + ']'
        _object(turn, ('turn_index', 'rubrics'), path)
        _positive_integer(turn['turn_index'], path + '.turn_index')
        if turn['turn_index'] != expected['turn_index']:
            raise ValueError(path + '.turn_index must match the expected turn order')
        rubrics = turn['rubrics']
        _list(rubrics, path + '.rubrics')
        indices = expected['rubric_indices']
        if len(rubrics) != len(indices):
            raise ValueError(path + '.rubrics must cover every expected rubric exactly once')
        for rubric_position, (rubric, index) in enumerate(zip(rubrics, indices)):
            item_path = path + '.rubrics[' + str(rubric_position) + ']'
            _object(rubric, ('rubric_index', 'a', 'b'), item_path)
            _positive_integer(rubric['rubric_index'], item_path + '.rubric_index')
            if rubric['rubric_index'] != index:
                raise ValueError(item_path + '.rubric_index must match the expected rubric order')
            for side in ('a', 'b'):
                side_path = item_path + '.' + side
                judgment = rubric[side]
                _object(judgment, ('judgment', 'evidence'), side_path)
                _choice(judgment['judgment'], JUDGMENTS, side_path + '.judgment')
                _text(judgment['evidence'], side_path + '.evidence')
    if type(verdict['evidence_sufficient']) is not bool:
        raise ValueError('evidence_sufficient must be a boolean')
    _choice(verdict['confidence'], CONFIDENCES, 'confidence')
    _choice(verdict['result'], OUTCOMES, 'result')
    _text(verdict['reason'], 'reason')
    if not verdict['evidence_sufficient']:
        if verdict['result'] != 'A和B都不好' or verdict['confidence'] != '低':
            raise ValueError('insufficient evidence requires result A和B都不好 and confidence 低')
        if not verdict['reason'].startswith(INSUFFICIENT_EVIDENCE_PREFIX):
            raise ValueError('insufficient evidence requires the prescribed reason prefix')
    return verdict
