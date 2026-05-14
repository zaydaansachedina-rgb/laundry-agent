import asyncio
import logging
import os
from playwright.async_api import async_playwright

RW_URL = "https://flex.roadwarrior.app"
SESSION_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "rw_session.json")


async def upload_to_roadwarrior(stops: list, headless: bool = True) -> dict:
    """
    Upload Arif's stops to Road Warrior and optimize the route.
    Returns {"uploaded": int, "skipped": list[str], "url": str}.
    Set headless=False to watch the browser live (for testing).
    """
    arif_stops = [s for s in stops if s.get("driver", "A") == "A"]
    if not arif_stops:
        return {"uploaded": 0, "skipped": [], "url": ""}

    async with async_playwright() as p:
        browser = await p.chromium.launch(
            headless=headless,
            slow_mo=0 if headless else 700,
            args=[] if not headless else ["--no-sandbox", "--disable-setuid-sandbox"],
        )

        # Load saved session if available — skips login and onboarding on repeat runs
        ctx_kwargs = {"viewport": {"width": 1280, "height": 900}}
        if os.path.exists(SESSION_FILE):
            ctx_kwargs["storage_state"] = SESSION_FILE

        context = await browser.new_context(**ctx_kwargs)
        page = await context.new_page()

        try:
            await page.goto(f"{RW_URL}/planner", wait_until="networkidle", timeout=30000)

            # If session didn't work we'll be redirected to /login
            if "/login" in page.url:
                await _login(page, headless)
                # Save session so next run skips login and setup entirely
                await context.storage_state(path=SESSION_FILE)
                print("Session saved — future runs will skip login.")

            await _create_blank_route(page)

            uploaded = 0
            skipped = []
            for stop in arif_stops:
                address = stop["address"]
                ok = await _add_stop(page, address)
                if ok:
                    uploaded += 1
                else:
                    skipped.append(address)
                    logging.warning(f"[RoadWarrior] No results for: {address}")

            if uploaded > 0:
                await _optimize(page)

            return {"uploaded": uploaded, "skipped": skipped, "url": page.url}
        finally:
            await context.close()
            await browser.close()


async def _login(page, headless: bool):
    await page.goto(f"{RW_URL}/login", wait_until="networkidle", timeout=30000)

    # Step 1: email
    await page.locator("input:not([type='file'])").first.fill(os.getenv("ROADWARRIOR_EMAIL", ""))
    await page.get_by_role("button", name="Sign in").click()

    # Step 2: password
    await page.wait_for_selector("input[type='password']", timeout=15000)
    await page.fill("input[type='password']", os.getenv("ROADWARRIOR_PASSWORD", ""))
    await page.get_by_role("button", name="Sign in").click()

    # Wait for page to settle after login
    await page.wait_for_load_state("networkidle")
    await page.wait_for_timeout(2000)

    # Handle first-time setup wizard if it appears
    await _handle_setup(page)

    await page.wait_for_selector("text=Create Blank Route", timeout=30000)


async def _handle_setup(page):
    """Automatically complete the RoadWarrior first-time setup wizard."""
    # Screen 1: Welcome — click START CUSTOMIZING
    start_btn = page.get_by_text("START CUSTOMIZING")
    if await start_btn.count() == 0:
        return  # No setup needed

    print("First-time setup detected — handling automatically...")
    await start_btn.click()
    await page.wait_for_timeout(1000)

    # Screen 2: Default Location — select Manually, then Pick
    manually = page.get_by_text("Manually select location")
    if await manually.count() > 0:
        await manually.click()
        await page.wait_for_timeout(500)

    pick_btn = page.get_by_text("PICK DEFAULT LOCATION")
    if await pick_btn.count() > 0:
        await pick_btn.click()
        await page.wait_for_timeout(1500)

    # Screen 3: A map appears with a pink search button in the top-right corner.
    # Click it to open the address search field.
    await page.wait_for_timeout(1500)

    # Try several selectors to find the pink search icon button
    clicked = False
    for sel in [
        "button[class*='search']",
        "[aria-label*='earch']",
        "button[class*='icon']",
        "button[class*='locate']",
    ]:
        try:
            btn = page.locator(sel).first
            if await btn.count() > 0 and await btn.is_visible():
                await btn.click()
                clicked = True
                break
        except Exception:
            pass

    if not clicked:
        print(">>> Auto-click failed. Please click the pink SEARCH button (top-right of the map) in the browser.")

    # Wait for the setup search input (in the banner/header area, not the planner)
    search = page.get_by_role("banner").get_by_placeholder("Address / Coordinates")
    await search.wait_for(state="visible", timeout=120000)
    await search.fill("1 toffee court")
    await page.wait_for_timeout(2500)

    # Click the first result (1 Toffee Ct, Etobicoke)
    results = page.locator("li")
    if await results.count() > 0:
        await results.first.click()
        await page.wait_for_timeout(500)

    # Click APPLY to confirm the location
    apply_btn = page.get_by_role("button", name="APPLY")
    if await apply_btn.count() > 0:
        await apply_btn.click()
        await page.wait_for_timeout(1500)

    # Handle any remaining setup screens by accepting presets or clicking Next/Done
    for btn_text in ["USE PRESETS", "Next", "Done", "Finish", "Continue", "Skip"]:
        btn = page.get_by_text(btn_text, exact=True)
        if await btn.count() > 0:
            await btn.click()
            await page.wait_for_timeout(1000)

    print("Setup complete.")


async def _create_blank_route(page):
    # Dashboard may show "Get Started" modal or go straight to planner
    try:
        await page.get_by_role("button", name="Create Blank Route").click()
    except Exception:
        # Already on planner with no modal — click "+ New route" instead
        await page.get_by_role("button", name="New route").click()
    await page.wait_for_selector("text=Order route", timeout=15000)


async def _add_stop(page, address: str) -> bool:
    """Add a single stop. Returns True if added, False if no results found."""
    await page.get_by_role("button", name="Add stop").click()
    await page.wait_for_selector("text=Search Mode", timeout=10000)

    search_box = page.locator("input[placeholder='Address / Coordinates']").first
    await search_box.wait_for(timeout=5000)
    await search_box.fill(address)

    await page.wait_for_timeout(2500)

    results = page.locator("li")
    if await results.count() == 0:
        await page.get_by_role("button", name="EXIT").click()
        await page.wait_for_selector("text=Order route", timeout=10000)
        return False

    # Prefer the Toronto result; fall back to first result
    toronto = results.filter(has_text="Toronto, ON")
    if await toronto.count() > 0:
        await toronto.first.click()
    else:
        await results.first.click()

    await page.wait_for_timeout(500)

    # "Add Stop" button at bottom of Search Mode (capital S — different from itinerary "Add stop")
    await page.locator("button", has_text="Add Stop").click()
    await page.wait_for_timeout(1000)

    await page.get_by_role("button", name="EXIT").click()
    await page.wait_for_selector("text=Order route", timeout=10000)

    return True


async def _optimize(page):
    await page.get_by_role("button", name="Order route").click()
    await page.wait_for_selector("text=OPTIMIZE", timeout=10000)
    await page.get_by_role("button", name="OPTIMIZE").click()
    await page.wait_for_timeout(5000)
