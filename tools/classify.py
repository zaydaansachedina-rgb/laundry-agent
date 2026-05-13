import json
import asyncio
import anthropic
import os
from dotenv import load_dotenv

load_dotenv()

_client = None

def get_client():
    global _client
    if _client is None:
        _client = anthropic.Anthropic(api_key=os.getenv("ANTHROPIC_API_KEY"))
    return _client


def _parse_json(text: str, length: int, default: str) -> list:
    text = text.strip()
    if text.startswith("```"):
        text = text.split("```")[1]
        if text.startswith("json"):
            text = text[4:]
    text = text.strip()
    if not text:
        return [default] * length
    try:
        result = json.loads(text)
        while len(result) < length:
            result.append(default)
        return result[:length]
    except json.JSONDecodeError:
        return [default] * length


async def classify_areas(addresses: list) -> list:
    if not addresses:
        return []

    addr_list = "\n".join(f"{i+1}. {addr}" for i, addr in enumerate(addresses))

    def _call():
        return get_client().messages.create(
            model="claude-haiku-4-5-20251001",
            max_tokens=500,
            messages=[{
                "role": "user",
                "content": f"""Classify each Toronto-area address into exactly one of: EAST, WEST, CENTRAL, SOUTH.

Guidelines:
- EAST: Scarborough, East York, Leslieville, Beaches, Danforth, east of the DVP
- WEST: Etobicoke, Roncesvalles, High Park, Parkdale, west of Bathurst generally
- CENTRAL: Downtown core, Midtown, Yonge corridor, Annex, Church-Wellesley, North York
- SOUTH: Waterfront, Harbourfront, Lake Shore Blvd, Queens Quay

Addresses:
{addr_list}

Return ONLY a JSON array of strings in the same order as the input.
Example: ["EAST", "CENTRAL", "WEST", "SOUTH"]"""
            }]
        )

    try:
        response = await asyncio.to_thread(_call)
        text = response.content[0].text
        return _parse_json(text, len(addresses), "CENTRAL")
    except Exception:
        return ["CENTRAL"] * len(addresses)


# Outer suburb cities that always go to Kristina.
# "scarborough" is intentionally excluded — OpenStreetMap labels streets like
# "Sheppard Ave East" as Scarborough even near Yonge. Coordinates handle it instead.
_K_CITIES = frozenset([
    "ajax", "pickering", "whitby", "oshawa", "clarington",
    "markham", "stouffville", "richmond hill", "thornhill",
    "vaughan", "woodbridge", "king", "aurora", "newmarket",
    "mississauga", "brampton", "oakville", "burlington", "milton",
    "hamilton",
])


def _driver_from_geo(lat: float, lon: float, city: str) -> str:
    """
    Classify a geocoded address as driver A (Arif) or K (Kristina).

    Coordinates are checked first. City name is a last-resort fallback for
    addresses that pass all coordinate rules (e.g. east Mississauga).
    """
    # Far east suburbs: Ajax, Pickering, Whitby, Oshawa, far-east Markham
    if lon > -79.12:
        return "K"
    # Far west suburbs: Mississauga west, Brampton, Oakville, Burlington, Milton
    if lon < -79.62:
        return "K"
    # Far north suburbs: Vaughan, Woodbridge, Richmond Hill, Thornhill
    if lat > 43.83:
        return "K"

    # Scarborough: east of Victoria Park Ave (lon > -79.31)
    # This correctly catches all real Scarborough addresses without relying on city name.
    if lon > -79.31:
        return "K"

    # Yonge/North York corridor north of Lawrence Ave → Kristina
    # Covers Willowdale, North York centre, Yonge/Sheppard/Finch area
    # Lawrence Ave is approximately lat 43.726
    if lat > 43.726 and -79.42 < lon < -79.37:
        return "K"

    # West of Humber River (lon < -79.47)
    if lon < -79.47:
        # South Etobicoke (Mimico, Long Branch, Alderwood, Humber Bay) → Arif
        if lat < 43.63:
            return "A"
        # Central/North Etobicoke, Rexdale → Kristina
        return "K"

    # York (Weston, Mount Dennis, Silverthorn, Fairbank, Rockcliffe-Smythe)
    # Boundary at -79.46 keeps North York streets near Allen Rd (De Boers, Ruddington)
    # firmly on the Arif side; only clearly York addresses cross this line.
    if lon < -79.46 and lat > 43.665:
        return "K"

    # City name as final safety net for edge cases (e.g. east Mississauga addresses
    # with lon around -79.58 that passed the coordinate rules above)
    city_lower = city.lower().strip()
    if any(c in city_lower for c in _K_CITIES):
        return "K"

    return "A"


async def _claude_assign_drivers(addresses: list) -> list:
    addr_list = "\n".join(f"{i+1}. {addr}" for i, addr in enumerate(addresses))

    def _call():
        return get_client().messages.create(
            model="claude-sonnet-4-6",
            max_tokens=500,
            messages=[{
                "role": "user",
                "content": f"""Assign each address to driver A or K for a laundry delivery service in the Greater Toronto Area.

DRIVER A (Arif) — Core Toronto west/central only:
- Downtown, Midtown, Uptown, Annex, Forest Hill, Rosedale, Yorkville, Church-Wellesley
- Etobicoke south only (Mimico, Long Branch, New Toronto, Alderwood, Humber Bay)
- North York (Willowdale, Bathurst Manor, Lawrence Park, Yonge/Sheppard corridor, Don Mills, Flemingdon Park, Leaside)
- East York (Danforth, Greektown, Woodbine, O'Connor, Thorncliffe Park)

DRIVER K (Kristina) — Scarborough, York, and all suburbs:
- ALL of Scarborough (Birch Cliff, Cliffside, Kingston Rd, Guildwood, West Hill, Malvern, Rouge, Agincourt, Scarborough Town Centre, Ellesmere, Morningside)
- Rexdale and central Etobicoke (Islington Village, Kingsview Village, Thistletown)
- ALL of York (Weston, Mount Dennis, Rockcliffe-Smythe, Fairbank, Silverthorn)
- WEST suburbs: Mississauga, Brampton, Oakville, Milton, Burlington
- NORTH suburbs: Vaughan, Woodbridge, Richmond Hill, Thornhill
- EAST suburbs: Markham, Stouffville, Pickering, Ajax, Whitby, Oshawa

Addresses:
{addr_list}

Return ONLY a JSON array of "A" or "K" strings in the same order as the input.
Example: ["A", "K", "A", "K"]"""
            }]
        )

    try:
        response = await asyncio.to_thread(_call)
        text = response.content[0].text
        return _parse_json(text, len(addresses), "A")
    except Exception:
        return ["A"] * len(addresses)


async def assign_drivers(addresses: list) -> list:
    if not addresses:
        return []

    from tools.geocode import geocode

    geo_results = await asyncio.gather(*[geocode(a) for a in addresses])

    drivers = []
    for addr, geo in zip(addresses, geo_results):
        if geo is not None:
            drivers.append(_driver_from_geo(geo["lat"], geo["lon"], geo["city"]))
        else:
            # Geocoding failed — default to Arif. Most ungeocodeable within-Toronto
            # addresses are in the core (Arif zone). The user can edit via Telegram.
            drivers.append("A")

    return drivers
