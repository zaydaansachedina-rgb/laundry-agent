import json
import logging
import os
import asyncio
import anthropic
from datetime import date
from dotenv import load_dotenv
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import (
    Application, CommandHandler, MessageHandler,
    CallbackQueryHandler, ConversationHandler, filters, ContextTypes
)
from agents.laundry import run_laundry_agent
from tools.excel import build_excel
from tools.classify import classify_areas, assign_drivers
from tools.optimoroute import upload_and_plan
from agents.checker import double_check

load_dotenv()
logging.basicConfig(level=logging.INFO)

WAITING_FOR_PHOTOS = 1
WAITING_FOR_DRYCLEAN = 2
WAITING_FOR_DRYCLEAN_PHOTOS = 3
WAITING_FOR_APPROVAL = 4
WAITING_FOR_EDIT = 5

PHOTO_FILTER = filters.PHOTO | filters.Document.IMAGE

_anthropic_client = None

def get_anthropic():
    global _anthropic_client
    if _anthropic_client is None:
        _anthropic_client = anthropic.Anthropic(api_key=os.getenv("ANTHROPIC_API_KEY"))
    return _anthropic_client


async def laundry_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.user_data["photos"] = []
    context.user_data["dc_photos"] = []
    await update.message.reply_text(
        "Send me today's dropoff photo(s). Type /done when finished."
    )
    return WAITING_FOR_PHOTOS


async def handle_photo(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.message.photo:
        file = await update.message.photo[-1].get_file()
    else:
        file = await update.message.document.get_file()

    idx = len(context.user_data["photos"])
    path = f"/tmp/dropoff_photo_{idx}.jpg"
    await file.download_to_drive(path)
    context.user_data["photos"].append(path)

    count = len(context.user_data["photos"])
    await update.message.reply_text(
        f"Photo {count} received. Send another or type /done."
    )
    return WAITING_FOR_PHOTOS


async def done_dropoffs(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not context.user_data.get("photos"):
        await update.message.reply_text("No photos received yet. Send a photo first.")
        return WAITING_FOR_PHOTOS

    keyboard = [[
        InlineKeyboardButton("Yes", callback_data="dc_yes"),
        InlineKeyboardButton("No, proceed", callback_data="dc_no"),
    ]]
    await update.message.reply_text(
        "Any dry cleaning orders?",
        reply_markup=InlineKeyboardMarkup(keyboard),
    )
    return WAITING_FOR_DRYCLEAN


async def handle_dryclean_choice(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()

    if query.data == "dc_yes":
        context.user_data["dc_text_stops"] = []
        await query.edit_message_text(
            "Send me the dry cleaning photo(s) or paste the order text. Type /done when finished."
        )
        return WAITING_FOR_DRYCLEAN_PHOTOS
    else:
        await query.edit_message_text("Got it — processing now, give me a minute...")
        return await _run_agent(query.message, context)


async def handle_dc_photo(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.message.photo:
        file = await update.message.photo[-1].get_file()
    else:
        file = await update.message.document.get_file()

    idx = len(context.user_data["dc_photos"])
    path = f"/tmp/dc_photo_{idx}.jpg"
    await file.download_to_drive(path)
    context.user_data["dc_photos"].append(path)

    count = len(context.user_data["dc_photos"])
    await update.message.reply_text(
        f"DC photo {count} received. Send another, paste text, or type /done."
    )
    return WAITING_FOR_DRYCLEAN_PHOTOS


async def handle_dc_text(update: Update, context: ContextTypes.DEFAULT_TYPE):
    text = update.message.text.strip()

    def _call():
        return get_anthropic().messages.create(
            model="claude-haiku-4-5-20251001",
            max_tokens=1000,
            messages=[{
                "role": "user",
                "content": f"""Parse this dry cleaning order list for a Toronto laundry concierge service.
Extract every order. For each return:
- customer_name: customer name
- address: full address including unit if present
- packages: number of packages as integer (default 1 if not mentioned)
- driver: "A" or "K" if specified, otherwise "A"

Text:
{text}

Return ONLY a JSON array, no explanation.
Example: [{{"customer_name": "John Smith", "address": "123 King St", "packages": 2, "driver": "A"}}]"""
            }]
        )

    await update.message.reply_text("Parsing text...")
    try:
        response = await asyncio.to_thread(_call)
        raw = response.content[0].text.strip()
        if raw.startswith("```"):
            raw = raw.split("```")[1]
            if raw.startswith("json"):
                raw = raw[4:]
        rows = json.loads(raw.strip())

        if "dc_text_stops" not in context.user_data:
            context.user_data["dc_text_stops"] = []

        for row in rows:
            if row.get("address"):
                context.user_data["dc_text_stops"].append({
                    "customer_name": row.get("customer_name", ""),
                    "address": row["address"],
                    "packages": int(row.get("packages", 1)),
                    "type": "drop DC",
                    "driver": row.get("driver", "A").upper(),
                    "area": None,
                    "source": "text",
                })

        await update.message.reply_text(
            f"Got {len(rows)} orders from text. Send another photo/text or type /done."
        )
    except Exception as e:
        logging.exception("DC text parse failed")
        await update.message.reply_text(f"Couldn't parse that text: {e}\nTry again or type /done.")

    return WAITING_FOR_DRYCLEAN_PHOTOS


async def done_dryclean(update: Update, context: ContextTypes.DEFAULT_TYPE):
    has_photos = bool(context.user_data.get("dc_photos"))
    has_text = bool(context.user_data.get("dc_text_stops"))

    if not has_photos and not has_text:
        await update.message.reply_text("No dry cleaning orders received. Send a photo or paste text first.")
        return WAITING_FOR_DRYCLEAN_PHOTOS

    await update.message.reply_text("Got it — processing everything, give me a minute...")
    return await _run_agent(update.message, context)


async def _run_agent(message, context: ContextTypes.DEFAULT_TYPE):
    try:
        result = await run_laundry_agent(
            context.user_data.get("photos", []),
            context.user_data.get("dc_photos", []),
            context.user_data.get("dc_text_stops", []),
        )
        stops = result["stops"]
        context.user_data["stops"] = stops

        await message.reply_text("Double-checking the list...")
        flags = await double_check(stops)
        context.user_data["flags"] = flags

        return await _show_list(message, context)

    except Exception as e:
        logging.exception("Laundry agent failed")
        await message.reply_text(f"Something went wrong: {e}")
        return ConversationHandler.END


async def _show_list(message, context: ContextTypes.DEFAULT_TYPE):
    stops = context.user_data.get("stops", [])
    flags = context.user_data.get("flags", [])

    text = _format_stop_list(stops)

    if flags:
        flag_lines = ["⚠️ *Double-checker found issues:*"]
        for f in flags:
            flag_lines.append(f"• *{f['address']}*\n  ↳ {f['issue']}")
        text = "\n".join(flag_lines) + "\n\n" + text

    keyboard = [[
        InlineKeyboardButton("✅ Approve & send Excel", callback_data="approve"),
        InlineKeyboardButton("✏️ Edit list", callback_data="edit"),
        InlineKeyboardButton("❌ Cancel", callback_data="cancel"),
    ]]
    await message.reply_text(
        text,
        reply_markup=InlineKeyboardMarkup(keyboard),
        parse_mode="Markdown",
    )
    return WAITING_FOR_APPROVAL


async def handle_approval(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()

    if query.data == "approve":
        await query.edit_message_text("Building Excel file...")
        try:
            stops = context.user_data.get("stops", [])
            excel_path = build_excel(stops)
            filename = f"route_{date.today().strftime('%Y-%m-%d')}.xlsx"
            await query.edit_message_text("✅ Here is today's route:")
            with open(excel_path, "rb") as f:
                await query.message.reply_document(
                    document=f,
                    filename=filename,
                    caption=f"Route for {date.today().strftime('%B %d, %Y')}",
                )
            # Send Arif's stops to OptimoRoute for optimization
            arif_count = sum(1 for s in stops if s.get("driver", "A") == "A")
            if arif_count > 0 and os.getenv("OPTIMOROUTE_API_KEY"):
                await query.message.reply_text(f"Sending {arif_count} stops to OptimoRoute...")
                try:
                    or_result = await upload_and_plan(stops)
                    icon = "✅" if or_result["success"] else "⚠️"
                    await query.message.reply_text(f"{icon} {or_result['message']}")
                except Exception as e:
                    logging.exception("OptimoRoute upload failed")
                    await query.message.reply_text(f"⚠️ OptimoRoute upload failed: {e}")

        except Exception as e:
            logging.exception("Excel build failed")
            await query.edit_message_text(f"Failed to build Excel: {e}")
        return ConversationHandler.END

    elif query.data == "edit":
        await query.answer()
        await query.message.reply_text(
            "What would you like to change? You can add or remove stops.\n\n"
            "Examples:\n"
            "• Add: 123 Yonge St, drop, 2 packages\n"
            "• Add: 45 King West, pickup, for Kristina\n"
            "• Remove: Lamb Salon\n"
            "• Remove: the Scarborough dental one"
        )
        return WAITING_FOR_EDIT

    else:
        await query.edit_message_text("Cancelled.")
        return ConversationHandler.END


async def handle_edit(update: Update, context: ContextTypes.DEFAULT_TYPE):
    instruction = update.message.text.strip()
    stops = context.user_data.get("stops", [])

    await update.message.reply_text("Applying change...")

    try:
        updated_stops = await _apply_edit(instruction, stops)
        context.user_data["stops"] = updated_stops
        await update.message.reply_text("Done. Here's the updated list:")
        return await _show_list(update.message, context)
    except Exception as e:
        logging.exception("Edit failed")
        await update.message.reply_text(f"Couldn't apply that change: {e}\n\nTry again or tap Approve to continue.")
        return await _show_list(update.message, context)


async def _apply_edit(instruction: str, stops: list) -> list:
    stops_summary = json.dumps([
        {"address": s.get("address"), "customer_name": s.get("customer_name"), "type": s.get("type"), "driver": s.get("driver", "A")}
        for s in stops
    ], indent=2)

    def _call():
        return get_anthropic().messages.create(
            model="claude-haiku-4-5-20251001",
            max_tokens=1000,
            messages=[{
                "role": "user",
                "content": f"""You are helping edit a Toronto laundry delivery route list.

Current stops:
{stops_summary}

User instruction: "{instruction}"

Return ONE of these JSON formats:

ADD a stop:
{{"action": "add", "address": "...", "type": "drop", "packages": 1, "driver": "A"}}

REMOVE a stop (fuzzy match address or customer name):
{{"action": "remove", "addresses": ["exact address from list", "another if multiple"]}}

MOVE stops to a different driver (A or K):
{{"action": "move", "addresses": ["exact address from list", "..."], "driver": "K"}}

Return ONLY valid JSON, no explanation. For remove/move, use the exact addresses as they appear in the list above."""
            }]
        )

    response = await asyncio.to_thread(_call)
    text = response.content[0].text.strip()
    if text.startswith("```"):
        text = text.split("```")[1]
        if text.startswith("json"):
            text = text[4:]

    edit = json.loads(text.strip())

    # Handle both single address (string) and multiple (list)
    if edit["action"] == "remove":
        targets = [a.lower() for a in edit.get("addresses", [edit.get("address", "")])]
        stops = [s for s in stops if not any(t in s.get("address", "").lower() for t in targets)]

    elif edit["action"] == "move":
        targets = [a.lower() for a in edit.get("addresses", [])]
        new_driver = edit.get("driver", "A").upper()
        areas = await classify_areas([s["address"] for s in stops if any(t in s.get("address", "").lower() for t in targets)])
        area_map = {}
        matched = [s for s in stops if any(t in s.get("address", "").lower() for t in targets)]
        for stop, area in zip(matched, areas):
            area_map[stop["address"]] = area
        for stop in stops:
            if any(t in stop.get("address", "").lower() for t in targets):
                stop["driver"] = new_driver
                if stop["address"] in area_map:
                    stop["area"] = area_map[stop["address"]]

    elif edit["action"] == "add":
        address = edit["address"]
        areas = await classify_areas([address])
        drivers = await assign_drivers([address])
        stops.append({
            "address": address,
            "customer_name": "",
            "type": edit.get("type", "drop"),
            "packages": int(edit.get("packages", 1)),
            "driver": edit.get("driver", drivers[0]).upper(),
            "area": areas[0],
            "source": "manual",
        })

    return stops


async def cancel(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text("Cancelled.")
    return ConversationHandler.END


def _format_stop_list(stops: list) -> str:
    lines = ["*Today's route:*\n"]
    total = 0

    for driver_key, driver_name in [("A", "Arif"), ("K", "Kristina")]:
        driver_stops = [s for s in stops if s.get("driver", "A") == driver_key]
        if not driver_stops:
            continue

        lines.append(f"*── {driver_name} ──*")
        for s in sorted(driver_stops, key=lambda x: x.get("address", "").lower()):
            pkg = s.get("packages", 1)
            pkg_str = f" (x{pkg})" if pkg > 1 else ""
            lines.append(f"  {s['address']} — {s['type'].upper()}{pkg_str}")
            total += 1
        lines.append("")

    lines.append(f"Total stops: {total}")
    return "\n".join(lines)


def main():
    token = os.getenv("TELEGRAM_TOKEN")
    app = Application.builder().token(token).build()

    conv = ConversationHandler(
        entry_points=[CommandHandler("laundry", laundry_command)],
        states={
            WAITING_FOR_PHOTOS: [
                MessageHandler(PHOTO_FILTER, handle_photo),
                CommandHandler("done", done_dropoffs),
            ],
            WAITING_FOR_DRYCLEAN: [
                CallbackQueryHandler(handle_dryclean_choice),
            ],
            WAITING_FOR_DRYCLEAN_PHOTOS: [
                MessageHandler(PHOTO_FILTER, handle_dc_photo),
                MessageHandler(filters.TEXT & ~filters.COMMAND, handle_dc_text),
                CommandHandler("done", done_dryclean),
            ],
            WAITING_FOR_APPROVAL: [
                CallbackQueryHandler(handle_approval),
            ],
            WAITING_FOR_EDIT: [
                MessageHandler(filters.TEXT & ~filters.COMMAND, handle_edit),
            ],
        },
        fallbacks=[CommandHandler("cancel", cancel)],
        per_message=False,
    )

    app.add_handler(conv)
    app.run_polling()


if __name__ == "__main__":
    main()
