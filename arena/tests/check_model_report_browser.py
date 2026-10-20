"""Optional Playwright smoke test for an exported focused report."""

import argparse
import json
import os
from pathlib import Path

from playwright.sync_api import sync_playwright


def check_dimension_summary(page, data, *, report=True):
    assert page.locator('#dim-focus, #dim-analysis').count() == 0
    headings = page.locator('h1, h2, h3, h4, h5, h6').all_text_contents()
    assert not any(label in heading for label in ('全维度汇总', '维度表现分析') for heading in headings), headings
    summary = page.locator('#dimension-summary')
    if not report:
        assert summary.count() == 0
        return False
    assert summary.count() == 1
    assert page.locator('.conclusions > #dimension-summary').count() == 1
    assert summary.evaluate('''node => {
        const title=node.previousElementSibling,list=node.nextElementSibling;
        return title?.tagName==='H2'&&title.textContent.trim()==='核心结论'&&list?.id==='conclusions';
    }'''), 'dimension summary must begin the core conclusions before the numbered list'
    expected = data.get('editorial', {}).get('dimension_summary', '')
    generation = data.get('analysis_generation', {})
    if generation.get('status') == 'pending':
        assert not expected, 'pending synthesis must not retain a previous dimension summary'
    if 'track_analysis' in data and generation.get('status') == 'complete':
        assert expected, 'completed two-stage report must include a dimension summary'
    assert summary.text_content() == expected
    if expected:
        assert not summary.evaluate('node=>node.hidden')
        assert summary.is_visible()
        evidence = data.get('editorial_evidence', {}).get('dimension_summary')
        if evidence is not None:
            assert expected == evidence['text']
    else:
        assert summary.evaluate('node=>node.hidden')
        assert not summary.is_visible()
    return bool(expected)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('report', type=Path)
    parser.add_argument('--chromium')
    args = parser.parse_args()
    report = args.report.resolve()
    data = json.loads(report.with_suffix('.json').read_text())
    results, errors = [], []
    with sync_playwright() as p:
        options = dict(headless=True, args=['--no-sandbox', '--disable-dev-shm-usage'], env=dict(os.environ))
        if args.chromium:
            options['executable_path'] = args.chromium
        browser = p.chromium.launch(**options)
        for width, height in [(1440, 1000), (390, 844), (320, 720)]:
            page = browser.new_page(viewport=dict(width=width, height=height))
            page.on('pageerror', lambda error: errors.append(str(error)))
            page.goto(report.as_uri())
            page.wait_for_selector('#ranking-table tbody tr')
            page.evaluate('document.fonts.ready')
            assert page.locator('#ranking-table tbody tr').count() == len(data['models'])
            assert page.locator('#ranking-table .badge').count() == 1
            assert page.locator('#case-list .case').count() == len(data['cases'])
            assert page.locator('#wall .cell').count() == len(data['battles'])
            dimension_summary = check_dimension_summary(page, data)
            assert not page.evaluate('document.documentElement.scrollWidth > innerWidth')
            pixels = page.evaluate('''() => {
                const c=document.querySelector('canvas'), p=c.getContext('2d').getImageData(0,0,c.width,c.height).data;
                let n=0;for(let i=0;i<p.length;i+=4)if(p[i+3]&&p[i]<200&&p[i+1]<200)n++;return n;
            }''')
            assert pixels > 1000
            for option in page.locator('#metric option').evaluate_all('(xs)=>xs.map(x=>x.value)'):
                page.locator('#metric').select_option(option)
                assert page.locator('#metric-chart .metric-row').count() == len(data['models'])
            for tab, key in [('win-tab', 'wins'), ('loss-tab', 'losses')]:
                page.locator('#'+tab).click()
                assert str(data[key]['valid']) in page.locator('#reason-coverage').inner_text()
            if data['cases']:
                case = data['cases'][0]
                page.locator('#case-'+case['id']+' > details > summary').first.click()
                assert not page.evaluate('document.documentElement.scrollWidth > innerWidth')
                page.locator('[data-case-battle="'+case['battle_uid']+'"]').click()
                assert page.locator('#battle-rows .expanded').count() == 1
            page.locator('#search').fill('no-such-report-task-000')
            assert page.locator('#battle-rows .empty').count() == 1
            page.locator('#search').fill('')
            if len(data['battles']) > 20:
                page.locator('#next').click()
                assert page.locator('#page').inner_text().startswith('2 / ')
            page.evaluate('window.scrollTo({top:0,behavior:"instant"})')
            page.screenshot(path=str(report.parent/f'automation-{width}-top.png'))
            page.screenshot(path=str(report.parent/f'automation-{width}.png'), full_page=True)
            results.append(dict(width=width, height=height, canvas_pixels=pixels,
                                dimension_summary=dimension_summary, overflow=False))
            page.close()
        browser.close()
    assert not errors, errors
    output = dict(viewports=results, page_errors=errors)
    (report.parent/'automation_browser_checks.json').write_text(json.dumps(output, indent=2)+'\n')
    print(json.dumps(output))


if __name__ == '__main__':
    main()
