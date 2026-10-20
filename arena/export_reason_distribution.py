#!/usr/bin/env python3
"""Export completed loss-reason metrics as a cross-model HTML table, CSV and Markdown."""
from __future__ import annotations

import argparse
import csv
from html import escape
import io
import json
from pathlib import Path

from build_leaderboard import atomic_text


def pct(value):
    return 'NA' if value is None else f'{value:.1%}'


def export(metrics_path: Path, out: Path):
    metrics=json.loads(metrics_path.read_text())
    labels=metrics['category_labels']
    models=metrics['models']
    provenance=metrics['provenance']['loss_reasons']
    reasons={name:row['loss_reasons'] for name,row in models.items()}
    if any(r['pending'] or r['status']!='complete' for r in reasons.values()):
        raise ValueError('classifications must be complete before exporting the distribution')
    if any(set(r['categories'])!=set(labels) for r in reasons.values()):
        raise ValueError('model categories do not match the taxonomy')
    valid=sum(r['valid_reasons'] for r in reasons.values())
    baseline={key:sum(r['categories'][key]['count'] for r in reasons.values())/valid if valid else None
              for key in labels}
    # Verify the supplied rates against their displayed numerator and denominator.
    for r in reasons.values():
        for key,c in r['categories'].items():
            expected=c['count']/r['valid_reasons'] if r['valid_reasons'] else None
            if c['rate']!=expected or c['baseline']!=baseline[key]:
                raise ValueError('rate or weighted baseline disagrees with saved counts')
    out.mkdir(parents=True,exist_ok=True)
    csv_file=io.StringIO(newline='')
    writer=csv.writer(csv_file)
    writer.writerow(['model','category_id','category','mentions','valid_loss_reasons','mention_rate','pooled_baseline','relative_lift'])
    for name,r in reasons.items():
        for key,label in labels.items():
            c=r['categories'][key]
            writer.writerow([name,key,label,c['count'],r['valid_reasons'],c['rate'],c['baseline'],c['lift']])
    atomic_text(out/'reason_distribution.csv',csv_file.getvalue())

    names=list(reasons)
    md=[f'# {len(labels)}类败因分布','',f"裁判：{provenance['judge_model']}；分类版本：{provenance['taxonomy_version']}。",
        '',f"已分类 {sum(r['matched_reasons'] for r in reasons.values())} 条理由；有效理由 {valid} 条。",
        '', '提及率 = 该类提及的有效败局数 / 该模型有效败局理由数；同场同类只计一次，一场可涉及多类。',
        '这是裁判理由的提及分布，不是实际任务缺陷发生率。', '',
        '| 模型 | 已分类 | 有效理由（分母） | 无效理由 | 有效但无确定标签 |',
        '| --- | ---: | ---: | ---: | ---: |']
    for name,r in reasons.items():
        md.append(f"| {name} | {r['matched_reasons']} | {r['valid_reasons']} | {r['invalid_reasons']} | {r['valid_without_mentions']} |")
    md+=['','每格为“提及率（提及数 / 有效理由数）”。','',
         '| 标签 | '+' | '.join(names)+' | 整体基准 |',
         '| --- | '+' | '.join(['---:']*(len(names)+1))+' |']
    table=[]
    for key,label in labels.items():
        values=[];cells=[]
        for name,r in reasons.items():
            c=r['categories'][key];rate=c['rate']
            values.append(f"{pct(rate)}（{c['count']}/{r['valid_reasons']}）")
            alpha=0.04+0.80*(rate or 0)
            cells.append(f'<td style="background:rgba(13,148,136,{alpha:.3f})"><strong>{pct(rate)}</strong>'
                         f'<span>{c["count"]} / {r["valid_reasons"]}</span></td>')
        md.append(f"| {key} {label} | "+' | '.join(values)+f' | {pct(baseline[key])} |')
        table.append(f'<tr><th scope="row"><small>{escape(key)}</small>{escape(label)}</th>'+''.join(cells)
                     +f'<td class="baseline">{pct(baseline[key])}</td></tr>')
    md+=['','## 各模型最常被提及的败因','']
    cards=[]
    for name,r in reasons.items():
        ordered=sorted(labels,key=lambda k:-r['categories'][k]['count'])
        # Include ties at third place rather than implying an arbitrary ordering.
        cutoff=r['categories'][ordered[min(2,len(ordered)-1)]]['count']
        top=[k for k in ordered if r['categories'][k]['count']>=cutoff and r['categories'][k]['count']>0]
        md.append(f"- **{name}**："+'；'.join(f"{labels[k]} {pct(r['categories'][k]['rate'])}（{r['categories'][k]['count']}/{r['valid_reasons']}）" for k in top)+'。')
        items=''.join(f'<li><span>{escape(labels[k])}</span><b>{pct(r["categories"][k]["rate"])}</b></li>' for k in top)
        cards.append(f'<article><h3>{escape(name)}</h3><p>有效败局理由 {r["valid_reasons"]} 条</p><ol>{items}</ol></article>')
    md+=['','整体基准按所有模型的有效败局理由数加权。同一任务可能参与多场对战，比例不代表独立任务样本；空标签不等于没有缺陷。',
         '',f'数据：{metrics_path.resolve()}',f"提示词 SHA-256：{provenance['prompt_sha256']}",
         f"理由来源 SHA-256：{provenance['reason_source_sha256']}"]
    atomic_text(out/'reason_distribution.md','\n'.join(md)+'\n')

    coverage=''.join(f'<tr><th>{escape(name)}</th><td>{r["matched_reasons"]}</td><td>{r["valid_reasons"]}</td>'
                     f'<td>{r["invalid_reasons"]}</td><td>{r["valid_without_mentions"]}</td></tr>' for name,r in reasons.items())
    definitions=''.join(f'<dt>{escape(c["id"])} · {escape(c["name"])}</dt><dd>{escape(c["definition"])}<br>'
                        f'<span>{escape(c["exclude"])}</span></dd>' for c in metrics['reason_taxonomy']['categories'])
    header=''.join(f'<th scope="col">{escape(name)}</th>' for name in names)
    classified=sum(r['matched_reasons'] for r in reasons.values())
    html=f'''<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{len(names)}个模型 · {len(labels)}类败因分布</title><style>
:root{{color-scheme:light;font-family:system-ui,-apple-system,"Segoe UI",sans-serif;color:#182b37;background:#f3f6f7}}
*{{box-sizing:border-box}}body{{margin:0}}main{{max-width:1600px;margin:auto;padding:36px 24px 60px}}
.eyebrow{{color:#0f766e;font-size:13px;font-weight:700;letter-spacing:.1em}}h1{{font-size:32px;margin:10px 0}}h2{{font-size:21px;margin:32px 0 14px}}
.intro,p{{color:#536572;line-height:1.7}}.stats{{display:flex;flex-wrap:wrap;gap:12px;margin:24px 0}}
.stat{{background:#fff;border:1px solid #dbe5e8;border-radius:12px;padding:14px 22px;min-width:160px}}.stat b{{font-size:28px;display:block}}.stat span{{font-size:13px;color:#536572}}
.scroll{{overflow:auto;background:white;border:1px solid #dbe5e8;border-radius:12px}}table{{border-collapse:separate;border-spacing:0;width:100%;font-variant-numeric:tabular-nums}}
th,td{{padding:13px 10px;border-bottom:1px solid #e7edef;text-align:center;font-size:13px;line-height:1.5}}thead th{{background:#f7f9fa;min-width:125px}}
tbody th{{text-align:left;min-width:265px;background:#fff;position:sticky;left:0;z-index:1;font-weight:600}}tbody th small{{display:inline-block;color:#647987;font-weight:400;width:34px}}
td strong{{font-size:16px}}td span{{display:block;font-size:11px;color:#405a65;margin-top:3px}}.baseline{{background:#f7f9fa;font-weight:600}}tr:last-child>*{{border-bottom:0}}
.note{{font-size:13px;color:#536572;line-height:1.8}}.cards{{display:grid;grid-template-columns:repeat(auto-fit,minmax(310px,1fr));gap:14px}}
article{{background:white;border:1px solid #dbe5e8;border-radius:12px;padding:20px}}h3{{font-size:16px;margin:0}}article p{{font-size:12px;margin:6px 0 14px}}
ol{{list-style:none;padding:0;margin:0}}li{{display:flex;justify-content:space-between;gap:12px;font-size:13px;line-height:1.6;margin:8px 0}}li b{{color:#0f766e;white-space:nowrap}}
details{{margin-top:24px;background:white;border:1px solid #dbe5e8;border-radius:12px;padding:18px}}summary{{cursor:pointer;font-weight:600}}dt{{font-weight:600;margin-top:18px}}dd{{margin:7px 0;color:#465d6b;line-height:1.8;font-size:14px}}dd span{{color:#6b7d87}}footer{{font-size:12px;color:#687b85;line-height:1.8;overflow-wrap:anywhere;margin-top:28px}}
@media(max-width:600px){{main{{padding:24px 12px}}h1{{font-size:26px}}tbody th{{min-width:205px}}}}
</style></head><body><main>
<div class="eyebrow">AGENT ARENA · 裁判理由分析</div><h1>{len(names)}个模型 · {len(labels)}类败因分布</h1>
<p class="intro">使用 {escape(provenance['judge_model'])} 逐场分类已有裁判理由。只统计明确针对败方的问题；同场同类只计一次，一场可以命中多个类别。</p>
<div class="stats"><div class="stat"><b>{len(names)}</b><span>模型</span></div><div class="stat"><b>{len(labels)}</b><span>固定败因类别</span></div>
<div class="stat"><b>{classified:,}</b><span>已分类理由</span></div><div class="stat"><b>{valid:,}</b><span>有效败局理由</span></div><div class="stat"><b>0</b><span>待处理</span></div></div>
<h2>跨模型提及率</h2><p class="note">提及率 = 该类提及的有效败局数 ÷ 该模型有效败局理由数。每格显示比例及“提及数 / 分母”；颜色深浅统一对应提及率。整体基准按有效理由数加权。</p>
<div class="scroll"><table><thead><tr><th scope="col">败因标签</th>{header}<th scope="col">整体基准</th></tr></thead><tbody>{''.join(table)}</tbody></table></div>
<p class="note">这是裁判理由的提及分布，不是实际任务缺陷发生率。不同模型败局和对手构成不同；同一任务可能参与多场对战。多标签比例之和可能超过100%。</p>
<h2>各模型最常被提及的败因</h2><div class="cards">{''.join(cards)}</div>
<h2>统计分母与覆盖</h2><div class="scroll"><table><thead><tr><th>模型</th><th>已分类</th><th>有效理由（分母）</th><th>无效理由</th><th>有效但无确定标签</th></tr></thead><tbody>{coverage}</tbody></table></div>
<p class="note">无实质分析的理由不进入分母。有实质分析但未提取到确定类别的理由保留在分母；空标签不等于没有缺陷。不确定的片段略过，同一理由中其他明确问题照常统计。</p>
<details><summary>查看{len(labels)}类标签的定义与边界</summary><dl>{definitions}</dl></details>
<footer>分类版本：{escape(provenance['taxonomy_version'])}<br>数据生成时间：{escape(metrics['generated_at'])}<br>
提示词 SHA-256：{escape(provenance['prompt_sha256'])}<br>输入理由 SHA-256：{escape(provenance['reason_source_sha256'])}</footer>
</main></body></html>'''
    atomic_text(out/'reason_distribution.html',html)
    return dict(classified=classified,valid=valid,models=len(names),categories=len(labels),
                html=str((out/'reason_distribution.html').resolve()))


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--metrics',required=True,type=Path)
    parser.add_argument('--out',required=True,type=Path)
    args=parser.parse_args()
    print(json.dumps(export(args.metrics,args.out),ensure_ascii=False))


if __name__=='__main__':main()
