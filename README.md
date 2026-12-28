# ePepper

A self-hosted e-ink recipe display for the kitchen. A 7.5" panel on the
counter shows the current recipe; you push new recipes to it from a
**web app** or a **Telegram bot**, the panel cycles its pages with
physical buttons, and a midnight scheduler resurfaces year-ago recipes
on their anniversary.

```
   ┌──────────────┐                              ┌──────────────────────────┐
   │  Web app     │  URL / image                 │  Python server           │
   │  (PWA)       │ ───────────────────────────► │  (FastAPI +              │
   │              │  browse, sort, push          │   python-telegram-bot)   │
   ├──────────────┤                              │                          │
   │  Telegram    │  URL / photo                 │  ▸ display state         │
   │  bot         │ ───────────────────────────► │  ▸ recipe repertoire     │
   │              │  /search /status /clear      │    (SQLite + FTS)        │
   └──────────────┘ ◄── alerts + backup ──────── │  ▸ anniversary +         │
                                                 │    Fooby fallback        │
                                                 │  ▸ device monitoring     │
                                                 └─────────────┬────────────┘
                                                               │ GET  /version
                                                               │ GET  /image (BMP)
                                                               │ POST /device/status
                                                               ▼
                                                 ┌──────────────────────────┐
                                                 │  ESP32-S3 +              │
                                                 │  reTerminal E1001        │
                                                 │  (7.5" UC8179 e-paper)   │
                                                 │                          │
                                                 │  wakes on button or      │
                                                 │  daily timer; posts      │
                                                 │  battery + SHT40 + RSSI, │
                                                 │  fetches the BMP         │
                                                 └──────────────────────────┘
```

- **`server/`** — Python backend. Parses recipe URLs via
  [recipe-scrapers](https://github.com/hhursev/recipe-scrapers), OCRs
  recipe photos via the configured LLM, renders the panel image
  server-side, persists saved recipes to SQLite, runs the anniversary
  scheduler, and exposes the BMP frames + page navigation to the
  firmware.
- **`esp32/`** — PlatformIO firmware for the XIAO ESP32-S3 module on
  the Seeed reTerminal E1001. Wakes only on a button press or a daily
  timer — no schedule-driven polling. The firmware draws nothing on
  its own; every pixel is rendered server-side.

## Features

- **Two control surfaces.** A PWA-installable web app at `/app/` and a
  Telegram bot — pick whichever fits the moment. Both can add recipes
  (URL or image), search the repertoire, and push to the display.
- **Repertoire.** Saved recipes persist in SQLite with FTS5 full-text
  search over title + ingredients + tags, sorted most-recently-cooked
  first. Filter by source (a website, a named cookbook) or tag,
  paginate via infinite scroll. A live "on display" badge marks the
  recipe currently rendered on the panel.
- **Source provenance.** Each recipe carries a source — a website
  host or a named cookbook (`cookbook://<name>/<slug>` URLs, produced
  by the screenshot prompt with the LLM inferring `<name>` from
  visible branding in the photo). The source surfaces on the repertoire
  cards, the recipe detail page, the bot's `/status`, and inline on
  the e-ink panel (with the "from" word localised).
- **Anniversary scheduler.** At local midnight, picks a recipe you
  displayed on this calendar day in any past year and pushes it again
  — so a meal you cooked this time last year resurfaces. Falls back to
  Fooby's weekly-inspiration block when no anniversary exists.
- **Device monitoring.** Battery %, Wi-Fi RSSI, ambient temp +
  humidity (SHT40), last-seen freshness — visible on the web status
  page and in `/status` on the bot. A one-shot alert goes out when the
  battery drops below 3.5 V; a stale heartbeat is flagged inline.
- **Backup to Telegram.** The midnight scheduler tick uploads a
  gzipped SQLite snapshot to a configurable Telegram chat — but only
  when the repertoire has changed since the previous upload. Quiet days
  produce no message; busy days produce one. Unlimited versioned
  history at no storage cost.
- **Share links.** A *Share* button on any recipe mints a signed,
  read-only URL that anyone can open — no account, no access to the
  rest of the repertoire — and that stops working after 24 hours.
- **Dark mode.** Follows the OS preference automatically (with a
  manual toggle in the header), including matching mobile browser
  chrome.
- **Live display preview.** The web status page renders the panel's
  current 800 × 480 frame so you can see what's showing without
  walking to the kitchen.

## Installation

### Prerequisites

You'll need:

1. A Linux/Mac host that can run Docker (the server lives in a
   container).
2. A reverse proxy in front of it terminating TLS — the web app sets
   a `Secure` cookie, so HTTPS is required for login. Caddy, nginx,
   Traefik, anything that does ACME.
3. A Telegram bot token (free, from [@BotFather](https://t.me/BotFather)).
   *Note:* the bot is currently a hard dependency of the server; even
   if you only want to use the web app, the server won't start
   without a token.
4. *Optional, for the e-ink display itself:* a Seeed reTerminal
   E1001 (XIAO ESP32-S3 + 7.5" UC8179 e-paper). The server is useful
   without it — the web app fully replaces the panel for browsing —
   but the device is the project's headline use case.

### Server

```bash
cd server
cp .env.example .env
# Edit .env: paste your Telegram bot token, an API_KEY you generate, and
# your Telegram user id in ALLOWED_USERS.
# Pre-create the bind-mount targets so docker doesn't auto-create them
# as root — the compose file resolves these relative to the project root.
mkdir -p ../data ../firmware
docker compose -f ../docker-compose.yml up -d --build
```

Generate a strong `API_KEY` once:

```bash
python3 -c "import secrets; print(secrets.token_urlsafe(32))"
```

The container mounts `./data:/app/data` for the SQLite repertoire. Set
up `BACKUP_CHAT_ID` (see below) for off-host versioned backups.

Runtime: Python 3.12 in the bundled Dockerfile.

### Reverse proxy

Point your reverse proxy at the container's `API_PORT` (default
`8080`) and terminate TLS in front. The web app at
`https://<your-host>/app/` will sign in fine over HTTPS; the
device-facing endpoints (`/version`, `/image`, `/device/status`) use
Bearer auth and don't depend on TLS, but you should still proxy them
over HTTPS.

### Firmware

See [Firmware](#firmware) below if you have the reTerminal E1001.
The web app and bot work fine without the device — they just don't
have anywhere to push the rendered image.

## Usage

### Adding a recipe

Two input formats, both surfaces accept both:

| Source | What it does |
|---|---|
| **URL** | Fetched + parsed by [recipe-scrapers](https://github.com/hhursev/recipe-scrapers). Tracking params (`utm_*`, `fbclid`, `ref`, `gclid`) are stripped before the URL is canonicalized + deduped. |
| **Image** | OCR'd via the configured LLM, then ingested into the same canonical recipe shape as a URL. Telegram caption / web filename rides along as a context hint so the model can fill `source_name` even when the photo doesn't show the cover. |

**From the web app:** open `/app/add`, paste a URL, or pick a photo.

**From Telegram:** paste a URL into the chat, or send a photo (optional
caption is forwarded to the OCR LLM as a hint).

Adding via the web lands the recipe in the repertoire immediately. Adding
via the Telegram bot pushes to the panel right away; tap 💾 **Save** on
the resulting message to keep it in the repertoire.

### Browsing the repertoire

The web app's home page (`/app/`) is the main browse surface:

- **Search** by title, ingredients, or tags (FTS5, accent-insensitive).
- **Sorted most-recently-cooked first**, fixed (no manual sort
  toggle) — the repertoire tracks every push so what surfaces is what
  you actually cook, not what you once meant to. A search query
  switches to FTS5 relevance order instead.
- **Filter** to a specific source (Fooby, BBC, a named cookbook, …), or
  to a **tag** (edited per recipe from its detail page; selectable
  from the filter dropdown, or via `?tag=<name>`).
- **Currently-on-display badge.** The recipe live on the panel is
  flagged with a monitor icon next to its row.
- **Source attribution.** Each card carries a `from <Source>` chip
  next to the title — same source name that's shown on the status
  page, the bot's `/status` / `/search` / push confirmations, and the
  e-ink panel itself.

In the bot, `/search <query>` returns the top 5 results as a tappable
keyboard.

### Pushing to the display

From the web app, open a recipe and click **Display**. From the bot,
tap the result number in a `/search` reply, or paste a URL (which pushes
to the panel right away, even one the repertoire already knows).

The panel renders title + ingredients + numbered steps across as
many pages as fit (a tall recipe might be 2–3 pages). The header carries `Title from Source —
page X/Y` (with the `from` word localised — `from`/`aus`/`de`/`da`
for en/de/fr/it), followed by total time and servings on the meta
line. The source is omitted entirely for OCR'd photos that yielded
no `source_name`.

The web recipe page has a **Serves** slider when the recipe's servings
contain a number. Moving it rescales the leading quantity of
each ingredient line — `200 g` → `400 g`, `½ TL` → `1 TL`, `2-3` →
`4-6` — and pushing to the display sends the panel the same scaled
amounts and serving count. Numbers later in a line (the `400 g` in
`1 Dose (400 g) Tomaten`) and lines without a leading number are left
as written. Recipes whose servings have no number get a **Batch**
slider instead (×½ to ×4 in halves); it scales the ingredients the same
way and adds the multiplier to the panel's meta line (`90 MIN · ×2`).
Bot and scheduler pushes always show the recipe as written.

### Editing recipes

From the web app's recipe page: edit tags, scale the servings, push to
the display, share, or delete.

Deletes are soft (the row is hidden via `deleted_at` with no UI
restore). If you genuinely need a deleted recipe back, pull it from
the most recent Telegram backup snapshot or clear `deleted_at` in
SQL.

### Sharing a recipe

*Share* on the recipe page mints a link like
`https://<your-host>/app/s/v1.168.1789388694.uaTOSPTKVnoWxBGgex79kQ`
and shows it in a field you can copy. Send it to whoever asked for the
recipe: it opens a single standalone page with the title, timing,
ingredients, instructions and the original source — and nothing else.
No sign-in, no navigation into the app, no cookie, and no way to reach
any other recipe.

**Links last 24 hours and cannot be withdrawn early.** The link carries
its own claims (which recipe, until when) plus an HMAC over them, keyed
by `API_KEY`; the server stores nothing and verifies by recomputing the
signature. That's what makes minting one a button press rather than a
config change — but with no stored record there's nothing to revoke, so
the lifetime *is* the revocation. Rotating `API_KEY` invalidates every
outstanding link at once, though it also signs out every browser, so
it's a blunt instrument.

What the shared page deliberately leaves out: when *you* saved or last
cooked the recipe (facts about your kitchen, not the recipe) and its
tags (your filing, and the links would go nowhere for a visitor).

The link is a credential in a URL, which is the shape this project
otherwise avoids — see the `?key=` note under
[API endpoints](#api-endpoints). It's acceptable here because a share
token opens one recipe, read-only, for a day, where `API_KEY` opens
everything including the firmware image. The difference is defended
rather than assumed:

- the shared page sends `Referrer-Policy: no-referrer` (without it the
  URL would travel to Google in the `Referer` of the page's own font
  request),
- it sends `X-Robots-Tag: noindex` so a forwarded link can't turn up in
  search results,
- and the server redacts the token from uvicorn's access log, which is
  the specific leak that got `?key=` removed.

An expired link says so (HTTP 410) rather than 404ing, so the recipient
knows to ask for a fresh one instead of re-checking the URL. A link to a
deleted recipe says the same thing.

### Cycling pages on the device

Three physical buttons:

- **Refresh** (right / green): short — re-fetch; long press — force a
  full panel redraw.
- **Next** (middle): next page.
- **Prev** (left): previous page.

Page turns (next/prev) are served from the device's on-flash
cache — **no Wi-Fi**. A refresh pulls the whole recipe into flash up front,
so flipping pages afterwards is local and quick. Only the refresh button
and the daily timer touch the network. See [On-device page cache](#on-device-page-cache).

### Day-to-day rhythm

- Tap a recipe URL into the web app or the bot; it lands on the panel.
- Cook from the panel — buttons cycle pages.
- The recipe goes into the repertoire automatically (web Add) or as soon
  as you tap 💾 Save on the bot's push message. Every push to the
  panel bumps `last_displayed_at`, so it surfaces near the top of the
  repertoire list.
- A year later, the anniversary scheduler resurfaces it at midnight.

## Server

### Environment variables

| Variable | Description |
|---|---|
| `TELEGRAM_BOT_TOKEN` | From [@BotFather](https://t.me/BotFather). **Required** — server won't start without it. |
| `API_KEY` | Shared secret for ESP32 ↔ server auth, and the web-UI login. **Required** — server refuses to start if unset or empty. Generate one as shown in the install steps above. |
| `ALLOWED_USERS` | Comma-separated Telegram user IDs allowed to talk to the bot. Empty **denies all** (safer default — an unconfigured bot is closed, not open). Set to at least your own user id to use the bot. |
| `API_PORT` | Server port (default: `8080`). |
| `PHOTO_MAX_MB` | *Optional, default `8`.* Maximum size in MB for web photo uploads on `/app/add`. Larger uploads are rejected with a clear error before they hit the LLM. |
| `BACKUP_CHAT_ID` | *Optional.* Telegram chat/channel id (e.g. `-1003608522302`) to receive a daily gzipped DB snapshot. The midnight scheduler tick skips the upload when the repertoire hasn't changed since the previous one. Unset = backups disabled. Also doubles as the **fallback alert recipient** for low-battery warnings when `ALLOWED_USERS` is empty — so a closed bot still surfaces a dying battery somewhere. |
| `WEB_URL` | *Optional.* Public URL of the web app (e.g. `https://epepper.example.com`). When set, the bot's `/start` and `/help` include a clickable link to `<WEB_URL>/app/`. |
| `TZ` | Set in `docker-compose.yml`, default `Europe/Zurich`. Drives the midnight anniversary tick and the `last_displayed_at` MM-DD comparison. |
| `DEVICE_WAKE_HOUR_LOCAL` | *Optional, default `6`.* Wall-clock hour (0–23) the e-ink panel aligns its daily timer wake to — so the panel is fresh when you walk into the kitchen at breakfast instead of drifting via a flat 24 h offset from the last button press. The server returns the seconds-until-next-hit as `next_wake_in_s` on every `/version` query. |
| `LLM_API_URL` | *Optional.* OpenAI-compatible base URL (the client appends `/chat/completions`) — e.g. `https://api.infomaniak.com/2/ai/<product_id>/openai/v1`. Paired with `LLM_API_KEY` to enable the URL fallback and photo OCR. Unset = URL fallback skipped, photo uploads rejected. |
| `LLM_API_KEY` | *Optional.* Bearer key for the LLM endpoint. Unset = URL fallback skipped, photo uploads rejected. |
| `LLM_TEXT_MODEL` | *Optional, default `mistralai/Ministral-3-14B-Instruct-2512`.* Model used for the URL-flow LLM fallback when recipe-scrapers fails and no embedded JSON-LD is present. |
| `LLM_VISION_MODEL` | *Optional, default `mistralai/Ministral-3-14B-Instruct-2512`.* Vision-capable model used to OCR uploaded recipe photos into the canonical recipe shape. |
| `LLM_TRANSLATE_MODEL` | *Optional, default `mistralai/Ministral-3-14B-Instruct-2512`.* Model used for recipe → bilingual FTS-keyword translation. Falls back to `LLM_TEXT_MODEL` if explicitly cleared. |
| `API_HOST` | *Optional, default `0.0.0.0`.* Bind address for the FastAPI server inside the container. |
| `DATA_DIR` | *Optional, default `/app/data`.* In-container path for the SQLite repertoire + backup-state file. Override only if you've remapped the bind-mount target. |

### Web app (`/app/`)

The web UI lives at `https://<your-host>/app/`. Server-rendered HTML
+ HTMX partials, no build step, ~50 KB JS bundled locally.

- **Sign in** with the same `API_KEY` the device uses. The login sets an
  `epepper_auth` cookie (`HttpOnly`, `Secure`, `SameSite=Lax`) whose value
  is an HMAC of the API key — not the key itself, so a leaked cookie can't
  be replayed as the device Bearer token. There's no server-side session
  store: the cookie validates by recomputation, so rotating `API_KEY` logs
  everyone out. The cookie lasts 30 days. `Secure` means you must serve
  `/app/` over HTTPS or the login won't stick.
- **Pages:**
  - `/app/` — repertoire list (search, source + tag filters,
    infinite scroll, on-display badge).
  - `/app/add` — URL paste or recipe-photo upload.
  - `/app/recipes/<id>` — recipe detail (tags, servings / batch slider, push,
    share, delete).
  - `/app/s/<token>` — a shared recipe. The one page that needs no
    session; the token is the credential. See
    [Sharing a recipe](#sharing-a-recipe).
  - `/app/status` — live panel preview, panel state, repertoire
    stats + last backup, device readings.
- **Dark mode.** Follows OS preference automatically; a `☀/☾`
  toggle in the header overrides and persists in `localStorage`.
  Mobile browser chrome (URL bar, status bar) flips with the page
  via `theme-color` metas.
- **PWA.** A `manifest.webmanifest` lets you install the app to the
  home screen as a standalone app. There's no service worker — every
  request hits the network, so the repertoire is never stale (and the
  app needs connectivity to load).

The login cookie also unlocks `/version`, `/image`, etc. for the
browser, so you can debug the device by opening those URLs after
signing in.

### Recipe repertoire (SQLite)

Recipes persist to `data/recipes.db` (stdlib `sqlite3`, no extra
dependency) **only when you explicitly save them**. The bot's URL paste
confirms, then pushes the recipe to the panel and stashes it in memory;
tapping 💾 Save commits it to the repertoire. The web Add flow saves the recipe
to the repertoire immediately and leaves the panel alone (click *Display*
to push). An unsaved recipe never enters the database, but while it is on
the panel a copy sits in `data/panel_unsaved.json`, so a container restart
re-renders it.

Schema:

- `recipes(id, url, title, parsed_json, lang, saved_at, created_at, deleted_at, source, last_displayed_at, translated_keywords, tags)` — `translated_keywords` is the LLM-produced FR/DE search blob (NULL = pending, `""` = tried & gave up); `tags` is a comma-separated lowercase list (NULL = none).
- `recipes_fts` — FTS5 virtual table over (title, ingredients, tags, translated). The `translated` column carries the LLM FR/DE keywords so a recipe stored in one language is searchable from the other.
- `display_panel(id, recipe_id, page, servings, multiplier)` — singleton row (`id` locked to 1) tracking the saved recipe currently on the panel, so a container restart re-renders it. `servings` is the count it was scaled to on push, `multiplier` the batch factor for a recipe without a count (at most one is set; NULL = as written).
- `schema_version(version, applied_at)` — which migrations have been applied (see Migrations below).
- `meta(key, value)` — free-form bootstrap flags (e.g. `fts_rebuilt`).

`saved_at` is the canonical "first saved" timestamp — never moves once
set. `last_displayed_at` is bumped every time the row is pushed to the
panel (web *Display* button, bot `/search` push, anniversary
scheduler, …) and drives the repertoire's fixed most-recently-cooked-first
ordering + the anniversary picker. NULL is a first-class state ("never
cooked") — rows in a repertoire upgraded from before this column existed
start NULL and only get populated when something pushes them, so existing
recipes show up as **never cooked** in the repertoire list and on the
detail page until you display one; never-cooked rows sink to the bottom
of the list (nothing is more stale than a recipe you've never cooked).

The repertoire card and detail page render `cooked <when>` (or `never
cooked`), where `<when>` is a humanised relative phrase — `yesterday`,
`3 days ago`, `last week`, `last month`, `2 years ago`, etc. The bot's
search results share the same wording via `status_helpers.humanize_date`.
There's no cook-count tracking — only the most recent display time.

The `url` column carries one of three URL shapes, all of which
participate in the `UNIQUE` index:

- `https://example.com/…` — a normal site URL. Canonicalised
  (lowercase host, dropped tracking params, trimmed trailing slash,
  fragment stripped) before insertion so equivalent links dedupe.
- `cookbook://<name>/<slug>` — a recipe from a paper cookbook. The
  OCR prompt asks the LLM to fill the `name` part from any
  visible branding in the photo and the `slug` from the title;
  e.g. `cookbook://nos-recettes-preferees/crepes-bretonnes`. The
  `<name>` part doubles as the displayed source name (`from
  Nos-recettes-preferees`).
- `jsonld:<12-hex-digits>` — a content-hash fallback for OCR'd
  photos that yielded no usable source name.

`source` mirrors the displayed source name in lowercase
(`fooby`, `nos-recettes-preferees`, …) and is what the repertoire page's
source-filter dropdown matches against. It's derived from the recipe's
URL/scheme on insert and stored as a regular column on `recipes`. URL
canonicalisation and FTS rebuild run idempotently, so a snapshot from
any prior version restores cleanly.

#### Schema migrations

`init_db` bootstraps a `schema_version` table (the first row is `(0,
…)` — the baseline schema above) and then applies, in numeric order,
any `.sql` file in `server/library/migrations/` whose numeric prefix
exceeds the current version. Migrations are forward-only; each file
runs in its own transaction and the version row is bumped on success.
To add a column or table, drop a new file named
`001_<name>.sql`, `002_<name>.sql`, … into that directory — no code
change needed, the next container start picks it up.

### LLM customisation

Prompts live as data files under `server/assets/`, not in Python:

- `server/assets/prompts/*.txt` — one file per prompt
  (URL fallback, photo OCR, translation, …). Edit the text, restart
  the container; no code change.

### Anniversary scheduler

An `asyncio` task in `server/scheduler.py` sleeps until the next local
midnight, then picks the most recently-displayed saved recipe whose
`last_displayed_at` (local time) lands on today's MM-DD in any past
year and pushes it to the panel. The anniversary tracks your actual
cooking cadence: a recipe shown on 2025-05-20 resurfaces on 2026-05-20,
regardless of when it was first saved. Re-displaying a recipe later in
the year moves its anniversary to the new date. DST-aware — fall-back
nights run ~25 h, spring-forward nights ~23 h, without drifting away
from local midnight.

Manual pushes during the day win until the next tick.

**Fallback when no anniversary exists:** the scheduler fetches
Fooby's French "Inspirations de la semaine" block from
[fooby.ch/fr.html](https://fooby.ch/fr.html) and picks one recipe URL
rotated by ISO weekday, so each slot reappears on the same weekday
every week. The picked recipe is rendered transiently (not added to
the repertoire); paste its URL into the web app or bot to keep it. If
the Fooby fetch or parse fails, the display is left unchanged.

### Backup to Telegram

If `BACKUP_CHAT_ID` is set, the midnight scheduler tick runs a
"dirty check": if the DB file's mtime is later than the last
successful upload's timestamp (persisted next to the DB), the
server takes an online SQLite snapshot via
`sqlite3.Connection.backup()` (safe under concurrent writes),
gzips it in memory, and posts the bytes as
`recipes_<utc-timestamp>.db.gz` to the configured chat. A day with
no mutations produces no message; a day with a hundred produces
one. The DB-mtime source of truth survives container restarts.

**Recommended setup:** a private Telegram channel "ePepper backups"
with the bot added as admin (`Post Messages` permission). Files sent
to normal Telegram chats persist indefinitely, so the channel doubles
as unlimited versioned history at no storage cost.

The web status page and the bot's `/status` both surface the
timestamp of the most recent successful upload.

**Restore from a snapshot:** use the `backup.py` CLI — it validates the
gzip + SQLite header before overwriting, removes the `recipes.db-wal` /
`recipes.db-shm` sidecars, and prints the exact stop/start commands for
your container:

```bash
python backup.py restore recipes_<timestamp>.db.gz
```

The same CLI exposes `snapshot` (write a fresh gzipped snapshot to disk
without uploading) and `status` (print the timestamp of the last
successful upload + DB-dirty state) — handy for one-off ops or before a
risky change.

If the server refuses to start and you suspect an env-var problem,
`python main.py --print-config` dumps the resolved configuration
(secrets masked) and exits without contacting Telegram, so you can
sanity-check what the container actually sees.

### Automatic updates

- **Security fixes** — every six hours,
  `.github/workflows/security-updates.yml` looks for a Dependabot PR that
  fixes a high or critical alert, only raises pins in
  `server/requirements*.txt`, and has green tests. It merges one such PR
  per run and deploys it. All other dependency PRs wait for a person.
- **Base image** — `deploy.yml` rebuilds the image from scratch every
  Monday, which picks up Debian, Python and transitive package patches.
- **Rollback** — if a deploy fails its healthcheck, the previous image is
  started again. Database migrations are not undone.
- **Notifications** — a failed deploy opens a GitHub issue, and so does a
  high or critical alert that stays open for more than three days.

GitHub disables scheduled workflows in a public repository after 60 days
without activity; re-enable them from the Actions tab.
`server/web/static/htmx.min.js` is bundled by hand and not covered.

### API endpoints

All endpoints require one of:

- `Authorization: Bearer <API_KEY>` header (the firmware uses this).
- `epepper_auth` session cookie set by the `/app/login` flow (the
  browser path — convenient for poking at `/version` / `/image` after
  signing in).

The previous `?key=<API_KEY>` query-param fallback was removed: uvicorn
records the full path+query in its access log, so any request that used
it leaked the key into container logs.

| Method | Path | Description |
|---|---|---|
| `GET` | `/version` | Current image hash, a `content_hash` (stable across page navigation — changes only on a new render), page info, and `next_wake_in_s` (seconds until the device's next aligned wake at `DEVICE_WAKE_HOUR_LOCAL`). ESP32 hits this on every refresh/timer wake; `content_hash` is the cache key for the device's on-flash page store. |
| `GET` | `/image` | Current page as a 1-bit BMP. Defaults to the active page. |
| `GET` | `/image?page=N` | Specific page as BMP. The device fetches each page explicitly to fill its on-flash cache; there is no server-side page cursor. |
| `POST` | `/display/clear` | Clear the panel to the idle frame. Used by the web status page's Clear button. |
| `POST` | `/device/status?battery_mv=…&rssi=…&temperature_c=…&humidity_pct=…&firmware_version=…` | ESP32 wake-cycle report. `temperature_c` / `humidity_pct` / `firmware_version` are optional. May trigger a low-battery alert. |
| `GET` | `/device/status` | Last-known wake-cycle report (JSON). |
| `GET` | `/firmware/version` | Returns the integer in `firmware/version.txt` (or `0` if no firmware published). ESP32 polls this on every daily wake and OTAs itself when the value exceeds the build's baked-in `FIRMWARE_VERSION`. |
| `GET` | `/firmware/download` | Streams `firmware/firmware.bin` as `application/octet-stream`. 404 if no firmware is published. |

## Telegram bot

The bot is the secondary control surface, optimised for "send a URL
from your phone while you're standing in a bookstore" style flows.
Everything it can do the web app can also do — the bot's only unique
strengths are *(a)* speaking from anywhere without a browser session
and *(b)* receiving the device-health alerts.

### Commands

| Command | What it does |
|---|---|
| `/search <query>` | Full-text search over title + ingredients + tags. Tap a number to push. |
| `/clear` | Clear the panel (renders a blank white frame). |
| `/status` | Sectioned device + repertoire snapshot — battery %, signal, env sensors, last-seen (with ⚠️ overdue if heartbeat is stale), saved-recipe count, last backup time. |
| `/start` | Brief welcome + how to send recipes. |
| `/help` | Full command reference. |

### Device health alerts

The ESP32 reports battery, RSSI, and SHT40 readings on every wake. A
one-shot **low-battery** alert goes to every `ALLOWED_USERS` recipient
(or to `BACKUP_CHAT_ID` if `ALLOWED_USERS` is empty, so it still lands
somewhere on a closed bot): it fires the first POST below 3 500 mV and
re-arms once the reading climbs back above, so a flat battery doesn't
ping on every wake. Driven reactively by the `/device/status` POST.

A **stale heartbeat** (no check-in for ≥ 25 h) isn't pushed as an alert
— a dead kitchen panel is something you notice by looking at it, so a
proactive watchdog isn't worth a background task here. It surfaces
inline instead: the web status page and the bot's `/status` append a
⚠️ overdue marker to the last-seen line. The battery icon likewise
flips from 🔋 to 🪫 inline when low.

## Firmware

### Hardware

XIAO ESP32-S3 mounted on a Seeed reTerminal E1001 carrier with a 7.5"
UC8179 e-paper panel. The firmware is intentionally minimal: wake,
talk to the server, sleep. Every pixel is rendered server-side, so
firmware updates are rarely needed — most changes happen in the
Python rendering pipeline.

### Prerequisites

- [PlatformIO CLI](https://docs.platformio.org/en/latest/core/installation/index.html) or the VS Code extension
- USB-C cable
- XIAO ESP32-S3 in a Seeed reTerminal E1001 (UC8179 7.5" e-ink)

### Configure

`esp32/include/config.h` is gitignored. Copy the template, then edit
WiFi credentials, the server URL, and the API key:

```bash
cp esp32/include/config.h.example esp32/include/config.h
# then edit:
#   WIFI_SSID / WIFI_PASSWORD
#   SERVER_URL (use https:// — the firmware doesn't enforce it but you should)
#   API_KEY     (must match server .env)
```

Wi-Fi credentials are **baked in at build time** — there is no
on-device provisioning flow (no captive portal, no Bluetooth setup).
Changing networks means editing `esp32/include/config.h` and
reflashing over USB-C. That's deliberate for a single-household device
on a single SSID; if you move house, plan on a flash.

### Flash + monitor

```bash
cd esp32
pio run -t upload
pio device monitor -b 115200
```

### Behavior

- Wakes on a button press or the daily timer (no schedule-driven
  polling).
- **Refresh / timer wake:** pings `/version`, compares `content_hash`;
  if it changed, downloads *every* page of the recipe into the on-flash
  cache (LittleFS) and redraws the active page. See
  [On-device page cache](#on-device-page-cache).
- **Page-turn wake (next/prev/first/last):** computes the target page
  locally and blits it straight from flash — no Wi-Fi, no server round
  trip. Falls back to a single network fetch only on a cache miss (e.g.
  the first turn after a battery pull, which wipes RTC state).
- The `/version` response carries `next_wake_in_s` — the firmware
  uses it to land its next timer wake at `DEVICE_WAKE_HOUR_LOCAL`
  local time (default `06:00`) instead of drifting 24 h from the
  last button press. Server is the source of truth for when, so
  there's no UTC↔local conversion on the device. Falls back to a
  flat 24 h on /version failure or out-of-range values.
- Posts a `/device/status` report on every refresh/timer wake — battery
  mV, RSSI, SHT40 temp + humidity (if present). Offline page turns skip
  the report; the next refresh/timer wake catches telemetry up.
- On failure (a Wi-Fi join failure *or* a non-2xx `/version` / `/image`
  response — bad API key, 5xx, …), the panel keeps its last content
  unchanged and the failure is logged over serial. Nothing is drawn over
  the existing frame, so what you see may be stale. A normal 200 with an
  unchanged `content_hash` also draws nothing — the panel just stays as-is.

### Panel driver

Panel driver selection is controlled by `-DBOARD_SCREEN_COMBO=520` in
`esp32/platformio.ini` — the Seeed_GFX preset for the E1001's UC8179
panel. The firmware uses Seeed_GFX's stock `EPaper` driver with
full-screen refreshes only; every pixel is rendered server-side, so the
device never does partial updates.

### On-device page cache

Page navigation runs entirely off a flash-resident cache so flipping
through a recipe never needs Wi-Fi — the costly part of a page turn used
to be the Wi-Fi association plus three HTTP round trips, and that's now
gone for the common case.

**How it works.** The server renders every page of a recipe up front and
exposes a `content_hash` on `/version` that's stable across page
navigation (md5 over *all* pages — it only changes on a new render). On a
refresh/timer wake, if `content_hash` differs from what's cached, the
firmware downloads every page (`GET /image?page=N`) and writes each to
LittleFS as `/p<N>.bmp`. The new `content_hash` is recorded *only* after
the full rebuild succeeds, so a partial/failed download never validates a
stale cache. Subsequent next/prev/first/last turns compute the target
page locally and blit the matching file.

**Storage.** A page is a 1-bit 800×480 BMP (~48 KB). A typical 2–4 page
recipe is ~100–200 KB; the `default_8MB.csv` partition reserves a ~1.5 MB
LittleFS region (label `spiffs`), so dozens of pages fit. **No SD card is
needed** — the reTerminal's SD slot stays unused. (An SD card would only
earn its place to cache the *entire* repertoire offline, a separate
feature with its own power/SPI-bus cost.)

**Partition note.** OTA only rewrites the app slot, never the partition
table, so a device that OTAs onto this build keeps whatever table it was
last USB-flashed with. `LittleFS.begin(true)` formats-on-fail against the
running table's `spiffs` partition either way, so the cache self-heals; a
USB reflash just guarantees the full 1.5 MB region.

**Known trade-offs.** A cached page carries a *stale* battery glyph until
the next refresh (the page indicator is fine — it's baked per page). And
because page turns no longer hit the server cursor, the web status
preview's "current page" tracks *its own* navigation, not the device's.
Both are deliberate: the win is Wi-Fi-free, lower-power page turns. The
device owns page navigation; the stateful server-side `/page/*` cursor
has been removed. The web status page keeps its own preview cursor
(`/app/display/page/*`), independent of the panel.

### OTA updates

The firmware self-flashes on every daily wake. `checkForOTAUpdate()`
in `esp32/src/main.cpp` polls `GET /firmware/version`; if the integer
the server returns is higher than the build's baked-in
`FIRMWARE_VERSION`, it streams `GET /firmware/download` into the
inactive OTA partition and reboots. Both endpoints are Bearer-authed
because the `.bin` contains the baked-in WiFi password + API key.

For when OTA can't reach the device (bad build, bricked partition),
`/app/flash` offers a no-toolchain recovery flash from desktop
Chrome/Edge (ESP Web Tools over Web Serial, HTTPS required), linked
from the Status page's Device card. It consumes the CI-produced
`epepper-merged.bin` + `manifest.json`.

- **`./firmware/` directory layout.** Four files, all produced by CI
  and served by the server:
  - `version.txt` — single line, the integer version number.
  - `firmware.bin` — the compiled app image (used by OTA).
  - `epepper-merged.bin` — the full flashable image, and
  - `manifest.json` — the ESP Web Tools manifest. The last two back
    the `/app/flash` browser-USB recovery page (see Firmware above).
- **`FIRMWARE_VERSION` build flag.** Baked in at compile time via
  `-DFIRMWARE_VERSION=<n>`. CI sets `<n>` to `${{ github.run_number }}`;
  local `pio run` builds default to `0` so they don't trigger OTAs on
  devices running a CI build.
- **Bind mount.** `docker-compose.yml` mounts `./firmware:/app/firmware:ro`
  — pre-create the directory (see the install snippet above) so docker
  doesn't auto-create it as root.
- **Publishing.** `.github/workflows/firmware.yml` rsyncs all four files
  (`firmware.bin`, a freshly-written `version.txt`, `epepper-merged.bin`,
  and `manifest.json`) to the VPS on every merge to main, using
  `--delay-updates` so a partial transfer never briefly advertises the
  new version before the binary is fully in place.

### Pin mapping (reTerminal E1001)

From the [official schematic](https://files.seeedstudio.com/wiki/reterminal_e10xx/res/202004307_reTerminal_E1001_V1_2_SCH_251120.pdf) (CC BY-SA 4.0):

| Function | GPIO | Notes |
|---|---|---|
| **Buttons** | | Active-low, 10K pull-up, 100nF debounce |
| KEY0 — Refresh | 3 | Right (green) — short: refresh, long: force full redraw |
| KEY1 — Next page | 4 | Middle — next page |
| KEY2 — Prev page | 5 | Left — previous page |
| **Display (SPI)** | | UC8179 via 50P FPC |
| EPD CLK | 7 | |
| EPD MOSI | 9 | |
| EPD CS | 10 | |
| EPD DC | 11 | |
| EPD RST | 12 | |
| EPD BUSY | 13 | |
| **Peripherals** | | |
| Status LED | 6 | Active-low (green) |
| Battery ADC | 1 | Enable via GPIO21 |
| Battery enable | 21 | High to read ADC |
| **I²C (bus 0)** | | SHT40 |
| SDA | 19 | |
| SCL | 20 | |
| SHT40 ambient | 0x44 | Temp + humidity, read on every wake |

## License

MIT
