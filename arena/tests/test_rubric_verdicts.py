import copy
from pathlib import Path
import sys
import unittest

ARENA = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ARENA))
from rubric_verdicts import INSUFFICIENT_EVIDENCE_PREFIX, validate_rubric_verdict


class RubricVerdictTests(unittest.TestCase):
    def setUp(self):
        self.expected = [{'turn_index': 1, 'rubric_indices': [1, 2]},
                         {'turn_index': 3, 'rubric_indices': [1]}]
        self.verdict = {
            'rubric_judgments': [
                {'turn_index': turn['turn_index'],
                 'rubrics': [
                     {'rubric_index': index,
                      'a': {'judgment': '是', 'evidence': 'A provided the requested content.'},
                      'b': {'judgment': '否', 'evidence': 'B omitted required content.'}}
                     for index in turn['rubric_indices']]}
                for turn in self.expected],
            'evidence_sufficient': True,
            'confidence': '高',
            'result': 'A比B好',
            'reason': '第1轮第1条的必要内容仅A提供，因此A比B好。',
        }

    def validate(self, value=None, expected=None):
        return validate_rubric_verdict(self.verdict if value is None else value,
                                      self.expected if expected is None else expected)

    def test_valid_verdict_returns_same_object(self):
        self.assertIs(self.validate(), self.verdict)

    def test_every_judgment_confidence_and_outcome_is_supported(self):
        for judgment in ('是', '否', '无法判断'):
            for confidence in ('高', '中', '低'):
                for outcome in ('A比B好', 'B比A好', 'A和B都好', 'A和B都不好'):
                    with self.subTest(judgment=judgment, confidence=confidence, outcome=outcome):
                        value = copy.deepcopy(self.verdict)
                        value['rubric_judgments'][0]['rubrics'][0]['a']['judgment'] = judgment
                        value.update(confidence=confidence, result=outcome)
                        self.validate(value)

    def test_insufficient_evidence_keeps_unknown_and_requires_fallback(self):
        self.verdict['rubric_judgments'][0]['rubrics'][0]['a']['judgment'] = '无法判断'
        self.verdict.update(evidence_sufficient=False, confidence='低', result='A和B都不好',
                            reason=INSUFFICIENT_EVIDENCE_PREFIX + '第1轮第1条缺少产出正文。')
        self.validate()
        self.assertEqual(self.verdict['rubric_judgments'][0]['rubrics'][0]['a']['judgment'], '无法判断')
        for key, invalid in [('result', 'A比B好'), ('confidence', '中'), ('reason', 'Insufficient evidence.')]:
            with self.subTest(key=key):
                value = copy.deepcopy(self.verdict)
                value[key] = invalid
                with self.assertRaises(ValueError):
                    self.validate(value)

    def test_missing_and_extra_fields_are_rejected_at_every_level(self):
        paths = [(), ('rubric_judgments', 0), ('rubric_judgments', 0, 'rubrics', 0),
                 ('rubric_judgments', 0, 'rubrics', 0, 'a'),
                 ('rubric_judgments', 0, 'rubrics', 0, 'b')]
        for path in paths:
            for mode in ('missing', 'extra'):
                with self.subTest(path=path, mode=mode):
                    value = copy.deepcopy(self.verdict)
                    node = value
                    for key in path:
                        node = node[key]
                    if mode == 'missing':
                        node.pop(next(iter(node)))
                    else:
                        node['question'] = 'Not part of the output schema.'
                    with self.assertRaises(ValueError):
                        self.validate(value)

    def test_missing_duplicate_added_and_reordered_turns_are_rejected(self):
        turns = self.verdict['rubric_judgments']
        for invalid in [turns[:1], [turns[0], turns[0]], turns + [turns[0]], list(reversed(turns))]:
            with self.subTest(invalid=invalid):
                value = copy.deepcopy(self.verdict)
                value['rubric_judgments'] = invalid
                with self.assertRaises(ValueError):
                    self.validate(value)

    def test_missing_duplicate_added_and_reordered_rubrics_are_rejected(self):
        rubrics = self.verdict['rubric_judgments'][0]['rubrics']
        for invalid in [rubrics[:1], [rubrics[0], rubrics[0]], rubrics + [rubrics[0]], list(reversed(rubrics))]:
            with self.subTest(invalid=invalid):
                value = copy.deepcopy(self.verdict)
                value['rubric_judgments'][0]['rubrics'] = invalid
                with self.assertRaises(ValueError):
                    self.validate(value)

    def test_boolean_and_noninteger_indices_are_rejected(self):
        for key in ('turn_index', 'rubric_index'):
            for invalid in (True, False, 1.0, '1', 0, -1):
                with self.subTest(key=key, invalid=invalid):
                    value = copy.deepcopy(self.verdict)
                    node = value['rubric_judgments'][0]
                    if key == 'rubric_index':
                        node = node['rubrics'][0]
                    node[key] = invalid
                    with self.assertRaisesRegex(ValueError, 'positive integer'):
                        self.validate(value)

    def test_invalid_enum_boolean_and_text_fields_are_rejected(self):
        changes = [(('evidence_sufficient',), 1), (('evidence_sufficient',), 'true'),
                   (('confidence',), 'high'), (('result',), 'A好'), (('reason',), ''),
                   (('reason',), '  \n'), (('reason',), 1),
                   (('rubric_judgments', 0, 'rubrics', 0, 'a', 'judgment'), 'unknown'),
                   (('rubric_judgments', 0, 'rubrics', 0, 'b', 'evidence'), '  ')]
        for path, invalid in changes:
            with self.subTest(path=path, invalid=invalid):
                value = copy.deepcopy(self.verdict)
                node = value
                for key in path[:-1]:
                    node = node[key]
                node[path[-1]] = invalid
                with self.assertRaises(ValueError):
                    self.validate(value)

    def test_invalid_object_and_array_types_are_rejected(self):
        paths = [(), ('rubric_judgments',), ('rubric_judgments', 0),
                 ('rubric_judgments', 0, 'rubrics'), ('rubric_judgments', 0, 'rubrics', 0),
                 ('rubric_judgments', 0, 'rubrics', 0, 'a')]
        for path in paths:
            with self.subTest(path=path):
                value = copy.deepcopy(self.verdict)
                if not path:
                    value = None
                    with self.assertRaises(ValueError):
                        validate_rubric_verdict(value, self.expected)
                    continue
                node = value
                for key in path[:-1]:
                    node = node[key]
                node[path[-1]] = None
                with self.assertRaises(ValueError):
                    self.validate(value)

    def test_invalid_expected_rubric_structure_is_rejected(self):
        invalids = [None, {}, [], [None], [{'turn_index': 1}],
                    [{'turn_index': True, 'rubric_indices': [1]}],
                    [{'turn_index': 1, 'rubric_indices': []}],
                    [{'turn_index': 1, 'rubric_indices': [True]}],
                    [{'turn_index': 1, 'rubric_indices': [1, 1]}],
                    [{'turn_index': 1, 'rubric_indices': [2, 1]}],
                    [{'turn_index': 1, 'rubric_indices': [1]},
                     {'turn_index': 1, 'rubric_indices': [1]}]]
        for invalid in invalids:
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                validate_rubric_verdict(self.verdict, invalid)


if __name__ == '__main__':
    unittest.main()
