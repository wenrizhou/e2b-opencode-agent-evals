"""Optional Playwright regression check for a standalone leaderboard export."""

import argparse
import json
from pathlib import Path

from playwright.sync_api import sync_playwright


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('report', type=Path)
    parser.add_argument('--chromium')
    parser.add_argument('--url', help='verify a running server instead of the local file')
    parser.add_argument('--screenshots', type=Path)
    args = parser.parse_args()
    results = []
    if args.screenshots:
        args.screenshots.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as playwright:
        options = dict(headless=True, args=['--no-sandbox', '--disable-dev-shm-usage'])
        if args.chromium:
            options['executable_path'] = args.chromium
        browser = playwright.chromium.launch(**options)
        for width, height in [(1440, 1000), (390, 844)]:
            errors = []
            page = browser.new_page(viewport=dict(width=width, height=height))
            page.on('pageerror', lambda error: errors.append(str(error)))
            page.goto(args.url or args.report.resolve().as_uri(), wait_until='load')
            data = json.loads(page.locator('#data').text_content())
            page.wait_for_selector('#leaderboard tbody tr')
            model_count = len(data['models'])
            cells = sum(cell is not None for row in data['matrix'] for cell in row)
            assert page.locator('#leaderboard tbody tr').count() == model_count
            assert page.locator('#leaderboard .badge').count() == sum(m['is_new'] for m in data['models'])
            assert page.locator('#matrix .cellbutton').count() == cells
            if data.get('diagnostics'):
                assert page.locator('#mpick button').count() == model_count
                initial_model = next((m for m in data['models'] if m.get('is_new')), data['models'][-1])
                assert page.locator('#mpick button.on').get_attribute('data-model') == initial_model['model']
                assert page.locator('#mpick button[aria-pressed="true"]').count() == 1
                for model in data['models']:
                    page.get_by_role('button', name=f"{model['rawRank_i']}. {model['model']}", exact=True).click()
                    assert page.locator('#mpick button.on').get_attribute('data-model') == model['model']
                    if data.get('behavior_metrics'):
                        assert page.locator('#reason-preview table').first.locator('tbody tr').count() == len(
                            data['behavior_metrics']['category_labels'])
                if data['diagnostics']['policy'].get('incremental_model'):
                    assert '新增模型。' in page.locator('#diag-policy').text_content()
                    assert '没有新增模型运行或裁判请求' not in page.locator('#diag-policy').text_content()
            page.locator('#metric').select_option('half')
            page.locator('#display').select_option('count')
            assert page.locator('#matrix .cellbutton').count() == cells
            page.locator('#minimum').select_option('0')
            page.locator('#metric').select_option('decisive')
            page.locator('#display').select_option('rate')
            page.locator('#matrix .cellbutton').first.click()
            assert page.locator('#pairdetail strong').text_content()
            page.locator('[data-sort="r_i"]').click()
            assert page.locator('#leaderboard tbody tr').count() == model_count
            assert not page.evaluate('document.documentElement.scrollWidth > innerWidth')
            assert not errors, errors
            page.evaluate('window.scrollTo({top:0,behavior:"instant"})')
            if args.screenshots:
                page.screenshot(path=str(args.screenshots / f'leaderboard-{width}.png'), full_page=True)
            results.append(dict(width=width, leaderboard_rows=model_count, matrix_cells=cells, page_errors=errors))
            page.close()
        browser.close()
    print(json.dumps(results))


if __name__ == '__main__':
    main()
