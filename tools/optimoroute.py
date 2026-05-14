import httpx
import asyncio
import logging
import os
from datetime import date as _date
from tools.geocode import geocode

_BASE = "https://api.optimoroute.com/v1"


def _key():
    return os.getenv("OPTIMOROUTE_API_KEY", "")


async def upload_and_plan(stops: list, plan_date: str = None) -> dict:
    """
    Upload Arif's stops to OptimoRoute and trigger route optimization.
    Returns {"success": bool, "message": str}
    """
    if plan_date is None:
        plan_date = _date.today().strftime("%Y-%m-%d")

    arif_stops = [s for s in stops if s.get("driver", "A") == "A"]
    if not arif_stops:
        return {"success": True, "message": "No Arif stops to upload."}

    # Geocode all stops (already cached from driver assignment, so fast)
    geo_results = await asyncio.gather(*[geocode(s["address"]) for s in arif_stops])

    driver_serial = os.getenv("OPTIMOROUTE_DRIVER_SERIAL")
    orders = []
    skipped = []
    for i, (stop, geo) in enumerate(zip(arif_stops, geo_results)):
        if geo is None:
            skipped.append(stop["address"])
            logging.warning(f"[OptimoRoute] Skipping ungeocodeable stop: {stop['address']}")
            continue
        order = {
            "orderNo": f"laundry-{plan_date}-{i + 1}",
            "date": plan_date,
            "type": "D",
            "duration": 5,
            "location": {
                "address": stop["address"] + ", Toronto, ON, Canada",
                "locationName": stop.get("customer_name") or stop["address"],
                "latitude": geo["lat"],
                "longitude": geo["lon"],
            },
            "notes": f"{stop.get('type', 'drop').upper()} — {stop.get('packages', 1)} pkg(s)",
        }
        if driver_serial:
            order["assignedTo"] = {"serial": driver_serial}
        orders.append(order)

    if not orders:
        return {"success": False, "message": "Could not geocode any stops — nothing uploaded."}

    async with httpx.AsyncClient(timeout=30) as client:
        # Step 1: Upload orders
        r = await client.post(
            f"{_BASE}/create_or_update_orders",
            params={"key": _key()},
            json={"orders": orders},
        )
        r.raise_for_status()
        result = r.json()
        logging.info(f"[OptimoRoute] create_or_update_orders: {result}")
        if not result.get("success"):
            return {"success": False, "message": f"Order upload failed: {result}"}

        # Step 2: Start planning
        r2 = await client.post(
            f"{_BASE}/start_planning",
            params={"key": _key()},
            json={"date": plan_date, "balancing": "OFF", "startWith": "EMPTY"},
        )
        r2.raise_for_status()
        plan_result = r2.json()
        logging.info(f"[OptimoRoute] start_planning: {plan_result}")
        if not plan_result.get("success"):
            return {"success": False, "message": f"Planning failed: {plan_result}"}

        planning_id = plan_result.get("planningId")

    if not planning_id:
        return {"success": True, "message": f"✅ {len(arif_stops)} stops sent — optimization started."}

    # Step 3: Poll until finished (up to ~60s)
    for _ in range(30):
        await asyncio.sleep(2)
        async with httpx.AsyncClient(timeout=15) as client:
            r3 = await client.get(
                f"{_BASE}/get_planning_status",
                params={"key": _key(), "planningId": planning_id},
            )
            status_data = r3.json()
            status = status_data.get("status")
            pct = status_data.get("percentageComplete", 0)
            logging.info(f"[OptimoRoute] status={status} {pct}%")

            if status == "F":
                msg = f"✅ {len(orders)} stops optimized — Arif's app is ready."
                if skipped:
                    msg += f"\n⚠️ Could not geocode: " + ", ".join(skipped)
                return {"success": True, "message": msg}
            if status in ("E", "C"):
                return {
                    "success": False,
                    "message": f"OptimoRoute planning ended with status '{status}'.",
                }

    msg = f"✅ {len(orders)} stops sent to OptimoRoute — route optimization in progress."
    if skipped:
        msg += f"\n⚠️ Could not geocode: " + ", ".join(skipped)
    return {"success": True, "message": msg}
