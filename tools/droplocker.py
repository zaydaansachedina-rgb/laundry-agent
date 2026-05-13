import asyncio
from datetime import date, datetime
from playwright.async_api import async_playwright, Page


async def scrape_all_accounts(accounts: list) -> list:
    all_pickups = []

    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=True, args=["--no-sandbox", "--disable-setuid-sandbox"])

        for account in accounts:
            if not account.get("email"):
                continue
            context = await browser.new_context()
            page = await context.new_page()
            try:
                pickups = await scrape_droplocker(page, account["email"], account["password"])
                all_pickups.extend(pickups)
            except Exception as e:
                print(f"[DropLocker] Failed for {account['email']}: {e}")
            finally:
                await context.close()

        await browser.close()

    return all_pickups


async def scrape_droplocker(page: Page, email: str, password: str) -> list:
    await _login(page, email, password)

    await page.goto("https://droplocker.com/admin/orders/claimed", wait_until="networkidle")

    await _sort_by_pickup_date_ascending(page)
    await _scroll_to_bottom(page)

    raw_rows = await _collect_rows(page)
    stops = await _resolve_home_delivery_addresses(page, raw_rows)

    # area and driver assigned centrally in laundry.py
    for stop in stops:
        stop["area"] = None
        stop["driver"] = None

    return stops


async def _login(page: Page, email: str, password: str):
    await page.goto("https://droplocker.com/admin/login", wait_until="networkidle", timeout=60000)

    # Screenshot for debugging login page
    await page.screenshot(path="/tmp/droplocker_login.png")

    # Try filling any visible input fields
    inputs = await page.locator("input:visible").all()
    if len(inputs) >= 2:
        await inputs[0].fill(email)
        await inputs[1].fill(password)
    else:
        # Fallback to common selectors
        await page.locator("input[type='email'], input[name='email'], input[name='username'], input[name='login']").first.fill(email)
        await page.locator("input[type='password']").first.fill(password)

    await page.locator("button[type='submit'], input[type='submit'], button:has-text('Login'), button:has-text('Sign in')").first.click()
    await page.wait_for_load_state("networkidle", timeout=60000)


async def _sort_by_pickup_date_ascending(page: Page):
    # Click the Pickup date header up to 2 times to get ascending (nulls sort first)
    header = page.locator("th").filter(has_text="Pickup date").first
    for _ in range(2):
        await header.click()
        await page.wait_for_timeout(600)
        # Check for ascending indicator
        header_html = await header.inner_html()
        if "↑" in header_html or "asc" in header_html.lower():
            break


async def _scroll_to_bottom(page: Page):
    prev_height = 0
    while True:
        height = await page.evaluate("document.body.scrollHeight")
        if height == prev_height:
            break
        await page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
        await page.wait_for_timeout(800)
        prev_height = height


async def _collect_rows(page: Page) -> list:
    rows = await page.locator("table tbody tr").all()
    result = []

    for row in rows:
        cells = await row.locator("td").all()
        if len(cells) < 10:
            continue

        # Column order from screenshots:
        # 0:ClaimID 1:ServiceType 2:Location 3:Locker 4:Customer 5:Rte
        # 6:WhenPlaced 7:Type 8:Source 9:PickupDate
        pickup_date_text = (await cells[9].inner_text()).strip()
        if pickup_date_text:
            # Extract just the date portion (format: "2026-05-12" sometimes followed by "today" link)
            date_str = pickup_date_text.split()[0]
            try:
                pickup_date = datetime.strptime(date_str, "%Y-%m-%d").date()
                if pickup_date > date.today():
                    continue  # future date — skip
                # today or past — include
            except ValueError:
                continue  # unparseable date — skip

        claim_id = (await cells[0].inner_text()).strip()
        location = (await cells[2].inner_text()).strip()
        customer_cell = cells[4]
        customer_name = (await customer_cell.inner_text()).strip()
        rte = (await cells[5].inner_text()).strip()

        row_data = {
            "claim_id": claim_id,
            "customer_name": customer_name,
            "rte": rte,
            "type": "pick",
            "packages": 1,
            "source": "droplocker",
        }

        if "home delivery" in location.lower():
            link = customer_cell.locator("a").first
            href = await link.get_attribute("href")
            if href and not href.startswith("http"):
                href = f"https://droplocker.com{href}"
            row_data["customer_url"] = href
        else:
            row_data["address"] = location

        result.append(row_data)

    return result


async def _resolve_home_delivery_addresses(page: Page, rows: list) -> list:
    for row in rows:
        url = row.pop("customer_url", None)
        if not url:
            continue
        try:
            await page.goto(url, wait_until="networkidle")
            row["address"] = await _extract_customer_address(page)
        except Exception as e:
            row["address"] = f"[lookup failed: {row.get('customer_name', '')}]"

    return rows


async def _extract_customer_address(page: Page) -> str:
    # Customer detail page has label/value pairs in a table
    # Find "Address" label cell, get the next cell's value
    cells = await page.locator("td").all()
    address = ""
    address2 = ""

    for i, cell in enumerate(cells):
        text = (await cell.inner_text()).strip()
        if text == "Address" and i + 1 < len(cells):
            address = (await cells[i + 1].inner_text()).strip()
        elif text == "Address 2" and i + 1 < len(cells):
            address2 = (await cells[i + 1].inner_text()).strip()

    if address2:
        a2 = address2.strip()
        a2_lower = a2.lower()
        # Don't prepend "Unit" if address2 already has a label
        if any(a2_lower.startswith(p) for p in ["unit", "suite", "apt", "apartment", "#", "ste"]):
            return f"{address}, {a2}"
        else:
            return f"{address}, Unit {a2}"
    return address
