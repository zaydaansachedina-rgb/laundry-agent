import httpx
import asyncio
import logging
from tools.geocode import geocode

_VROOM_URL = "https://api.vroom-project.org/"
_START_ADDRESS = "1 Toffee Court, Etobicoke, ON"
_start_geo: dict | None = None  # cached after first geocode


async def _get_start() -> dict | None:
    global _start_geo
    if _start_geo is None:
        _start_geo = await geocode(_START_ADDRESS)
    return _start_geo


async def optimize_and_link(stops: list) -> dict:
    """
    Optimize Arif's stops using Vroom API.
    Returns {"ordered_stops": list, "maps_links": list[str], "error": str|None}.
    """
    arif_stops = [s for s in stops if s.get("driver", "A") == "A"]
    if not arif_stops:
        return {"ordered_stops": [], "maps_links": [], "error": None}

    # Geocode all stops
    geo_results = await asyncio.gather(*[geocode(s["address"]) for s in arif_stops])

    # Build Vroom jobs for stops that geocoded successfully
    jobs = []
    geocoded_stops = []
    failed_stops = []
    for stop, geo in zip(arif_stops, geo_results):
        if geo:
            jobs.append({
                "id": len(jobs),
                "location": [geo["lon"], geo["lat"]],  # Vroom uses [lon, lat]
            })
            geocoded_stops.append(stop)
        else:
            failed_stops.append(stop)
            logging.warning(f"[Vroom] Could not geocode: {stop['address']}")

    if not jobs:
        return {"ordered_stops": arif_stops, "maps_links": [], "error": "Could not geocode any stops"}

    start = await _get_start()
    vehicle = {"id": 1}
    if start:
        vehicle["start"] = [start["lon"], start["lat"]]

    payload = {
        "vehicles": [vehicle],
        "jobs": jobs,
    }

    try:
        async with httpx.AsyncClient(timeout=30) as client:
            resp = await client.post(_VROOM_URL, json=payload)
            resp.raise_for_status()
            data = resp.json()
    except Exception as e:
        logging.warning(f"[Vroom] API call failed: {e} — returning unoptimized order")
        return {
            "ordered_stops": arif_stops,
            "maps_links": _build_maps_links(arif_stops),
            "error": str(e),
        }

    # Extract optimized job order from response
    routes = data.get("routes", [])
    if not routes:
        return {
            "ordered_stops": arif_stops,
            "maps_links": _build_maps_links(arif_stops),
            "error": "Vroom returned no routes",
        }

    steps = routes[0].get("steps", [])
    job_order = [s["job"] for s in steps if s.get("type") == "job"]

    ordered = [geocoded_stops[i] for i in job_order if i < len(geocoded_stops)]
    ordered += failed_stops  # append ungeocodeable stops at end

    return {
        "ordered_stops": ordered,
        "maps_links": _build_maps_links(ordered),
        "error": None,
    }


def _build_maps_links(stops: list) -> list[str]:
    """
    Build Google Maps navigation URLs.
    Each link holds up to 9 waypoints (10 points including origin).
    Returns a list of URLs (one per batch).
    """
    if not stops:
        return []

    # URL-encode addresses as path segments
    import urllib.parse

    origin = urllib.parse.quote("1 Toffee Court, Etobicoke, ON")
    links = []
    batch_size = 9

    for i in range(0, len(stops), batch_size):
        batch = stops[i:i + batch_size]
        waypoints = "/".join(urllib.parse.quote(s["address"] + ", Toronto, ON") for s in batch)
        url = f"https://www.google.com/maps/dir/{origin}/{waypoints}"
        links.append(url)

    return links
