import asyncio
import re
import os
from dotenv import load_dotenv
from tools.vision import extract_dropoffs_from_photo
from tools.droplocker import scrape_all_accounts
from tools.classify import classify_areas, assign_drivers

load_dotenv()


async def run_laundry_agent(photo_paths, dc_photo_paths=None, dc_text_stops=None) -> dict:
    if isinstance(photo_paths, str):
        photo_paths = [photo_paths]
    if dc_photo_paths is None:
        dc_photo_paths = []
    if dc_text_stops is None:
        dc_text_stops = []

    accounts = [
        {"email": os.getenv("DROPLOCKER_EMAIL_1"), "password": os.getenv("DROPLOCKER_PASSWORD_1")},
        {"email": os.getenv("DROPLOCKER_EMAIL_2"), "password": os.getenv("DROPLOCKER_PASSWORD_2")},
    ]
    accounts = [a for a in accounts if a["email"]]

    dropoff_tasks = [extract_dropoffs_from_photo(p, dry_clean=False) for p in photo_paths]
    dc_tasks = [extract_dropoffs_from_photo(p, dry_clean=True) for p in dc_photo_paths]

    all_results = await asyncio.gather(
        *dropoff_tasks,
        *dc_tasks,
        scrape_all_accounts(accounts),
    )

    pickups = all_results[-1]
    all_stops = []
    for r in all_results[:-1]:
        all_stops.extend(r)
    all_stops.extend(pickups)
    all_stops.extend(dc_text_stops)

    # Deduplicate before classification
    all_stops = _deduplicate(all_stops)

    # Classify ALL addresses centrally in one pass — guarantees consistency
    addresses = [s["address"] for s in all_stops]
    areas, drivers = await asyncio.gather(
        classify_areas(addresses),
        assign_drivers(addresses),
    )

    for stop, area, geo_driver in zip(all_stops, areas, drivers):
        stop["area"] = area
        # Photo stops keep their explicit A/K marker; DropLocker stops use geo
        if not stop.get("driver"):
            stop["driver"] = geo_driver

    return {"stops": all_stops}


def _deduplicate(stops: list) -> list:
    seen_claim_ids = set()
    seen_address_type = set()
    result = []

    for stop in stops:
        claim_id = stop.get("claim_id")
        address_key = (_normalize(stop.get("address", "")), stop.get("type", ""))

        if claim_id:
            if claim_id in seen_claim_ids:
                continue
            if address_key[0] and address_key in seen_address_type:
                continue
            seen_claim_ids.add(claim_id)
        else:
            if address_key[0] and address_key in seen_address_type:
                continue

        if address_key[0]:
            seen_address_type.add(address_key)
        result.append(stop)

    return result


def _normalize(address: str) -> str:
    addr = address.lower().strip()
    # Expand common street abbreviations
    abbrevs = {
        r'\bblvd\b': 'boulevard',
        r'\bave\b': 'avenue',
        r'\bav\b': 'avenue',
        r'\bst\b': 'street',
        r'\bdr\b': 'drive',
        r'\brd\b': 'road',
        r'\bcr\b': 'crescent',
        r'\bcres\b': 'crescent',
        r'\bpl\b': 'place',
        r'\bpkwy\b': 'parkway',
        r'\bct\b': 'court',
        r'\bln\b': 'lane',
        r'\bn\b': 'north',
        r'\bs\b': 'south',
        r'\be\b': 'east',
        r'\bw\b': 'west',
    }
    for pattern, replacement in abbrevs.items():
        addr = re.sub(pattern, replacement, addr)
    # Normalize unit/apt/suite/#
    addr = re.sub(r'\b(unit|apt|apartment|suite|ste)\b\.?\s*', 'unit ', addr)
    addr = re.sub(r'#\s*', 'unit ', addr)
    # Remove punctuation
    addr = re.sub(r'[,.]', '', addr)
    # Collapse spaces
    addr = re.sub(r'\s+', ' ', addr).strip()
    return addr
