"""
Run this locally to watch the Road Warrior automation in a real browser window.
The browser will open on your screen and you can see every step happen.

Usage (from C:\\LaundryAgent in PowerShell):
    python test_roadwarrior.py
"""
import asyncio
from dotenv import load_dotenv
from tools.roadwarrior import upload_to_roadwarrior

load_dotenv()

# A small sample of Arif's typical stops — just enough to see the full flow
TEST_STOPS = [
    {"address": "775 King St West, Toronto", "driver": "A", "type": "drop"},
    {"address": "413 Spadina Rd, Toronto",   "driver": "A", "type": "drop"},
    {"address": "105 George St, Toronto",    "driver": "A", "type": "drop"},
]

async def main():
    print("Opening browser — watch what happens...")
    result = await upload_to_roadwarrior(TEST_STOPS, headless=False)
    print(f"\nDone.")
    print(f"  Uploaded : {result['uploaded']} stops")
    print(f"  Skipped  : {result['skipped']}")
    print(f"  Route URL: {result['url']}")

asyncio.run(main())
