import asyncio
import json
import os
import anthropic
from tools.geocode import geocode
from tools.classify import _driver_from_geo

_client = None


def _get_client():
    global _client
    if _client is None:
        _client = anthropic.Anthropic(api_key=os.getenv("ANTHROPIC_API_KEY"))
    return _client


async def double_check(stops: list) -> list[dict]:
    """
    Run three independent checks on the stop list.
    Returns a list of flags: [{"address": str, "issue": str}, ...]
    """
    flags_geo, flags_claude = await asyncio.gather(
        _geocode_check(stops),
        _claude_review(stops),
    )

    # Merge, deduplicate by (address, issue)
    seen = set()
    merged = []
    for f in flags_geo + flags_claude:
        key = (f["address"], f["issue"])
        if key not in seen:
            seen.add(key)
            merged.append(f)

    return merged


async def _geocode_check(stops: list) -> list[dict]:
    """
    Flag addresses that couldn't be geocoded (likely misread),
    and flag stops where the stored driver disagrees with coordinates.
    """
    geo_results = await asyncio.gather(*[geocode(s["address"]) for s in stops])

    flags = []
    for stop, geo in zip(stops, geo_results):
        addr = stop["address"]
        if geo is None:
            flags.append({"address": addr, "issue": "Address not found — may be misread"})
            continue

        coord_driver = _driver_from_geo(geo["lat"], geo["lon"], geo["city"])
        stored_driver = stop.get("driver", "A")
        if coord_driver != stored_driver:
            name_map = {"A": "Arif", "K": "Kristina"}
            flags.append({
                "address": addr,
                "issue": (
                    f"Driver mismatch — assigned to {name_map[stored_driver]} "
                    f"but coordinates say {name_map[coord_driver]}"
                ),
            })

    return flags


async def _claude_review(stops: list) -> list[dict]:
    """
    Fresh Claude pass on the structured list — catches garbled names,
    suspicious package counts, and anything that doesn't look like a
    real Toronto delivery stop.
    """
    stop_list = json.dumps([
        {
            "address": s.get("address"),
            "type": s.get("type"),
            "packages": s.get("packages", 1),
            "driver": s.get("driver", "A"),
        }
        for s in stops
    ], indent=2)

    prompt = f"""You are a quality-checker for a Toronto laundry delivery route.

Review this stop list and flag anything suspicious. Look for:
- Street names that look garbled or misspelled (e.g. "Kin St" instead of "King St")
- Street numbers that look implausible for Toronto (e.g. 99999)
- Package counts that seem unreasonably high (more than 10 for a single stop)
- Addresses missing a street number entirely
- Addresses that are clearly not in the Greater Toronto Area

Do NOT flag valid Toronto addresses just because you don't recognise them.
Do NOT flag driver assignment — that is handled separately.

Stop list:
{stop_list}

Return a JSON array of objects for each issue found.
If nothing is suspicious return an empty array [].
Format: [{{"address": "exact address from list", "issue": "short description"}}]
Return ONLY valid JSON, no explanation."""

    def _call():
        return _get_client().messages.create(
            model="claude-haiku-4-5-20251001",
            max_tokens=800,
            messages=[{"role": "user", "content": prompt}],
        )

    try:
        response = await asyncio.to_thread(_call)
        text = response.content[0].text.strip()
        if text.startswith("```"):
            text = text.split("```")[1]
            if text.startswith("json"):
                text = text[4:]
        return json.loads(text.strip())
    except Exception:
        return []
