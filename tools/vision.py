import json
import base64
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


async def extract_dropoffs_from_photo(photo_path: str, dry_clean: bool = False) -> list:
    with open(photo_path, "rb") as f:
        image_data = base64.standard_b64encode(f.read()).decode("utf-8")

    ext = photo_path.lower().rsplit(".", 1)[-1]
    media_type = {"jpg": "image/jpeg", "jpeg": "image/jpeg", "png": "image/png"}.get(ext, "image/jpeg")

    def _call():
        return get_client().messages.create(
            model="claude-opus-4-7",
            max_tokens=2000,
            messages=[{
                "role": "user",
                "content": [
                    {
                        "type": "image",
                        "source": {"type": "base64", "media_type": media_type, "data": image_data},
                    },
                    {
                        "type": "text",
                        "text": """This is a handwritten delivery list for a laundry concierge service in Toronto.
The table has four columns: CUSTOMER NAME, ADDRESS, # PACKAGES, LBS.

Extract every row. For each row return:
- customer_name: the customer name
- address: the full street address exactly as written. If a unit/apt number appears after the street number (e.g. "123 King St 4C" or "123 King St, Unit 4C"), write it exactly as shown — NEVER write "Unit" twice. If the address is unclear, a single word, or just a neighbourhood name, write null.
- packages: number of packages as an integer (default 1 if blank or unclear)
- driver: look in the # PACKAGES or LBS column for a letter "A" or "K" (may be highlighted or written alongside the number). Use "A" if not present or unclear.

Skip any row where the address is completely unreadable or is just a neighbourhood name like "Downtown".

Return ONLY a JSON array, no explanation or markdown. Example:
[
  {"customer_name": "Ajax By The Lake Dental", "address": "255 Salem Rd, Unit 7", "packages": 2, "driver": "A"},
  {"customer_name": "Lamb Salon", "address": "35 Bellair St", "packages": 2, "driver": "K"}
]"""
                    }
                ],
            }]
        )

    response = await asyncio.to_thread(_call)
    text = response.content[0].text.strip()

    if text.startswith("```"):
        text = text.split("```")[1]
        if text.startswith("json"):
            text = text[4:]

    text = text.strip()
    if not text:
        return []
    rows = json.loads(text)

    stop_type = "drop DC" if dry_clean else "drop"

    stops = []
    for row in rows:
        if not row.get("address"):
            continue
        stops.append({
            "customer_name": row["customer_name"],
            "address": row["address"],
            "packages": int(row.get("packages", 1)),
            "type": stop_type,
            "driver": row.get("driver", "A").upper(),
            "area": None,  # classified centrally in laundry.py
            "source": "photo",
        })

    return stops
