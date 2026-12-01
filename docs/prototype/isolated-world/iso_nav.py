"""PROTOTYPE, throwaway: the error page after a 429, and how long evaluate blocks during a navigation. Offline."""
import asyncio, tempfile, threading, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from patchright.async_api import Error, async_playwright

class H(BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def do_GET(self):
        st, body = 200, b'<html><body><p id="x">ok</p></body></html>'
        if self.path == '/doc429': st, body = 429, b''
        if self.path == '/slow': time.sleep(3)
        self.send_response(st); self.send_header('Content-Length', str(len(body))); self.end_headers(); self.wfile.write(body)

async def main():
    srv = ThreadingHTTPServer(('127.0.0.1', 0), H); threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f'http://127.0.0.1:{srv.server_address[1]}'
    async with async_playwright() as pw:
        ctx = await pw.chromium.launch_persistent_context(tempfile.mkdtemp(prefix='iso-profile-'), channel='chrome', headless=True, no_viewport=True)
        page = ctx.pages[0]
        await page.goto(base + '/ok')
        try:
            await page.goto(base + '/doc429', wait_until='commit')
        except Error as e:
            print('goto 429 raised:', str(e).splitlines()[0])
        await page.wait_for_timeout(300)
        print('page.url', page.url)
        print('in page', await page.evaluate("() => [location.href, location.hostname, document.readyState, performance.getEntriesByType('navigation')[0].responseStatus]"))
        # A link click that leads to the 429, as LinkedIn's own navigations do
        await page.goto(base + '/ok')
        await page.evaluate("(u) => { const a = document.createElement('a'); a.href = u; document.body.append(a); a.click(); }", base + '/doc429')
        await page.wait_for_timeout(800)
        print('after click: page.url', page.url, await page.evaluate("() => [location.href, performance.getEntriesByType('navigation')[0].responseStatus]"))
        # evaluate during a pending navigation, unbounded
        await page.goto(base + '/ok')
        nav = asyncio.create_task(page.goto(base + '/slow', wait_until='commit'))
        await asyncio.sleep(0.2)
        for i in range(3):
            t0 = time.monotonic()
            try:
                r = await page.evaluate("() => location.pathname")
            except Error as e:
                r = 'Error: ' + str(e).splitlines()[0]
            print(f'evaluate {i}: {time.monotonic() - t0:.2f}s ->', r)
        await nav
        await ctx.close()
    srv.shutdown()
asyncio.run(main())
