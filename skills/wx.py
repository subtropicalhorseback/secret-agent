"""
wx.py — Chip Weather Skill
===========================
Merged !wx command: lookup and scheduled location override.

Usage:
  !wx                      current weather at the home location
  !wx Chicago              lookup Chicago
  !wx Chicago 7            set Chicago as scheduled location for 7 days
  !wx reset                reset scheduled location to home

NOTE: wttr.in has known accuracy issues (backlog May 2026).
TODO: Evaluate Tomorrow.io or OpenWeatherMap as replacement.

Weather alerts are skills/watches.py (NWS, every 15 min). The old wttr.in rain
checker here was never started and was removed 3 Dec 2026.
"""

import os
import aiohttp
from datetime import datetime, timedelta
from dotenv import load_dotenv

import os as _os, sys as _sys
_cc = _os.path.dirname(_os.path.abspath(__file__))
while _cc != "/" and not _os.path.exists(_os.path.join(_cc, "chip_config.py")):
    _cc = _os.path.dirname(_cc)
if _cc not in _sys.path:
    _sys.path.insert(0, _cc)
from chip_config import WORKSPACE
load_dotenv(f"{WORKSPACE}/.env")

SIGNAL_URL = os.getenv("SIGNAL_API_URL", "http://localhost:8080").rstrip("/")
SENDER     = os.getenv("SENDER_NUMBER")

from chip_config import HOME_LOCATION as DEFAULT_LOCATION

# Per-sender location overrides — in-memory, resets on restart
# Populated by coordinator on !wx <location> <days>
wx_overrides = {}

# ─── wttr.in fetch ────────────────────────────────────────────────────────────

async def fetch_wttr(session, location):
    loc = location.replace(" ", "+")
    url = f"https://wttr.in/{loc}?format=j1"
    async with session.get(url, timeout=aiohttp.ClientTimeout(total=15)) as resp:
        resp.raise_for_status()
        return await resp.json(content_type=None)

def format_summary(data, location):
    cur   = data["current_condition"][0]
    today = data["weather"][0]
    tom   = data["weather"][1]

    desc        = cur["weatherDesc"][0]["value"]
    temp        = cur["temp_F"]
    feels       = cur["FeelsLikeF"]
    humid       = cur["humidity"]
    wind        = cur["windspeedMiles"]
    wdir        = cur["winddir16Point"]

    hi          = today["maxtempF"]
    lo          = today["mintempF"]
    hourly      = today["hourly"]
    rain_pct    = max(int(h["chanceofrain"])    for h in hourly)
    thunder_pct = max(int(h["chanceofthunder"]) for h in hourly)
    precip      = sum(float(h["precipInches"])  for h in hourly)

    tom_hi      = tom["maxtempF"]
    tom_lo      = tom["mintempF"]
    tom_hourly  = tom["hourly"]
    tom_rain    = max(int(h["chanceofrain"])   for h in tom_hourly)
    tom_precip  = sum(float(h["precipInches"]) for h in tom_hourly)

    rain_flag    = " ⚠️" if rain_pct    >= 70 else ""
    thunder_flag = " ⚡" if thunder_pct >= 30 else ""
    tom_flag     = " ⚠️" if tom_rain    >= 70 else ""

    today_line = f"Today: Hi {hi}° / Lo {lo}° | Rain: {rain_pct}%{rain_flag}{thunder_flag}"
    if precip > 0.01:
        today_line += f" ~{precip:.2f}in"

    tom_line = f"Tomorrow: Hi {tom_hi}° / Lo {tom_lo}° | Rain: {tom_rain}%{tom_flag}"
    if tom_precip > 0.01:
        tom_line += f" ~{tom_precip:.2f}in"

    return "\n".join([
        f"{location}",
        f"Now: {desc} {temp}°F (feels {feels}°F) | {humid}% humidity | {wind}mph {wdir}",
        today_line,
        tom_line,
    ])

# ─── Location override management ─────────────────────────────────────────────

def get_location(sender):
    ov = wx_overrides.get(sender, {})
    if ov.get("location") and ov.get("expires"):
        if datetime.now() < ov["expires"]:
            return ov["location"]
        else:
            wx_overrides.pop(sender, None)
    return DEFAULT_LOCATION

def set_location(sender, location, days):
    wx_overrides[sender] = {
        "location": location,
        "expires":  datetime.now() + timedelta(days=days),
    }

# ─── Main handler ─────────────────────────────────────────────────────────────

async def get_weather(session, sender, args):
    """
    Called by coordinator handle_wx().
    Returns (answer, tag).
    """
    from coordinator import TAGS
    tag = TAGS["chip"]

    args = (args or "").strip()

    # !wx reset
    if args.lower() == "reset":
        wx_overrides.pop(sender, None)
        return f"Scheduled weather reset to {DEFAULT_LOCATION}.", tag

    # !wx <location> <days> — set override
    parts = args.split()
    if len(parts) >= 2 and parts[-1].isdigit():
        location = " ".join(parts[:-1])
        days     = int(parts[-1])
        set_location(sender, location, days)
        try:
            data   = await fetch_wttr(session, location)
            answer = format_summary(data, location)
            answer = f"Location set to {location} for {days} day(s).\n\n{answer}"
        except Exception as e:
            answer = f"Location set to {location} for {days} days. Lookup failed: {e}"
        return answer, tag

    # !wx <location> — one-time lookup
    if args and not args[-1].isdigit():
        location = args
    else:
        location = get_location(sender)

    try:
        data   = await fetch_wttr(session, location)
        answer = format_summary(data, location)
    except Exception as e:
        answer = f"Weather lookup failed for {location}: {e}"

    return answer, tag
