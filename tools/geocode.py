import asyncio
import os
import re
import sqlite3
import httpx

_DB_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "geocode_cache.db")
_NOMINATIM = "https://nominatim.openstreetmap.org/search"
_UA = "LaundryAgentBot/1.0"

_sem = asyncio.Semaphore(1)


def _conn() -> sqlite3.Connection:
    conn = sqlite3.connect(_DB_PATH)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS cache (
            address TEXT PRIMARY KEY,
            lat REAL,
            lon REAL,
            city TEXT
        )
    """)
    conn.commit()
    return conn


def _clean_for_geocoding(address: str) -> str:
    """Strip delivery notes and qualifiers that confuse Nominatim."""
    a = address
    # Buzz codes: "buzz code-728", "buzz 728"
    a = re.sub(r",?\s*buzz\s*(code)?\s*[-\w]+", "", a, flags=re.IGNORECASE)
    # Everything after " - " is a delivery note ("- Commercial", "- Back entrance")
    a = re.sub(r"\s+-\s+.*$", "", a)
    # Ordinal floors: "3rd floor", "2nd floor"
    a = re.sub(r",?\s*\d+(st|nd|rd|th)\s+floor\b.*$", "", a, flags=re.IGNORECASE)
    # Trailing delivery junk words
    a = re.sub(r",?\s*(management|commercial|back\b.*|right side|left side)\s*$", "", a, flags=re.IGNORECASE)
    # Unit/suite/floor/apt qualifiers
    a = re.sub(r",?\s*(unit|apt|apartment|suite|ste|floor|fl|#)\s*[\w-]+", "", a, flags=re.IGNORECASE)
    # "105-361 Cornwall" format (unit-streetnum) → "361 Cornwall"
    a = re.sub(r"^\d+-(\d+\s)", r"\1", a)
    # Canadian postal codes (e.g. M1V 2L4)
    a = re.sub(r",?\s*[A-Za-z]\d[A-Za-z]\s*\d[A-Za-z]\d\b", "", a)
    # Trailing city name "Toronto" (we always append Ontario, Canada anyway)
    a = re.sub(r",?\s*Toronto\b.*$", "", a, flags=re.IGNORECASE)
    # Trailing lone numbers (unit at end)
    a = re.sub(r",?\s*\d+[a-z]?\s*$", "", a, flags=re.IGNORECASE)
    return re.sub(r"\s+", " ", a).strip().rstrip(",").strip()


def _strip_to_bare_address(address: str) -> str:
    """Aggressive fallback: keep only street number + street name + type."""
    m = re.match(r"(\d+\s+(?:\w+\s+){1,3}(?:st|street|ave|avenue|rd|road|blvd|boulevard|dr|drive|way|pl|place|cres|crescent|ct|court|ln|lane|pkwy|parkway)\b)", address, flags=re.IGNORECASE)
    if m:
        return m.group(1).strip()
    return address


async def geocode(address: str) -> dict | None:
    """Returns {"lat": float, "lon": float, "city": str} or None on failure."""
    db = _conn()
    row = db.execute("SELECT lat, lon, city FROM cache WHERE address = ?", (address,)).fetchone()
    db.close()
    if row:
        return {"lat": row[0], "lon": row[1], "city": row[2] or ""}

    # Try with standard cleaning first, then bare-address fallback
    queries = [_clean_for_geocoding(address)]
    bare = _strip_to_bare_address(queries[0])
    if bare != queries[0]:
        queries.append(bare)

    for query in queries:
        result = await _nominatim_query(query)
        if result:
            db2 = _conn()
            db2.execute("INSERT OR REPLACE INTO cache VALUES (?, ?, ?, ?)", (address, result["lat"], result["lon"], result["city"]))
            db2.commit()
            db2.close()
            return result

    return None


async def _nominatim_query(query: str) -> dict | None:
    async with _sem:
        try:
            async with httpx.AsyncClient(headers={"User-Agent": _UA}, timeout=10) as client:
                resp = await client.get(
                    _NOMINATIM,
                    params={
                        "q": f"{query}, Ontario, Canada",
                        "format": "json",
                        "limit": 1,
                        "addressdetails": 1,
                    },
                )
                data = resp.json()
        except Exception:
            await asyncio.sleep(1.1)
            return None
        finally:
            await asyncio.sleep(1.1)  # Nominatim ToS: max 1 req/sec

    if not data:
        return None

    hit = data[0]
    lat = float(hit["lat"])
    lon = float(hit["lon"])
    addr_obj = hit.get("address", {})
    city = (
        addr_obj.get("city")
        or addr_obj.get("town")
        or addr_obj.get("municipality")
        or addr_obj.get("suburb")
        or addr_obj.get("county")
        or ""
    )
    return {"lat": lat, "lon": lon, "city": city}
