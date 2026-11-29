"""Student Ecosystem — MIT-WPU student companion.

Flask application exposing a JSON API and a single-page dashboard. The app is
designed to run with zero external configuration: SQLite, an offline campus
guide, a bundled opportunity radar and local AI fallbacks keep every view
usable. Gemini, live RSS and live campus scraping layer on top when available.
"""

from __future__ import annotations

import base64
import hashlib
import io
import json
import logging
import os
import re
import requests
import secrets
import threading
from datetime import date, datetime, timedelta, timezone
from email import policy
from email.parser import BytesParser
from email.utils import parsedate_to_datetime
from pathlib import Path
from urllib.parse import urlparse

from bs4 import BeautifulSoup
from cryptography.fernet import Fernet, InvalidToken
from config import Config

# oauthlib blocks plain HTTP by default. Allow it only for local development,
# never for a deployed HTTPS redirect URI.
if Config.DEBUG or urlparse(Config.GOOGLE_REDIRECT_URI).hostname in {
    "127.0.0.1",
    "localhost",
}:
    os.environ.setdefault("OAUTHLIB_INSECURE_TRANSPORT", "1")

from google.auth.transport.requests import Request as GoogleAuthRequest
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import Flow
from googleapiclient.discovery import build

from flask import (
    Flask, Response, jsonify, redirect, render_template,
    request, send_from_directory, session
)

GMAIL_SCOPES = ["https://www.googleapis.com/auth/gmail.readonly"]
# Gmail's search covers roughly the previous 48 hours; the metadata date is
# checked again before a message is shown so the showcase stays honest.
GMAIL_RECENT_QUERY = "in:anywhere -in:spam -in:trash newer_than:2d"
GMAIL_RECENT_WINDOW = timedelta(hours=48)

from ai_summarizer import (
    ai_available,
    generate_briefing,
    summarize_news_batch,
    summarize_notice,
)
from categories import BRANCH_MAPPINGS, get_available_branches
from college_fetcher import get_college_updates, live_status
from database import (
    PASSWORD_MIN_LENGTH,
    TASK_PRIORITIES,
    TASK_STATUSES,
    authenticate_user,
    create_summary,
    create_task,
    create_resource,
    create_user,
    delete_bookmark,
    delete_gmail_token,
    delete_resource,
    delete_summary,
    delete_task,
    get_cached_value,
    get_gmail_processed_message,
    get_gmail_token,
    get_news_seen,
    get_user,
    list_gmail_processed_messages,
    save_gmail_processed_message,
    save_gmail_token,
    update_gmail_alert_status,
    get_resource,
    get_settings,
    get_stats,
    get_summary,
    get_task,
    get_task_by_source,
    get_latest_social_post,
    init_db,
    invalidate_cache_prefix,
    is_database_configured,
    list_bookmarks,
    list_opportunities,
    list_resources,
    list_social_alerts,
    list_summaries,
    list_tasks,
    mark_social_alerts_read,
    new_id,
    prune_events,
    prune_expired_events,
    prune_news_seen,
    recent_news_titles,
    record_news_seen,
    record_social_posts,
    search_all,
    set_cached_value,
    today,
    toggle_bookmark,
    update_resource,
    update_settings,
    update_task,
    upsert_opportunity,
)
from event_fetcher import fetch_events
from news_fetcher import BRANCH_FILTERS, canonical_news_key, fetch_news
from seed_data import seed_opportunities
from social_fetcher import (
    fetch_instagram_watch_updates,
    fetch_threads_watch_updates,
    get_social_updates,
    instagram_watch_configured,
    social_status,
    threads_watch_configured,
)


logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)
logger = logging.getLogger("student-ecosystem")

# One upstream fetch at a time per process. Different tabs/limits share the
# same canonical feed, so we never fetch the same RSS query twice needlessly.
_NEWS_FETCH_LOCK = threading.Lock()
_EVENTS_FETCH_LOCK = threading.Lock()

BASE_DIR = Path(__file__).resolve().parent
TEMPLATES_DIR = BASE_DIR / "templates"
STATIC_DIR = BASE_DIR / "static"

app = Flask(
    __name__,
    template_folder=str(TEMPLATES_DIR),
    static_folder=str(STATIC_DIR),
    static_url_path="/static",
)
app.config.from_object(Config)

# OAuth state lives in the Flask session. Keep that cookie hardened; plain HTTP
# is allowed only for the documented local development redirect URI.
_oauth_redirect_host = urlparse(Config.GOOGLE_REDIRECT_URI).hostname
app.config.update(
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    SESSION_COOKIE_SECURE=not (
        Config.DEBUG or _oauth_redirect_host in {"127.0.0.1", "localhost"}
    ),
    PERMANENT_SESSION_LIFETIME=timedelta(days=Config.SESSION_LIFETIME_DAYS),
)
app.json.sort_keys = False

# Initialise the database at import time so serverless cold starts are fast.
init_db()


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _gmail_cipher() -> Fernet:
    """Derive a stable Fernet key for per-user Gmail tokens at rest."""
    material = Config.GMAIL_TOKEN_ENCRYPTION_KEY or Config.SECRET_KEY
    key = base64.urlsafe_b64encode(hashlib.sha256(material.encode("utf-8")).digest())
    return Fernet(key)


def _encrypt_gmail_token(token_json: str) -> str:
    return _gmail_cipher().encrypt(token_json.encode("utf-8")).decode("ascii")


def get_gmail_credentials(user_id: str | None = None):
    """Load and refresh the signed-in user's encrypted Gmail credentials."""
    if not Config.GMAIL_ENABLED or not user_id:
        return None

    encrypted = get_gmail_token(user_id)
    if not encrypted:
        return None

    try:
        token_json = _gmail_cipher().decrypt(encrypted.encode("ascii")).decode("utf-8")
        credentials = Credentials.from_authorized_user_info(
            json.loads(token_json),
            GMAIL_SCOPES,
        )

        if credentials.expired and credentials.refresh_token:
            credentials.refresh(GoogleAuthRequest())
            save_gmail_token(user_id, _encrypt_gmail_token(credentials.to_json()))

        return credentials if credentials.valid else None
    except InvalidToken:
        logger.warning(
            "Stored Gmail token for a user could not be decrypted; it must be reconnected."
        )
        delete_gmail_token(user_id)
        return None
    except Exception:
        logger.warning("Saved Gmail credentials could not be loaded.", exc_info=True)
        return None


def get_gmail_service(user_id: str | None = None):
    """Create an authenticated, read-only Gmail API service for one user."""
    credentials = get_gmail_credentials(user_id)

    if credentials is None:
        return None

    return build(
        "gmail",
        "v1",
        credentials=credentials,
        cache_discovery=False,
    )


def google_client_config() -> dict | None:
    """Load the host's OAuth client JSON from Vercel env or a local file."""
    raw = (Config.GOOGLE_CLIENT_SECRETS_JSON or "").strip()
    if raw:
        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            logger.warning("GOOGLE_CLIENT_SECRETS_JSON is not valid JSON.")
            return None
        if isinstance(data, dict) and (
            isinstance(data.get("web"), dict) or isinstance(data.get("installed"), dict)
        ):
            return data
        logger.warning("GOOGLE_CLIENT_SECRETS_JSON has no web/installed client.")
        return None

    path = Path(Config.GOOGLE_CLIENT_SECRETS_FILE)
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        logger.warning("Google client secrets file could not be read.", exc_info=True)
        return None
    return data if isinstance(data, dict) else None


def oauth_configured() -> bool:
    """OAuth needs an explicit opt-in, a stable session key and client secrets."""
    return (
        Config.GMAIL_ENABLED
        and Config.SECRET_KEY_CONFIGURED
        and google_client_config() is not None
    )


def gmail_message_is_recent(date_header: str) -> bool:
    """Return True only for a parseable Date header within the last 48 hours."""
    if not date_header:
        return False
    try:
        parsed = parsedate_to_datetime(date_header)
    except (TypeError, ValueError, IndexError):
        return False
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    age = datetime.now(timezone.utc) - parsed.astimezone(timezone.utc)
    return timedelta(0) <= age <= GMAIL_RECENT_WINDOW


def decode_gmail_body(data: str) -> str:
    """Decode Gmail's URL-safe Base64 message content."""
    if not data:
        return ""

    try:
        decoded = base64.urlsafe_b64decode(
            data + "=" * (-len(data) % 4)
        )
        return decoded.decode("utf-8", errors="replace")
    except Exception:
        return ""


def extract_gmail_body(payload: dict) -> str:
    """Extract readable text from Gmail's nested message payload."""
    plain_parts = []
    html_parts = []

    def collect_parts(part):
        mime_type = part.get("mimeType", "")
        body_data = part.get("body", {}).get("data")

        if mime_type == "text/plain" and body_data:
            plain_parts.append(decode_gmail_body(body_data))

        elif mime_type == "text/html" and body_data:
            html_parts.append(decode_gmail_body(body_data))

        for child in part.get("parts", []):
            collect_parts(child)

    collect_parts(payload)

    if plain_parts:
        return "\n".join(plain_parts).strip()

    if html_parts:
        soup = BeautifulSoup("\n".join(html_parts), "html.parser")
        for tag in soup(["script", "style", "noscript", "iframe", "object", "embed"]):
            tag.decompose()
        return re.sub(r"\s+", " ", soup.get_text(" ")).strip()

    return ""


def process_gmail_message(
    service,
    message_id: str,
    user_id: str,
    create_task: bool = True,
    recent_only: bool = False,
) -> dict:
    """Analyse one Gmail message for one user; task creation is opt-in."""

    existing = get_gmail_processed_message(message_id, user_id)
    if existing and not recent_only:
        return existing

    message = service.users().messages().get(
        userId="me",
        id=message_id,
        format="full",
    ).execute()

    payload = message.get("payload", {})

    headers = {
        header["name"].lower(): header["value"]
        for header in payload.get("headers", [])
    }

    subject = headers.get("subject", "(No subject)")
    sender = headers.get("from", "Unknown sender")
    message_date = headers.get("date", "")
    thread_id = message.get("threadId", "")

    if recent_only and not gmail_message_is_recent(message_date):
        raise ValueError("Only Gmail messages from the previous 48 hours can be summarized.")

    if existing:
        return existing

    body = extract_gmail_body(payload)

    if not body:
        body = message.get("snippet", "")

    # Use the existing AI summarizer.
    summary = summarize_notice(
        body,
        subject=subject,
        sender=sender,
    )

    category = summary.get("category", "General")
    urgency = summary.get("urgency", "normal")
    actions = summary.get("action_items", [])
    deadlines = summary.get("deadlines", [])

    # Calculate importance.
    category_scores = {
        "Examination": 35,
        "Academic": 30,
        "Administration": 25,
        "Notice": 25,
        "Placement": 20,
        "Event": 12,
        "Club": 5,
        "General": 5,
    }

    urgency_scores = {
        "urgent": 35,
        "high": 28,
        "medium": 18,
        "normal": 8,
        "low": 0,
    }

    importance = (
        category_scores.get(category, 5)
        + urgency_scores.get(urgency, 5)
        + min(len(deadlines) * 8, 16)
        + min(len(actions) * 4, 12)
    )

    importance = min(importance, 100)

    # Save only the generated summary, not the original email body.
    saved_summary = create_summary({
        "subject": subject,
        "sender": sender,
        "source": "gmail",
        "category": category,
        "urgency": urgency,
        "tldr": summary.get("tldr", ""),
        "action_items": actions,
        "deadlines": deadlines,
        "tags": summary.get("tags", []),
        "body": "",
        "mode": summary.get("mode", "heuristic"),
    }, user_id)

    summary_id = saved_summary["id"]
    task_id = ""

    # Create a task only for relevant student-related actionable emails.
    student_categories = {
        "Examination",
        "Academic",
        "Administration",
        "Notice",
        "Placement",
    }

    if create_task and category in student_categories and actions:

        # Check again to prevent duplicate tasks.
        existing_task = get_task_by_source("gmail", message_id, user_id)

        if existing_task:
            task_id = existing_task["id"]
        else:
            due_date = ""

            for deadline in deadlines:
                if isinstance(deadline, dict):
                    candidate = str(deadline.get("date", ""))[:10]
                    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", candidate):
                        due_date = candidate
                        break

            priority = (
                "high" if urgency in {"urgent", "high"}
                else "medium" if urgency == "medium"
                else "low"
            )

            task = create_task({
                "title": subject[:300],
                "notes": (
                    f"From: {sender}\n"
                    f"Summary: {summary.get('tldr', '')}\n"
                    f"Required actions: {'; '.join(actions)}"
                ),
                "due_date": due_date,
                "priority": priority,
                "tags": ["gmail", category],
                "source_type": "gmail",
                "source_id": message_id,
            }, user_id)

            task_id = task["id"]

    # Save processing result.
    return save_gmail_processed_message({
        "message_id": message_id,
        "thread_id": thread_id,
        "subject": subject,
        "sender": sender,
        "message_date": message_date,
        "category": category,
        "urgency": urgency,
        "importance": importance,
        "tldr": summary.get("tldr", ""),
        "action_items": actions,
        "deadlines": deadlines,
        "summary_id": summary_id,
        "task_id": task_id,
        "alert_status": "open",
    }, user_id)


def _gmail_account_email(service) -> str:
    """Best-effort lookup of the connected Google account email."""
    try:
        profile = service.users().getProfile(userId="me").execute()
        return str(profile.get("emailAddress") or "")
    except Exception:
        return ""


@app.get("/api/gmail/status")
def gmail_status():
    user_id = current_user_id()
    service = get_gmail_service(user_id) if user_id else None
    return jsonify(
        {
            "connected": service is not None,
            "enabled": bool(Config.GMAIL_ENABLED),
            "configured": oauth_configured(),
            "account_email": _gmail_account_email(service) if service else "",
            "requires_sign_in": user_id is None,
        }
    )


@app.get("/api/gmail/messages")
def gmail_messages():
    user_id = current_user_id()
    service = get_gmail_service(user_id)

    if service is None:
        return json_error("Gmail is not connected. Please connect Google first.", 401)

    try:
        page_token = (request.args.get("pageToken") or "").strip()

        params = {
            "userId": "me",
            "maxResults": 20,
            "q": GMAIL_RECENT_QUERY,
        }

        if page_token:
            params["pageToken"] = page_token

        result = service.users().messages().list(**params).execute()

        messages = []

        for item in result.get("messages", []):
            message = service.users().messages().get(
                userId="me",
                id=item["id"],
                format="metadata",
                metadataHeaders=["From", "Subject", "Date"],
            ).execute()

            headers = {
                header["name"].lower(): header["value"]
                for header in message.get("payload", {}).get("headers", [])
            }

            message_date = headers.get("date", "")
            if not gmail_message_is_recent(message_date):
                continue

            messages.append({
                "id": item["id"],
                "from": headers.get("from", "Unknown sender"),
                "subject": headers.get("subject", "(No subject)"),
                "date": message_date,
                "snippet": message.get("snippet", ""),
            })

        return jsonify({
            "messages": messages,
            "nextPageToken": result.get("nextPageToken"),
            "resultSizeEstimate": result.get("resultSizeEstimate", 0),
        })

    except Exception:
        app.logger.exception("Gmail inbox fetch failed")
        return json_error("Unable to fetch Gmail messages.", 500)


@app.post("/api/gmail/analyse")
def gmail_analyse():
    """Legacy bulk endpoint: the showcase summarizes only selected messages."""
    return json_error(
        "Bulk Gmail analysis is disabled. Select one recent email to summarize.",
        410,
    )


@app.post("/api/gmail/messages/<message_id>/summarize")
def gmail_summarize_message(message_id: str):
    """Summarize only the Gmail message the user explicitly selected."""
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", message_id):
        return json_error("Invalid Gmail message id.", 400)

    user_id = current_user_id()
    service = get_gmail_service(user_id)
    if service is None:
        return json_error("Gmail is not connected.", 401)

    try:
        processed = process_gmail_message(
            service, message_id, user_id, create_task=False, recent_only=True
        )
        summary = get_summary(processed.get("summary_id", ""), user_id)
        if not summary:
            return json_error("The selected email could not be summarized.", 500)
        return jsonify({"summary": summary, "source": "gmail"})
    except ValueError as error:
        return json_error(str(error), 400)
    except Exception:
        app.logger.exception("Selected Gmail message summarization failed")
        return json_error("Unable to summarize the selected email.", 500)


@app.post("/api/gmail/disconnect")
def gmail_disconnect():
    """Revoke the current user's Google token and remove it from storage."""
    user_id = current_user_id()
    revoked = False
    encrypted = get_gmail_token(user_id) if user_id else None

    if encrypted:
        try:
            token_json = _gmail_cipher().decrypt(encrypted.encode("ascii")).decode("utf-8")
            credentials = Credentials.from_authorized_user_info(
                json.loads(token_json), GMAIL_SCOPES
            )
            token = credentials.refresh_token or credentials.token
            if token:
                response = requests.post(
                    "https://oauth2.googleapis.com/revoke",
                    params={"token": token},
                    timeout=8,
                )
                revoked = response.status_code == 200
        except Exception:
            logger.warning(
                "Google token revocation failed; local token still removed.",
                exc_info=True,
            )

    if user_id:
        delete_gmail_token(user_id)

    session.pop("oauth_state", None)
    session.pop("oauth_code_verifier", None)
    session.pop("oauth_user_id", None)
    return jsonify({"success": True, "revoked": revoked})


@app.get("/api/gmail/priority")
def gmail_priority():
    """Return analysed Gmail messages in importance order for this user."""
    user_id = current_user_id()
    if get_gmail_service(user_id) is None:
        return json_error("Gmail is not connected.", 401)

    try:
        messages = list_gmail_processed_messages(limit=100, user_id=user_id)
        return jsonify({"messages": messages})
    except Exception:
        app.logger.exception("Unable to load Gmail priorities")
        return json_error("Unable to load Gmail priorities.", 500)


@app.patch("/api/gmail/alerts/<message_id>")
def gmail_update_alert(message_id):
    """Mark one of this user's Gmail alerts as open or handled."""
    user_id = current_user_id()
    if get_gmail_service(user_id) is None:
        return json_error("Gmail is not connected.", 401)

    data = request.get_json(silent=True) or {}
    status = data.get("status", "")

    if status not in {"open", "handled"}:
        return json_error("Status must be open or handled.", 400)

    try:
        updated = update_gmail_alert_status(message_id, status, user_id)

        if not updated:
            return json_error("Gmail alert not found.", 404)

        return jsonify({"success": True, "status": status})

    except Exception:
        app.logger.exception("Gmail alert update failed")
        return json_error("Unable to update Gmail alert.", 500)

    
    
def hash_id(prefix: str, value: str) -> str:
    digest = hashlib.sha1((value or "").encode("utf-8", "ignore")).hexdigest()[:12]
    return f"{prefix}{digest}"


def cache_key(prefix: str, *parts) -> str:
    raw = ":".join(str(part) for part in parts)
    return f"{prefix}:" + hashlib.sha256(raw.encode("utf-8")).hexdigest()[:32]


def json_error(message: str, status: int = 400, **extra):
    payload = {"error": message}
    payload.update(extra)
    return jsonify(payload), status


def cron_request_authorized() -> bool:
    """Verify Vercel's ``Authorization: Bearer <CRON_SECRET>`` header."""

    secret = Config.CRON_SECRET
    if not secret:
        return False
    header = request.headers.get("Authorization", "").strip()
    if header.lower().startswith("bearer "):
        header = header[7:].strip()
    else:
        header = request.headers.get("X-Cron-Secret", "").strip()
    return bool(header and secrets.compare_digest(header, secret))


CRON_PATHS = {
    "/api/social/poll",
    "/api/events/refresh",
    "/api/news/refresh",
}
PUBLIC_API_PATHS = {
    "/api/health",
    "/api/auth/signup",
    "/api/auth/login",
    "/api/auth/logout",
    "/api/auth/me",
    "/api/gmail/status",
    "/auth/google/callback",
}
SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}


def session_user() -> dict | None:
    """Return the signed-in account from the session, with a DB fallback."""
    user_id = session.get("user_id")
    if not user_id:
        return None
    cached = session.get("user")
    if isinstance(cached, dict) and cached.get("id") == user_id:
        return cached
    return get_user(user_id)


def current_user_id() -> str | None:
    """Return the signed-in account id from the signed session.

    The identity is deliberately self-contained: a serverless instance with a
    fresh/empty SQLite file can still recognise the user after login. The
    cookie is signed, so the browser cannot forge it.
    """
    user_id = session.get("user_id")
    return str(user_id) if user_id else None


def _csrf_token() -> str:
    token = session.get("csrf_token")
    if not token:
        token = secrets.token_urlsafe(32)
        session["csrf_token"] = token
    return token


def _csrf_exempt() -> bool:
    if request.method in SAFE_METHODS:
        return True
    if request.path in CRON_PATHS and cron_request_authorized():
        return True
    return False


def _public_request() -> bool:
    if request.path.startswith("/static/"):
        return True
    if request.method == "OPTIONS":
        return True
    if request.path in CRON_PATHS or request.path in PUBLIC_API_PATHS:
        return True
    return request.path in {
        "/",
        "/favicon.ico",
        "/manifest.webmanifest",
        "/news",
        "/college",
        "/opportunities",
        "/mail",
        "/vault",
        "/tasks",
    }


@app.before_request
def security_guard():
    """Issue CSRF tokens and require a session for private API routes."""
    if request.path.startswith("/static/"):
        return None

    _csrf_token()

    if not _csrf_exempt():
        supplied = request.headers.get("X-CSRF-Token", "")
        if not supplied and request.is_json:
            supplied = str((request.get_json(silent=True) or {}).get("csrf_token") or "")
        if not supplied or not secrets.compare_digest(str(supplied), str(session["csrf_token"])):
            return json_error("Invalid CSRF token. Please refresh and try again.", 403)

    if _public_request():
        return None

    if not current_user_id():
        if request.path.startswith("/api/") or request.path.startswith("/auth/"):
            return json_error("Please sign in to continue.", 401)
    return None


def request_json() -> dict:
    data = request.get_json(silent=True)
    return data if isinstance(data, dict) else {}


def iso_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def days_left(deadline: str | None) -> int | None:
    if not deadline:
        return None
    try:
        return (date.fromisoformat(deadline[:10]) - today()).days
    except ValueError:
        return None


def normalise_tags(value) -> list[str]:
    if isinstance(value, str):
        value = re.split(r"[,\n]", value)
    if not isinstance(value, (list, tuple)):
        return []
    tags = []
    for item in value:
        tag = re.sub(r"\s+", " ", str(item)).strip(" #")[:40]
        if tag and tag not in tags:
            tags.append(tag)
    return tags[:8]


def _filter_news_by_query(articles: list[dict], query: str) -> list[dict]:
    """Case-insensitive query filter over the searchable article fields."""
    if not query:
        return list(articles)
    lowered = query.lower()
    filtered = []
    for item in articles:
        tags = item.get("tags") or []
        if isinstance(tags, str):
            tags = [tags]
        text = (
            f"{item.get('title', '')} {item.get('description', '')} "
            f"{item.get('summary', '')} {' '.join(str(tag) for tag in tags)}"
        ).lower()
        if lowered in text:
            filtered.append(item)
    return filtered


def _news_item_key(article: dict) -> str:
    """Canonical identity used to remember which stories were already shown."""
    key = str(article.get("item_key") or "").strip()
    if key:
        return key
    return canonical_news_key(
        article.get("link", ""), article.get("title", "")
    )


def _news_cache_is_current(cached: dict) -> bool:
    """A cache from an earlier calendar day must not survive midnight."""
    as_of = str(cached.get("as_of_date") or "")
    return not as_of or as_of == today().isoformat()


def _record_visible_news(articles: list[dict], user_id: str = "") -> None:
    """Remember shown stories so they are not repeated on later days."""
    items = [
        {"item_key": _news_item_key(article), "title": article.get("title", "")}
        for article in articles
        if not article.get("fallback")
    ]
    try:
        record_news_seen(items, user_id)
    except Exception:
        logger.info("Could not record shown news; continuing without history.")


def _drop_already_shown_news(articles: list[dict], user_id: str = "") -> tuple[list[dict], int]:
    """Remove stories first shown on an earlier day.

    Same-day repeats are allowed (a refresh during the day can keep a story),
    but yesterday's feed is never recycled. Fallback/curated items are always
    kept so a quiet day still renders something honest.
    """
    day = today().isoformat()
    keys = [
        _news_item_key(article)
        for article in articles
        if not article.get("fallback")
    ]
    try:
        seen = get_news_seen(keys, user_id)
    except Exception:
        logger.info("Could not read news history; keeping the fresh feed.")
        seen = {}

    kept: list[dict] = []
    dropped = 0
    for article in articles:
        if article.get("fallback"):
            kept.append(article)
            continue
        key = _news_item_key(article)
        info = seen.get(key) or {}
        first_seen = str(info.get("first_seen_date") or "")
        if first_seen and first_seen < day:
            dropped += 1
            continue
        article["item_key"] = key
        kept.append(article)
    return kept, dropped


def _news_payload(
    cached: dict,
    limit: int,
    query: str,
    *,
    stale: bool = False,
    notice: str = "",
) -> dict:
    """Build the API payload from one canonical, unfiltered cached feed."""
    articles = _filter_news_by_query(
        list(cached.get("articles") or []), query
    )[:limit]
    branch_name = cached.get("branch") or "Computer Science"
    for article in articles:
        article.setdefault("image", "")
        article.setdefault("category", branch_name)
    if cached.get("as_of_date"):
        _record_visible_news(articles)
    payload = {
        "branch": cached.get("branch") or "Computer Science",
        "ai_mode": cached.get("ai_mode") or ("ai" if ai_available() else "heuristic"),
        "updated_at": cached.get("updated_at") or iso_now(),
        "as_of_date": cached.get("as_of_date") or today().isoformat(),
        "cached": True,
        "stale": stale,
        "count": len(articles),
        "articles": articles,
        "query": query,
        "source_status": cached.get("source_status") or {},
    }
    if notice:
        payload["notice"] = notice
    return payload


def load_news(
    branch: str,
    limit: int,
    force_refresh: bool = False,
    query: str = "",
    user_id: str = "",
) -> dict:
    """Fetch + summarise branch news with one shared cache and safe fallbacks.

    The cache key is independent of ``limit`` and ``q``: every tab, teaser and
    briefing reuses the same upstream RSS fetch. A throttled provider can fall
    back to a recently expired feed instead of an invented or sparse result.

    A story is shown only on the first day it appears. The ``news_seen`` table
    records every visible story, so tomorrow's feed is genuinely new rather
    than a rerun of yesterday's headlines.
    """
    key = cache_key("news-feed", branch)
    if not force_refresh:
        cached = get_cached_value(key)
        if isinstance(cached, dict) and _news_cache_is_current(cached):
            return _news_payload(cached, limit, query)

    with _NEWS_FETCH_LOCK:
        # Another tab may have refreshed the feed while we waited for the lock.
        if not force_refresh:
            cached = get_cached_value(key)
            if isinstance(cached, dict) and _news_cache_is_current(cached):
                return _news_payload(cached, limit, query)

        stale = get_cached_value(
            key,
            allow_stale=True,
            stale_max_minutes=Config.NEWS_STALE_MAX_MINUTES,
        )
        try:
            fetched = fetch_news(branch, limit=Config.MAX_NEWS_LIMIT)
        except Exception:
            logger.exception("News feed request failed.")
            fetched = {"articles": [], "throttled": False, "source_status": {}}

        fetched_articles = fetched.get("articles") or []
        throttled = bool(fetched.get("throttled"))
        live_articles = [item for item in fetched_articles if not item.get("fallback")]

        if isinstance(stale, dict) and (not fetched_articles or (throttled and not live_articles)):
            reason = "throttled" if throttled else "temporarily unavailable"
            return _news_payload(
                stale,
                limit,
                query,
                stale=True,
                notice=f"News sources are {reason}; showing the last cached feed.",
            )

        if not fetched_articles:
            return {
                "branch": branch,
                "ai_mode": "ai" if ai_available() else "heuristic",
                "updated_at": iso_now(),
                "as_of_date": today().isoformat(),
                "cached": False,
                "stale": False,
                "count": 0,
                "articles": [],
                "query": query,
                "source_status": fetched.get("source_status") or {},
                "notice": "News sources are temporarily unavailable. Please try again later.",
            }

        # Drop anything first shown on an earlier day, then summarise what is
        # genuinely new. Fallbacks survive so the card is never blank.
        fetched_articles, dropped = _drop_already_shown_news(fetched_articles, user_id)
        if dropped:
            logger.info("News: skipped %s story(ies) already shown on an earlier day.", dropped)

        try:
            summaries = summarize_news_batch(fetched_articles, branch)
        except Exception:
            logger.exception("News summarisation failed; using feed text only.")
            summaries = [
                {
                    "tldr": item.get("description", "")[:280],
                    "bullets": [],
                    "why": "",
                    "tags": [],
                    "mode": "heuristic",
                }
                for item in fetched_articles
            ]

        results = []
        for article, summary in zip(fetched_articles, summaries):
            results.append(
                {
                    "id": hash_id("news_", article.get("link") or article.get("title", "")),
                    "item_key": _news_item_key(article),
                    "title": article.get("title", ""),
                    "link": article.get("link", ""),
                    "source": article.get("source", "Engineering publisher"),
                    "image": article.get("image", ""),
                    "category": article.get("category") or branch,
                    "description": article.get("description", ""),
                    "summary": summary.get("tldr", ""),
                    "tldr": summary.get("tldr", ""),
                    "bullets": summary.get("bullets", []),
                    "why": summary.get("why", ""),
                    "tags": summary.get("tags") or article.get("tags", []),
                    "summary_mode": summary.get("mode", "heuristic"),
                    "published_at": article.get("published_at"),
                    "student_score": article.get("student_score", 0),
                    "fallback": bool(article.get("fallback")),
                    "branch": branch,
                }
            )

        common = {
            "branch": branch,
            "ai_mode": "ai" if ai_available() else "heuristic",
            "updated_at": iso_now(),
            "as_of_date": today().isoformat(),
            "cached": False,
            "stale": False,
            "source_status": fetched.get("source_status") or {},
        }
        visible = _filter_news_by_query(results, query)[:limit]
        _record_visible_news(visible, user_id)
        payload = {
            **common,
            "count": len(visible),
            "articles": visible,
            "query": query,
        }
        if throttled:
            payload["notice"] = "Some news sources are throttled; showing available stories."

        # Store the full unfiltered feed so different searches and page sizes
        # share one upstream fetch and its cached AI summaries.
        set_cached_value(
            key,
            {**common, "count": len(results), "articles": results, "query": ""},
            ttl_minutes=Config.NEWS_CACHE_MINUTES,
        )
        # Keep the seen history bounded without touching today's rows.
        try:
            prune_news_seen(Config.NEWS_SEEN_DAYS, user_id)
        except Exception:
            logger.info("News history prune skipped.")
        return payload


def filter_news_by_preferences(articles: list[dict], preferences: list[str]) -> list[dict]:
    """Narrow a feed to the student's selected engineering interests."""
    keywords: list[str] = []
    for preference in preferences:
        keywords.extend(BRANCH_FILTERS.get(str(preference), ()))
    keywords = list(dict.fromkeys(keyword.lower() for keyword in keywords))
    if not keywords:
        return articles
    filtered = []
    for article in articles:
        text = " ".join(
            str(article.get(field) or "")
            for field in ("title", "description", "summary", "tldr")
        ).lower()
        text += " " + " ".join(str(tag) for tag in article.get("tags") or []).lower()
        if any(keyword in text for keyword in keywords):
            filtered.append(article)
    return filtered or articles


def load_social(limit: int = 8, force_refresh: bool = False) -> dict:
    """Fetch authorised social posts with a short cache."""
    key = cache_key("social", limit)
    if not force_refresh:
        cached = get_cached_value(key)
        if isinstance(cached, dict):
            return {**cached, "cached": True}
    try:
        payload = get_social_updates(limit)
    except Exception:
        logger.info("Social feed failed; continuing without social updates.")
        payload = {
            "count": 0,
            "updates": [],
            "profiles": social_status()["links"],
            "status": social_status(),
            "note": "Social updates are temporarily unavailable.",
        }
    payload["cached"] = False
    payload["updated_at"] = iso_now()
    payload["latest"] = get_latest_social_post()
    set_cached_value(key, payload, ttl_minutes=Config.SOCIAL_CACHE_MINUTES)
    return payload


def load_campus(limit: int, force_refresh: bool = False, category: str = "", query: str = "") -> dict:
    key = cache_key("campus", limit)
    payload = None
    if not force_refresh:
        cached = get_cached_value(key)
        if isinstance(cached, dict):
            payload = dict(cached)
            payload["cached"] = True

    if payload is None:
        updates = get_college_updates(limit=limit)

        # Enrich the two most substantial live entries with an AI notice summary.
        if ai_available():
            enriched = 0
            for item in updates:
                if enriched >= 2 or item.get("curated"):
                    continue
                body = item.get("description") or ""
                if len(body) < 80:
                    continue
                try:
                    summary = summarize_notice(
                        body,
                        subject=item.get("title", ""),
                        sender=item.get("source", ""),
                    )
                    item["tldr"] = summary.get("tldr") or item.get("tldr")
                    item["what_to_do"] = summary.get("action_items") or item.get("what_to_do")
                    first_deadline = next(
                        (entry for entry in summary.get("deadlines") or [] if isinstance(entry, dict)),
                        None,
                    )
                    if first_deadline:
                        item["deadline"] = first_deadline.get("date") or item.get("deadline")
                    if summary.get("urgency"):
                        item["urgency"] = summary["urgency"]
                    enriched += 1
                except Exception:
                    logger.info("Campus AI enrichment failed for %s", item.get("title"))

        for item in updates:
            item["id"] = item.get("id") or hash_id("campus_", item.get("link") or item.get("title", ""))
            left = days_left(item.get("deadline"))
            item["days_left"] = left
            item["what_to_do"] = item.get("what_to_do") or []
            item["tags"] = item.get("tags") or ["campus"]

        status = live_status(updates)
        social_payload = load_social(8, force_refresh=force_refresh)
        social_items = []
        for item in social_payload.get("updates", []):
            entry = dict(item)
            entry["id"] = entry.get("id") or hash_id(
                "social_", entry.get("link") or entry.get("title", "")
            )
            entry["days_left"] = None
            entry["what_to_do"] = []
            entry["tags"] = entry.get("tags") or ["social"]
            social_items.append(entry)
        status["social_count"] = len(social_items)
        updates = [*updates, *social_items]
        # Social posts are real, but they are not college-site links. Keep
        # live_count limited to the actual college scan.

        categories: dict[str, int] = {}
        for item in updates:
            category_name = item.get("category") or "General"
            categories[category_name] = categories.get(category_name, 0) + 1

        payload = {
            "count": len(updates),
            "updates": updates,
            "status": status,
            "categories": categories,
            "social": {
                "profiles": social_payload.get("profiles", []),
                "status": social_payload.get("status", {}),
                "note": social_payload.get("note", ""),
                "latest": social_payload.get("latest"),
            },
            "college_website_configured": bool(Config.COLLEGE_WEBSITE_URL),
            "college": {
                "name": Config.COLLEGE_NAME,
                "short_name": Config.COLLEGE_SHORT_NAME,
                "city": Config.COLLEGE_CITY,
                "url": Config.COLLEGE_WEBSITE_URL,
            },
            "updated_at": iso_now(),
            "cached": False,
        }
        set_cached_value(key, payload, ttl_minutes=Config.COLLEGE_CACHE_MINUTES)

    if category and category != "All":
        payload["updates"] = [
            item for item in payload.get("updates", []) if item.get("category") == category
        ]
    if query:
        lowered = query.lower()
        payload["updates"] = [
            item
            for item in payload.get("updates", [])
            if lowered
            in (item.get("title", "") + " " + item.get("description", "") + " " + " ".join(item.get("tags", []))).lower()
        ]
    payload["count"] = len(payload.get("updates", []))
    return payload


EVENT_SOURCE_LABELS = {
    "devfolio": ("Devfolio", "https://devfolio.co/hackathons"),
    "devpost": ("Devpost", "https://devpost.com/hackathons"),
    "mlh": ("Major League Hacking", "https://mlh.io/seasons"),
    "luma": ("Luma", "https://lu.ma/discover"),
    "mitwpu": ("MIT-WPU", "https://mitwpu.edu.in"),
    "curated": ("Curated directory", ""),
}


def _format_event_dates(starts_at: str, ends_at: str, fallback: str = "") -> str:
    """Human date range such as ``12–14 Dec 2026`` without inventing dates."""
    starts_at = (starts_at or "")[:10]
    ends_at = (ends_at or "")[:10]
    if not starts_at:
        return fallback or ""

    def parse(value: str):
        try:
            return datetime.strptime(value, "%Y-%m-%d")
        except ValueError:
            return None

    start = parse(starts_at)
    end = parse(ends_at)
    if start is None:
        return fallback or starts_at
    if end is None or ends_at == starts_at:
        return start.strftime("%d %b %Y")
    if start.year == end.year and start.month == end.month:
        return f"{start.day}–{end.day} {start.strftime('%b %Y')}"
    if start.year == end.year:
        return f"{start.strftime('%d %b')} – {end.strftime('%d %b %Y')}"
    return f"{start.strftime('%d %b %Y')} – {end.strftime('%d %b %Y')}"


def decorate_opportunities(items: list[dict], user_id: str = "") -> list[dict]:
    saved = {
        bookmark["item_key"]
        for bookmark in list_bookmarks(type_filter="opportunity", user_id=user_id)
    }
    decorated = []
    for item in items:
        entry = dict(item)
        entry["save_key"] = f"opportunity:{item['id']}"
        entry["saved"] = entry["save_key"] in saved
        entry["days_left"] = days_left(item.get("deadline"))
        entry["deadline_label"] = (
            "Rolling"
            if not item.get("deadline")
            else ("Closed" if (entry["days_left"] or 0) < 0 else f"{entry['days_left']} days left")
        )
        entry["date_label"] = _format_event_dates(
            item.get("starts_at", ""),
            item.get("ends_at", ""),
            item.get("date_label", ""),
        )
        label, default_url = EVENT_SOURCE_LABELS.get(
            str(item.get("source") or "curated"),
            ("Official source", ""),
        )
        entry["origin"] = label
        entry["origin_url"] = item.get("source_url") or default_url
        decorated.append(entry)
    return decorated


def load_events(
    track: str = "All",
    mode: str = "All",
    deadline: str = "",
    query: str = "",
    limit: int = 60,
    force_refresh: bool = False,
    user_id: str = "",
) -> dict:
    """Return verified live events, merged with the evergreen directory.

    Live rows are refreshed from the official platform APIs and stored in the
    database. If every source is down, the last good rows remain visible and
    are marked stale instead of disappearing.
    """
    key = cache_key("events", "feed")
    cached = None if force_refresh else get_cached_value(key)
    as_of = today().isoformat()

    if isinstance(cached, dict) and str(cached.get("as_of_date") or "") == as_of:
        payload = dict(cached)
        payload["cached"] = True
    else:
        with _EVENTS_FETCH_LOCK:
            cached = None if force_refresh else get_cached_value(key)
            if isinstance(cached, dict) and str(cached.get("as_of_date") or "") == as_of:
                payload = dict(cached)
                payload["cached"] = True
            else:
                try:
                    fetched = fetch_events(Config.MAX_EVENTS)
                except Exception:
                    logger.exception("Live event fetch failed.")
                    fetched = {"events": [], "source_status": {}, "fetched_at": iso_now()}

                events = fetched.get("events") or []
                status = fetched.get("source_status") or {}
                for event in events:
                    try:
                        upsert_opportunity(event)
                    except Exception:
                        logger.info("Could not store event %s", event.get("title"))

                # Only prune a source that answered successfully; an outage
                # must not erase rows that are still valid.
                for source, state in status.items():
                    if state == "ok":
                        ids = [
                            event["id"]
                            for event in events
                            if event.get("source") == source
                        ]
                        prune_events(source, ids)
                prune_expired_events()

                items = decorate_opportunities(list_opportunities(), user_id)
                live_count = sum(1 for item in items if item.get("is_live"))
                payload = {
                    "count": len(items),
                    "events": items,
                    "opportunities": items,
                    "live_count": live_count,
                    "tracks": sorted({item["track"] for item in items if item.get("track")}),
                    "modes": ["Online", "In-Person", "Hybrid"],
                    "source_status": status,
                    "sources": {
                        name: label for name, (label, _url) in EVENT_SOURCE_LABELS.items()
                    },
                    "updated_at": iso_now(),
                    "as_of_date": as_of,
                    "cached": False,
                    "stale": not bool(events) and bool(items),
                }
                set_cached_value(
                    key, payload, ttl_minutes=Config.EVENTS_CACHE_MINUTES
                )

    # Re-apply per-user saved state; the feed cache itself is shared.
    items = decorate_opportunities(list(payload.get("events") or []), user_id)
    if track and track != "All":
        items = [item for item in items if item.get("track") == track]
    if mode and mode != "All":
        items = [item for item in items if item.get("mode") == mode]
    if deadline == "7":
        items = [
            item for item in items
            if item.get("deadline") and (days_left(item["deadline"]) or 0) <= 7
        ]
    elif deadline == "30":
        items = [
            item for item in items
            if item.get("deadline") and (days_left(item["deadline"]) or 0) <= 30
        ]
    elif deadline == "open":
        items = [
            item for item in items
            if not item.get("deadline") or (days_left(item["deadline"]) or 0) >= 0
        ]
    if query:
        needle = query.lower()
        items = [
            item for item in items
            if needle in " ".join(
                str(item.get(field) or "")
                for field in ("title", "organizer", "description", "location")
            ).lower()
            or any(needle in str(tag).lower() for tag in item.get("tags") or [])
        ]

    items.sort(
        key=lambda item: (
            0 if item.get("deadline") else 1,
            str(item.get("deadline") or "9999-12-31"),
            str(item.get("starts_at") or "9999-12-31"),
            str(item.get("title") or ""),
        )
    )
    return {
        **payload,
        "count": len(items[: max(1, limit)]),
        "events": items[: max(1, limit)],
        "opportunities": items[: max(1, limit)],
        "track": track,
        "mode": mode,
        "deadline": deadline,
        "query": query,
    }


def build_briefing(user_id: str = "", force: bool = False) -> dict:
    profile = get_settings(user_id)
    tasks = [task for task in list_tasks(user_id=user_id) if task["status"] != "done"][:5]
    # Prefer upcoming campus items so the briefing does not lead with a closed event.
    campus_updates = load_campus(12, force_refresh=force).get("updates", [])
    upcoming = [item for item in campus_updates if (item.get("days_left") or 0) >= 0]
    upcoming.sort(key=lambda item: str(item.get("deadline") or "9999-12-31"))
    campus = (upcoming or campus_updates)[:3]
    opportunities = decorate_opportunities(
        list_opportunities(deadline_window="open"), user_id
    )[:3]
    branch = profile.get("branch", "Computer Science")
    # Reuse the shared news cache. A briefing refresh must not trigger a second
    # upstream RSS fetch after the user already refreshed the news view.
    try:
        load_news(branch, 9, user_id=user_id)
    except Exception:
        logger.info("News feed unavailable while building briefing.")
    news_cached = get_cached_value(cache_key("news-feed", branch))
    news = (news_cached or {}).get("articles", [])[:2] if isinstance(news_cached, dict) else []
    try:
        recent = recent_news_titles(days=2, limit=8, user_id=user_id)
    except Exception:
        recent = []

    context = {
        "user_id": user_id,
        "student": profile.get("name", "Student"),
        "branch": profile.get("branch", "Computer Science"),
        "date": date.today().isoformat(),
        "tasks": tasks,
        "campus": [
            {"title": item.get("title"), "category": item.get("category"), "deadline": item.get("deadline")}
            for item in campus
        ],
        "opportunities": [
            {
                "title": item.get("title"),
                "deadline": item.get("deadline"),
                "date_label": item.get("date_label"),
            }
            for item in opportunities
        ],
        "news": [
            {
                "title": item.get("title"),
                "published_at": item.get("published_at"),
                "why": item.get("why"),
                "source": item.get("source"),
            }
            for item in news
        ],
        "recent_headlines": [item.get("title") for item in recent],
    }
    briefing = generate_briefing(context, force=force)
    briefing["generated_at"] = iso_now()
    briefing["context_counts"] = {
        "tasks": len(tasks),
        "campus": len(campus),
        "opportunities": len(opportunities),
        "news": len(news),
    }
    return briefing


def parse_uploaded_notice() -> tuple[str, str, str, str]:
    """Return (text, subject, sender, source) from an uploaded .eml/.txt file."""
    upload = request.files.get("file")
    if not upload or not upload.filename:
        return "", "", "", ""

    filename = upload.filename.lower()
    raw = upload.read(4 * 1024 * 1024)
    if not raw:
        return "", "", "", ""

    if filename.endswith(".pdf"):
        try:
            from pypdf import PdfReader

            reader = PdfReader(io.BytesIO(raw))
            chunks = []
            for page in reader.pages[:20]:
                chunks.append(page.extract_text() or "")
                if sum(len(chunk) for chunk in chunks) >= Config.AI_MAX_INPUT_CHARS:
                    break
            text = re.sub(r"\s+", " ", "\n".join(chunks)).strip()
            if text:
                return text[: Config.AI_MAX_INPUT_CHARS], "", "", "pdf"
        except Exception:
            logger.info("Could not extract text from PDF upload; treating as text.")

    if filename.endswith(".eml"):
        try:
            message = BytesParser(policy=policy.default).parsebytes(raw)
            subject = str(message.get("subject", "") or "")
            sender = str(message.get("from", "") or "")
            body = ""
            try:
                part = message.get_body(preferencelist=("plain",))
                if part is not None:
                    body = part.get_content()
            except Exception:
                body = ""
            if not body:
                chunks = []
                for part in message.walk():
                    if part.get_content_type() == "text/plain":
                        try:
                            chunks.append(part.get_content())
                        except Exception:
                            continue
                body = "\n".join(chunks)
            return body[: Config.AI_MAX_INPUT_CHARS], subject, sender, "eml"
        except Exception:
            logger.info("Could not parse .eml upload; treating as text.")

    text = ""
    for encoding in ("utf-8", "utf-16", "latin-1"):
        try:
            text = raw.decode(encoding)
            break
        except (UnicodeDecodeError, LookupError):
            continue
    return text[: Config.AI_MAX_INPUT_CHARS], "", "", "txt"


def strip_email_quotes(text: str) -> str:
    marker = re.split(
        r"\n(?:On .+wrote:|-----Original Message-----|From: .+\nSent:)",
        text,
        maxsplit=1,
    )
    cleaned = marker[0] if marker else text
    return cleaned.strip()


# ---------------------------------------------------------------------------
# Pages
# ---------------------------------------------------------------------------

@app.route("/")
def home():
    return render_template("index.html", college_short=Config.COLLEGE_SHORT_NAME)


@app.route("/news")
def news_page():
    return redirect("/#news")


@app.route("/college")
def college_page():
    return redirect("/#campus")


@app.route("/opportunities")
def opportunities_page():
    return redirect("/#opportunities")


@app.route("/mail")
def mail_page():
    return redirect("/#mail")


@app.get("/auth/google")
def google_login():
    if not Config.GMAIL_ENABLED:
        return json_error("Gmail showcase is disabled on this server.", 503)
    if not Config.SECRET_KEY_CONFIGURED:
        return json_error(
            "Gmail connection needs a stable SECRET_KEY configured on this server.",
            503,
        )
    client_config = google_client_config()
    if client_config is None:
        return json_error("Google OAuth client credentials are missing or invalid.", 503)

    user_id = current_user_id()
    if not user_id:
        return json_error("Please sign in before connecting Gmail.", 401)

    flow = Flow.from_client_config(
        client_config,
        scopes=GMAIL_SCOPES,
        redirect_uri=Config.GOOGLE_REDIRECT_URI,
    )

    authorization_url, state = flow.authorization_url(
        access_type="offline",
        include_granted_scopes="true",
        prompt="consent",
    )

    session["oauth_code_verifier"] = flow.code_verifier
    session["oauth_state"] = state
    session["oauth_user_id"] = user_id

    return redirect(authorization_url)

@app.get("/auth/google/callback")
def google_callback():
    if not Config.GMAIL_ENABLED:
        return json_error("Gmail showcase is disabled on this server.", 503)
    if not Config.SECRET_KEY_CONFIGURED:
        return json_error(
            "Gmail connection needs a stable SECRET_KEY configured on this server.",
            503,
        )

    user_id = current_user_id()
    oauth_user_id = session.pop("oauth_user_id", None)
    expected_state = session.pop("oauth_state", None)
    received_state = request.args.get("state", "")

    if (
        not user_id
        or not oauth_user_id
        or not secrets.compare_digest(user_id, oauth_user_id)
        or not expected_state
        or not received_state
        or not secrets.compare_digest(expected_state, received_state)
    ):
        session.pop("oauth_code_verifier", None)
        return json_error("Invalid OAuth state. Please try connecting again.", 400)

    if request.args.get("error"):
        session.pop("oauth_code_verifier", None)
        return json_error("Google authorization was not completed.", 400)

    try:
        code_verifier = session.pop("oauth_code_verifier", None)

        if not code_verifier:
            return json_error(
                "OAuth verification data is missing. Please try connecting again.",
                400,
            )

        client_config = google_client_config()
        if client_config is None:
            return json_error("Google OAuth client credentials are missing or invalid.", 503)

        flow = Flow.from_client_config(
            client_config,
            scopes=GMAIL_SCOPES,
            state=expected_state,
            redirect_uri=Config.GOOGLE_REDIRECT_URI,
            code_verifier=code_verifier,
        )

        flow.fetch_token(authorization_response=request.url)

        credentials = flow.credentials
        save_gmail_token(user_id, _encrypt_gmail_token(credentials.to_json()))

        return redirect("/#mail")

    except Exception:
        app.logger.exception("Google OAuth callback failed")
        return json_error("Google connection failed. Please try again.", 500)



@app.route("/vault")
def vault_page():
    return redirect("/#vault")


@app.route("/tasks")
def tasks_page():
    return redirect("/#tasks")


@app.route("/favicon.ico")
def favicon():
    return send_from_directory(STATIC_DIR, "favicon.svg", mimetype="image/svg+xml")


@app.route("/manifest.webmanifest")
def manifest():
    payload = {
        "name": "Student Ecosystem — MIT-WPU",
        "short_name": "Ecosystem",
        "description": "Campus updates, opportunities, AI briefings and tasks for MIT-WPU students.",
        "start_url": "/",
        "display": "standalone",
        "background_color": "#f6f7fb",
        "theme_color": "#5b4bff",
        "icons": [
            {
                "src": "/static/favicon.svg",
                "sizes": "any",
                "type": "image/svg+xml",
            }
        ],
    }
    return jsonify(payload)


# ---------------------------------------------------------------------------
# Accounts
# ---------------------------------------------------------------------------

@app.post("/api/auth/signup")
def auth_signup():
    data = request_json()
    email = str(data.get("email") or "").strip().lower()
    password = str(data.get("password") or "")
    name = str(data.get("name") or "").strip()

    if not email or not password:
        return json_error("Email and password are required.")
    try:
        user = create_user(email, password, name)
    except ValueError as error:
        return json_error(str(error), 400)

    session.clear()
    session.permanent = True
    session["user_id"] = user["id"]
    session["user"] = user
    return jsonify(
        {
            "success": True,
            "user": user,
            "csrf_token": _csrf_token(),
            "password_min_length": PASSWORD_MIN_LENGTH,
        }
    ), 201


@app.post("/api/auth/login")
def auth_login():
    data = request_json()
    email = str(data.get("email") or "").strip().lower()
    password = str(data.get("password") or "")

    if not email or not password:
        return json_error("Email and password are required.")

    user = authenticate_user(email, password)
    if not user:
        return json_error("Incorrect email or password.", 401)

    session.clear()
    session.permanent = True
    session["user_id"] = user["id"]
    session["user"] = user
    return jsonify({"success": True, "user": user, "csrf_token": _csrf_token()})


@app.post("/api/auth/logout")
def auth_logout():
    session.clear()
    return jsonify({"success": True, "csrf_token": _csrf_token()})


@app.get("/api/auth/me")
def auth_me():
    user_id = current_user_id()
    return jsonify(
        {
            "authenticated": bool(user_id),
            "user": session_user(),
            "csrf_token": _csrf_token(),
            "password_min_length": PASSWORD_MIN_LENGTH,
            "session_key_configured": Config.SECRET_KEY_CONFIGURED,
        }
    )


# ---------------------------------------------------------------------------
# Core API
# ---------------------------------------------------------------------------

@app.get("/api/health")
def health():
    return jsonify(
        {
            "status": "ok",
            "application": "Student Ecosystem",
            "college": Config.COLLEGE_SHORT_NAME,
            "timestamp": iso_now(),
            "database": "sqlite" if is_database_configured() else "unavailable",
            "ai": "configured" if ai_available() else "fallback",
        }
    )


@app.get("/api/bootstrap")
def bootstrap():
    user_id = current_user_id() or ""
    profile = get_settings(user_id)
    branches = get_available_branches()
    if profile.get("branch") not in branches:
        profile["branch"] = branches[0]
    return jsonify(
        {
            "user": session_user(),
            "csrf_token": _csrf_token(),
            "profile": profile,
            "branches": branches,
            "topics": BRANCH_MAPPINGS,
            "stats": get_stats(user_id),
            "college": {
                "name": Config.COLLEGE_NAME,
                "short_name": Config.COLLEGE_SHORT_NAME,
                "city": Config.COLLEGE_CITY,
                "url": Config.COLLEGE_WEBSITE_URL,
            },
            "features": {
                "ai": ai_available(),
                "campus_live": bool(Config.COLLEGE_WEBSITE_URL),
                "social": social_status(),
            },
            "today": date.today().isoformat(),
            "server_time": iso_now(),
        }
    )


@app.route("/api/profile", methods=["GET", "PATCH", "POST"])
def profile():
    user_id = current_user_id() or ""
    if request.method == "GET":
        return jsonify({"profile": get_settings(user_id)})
    patch = request_json()
    current = get_settings(user_id)
    new_branch = patch.get("branch")
    if new_branch and new_branch not in BRANCH_MAPPINGS:
        return json_error("Unsupported engineering branch.")
    if new_branch:
        # The primary branch is always included by the feed, so it must never
        # be stored as an interest. On a branch switch, drop the old branch too.
        base = patch.get("news_preferences", current.get("news_preferences") or [])
        if not isinstance(base, (list, tuple)):
            base = []
        excluded = {new_branch}
        if new_branch != current.get("branch"):
            excluded.add(current.get("branch"))
        patch["news_preferences"] = [item for item in base if item not in excluded]
    if "news_preferences" in patch:
        preferences = patch.get("news_preferences") or []
        if not isinstance(preferences, (list, tuple)):
            return json_error("News preferences must be a list.")
        patch["news_preferences"] = [
            item
            for item in dict.fromkeys(str(part).strip() for part in preferences)
            if item in BRANCH_MAPPINGS
        ][:7]
    updated = update_settings(user_id, patch)
    return jsonify({"profile": updated, "stats": get_stats(user_id)})


@app.get("/api/branches")
def branches():
    return jsonify({"branches": get_available_branches()})


@app.get("/api/stats")
def stats():
    return jsonify({"stats": get_stats(current_user_id() or "")})


@app.get("/api/news")
def news_api():
    user_id = current_user_id() or ""
    branch = (request.args.get("branch") or get_settings(user_id).get("branch") or "Computer Science").strip()
    if branch not in BRANCH_MAPPINGS:
        return json_error("Unsupported engineering branch.", available_branches=get_available_branches())

    try:
        limit = int(request.args.get("limit", Config.DEFAULT_NEWS_LIMIT))
    except (TypeError, ValueError):
        return json_error("The limit must be a number.")
    if not 1 <= limit <= Config.MAX_NEWS_LIMIT:
        return json_error(f"Limit must be between 1 and {Config.MAX_NEWS_LIMIT}.")

    force_refresh = (request.args.get("refresh", "false") or "").lower() == "true"
    query = (request.args.get("q") or "").strip()
    raw_preferences = request.args.get("preferences", "")
    preferences = [
        item.strip()
        for item in raw_preferences.split(",")
        if item.strip() in BRANCH_MAPPINGS
    ]
    if not raw_preferences:
        preferences = [
            item for item in (get_settings(user_id).get("news_preferences") or [])
            if item in BRANCH_MAPPINGS
        ]

    try:
        payload = load_news(
            branch, limit, force_refresh=force_refresh, query=query, user_id=user_id
        )
        if preferences:
            payload["articles"] = filter_news_by_preferences(
                payload.get("articles", []), preferences
            )
            payload["count"] = len(payload["articles"])
            payload["preferences"] = preferences
    except Exception:
        logger.exception("News feed failed.")
        return json_error("The news feed is temporarily unavailable. Please try again.", 503)
    return jsonify(payload)


@app.get("/api/college-updates")
def college_updates_api():
    try:
        limit = int(request.args.get("limit", 12))
    except (TypeError, ValueError):
        return json_error("The limit must be a number.")
    if not 1 <= limit <= 30:
        return json_error("Limit must be between 1 and 30.")

    force_refresh = (request.args.get("refresh", "false") or "").lower() == "true"
    category = (request.args.get("category") or "").strip()
    query = (request.args.get("q") or "").strip()

    try:
        payload = load_campus(limit, force_refresh=force_refresh, category=category, query=query)
    except Exception:
        logger.exception("Campus feed failed.")
        return json_error("Campus updates are temporarily unavailable. Please try again.", 503)
    return jsonify(payload)


@app.get("/api/social-updates")
def social_updates_api():
    try:
        limit = int(request.args.get("limit", 8))
    except (TypeError, ValueError):
        return json_error("The limit must be a number.")
    if not 1 <= limit <= 20:
        return json_error("Limit must be between 1 and 20.")

    force_refresh = (request.args.get("refresh", "false") or "").lower() == "true"
    try:
        return jsonify(load_social(limit, force_refresh=force_refresh))
    except Exception:
        logger.exception("Social feed failed.")
        return json_error("Social updates are temporarily unavailable.", 503)


@app.route("/api/social/poll", methods=["GET", "POST"])
def poll_social_watch():
    """Check watched official accounts for new posts (Vercel Cron endpoint)."""

    if not cron_request_authorized():
        return json_error("Unauthorized.", 401)

    instagram_enabled = instagram_watch_configured()
    threads_enabled = threads_watch_configured()
    if not instagram_enabled and not threads_enabled:
        return jsonify(
            {
                "status": "skipped",
                "reason": "not_configured",
                "checked": 0,
                "new_alerts": 0,
                "latest": get_latest_social_post(),
                "stats": get_stats(),
            }
        )

    posts: list[dict] = []
    try:
        if instagram_enabled:
            posts.extend(fetch_instagram_watch_updates(Config.INSTAGRAM_WATCH_LIMIT))
        if threads_enabled:
            posts.extend(fetch_threads_watch_updates(Config.THREADS_WATCH_LIMIT))
    except Exception:
        logger.exception("Watched social poll failed.")
        return json_error("Watched social feed is temporarily unavailable.", 503)

    seen: set[str] = set()
    unique_posts = []
    for post in posts:
        key = post.get("id") or post.get("link")
        if key and key not in seen:
            seen.add(key)
            unique_posts.append(post)

    new_alerts = record_social_posts(unique_posts, seed_baseline=True)
    # Refresh the cached campus/social payloads so the latest post is visible
    # on the next request instead of waiting for the normal cache expiry.
    invalidate_cache_prefix("social:")
    invalidate_cache_prefix("campus:")

    return jsonify(
        {
            "status": "ok",
            "checked": len(unique_posts),
            "new_alerts": new_alerts,
            "latest": get_latest_social_post(),
            "stats": get_stats(),
        }
    )


@app.post("/api/social-alerts/read")
def social_alerts_read():
    """Mark watched-post notifications as seen when the bell panel is opened."""

    payload = request_json()
    keys = payload.get("keys")
    marked = mark_social_alerts_read(keys)
    if marked:
        invalidate_cache_prefix("social:")
        invalidate_cache_prefix("campus:")
    return jsonify(
        {"marked": marked, "stats": get_stats(current_user_id() or "")}
    )


@app.get("/api/events")
def events_api():
    track = (request.args.get("track") or "All").strip()
    mode = (request.args.get("mode") or "All").strip()
    deadline = (request.args.get("deadline") or "").strip()
    query = (request.args.get("q") or "").strip()
    saved_only = (request.args.get("saved", "false") or "").lower() == "true"
    force_refresh = (request.args.get("refresh", "false") or "").lower() == "true"

    try:
        limit = int(request.args.get("limit", Config.MAX_EVENTS))
    except (TypeError, ValueError):
        return json_error("The limit must be a number.")
    if not 1 <= limit <= Config.MAX_EVENTS:
        return json_error(f"Limit must be between 1 and {Config.MAX_EVENTS}.")

    try:
        payload = load_events(
            track=track,
            mode=mode,
            deadline=deadline,
            query=query,
            limit=limit,
            force_refresh=force_refresh,
            user_id=current_user_id() or "",
        )
    except Exception:
        logger.exception("Events feed failed.")
        return json_error("Events are temporarily unavailable. Please try again.", 503)

    if saved_only:
        payload["events"] = [item for item in payload["events"] if item.get("saved")]
        payload["opportunities"] = payload["events"]
        payload["count"] = len(payload["events"])
    return jsonify(payload)


@app.get("/api/opportunities")
def opportunities_api():
    """Backward-compatible alias for the old opportunity radar."""
    return events_api()


@app.route("/api/events/refresh", methods=["GET", "POST"])
def refresh_events_cron():
    """Daily Vercel Cron entry point that refreshes the live event feed."""

    if not cron_request_authorized():
        return json_error("Unauthorized.", 401)

    try:
        seed_opportunities()
    except Exception:
        logger.info("Curated event seed refresh failed; continuing with live rows.")

    try:
        invalidate_cache_prefix("events:")
        payload = load_events(force_refresh=True)
    except Exception:
        logger.exception("Scheduled event refresh failed.")
        return json_error("Event refresh failed.", 503)

    return jsonify(
        {
            "status": "ok",
            "count": payload.get("count", 0),
            "live_count": payload.get("live_count", 0),
            "source_status": payload.get("source_status", {}),
            "stats": get_stats(),
        }
    )


@app.route("/api/news/refresh", methods=["GET", "POST"])
def refresh_news_cron():
    """Daily Vercel Cron entry point that builds a fresh, non-repeating feed."""

    if not cron_request_authorized():
        return json_error("Unauthorized.", 401)

    branch = (request.args.get("branch") or get_settings("").get("branch") or "Computer Science").strip()
    if branch not in BRANCH_MAPPINGS:
        branch = "Computer Science"
    try:
        invalidate_cache_prefix("news-feed:")
        payload = load_news(branch, Config.DEFAULT_NEWS_LIMIT, force_refresh=True)
    except Exception:
        logger.exception("Scheduled news refresh failed.")
        return json_error("News refresh failed.", 503)

    return jsonify(
        {
            "status": "ok",
            "branch": branch,
            "count": payload.get("count", 0),
            "as_of_date": payload.get("as_of_date"),
            "stats": get_stats(),
        }
    )


@app.route("/api/summarize", methods=["POST"])
def summarize_mail():
    user_id = current_user_id() or ""
    data = request_json()
    text = (data.get("text") or "").strip()
    subject = (data.get("subject") or "").strip()
    sender = (data.get("sender") or "").strip()
    source = (data.get("source") or "paste").strip()[:20]

    if request.files:
        file_text, file_subject, file_sender, file_source = parse_uploaded_notice()
        if file_text:
            text = text or file_text
            subject = subject or file_subject
            sender = sender or file_sender
            source = file_source or source

    text = strip_email_quotes(text)
    if len(text) < 20:
        return json_error("Add at least a couple of sentences so we can summarize the notice.", 422)
    if len(text) > Config.AI_MAX_INPUT_CHARS:
        text = text[: Config.AI_MAX_INPUT_CHARS]

    summary = summarize_notice(text, subject=subject, sender=sender)
    saved = create_summary(
        {
            **summary,
            "subject": subject or f"Notice — {date.today().isoformat()}",
            "sender": sender,
            "source": source or "paste",
            "body": text,
        },
        user_id,
    )

    task = None
    if data.get("create_task"):
        title = (summary.get("action_items") or [summary.get("tldr") or "Follow up on notice"])[0]
        due = next(
            (item.get("date") for item in summary.get("deadlines") or [] if item.get("date")),
            "",
        )
        task = create_task(
            {
                "title": title[:200],
                "notes": summary.get("tldr", ""),
                "due_date": due,
                "priority": "high" if summary.get("urgency") in {"high", "urgent"} else "medium",
                "tags": ["mail", *normalise_tags(summary.get("tags"))][:5],
                "source_type": "summary",
                "source_id": saved["id"],
            },
            user_id,
        )

    return jsonify(
        {
            "summary": saved,
            "task": task,
            "ai_mode": summary.get("mode", "heuristic"),
        }
    ), 201


@app.route("/api/summaries", methods=["GET", "POST"])
def summaries():
    user_id = current_user_id() or ""
    if request.method == "POST":
        data = request_json()
        text = (data.get("text") or "").strip()
        if not text:
            return json_error("Notice text is required.", 422)
        summary = summarize_notice(
            text,
            subject=(data.get("subject") or "").strip(),
            sender=(data.get("sender") or "").strip(),
        )
        saved = create_summary(
            {
                **summary,
                "subject": (data.get("subject") or "").strip() or "Untitled notice",
                "sender": (data.get("sender") or "").strip(),
                "source": (data.get("source") or "paste")[:20],
                "body": text,
            },
            user_id,
        )
        return jsonify({"summary": saved}), 201

    query = (request.args.get("q") or "").strip()
    limit = request.args.get("limit", 50)
    try:
        limit = int(limit)
    except (TypeError, ValueError):
        limit = 50
    summaries = list_summaries(limit=limit, query=query, user_id=user_id)
    return jsonify({"count": len(summaries), "summaries": summaries})


@app.delete("/api/summaries/<summary_id>")
def remove_summary(summary_id: str):
    if not delete_summary(summary_id, current_user_id() or ""):
        return json_error("Summary not found.", 404)
    return jsonify({"deleted": True, "id": summary_id})


@app.post("/api/summaries/<summary_id>/task")
def summary_to_task(summary_id: str):
    user_id = current_user_id() or ""
    summary = get_summary(summary_id, user_id)
    if not summary:
        return json_error("Summary not found.", 404)
    data = request_json()
    action = (data.get("title") or (summary.get("action_items") or ["Follow up on notice"])[0])[:200]
    due = data.get("due_date") or next(
        (item.get("date") for item in summary.get("deadlines") or [] if item.get("date")),
        "",
    )
    task = create_task(
        {
            "title": action,
            "notes": summary.get("tldr", ""),
            "due_date": due,
            "priority": "high" if summary.get("urgency") in {"high", "urgent"} else "medium",
            "tags": ["mail", *normalise_tags(summary.get("tags"))][:5],
            "source_type": "summary",
            "source_id": summary_id,
        },
        user_id,
    )
    return jsonify({"task": task}), 201


@app.get("/api/tasks")
def tasks():
    user_id = current_user_id() or ""
    status = (request.args.get("status") or "").strip()
    priority = (request.args.get("priority") or "").strip()
    query = (request.args.get("q") or "").strip()
    items = list_tasks(status=status, priority=priority, query=query, user_id=user_id)
    counts = {"todo": 0, "doing": 0, "done": 0}
    for item in list_tasks(user_id=user_id):
        counts[item["status"]] = counts.get(item["status"], 0) + 1
    return jsonify({
        "count": len(items),
        "tasks": items,
        "counts": counts,
        "stats": get_stats(user_id),
    })


@app.post("/api/tasks")
def add_task():
    user_id = current_user_id() or ""
    data = request_json()
    if not (data.get("title") or "").strip():
        return json_error("A task title is required.", 422)
    data["tags"] = normalise_tags(data.get("tags"))
    task = create_task(data, user_id)
    return jsonify({"task": task, "stats": get_stats(user_id)}), 201


@app.route("/api/tasks/<task_id>", methods=["PATCH", "POST", "DELETE"])
def task_detail(task_id: str):
    user_id = current_user_id() or ""
    if request.method == "DELETE":
        if not delete_task(task_id, user_id):
            return json_error("Task not found.", 404)
        return jsonify({"deleted": True, "id": task_id, "stats": get_stats(user_id)})
    patch = request_json()
    if not patch:
        return json_error("No task changes were provided.", 422)
    if "status" in patch and str(patch.get("status", "")).lower() not in TASK_STATUSES:
        return json_error("Status must be one of: todo, doing, done.", 422)
    if "priority" in patch and str(patch.get("priority", "")).lower() not in TASK_PRIORITIES:
        return json_error("Priority must be one of: low, medium, high, urgent.", 422)
    if "title" in patch and not str(patch.get("title", "")).strip():
        return json_error("A task title cannot be empty.", 422)
    if "tags" in patch:
        patch["tags"] = normalise_tags(patch.get("tags"))
    task = update_task(task_id, patch, user_id)
    if not task:
        return json_error("Task not found.", 404)
    return jsonify({"task": task, "stats": get_stats(user_id)})


@app.get("/api/vault")
def vault():
    user_id = current_user_id() or ""
    branch = (request.args.get("branch") or "").strip()
    subject = (request.args.get("subject") or "").strip()
    type_filter = (request.args.get("type") or "").strip()
    query = (request.args.get("q") or "").strip()
    items = list_resources(
        subject=subject, branch=branch, type_filter=type_filter, query=query,
        user_id=user_id,
    )
    all_items = list_resources(user_id=user_id)
    subjects = sorted({item["subject"] for item in all_items})
    types = sorted({item["type"] for item in all_items})
    return jsonify(
        {
            "count": len(items),
            "resources": items,
            "subjects": subjects,
            "types": types,
            "stats": get_stats(user_id),
        }
    )


@app.post("/api/vault")
def add_resource_api():
    user_id = current_user_id() or ""
    data = request_json()
    if not (data.get("title") or "").strip():
        return json_error("A resource title is required.", 422)
    data["tags"] = normalise_tags(data.get("tags"))
    resource = create_resource(data, user_id)
    return jsonify({"resource": resource, "stats": get_stats(user_id)}), 201


@app.route("/api/vault/<resource_id>", methods=["PATCH", "POST", "DELETE"])
def resource_detail(resource_id: str):
    user_id = current_user_id() or ""
    if request.method == "DELETE":
        if not delete_resource(resource_id, user_id):
            return json_error("Resource not found.", 404)
        return jsonify({"deleted": True, "id": resource_id, "stats": get_stats(user_id)})
    patch = request_json()
    if "tags" in patch:
        patch["tags"] = normalise_tags(patch.get("tags"))
    resource = update_resource(resource_id, patch, user_id)
    if not resource:
        return json_error("Resource not found.", 404)
    return jsonify({"resource": resource, "stats": get_stats(user_id)})


@app.get("/api/bookmarks")
def bookmarks():
    type_filter = (request.args.get("type") or "").strip()
    query = (request.args.get("q") or "").strip()
    items = list_bookmarks(
        type_filter=type_filter, query=query, user_id=current_user_id() or ""
    )
    return jsonify({"count": len(items), "bookmarks": items})


@app.post("/api/bookmarks")
def bookmark_toggle():
    user_id = current_user_id() or ""
    data = request_json()
    if not (data.get("item_key") or "").strip():
        return json_error("item_key is required.", 422)
    try:
        result = toggle_bookmark(data, user_id)
    except ValueError as error:
        return json_error(str(error), 422)
    result["stats"] = get_stats(user_id)
    return jsonify(result)


@app.delete("/api/bookmarks/<bookmark_id>")
def bookmark_delete(bookmark_id: str):
    user_id = current_user_id() or ""
    if not delete_bookmark(bookmark_id, user_id):
        return json_error("Bookmark not found.", 404)
    return jsonify({"deleted": True, "id": bookmark_id, "stats": get_stats(user_id)})


@app.get("/api/briefing")
def briefing():
    user_id = current_user_id() or ""
    force = (request.args.get("refresh", "false") or "").lower() == "true"
    result = build_briefing(user_id, force=force)
    return jsonify({"briefing": result, "stats": get_stats(user_id)})


@app.get("/api/search")
def search():
    query = (request.args.get("q") or "").strip()
    if len(query) < 2:
        return jsonify(
            {
                "query": query,
                "tasks": [],
                "summaries": [],
                "vault": [],
                "opportunities": [],
                "bookmarks": [],
            }
        )
    return jsonify({"query": query, **search_all(query, user_id=current_user_id() or "")})


@app.get("/api/notifications")
def notifications():
    """A compact digest used by the header bell."""

    user_id = current_user_id() or ""
    tasks = list_tasks(user_id=user_id)
    due = [
        task for task in tasks
        if task["status"] != "done" and task.get("due_date")
    ][:5]

    stats = get_stats(user_id)

    items = [
        {
            "type": "task",
            "title": task["title"],
            "subtitle": f"Due {task['due_date']}",
            "priority": task.get("priority", "medium"),
            "due_date": task.get("due_date"),
        }
        for task in due
    ]

    # Include important, unhandled Gmail alerts.
    try:
        gmail_alerts = list_gmail_processed_messages(limit=100, user_id=user_id)

        for alert in gmail_alerts:
            try:
                importance = int(alert.get("importance", 0) or 0)
            except (TypeError, ValueError):
                importance = 0
            if alert.get("alert_status") == "open" and importance >= 20:
                items.append({
                    "type": "gmail",
                    "title": alert.get("subject", "Important Gmail alert"),
                    "subtitle": alert.get("tldr", "Important student email"),
                    "priority": alert.get("urgency", "normal"),
                    "importance": alert.get("importance", 0),
                    "message_id": alert.get("message_id"),
                })

    except Exception:
        app.logger.exception("Unable to load Gmail notifications")

    # Include new posts detected by the watched-account poll. The platform is
    # genuine metadata from the official API, never a guessed source.
    for alert in list_social_alerts(limit=5):
        platform = alert.get("source") or "campus account"
        items.append({
            "type": "social",
            "title": alert.get("title") or "New campus post",
            "subtitle": f"New post on {platform} · tap to view in MIT-WPU Updates",
            "priority": "normal",
            "item_key": alert.get("item_key"),
            "link": alert.get("link"),
        })

    stats = get_stats(user_id)
    return jsonify({
        "count": len(items),
        "items": items,
        "stats": stats,
    })

# ---------------------------------------------------------------------------
# Error handling
# ---------------------------------------------------------------------------

@app.after_request
def add_cors_headers(response):
    origin = request.headers.get("Origin", "")
    allowed = Config.CORS_ORIGINS
    if origin and ("*" in allowed or origin in allowed):
        response.headers["Access-Control-Allow-Origin"] = "*" if "*" in allowed else origin
        response.headers["Vary"] = "Origin"
        response.headers["Access-Control-Allow-Methods"] = "GET, POST, PATCH, DELETE, OPTIONS"
        response.headers["Access-Control-Allow-Headers"] = (
            "Content-Type, Accept, X-CSRF-Token, Authorization, X-Cron-Secret"
        )
        response.headers["Access-Control-Max-Age"] = "86400"
    if request.path.startswith("/api/auth/") or request.path.startswith("/api/gmail/"):
        response.headers["Cache-Control"] = "no-store"
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    return response


@app.errorhandler(404)
def not_found(error):
    if request.path.startswith("/api/"):
        return json_error("API endpoint not found.", 404)
    return render_template("index.html", college_short=Config.COLLEGE_SHORT_NAME), 404


@app.errorhandler(413)
def too_large(error):
    return json_error("The uploaded file is too large. Maximum size is 6 MB.", 413)


@app.errorhandler(500)
def server_error(error):
    logger.exception("Unhandled application error: %s", error)
    if request.path.startswith("/api/"):
        return json_error("An unexpected server error occurred.", 500)
    return render_template("index.html", college_short=Config.COLLEGE_SHORT_NAME), 500


if __name__ == "__main__":
    app.run(
        host="0.0.0.0",
        port=Config.PORT,
        debug=Config.DEBUG,
    )
