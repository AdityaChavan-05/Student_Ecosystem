"""Engineering news aggregation.

Sources are tried in order and merged:

1. Google News RSS for the branch's topic query.
2. Bing News RSS as a secondary source.
3. Curated engineering publication feeds.
4. A bundled reading list so the feature never renders empty.

Any failure is logged and skipped; the function always returns a list.
"""

from __future__ import annotations

import hashlib
import logging
import random
import re
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from html import unescape
from urllib.parse import parse_qsl, quote, urlencode, urljoin, urlparse, urlunparse

import feedparser
import requests
from bs4 import BeautifulSoup

from categories import BRANCH_MAPPINGS, GENERAL_CATEGORIES
from config import Config

logger = logging.getLogger(__name__)

DEFAULT_LIMIT = Config.DEFAULT_NEWS_LIMIT
MAX_LIMIT = Config.MAX_NEWS_LIMIT

GOOGLE_NEWS_URL = (
    "https://news.google.com/rss/search?q={query}&hl=en-IN&gl=IN&ceid=IN:en"
)
BING_NEWS_URL = "https://www.bing.com/news/search?q={query}&format=rss&setlang=en-in"

PUBLICATION_FEEDS = [
    ("IEEE Spectrum", "https://spectrum.ieee.org/feeds/feed.rss"),
    ("MIT News", "https://news.mit.edu/rss/topic/engineering"),
    ("Ars Technica", "https://feeds.arstechnica.com/arstechnica/index"),
    ("The Verge", "https://www.theverge.com/rss/index.xml"),
    # India-focused tech, startup and education coverage keeps the feed
    # relevant to students in Pune rather than only to a global audience.
    ("Analytics India Magazine", "https://analyticsindiamag.com/feed/"),
    ("Inc42", "https://inc42.com/feed/"),
    ("YourStory", "https://yourstory.com/feed"),
    ("Indian Express Education", "https://indianexpress.com/section/education/feed/"),
]

# A second Google News query, restricted to stories that matter to engineering
# students: skills, internships, placements, research and campus innovation.
STUDENT_NEWS_QUERY = (
    '"engineering students" India '
    '(internship OR placement OR hackathon OR "artificial intelligence" OR skills)'
)

# Positive signals for a student audience. These are deliberately broad: a
# story only needs one or two to qualify, and neutral stories are never dropped.
STUDENT_SIGNALS = (
    "student",
    "students",
    "college",
    "campus",
    "university",
    "internship",
    "placement",
    "recruit",
    "hiring",
    "scholarship",
    "fellowship",
    "research",
    "paper",
    "open source",
    "hackathon",
    "competition",
    "workshop",
    "course",
    "certification",
    "skill",
    "career",
    "job",
    "india",
    "maharashtra",
    "mumbai",
    "pune",
    "iit",
    "nit",
    "engineering",
    "developer",
    "programming",
    "software",
    "artificial intelligence",
    "machine learning",
    "deep learning",
    "data science",
    "semiconductor",
    "chip",
    "robotics",
    "cybersecurity",
    "cloud",
    "startup",
)

# Noise that should never lead a student briefing.
NOISE_TERMS = (
    "celebrity",
    "bollywood",
    "box office",
    "movie review",
    "film review",
    "cricket score",
    "ipl ",
    "astrology",
    "horoscope",
    "recipe",
    "fashion",
    "beauty",
    "crime",
    "murder",
    "rape",
    "accident",
    "election result",
    "party manifesto",
    "stock market",
    "share price",
    "gold rate",
    "weather update",
)

SESSION = requests.Session()
SESSION.headers.update(
    {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/124.0 Safari/537.36 StudentEcosystem/2.0"
        ),
        "Accept": "application/rss+xml, application/xml, text/xml, */*",
    }
)

BRANCH_FILTERS = {
    "Computer Science": (
        "software",
        "programming",
        "developer",
        "computer",
        "cloud",
        "security",
        "cyber",
        "algorithm",
        "code",
        "open source",
        "database",
        "web",
        "linux",
    ),
    "Artificial Intelligence": (
        "ai",
        "artificial intelligence",
        "machine learning",
        "model",
        "neural",
        "robot",
        "llm",
        "deep learning",
        "data",
        "gpu",
        "openai",
        "gemini",
    ),
    "Electronics": (
        "chip",
        "semiconductor",
        "electronics",
        "embedded",
        "iot",
        "sensor",
        "circuit",
        "battery",
        "hardware",
        "quantum",
        "silicon",
    ),
    "Mechanical": (
        "mechanical",
        "manufactur",
        "robot",
        "automotive",
        "3d print",
        "material",
        "engine",
        "turbine",
        "aerospace",
        "energy",
    ),
    "Civil": (
        "civil",
        "construction",
        "structural",
        "concrete",
        "infrastructure",
        "urban",
        "bridge",
        "smart city",
        "building",
    ),
    "Electrical": (
        "electric",
        "power",
        "grid",
        "battery",
        "energy",
        "voltage",
        "semiconductor",
        "motor",
        "solar",
        "renewable",
    ),
    "Science and Technology": (
        "science",
        "research",
        "physics",
        "chemistry",
        "space",
        "quantum",
        "laboratory",
        "discovery",
        "innovation",
        "technology",
    ),
}


def clean_text(text: str) -> str:
    """Remove HTML tags and collapse whitespace."""
    if not text:
        return ""
    try:
        soup = BeautifulSoup(unescape(str(text)), "html.parser")
        return " ".join(soup.get_text(" ", strip=True).split())
    except Exception:
        return re.sub(r"\s+", " ", str(text)).strip()


def strip_source_suffix(title: str, source: str) -> str:
    """Remove a trailing ' - Publisher' suffix that RSS feeds append to headlines."""
    title = (title or "").strip()
    source = (source or "").strip()
    if not title or not source or len(source) < 3:
        return title
    lowered = title.lower()
    for separator in (" - ", " | ", " – ", " — ", " :: "):
        suffix = f"{separator}{source.lower()}"
        if lowered.endswith(suffix):
            trimmed = title[: -len(suffix)].strip()
            if len(trimmed) >= 12:
                return trimmed
    return title


def parse_date(date_string: str) -> str | None:
    """Convert RSS publication dates (RFC 822 or ISO 8601) into UTC ISO strings."""
    if not date_string:
        return None
    candidates = [str(date_string).strip()]
    if candidates[0].endswith("Z"):
        candidates.append(candidates[0][:-1] + "+00:00")
    for value in candidates:
        try:
            published = datetime.fromisoformat(value)
            if published.tzinfo is None:
                published = published.replace(tzinfo=timezone.utc)
            return published.astimezone(timezone.utc).isoformat(timespec="seconds")
        except (TypeError, ValueError):
            pass
        try:
            published = parsedate_to_datetime(value)
            if published.tzinfo is None:
                published = published.replace(tzinfo=timezone.utc)
            return published.astimezone(timezone.utc).isoformat(timespec="seconds")
        except (TypeError, ValueError, OverflowError, IndexError):
            pass
    return None


def safe_image_url(value: str, base: str = "") -> str:
    """Return a genuine HTTP(S) image URL, or an empty string."""
    if not value:
        return ""
    candidate = unescape(str(value)).strip()
    if candidate.startswith("//"):
        candidate = f"https:{candidate}"
    if not urlparse(candidate).scheme and base:
        candidate = urljoin(base, candidate)
    parsed = urlparse(candidate)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        return ""
    if any(term in candidate.lower() for term in ("pixel", "tracking", "1x1")):
        return ""
    return candidate


def entry_image(entry: dict, description: str = "", link: str = "") -> str:
    """Extract the first publisher-supplied image from an RSS entry."""
    candidates: list[str] = []
    for field in ("media_thumbnail", "media_content", "enclosure"):
        value = entry.get(field) or []
        if isinstance(value, dict):
            value = [value]
        for item in value if isinstance(value, list) else []:
            if not isinstance(item, dict):
                continue
            media_type = str(item.get("type") or item.get("mime") or "").lower()
            if media_type and not media_type.startswith("image/"):
                continue
            candidates.append(str(item.get("url") or item.get("href") or ""))
    for item in entry.get("links") or []:
        if not isinstance(item, dict):
            continue
        relation = str(item.get("rel") or "").lower()
        media_type = str(item.get("type") or "").lower()
        if relation in {"image-preview", "enclosure"} or media_type.startswith("image/"):
            candidates.append(str(item.get("href") or ""))
    content = entry.get("content") or []
    if isinstance(content, dict):
        content = [content]
    content_html = " ".join(
        str(block.get("value") or "")
        for block in content
        if isinstance(block, dict)
    )
    for html in (description, content_html):
        if not html:
            continue
        try:
            soup = BeautifulSoup(html, "html.parser")
        except Exception:
            continue
        for image in soup.find_all("img"):
            candidates.append(str(image.get("src") or image.get("data-src") or ""))
    for candidate in candidates:
        url = safe_image_url(candidate, link)
        if url:
            return url
    return ""


TRACKING_PARAMS = {
    "utm_source",
    "utm_medium",
    "utm_campaign",
    "utm_term",
    "utm_content",
    "utm_id",
    "fbclid",
    "gclid",
    "mc_cid",
    "mc_eid",
    "ref",
    "referrer",
    "source",
    "cmpid",
    "ocid",
    "at_medium",
    "at_campaign",
}


def canonical_news_key(link: str = "", title: str = "") -> str:
    """Stable identity for an article across feeds, days and tracking links."""
    link = (link or "").strip()
    if link:
        try:
            parsed = urlparse(link)
            query = [
                (key, value)
                for key, value in parse_qsl(parsed.query, keep_blank_values=True)
                if key.lower() not in TRACKING_PARAMS
            ]
            cleaned = urlunparse(
                (
                    parsed.scheme.lower(),
                    parsed.netloc.lower(),
                    parsed.path.rstrip("/"),
                    "",
                    urlencode(query),
                    "",
                )
            )
            seed = cleaned
        except ValueError:
            seed = link
    else:
        seed = re.sub(r"\W+", " ", (title or "").lower()).strip()[:200]
    return hashlib.sha1(seed.encode("utf-8", "ignore")).hexdigest()[:20]


def _age_days(article: dict) -> float | None:
    published = article.get("published_at")
    if not published:
        return None
    try:
        moment = datetime.fromisoformat(str(published))
    except (TypeError, ValueError):
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return (datetime.now(timezone.utc) - moment).total_seconds() / 86400


def student_relevance(article: dict, branch: str = "") -> float:
    """Score how useful a story is to an engineering student.

    Neutral stories keep a score of zero and are not removed. A story is only
    rejected when it contains clear noise and no positive signal at all, so a
    quiet day still produces a usable feed.
    """
    text = " ".join(
        str(article.get(field) or "")
        for field in ("title", "description", "summary", "content")
    ).lower()
    if not text.strip():
        return 0.0

    positives = sum(1 for term in STUDENT_SIGNALS if term in text)
    negatives = sum(1 for term in NOISE_TERMS if term in text)
    branch_hit = bool(branch and _matches_branch(article, branch))

    score = min(positives, 6) * 1.0
    if branch_hit:
        score += 2.0
    if any(term in text for term in ("india", "maharashtra", "mumbai", "pune")):
        score += 0.8
    if negatives and not positives and not branch_hit:
        return -1.0
    score -= min(negatives, 3) * 0.7
    return score


def _is_noise(article: dict, branch: str = "") -> bool:
    """True only for clearly off-topic stories with no student signal."""
    text = f"{article.get('title', '')} {article.get('description', '')}".lower()
    if not any(term in text for term in NOISE_TERMS):
        return False
    if any(term in text for term in STUDENT_SIGNALS):
        return False
    return not _matches_branch(article, branch)


def _jittered_delay(seconds: float) -> float:
    """Add small jitter so concurrent workers do not retry in lockstep."""
    return max(0.0, seconds) * random.uniform(0.75, 1.25)


def _retry_delay(response=None, attempt: int = 1) -> float | None:
    """Return a bounded backoff, or None when we should respect the limit."""
    if attempt >= max(1, Config.NEWS_FETCH_ATTEMPTS):
        return None

    retry_after = None
    headers = getattr(response, "headers", None)
    if headers:
        try:
            retry_after = float(headers.get("Retry-After", ""))
        except (TypeError, ValueError):
            retry_after = None
    if retry_after is not None:
        # A long Retry-After means the provider wants us to stop, not sleep.
        if retry_after > Config.NEWS_RETRY_MAX_SECONDS:
            return None
        return _jittered_delay(retry_after)

    backoff = Config.NEWS_RETRY_BASE_SECONDS * (2 ** (attempt - 1))
    return _jittered_delay(min(backoff, Config.NEWS_RETRY_MAX_SECONDS))


def _entries_to_articles(feed, source_hint: str = "") -> list[dict]:
    """Convert a parsed feed into the article shape used by the app."""
    articles = []
    for entry in getattr(feed, "entries", []) or []:
        title = clean_text(entry.get("title", ""))
        link = (entry.get("link") or "").strip()
        if not title or not link:
            continue

        source_info = entry.get("source", {}) or {}
        source = clean_text(source_info.get("title", "")) if isinstance(source_info, dict) else ""
        title = strip_source_suffix(title, source or source_hint)
        description = clean_text(
            entry.get("summary")
            or entry.get("description")
            or (entry.get("content") or [{}])[0].get("value", "")
        )
        # Feeds sometimes bundle several stories into one entry ("Read more here"
        # then a new headline); keep only the first story's text.
        description = re.split(r"\s+Read more\b", description, maxsplit=1)[0].strip()
        if len(description) < 40:
            description = clean_text(entry.get("title", ""))
        image = entry_image(entry, description, link)

        articles.append(
            {
                "title": title,
                "link": link,
                "url": link,
                "source": source or source_hint or "Engineering publisher",
                "description": description[:4000],
                "content": description[:4000],
                "image": image,
                "published_at": parse_date(
                    entry.get("published", "") or entry.get("updated", "")
                ),
            }
        )
    return articles


def _fetch_rss_status(url: str, source_hint: str = "") -> tuple[list[dict], str]:
    """Download one RSS feed with a single bounded retry on transient errors.

    Returns ``(articles, status)`` where status is ``ok``, ``empty``,
    ``throttled`` or ``error``. Callers can use ``throttled`` to prefer a cached
    feed instead of replacing it with a curated fallback.
    """
    throttled = False
    for attempt in range(1, max(1, Config.NEWS_FETCH_ATTEMPTS) + 1):
        try:
            response = SESSION.get(url, timeout=Config.REQUEST_TIMEOUT)
            if getattr(response, "status_code", 200) == 429:
                throttled = True
                delay = _retry_delay(response, attempt)
                if delay is not None:
                    logger.info("%s is throttled; retrying once with backoff.", source_hint or url)
                    time.sleep(delay)
                    continue
                logger.info("%s is throttled; using cached or alternate sources.", source_hint or url)
                return [], "throttled"
            response.raise_for_status()
            articles = _entries_to_articles(feedparser.parse(response.content), source_hint)
            return articles, "ok" if articles else "empty"
        except requests.HTTPError as error:
            error_response = getattr(error, "response", None)
            status_code = getattr(error_response, "status_code", None)
            if status_code == 429:
                throttled = True
                delay = _retry_delay(error_response, attempt)
                if delay is not None:
                    time.sleep(delay)
                    continue
                return [], "throttled"
            if status_code is not None and 500 <= status_code < 600:
                delay = _retry_delay(error_response, attempt)
                if delay is not None:
                    time.sleep(delay)
                    continue
            logger.info("RSS request failed (%s): %s", source_hint or url, error)
            return [], "error"
        except requests.RequestException as error:
            delay = _retry_delay(None, attempt)
            if delay is not None:
                time.sleep(delay)
                continue
            logger.info("RSS request failed (%s): %s", source_hint or url, error)
            return [], "error"
        except Exception:
            logger.exception("Unexpected RSS parsing error for %s", source_hint or url)
            return [], "error"
    return [], "throttled" if throttled else "error"


def fetch_rss(url: str, source_hint: str = "") -> list[dict]:
    """Download and parse one RSS feed. Returns [] on any failure."""
    return _fetch_rss_status(url, source_hint)[0]


def _build_query(topics: list[str]) -> str:
    terms = [f'"{topic}"' for topic in topics if isinstance(topic, str) and topic.strip()]
    return " OR ".join(terms)


def _dedupe(articles: list[dict]) -> list[dict]:
    seen_keys: set[str] = set()
    seen_titles: set[str] = set()
    unique = []
    for article in articles:
        link = (article.get("link") or "").strip()
        title_key = re.sub(r"\W+", "", (article.get("title") or "").lower())[:80]
        key = canonical_news_key(link, article.get("title", ""))
        if not link or key in seen_keys or title_key in seen_titles:
            continue
        seen_keys.add(key)
        seen_titles.add(title_key)
        article["item_key"] = key
        unique.append(article)
    return unique


def _matches_branch(article: dict, branch: str) -> bool:
    keywords = BRANCH_FILTERS.get(branch)
    if not keywords:
        return True
    text = f"{article.get('title', '')} {article.get('description', '')}".lower()
    return any(keyword in text for keyword in keywords)


def _substance(article: dict) -> int:
    """How much real text the feed carried beyond the headline."""
    title = re.sub(r"\W+", "", (article.get("title") or "").lower())
    description = re.sub(r"\W+", "", (article.get("description") or "").lower())
    return max(0, len(description) - len(title))


def _recency(article: dict) -> float:
    published = article.get("published_at")
    if not published:
        return 0.5
    try:
        moment = datetime.fromisoformat(published)
    except (TypeError, ValueError):
        return 0.5
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    age_days = (datetime.now(timezone.utc) - moment).total_seconds() / 86400
    return max(0.0, 5.0 - age_days / 4.0)


def _rank(article: dict, branch: str) -> float:
    """Prefer recent, substantive and student-relevant stories.

    Ranking is deliberately additive so a genuinely fresh story still surfaces
    on a quiet day, while an old or noisy item cannot outrank a useful one.
    """
    score = _recency(article)
    detail = _substance(article)
    if detail > 100:
        score += 2.5
    elif detail > 30:
        score += 1.0
    if _matches_branch(article, branch):
        score += 0.5
    score += student_relevance(article, branch) * 0.35
    age = _age_days(article)
    if age is not None:
        if age > Config.NEWS_MAX_AGE_DAYS:
            score -= 8.0
        elif age > 3:
            score -= min((age - 3) * 0.8, 3.0)
    return score


def fetch_publication_feeds(
    per_feed: int = 12, statuses: dict[str, str] | None = None
) -> list[dict]:
    """Fetch curated publication feeds in parallel (best-effort, never raises)."""
    if not PUBLICATION_FEEDS:
        return []
    collected: list[dict] = []
    workers = max(1, min(len(PUBLICATION_FEEDS), 4))
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = {
            pool.submit(_fetch_rss_status, url, name): name
            for name, url in PUBLICATION_FEEDS
        }
        for future in as_completed(futures):
            name = futures[future]
            try:
                articles, status = future.result()
                if statuses is not None:
                    statuses[name] = status
                collected.extend(articles[:per_feed])
            except Exception:
                if statuses is not None:
                    statuses[name] = "error"
                logger.info("Publication feed unavailable: %s", name)
    return collected


def fetch_news(branch: str = "Computer Science", limit: int = DEFAULT_LIMIT) -> dict:
    """Fetch engineering news and report source health alongside the articles.

    ``throttled`` tells the app layer that Google/Bing asked it to slow down,
    so a recently cached feed can be reused instead of a curated fallback.
    """
    try:
        limit = max(1, min(int(limit), MAX_LIMIT))
    except (TypeError, ValueError):
        limit = DEFAULT_LIMIT

    if isinstance(branch, list):
        branch_name = "Engineering"
        topics = [topic for topic in branch if isinstance(topic, str)]
    else:
        branch_name = branch if branch in BRANCH_MAPPINGS else "Computer Science"
        topics = list(BRANCH_MAPPINGS.get(branch_name, []))

    topics = list(dict.fromkeys([*topics, *GENERAL_CATEGORIES]))
    query = _build_query(topics)
    if not query:
        return {
            "articles": _with_fallback([], branch_name, limit),
            "throttled": False,
            "source_status": {},
            "branch": branch_name,
        }

    encoded = quote(query, safe="")
    collected: list[dict] = []

    # Tier 1: Google News (broad, fresh, but often headline-only).
    google_articles, google_status = _fetch_rss_status(
        GOOGLE_NEWS_URL.format(query=encoded), "Google News"
    )
    collected.extend(google_articles)

    # Tier 2: a student-specific Google News query (skills, internships,
    # placements, hackathons, research). These items still go through the same
    # relevance and branch ranking below.
    student_articles, student_status = _fetch_rss_status(
        GOOGLE_NEWS_URL.format(query=quote(STUDENT_NEWS_QUERY, safe="")),
        "Google News (student)",
    )
    collected.extend(student_articles)

    # Tier 3: Bing News.
    bing_articles, bing_status = _fetch_rss_status(
        BING_NEWS_URL.format(query=encoded), "Bing News"
    )
    collected.extend(bing_articles)

    # Tier 4: curated publication feeds — these carry real summaries, so always
    # pull them; ranking below decides what reaches the top of the feed.
    publication_status: dict[str, str] = {}
    collected.extend(
        fetch_publication_feeds(
            per_feed=max(6, limit * 2), statuses=publication_status
        )
    )

    collected = _dedupe(collected)

    # Drop clear noise (celebrity, crime, stock tips) but keep neutral stories.
    collected = [
        item for item in collected
        if not _is_noise(item, branch_name)
    ]

    # Keep branch-relevant stories, but never render an empty feed in a niche branch.
    relevant = [item for item in collected if _matches_branch(item, branch_name)]
    relevant_ids = {id(item) for item in relevant}
    others = [item for item in collected if id(item) not in relevant_ids]
    pool = relevant + others

    # Rank by recency + real summary text + student usefulness; slice after ranking.
    pool.sort(key=lambda item: _rank(item, branch_name), reverse=True)

    # Do not lead with stale stories. Undated items are kept but ranked lower.
    fresh_pool = [
        item for item in pool
        if (_age_days(item) is None or _age_days(item) <= Config.NEWS_MAX_AGE_DAYS)
    ]
    if len(fresh_pool) >= 3:
        pool = fresh_pool

    for article in pool:
        article["branch"] = branch_name
        article["category"] = branch_name
        article["fallback"] = False
        article["item_key"] = canonical_news_key(
            article.get("link", ""), article.get("title", "")
        )
        article["student_score"] = round(
            student_relevance(article, branch_name), 2
        )

    source_status = {
        "google": google_status,
        "google_student": student_status,
        "bing": bing_status,
    }
    for name, status in publication_status.items():
        key = "publication_" + re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_")
        source_status[key] = status
    return {
        "articles": _with_fallback(pool[: max(limit, 3)], branch_name, limit),
        "throttled": "throttled" in source_status.values(),
        "source_status": source_status,
        "branch": branch_name,
    }


def get_news(branch: str = "Computer Science", limit: int = DEFAULT_LIMIT) -> list[dict]:
    """Backward-compatible wrapper returning only the article list."""
    return fetch_news(branch, limit=limit)["articles"]


def _with_fallback(articles: list[dict], branch: str, limit: int) -> list[dict]:
    if len(articles) >= 3:
        return articles[:limit]
    from seed_data import get_news_fallback

    fallback = get_news_fallback(limit)
    for item in fallback:
        item["branch"] = branch
        item["category"] = branch
        item.setdefault("image", "")
    merged = _dedupe([*articles, *fallback])
    return merged[:limit]
