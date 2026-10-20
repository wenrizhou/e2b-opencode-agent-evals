#!/usr/bin/env python3
"""Offline materialization of Codex-authored reason taxonomy decisions.

No model or network calls. All semantic decisions come from a versioned JSON
ledger. The program joins evidence, checks references and exports review files.
"""
import argparse
from collections import Counter, defaultdict
import hashlib
import json
from pathlib import Path
import re
import unicodedata

SOURCE_FILES = (
    'reason_taxonomy_input_v1/labels.jsonl',
    'reason_taxonomy_deepseek_v2/taxonomy_candidate.json',
    'reason_merge_v1/merged_reason_evidence.jsonl',
    'valid_judge_reasons.jsonl',
)


def read(path):
    return json.loads(Path(path).read_text())


def rows(path):
    return [json.loads(s) for s in Path(path).read_text().splitlines() if s.strip()]


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def normalize(text):
    return re.sub(r'[^\w\u4e00-\u9fff]', '', unicodedata.normalize('NFKC', text)).lower()


def assemble(base, ledger):
    # Occurrence IDs follow source order. Never apply a ledger to a changed
    # snapshot, even if its labels and category IDs still happen to exist.
    hashes = ledger.get('source_hashes', {})
    for name in SOURCE_FILES:
        if hashes.get(name) != digest(base / name):
            raise ValueError('source snapshot mismatch: '+name)
    labels = rows(base / 'reason_taxonomy_input_v1/labels.jsonl')
    old = read(base / 'reason_taxonomy_deepseek_v2/taxonomy_candidate.json')
    prior = {x['id']: x for x in old['items']}
    by_name = {x['label']: x for x in labels}
    reasons = {x['uid']: x for x in rows(base / 'valid_judge_reasons.jsonl')}
    evidence = rows(base / 'reason_merge_v1/merged_reason_evidence.jsonl')
    category_ids = {x['id'] for x in ledger['categories']}
    if len(category_ids) != len(ledger['categories']):
        raise ValueError('duplicate category ID')
    known_ids = {x['id'] for x in labels}
    if set(ledger['group_decisions']) - known_ids:
        raise ValueError('unknown group decision')
    member_decisions = ledger.get('member_decisions', {})
    known_raw = {x['label'] for x in evidence}
    if set(member_decisions) - known_raw:
        raise ValueError('unknown raw label decision')
    occurrence_decisions = ledger.get('occurrence_decisions', {})
    records = []
    for i, e in enumerate(evidence, 1):
        eid = f'E{i:05d}'
        source = reasons[e['uid']]
        if e['quote'] not in source['reason']:
            raise ValueError('nonverbatim source quote')
        group = by_name[e['canonical_label']]
        if e['label'] not in group['original_labels']:
            raise ValueError('source member absent from group')
        gid = group['id']
        decision = occurrence_decisions.get(eid) or member_decisions.get(e['label']) or ledger['group_decisions'].get(gid)
        level = 'occurrence' if eid in occurrence_decisions else 'original_label' if e['label'] in member_decisions else 'group'
        if decision is None:
            old_category = prior[gid].get('category_id')
            if old_category not in ledger['reviewed_category_defaults']:
                raise ValueError(f'missing explicit decision for {gid}')
            decision = {'atoms': [{'category_id': ledger['reviewed_category_defaults'][old_category], 'label': e['label']}],
                        'note': '继承经本轮标签目录审阅后的大类默认归属；保留具体原始标签与逐条证据。'}
            level = 'reviewed_default'
        atoms = []
        for atom in decision.get('atoms', []):
            if atom['category_id'] not in category_ids or not atom['label'].strip():
                raise ValueError('invalid atomic label/category')
            quote = atom.get('quote', e['quote'])
            if not isinstance(quote, str) or not quote.strip() or quote not in source['reason']:
                raise ValueError(f'nonverbatim adjudicated evidence for {eid}')
            atoms.append({**atom, 'quote': quote})
        pending = decision.get('pending')
        if not atoms and not pending:
            raise ValueError('empty unaccounted decision')
        records.append({'id': eid, 'group_id': gid, 'battle_id': e['uid'],
                        'original_label': e['label'], 'canonical_label': e['canonical_label'],
                        'original_quote': e['quote'], 'atoms': atoms,
                        'pending': pending, 'decision_level': level,
                        'decision_note': decision.get('note', ''),
                        'task_id': source['task_id'], 'loser_model': source['loser_model'],
                        'loser_side': source['loser_side'],
                        'full_reason_source': 'valid_judge_reasons.jsonl#uid='+e['uid']})
    if set(occurrence_decisions) - {r['id'] for r in records}:
        raise ValueError('unknown occurrence ID')
    return labels, prior, reasons, records


def consistency_checks(records, families):
    """Check exact normalized names and explicitly authored synonym families.

    This checks decisions, not semantic truth; a family is never inferred by
    string similarity and never silently changes a classification.
    """
    by_normalized = defaultdict(list)
    by_group = defaultdict(list)
    for record in records:
        by_normalized[normalize(record['original_label'])].append(record)
        by_group[record['group_id']].append(record)
    conflicts = []
    for normalized, rs in by_normalized.items():
        sets = {tuple(sorted({a['category_id'] for a in r['atoms']})) for r in rs if r['atoms']}
        if len(sets) > 1:
            conflicts.append({'key': normalized, 'records': [{'id': r['id'], 'label': r['original_label'],
                'categories': sorted({a['category_id'] for a in r['atoms']})} for r in rs]})
    family_checks = []
    for family in families:
        failures = []
        for gid in family['group_ids']:
            if gid not in by_group:
                raise ValueError('unknown synonym family group: '+gid)
            for r in by_group[gid]:
                if family.get('pending_only'):
                    if r['atoms'] or not r['pending']:
                        failures.append(r['id'])
                elif r['atoms'] and family['category_id'] not in {a['category_id'] for a in r['atoms']}:
                    failures.append(r['id'])
        family_checks.append({**family, 'conflicting_occurrences': failures,
                              'status': 'conflict' if failures else 'consistent'})
    return conflicts, family_checks


def export(base, ledger_path, out):
    ledger = read(ledger_path)
    labels, prior, reasons, records = assemble(base, ledger)
    groups = defaultdict(list)
    for record in records:
        groups[record['group_id']].append(record)
    if set(groups) != {x['id'] for x in labels}:
        raise ValueError('original group coverage incomplete')
    group_summary = []
    for label in labels:
        members = groups[label['id']]
        cat = sorted({a['category_id'] for r in members for a in r['atoms']})
        group_summary.append({'id': label['id'], 'label': label['label'],
            'old_status': prior[label['id']]['status'], 'old_category': prior[label['id']].get('category_id'),
            'categories': cat, 'occurrences': len(members),
            'split_occurrences': sum(len(r['atoms']) > 1 for r in members),
            'pending_occurrences': sum(bool(r['pending']) for r in members),
            'members_distributed_across_categories': len(cat) > 1})
    conflicts, family_checks = consistency_checks(records, ledger.get('synonym_families', []))
    old_issue_groups = [g for g in group_summary if g['old_status'] != 'fit']
    dispositions = Counter('has_pending' if g['pending_occurrences'] else 'mapped_without_pending'
                           for g in old_issue_groups)
    source_paths = [ledger_path, base / 'reason_taxonomy_input_v1/labels.jsonl',
                    base / 'reason_merge_v1/merged_reason_evidence.jsonl',
                    base / 'valid_judge_reasons.jsonl',
                    base / 'reason_taxonomy_deepseek_v2/taxonomy_candidate.json']
    summary = {'status': 'reviewed_with_evidence_limits', 'author': 'Codex; no new external model calls',
        'taxonomy_version': ledger['version'], 'categories': ledger['categories'],
        'counts': {'original_groups': len(labels), 'source_occurrences': len(records),
            'atomic_assignments': sum(len(r['atoms']) for r in records),
            'split_occurrences': sum(len(r['atoms']) > 1 for r in records),
            'split_groups': sum(g['split_occurrences'] > 0 for g in group_summary),
            'groups_distributed_across_categories': sum(g['members_distributed_across_categories'] for g in group_summary),
            'pending_occurrences': sum(bool(r['pending']) for r in records),
            'pending_only_occurrences': sum(not r['atoms'] for r in records),
            'source_battles': len({r['battle_id'] for r in records}),
            'screened_reasons': len(reasons),
            'screened_reasons_without_extracted_evidence': len(set(reasons)-{r['battle_id'] for r in records}),
            'normalized_label_conflicts': len(conflicts),
            'curated_synonym_families': len(family_checks),
            'curated_synonym_conflicts': sum(x['status']=='conflict' for x in family_checks)},
        'decision_levels': dict(Counter(r['decision_level'] for r in records)),
        'old_issue_group_dispositions': dict(dispositions),
        'review_limits': ledger['review_limits'], 'group_summary': group_summary,
        'normalized_label_conflicts': conflicts,
        'synonym_family_checks': family_checks,
        'source_hashes': {str(p.resolve()): digest(p) for p in source_paths}}
    if conflicts or any(x['status']=='conflict' for x in family_checks):
        summary['status'] = 'consistency_conflicts_need_review'
    out.mkdir(parents=True, exist_ok=True)
    (out/'revision.json').write_text(json.dumps(summary, ensure_ascii=False, indent=2)+'\n')
    (out/'atomic_reason_mapping.jsonl').write_text(''.join(json.dumps(r,ensure_ascii=False)+'\n' for r in records))
    (out/'pending_evidence.jsonl').write_text(''.join(json.dumps({**r,'full_reason':reasons[r['battle_id']]['reason']},ensure_ascii=False)+'\n' for r in records if r['pending']))
    def cell(value):
        return str(value).replace('|', '\\|').replace('\n', '<br>')
    pending_lines = ['# 待审证据', '',
        '以下记录存在证据不足或原裁判理由争议。已支持的部分仍保留；待审部分不计作已确认问题。', '',
        '| 证据ID / 标签组 | 原始标签 | 已支持类别 | 待审原因 | 原始引文 |',
        '|---|---|---|---|---|']
    for r in records:
        if r['pending']:
            pending_lines.append('| '+' | '.join(map(cell, [r['id']+' / '+r['group_id'],
                r['original_label'], ', '.join(sorted({a['category_id'] for a in r['atoms']})) or '无',
                r['pending'], r['original_quote']]))+' |')
    (out/'pending_review.md').write_text('\n'.join(pending_lines)+'\n')
    lines = ['# 败因分类修订与证据拆分', '', '由 Codex 直接审阅并编写决策；本轮未调用 DeepSeek 或其他外部模型 API。', '',
             '原有榜单和七类败因统计未改变。以下是新的分类与逐条证据映射，尚未发布新的比例。', '',
             '## 修订后的类别', '', '| ID | 败因名称 | 纳入与边界 |', '|---|---|---|']
    for c in ledger['categories']:
        lines.append(f"| {c['id']} | {c['name']} | {c['definition']} 排除：{c['exclude']} |")
    lines += ['', '## 完整性核对', '', *[f'- {k}: {v}' for k,v in summary['counts'].items()], '',
              '上述计数为原始标签组、逐条证据或拆分项数量，不是对战提及率。', '',
              '## 旧版问题标签处理', '',
              f"旧版 {len(old_issue_groups)} 个问题标签组中，{dispositions['mapped_without_pending']} 组已明确归类且无待审部分，{dispositions['has_pending']} 组保留待审部分。一个组可同时含已确认原子问题与待审部分。", '',
              '## 决策来源层级', '',
              *[f'- {k}: {v} 条证据记录' for k,v in summary['decision_levels'].items()], '',
              'reviewed_default 是目录层面的默认映射；group 是对该组明确修订；original_label / occurrence 是更细的成员或证据决定。它们不等同于重新读取每场完整轨迹。', '',
              '## 修改示例', '']
    for item in ledger.get('examples', []):
        lines.append('- '+item)
    lines += ['', '## 审阅范围与剩余限制', '', *['- '+s for s in ledger['review_limits']], '',
              '## 可追溯文件', '', '- `atomic_reason_mapping.jsonl`：每条原始证据的归属、拆分及修改来源。',
              '- `pending_review.md`：便于阅读的待审记录及逐条原因。',
              '- `pending_evidence.jsonl`：仍需判断的记录和完整裁判理由。',
              '- `revision.json`：旧新分类对照、完整性检查、来源哈希。', '']
    (out/'revision.md').write_text('\n'.join(lines))
    print(json.dumps(summary['counts'],ensure_ascii=False))
    return summary


if __name__ == '__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--base',type=Path,required=True)
    parser.add_argument('--decisions',type=Path,required=True)
    parser.add_argument('--out',type=Path,required=True)
    args=parser.parse_args()
    result = export(args.base,args.decisions,args.out)
    if result['status'] == 'consistency_conflicts_need_review':
        raise SystemExit(2)
