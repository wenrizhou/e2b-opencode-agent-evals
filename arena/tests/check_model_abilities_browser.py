"""Optional Playwright regression for model abilities on both exported pages."""

import argparse
from fractions import Fraction
import json
from pathlib import Path
import re
import sys

from playwright.sync_api import sync_playwright


VIEWPORTS = [(320, 720), (390, 844), (768, 1024), (1440, 1000), (1920, 1080)]


def expected_tracks(data, model):
    strengths, weaknesses, unavailable = [], [], []
    for dimension in data['dimensions']['dimensions']:
        row = next((row for row in dimension['rows']['all'] if row['model'] == model), None)
        if not row:
            unavailable.append(dimension['code'])
            continue
        wins, losses = row['outcomes'][:2]
        if not wins + losses:
            unavailable.append(dimension['code'])
            continue
        rate = Fraction(wins, wins + losses)
        item = dict(code=dimension['code'], dimension=dimension, row=row, rate=rate)
        (strengths if rate > Fraction(1, 2) else weaknesses).append(item)
    strengths.sort(key=lambda item: (-item['rate'], -item['row']['task_count'],
                                    -item['row']['total'], item['code']))
    weaknesses.sort(key=lambda item: (item['rate'], -item['row']['task_count'],
                                     -item['row']['total'], item['code']))
    return strengths, weaknesses, unavailable


def numbers(text):
    return [float(value) for value in re.findall(r'-?\d+(?:\.\d+)?', text.replace(',', ''))]


def assert_values(text, expected, label, tolerance=0.051):
    actual = numbers(text)
    for value in expected:
        assert any(abs(number - value) <= tolerance for number in actual), (label, text, expected)


def assert_summary_count(text, label, count):
    before = rf'{re.escape(label)}\s*[：:]?\s*{count}(?!\d)'
    after = rf'(?<!\d){count}\s*个?\s*{re.escape(label)}'
    assert re.search(before, text) or re.search(after, text), (label, count, text)


def snapshot(page):
    return page.locator('#dim-abilities').evaluate('''root => {
        const items = kind => [...root.querySelectorAll('.dim-ability-track[data-kind="'+kind+'"]')].map(x => ({
            code:x.dataset.category,
            text:x.textContent,
            rate:x.querySelector('.dim-ability-rate')?.textContent,
            evidence:x.querySelector('.dim-ability-evidence')?.textContent,
            more:!!x.closest('#dim-ability-more'),
            visible:!x.closest('#dim-ability-more')||x.closest('#dim-ability-more').open
        }));
        return {
            strengths:items('strength'), weaknesses:items('weakness'),
            summary:root.querySelector('#dim-ability-summary').textContent,
            fields:Object.fromEntries(['rank','rating','ci','rank-range','battles'].map(id => [id,root.querySelector('#dim-ability-'+id).textContent])),
            more:!!root.querySelector('#dim-ability-more'),
            open:!!root.querySelector('#dim-ability-more')?.open
        };
    }''')


def assert_tracks(actual, expected, kind):
    assert [item['code'] for item in actual] == [item['code'] for item in expected], (kind, actual, expected)
    for item, expectation in zip(actual, expected):
        row, dimension = expectation['row'], expectation['dimension']
        assert item['rate'] is not None, item
        assert abs(float(item['rate'].strip().rstrip('%')) - 100 * float(expectation['rate'])) <= 0.050001, item
        evidence = re.sub(r'\s+', '', item['evidence'] or '')
        assert f"{row['total']}场" in evidence, (item, row['total'])
        assert f"{row['task_count']}/{dimension['task_count']}题" in evidence, (item, dimension['code'])
        assert ('样本有限' in evidence) == (row['task_count'] < 3), item
        assert dimension['code'] in item['text'] and dimension['task_direction'] in item['text'], item


def assert_layout(page):
    problems = page.locator('#dim-abilities').evaluate('''root => {
        const problems=[];
        if(document.documentElement.scrollWidth>innerWidth+1)problems.push('document overflow');
        const visible=x=>{
            if(!x.getClientRects().length||getComputedStyle(x).visibility==='hidden')return false;
            for(let d=x.parentElement?.closest('details');d;d=d.parentElement?.closest('details')){
                if(!d.open&&!d.querySelector(':scope > summary')?.contains(x))return false;
            }
            return true;
        };
        for(const x of [root,...root.querySelectorAll('*')]){
            if(!visible(x))continue;
            const r=x.getBoundingClientRect();
            if(r.left < -1 || r.right > innerWidth+1)problems.push('viewport overflow: '+x.className);
        }
        for(const button of root.querySelectorAll('.dim-ability-track')){
            if(!visible(button))continue;
            const rate=button.querySelector('.dim-ability-rate');
            const evidence=button.querySelector('.dim-ability-evidence');
            if(!rate||!evidence)continue;
            const a=rate.getBoundingClientRect(),b=evidence.getBoundingClientRect();
            if(Math.min(a.right,b.right)-Math.max(a.left,b.left)>1&&Math.min(a.bottom,b.bottom)-Math.max(a.top,b.top)>1)problems.push('rate/evidence overlap: '+button.dataset.category);
        }
        return problems;
    }''')
    assert not problems, problems


def check_model(page, data, model):
    page.locator('#dim-ability-model').select_option(model['model'])
    strengths, weaknesses, unavailable = expected_tracks(data, model['model'])
    top_count = min(len(strengths), len(weaknesses) or 5)
    state = snapshot(page)
    assert_tracks(state['strengths'], strengths, 'strength')
    assert_tracks(state['weaknesses'], weaknesses, 'weakness')
    assert all(item['visible'] for item in state['weaknesses'])
    assert sum(not item['more'] for item in state['strengths']) == top_count, state
    assert all(item['visible'] == (index < top_count) for index, item in enumerate(state['strengths'])), state
    assert state['more'] == (len(strengths) > top_count), state
    assert not state['open'], state
    assert_summary_count(state['summary'], '优势', len(strengths))
    assert_summary_count(state['summary'], '待提升', len(weaknesses))
    assert_summary_count(state['summary'], '暂无有效胜率', len(unavailable))
    fields = state['fields']
    assert_values(fields['rank'], [model['rawRank_i'], len(data['models'])], 'rank', tolerance=0)
    assert_values(fields['rating'], [model['r_i']], 'rating')
    assert_values(fields['ci'], [model['r_lower_i'], model['r_upper_i']], 'ci')
    assert_values(fields['rank-range'], [model['bestRank_i'], model['worstRank_i']], 'rank-range', tolerance=0)
    assert_values(fields['battles'], [model['N_vote_i']], 'battles', tolerance=0)
    for item in state['weaknesses']:
        assert item['code'] not in [track['code'] for track in strengths]
    assert_layout(page)
    if state['more']:
        page.locator('#dim-ability-more > summary').click()
        expanded = snapshot(page)
        assert expanded['open'] and all(item['visible'] for item in expanded['strengths'])
        assert_layout(page)
        page.locator('#dim-ability-more > summary').click()
    return dict(model=model['model'], strengths=len(strengths), weaknesses=len(weaknesses),
                unavailable=len(unavailable), shown_strengths=top_count,
                equal_half=sum(item['rate'] == Fraction(1, 2) for item in weaknesses))


def check_empty_states(browser):
    models = [dict(model=model) for model in ('Alpha', 'Beta', 'Gamma')]
    dimensions = []
    for index in range(9):
        rows = []
        for model in models:
            wins, losses, good = 0, 0, 0
            if index < 7 and model['model'] == 'Alpha':
                wins, losses = index + 2, 1
            elif index < 7 and model['model'] == 'Beta':
                wins, losses = (1, 1) if index == 0 else (0, 2)
            elif index == 7:
                good = 1
            decisive, total = wins + losses, wins + losses + good
            value = wins / decisive if decisive else None
            rows.append(dict(model=model['model'], outcomes=[wins, losses, good, 0],
                             wins=wins, losses=losses, decisive=decisive, total=total,
                             decisive_winrate=value, winrate=(wins + .5 * good) / total if total else None,
                             task_count=1 if total else 0, rank_decisive=1 if value is not None else None,
                             rank_half=1 if total else None))
        dimensions.append(dict(code=f'X{index:02}', task_direction='Boundary case', scenario_domain='Fixture',
                               task_count=0 if index == 8 else 1, rows=dict(all=rows, judge=rows)))
    data = dict(models=models, dimensions=dict(version='fixture', dimensions=dimensions),
                metadata=dict(engine_config=dict(significance_level=.1)))
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from export_html import dimension_section
    snippet = dimension_section(data)
    packet = json.dumps(data).replace('<', '\\u003c')
    results = []
    for width in (390, 1440):
        page = browser.new_page(viewport=dict(width=width, height=900))
        errors = []
        page.on('pageerror', lambda error: errors.append(str(error)))
        page.set_content(f'<html><body><script id="data" type="application/json">{packet}</script>{snippet}</body></html>')
        page.wait_for_selector('#dim-ability-model')
        assert page.locator('#dim-ability-model').input_value() == 'Alpha', 'no new model should fall back to first'
        state = snapshot(page)
        assert len(state['strengths']) == 7 and not state['weaknesses']
        assert sum(not item['more'] for item in state['strengths']) == 5
        assert state['more'] and not state['open']
        assert all(value == 'NA' for key, value in state['fields'].items() if key != 'rank-range')
        assert 'NA' in state['fields']['rank-range']
        assert page.locator('#dim-ability-ci-label').inner_text().startswith('90%')
        assert_summary_count(state['summary'], '暂无有效胜率', 2)
        assert_layout(page)
        page.locator('#dim-ability-model').select_option('Beta')
        state = snapshot(page)
        assert not state['strengths'] and len(state['weaknesses']) == 7 and not state['more']
        assert state['weaknesses'][-1]['code'] == 'X00', 'exactly 50% must remain a weakness'
        page.locator('#dim-ability-model').select_option('Gamma')
        state = snapshot(page)
        assert not state['strengths'] and not state['weaknesses'] and not state['more']
        assert_summary_count(state['summary'], '暂无有效胜率', 9)
        assert_layout(page)
        assert not errors, errors
        results.append(dict(width=width, top_five=True, missing_ratings=True, no_strengths=True,
                            no_decisive_results=True, page_errors=errors))
        page.close()
    return results


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--leaderboard', type=Path)
    parser.add_argument('--report', type=Path)
    parser.add_argument('--url', help='running server base URL; checks / and /report.html')
    parser.add_argument('--chromium', help='existing Chromium executable; never downloads a browser')
    parser.add_argument('--screenshots', type=Path, required=True)
    args = parser.parse_args()
    if not args.url and not (args.leaderboard and args.report):
        parser.error('provide --url or both --leaderboard and --report')
    args.screenshots.mkdir(parents=True, exist_ok=True)
    results = []
    with sync_playwright() as p:
        options = dict(headless=True, args=['--no-sandbox', '--disable-dev-shm-usage'])
        if args.chromium:
            options['executable_path'] = args.chromium
        browser = p.chromium.launch(**options)
        for kind, path, route in [('leaderboard', args.leaderboard, '/'), ('report', args.report, '/report.html')]:
            for width, height in VIEWPORTS:
                page = browser.new_page(viewport=dict(width=width, height=height))
                errors = []
                page.on('pageerror', lambda error: errors.append(str(error)))
                page.goto(args.url.rstrip('/') + route if args.url else path.resolve().as_uri())
                page.wait_for_selector('#dim-ability-model')
                page.evaluate('document.fonts.ready')
                data = json.loads(page.locator('#data, #report-data').first.text_content())
                models = data['models']
                default = next((model for model in models if model.get('is_new')), models[0])
                assert page.locator('#dim-ability-model').input_value() == default['model']
                assert page.locator('#dim-ability-model option').count() == len(models)
                assert page.locator('#dim-source').input_value() == 'judge'
                checked = [check_model(page, data, model) for model in models]
                assert sum(item['equal_half'] for item in checked) > 0, 'dataset must exercise exactly 50%'
                page.locator('#dim-ability-model').select_option(default['model'])
                before = snapshot(page)
                page.locator('#dim-source').select_option('judge')
                page.locator('#dim-metric').select_option('half')
                assert snapshot(page) == before, 'dimension filters changed fixed ability statistics'
                target = page.locator('#dim-abilities .dim-ability-track:visible').first
                code = target.get_attribute('data-category')
                target.click()
                assert page.locator('#dim-source').input_value() == 'all'
                assert page.locator('#dim-metric').input_value() == 'decisive'
                assert page.locator('#dim-category').input_value() == code
                assert snapshot(page) == before, 'track navigation changed ability statistics'
                if page.locator('#dim-ability-more').count():
                    page.locator('#dim-ability-more > summary').click()
                    other = next(model for model in models if model['model'] != default['model'])
                    page.locator('#dim-ability-model').select_option(other['model'])
                    page.locator('#dim-ability-model').select_option(default['model'])
                    assert not snapshot(page)['open'], 'switching model did not reset expansion'
                assert_layout(page)
                page.locator('#dim-abilities').evaluate('x=>window.scrollTo({top:x.getBoundingClientRect().top+scrollY-70,behavior:"instant"})')
                page.screenshot(path=str(args.screenshots / f'{kind}-abilities-{width}.png'))
                assert not errors, errors
                results.append(dict(page=kind, width=width, models=checked, page_errors=errors, overflow=False))
                page.close()
        fixtures = check_empty_states(browser)
        browser.close()
    output = dict(pages=results, fixtures=fixtures)
    (args.screenshots / 'checks.json').write_text(json.dumps(output, ensure_ascii=False, indent=2) + '\n')
    print(json.dumps(output, ensure_ascii=False))


if __name__ == '__main__':
    main()
