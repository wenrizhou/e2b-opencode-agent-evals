"""Evidence-bound Chinese interpretation of task-dimension battle statistics."""

from datetime import datetime, timezone
import fcntl
import json
import os
from pathlib import Path
import re

from build_leaderboard import atomic_text
from category_report_writer import call_messages, credentials
from postprocess_leaderboard import digest, dumps, safe


PROMPT = Path(__file__).parent / 'prompts' / 'zh' / 'model_report_dimensions_v1.md'
RETRY_FEEDBACK = (
    '\n\n校验反馈：上次输出未通过 JSON 或逐字引用校验。请重新生成 JSON，'
    '只引用给定证据中完整连续的原文，正确填写证据 ID，不得改写数字、标点和空白。'
    '引用尽量控制在 80 个字符以内。'
)
RULES = (
    '二级任务分类用于分组题目，不是败因标签。每场对战等权；同一道题的多场对战不是多道独立题目。\n'
    '默认 all 范围包含模型裁判判定与已有程序分流；judge 范围仅包含模型裁判的判定。'
    '这些结果不属于人工评审。judge 仅用于补充对照，主体结论使用 all 范围的排除平局胜率与名次。\n'
    '排除平局胜率=胜/(胜+负)，排除平局名次按此比例排序；平局折半胜率=(胜+0.5*平局)/总场数。'
    '双方都好与双方都不好均计为平局。分母为零时为 NA，不是 0%，不能推断能力弱。'
    '并列名次不代表可区分优劣；有胜负对战的覆盖不同于所有对战的覆盖。\n'
    '题目覆盖是模型在该维度参与对战的去重题目数/该维度总题目数；对手数是参与对战的不同对手数。'
    '一个维度只有 1—2 道题时，只能描述本次观察，不能据此推断稳定的泛化能力或显著差异。'
    '总体 BT 分数不在分维度胜率中重新拟合。'
)


def _rate(value):
    return 'NA' if value is None else f'{100 * value:.1f}%'


def _rank(value):
    return 'NA' if value is None else str(value)


def _focus_short_quotes(dimension, focus_model):
    label = dimension['code'] + ' ' + dimension['task_direction']
    all_row = next(row for row in dimension['rows']['all'] if row['model'] == focus_model)
    judge_row = next(row for row in dimension['rows']['judge'] if row['model'] == focus_model)
    return [
        f"{label}：目标模型排除平局胜率{_rate(all_row['decisive_winrate'])}，名次{_rank(all_row['rank_decisive'])}。",
        f"{label}：共{dimension['task_count']}道题，目标模型覆盖{all_row['task_count']}题，"
        f"参与{all_row['total']}场，对手{len(all_row['opponents'])}个。",
        f"{label}：仅模型裁判范围下，目标模型排除平局胜率{_rate(judge_row['decisive_winrate'])}，"
        f"名次{_rank(judge_row['rank_decisive'])}。",
    ]


def dimension_evidence(data):
    """Render every model in every dimension; never silently trim evidence."""
    dimensions = data['dimensions']
    evidence = [dict(id='dimension_rules', text=RULES)]
    ids = set()
    for dimension in dimensions['dimensions']:
        evidence_id = 'dimension:' + dimension['code']
        if evidence_id in ids:
            raise ValueError('duplicate dimension evidence ID')
        ids.add(evidence_id)
        lines = _focus_short_quotes(dimension, data['focus_model'])
        lines.append(f"分类：{dimension['code']} {dimension['scenario_domain']}／{dimension['task_direction']}；"
                     f"题目数={dimension['task_count']}；题目ID={','.join(dimension['task_ids']) or '无'}。")
        for scope in ('all', 'judge'):
            lines.append('范围=' + scope + ('（模型裁判与程序分流）' if scope == 'all' else '（仅模型裁判）'))
            for row in dimension['rows'][scope]:
                outcomes = row['outcomes']
                lines.append(
                    f"模型={row['model']}；排除平局名次={_rank(row['rank_decisive'])}；"
                    f"排除平局胜率={_rate(row['decisive_winrate'])}；"
                    f"胜={outcomes[0]}，负={outcomes[1]}，双方都好={outcomes[2]}，双方都不好={outcomes[3]}；"
                    f"对战={row['total']}；平局折半名次={_rank(row['rank_half'])}；"
                    f"平局折半胜率={_rate(row['winrate'])}；"
                    f"题目覆盖={row['task_count']}/{dimension['task_count']}；对手数={len(row['opponents'])}。"
                )
        evidence.append(dict(id=evidence_id, text='\n'.join(lines)))
    return safe(evidence)


def dimension_quote_candidates(evidence):
    """Supply existing literal sentences, with broad dimension coverage first."""
    dimensions = [item for item in evidence if item['id'].startswith('dimension:')]
    candidates = []
    for index in range(3):
        for item in dimensions:
            line = item['text'].splitlines()[index]
            if len(line) <= 100:
                candidates.append(dict(id=item['id'], quote=line))
            if len(candidates) == 60:
                return candidates
    return candidates


def validate_dimension_analysis(answer, evidence):
    if not isinstance(answer, dict):
        raise ValueError('invalid dimension analysis text')
    text = answer.get('text')
    if not isinstance(text, str) or not text.strip() or len(text) > 3000:
        raise ValueError('invalid dimension analysis text')
    references = answer.get('evidence')
    if not isinstance(references, list) or not 1 <= len(references) <= 40:
        raise ValueError('dimension analysis requires evidence')
    allowed = {item['id']: item['text'] for item in evidence}
    checked = []
    for reference in references:
        if not isinstance(reference, dict):
            raise ValueError('dimension evidence quote is not verbatim')
        key, quote = reference.get('id'), reference.get('quote')
        if (not isinstance(key, str) or key not in allowed or not isinstance(quote, str)
                or not quote.strip() or len(quote) > 1200 or quote not in allowed[key]):
            raise ValueError('dimension evidence quote is not verbatim')
        checked.append(dict(id=key, quote=quote))
    if not any(ref['id'].startswith('dimension:') for ref in checked):
        raise ValueError('dimension analysis requires dimension evidence')
    return dict(text=text.strip(), evidence=checked)


def write_dimension_analysis(data, cache, cfg, *, run=False, env_files=(), judge=None):
    """Reuse validated exact-input analyses; append attempts only when requested."""
    evidence = dimension_evidence(data)
    template = PROMPT.read_text(encoding='utf-8')
    prompt = template + '\n\n' + dumps(safe(dict(
        focus_model=data['focus_model'], classification_version=data['dimensions']['version'], evidence=evidence)))
    if len(prompt) > 180000:
        raise ValueError('dimension analysis evidence exceeds max_input_chars; no silent truncation')
    identity = dict(model=cfg['model'], api_type='anthropic_messages',
                    endpoint_sha256=digest(cfg['endpoint'].encode()), max_tokens=cfg['max_tokens'],
                    anthropic_version=cfg['anthropic_version'])
    prompt_sha256 = digest(prompt.encode())
    cache = Path(cache)
    cache.mkdir(parents=True, exist_ok=True)
    writer_path = cache / 'writer.json'
    archive = cache / 'analyses.jsonl'
    result, attempts, last_error = None, 0, None
    with (cache / '.lock').open('a') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ValueError('dimension analysis cache is already in use') from None
        if writer_path.exists():
            if json.loads(writer_path.read_text(encoding='utf-8')) != identity:
                raise ValueError('dimension writer settings changed; use a new analysis cache')
        elif archive.exists():
            raise ValueError('dimension cache lacks writer provenance; use a new analysis cache')
        else:
            atomic_text(writer_path, dumps(identity) + '\n')
        if archive.exists():
            for line in archive.read_text(encoding='utf-8').splitlines():
                row = json.loads(line)
                if row.get('prompt_sha256') != prompt_sha256 or row.get('model') != cfg['model']:
                    continue
                if row.get('status') == 'ok':
                    result = validate_dimension_analysis(row['result'], evidence)
                elif row.get('status') == 'error':
                    last_error = row.get('error_code', 'previous attempt failed')
        atomic_text(cache / 'dimension_plan.json', dumps(safe(dict(
            prompt_sha256=prompt_sha256, prompt_template_sha256=digest(template.encode()),
            writer=identity, focus_model=data['focus_model'], evidence=evidence, prompt=prompt))) + '\n')
        if run and result is None:
            if judge is None:
                api_key = credentials(cfg, env_files)
                judge = lambda text: call_messages(text, cfg=cfg, api_key=api_key)
            with archive.open('a', encoding='utf-8') as stream:
                for _ in range(2):
                    actual_prompt = prompt
                    if last_error:
                        actual_prompt += RETRY_FEEDBACK + '\n以下候选全部来自证据原文，可直接复制完整条目：\n'
                        actual_prompt += dumps(dimension_quote_candidates(evidence))
                    record = dict(model=cfg['model'], prompt_sha256=prompt_sha256,
                                  request_prompt_sha256=digest(actual_prompt.encode()),
                                  created_at=datetime.now(timezone.utc).isoformat())
                    stage = 'request'
                    try:
                        response = judge(actual_prompt)
                        record['usage'] = safe(response.get('usage'))
                        stage = 'parse'
                        content = re.sub(r'^\s*```(?:json)?\s*|\s*```\s*$', '', response['content']).strip()
                        answer = json.loads(content)
                        stage = 'redaction'
                        answer = safe(answer)
                        stage = 'validation'
                        result = validate_dimension_analysis(answer, evidence)
                        record.update(status='ok', result=result)
                    except Exception as exc:
                        codes = {'invalid dimension analysis text', 'dimension analysis requires evidence',
                                 'dimension evidence quote is not verbatim',
                                 'dimension analysis requires dimension evidence'}
                        last_error = str(exc) if stage == 'validation' and str(exc) in codes else stage + ' failed'
                        record.update(status='error', error_stage=stage, error_code=last_error,
                                      error_type=type(exc).__name__)
                    stream.write(dumps(safe(record)) + '\n')
                    stream.flush()
                    os.fsync(stream.fileno())
                    attempts += 1
                    print(f"Report dimension analysis: {record['status']}", flush=True)
                    if result is not None:
                        break
    data['dimension_analysis'] = dict(status='complete' if result is not None else 'pending',
        model=cfg['model'], api_type='anthropic_messages', text=result['text'] if result else '',
        evidence=result['evidence'] if result else [], new_analysis_jobs=attempts,
        endpoint_sha256=identity['endpoint_sha256'], prompt_sha256=prompt_sha256,
        prompt_template_sha256=digest(template.encode()), classification_version=data['dimensions']['version'],
        note='Dimension interpretation only; battle results and rankings unchanged. '
             'Literal quote validation does not establish semantic correctness.')
    if result is None and last_error:
        data['dimension_analysis']['last_error'] = last_error
    return result is not None
