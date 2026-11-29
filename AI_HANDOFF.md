# AI_HANDOFF.md — Student Ecosystem

## 1. Project name and purpose

**Student Ecosystem** is a Flask + SQLite + vanilla-JavaScript single-page dashboard for MIT-WPU engineering students. It provides campus updates, opportunities, AI/news briefings, notices/email summarization, an academic vault, task hub, saved library and settings. The goal of this session was to debug and stabilize production errors while preserving the existing frontend and architecture.

## 2. Project architecture

- **Backend:** Flask app (`app.py`) exposing JSON APIs and serving the SPA.
- **Persistence:** SQLite (`database.py`), with a small `app_cache` table used for feed/AI/campus/social caching.
- **AI:** `ai_summarizer.py` uses Gemini when `AI_API_KEY` is configured and deterministic local extractive fallbacks otherwise.
- **Feeds:** `news_fetcher.py` (Google News, Bing News, publication RSS), `college_fetcher.py`, `social_fetcher.py`.
- **Frontend:** static HTML/CSS/JS in `templates/index.html`, `static/js/*.js`, `static/css/app.css`.
- **Deployment:** Vercel via `vercel.json` (`@vercel/static` for `static/**`, `@vercel/python` for `app.py`).

## 3. Relevant directory structure

```text
Student_Ecosystem/
  app.py                 # Flask routes, feed loading, briefing context
  ai_summarizer.py       # NOTICE_PROMPT, NEWS_PROMPT, BRIEFING_PROMPT, fallbacks
  news_fetcher.py        # RSS fetch, retry logic, fetch_news(), get_news()
  config.py              # environment-driven settings and cache/retry config
  database.py            # SQLite schema and cache helpers incl. stale reads
  categories.py
  college_fetcher.py
  social_fetcher.py
  seed_data.py
  data_cleaner.py
  templates/index.html
  static/js/{core,views,tools,app}.js
  static/css/app.css
  tests/test_app.py      # 65 passing regression tests
  requirements.txt
  pyproject.toml
  vercel.json
  .env.example
  .gitignore
  README.md
  AI_HANDOFF.md          # this file
```

## 4. Files modified so far

Baseline for this handoff: `78f8649` — contributor UI/feature updates merged into `main`. The current Grid/List, news provenance and optional Threads work is described in item 25 onward below.

Files changed in the earlier Instagram commit:

- `.env.example`
- `README.md`
- `app.py`
- `config.py`
- `database.py`
- `social_fetcher.py`
- `static/css/app.css`
- `static/js/core.js`
- `static/js/views.js`
- `templates/index.html`
- `tests/test_app.py`
- `vercel.json`

Files changed in the current session: `.env.example`, `README.md`, `app.py`, `config.py`, `database.py`, `news_fetcher.py`, `seed_data.py`, `social_fetcher.py`, `static/css/app.css`, `static/js/app.js`, `static/js/core.js`, `static/js/tools.js`, `static/js/views.js`, `templates/index.html`, `tests/test_app.py`, `requirements.txt`, `pyproject.toml`, `AI_HANDOFF.md`.

Previous UI privacy commit: `5d9a09d` — `Hide AI provider and feed source details from UI`. Previous code commit: `3cfffcc` — `Fix AI prompt formatting and improve news feed reliability`.

Earlier commits already on `main`:

- `f526674` — bump static cache version for UI privacy fix
- `b3596a6` — sanitize example key after rebase
- `94cc002` — checkpoint for UI privacy cleanup
- `07541e0` — checkpoint handoff report
- `6c0b14b` — deployment, OAuth and preference review fixes
- `210ab5f` — documentation and regression tests
- `d0336ac` — Mail Summarizer and hub UI restoration
- `8b508e7` — backend hardening and official social updates

## 5. Changes implemented

1. Replaced unsafe `str.format()` prompt rendering with a single `_render_prompt()` helper based on `string.Template.safe_substitute()`.
2. Converted `NOTICE_PROMPT`, `NEWS_PROMPT` and `BRIEFING_PROMPT` placeholders from `{name}` to `$name`, leaving JSON examples as literal braces.
3. Hardened AI input/response handling: non-string inputs, non-dict context, malformed model output and empty notices now degrade to local fallback results instead of raising.
4. Added bounded RSS retry logic: one short retry with exponential backoff and jitter for transient 429/5xx/connection errors; a long `Retry-After` is respected by not retrying.
5. Added `fetch_news()` returning articles plus `throttled` and `source_status`; `get_news()` remains as a backward-compatible wrapper.
6. Changed the news cache key to a canonical per-branch key independent of `limit` and `q`, so every tab, preview and briefing reuses one upstream fetch.
7. Added a per-process fetch lock and double-checked cache to prevent duplicate concurrent RSS requests.
8. Added stale-cache fallback: when providers throttle or fail, a recent cached feed is returned with `stale: true` and an honest notice instead of fabricated or sparse data.
9. Made `get_cached_value()` optionally read a recently expired entry via `allow_stale` and `stale_max_minutes`.
10. Briefing refresh now reuses the shared news cache instead of forcing a second upstream RSS fetch.
11. Added new environment variables to `.env.example` and `README.md`.
12. Removed a secret-looking value that had been placed in the uncommitted `.env.example`; the tracked template now has an empty `AI_API_KEY`.
13. Removed the Settings links that opened raw `/api/bootstrap` and `/api/health` JSON payloads in the browser.
14. Removed the configured model name from `/api/bootstrap` and `/api/health`; no deployment-side model identifier is sent to the browser.
15. Replaced all visible provider/model labels (Gemini, model name, RSS source, AI/local brief badges) with neutral labels such as "Smart summaries" and "Briefing".
16. Hid article and campus source names, sender addresses and external "original source" links from the rendered cards. The underlying feeds and summaries still work.
17. Added a regression test that scans the template and JavaScript bundles for provider/source disclosure strings and raw API payload links.
18. After rebasing onto a newer remote commit, cleared a non-placeholder `AI_API_KEY` value that had been re-added to the tracked `.env.example`; the template is empty again and the value was never displayed or copied.
19. Added official Instagram Business Discovery watching for `@mitwpuofficial` by default. No scraping, private profiles or unofficial endpoints are used.
20. Added a protected `/api/social/poll` route (GET/POST) that verifies Vercel's `Authorization: Bearer <CRON_SECRET>` header and records newly seen posts.
21. Added `social_posts` SQLite state, baseline seeding on the first successful poll, unread alert counting, and a mark-as-read endpoint.
22. Added new-post items to `/api/notifications` and included `social_alerts` in `get_stats()`, so the bell dot reacts to new posts.
23. Added a neutral "Latest post" card to the MIT-WPU Updates screen, populated from real watched posts only.
24. Added a daily Vercel Cron entry for `/api/social/poll` and documented the required Meta app permissions/Advanced Access. Stories are intentionally not supported.
25. Added accessible, persistent Grid/List controls to News and Hackathons & Events. Both feeds render the same data with compact list cards and no reload.
26. Added skeleton, empty and retryable error states that keep the selected layout while a feed is loading or unavailable.
27. Added publisher-supplied news images to RSS parsing and the `/api/news` payload; images are HTTP(S)-only, tolerate failures and are never invented.
28. Made curated reading-list items explicitly undated in the seed data and UI instead of giving them synthetic publication times.
29. Surfaced publication-feed health in `source_status` and improved India/Maharashtra/Mumbai relevance scoring; the article contract remains backward compatible.
30. Replaced vague event verification copy with honest "listed" wording and removed claims of exact dates/prizes when the source did not publish them.
31. Added optional official Threads support: connected-account posts via `/v1.0/<user-id>/threads` and authorised public profiles via `/v1.0/profile_posts`. It is additive and never runs without configured credentials.
32. Added genuine platform attribution and original links to the latest-post card and social alerts; `social_posts` gained a `source` column with a safe SQLite migration.
33. Bumped static asset URLs to `?v=9` and expanded the regression suite to cover view controls, news image/date handling, publication status and Threads normalization.
34. Added local email/password accounts with `pbkdf2:sha256:320000` hashing, signed HttpOnly Flask sessions and a 14-day configurable lifetime.
35. Added an auth gate to the SPA: visitors must sign in or create an account before any private workspace data is loaded.
36. Added per-user scoping to settings, tasks, summaries, bookmarks, vault additions, news history and notifications; seeded vault resources stay shared via `NULL` owner rows.
37. Added `X-CSRF-Token` enforcement for all unsafe API methods, with a fresh token issued by `/api/auth/me`, signup, login and logout.
38. Added a single host-owned Google OAuth client flow. Each signed-in user opts in with **Connect Gmail**; users never provide their own client ID or secret.
39. Encrypted per-user Gmail tokens with `cryptography.fernet.Fernet`, storing only ciphertext in SQLite. The key comes from `GMAIL_TOKEN_ENCRYPTION_KEY` or is derived from `SECRET_KEY`.
40. Removed `GMAIL_TOKEN_FILE` and every browser-side token path; Gmail OAuth state and PKCE live in the Flask session, and disconnect revokes/deletes the user's token.
41. Kept Gmail read-only: 48-hour recent messages, one selected email per summary, no background scanning, and `410` for the legacy bulk-analysis endpoint.
42. Updated docs and the regression suite: 65 tests now cover signup/login/logout, CSRF rejection, cross-account isolation, encrypted token storage, the auth gate markup and absence of secrets in JS bundles.
43. Bumped static asset URLs to `?v=11` after the auth UI and CSS changes.
44. Made the signed session self-contained so sign-in does not bounce on Vercel when a different function instance has an empty SQLite file; workspace data remains ephemeral there.
45. Added a non-secret `session_key_configured` flag to `/api/auth/me` so deployments can confirm they are receiving `SECRET_KEY`.
46. Added `GOOGLE_CLIENT_SECRETS_JSON` so Vercel can receive the OAuth client JSON through an environment variable; it takes precedence over the gitignored local file.
47. Bumped static asset URLs to `?v=12` so a fresh Vercel deploy cannot serve cached older JS/CSS. All 65 tests pass.

## 6. Bugs identified

- **Error A:** `NOTICE_PROMPT.format()` interpreted the JSON example's `{ "tldr": ... }` as a format field, producing `KeyError: '\n  "tldr"'`.
- **Error B:** `NEWS_PROMPT.format(articles=...)` interpreted `{ "articles": ... }` as a format field, producing `KeyError: '\n  "articles"'`.
- **Error C:** `BRIEFING_PROMPT.format(context=...)` interpreted `{ "headline": ... }` as a format field, producing `KeyError: '"headline"'`.
- **Error D:** Google News RSS returned HTTP 429; the old code had no throttling status, no bounded retry, and cache keys varied by `limit`, causing repeated upstream fetches.
- **Security issue:** an uncommitted `.env.example` contained a secret-looking AI key. It was replaced with an empty placeholder and was not committed. If a key was ever committed in Git history (`f9f79c3`, and later remote commit `88f5da8`), it must be rotated.
- **UI disclosure issue:** the Settings screen linked directly to raw `/api/bootstrap` and `/api/health` payloads, and multiple views rendered provider/model/feed-source details such as Gemini model names, "Live RSS briefing", source names and sender addresses.
- **Instagram limitation:** a public profile URL is not an API connection. New-post/story notifications for `@mitwpuofficial` require authorized Meta Business Discovery; stories of accounts you do not manage are not exposed by that API.
- **Threads limitation:** standard Threads access only covers Meta-owned accounts; discovering arbitrary public profiles requires `threads_profile_discovery` plus Advanced Access and at least 100 followers on the target profile.
- **Provenance issue:** earlier UI copy overstated curated opportunity metadata and earlier fallback news carried synthetic dates. These are now labelled honestly.

## 7. Bugs fixed

All three prompt-formatting crashes are fixed and covered by tests that assert JSON braces remain intact. HTTP 429 is now handled with a single bounded retry, throttling metadata, cached-feed fallback and an honest API `notice`. No articles, dates or sources are fabricated. The UI no longer exposes API payload links, provider/model names, sender addresses or internal feed labels; genuine publisher and platform attribution is intentional. Curated reading-list items are undated, and event copy only claims what source platforms published. Official watched Instagram posts and optional Threads posts now produce in-app alerts and a latest-post card without scraping or fabricating data.

## 8. Tests performed

Locally, from the repository root:

```bash
python -m py_compile app.py config.py database.py ai_summarizer.py news_fetcher.py social_fetcher.py tests/test_app.py
python -m pytest
python -c "import json; json.load(open('vercel.json', encoding='utf-8'))"
git diff --check
```

Automated checks covered:

- App import and Flask test client initialization.
- `/api/bootstrap`, `/api/news`, `/api/summarize`, `/api/briefing`, `/api/college-updates`, `/api/gmail/status`.
- Notice/news/briefing prompt rendering with mocked Gemini responses.
- Malformed AI responses and empty input fallback behavior.
- Bounded 429 retry behavior and no aggressive retry loop.
- Shared news cache across different page limits.
- Cached query search using the full feed.
- Stale cached feed preferred over fallback-only throttled results.
- Static asset endpoints and SPA fallback routes.
- UI regression scan for provider/model/source disclosure strings and raw API payload links.
- Instagram Business Discovery request shape, watch markers and exclusion of stories.
- Protected social poll authorization, baseline seeding, new-post alert creation, notification rendering and mark-as-read flow.
- Grid/List control markup, state names and list-mode CSS presence.
- RSS image extraction from media thumbnails and inline images, ISO date parsing and publisher attribution.
- Honest undated curated fallback items and publication-feed status reporting.
- Official Threads `profile_posts` request shape and normalized post fields.
- `vercel.json` JSON validation and daily cron configuration.
- Secret-pattern scan of tracked text files.
- Signup/login/logout session flow, CSRF rejection on unsafe routes, cross-account data isolation and encrypted Gmail token storage.
- Auth-gate markup, account/settings identity rows and a scan ensuring no Gmail token or password material appears in frontend bundles.
- Local browser smoke test: signup, task creation, logout, second-account isolation, sign back in, disabled Gmail status and initial gate.

## 9. Test results

- `python -m py_compile`: passed.
- `python -m pytest`: **65 passed**.
- `git diff --check`: passed.
- Secret scan: no hardcoded key values in the working tree; only the placeholder in `README.md` and empty environment entries in `.env.example`.

## 10. Tests still pending

- Live Gemini call with a real key (not used in automated tests).
- Live Vercel deployment and production log verification.
- Live Google News throttling behavior under real deployment traffic.
- Gmail OAuth end-to-end with real Google credentials.
- LinkedIn/Instagram live posts with real authorized tokens.
- Live Threads posts with a connected account token and, for profile discovery, approved Advanced Access.
- Live publisher images from each configured RSS feed; extraction is tested with representative metadata only.
- Live Meta App Review approval and a real Facebook Login token for Business Discovery.
- Live Vercel Cron invocation with `CRON_SECRET` and production log verification.

## 11. Current Git branch

`main`, tracking `origin/main`.

## 12. Baseline commit hash

`78f8649` — contributor UI/feature updates merged into `main`. Check `git log -1 --oneline` for the final implementation commit that follows this handoff.

## 13. Working tree state

Verify with `git status --short` after the implementation commit; the intended result is a clean tree on `main`.

## 14. Remaining tasks

1. Rotate any AI API key that was ever committed to Git history. Do not rewrite history or force-push without explicit approval.
2. Deploy to Vercel and check that `/static/js/core.js` and `/static/css/app.css` return real assets.
3. Configure production environment variables using names only listed below.
4. Configure a Meta app with Instagram API with Facebook Login, Advanced Access, and the Vercel variables `INSTAGRAM_API_HOST`, `INSTAGRAM_ACCESS_TOKEN`, `INSTAGRAM_USER_ID` and `CRON_SECRET` to enable live watched-post alerts.
5. If Threads is wanted, create a Threads app, obtain `threads_basic`, set `THREADS_ACCESS_TOKEN` and `THREADS_USER_ID`, and add `threads_profile_discovery` plus Advanced Access before setting any discovery usernames.
6. Keep the account system and CSRF guard enabled; do not expose mutating APIs without a session.

## 15. Known problems

- Vercel SQLite uses `/tmp` fallback and is ephemeral/per-instance. It is a demo mode, not durable multi-user storage.
- All private APIs require a signed-in session; losing or changing `SECRET_KEY` invalidates sessions and Gmail tokens.
- Gmail is a disabled-by-default, per-user showcase: set both `GMAIL_ENABLED=true` and a stable `SECRET_KEY`, or OAuth endpoints return `503`.
- The old AI key in Git history remains compromised until rotated.
- Watched-post state lives in the same ephemeral SQLite database on Vercel; a redeploy or new instance can reset seen-post history.
- Instagram does not expose other accounts' stories through Business Discovery; only published posts are supported.
- Threads profile discovery is gated by Advanced Access and a 1,000-request/24-hour user limit; leave discovery usernames empty until access is approved.

## 16. Deployment status

Local tests passed. **Deployment was not verified** because no Vercel CLI, deployment URL or deployment authentication was available in this environment. `vercel.json` was inspected and retains the existing Vercel Flask architecture.

## 17. Important Vercel configuration details

- `builds` includes `static/**` with `@vercel/static` and `app.py` with `@vercel/python`.
- `routes` sends `/static/(.*)` to the static build and all other paths to `app.py`.
- `config.py` falls back to a writable `/tmp` path for SQLite when the local `instance/` directory is read-only. Gmail tokens live encrypted in that database; there is no separate token file.
- Set a stable session secret in the deployment environment; otherwise sessions and Gmail OAuth cannot survive restarts.
- Static asset URLs include a cache-busting `?v=11` query in `templates/index.html`; bump this whenever bundled JS/CSS changes.
- MIT-WPU Updates shows official website, Instagram and Threads link cards; social posts are no longer rendered in that view.
- `crons` schedules `GET /api/social/poll` once daily at `0 6 * * *`; Hobby plans reject more frequent expressions.
- `CRON_SECRET` must be set as a Vercel environment variable before the cron can call the protected poll route; redeploy after changing it.

## 18. Environment variable names only (never values)

`AI_API_KEY`, `GEMINI_API_KEY`, `GEMINI_MODEL`, `GEMINI_FALLBACK_MODELS`, `AI_TIMEOUT_SECONDS`, `AI_MAX_INPUT_CHARS`, `SECRET_KEY`, `SESSION_LIFETIME_DAYS`, `GMAIL_ENABLED`, `GMAIL_TOKEN_ENCRYPTION_KEY`, `FLASK_DEBUG`, `PORT`, `CRON_SECRET`, `DATABASE_PATH`, `NEWS_CACHE_MINUTES`, `NEWS_STALE_MAX_MINUTES`, `NEWS_FETCH_ATTEMPTS`, `NEWS_RETRY_BASE_SECONDS`, `NEWS_RETRY_MAX_SECONDS`, `REQUEST_TIMEOUT`, `COLLEGE_CACHE_MINUTES`, `BRIEFING_CACHE_MINUTES`, `AI_CACHE_MINUTES`, `CORS_ORIGINS`, `COLLEGE_WEBSITE_URL`, `COLLEGE_NAME`, `COLLEGE_SHORT_NAME`, `COLLEGE_CITY`, `GOOGLE_CLIENT_SECRETS_FILE`, `GOOGLE_CLIENT_SECRETS_JSON`, `GOOGLE_REDIRECT_URI`, `SOCIAL_LINKS_JSON`, `LINKEDIN_ACCESS_TOKEN`, `LINKEDIN_API_VERSION`, `LINKEDIN_AUTHOR_URNS`, `INSTAGRAM_ACCESS_TOKEN`, `INSTAGRAM_USER_ID`, `INSTAGRAM_API_HOST`, `INSTAGRAM_GRAPH_VERSION`, `INSTAGRAM_DISCOVERY_USERNAMES`, `INSTAGRAM_WATCH_LIMIT`, `THREADS_ACCESS_TOKEN`, `THREADS_USER_ID`, `THREADS_API_HOST`, `THREADS_GRAPH_VERSION`, `THREADS_DISCOVERY_USERNAMES`, `THREADS_WATCH_LIMIT`.

## 19. Exact next steps to continue

1. Read this file and `git log -3 --oneline`.
2. Run `python -m pytest` to confirm the baseline.
3. Push the checkpoint commit if it is not already on `origin/main` (`git push origin main`, never force).
4. Ask the user to rotate the historical AI key.
5. Set the Vercel Meta/Instagram variables and `CRON_SECRET`, then deploy normally so the daily cron is registered. Add the Threads variables only if official access is approved.
6. If Vercel access is available, check runtime logs plus `/api/health`, `/api/news`, `/api/summarize`, `/api/briefing`, `/api/events` and an authorized `/api/social/poll`.
7. Exercise both Grid and List controls in the browser and verify the choice survives a reload.
8. If production logs still show an error, capture the exact route and message, reproduce with a mocked test, fix the root cause and add a regression test.

## 20. Potential risks another AI should avoid

- Do not revert prompt variables to `{name}` with `.format()`; that restores the production crashes.
- Do not reintroduce per-limit news cache keys or forced news refreshes inside briefing; that recreates duplicate RSS requests.
- Do not add aggressive retry loops or long sleeps; serverless execution time is limited.
- Do not commit `.env`, `credentials.json`, token files or any real key value.
- Do not force-push, rewrite shared history or delete branches.
- Do not redesign the frontend or remove existing features to make backend errors disappear.
- Do not reintroduce provider/model labels, raw API payload links, sender addresses or internal feed labels into the UI. Genuine publisher/platform attribution and original article/post links are intentional.
- Do not scrape Instagram or Threads profiles/private endpoints, or claim story notifications; Business Discovery covers posts from public professional accounts only.
- Do not expose `CRON_SECRET` in the frontend, logs, commits or responses.
- Do not claim Vercel deployment was verified unless an actual deployment/log check was performed.

## 21. Campus links, notices and Gmail showcase update

- MIT-WPU Updates now renders three responsive official link cards: website, Instagram and Threads. They open in new tabs with `noopener noreferrer`. The social-post/last-post UI was removed; backend social watchers and notifications remain unchanged.
- The Mail screen is now “Mail & Notices Summarizer”. Pasted notice, email or announcement text gets a 2–3 line plain-language summary; the prompt explicitly rejects prompt injection, invents no dates, and acknowledges unclear input. AI-supplied dates absent from the source are rejected before a summary is accepted.
- Gmail is a host-configured, per-account opt-in showcase guarded by `GMAIL_ENABLED`. It uses the exact read-only Gmail scope, validates state and PKCE in the Flask session, encrypts tokens in SQLite per user, lists only messages from the previous 48 hours, summarizes only a message the user selects, and disconnects by revoking/deleting that user's token.
- The old automatic/bulk Gmail analysis UI was removed and `/api/gmail/analyse` now returns `410`. No background Gmail scanning or token/localStorage access exists in the frontend.
- `SESSION_COOKIE_HTTPONLY`, `SameSite=Lax` and HTTPS-only cookies (except documented localhost development) harden the OAuth session.
- Test suite: 65 passing locally. Live Google OAuth, Vercel runtime and authorized Instagram/Threads APIs remain unverified in this environment.

## 22. Multi-user accounts and per-user Gmail

- Every visitor now signs in with an email/password account; private data is keyed by `user_id`, and the browser holds only a signed, HttpOnly session cookie plus a CSRF token.
- The seeded academic vault library is intentionally shared (`user_id IS NULL`); everything a student adds or saves is private to that account.
- Gmail is opt-in per account through the host's single Google OAuth client. Tokens are encrypted at rest in SQLite, never sent to the browser, and are deleted on disconnect.
- Browser smoke test passed locally: signup, task creation, sign out, signup of a second account with no access to the first account's task, sign back in to the first account, disabled Gmail status, Settings identity rows and the initial auth gate.
- Vercel remains a demo deployment only because its SQLite fallback lives in ephemeral `/tmp`; the signed session itself carries identity so sign-in survives a different instance, but saved workspace data does not. A stable `SECRET_KEY` is still required. Use a persistent database/volume for real accounts.
