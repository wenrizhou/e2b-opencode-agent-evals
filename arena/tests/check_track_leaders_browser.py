"""Optional browser regression for secondary-category representative models."""

import argparse
import json
import re
from fractions import Fraction
from pathlib import Path

from playwright.sync_api import sync_playwright


def leaders_from_outcomes(dimensions, metric):
    """Calculate leaders independently of the exported ranks and float rates."""
    leaders = {}
    tied = 0
    eligible_categories = 0
    for dimension in dimensions:
        if not dimension['task_count']:
            continue
        eligible = []
        for row in dimension['rows']['all']:
            wins, losses, good, bad = row['outcomes']
            numerator, denominator = (wins, wins + losses)
            if metric == 'half':
                numerator, denominator = 2 * wins + good + bad, 2 * sum(row['outcomes'])
            expected_rate = Fraction(numerator, denominator) if denominator else None
            rate = row['winrate' if metric == 'half' else 'decisive_winrate']
            assert (rate is None) == (expected_rate is None), row
            if expected_rate is not None:
                assert abs(rate - float(expected_rate)) < 1e-12, row
            if row['task_count'] and expected_rate is not None:
                eligible.append((row, expected_rate))
        if not eligible:
            continue
        eligible_categories += 1
        highest = max(rate for _, rate in eligible)
        winners = [(row, rate) for row, rate in eligible if rate == highest]
        assert {row['model'] for row, _ in winners} == {
            row['model'] for row in dimension['rows']['all']
            if row['rank_' + metric] == 1
            and row['task_count']
            and row['winrate' if metric == 'half' else 'decisive_winrate'] is not None
        }, (dimension['code'], metric)
        tied += len(winners) > 1
        for row, rate in winners:
            leaders.setdefault(row['model'], {})[dimension['code']] = {
                'rate': float(rate),
                'routed': row.get('source_counts', {}).get('failure_routing', 0),
            }
    return leaders, eligible_categories, tied


def card_snapshot(page):
    return page.locator('#dim-leader-cards .dim-leader-card').evaluate_all('''cards => cards.map(card => ({
        model: card.dataset.model,
        count: card.querySelector('.dim-leader-count').textContent,
        name: card.querySelector('.dim-leader-name').textContent,
        isNew: !!card.querySelector('.dim-leader-new'),
        details: [...card.querySelectorAll('.dim-leader-more')].map(el => ({
            tag: el.tagName, open: el.open,
            tracks: el.querySelectorAll('.dim-leader-track').length
        })),
        tracks: [...card.querySelectorAll('.dim-leader-track')].map(track => ({
            code: track.dataset.category,
            rate: track.querySelector('.dim-leader-rate').textContent,
            evidence: track.querySelector('.dim-leader-evidence').textContent,
            visible: !track.closest('details:not([open])') && track.checkVisibility(),
            more: !!track.closest('.dim-leader-more')
        }))
    }))''')


def assert_cards(page, data, source, metric):
    assert page.locator('#dim-source').input_value() == source
    leaders, eligible_categories, tied = leaders_from_outcomes(
        data['dimensions']['dimensions'], metric)
    expected_order = page.evaluate('''rows => rows.sort((a,b) =>
        b.count-a.count || a.model.localeCompare(b.model)).map(row => row.model)''',
        [{'model': model, 'count': len(tracks)} for model, tracks in leaders.items()])
    cards = card_snapshot(page)
    assert [card['model'] for card in cards] == expected_order, (source, metric, cards)
    flags = {row['model']: bool(row.get('is_new')) for row in data['models']}
    for card in cards:
        expected = leaders[card['model']]
        assert card['model'] in card['name'], card
        assert card['isNew'] == flags[card['model']], card
        assert re.search(r'领跑\s*' + str(len(expected)) + r'(?!\d)', card['count']), card
        assert len(card['tracks']) == len(expected), card
        assert {track['code'] for track in card['tracks']} == set(expected), card
        assert sum(track['visible'] for track in card['tracks']) == min(3, len(expected)), card
        assert sum(not track['more'] for track in card['tracks']) == min(3, len(expected)), card
        if len(expected) > 3:
            assert card['details'] == [{'tag': 'DETAILS', 'open': False,
                                        'tracks': len(expected) - 3}], card
        else:
            assert not card['details'], card
        for track in card['tracks']:
            assert track['rate'].endswith('%'), track
            actual = float(track['rate'].rstrip('%'))
            assert abs(actual - 100 * expected[track['code']]['rate']) <= .050001, track
            assert f"超时分流 {expected[track['code']]['routed']} 场" in track['evidence'], track
    meta = page.locator('#dim-leaders-meta').inner_text()
    assert '全部已计分对战（含超时失败分流）' in meta, meta
    assert ('折半' in meta if metric == 'half' else '排除平局' in meta), meta
    assert re.search(r'(?<!\d)' + str(eligible_categories) + r'(?!\d)', meta), meta
    assert f'{tied} 个赛道并列第一' in meta, meta
    return {'selected_source': source, 'leader_source': 'all',
            'metric': metric, 'models': len(leaders),
            'categories': eligible_categories, 'tied_categories': tied}


def assert_layout(page):
    problems = page.evaluate('''() => {
        const problems = [], tolerance = 1.5;
        const box = element => element.getBoundingClientRect();
        const overlap = (a,b) => a.left < b.right-tolerance && b.left < a.right-tolerance
            && a.top < b.bottom-tolerance && b.top < a.bottom-tolerance;
        const fits = (inner,outer) => inner.left >= outer.left-tolerance
            && inner.right <= outer.right+tolerance
            && inner.top >= outer.top-tolerance && inner.bottom <= outer.bottom+tolerance;
        if(document.documentElement.scrollWidth > innerWidth + 1) problems.push('document overflow');
        const cards = [...document.querySelectorAll('#dim-leader-cards .dim-leader-card')];
        for(let i=0;i<cards.length;i++){
            const card=cards[i], rect=box(card);
            const name=card.querySelector('.dim-leader-name'), count=card.querySelector('.dim-leader-count');
            if(!fits(box(name),rect) || !fits(box(count),rect)) problems.push(card.dataset.model+' heading overflow');
            if(overlap(box(name),box(count))) problems.push(card.dataset.model+' heading/count overlap');
            for(let j=i+1;j<cards.length;j++) if(overlap(rect,box(cards[j]))) problems.push('card overlap');
            for(const track of card.querySelectorAll('.dim-leader-track')){
                if(track.closest('details:not([open])') || !track.checkVisibility()) continue;
                const label=track.querySelector('.dim-leader-label'), rate=track.querySelector('.dim-leader-rate');
                if(!label) {problems.push('missing track label');continue;}
                if(overlap(box(label),box(rate))) problems.push(card.dataset.model+' track/rate overlap');
                if(!fits(box(label),rect) || !fits(box(rate),rect)) problems.push(card.dataset.model+' track overflow');
                if(rate.scrollWidth > rate.clientWidth+tolerance) problems.push('rate clipped');
                const range=document.createRange();range.selectNodeContents(rate);
                const lines=[...range.getClientRects()].filter(r=>r.width>0&&r.height>0);
                if(lines.some(r=>Math.abs(r.top-lines[0].top)>tolerance)) problems.push('rate wraps');
            }
        }
        return problems;
    }''')
    assert not problems, problems


def exercise_navigation(page, data):
    metric = page.locator('#dim-metric').input_value()
    before = card_snapshot(page)
    categories = page.locator('#dim-category option').evaluate_all('options => options.map(option => option.value)')
    alternate = next(code for code in categories
                     if code != page.locator('#dim-category').input_value())
    page.locator('#dim-category').select_option(alternate)
    assert card_snapshot(page) == before
    more = page.locator('#dim-leader-cards details.dim-leader-more').first
    expanded = more.count() > 0
    if expanded:
        if more.get_attribute('open') is None:
            more.locator('> summary').click()
        assert more.get_attribute('open') is not None
        assert more.locator('.dim-leader-track').evaluate_all(
            'tracks => tracks.every(track => !track.closest("details:not([open])") && track.checkVisibility())')
        assert_layout(page)
        target = more.locator('.dim-leader-track').last
    else:
        target = page.locator('#dim-leader-cards .dim-leader-track').first
    code = target.get_attribute('data-category')
    model = target.evaluate('track => track.closest(".dim-leader-card").dataset.model')
    target.click()
    assert page.locator('#dim-category').input_value() == code
    assert page.locator('#dim-source').input_value() == 'all'
    assert page.locator('#dim-metric').input_value() == metric
    page.wait_for_function('''() => {
        const rect=document.getElementById('dim-list').getBoundingClientRect();
        return rect.top >= -1 && rect.top < innerHeight;
    }''')
    dimension = next(d for d in data['dimensions']['dimensions'] if d['code'] == code)
    expected = {row['model']: row for row in dimension['rows']['all']}
    actual = page.locator('#dim-list .dim-model-row').evaluate_all('''rows => rows.map(row => ({
        model: row.querySelector('.dim-name').firstChild.textContent,
        rate: row.querySelector('.dim-value').textContent,
        rank: row.querySelector('.dim-rank').textContent
    }))''')
    assert {row['model'] for row in actual} == set(expected), (code, actual)
    rate_key = 'winrate' if metric == 'half' else 'decisive_winrate'
    for row in actual:
        expected_row = expected[row['model']]
        expected_rate = expected_row[rate_key]
        if expected_rate is None:
            assert row['rate'] == 'NA', row
        else:
            assert abs(float(row['rate'].rstrip('%')) - 100 * expected_rate) <= .050001, row
        assert row['rank'].startswith(str(expected_row['rank_' + metric]
                                          if expected_row['rank_' + metric] is not None else 'NA')), row
    assert expected[model]['rank_' + metric] == 1, (code, model)
    return {'expanded': expanded, 'target': code, 'source': 'all', 'metric': metric}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    default_out = Path(__file__).resolve().parents[1] / 'out/minicpm5_dimensions_confirmed_r3_v1'
    parser.add_argument('--leaderboard', type=Path, default=default_out / 'leaderboard.html')
    parser.add_argument('--report', type=Path, default=default_out / 'report.html')
    parser.add_argument('--url', help='running server base URL instead of local files')
    parser.add_argument('--chromium', required=True)
    parser.add_argument('--screenshots', type=Path)
    args = parser.parse_args()
    if args.screenshots:
        args.screenshots.mkdir(parents=True, exist_ok=True)
    results = []
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True, executable_path=args.chromium,
                                             args=['--no-sandbox', '--disable-dev-shm-usage'])
        for kind, path, route in [('leaderboard', args.leaderboard, '/'),
                                  ('report', args.report, '/report.html')]:
            for width, height in [(320, 720), (390, 844), (768, 1024),
                                  (1440, 1000), (1920, 1080)]:
                page = browser.new_page(viewport={'width': width, 'height': height})
                errors = []
                page.on('pageerror', lambda error: errors.append(str(error)))
                page.goto(args.url.rstrip('/') + route if args.url else path.resolve().as_uri())
                page.wait_for_selector('#dim-leader-cards .dim-leader-card')
                page.evaluate('document.fonts.ready')
                assert page.locator('#dim-source').input_value() == 'judge'
                assert page.locator('#dim-metric').input_value() == 'decisive'
                data = json.loads(page.locator('#data').text_content())
                combinations = []
                snapshots = {}
                for source in ('judge', 'all'):
                    for metric in ('decisive', 'half'):
                        page.locator('#dim-source').select_option(source)
                        page.locator('#dim-metric').select_option(metric)
                        combinations.append(assert_cards(page, data, source, metric))
                        snapshot = card_snapshot(page)
                        if metric in snapshots:
                            assert snapshot == snapshots[metric], (source, metric)
                        else:
                            snapshots[metric] = snapshot
                        assert_layout(page)
                navigation = []
                for metric in ('decisive', 'half'):
                    page.locator('#dim-source').select_option('judge')
                    page.locator('#dim-metric').select_option(metric)
                    navigation.append(exercise_navigation(page, data))
                page.locator('#dim-metric').select_option('decisive')
                before = card_snapshot(page)
                page.locator('#dim-source').select_option('all')
                page.locator('#dim-source').select_option('judge')
                assert card_snapshot(page) == before
                assert_cards(page, data, 'judge', 'decisive')
                assert_layout(page)
                if args.screenshots:
                    page.locator('#dim-leaders').screenshot(
                        path=str(args.screenshots / f'{kind}-track-leaders-{width}.png'))
                assert not errors, errors
                results.append({'page': kind, 'width': width, 'combinations': combinations,
                                'navigation': navigation, 'overflow': False, 'page_errors': errors})
                page.close()
        browser.close()
    print(json.dumps(results, ensure_ascii=False))


if __name__ == '__main__':
    main()
