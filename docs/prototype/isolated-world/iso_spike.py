"""PROTOTYPE, throwaway: do the package's page scripts behave the same in Patchright's isolated world?

Offline only: a local server on 127.0.0.1 and a throwaway profile. Nothing reaches LinkedIn.
"""

import asyncio
import json
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from patchright.async_api import Error, async_playwright

HEADERS: dict[str, dict[str, str]] = {}

PAGE = """<!doctype html><html><body>
<button id="b">Apply</button>
<div id="ed" contenteditable="true">old text</div>
<p id="worker"></p>
<script>
window.pageGlobal = 42;
document.addEventListener('click', e => { document.body.dataset.clicked = e.target.id; });
const w = new Worker('/worker.js');
w.onmessage = e => { document.getElementById('worker').textContent = JSON.stringify(e.data); };
fetch('/r429');
fetch('/ok');
document.getElementById('b').addEventListener('click', () => window.open('/other'));
</script></body></html>"""

WORKER = """
fetch('/from-worker');
postMessage({ua: navigator.userAgent, brands: navigator.userAgentData && navigator.userAgentData.brands});
"""


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args: object) -> None:
        pass

    def do_GET(self) -> None:
        HEADERS[self.path] = {k.lower(): v for k, v in self.headers.items()}
        status, body, ctype = 200, b'', 'text/html'
        if self.path == '/':
            body = PAGE.encode()
        elif self.path == '/worker.js':
            body, ctype = WORKER.encode(), 'text/javascript'
        elif self.path in ('/r429', '/doc429'):
            status = 429
        elif self.path == '/slow':
            time.sleep(3)
            body = b'<html><body><p id="slow">slow</p></body></html>'
        else:
            body = b'<html><body>ok</body></html>'
        self.send_response(status)
        self.send_header('Content-Type', ctype)
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)


async def probe_user_agent(pw) -> str:
    browser = await pw.chromium.launch(channel='chrome', headless=True)
    page = await browser.new_page()
    ua = await page.evaluate('() => navigator.userAgent')
    await browser.close()
    return ua.replace('HeadlessChrome/', 'Chrome/')


async def run(mode: str, base: str, masked: str) -> dict[str, object]:
    out: dict[str, object] = {'mode': mode}
    HEADERS.clear()
    async with async_playwright() as pw:
        args = ['--lang=en-GB', '--window-size=1472,828']
        if mode != 'raw':
            args.append(f'--user-agent={masked}')
        ctx = await pw.chromium.launch_persistent_context(
            tempfile.mkdtemp(prefix='iso-profile-'),
            channel='chrome',
            headless=True,
            no_viewport=True,
            args=args,
        )
        page = ctx.pages[0] if ctx.pages else await ctx.new_page()
        await page.goto(base + '/', wait_until='commit')

        if mode == 'flag+cdp':
            # What mask_headless_user_agent sends, on the first secure page
            brands = await page.evaluate(
                '() => navigator.userAgentData && navigator.userAgentData.brands'
            )
            hints = await page.evaluate(
                '(h) => navigator.userAgentData ? navigator.userAgentData.getHighEntropyValues(h) : null',
                ['architecture', 'bitness', 'model', 'platformVersion', 'fullVersionList'],
            )
            out['async_script_hints'] = bool(hints)
            session = await ctx.new_cdp_session(page)
            await session.send(
                'Network.setUserAgentOverride',
                {
                    'userAgent': masked,
                    'userAgentMetadata': {
                        'brands': brands,
                        'fullVersionList': hints.get('fullVersionList', brands),
                        'platform': hints.get('platform', ''),
                        'platformVersion': hints.get('platformVersion', ''),
                        'architecture': hints.get('architecture', ''),
                        'model': hints.get('model', ''),
                        'bitness': hints.get('bitness', ''),
                        'mobile': bool(hints.get('mobile', False)),
                        'wow64': bool(hints.get('wow64', False)),
                    },
                },
            )
            await page.goto(base + '/', wait_until='commit')

        await page.wait_for_timeout(1500)
        out['page_global_isolated'] = await page.evaluate('() => typeof window.pageGlobal')
        out['page_global_main'] = await page.evaluate(
            '() => typeof window.pageGlobal', isolated_context=False
        )
        out['resources'] = await page.evaluate(
            """(s) => [performance.timeOrigin > 0,
                performance.getEntriesByType('resource').filter(e => e.responseStatus === s).length]""",
            429,
        )
        await page.evaluate('(n) => performance.setResourceTimingBufferSize(n)', 1000)
        out['page_ua'] = await page.evaluate('() => navigator.userAgent')
        out['page_brands'] = await page.evaluate(
            '() => navigator.userAgentData && navigator.userAgentData.brands'
        )
        out['worker'] = await page.evaluate("() => document.getElementById('worker').textContent")

        # A scripted click from the isolated world, seen by a listener the page registered
        clicks_before = len(ctx.pages)
        await page.evaluate(
            '(s) => { const b = document.querySelector(s); if (b) { b.click(); } }', '#b'
        )
        await page.wait_for_timeout(1000)
        out['clicked_dataset'] = await page.evaluate('() => document.body.dataset.clicked || null')
        out['tabs_after_click'] = [clicks_before, len(ctx.pages), [p.url for p in ctx.pages]]
        if len(ctx.pages) > 1:
            other = ctx.pages[-1]
            out['new_tab_ua'] = await other.evaluate('() => navigator.userAgent')
            out['new_tab_brands'] = await other.evaluate(
                '() => navigator.userAgentData && navigator.userAgentData.brands'
            )
            await other.close()

        # SELECT_EDITOR_CONTENT_SCRIPT, then keystrokes
        await page.locator('#ed').click()
        selected = await page.evaluate(
            """(s) => { const editor = document.querySelector(s); if (!editor) { return false; }
                editor.focus(); const range = document.createRange(); range.selectNodeContents(editor);
                const selection = window.getSelection(); selection.removeAllRanges(); selection.addRange(range);
                return true; }""",
            '#ed',
        )
        await page.keyboard.press('Backspace')
        await page.keyboard.type('Rome')
        out['editor'] = [
            selected,
            await page.evaluate("() => document.getElementById('ed').innerText"),
        ]

        # The navigation status of a 429 document
        try:
            await page.goto(base + '/doc429', wait_until='commit')
            out['doc429_goto'] = 'returned'
        except Error as e:
            out['doc429_goto'] = str(e).splitlines()[0]
        out['doc429_url'] = page.url
        await page.wait_for_timeout(500)
        out['doc429_status'] = await page.evaluate(
            "() => { const n = performance.getEntriesByType('navigation')[0]; return n ? n.responseStatus : null; }"
        )

        # Polling while a slow document replaces the one on screen
        await page.goto(base + '/ok', wait_until='commit')
        await page.wait_for_timeout(300)
        nav = asyncio.create_task(page.goto(base + '/slow', wait_until='commit'))
        seen: list[str] = []
        t0 = time.monotonic()
        while time.monotonic() - t0 < 6:
            try:
                r = await asyncio.wait_for(
                    page.evaluate("() => [location.pathname, !!document.querySelector('#slow')]"), 2
                )
                tag = f'{r[0]}:{r[1]}'
            except TimeoutError:
                tag = 'evaluate-timeout'
            except Error as e:
                tag = 'Error:' + str(e).splitlines()[0][:90]
            if not seen or seen[-1] != tag:
                seen.append(tag)
            await asyncio.sleep(0.05)
        await nav
        out['polling_during_navigation'] = seen

        out['cookies_api'] = await ctx.cookies(base + '/')
        await ctx.close()

    out['headers'] = {
        path: {k: v for k, v in h.items() if k in ('user-agent', 'sec-ch-ua', 'sec-ch-ua-platform')}
        for path, h in HEADERS.items()
        if path in ('/', '/r429', '/from-worker', '/other')
    }
    return out


async def main() -> None:
    server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f'http://127.0.0.1:{server.server_address[1]}'
    async with async_playwright() as pw:
        masked = await probe_user_agent(pw)
    for mode in sys.argv[1:] or ['raw', 'flag', 'flag+cdp']:
        print(json.dumps(await run(mode, base, masked), indent=1, default=str))
    server.shutdown()


asyncio.run(main())
