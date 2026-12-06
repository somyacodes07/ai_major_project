"""
Re-takes every report screenshot at 2x resolution (2880 x 1800) by driving the
running app in headless Chrome. Needs the server running on localhost:8000.

    python -m scripts.capture_screenshots

Note: it clears the demo data first, so the shots always show the same story.
"""

import asyncio
import json
import os
import sys

from playwright.async_api import async_playwright

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from backend.samples import SAMPLES  # noqa: E402

BASE = os.getenv("BASE_URL", "http://localhost:8000")
OUT = os.path.join(os.path.dirname(__file__), "..", "docs", "screenshots")
S = {s["key"]: s for s in SAMPLES}
HIDE = ".toast{display:none!important} *{caret-color:transparent!important}"


async def shot(page, name, full=False):
    await page.evaluate("document.activeElement && document.activeElement.blur && document.activeElement.blur()")
    await page.wait_for_timeout(400)
    path = os.path.join(OUT, name)
    await page.screenshot(path=path, type="jpeg", quality=88, full_page=full)
    print("saved", name)


async def post(page, path, body=None):
    return await page.evaluate("""async ([p, b]) => {
        const r = await fetch(p, {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(b || {})});
        return r.json(); }""", [path, body])


async def main():
    os.makedirs(OUT, exist_ok=True)
    async with async_playwright() as pw:
        browser = await pw.chromium.launch(channel="chrome", headless=True)
        ctx = await browser.new_context(viewport={"width": 1440, "height": 900}, device_scale_factor=2)
        page = await ctx.new_page()
        await page.goto(BASE)
        await post(page, "/api/reset")
        await page.reload()
        await page.add_style_tag(content=HIDE)
        await page.evaluate("document.fonts.ready")
        await page.wait_for_timeout(800)

        # 00 home
        await shot(page, "00-home.jpg")

        # 01 live prompt chain on the urgent VIP complaint
        await page.click("#tryUrgent")
        await page.wait_for_selector(".handoff", timeout=60000)
        await page.wait_for_timeout(1500)  # let the reply finish typing
        await page.evaluate("window.scrollTo(0,0)")
        await shot(page, "01-live-prompt-chain.jpg")

        # the other four samples through the same flow
        for key in ("delivery", "product", "service", "unclear"):
            await page.evaluate("async (s) => { await submitAndRun(s); }", S[key])
        ids = await page.evaluate("fetch('/api/complaints').then(r => r.json()).then(l => Object.fromEntries(l.map(c => [c.customer_name, c.id])))")
        vip, ananya, rohan, sanjay = ids["Vikram Iyer"], ids["Ananya Sharma"], ids["Rohan Verma"], ids["Sanjay Kulkarni"]
        draft = await page.evaluate(f"fetch('/api/complaints/{ananya}').then(r => r.json()).then(c => c.drafts.at(-1).body)")
        await post(page, f"/api/complaints/{ananya}/decision", {"action": "approve", "reviewer": "Agent Kavya",
                   "body": draft.replace("Warm regards", "Update: the courier has confirmed delivery tomorrow before 11 am.\n\nWarm regards")})
        await post(page, f"/api/complaints/{ananya}/decision", {"action": "resolve", "reviewer": "Agent Kavya"})
        await post(page, f"/api/complaints/{rohan}/decision", {"action": "approve", "reviewer": "Agent Arjun"})
        await post(page, f"/api/complaints/{sanjay}/decision", {"action": "approve", "reviewer": "Agent Arjun"})

        # 02 review queue
        await page.evaluate("boardSig=''; showTab('queue')")
        await page.wait_for_timeout(900)
        await shot(page, "02-approval-queue.jpg")

        # 03 case file, approved with the stamp
        await page.evaluate(f"openDrawer('{vip}')")
        await page.wait_for_selector("#approveBtn")
        await page.click("#approveBtn")
        await page.wait_for_selector(".stamp", timeout=10000)
        await page.wait_for_timeout(900)
        await page.evaluate("document.querySelector('#drawer').scrollTop = 0")
        await shot(page, "03-human-review-drawer.jpg")
        await page.evaluate("closeDrawer()")

        # 06 choose your AI
        await page.click("#engine")
        await page.click('.prov[data-id="gemini"]')
        await page.wait_for_timeout(500)
        await shot(page, "06-choose-your-ai.jpg")
        await page.keyboard.press("Escape")

        # automation: email in, customer silent, reminder, customer answers
        await post(page, "/api/automation/simulate-email", {"kind": "new"})
        await page.wait_for_timeout(7000)
        await post(page, "/api/automation/fast-forward", {"hours": 1})
        await page.wait_for_timeout(7000)
        await post(page, "/api/automation/simulate-email", {"kind": "reply"})
        await page.wait_for_timeout(8000)
        await page.evaluate("showTab('automation')")
        await page.wait_for_timeout(1500)
        await shot(page, "07-automation-rules.jpg")
        await page.evaluate("document.querySelector('#runLog').scrollIntoView({block:'start'}); window.scrollBy(0,-100)")
        await shot(page, "08-automation-log.jpg")

        # 04 sent emails and activity
        await page.evaluate("showTab('outbox')")
        await page.wait_for_timeout(1200)
        await shot(page, "04-outbox-and-audit.jpg")

        # 09 customer portal: submit, then the tracking page fills in by itself
        portal = await ctx.new_page()
        await portal.goto(f"{BASE}/portal")
        await portal.add_style_tag(content=HIDE)
        await portal.evaluate("document.fonts.ready")
        await portal.fill('[name="customer_name"]', "Priya Desai")
        await portal.fill('[name="customer_email"]', "priya.d@example.com")
        await portal.select_option('[name="issue_type_input"]', "Product issue")
        await portal.fill('[name="order_id"]', "ORD-491200")
        await portal.fill('[name="text"]', "The phone charger from ORD-491200 sparked and there was smoke when I plugged it in. "
                                          "The plug is now burnt black. Luckily no one was hurt. Please replace it.")
        await portal.click("#send")
        await portal.wait_for_selector(".msg", timeout=30000)
        await portal.wait_for_timeout(800)
        await shot(portal, "09-customer-portal.jpg")

        await browser.close()


if __name__ == "__main__":
    asyncio.run(main())
