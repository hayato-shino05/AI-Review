import asyncio, json
from playwright.async_api import async_playwright

BASE = "http://127.0.0.1:3100/dashboard/"
ROUTES = ["", "#/reviews", "#/stats", "#/eval", "#/benchmark", "#/logs", "#/settings"]

async def main():
    out = {"console_errors": [], "routes": {}}
    async with async_playwright() as p:
        b = await p.chromium.launch()
        pg = await b.new_page()
        pg.on("console", lambda m: out["console_errors"].append(m.text) if m.type == "error" else None)
        pg.on("pageerror", lambda e: out["console_errors"].append("PAGEERROR: " + str(e)))
        for r in ROUTES:
            await pg.goto(BASE + r, wait_until="load")
            await pg.wait_for_timeout(2500)
            name = r or "overview"
            info = await pg.evaluate("""() => ({
                title: document.title,
                h1: (document.querySelector('#view h1, #view .page-title, #view h2')||{}).textContent || '',
                body_len: document.querySelector('#view') ? document.querySelector('#view').innerText.length : -1,
                stale: document.querySelectorAll('.stale').length,
                skeletons: document.querySelectorAll('.skel, [class*=skeleton]').length,
            })""")
            out["routes"][name] = info
        # settings labels check
        await pg.goto(BASE + "#/settings", wait_until="load")
        await pg.wait_for_timeout(2500)
        out["settings"] = await pg.evaluate("""() => ({
            labels: document.querySelectorAll('.set-name').length,
            keys: document.querySelectorAll('.set-key').length,
            sample: Array.from(document.querySelectorAll('.set-name')).slice(0,5).map(e=>e.textContent.trim()),
        })""")
        # command palette
        await pg.keyboard.press("Control+k")
        await pg.wait_for_timeout(300)
        out["palette_open"] = await pg.evaluate("!!document.querySelector('.pal, [class*=palette], #pal')")
        out["palette_items"] = await pg.evaluate("document.querySelectorAll('.pal-item, [class*=pal] li, [role=option]').length")
        await pg.keyboard.press("Escape")
        await pg.wait_for_timeout(200)
        out["palette_closed_after_esc"] = await pg.evaluate("!document.querySelector('.pal.open, .pal:not([hidden])') || !document.querySelector('.pal')")
        # language switch to VI
        await pg.select_option("#lang", "vi")
        await pg.wait_for_timeout(800)
        out["lang_vi"] = await pg.evaluate("""() => ({
            html_lang: document.documentElement.lang,
            select: document.querySelector('#lang').value,
            stored: localStorage.getItem('ui_lang'),
            nav_sample: (document.querySelector('.rail nav, nav')||{}).innerText?.slice(0,120) || '',
        })""")
        # help overlay "1-6" vs sections
        await pg.keyboard.press("?")
        await pg.wait_for_timeout(400)
        out["help"] = await pg.evaluate("""() => {
            const el = document.querySelector('.help, [class*=help], .overlay, dialog[open]');
            return el ? el.innerText.slice(0, 600) : null;
        }""")
        await pg.keyboard.press("Escape")
        await b.close()
    open("tmp/verify_out.json","w",encoding="utf-8").write(json.dumps(out, indent=1, ensure_ascii=False, default=str))

asyncio.run(main())
