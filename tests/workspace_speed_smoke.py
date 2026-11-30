"""Targeted Chromium smoke for workspace reload and chart interaction.

Run with Playwright installed: python tests/workspace_speed_smoke.py
"""
import asyncio
from pathlib import Path

from playwright.async_api import async_playwright, expect


async def smoke():
    static = Path(__file__).resolve().parents[1] / 'app' / 'static'
    release_boot = asyncio.Event()
    release_growth = asyncio.Event()
    metrics = {'range': 'last_30_days', 'period': 'Last 30 days', 'synced_at': '2026-11-29T00:00:00',
               'daily': [{'date': '2026-11-29', 'clicks': 12, 'cost_aed': '4.50'}]}
    workspace = {'tenant': {'id': 'demo'}, 'counts': {}, 'google_metrics': metrics,
                 'integrations': {'google': {'status': 'connected'}, 'google_growth': {'status': 'connected'}}}

    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(channel='chrome')
        page = await browser.new_page()
        errors = []
        page.on('pageerror', lambda error: errors.append(str(error)))

        async def route_page(route):
            request = route.request
            path = request.url.split('?', 1)[0].removeprefix('https://speed.adswise.test')
            if path == '/app':
                await route.fulfill(path=static / 'index.html')
            elif path.startswith('/assets/'):
                asset = static / path.removeprefix('/assets/')
                await route.fulfill(path=asset) if asset.is_file() else await route.abort()
            elif path == '/api/bootstrap':
                await release_boot.wait()
                await route.fulfill(json={'user': {'email': 'tester@example.test'}, 'tenants': [
                    {'id': 'demo', 'name': 'Demo'}]})
            elif path == '/api/workspaces/demo':
                release_boot.set()
                await asyncio.sleep(0.3)
                await route.fulfill(json=workspace)
            elif path.endswith('/integrations/google/sync'):
                await asyncio.sleep(0.5)
                await route.fulfill(json={**metrics, 'synced_at': '2026-11-30T00:00:00',
                                          'daily': [{'date': '2026-11-30', 'clicks': 23, 'cost_aed': '7'}]})
            elif path.endswith('/integrations/google/ad-status'):
                await route.fulfill(json={'checked_at': '2026-11-30T00:00:00', 'ads': [
                    {'id': '1', 'name': 'Ready ad', 'status': 'ENABLED', 'primary_status': 'ELIGIBLE'},
                    {'id': '2', 'name': 'Paused ad', 'status': 'PAUSED', 'primary_status': 'PAUSED'}]})
            elif path.endswith('/integrations/google-growth/sync'):
                await release_growth.wait()
                await route.fulfill(json={'synced_at': '2026-11-30T00:00:00'})
            else:
                await route.abort()

        await page.route('**/*', route_page)
        await page.goto('https://speed.adswise.test/app?tenant=demo&view=analytics', wait_until='domcontentloaded')
        # Bootstrap resolves only after the workspace read starts, proving the reads overlap.
        await expect(page.get_by_role('status').filter(has_text='Loading workspace')).to_be_visible()
        chart = page.get_by_role('group', name='Clicks trend')
        await expect(chart.locator('.chart-point')).to_have_attribute('aria-label', '2026-11-29: 12')
        # Google must render while the other provider is still pending.
        point = chart.locator('.chart-point')
        await expect(point).to_have_attribute('aria-label', '2026-11-30: 23')
        assert not release_growth.is_set()
        tip = point.locator('.chart-point-tooltip')
        await expect(tip).to_be_hidden()
        await point.locator('rect').first.hover()
        await expect(tip).to_be_visible(timeout=100)
        await page.mouse.move(1, 1)
        await point.focus()
        await expect(tip).to_be_visible(timeout=100)
        await page.get_by_role('button', name='Load ad status').click()
        await expect(page.get_by_role('row').filter(has_text='Ready ad')).to_contain_text('Active · eligible')
        await expect(page.get_by_role('row').filter(has_text='Paused ad')).to_contain_text('paused')
        release_growth.set()
        assert not errors, errors
        await browser.close()


if __name__ == '__main__':
    asyncio.run(smoke())
