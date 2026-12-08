"""Read-only public-holiday lookup for India.

Primary source: the Nager.Date public REST API (JSON, no key needed).
Fallback: Google Calendar's public "Holidays in India" iCalendar feed.

Why two sources? When this project was built (Nov 2026), Nager.Date answered
HTTP 204 (no content) for country code IN, i.e. it has no Indian data. The
Google feed is a public, read-only HTTP GET endpoint that does include Indian
holidays. Both calls use short timeouts and never raise to the caller: on
failure the function returns an explanatory message instead of crashing.
"""
from __future__ import annotations

from datetime import date
from functools import lru_cache

import requests

from backend import config

NAGER_URL = "https://date.nager.at/api/v3/PublicHolidays/{year}/{country}"
GOOGLE_INDIA_ICS = ("https://calendar.google.com/calendar/ical/"
                    "en.indian%23holiday%40group.v.calendar.google.com/public/basic.ics")


@lru_cache(maxsize=8)
def _nager(year: int, country: str) -> tuple:
    resp = requests.get(NAGER_URL.format(year=year, country=country), timeout=config.HTTP_TIMEOUT_SECONDS)
    if resp.status_code != 200 or not resp.content:
        return ()
    return tuple(
        (h["date"], h.get("localName") or h["name"], "Public holiday") for h in resp.json()
    )


@lru_cache(maxsize=1)
def _google_india() -> tuple:
    resp = requests.get(GOOGLE_INDIA_ICS, timeout=config.HTTP_TIMEOUT_SECONDS)
    resp.raise_for_status()
    # Minimal iCalendar parsing: we only need DTSTART, SUMMARY and DESCRIPTION.
    text = resp.text.replace("\r\n ", "").replace("\n ", "")  # unfold wrapped lines
    events, current = [], {}
    for line in text.splitlines():
        if line == "BEGIN:VEVENT":
            current = {}
        elif line == "END:VEVENT":
            if "date" in current:
                events.append((current["date"], current.get("name", "Holiday"), current.get("kind", "")))
        elif line.startswith("DTSTART"):
            raw = line.split(":", 1)[1][:8]
            current["date"] = f"{raw[:4]}-{raw[4:6]}-{raw[6:8]}"
        elif line.startswith("SUMMARY:"):
            current["name"] = line[len("SUMMARY:"):]
        elif line.startswith("DESCRIPTION:"):
            desc = line[len("DESCRIPTION:"):]
            current["kind"] = "Public holiday" if desc.startswith("Public holiday") else "Observance"
    return tuple(sorted(events))


def get_holidays(start: date, end: date, include_observances: bool = False) -> dict:
    """Return {'holidays': [...], 'source': str, 'error': str|None}."""
    country = config.HOLIDAY_COUNTRY
    result = {"holidays": [], "source": None, "error": None}
    try:
        rows = []
        for year in range(start.year, end.year + 1):
            rows.extend(_nager(year, country))
        source = "Nager.Date REST API"
        if not rows and country == "IN":
            rows = list(_google_india())
            source = "Google public calendar feed (Holidays in India)"
        result["source"] = source
        for d, name, kind in rows:
            day = date.fromisoformat(d)
            if start <= day <= end and (include_observances or kind == "Public holiday"):
                result["holidays"].append({"date": d, "name": name, "type": kind})
    except (requests.RequestException, ValueError, KeyError) as exc:
        result["error"] = f"Holiday service unavailable ({type(exc).__name__}). Planning continues without holiday data."
    return result
