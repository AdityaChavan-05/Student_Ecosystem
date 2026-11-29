"""Live hackathons and student events from verified, official sources.

The old opportunity radar was a hand-written list with relative day offsets.
This module replaces it with real listings pulled from the public APIs and
official pages that the platforms themselves use:

* **Devfolio** — public hackathon discovery API (verified hackathons).
* **Devpost** — public hackathon API (official submission windows).
* **Major League Hacking (MLH)** — official season schedule.
* **Luma** — public discover API for Pune/India tech events.
* **MIT-WPU** — the official college events page, reused from the campus scan.

Every record keeps its original apply link, source link and the official
cover/poster image supplied by the platform. If an image is missing, the event
page's ``og:image`` is fetched once and cached. Nothing is invented: a missing
date, prize or poster stays missing and the UI says so.

The module is deliberately best-effort. Any source can fail without breaking
the feed; the app layer keeps the last good database rows and labels the result
as stale.
"""

from __future__ import annotations

import hashlib
import html
import json
import logging
import re
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from urllib.parse import urlparse

import requests
from bs4 import BeautifulSoup

from config import Config
from database import get_cached_value, set_cached_value

logger = logging.getLogger(__name__)

DEVfolio_URL = (
    "https://api.devfolio.co/api/hackathons"
    "?hackathon_filter=upcoming&page=1"
)
DEVPOST_URL = "https://devpost.com/api/hackathons?status[]=open"
MLH_URL = "https://mlh.io/seasons/{year}/events"
LUMA_URL = "https://api.lu.ma/discover/get-paginated-events?pagination_limit=30"

SESSION = requests.Session()
SESSION.headers.update(
    {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/124.0 Safari/537.36 StudentEcosystem/3.0"
        ),
        "Accept": "application/json, text/html, */*",
    }
)

STUDENT_EVENT_KEYWORDS = (
    "hackathon",
    "hack",
    "ai",
    "artificial intelligence",
    "machine learning",
    "deep learning",
    "data",
    "developer",
    "coding",
    "code",
    "software",
    "web",
    "cloud",
    "cyber",
    "security",
    "blockchain",
    "web3",
    "robot",
    "hardware",
    "iot",
    "startup",
    "founder",
    "product",
    "design",
    "workshop",
    "conference",
    "summit",
    "meetup",
    "build",
    "open source",
)

NOISE_EVENT_KEYWORDS = (
    "party",
    "nightclub",
    "clubbing",
    "music festival",
    "standup",
    "stand-up",
    "comedy",
    "dating",
    "singles",
    "pub crawl",
    "bar crawl",
)

TRACK_KEYWORDS = (
    ("Hackathon", ("hackathon", "hack ", "build sprint", "hackfest")),
    ("Workshop", ("workshop", "bootcamp", "training", "masterclass")),
    ("Summit", ("summit", "conference", "conclave")),
    ("Contest", ("contest", "competition", "challenge", "cup")),
    ("Meetup", ("meetup", "meet-up", "community")),
)


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------

def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _clean(value: str, limit: int = 1200) -> str:
    """Strip markdown/HTML and collapse whitespace."""
    if not value:
        return ""
    text = html.unescape(str(value))
    if "<" in text and ">" in text:
        text = BeautifulSoup(text, "html.parser").get_text(" ", strip=True)
    text = re.sub(r"!\[[^\]]*\]\([^)]*\)", " ", text)  # markdown images
    text = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", text)  # markdown links
    text = re.sub(r"[*_`>#]+", " ", text)
    text = re.sub(r"\s+", " ", text).strip()
    return text[:limit]


def _date_only(value) -> str:
    """Return YYYY-MM-DD from an ISO timestamp/date, or an empty string."""
    if not value:
        return ""
    text = str(value).strip()
    match = re.match(r"^(\d{4}-\d{2}-\d{2})", text)
    if match:
        return match.group(1)
    return ""


def _safe_image(value: str) -> str:
    value = (value or "").strip()
    if value.startswith("//"):
        value = f"https:{value}"
    if not value.startswith(("http://", "https://")):
        return ""
    if any(token in value.lower() for token in ("pixel", "tracking", "1x1")):
        return ""
    return value


def _event_key(source: str, raw_id: str, title: str, starts_at: str) -> str:
    seed = f"{source}:{raw_id or title}:{starts_at[:10]}"
    return f"evt_{hashlib.sha1(seed.encode('utf-8', 'ignore')).hexdigest()[:14]}"


def _track_for(text: str) -> str:
    lowered = (text or "").lower()
    for track, words in TRACK_KEYWORDS:
        if any(word in lowered for word in words):
            return track
    return "Hackathon"


def _mode_for(*values: str) -> str:
    joined = " ".join(str(value or "") for value in values).lower()
    if "hybrid" in joined:
        return "Hybrid"
    if "online" in joined or "virtual" in joined or "remote" in joined:
        return "Online"
    if "in-person" in joined or "in person" in joined or "offline" in joined:
        return "In-Person"
    return "In-Person"


def _why_for(track: str, mode: str, tags: list[str]) -> str:
    tag_text = ", ".join(tags[:3]).lower()
    if track == "Hackathon":
        base = "A verified hackathon where you can ship a portfolio project and meet mentors."
    elif track == "Workshop":
        base = "A hands-on session that builds a skill you can use in projects and interviews."
    elif track == "Summit":
        base = "A chance to hear from practitioners and meet students working in your field."
    elif track == "Contest":
        base = "A ranked challenge that turns practice into a visible credential."
    else:
        base = "A real room of builders, useful for feedback and finding collaborators."
    if mode == "Online":
        base += " It is online, so you can join from campus."
    if tag_text:
        base += f" Focus: {tag_text}."
    return base[:320]


def _parse_devpost_dates(label: str) -> tuple[str, str, str]:
    """Parse Devpost's human date range into ISO start/end dates."""
    text = _clean(label, 120)
    if not text:
        return "", "", ""
    months = {
        name: index
        for index, name in enumerate(
            (
                "jan", "feb", "mar", "apr", "may", "jun",
                "jul", "aug", "sep", "oct", "nov", "dec",
            ),
            start=1,
        )
    }

    def month(value: str) -> int:
        return months.get(value[:3].lower(), 0)

    # "Oct 30 - Dec 04, 2026" or "Jan 05, 2027 - Feb 10, 2027"
    match = re.search(
        r"([A-Za-z]{3,9})\s+(\d{1,2})(?:,\s*(\d{4}))?\s*[-–]\s*"
        r"([A-Za-z]{3,9})\s+(\d{1,2}),?\s*(\d{4})",
        text,
    )
    if match:
        m1, d1, y1, m2, d2, y2 = match.groups()
        end_year = int(y2)
        start_year = int(y1) if y1 else end_year
        if not y1 and month(m1) > month(m2):
            start_year = end_year - 1
        try:
            start = datetime(start_year, month(m1), int(d1)).date().isoformat()
            end = datetime(end_year, month(m2), int(d2)).date().isoformat()
            return start, end, text
        except ValueError:
            pass

    # "Dec 04, 2026"
    match = re.search(r"([A-Za-z]{3,9})\s+(\d{1,2}),?\s*(\d{4})", text)
    if match:
        m1, d1, y1 = match.groups()
        try:
            day = datetime(int(y1), month(m1), int(d1)).date().isoformat()
            return day, day, text
        except ValueError:
            pass
    return "", "", text


def _http_json(url: str) -> tuple[dict | list | None, str]:
    try:
        response = SESSION.get(url, timeout=Config.EVENT_REQUEST_TIMEOUT)
        if response.status_code == 429:
            return None, "throttled"
        response.raise_for_status()
        return response.json(), "ok"
    except Exception as error:
        logger.info("Event source unavailable (%s): %s", url, error)
        return None, "error"


# ---------------------------------------------------------------------------
# Devfolio
# ---------------------------------------------------------------------------

def fetch_devfolio(limit: int = 24) -> tuple[list[dict], str]:
    data, status = _http_json(DEVfolio_URL)
    if not isinstance(data, dict):
        return [], status
    rows = data.get("result") or []
    if not isinstance(rows, list):
        return [], "error"

    events = []
    for raw in rows[: max(1, limit)]:
        if not isinstance(raw, dict):
            continue
        setting = raw.get("hackathon_setting") or {}
        name = _clean(raw.get("name"), 200)
        if not name:
            continue
        slug = raw.get("slug") or setting.get("subdomain") or ""
        starts_at = _date_only(raw.get("starts_at"))
        ends_at = _date_only(raw.get("ends_at"))
        deadline = _date_only(setting.get("reg_ends_at"))
        themes = [
            _clean(theme.get("name"), 60)
            for theme in (raw.get("themes") or [])
            if isinstance(theme, dict) and theme.get("name")
        ]
        mode = "Online" if raw.get("is_online") else (
            "Hybrid" if setting.get("is_hybrid") else "In-Person"
        )
        city = raw.get("city") or ""
        state = raw.get("state") or ""
        country = raw.get("country") or ""
        location = raw.get("location") or ", ".join(
            part for part in (city, state, country) if part
        ) or "See official page"
        description = _clean(raw.get("desc"), 1200)
        events.append(
            {
                "id": _event_key("devfolio", raw.get("uuid", ""), name, starts_at),
                "title": name,
                "organizer": _clean(
                    (raw.get("hackathon_brand") or {}).get("name")
                    or "Devfolio community",
                    160,
                ),
                "description": description,
                "why": _why_for("Hackathon", mode, themes),
                "track": "Hackathon",
                "mode": mode,
                "location": _clean(location, 200),
                "deadline": deadline,
                "starts_at": starts_at,
                "ends_at": ends_at,
                "date_label": "",
                "prize": "",
                "perks": "Mentors, sponsor bounties and a builder community",
                "url": (
                    f"https://devfolio.co/hackathons/{slug}"
                    if slug
                    else "https://devfolio.co/hackathons"
                ),
                "source_url": "https://devfolio.co/hackathons",
                "poster_url": _safe_image(raw.get("cover_img")),
                "verified": bool(raw.get("verified", True)),
                "tags": themes[:5] or ["hackathon"],
                "source": "devfolio",
                "fetched_at": _now(),
                "last_seen_at": _now(),
            }
        )
    return events, "ok" if events else "empty"


# ---------------------------------------------------------------------------
# Devpost
# ---------------------------------------------------------------------------

def fetch_devpost(limit: int = 24) -> tuple[list[dict], str]:
    data, status = _http_json(DEVPOST_URL)
    if not isinstance(data, dict):
        return [], status
    rows = data.get("hackathons") or []
    if not isinstance(rows, list):
        return [], "error"

    events = []
    for raw in rows[: max(1, limit)]:
        if not isinstance(raw, dict):
            continue
        name = _clean(raw.get("title"), 200)
        if not name:
            continue
        starts_at, ends_at, date_label = _parse_devpost_dates(
            raw.get("submission_period_dates", "")
        )
        location = _clean(
            (raw.get("displayed_location") or {}).get("location", ""), 120
        )
        mode = _mode_for(location, raw.get("open_state", ""))
        themes = [
            _clean(theme.get("name"), 60)
            for theme in (raw.get("themes") or [])
            if isinstance(theme, dict) and theme.get("name")
        ]
        prize = _clean(raw.get("prize_amount"), 120)
        prize = re.sub(r"\s+", " ", prize)
        events.append(
            {
                "id": _event_key("devpost", str(raw.get("id", "")), name, starts_at),
                "title": name,
                "organizer": _clean(
                    raw.get("organization_name") or "Devpost community", 160
                ),
                "description": (
                    f"{date_label}. {location}. Themes: {', '.join(themes[:3])}."
                    if date_label or location
                    else "Open hackathon listed on Devpost."
                ),
                "why": _why_for("Hackathon", mode, themes),
                "track": "Hackathon",
                "mode": mode,
                "location": location or "See official page",
                "deadline": ends_at,
                "starts_at": starts_at,
                "ends_at": ends_at,
                "date_label": date_label,
                "prize": prize,
                "perks": "Official Devpost submission, judging and project gallery",
                "url": raw.get("url") or "https://devpost.com/hackathons",
                "source_url": "https://devpost.com/hackathons",
                "poster_url": _safe_image(raw.get("thumbnail_url")),
                "verified": True,
                "tags": themes[:5] or ["hackathon"],
                "source": "devpost",
                "fetched_at": _now(),
                "last_seen_at": _now(),
            }
        )
    return events, "ok" if events else "empty"


# ---------------------------------------------------------------------------
# Major League Hacking
# ---------------------------------------------------------------------------

def _mlh_page(year: int) -> tuple[list[dict], str]:
    try:
        response = SESSION.get(
            MLH_URL.format(year=year), timeout=Config.EVENT_REQUEST_TIMEOUT
        )
        if response.status_code == 429:
            return [], "throttled"
        response.raise_for_status()
        match = re.search(
            r'<script data-page="app" type="application/json">(.*?)</script>',
            response.text,
            re.S,
        )
        if not match:
            return [], "error"
        payload = json.loads(html.unescape(match.group(1)))
        rows = (payload.get("props") or {}).get("upcomingEvents") or []
    except Exception as error:
        logger.info("MLH season %s unavailable: %s", year, error)
        return [], "error"

    events = []
    for raw in rows:
        if not isinstance(raw, dict):
            continue
        name = _clean(raw.get("name"), 200)
        if not name:
            continue
        starts_at = _date_only(raw.get("startsAt"))
        ends_at = _date_only(raw.get("endsAt"))
        location = _clean(raw.get("location") or "See official page", 200)
        mode = _mode_for(raw.get("formatLabel", ""), location)
        website = raw.get("websiteUrl") or ""
        mlh_url = raw.get("url") or ""
        if mlh_url.startswith("/"):
            mlh_url = f"https://mlh.io{mlh_url}"
        focus = [
            _clean(item, 40)
            for item in ((raw.get("customFields") or {}).get("hackathon_focus") or [])
            if item
        ]
        events.append(
            {
                "id": _event_key("mlh", str(raw.get("id", "")), name, starts_at),
                "title": name,
                "organizer": _clean(
                    raw.get("organizationName") or "Major League Hacking", 160
                ),
                "description": (
                    f"{raw.get('dateRange') or ''}. {location}. "
                    "Official MLH member hackathon."
                ).strip(),
                "why": _why_for("Hackathon", mode, focus),
                "track": "Hackathon",
                "mode": mode,
                "location": location,
                "deadline": "",
                "starts_at": starts_at,
                "ends_at": ends_at,
                "date_label": _clean(raw.get("dateRange"), 80),
                "prize": "",
                "perks": "MLH points, beginner-friendly tracks and a global community",
                "url": website or mlh_url or "https://mlh.io/seasons",
                "source_url": mlh_url or "https://mlh.io/seasons",
                "poster_url": _safe_image(
                    raw.get("backgroundUrl") or raw.get("logoUrl")
                ),
                "verified": True,
                "tags": focus[:5] or ["hackathon", "mlh"],
                "source": "mlh",
                "fetched_at": _now(),
                "last_seen_at": _now(),
            }
        )
    return events, "ok" if events else "empty"


def fetch_mlh(limit: int = 30) -> tuple[list[dict], str]:
    year = datetime.now(timezone.utc).year
    events: list[dict] = []
    statuses = []
    for season in (year, year + 1):
        rows, status = _mlh_page(season)
        statuses.append(status)
        events.extend(rows)
    # Deduplicate across the two season pages.
    seen = set()
    unique = []
    for item in events:
        if item["id"] in seen:
            continue
        seen.add(item["id"])
        unique.append(item)
    status = "ok" if unique else ("throttled" if "throttled" in statuses else "empty")
    return unique[: max(1, limit)], status


# ---------------------------------------------------------------------------
# Luma (Pune / India tech events)
# ---------------------------------------------------------------------------

def _luma_is_relevant(name: str, city: str, country: str, location_type: str) -> bool:
    text = f"{name} {city} {country}".lower()
    if any(word in text for word in NOISE_EVENT_KEYWORDS):
        return False
    if not any(word in text for word in STUDENT_EVENT_KEYWORDS):
        return False
    if location_type == "online":
        return True
    return country.upper() in {"IN", "IND", "INDIA"} or "pune" in text


def fetch_luma(limit: int = 20) -> tuple[list[dict], str]:
    data, status = _http_json(LUMA_URL)
    if not isinstance(data, dict):
        return [], status
    rows = data.get("entries") or []
    if not isinstance(rows, list):
        return [], "error"

    events = []
    for raw in rows:
        if not isinstance(raw, dict):
            continue
        event = raw.get("event") or {}
        if not isinstance(event, dict):
            continue
        name = _clean(event.get("name"), 200)
        if not name:
            continue
        geo = event.get("geo_address_info") or {}
        city = _clean(geo.get("city") or "", 80)
        country = _clean(geo.get("country_code") or geo.get("country") or "", 40)
        location_type = event.get("location_type") or "offline"
        if not _luma_is_relevant(name, city, country, location_type):
            continue
        starts_at = _date_only(event.get("start_at"))
        ends_at = _date_only(event.get("end_at"))
        slug = event.get("url") or ""
        mode = "Online" if location_type == "online" else "In-Person"
        location = (
            "Online"
            if mode == "Online"
            else _clean(
                geo.get("full_address") or geo.get("city_state") or city,
                200,
            )
            or "See official page"
        )
        calendar = raw.get("calendar") or {}
        organizer = _clean(
            (calendar.get("name") if isinstance(calendar, dict) else "")
            or "Luma community",
            160,
        )
        tags = ["tech", "meetup"] if "meetup" in name.lower() else ["tech"]
        events.append(
            {
                "id": _event_key("luma", event.get("api_id", ""), name, starts_at),
                "title": name,
                "organizer": organizer,
                "description": _clean(
                    event.get("description")
                    or f"{name} in {city or 'India'}. See the official page for the agenda.",
                    800,
                ),
                "why": _why_for(_track_for(name), mode, tags),
                "track": _track_for(name),
                "mode": mode,
                "location": location,
                "deadline": "",
                "starts_at": starts_at,
                "ends_at": ends_at,
                "date_label": "",
                "prize": "",
                "perks": "Free/paid community event; check the official page",
                "url": f"https://lu.ma/{slug}" if slug else "https://lu.ma",
                "source_url": "https://lu.ma/discover",
                "poster_url": _safe_image(event.get("cover_url")),
                "verified": True,
                "tags": tags,
                "source": "luma",
                "fetched_at": _now(),
                "last_seen_at": _now(),
            }
        )
    return events[: max(1, limit)], "ok" if events else "empty"


# ---------------------------------------------------------------------------
# MIT-WPU official events
# ---------------------------------------------------------------------------

def _og_image(url: str) -> str:
    """Read an event page's official social image, cached for a week."""
    if not url or not url.startswith(("http://", "https://")):
        return ""
    cache_key = "og-image:" + hashlib.sha1(url.encode("utf-8")).hexdigest()[:24]
    cached = get_cached_value(cache_key)
    if isinstance(cached, str):
        return cached
    try:
        response = SESSION.get(
            url,
            timeout=min(Config.EVENT_REQUEST_TIMEOUT, 6),
            allow_redirects=True,
        )
        response.raise_for_status()
        soup = BeautifulSoup(response.text, "html.parser")
        for selector in (
            'meta[property="og:image"]',
            'meta[name="twitter:image"]',
            'meta[property="twitter:image"]',
        ):
            tag = soup.select_one(selector)
            if tag and tag.get("content"):
                image = _safe_image(tag["content"])
                if image:
                    set_cached_value(cache_key, image, ttl_minutes=60 * 24 * 7)
                    return image
    except Exception:
        logger.info("Could not read a poster from %s", url)
    set_cached_value(cache_key, "", ttl_minutes=60 * 24)
    return ""


def fetch_campus_events(limit: int = 6) -> tuple[list[dict], str]:
    try:
        from college_fetcher import get_college_updates

        updates = get_college_updates(limit=12)
    except Exception:
        logger.info("Campus events could not be loaded.")
        return [], "error"

    candidates = [
        item for item in updates
        if not item.get("curated") and item.get("category") == "Event"
    ][: max(1, limit)]
    if not candidates:
        return [], "empty"

    images: dict[str, str] = {}
    with ThreadPoolExecutor(max_workers=min(3, len(candidates))) as pool:
        futures = {
            pool.submit(_og_image, item.get("link", "")): item.get("link", "")
            for item in candidates
        }
        for future in as_completed(futures):
            link = futures[future]
            try:
                images[link] = future.result()
            except Exception:
                images[link] = ""

    events = []
    for item in candidates:
        title = _clean(item.get("title"), 200)
        if not title:
            continue
        link = item.get("link") or ""
        events.append(
            {
                "id": _event_key("mitwpu", link, title, ""),
                "title": title,
                "organizer": "MIT World Peace University",
                "description": _clean(item.get("description"), 800) or title,
                "why": _why_for("Meetup", "In-Person", ["campus"]),
                "track": "Meetup",
                "mode": "In-Person",
                "location": Config.COLLEGE_CITY,
                "deadline": _date_only(item.get("deadline")),
                "starts_at": "",
                "ends_at": "",
                "date_label": "",
                "prize": "",
                "perks": "Official MIT-WPU campus event",
                "url": link,
                "source_url": Config.COLLEGE_WEBSITE_URL,
                "poster_url": images.get(link, ""),
                "verified": True,
                "tags": ["campus", "mit-wpu"],
                "source": "mitwpu",
                "fetched_at": _now(),
                "last_seen_at": _now(),
            }
        )
    return events, "ok" if events else "empty"


# ---------------------------------------------------------------------------
# Merge
# ---------------------------------------------------------------------------

def _dedupe(events: list[dict]) -> list[dict]:
    """Merge the same event reported by more than one platform."""
    merged: dict[str, dict] = {}
    for event in events:
        title_key = re.sub(r"\W+", "", event.get("title", "").lower())[:70]
        start = (event.get("starts_at") or "")[:10]
        key = f"{title_key}:{start}" if start else event["id"]
        current = merged.get(key)
        if not current:
            merged[key] = event
            continue
        # Prefer the record with a poster, real dates and a longer description.
        score_current = (
            bool(current.get("poster_url")),
            bool(current.get("starts_at")),
            len(current.get("description") or ""),
        )
        score_new = (
            bool(event.get("poster_url")),
            bool(event.get("starts_at")),
            len(event.get("description") or ""),
        )
        if score_new > score_current:
            # Keep the richest apply link and all tags.
            event["tags"] = list(
                dict.fromkeys([*(current.get("tags") or []), *(event.get("tags") or [])])
            )[:6]
            merged[key] = event
        else:
            current["tags"] = list(
                dict.fromkeys([*(current.get("tags") or []), *(event.get("tags") or [])])
            )[:6]
    return list(merged.values())


def fetch_events(limit: int = 60) -> dict:
    """Fetch and merge live events. Never raises; reports source health."""
    sources = {
        "devfolio": fetch_devfolio,
        "devpost": fetch_devpost,
        "mlh": fetch_mlh,
        "luma": fetch_luma,
        "mitwpu": fetch_campus_events,
    }
    collected: list[dict] = []
    status: dict[str, str] = {}

    with ThreadPoolExecutor(max_workers=5) as pool:
        futures = {
            pool.submit(function, limit): name
            for name, function in sources.items()
        }
        for future in as_completed(futures):
            name = futures[future]
            try:
                rows, source_status = future.result()
                status[name] = source_status
                collected.extend(rows)
            except Exception:
                logger.exception("Event source failed: %s", name)
                status[name] = "error"

    events = _dedupe(collected)
    events.sort(
        key=lambda item: (
            item.get("starts_at") or "9999-12-31",
            item.get("title") or "",
        )
    )
    return {
        "events": events[: max(1, limit)],
        "source_status": status,
        "fetched_at": _now(),
    }
