"""Evidence and validation for the first report stage on task-track abilities."""

from fractions import Fraction
from pathlib import Path

from postprocess_leaderboard import digest, dumps, safe


PROMPT = Path(__file__).parent / 'prompts' / 'zh' / 'model_report_track_v1.md'
RULES = (
    '赛道是二级任务分类，不是16类裁判败因。能力解读固定使用全部已计分对战，含LLM裁判与超时失败分流。\n'
    '排除平局胜率=胜/(胜+负)；双方都好和双方都不好均为平局。分母为零时为NA，不能当成0%。\n'
    '优势赛道的原始胜率严格高于50%，待提升赛道的原始胜率低于或等于50%；先按精确胜负数分类，'
    '不是按四舍五入后的显示值分类。这是本次对战的描述性分组，不是稳定能力或显著性结论。\n'
    '每场对战等权；同一道题对多个对手的对战不是多道独立题目。题目覆盖是该模型参与已计分对战的'
    '去重题目数/赛道题目总数。不同模型的题目和对手覆盖可能不同，不能当作完全等条件的比较。\n'
    '只有1—2道题的赛道只能描述本次观察；高胜率不证明泛化能力，低胜率不证明稳定缺陷。'
    '并列名次不能区分优劣。未提供逐场轨迹的统计不支持推断具体行为或失败原因。\n'
    '输入超限、产物采集失败等未计分运行错误仍在模型体检中，不会因选用全部来源而自动计为败场。'
    '运行完成不等于交付正确；程序分流不等于LLM裁判。不得改写现有胜负、指标标签、赛道统计或BT评分。'
)


def _rate(value):
    return 'NA' if value is None else f'{100 * value:.1f}%'


def _row(dimension, focus_model):
    rows = [row for row in dimension['rows']['all'] if row['model'] == focus_model]
    if len(rows) != 1:
        raise ValueError('track statistics require exactly one focus-model row per track')
    return rows[0]


def _group(row):
    wins, losses = row['outcomes'][:2]
    if not wins + losses:
        return 'unavailable'
    return 'strengths' if wins > losses else 'weaknesses'


def track_context(data):
    """Order candidates by coverage before strength or weakness extremes."""
    focus = data['focus_model']
    groups = dict(strengths=[], weaknesses=[], unavailable=[])
    for dimension in data['dimensions']['dimensions']:
        row = _row(dimension, focus)
        wins, losses = row['outcomes'][:2]
        groups[_group(row)].append(dict(
            code=dimension['code'], label=dimension['task_direction'],
            task_count=row['task_count'], task_total=dimension['task_count'],
            total=row['total'], decisive=wins + losses,
            opponents=len(row['opponents']), wins=wins, losses=losses,
            small_sample=row['task_count'] < 3,
        ))
    for group in ('strengths', 'weaknesses'):
        groups[group].sort(key=lambda item: (
            -item['task_count'], -item['decisive'], -item['opponents'],
            (-1 if group == 'strengths' else 1) * Fraction(item['wins'], item['decisive']),
            item['code'],
        ))
    return dict(focus_model=focus, classification_version=data['dimensions']['version'],
                source='all', metric='decisive', groups=groups,
                representative_policy='Coverage first; choose two or three per nonempty group when available; '
                                      'use fewer when evidence is limited; one- or two-task observations are not stable abilities.')


def track_evidence(data):
    """Keep all eight-model track statistics, with short verbatim focus facts."""
    context = track_context(data)
    focus = data['focus_model']
    groups = context['groups']
    overview = (
        f"目标模型：{focus}。分类版本：{data['dimensions']['version']}。\n"
        f"全部已计分对战（含超时失败分流）：优势{len(groups['strengths'])}个赛道，"
        f"待提升{len(groups['weaknesses'])}个赛道，暂无有效胜率{len(groups['unavailable'])}个赛道。\n"
        '候选按题目覆盖数、有效胜负场数、对手数优先排序，再比较同组胜率；并非随机抽样。'
    )
    evidence = [dict(id='track_rules', text=RULES), dict(id='track_overview', text=overview)]
    seen = set()
    for dimension in data['dimensions']['dimensions']:
        key = 'dimension:' + dimension['code']
        if key in seen:
            raise ValueError('duplicate track evidence ID')
        seen.add(key)
        focus_row = _row(dimension, focus)
        label = dimension['code'] + ' ' + dimension['task_direction']
        wins, losses, good, bad = focus_row['outcomes']
        rate = wins / (wins + losses) if wins + losses else None
        rank = focus_row['rank_decisive']
        lines = [
            f"{label}：目标模型排除平局胜率{_rate(rate)}，名次{rank if rank is not None else 'NA'}。",
            f"{label}：目标模型覆盖{focus_row['task_count']}/{dimension['task_count']}题，"
            f"参与{focus_row['total']}场，胜{wins}场、负{losses}场。",
            f"{label}：目标模型LLM裁判{focus_row['source_counts'].get('judge', 0)}场，"
            f"超时失败分流{focus_row['source_counts'].get('failure_routing', 0)}场。",
            f"{label}：目标模型双方都好{good}场，双方都不好{bad}场，"
            f"对手{len(focus_row['opponents'])}个。",
            f"分类：{dimension['scenario_domain']}／{dimension['task_direction']}；"
            f"题目ID：{','.join(dimension['task_ids']) or '无'}。",
            '范围：全部已计分对战（含超时失败分流）。',
        ]
        for row in dimension['rows']['all']:
            w, l, g, b = row['outcomes']
            value = w / (w + l) if w + l else None
            place = row['rank_decisive']
            lines.append(
                f"模型={row['model']}；排除平局胜率={_rate(value)}；"
                f"名次={place if place is not None else 'NA'}；胜={w}，负={l}，"
                f"双方都好={g}，双方都不好={b}；对战={row['total']}；"
                f"题目覆盖={row['task_count']}/{dimension['task_count']}；"
                f"对手数={len(row['opponents'])}；LLM裁判={row['source_counts'].get('judge', 0)}；"
                f"超时失败分流={row['source_counts'].get('failure_routing', 0)}。"
            )
        evidence.append(dict(id=key, text='\n'.join(lines)))
    return safe(evidence)


def track_analysis_job(data, max_chars=180000):
    context = track_context(data)
    evidence = track_evidence(data)
    prompt = PROMPT.read_text(encoding='utf-8') + '\n\n' + dumps(safe(dict(context=context, evidence=evidence)))
    if len(prompt) > max_chars:
        raise ValueError('track analysis evidence exceeds max_input_chars; no silent truncation')
    return dict(id='track', kind='track', prompt=prompt, prompt_sha256=digest(prompt.encode()),
                evidence=evidence, track_groups={key: [item['code'] for item in values]
                                                for key, values in context['groups'].items()})


def validate_track_analysis(answer, job):
    if not isinstance(answer, dict):
        raise ValueError('invalid analysis text')
    text = answer.get('text')
    if not isinstance(text, str) or not text.strip() or len(text) > 6000:
        raise ValueError('invalid analysis text')
    refs = answer.get('evidence')
    if not isinstance(refs, list) or not 1 <= len(refs) <= 40:
        raise ValueError('analysis claim requires evidence')
    allowed = {item['id']: item['text'] for item in job['evidence']}
    checked = []
    for ref in refs:
        if not isinstance(ref, dict):
            raise ValueError('analysis evidence quote is not verbatim')
        key, quote = ref.get('id'), ref.get('quote')
        if (not isinstance(key, str) or key not in allowed or not isinstance(quote, str)
                or not quote.strip() or len(quote) > 1200 or quote not in allowed[key]):
            raise ValueError('analysis evidence quote is not verbatim')
        checked.append(dict(id=key, quote=quote))
    cited = {ref['id'] for ref in checked}
    for group in ('strengths', 'weaknesses'):
        codes = job['track_groups'][group]
        if codes and not any('dimension:' + code in cited for code in codes):
            raise ValueError('track analysis requires evidence from each available ability group')
    if not any(job['track_groups'][group] for group in ('strengths', 'weaknesses')):
        if not cited & {'track_rules', 'track_overview'}:
            raise ValueError('track analysis requires rules or overview when all rates are unavailable')
    return dict(text=text.strip(), evidence=checked)
