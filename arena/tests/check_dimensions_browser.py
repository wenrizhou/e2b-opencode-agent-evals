"""Optional browser regression for both dimension-enabled standalone pages."""

import argparse
import json
from pathlib import Path

from playwright.sync_api import sync_playwright

from check_model_report_browser import check_dimension_summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--leaderboard', type=Path, required=True)
    parser.add_argument('--report', type=Path, required=True)
    parser.add_argument('--chromium', required=True)
    parser.add_argument('--url', help='running server base URL instead of local files')
    parser.add_argument('--screenshots', type=Path, required=True)
    args = parser.parse_args()
    args.screenshots.mkdir(parents=True, exist_ok=True)
    results = []
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True, executable_path=args.chromium,
                                    args=['--no-sandbox', '--disable-dev-shm-usage'])
        for kind, path, route in [('leaderboard', args.leaderboard, '/'), ('report', args.report, '/report.html')]:
            for width, height in [(1440, 1000), (390, 844), (320, 720)]:
                page = browser.new_page(viewport=dict(width=width, height=height))
                errors = []
                page.on('pageerror', lambda error: errors.append(str(error)))
                page.goto(args.url.rstrip('/') + route if args.url else path.resolve().as_uri())
                page.wait_for_selector('#dim-list .dim-model-row')
                assert page.locator('#dim-source').input_value() == 'judge'
                data = json.loads(page.locator('#data').text_content())
                dimensions = data['dimensions']['dimensions']
                models = len(data['models'])
                assert page.locator('#dim-category option').count() == len(dimensions)
                assert page.locator('#dim-category optgroup').count() == len({d['scenario_domain'] for d in dimensions})
                if kind == 'leaderboard':
                    assert page.locator('#leaderboard tbody tr').count() == models
                    assert page.locator('#matrix .cellbutton').count() == models * (models - 1)
                else:
                    assert page.locator('#ranking-table tbody tr').count() == models
                    assert page.locator('#case-list .case').count() == 16
                dimension_summary = check_dimension_summary(page, data, report=kind == 'report')
                checked = 0
                samples = dimensions if width == 1440 else [d for d in dimensions if d['code'] in ('NO01', 'P05', 'O11', 'P07')]
                for dimension in samples:
                    page.locator('#dim-category').select_option(dimension['code'])
                    for source in ('all', 'judge'):
                        page.locator('#dim-source').select_option(source)
                        for metric in ('decisive', 'half'):
                            page.locator('#dim-metric').select_option(metric)
                            rows = page.locator('#dim-list .dim-model-row')
                            if not dimension['task_count']:
                                assert rows.count() == 0
                                assert '暂无题目' in page.locator('#dim-list').inner_text()
                                continue
                            expected = sorted(dimension['rows'][source], key=lambda r: (
                                r['rank_' + metric] if r['rank_' + metric] is not None else 100000, r['model']))
                            actual = rows.evaluate_all('xs=>xs.map(x=>({name:x.querySelector(".dim-name").textContent,rank:x.querySelector(".dim-rank").textContent,rate:x.querySelector(".dim-value").firstChild.textContent,fill:parseFloat(x.querySelector(".dim-fill").style.width)}))')
                            assert len(actual) == models
                            for row in actual:
                                expected_row = next(r for r in expected if row['name'].startswith(r['model']))
                                value = expected_row['winrate' if metric == 'half' else 'decisive_winrate']
                                if value is None:
                                    assert row['rate'] == 'NA'
                                else:
                                    assert abs(float(row['rate'].rstrip('%')) - 100 * value) <= .050001, row
                                position = expected_row['rank_' + metric]
                                assert row['rank'].startswith(str(position)) if position is not None else row['rank'] == 'NA'
                                assert abs(row['fill'] - (100 * value if value is not None else 0)) < .001
                            ranks = [next(r for r in expected if row['name'].startswith(r['model']))['rank_' + metric] for row in actual]
                            assert ranks == sorted(ranks, key=lambda r: 100000 if r is None else r)
                            assert page.locator('#dim-list .dim-new').count() == 1
                            assert not page.evaluate('document.documentElement.scrollWidth > innerWidth')
                            checked += 1
                page.locator('#dim-source').select_option('judge')
                page.locator('#dim-metric').select_option('decisive')
                page.locator('#dim-category').select_option('NO01')
                first = page.locator('#dim-list .dim-model-row').first
                first.locator('> summary').click()
                first.locator('.dim-row-detail details summary').click()
                assert first.locator('.dim-battle-table tbody tr').count() > 0
                assert not page.evaluate('document.documentElement.scrollWidth > innerWidth')
                first.locator('> summary').click()
                page.locator('#dimensions').scroll_into_view_if_needed()
                page.screenshot(path=str(args.screenshots / f'{kind}-dimensions-{width}.png'))
                assert not errors, errors
                results.append(dict(page=kind, width=width, combinations=checked,
                                    dimension_summary=dimension_summary, page_errors=errors, overflow=False))
                page.close()
        browser.close()
    print(json.dumps(results))


if __name__ == '__main__':
    main()
