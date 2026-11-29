# Student Ecosystem

A calm, high-signal daily companion for engineering students at **MIT World Peace University (MIT-WPU), Pune**. It pulls campus updates, hackathons and opportunities, engineering/AI news, and turns emails or notices into structured summaries — all connected to one task hub, one academic vault and one saved library.

Built as a zero-build **Flask + SQLite + vanilla JavaScript** single-page app. No Node toolchain, no external database and no API keys are required: everything has a resilient fallback.

---

## What is inside

| Module | What it does |
| --- | --- |
| **Overview** | Greeting, daily AI briefing, live stats, focus ring, next deadlines, quick actions. |
| **MIT-WPU Updates** | Scrapes the official MIT-WPU site (home, notices, news, events), classifies each item, extracts deadlines and writes a TL;DR + "what to do", then merges a curated campus guide when the site is unreachable. Notices / Events / Examination / Placement tabs live here, above official website, Instagram and Threads link cards. Social posts are no longer embedded in this view; backend watchers still power notifications. |
| **Hackathons & Events** | Live hackathon, workshop, conference and campus-event listings from Devfolio, Devpost, Major League Hacking, Luma and the official MIT-WPU site. Each card carries the publisher's poster, dates when published, deadline when published, mode, location, prize/perks when published, a source badge, a direct official link and "why it's worth it". Switch between Grid and List without reloading. A curated evergreen directory fills gaps when a provider is down. |
| **AI News & Briefings** | Multi-source RSS (Google News, a student-specific query, Bing News and engineering/India publications) filtered by branch, deduplicated and ranked for student usefulness. Cards show a publisher-supplied image when available, the real publication date, publisher, branch and a "why it matters" line, then a TL;DR + takeaways; Grid/List switching is instant. Stories are remembered in SQLite: once shown, an article is not shown again on a later day, so each daily edition is genuinely new. Curated reading-list items are labelled as undated rather than given fake timestamps. |
| **Mail & Notices Summarizer** | Paste notice, email or announcement text (or upload `.eml` / `.txt` / `.md` / `.pdf`) for a short 2–3 line summary with stated dates and actions. Saves every summary and can convert the top action into a task. |
| **Academic Vault** | 28 seeded resources plus your own links/notes: subjects, branch scope, types (course, notes, video, practice, tool), starring, search and filters. |
| **Task Hub** | Kanban board (To do / In progress / Done) with drag-and-drop, priorities, due dates, tags, overdue tracking and source links back to campus notices, opportunities, news and mail summaries. |
| **Saved** | One library for bookmarked campus updates, opportunities, briefings and summaries. |
| **Settings** | Account identity, connected Gmail address, profile, branch, news interests, year, semester, goal, and a live status board for AI, campus, social APIs and storage. Gmail has no background scanning setting. |

Global touches: instant search per view, accessible Grid/List controls on News and Events (remembered in the browser), **Ctrl/Cmd + K** command palette (`/` also works), notifications panel for imminent deadlines, skeleton loaders, retryable empty/error states, toasts, keyboard and screen-reader labels, reduced-motion support, dark/light themes (persisted, respects OS preference), responsive laptop/mobile layouts and a mobile bottom navigation bar.

---

## Quick start

```bash
# 1. Create and activate a virtual environment
python -m venv .venv
.venv\Scripts\activate        # Windows
# source .venv/bin/activate   # macOS / Linux

# 2. Install dependencies
pip install -r requirements.txt

# 3. (Optional) configure environment — everything works without it
copy .env.example .env        # Windows
# cp .env.example .env        # macOS / Linux

# 4. Run
python app.py
```

Open <http://localhost:5000>, choose **Create account**, and sign up with an email and password (minimum 8 characters). The SQLite database (`instance/student_ecosystem.db`) is created and seeded automatically on first request. Each account gets its own profile, tasks, summaries, bookmarks, vault additions, news history and Gmail connection; the seeded vault library stays shared.

### Optional: enable Gemini summaries

Add a key to `.env`:

```dotenv
AI_API_KEY=your-google-ai-studio-key
GEMINI_MODEL=gemini-2.5-flash
```

Without a key (or when the API errors, rate-limits or times out) the app transparently uses its deterministic extractive summarizer. Provider and model details are intentionally kept out of the UI; summaries are shown with neutral labels.

### Official MIT-WPU links and optional social APIs

The **MIT-WPU Updates** screen now shows three clean link cards — the official website, Instagram and Threads — linking to `https://mitwpu.edu.in/`, `https://www.instagram.com/mitwpuofficial/` and `https://www.threads.com/@mitwpuofficial`. Each opens in a new tab with `noopener noreferrer`. No posts are fetched, scraped or embedded in this view.

Separately, the backend social watchers remain available for genuine authorised posts and in-app notifications. They do **not** scrape personal profiles, read stories from accounts you do not manage, or invent posts, dates or sources.

1. Additional profile shortcuts can still be exposed through `/api/social-updates` using `SOCIAL_LINKS_JSON`, e.g.
   `[{"label":"MIT-WPU LinkedIn","url":"https://www.linkedin.com/school/.../","platform":"linkedin"}]`.
2. For LinkedIn, use a Posts API token with `r_organization_social` plus an admin/content role on the organisation page. Set `LINKEDIN_AUTHOR_URNS` (`urn:li:organization:<id>` or just the numeric ID). Personal-member posts need the restricted `r_member_social` scope and are not enabled by default.
3. For Instagram, use a **professional** account. With Instagram API set `INSTAGRAM_ACCESS_TOKEN` and `INSTAGRAM_USER_ID`; with the Facebook Graph API set `INSTAGRAM_API_HOST=graph.facebook.com` and a compatible token. `INSTAGRAM_DISCOVERY_USERNAMES` may read public professional accounts through Business Discovery, but only when `INSTAGRAM_API_HOST=graph.facebook.com` and the token has the Facebook Login permissions. It is skipped with an Instagram-Login token. Personal accounts are unsupported.
4. Threads is additive and optional. Set `THREADS_ACCESS_TOKEN` and `THREADS_USER_ID` for a connected account you own (`threads_basic`). Public profile discovery via `THREADS_DISCOVERY_USERNAMES` uses the official `profile_posts` endpoint and requires `threads_profile_discovery` plus **Advanced Access**; standard access only covers Meta-owned accounts. Leave the username list empty unless that access is approved. No Threads request is made without a token.

#### Watching `@mitwpuofficial` for new posts

`INSTAGRAM_DISCOVERY_USERNAMES` defaults to `mitwpuofficial`. The watcher uses Instagram Business Discovery, so it only works if the account is a public Business/Creator account and your Meta app has the required Advanced Access. To enable it:

1. Create a Meta app and enable **Instagram API with Facebook Login**.
2. Connect your own Instagram professional account (linked to a Facebook Page) through Facebook Login. Personal profiles cannot be used.
3. Request `instagram_basic`, `instagram_manage_insights` and `pages_read_engagement`, and get Advanced Access from App Review for reading other professional accounts.
4. In Vercel, set `INSTAGRAM_API_HOST=graph.facebook.com`, `INSTAGRAM_ACCESS_TOKEN`, `INSTAGRAM_USER_ID`, and a random `CRON_SECRET` (letters/numbers only). Redeploy so Vercel captures the new secrets.
5. `vercel.json` schedules `GET /api/social/poll` once daily. Vercel authenticates it with `Authorization: Bearer <CRON_SECRET>`. On Hobby plans daily is the minimum interval; on Pro you can reduce the cron expression to poll more often.

The same `CRON_SECRET` protects two more daily jobs: `/api/events/refresh` (rebuilds the live hackathon/event feed) and `/api/news/refresh` (builds a new dated news edition for the saved branch). Both are safe to call manually with the bearer header.

The first successful poll records existing posts as already seen. Later polls create an in-app notification only for genuinely new posts from Instagram and/or Threads. Stories are not included, because Instagram does not expose other accounts' stories through Business Discovery.

Keep tokens only in `.env`/host environment variables, never in frontend code, commits or screenshots. If a request fails, the official links remain available and a short "unavailable" note is returned by the social API.

### Accounts and privacy

Site accounts use email + password with `pbkdf2:sha256:320000` password hashing and signed, HttpOnly Flask session cookies. There is no password or Gmail token in `localStorage`. All private API routes require a session, and state-changing requests require an `X-CSRF-Token` header issued by `/api/auth/me` (or the bootstrap/login response). Signing out clears the session and all cached UI data for that user.

### Optional: per-user Gmail showcase

Gmail is intentionally off by default. The **host owns one Google Cloud OAuth app**; students do not create their own project or paste client IDs into the site. After signing in, each account clicks **Connect Gmail** to authorize its own mailbox through that app. The connection uses official Google OAuth with the exact read-only `https://www.googleapis.com/auth/gmail.readonly` scope, validates `state` and PKCE in the Flask session, and stores the encrypted token per user in SQLite. Tokens and refresh tokens are never sent to the browser or kept in a shared token file.

When enabled, the Mail & Notices view lists only messages from the previous 48 hours and summarizes a message only after you press **Summarize** on that specific card. There is no automatic or bulk mailbox scanning; the legacy bulk-analysis endpoint returns `410`. **Disconnect** revokes the Google token where possible and deletes that user's saved token. Gmail tokens are encrypted with a key derived from `SECRET_KEY`, or from `GMAIL_TOKEN_ENCRYPTION_KEY` when set; changing either key means users must reconnect.

To activate it:

1. Create one Google Cloud OAuth client of type **Web application** for the host.
2. Register the exact redirect URI, e.g. `https://<your-domain>/auth/google/callback`.
3. For a VM/container, put the downloaded client JSON on the server (never in Git) and set `GOOGLE_CLIENT_SECRETS_FILE`. For Vercel, set `GOOGLE_CLIENT_SECRETS_JSON` to that file’s exact JSON contents instead; the gitignored file is not deployed.
4. Set a stable `SECRET_KEY`, `GMAIL_ENABLED=true` and `GOOGLE_REDIRECT_URI`; optionally set `GMAIL_TOKEN_ENCRYPTION_KEY`.
5. Add your deployment URL to the OAuth consent screen and register the exact callback URL with the client. Gmail read-only is a sensitive scope: use test users while developing, and submit the app for verification before allowing arbitrary public users.

Leave `GMAIL_ENABLED=false` and no Gmail request is made; signed-in users see that the showcase is not configured.

---

## Configuration

All settings live in `.env` (see `.env.example`) and are read by `config.py`.

| Variable | Default | Purpose |
| --- | --- | --- |
| `SECRET_KEY` | random per process locally | Signs sessions and derives the Gmail token encryption key. A stable value is required in production; Gmail OAuth endpoints return `503` without it. |
| `SESSION_LIFETIME_DAYS` | `14` | How long a signed-in session remains valid. |
| `GMAIL_ENABLED` | `false` | Explicit host opt-in for per-user Gmail connections. Without it no token is read or OAuth route is available. |
| `GMAIL_TOKEN_ENCRYPTION_KEY` | empty | Extra Fernet key material for Gmail tokens at rest. Falls back to `SECRET_KEY`; changing it requires users to reconnect. |
| `GOOGLE_CLIENT_SECRETS_FILE` | `credentials.json` | Path to the host's Google OAuth client JSON on a persistent host. |
| `GOOGLE_CLIENT_SECRETS_JSON` | empty | Exact client JSON contents for Vercel. Takes precedence over the file path. |
| `GOOGLE_REDIRECT_URI` | local callback | Exact redirect URI registered with Google. Use the deployed HTTPS URL on Vercel. |
| `FLASK_DEBUG` | `false` | Flask debug mode. |
| `PORT` | `5000` | Development server port. |
| `CRON_SECRET` | empty | Shared secret Vercel sends to `/api/social/poll`. Required to enable the protected polling route. |
| `DATABASE_PATH` | `instance/student_ecosystem.db` | SQLite file. Auto-falls back to a temp dir on read-only hosts such as Vercel. |
| `AI_API_KEY` | empty | Google AI Studio key (`GEMINI_API_KEY` also accepted). |
| `GEMINI_MODEL` | `gemini-2.5-flash` | Primary model. |
| `GEMINI_FALLBACK_MODELS` | `gemini-2.5-flash,gemini-2.0-flash,gemini-1.5-flash` | Ordered fallbacks. |
| `AI_TIMEOUT_SECONDS` | `40` | Per-call AI timeout. |
| `AI_MAX_INPUT_CHARS` | `14000` | Input truncation before sending to the model. |
| `COLLEGE_WEBSITE_URL` | `https://mitwpu.edu.in/` | Campus source. |
| `COLLEGE_NAME` / `COLLEGE_SHORT_NAME` / `COLLEGE_CITY` | MIT-WPU values | Display metadata. |
| `REQUEST_TIMEOUT` | `12` | Outbound HTTP timeout for feeds and scraping. |
| `NEWS_CACHE_MINUTES` | `30` | Shared news feed cache TTL. |
| `NEWS_STALE_MAX_MINUTES` | `1440` | Maximum age of a cached feed used when RSS providers throttle. |
| `NEWS_FETCH_ATTEMPTS` | `2` | Total attempts for a transient RSS failure (one bounded retry). |
| `NEWS_RETRY_BASE_SECONDS` / `NEWS_RETRY_MAX_SECONDS` | `0.4` / `1.5` | Exponential backoff bounds, with jitter. A longer `Retry-After` is respected by not retrying. |
| `COLLEGE_CACHE_MINUTES` | `20` | Campus cache TTL. |
| `BRIEFING_CACHE_MINUTES` | `360` | Daily briefing cache TTL. |
| `AI_CACHE_MINUTES` | `10080` | AI result cache TTL (7 days). |
| `SOCIAL_CACHE_MINUTES` | `30` | Cache TTL for authorised social updates. |
| `EVENTS_CACHE_MINUTES` | `180` | Shared live-event cache TTL. |
| `EVENT_REQUEST_TIMEOUT` | `9` | Per-source timeout when fetching hackathons and events. |
| `MAX_EVENTS` | `60` | Maximum live events kept and returned. |
| `NEWS_MAX_AGE_DAYS` | `7` | Stories older than this are not shown even if unseen. |
| `NEWS_SEEN_DAYS` | `30` | How long shown-story history is kept. |
| `NEWS_MIN_FRESH` | `6` | Target number of genuinely new stories per daily feed. |
| `INSTAGRAM_DISCOVERY_USERNAMES` | `mitwpuofficial` | Public professional accounts watched for new posts. Empty disables watching. |
| `INSTAGRAM_WATCH_LIMIT` | `5` | Number of recent watched posts checked per poll. |
| `THREADS_ACCESS_TOKEN` / `THREADS_USER_ID` | empty | Optional connected Threads account (`threads_basic`). Add only in the host environment. |
| `THREADS_API_HOST` / `THREADS_GRAPH_VERSION` | `graph.threads.net` / `v1.0` | Official Threads API host and version. |
| `THREADS_DISCOVERY_USERNAMES` | empty | Public profiles checked with `threads_profile_discovery`; requires Advanced Access. |
| `THREADS_WATCH_LIMIT` | `5` | Number of recent watched Threads posts checked per poll. |
| `CORS_ORIGINS` | empty (same-origin) | Comma-separated allowed origins. Avoid `*` on a public deployment. |

No secrets are hard-coded; the repository ships only safe defaults. `.env` is git-ignored. A key that was ever committed must be rotated, even if it was later removed from the current files.

---

## How the fallbacks work

Every external dependency has a graceful degradation path:

1. **Campus feed** — MIT-WPU pages are fetched in parallel with a timeout and parsed with BeautifulSoup. If every page fails, a curated 12-item campus guide (with relative deadlines) is returned and clearly labelled "Curated campus guide" in the UI.
2. **Hackathons & events** — Devfolio, Devpost, MLH, Luma and the MIT-WPU events page are fetched in parallel with short timeouts. Results are deduplicated, stored in SQLite and pruned when an event ends or disappears from a source that answered successfully. If every provider is down, the last good rows stay visible and the response is marked `stale`; a curated evergreen directory keeps the page useful.
3. **News** — Google News (broad + student-focused), Bing News and publication feeds (IEEE Spectrum, MIT News, Ars Technica, The Verge, Analytics India Magazine, Inc42, YourStory, Indian Express Education) are deduplicated with canonical URLs, branch-filtered and ranked by recency, substance and student relevance. Every live card shows the publisher-supplied date, publisher name and, when present, a publisher-supplied image; curated reading-list items are explicitly undated. A `news_seen` table records what was shown: same-day refreshes may keep a story, but it is never repeated on a later day. One shared cache serves every page size and search. A transient 429/5xx gets one short, jittered retry; if a provider is still throttled, the app reuses a recent cached feed (clearly marked "stale") instead of fabricating stories, and a curated reading list fills any remaining gap.
4. **AI** — Gemini with model-level fallbacks; on any failure the deterministic summarizer (sentence scoring, date extraction, action-verb detection, category/urgency/tag inference) takes over. Notices and emails get 2–3 line summaries; AI dates not present in the source are rejected. Summaries are cached in SQLite.
5. **Storage** — local SQLite with WAL mode; no Supabase or cloud account needed.
6. **Uploads** — `.eml` is parsed with the standard library (subject/from/plain-text body extracted), `.txt`/`.md` are read directly, PDFs via `pypdf` when available. Files are processed in memory; nothing is written to disk.

---

## API

All endpoints return JSON. Errors use `{"error": "..."}` with an appropriate status code.

| Method | Endpoint | Description |
| --- | --- | --- |
| `GET` | `/api/health` | Liveness, AI availability, storage. |
| `GET` | `/api/auth/me` | Session identity, password policy and CSRF token. |
| `POST` | `/api/auth/signup`, `/api/auth/login`, `/api/auth/logout` | Account creation, sign-in and sign-out. |
| `GET` | `/api/bootstrap` | Profile, branches, college metadata, features, stats, today. |
| `GET` / `PATCH` | `/api/profile` | Read or update name, branch, year, semester, goal. |
| `GET` | `/api/branches` | Available branch list and mappings. |
| `GET` | `/api/stats` | Aggregate counts (tasks, overdue, due this week, bookmarks, summaries, vault, opportunities). |
| `GET` | `/api/college-updates?limit=&refresh=&category=&q=` | Campus feed with category counts and live/curated/social status. |
| `GET` | `/api/social-updates?limit=&refresh=` | Official authorised LinkedIn, Instagram and Threads posts plus configured profile shortcuts. |
| `GET` | `/api/events?track=&mode=&deadline=&saved=&q=&limit=&refresh=` | Live event listings with publisher posters, published dates, source badges and official links. |
| `GET` | `/api/opportunities?...` | Backward-compatible alias for `/api/events`. |
| `GET` / `POST` | `/api/events/refresh` | Protected daily cron: refresh live events from all sources. |
| `GET` | `/api/news?branch=&limit=&refresh=&q=&preferences=` | Dated, student-focused briefings that do not repeat prior days. |
| `GET` / `POST` | `/api/news/refresh` | Protected daily cron: build a fresh edition for the saved branch. |
| `GET` | `/api/briefing?refresh=` | Daily briefing generated from live context. |
| `POST` | `/api/summarize` | JSON `{text, subject, sender, create_task}` **or** multipart file upload. |
| `GET` / `POST` | `/api/summaries` | List saved summaries / summarize a post body. |
| `DELETE` | `/api/summaries/<id>` | Delete a summary. |
| `POST` | `/api/summaries/<id>/task` | Convert a summary into a task. |
| `GET` / `POST` | `/api/tasks` | List (`status`, `priority`, `q`) or create tasks. |
| `PATCH` / `DELETE` | `/api/tasks/<id>` | Update (title, notes, due date, priority, status, tags) or delete. |
| `GET` / `POST` | `/api/vault` | List (`subject`, `branch`, `type`, `q`) or add resources. |
| `PATCH` / `DELETE` | `/api/vault/<id>` | Update or delete a resource. |
| `GET` / `POST` | `/api/bookmarks` | List or toggle a bookmark (`item_key` toggles). |
| `DELETE` | `/api/bookmarks/<id>` | Remove a bookmark. |
| `GET` | `/api/search?q=` | Cross-entity search for the command palette. |
| `GET` | `/api/notifications` | Deadlines needing attention. |
| `GET` | `/auth/google`, `/api/gmail/status` | Optional Gmail OAuth connection and status (requires `GMAIL_ENABLED=true`). |
| `GET`, `POST` | `/api/gmail/messages`, `/api/gmail/messages/<id>/summarize` | List recent (48-hour) messages / summarize one selected message. |
| `POST` | `/api/gmail/disconnect` | Revoke and delete the saved Google token. |
| `GET` | `/manifest.webmanifest` | PWA manifest. |
| `GET` | `/favicon.ico`, `/static/*` | Icons and assets. |

Except for health, auth, Gmail status and the protected cron endpoints, all API routes require a signed-in session. Unsafe methods (`POST`, `PATCH`, `PUT`, `DELETE`) also require the session's `X-CSRF-Token`. Legacy paths `/news`, `/college`, `/opportunities`, `/mail`, `/vault`, `/tasks` redirect (302) into the SPA hash routes.

---

## Project structure

```
Student_Ecosystem-main/
├── app.py               # Flask app, routes, JSON API, upload parsing, error handling
├── config.py            # Environment-driven configuration with safe defaults
├── database.py          # SQLite schema, migrations and all CRUD helpers
├── seed_data.py         # Curated campus guide, opportunities, vault resources, news fallback
├── ai_summarizer.py     # Gemini client + fallback, notice/news/briefing summarization
├── college_fetcher.py   # Parallel MIT-WPU scraping, classification, curated merge
├── event_fetcher.py     # Devfolio/Devpost/MLH/Luma/MIT-WPU live event aggregation
├── news_fetcher.py      # Multi-source RSS, dedupe, branch filtering, student relevance
├── social_fetcher.py    # Optional official LinkedIn/Instagram/Threads adapters and links
├── categories.py        # Branch mappings and keyword routing
├── data_cleaner.py      # Text cleaning helpers
├── templates/index.html # SPA shell, icon sprite, all views
├── static/css/app.css   # Design system, dark/light, responsive, animations
├── static/js/core.js    # State, API client, router, palette, toasts, theme
├── static/js/views.js   # Overview, campus, opportunities, news, saved renderers
├── static/js/tools.js   # Mail, vault, tasks, settings, action handlers
├── static/js/app.js     # Boot sequence and event wiring
├── static/favicon.svg
├── instance/            # SQLite database (created at runtime, git-ignored)
├── tests/test_app.py    # End-to-end API tests
├── requirements.txt
└── .env.example
```

---

## Tests

```bash
pip install pytest
pytest
```

The suite uses a temporary SQLite database, so it never touches your real data. It exercises health, signup/login/logout, CSRF enforcement, per-account data isolation, encrypted Gmail token storage, bootstrap, profile and news preferences, campus feeds, social endpoints, opportunities, news query filtering, briefing refresh, search, notifications, the notice/email summarizer (JSON + `.txt` + `.eml` uploads, 2–3 line output and invented-date rejection), summaries-to-task conversion, task CRUD/validation, vault CRUD, bookmarks, static assets and SPA routes.

Manual smoke test after starting the server:

- `http://localhost:5000/api/health` → `{"status":"ok", ...}`
- Create two accounts and confirm tasks/summaries/bookmarks do not cross between them.
- Try **Mail & Notices → Load sample notice → Summarize**
- Add a task, drag it between columns, bookmark an opportunity, run **Ctrl/Cmd + K**, toggle the theme, resize to a phone width.
- Sign out and confirm the private APIs return `401` until you sign back in.

---

## Deployment

### Render / Railway / Fly.io / any VM

```bash
gunicorn -w 2 -b 0.0.0.0:8000 app:app
```

Set `SECRET_KEY`, keep `DATABASE_PATH` on a persistent volume (e.g. `/data/student_ecosystem.db`), and optionally add `AI_API_KEY`.

### Vercel

`vercel.json` builds `static/**` with `@vercel/static` (Vercel ignores Flask's `static_folder` when `builds` is used), then routes `/static/*` to those files and all other paths to the Flask app. Serverless filesystems are read-only apart from `/tmp`; `config.py` falls back to a writable temp path for SQLite. Set a stable `SECRET_KEY` and `CORS_ORIGINS` to the deployment origin. After deploying, open `/api/auth/me` and confirm `"session_key_configured": true`; if it is `false`, the deployment is not receiving `SECRET_KEY` and sign-in will bounce. For Gmail, also set `GMAIL_ENABLED=true`, `GOOGLE_REDIRECT_URI=https://<your-domain>/auth/google/callback`, and `GOOGLE_CLIENT_SECRETS_JSON` containing the exact contents of `credentials.json` (the gitignored file is not deployed). Without `GMAIL_ENABLED`, `SECRET_KEY`, or valid client credentials, Gmail connection is disabled with a clear `503` rather than failing at the OAuth callback.

**Important:** Vercel SQLite is a **demo mode only**. The signed session carries the account identity, so a stable `SECRET_KEY` keeps a user signed in even if a different function instance has an empty database. However, `/tmp` is ephemeral and per-instance, so tasks, bookmarks, summaries, encrypted Gmail tokens and the database can disappear on redeploy or when another instance serves the request. Treat Vercel as a presentation/demo deployment. For real multi-user data, deploy on a VM/container with a persistent `DATABASE_PATH` volume (or replace SQLite with a managed database) and keep `SECRET_KEY` stable. Register the exact redirect URI with Google and keep `credentials.json` out of the repository.

### Docker (optional)

```dockerfile
FROM python:3.12-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY . .
ENV PORT=8000
EXPOSE 8000
CMD ["gunicorn", "-w", "2", "-b", "0.0.0.0:8000", "app:app"]
```

---

## Troubleshooting

| Symptom | Fix |
| --- | --- |
| "Curated campus guide" badge | The MIT-WPU site was unreachable or changed structure. The app stays useful; update `COLLEGE_WEBSITE_URL` or selectors in `college_fetcher.py` if needed. |
| "Smart local summaries" | No `AI_API_KEY`, or Gemini was rate-limited/timed out. Everything still works. |
| News looks old | Feeds are cached for `NEWS_CACHE_MINUTES`; press **Refresh**. Stories older than `NEWS_MAX_AGE_DAYS` and stories already shown on a previous day are hidden by design. |
| Event list is empty | All five event sources may be temporarily down. The curated directory still renders; check `/api/events?refresh=true` or the `source_status` field. |
| Database reset | Delete `instance/student_ecosystem.db`; it is recreated and reseeded on the next request. |
| Port already in use | Set `PORT=5001` in `.env` or run `flask --app app run --port 5001`. |

---

## Scope and honesty

The campus scraper targets the public MIT-WPU website and is intentionally defensive: it never invents notices. When it cannot read the site, curated guide items are labelled as such. The Campus screen shows official website, Instagram and Threads links instead of embedded social feeds. Curated opportunities are evergreen and carry no invented dates; live listings use only metadata published by their source platform. News dates, images and publishers come from the feed; curated reading-list items are labelled as undated. Notice summaries are 2–3 lines and reject AI-supplied dates absent from the source, though AI output can still be wrong — verify important details. Social posts appear only from officially authorised APIs that you configure; Threads discovery requires Advanced Access. Gmail is a disabled-by-default, host-configured, opt-in connection for each signed-in account. Password hashes, session cookies and encrypted tokens stay server-side; the browser never receives Gmail credentials.
