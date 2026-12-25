from pathlib import Path

from playwright.sync_api import expect, sync_playwright


def main():
    output = Path('demo-output')
    output.mkdir(exist_ok=True)
    with sync_playwright() as browser_api:
        browser = browser_api.chromium.launch()
        context = browser.new_context(viewport={'width': 1280, 'height': 720}, record_video_dir=output)
        page = context.new_page()
        page.goto('http://localhost:8000/')
        page.get_by_role('button', name='Pause warehouse').click()
        expect(page.get_by_role('status')).to_have_text('Warehouse paused.')
        page.get_by_role('button', name='Send demo order').click()
        expect(page.locator('#history')).to_contain_text('HTTP 503', timeout=15000)
        page.get_by_role('button', name='Restore warehouse').click()
        expect(page.locator('#history')).to_contain_text('HTTP 200', timeout=25000)
        expect(page.locator('#state')).to_have_text('delivered')
        page.screenshot(path=output / 'dashboard.png')
        video = page.video
        context.close()
        video.save_as(output / 'relaydesk-demo.webm')
        original = Path(video.path())
        if original.name != 'relaydesk-demo.webm':
            original.unlink()
        browser.close()


if __name__ == '__main__':
    main()
