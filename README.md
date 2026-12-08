# xsukax RSS to Mastodon

> **Multi-Instance Edition (`ohiofi` Fork)** — Automatically cross-post RSS/Atom feeds to one or more Mastodon accounts, with per-feed Mastofeed-style message templates, PascalCase category hashtags, automatic image attachments, per-account/per-feed round-robin post limits, and a live scheduler countdown. All packaged in a **single Python file**.

[![License: GPL v3](https://img.shields.io/badge/License-GPLv3-blue.svg)](https://www.gnu.org/licenses/gpl-3.0)
[![Python 3.8+](https://img.shields.io/badge/python-3.8%2B-blue)](https://www.python.org/)
[![Version](https://img.shields.io/badge/version-2.1.261207--ohiofi-green)]()

---

## Table of Contents

1. [Project Overview](#project-overview)
2. [Security & Privacy Benefits](#security--privacy-benefits)
3. [Features & Advantages](#features--advantages)
4. [Installation Instructions](#installation-instructions)
5. [Configuration Reference](#configuration-reference)
6. [Usage Guide](#usage-guide)
7. [Architecture & Data Flow](#architecture--data-flow)
8. [php.ini Configuration Notes](#phpini-configuration-notes)
9. [License](#license)

---

## Project Overview

**xsukax RSS to Mastodon** is a self-hosted, single-file Python web application that bridges the gap between traditional RSS/Atom content feeds and the Mastodon federated social network. It continuously monitors your configured RSS sources on a user-defined schedule and automatically publishes new items as public Mastodon statuses — complete with the article title, link, and customisable hashtags.

The application is built on [Flask](https://flask.palletsprojects.com/) for the web interface, [APScheduler](https://apscheduler.readthedocs.io/) for background feed polling, [feedparser](https://feedparser.readthedocs.io/) for robust RSS/Atom parsing, and [SQLite](https://www.sqlite.org/) as a zero-configuration local database. The entire runtime is contained in a single file — `xrss2mas.py` — with no framework scaffolding, no Docker dependency, and no external database server required.

Key capabilities at a glance:

- Connect **multiple Mastodon accounts** across different instances from a single dashboard.
- Map any number of RSS/Atom feeds to one or more accounts simultaneously.
- Customize **per-feed message templates** using `(TITLE)`, `(LINK)`, `(SUMMARY)`, `(FEEDTAGS)`, `(HASHTAGS)`, and `(IMAGE)` variables.
- Cap throughput per feed and per account (`Max/run`) with **round-robin rotation** across linked feeds.
- Monitor scheduler activity through a **live countdown timer** and detailed run log.
- Trigger feed processing **manually** at any time alongside the automatic schedule.
- Configure **global feed defaults** and a **max post age cutoff** (`/settings`) so newly added feeds pre-fill cleanly and stale backlog items are skipped.

---

## Security & Privacy Benefits

Self-hosting is the foundation of this project's security model. Your credentials, feed history, and posting data never leave your own server.

### OAuth 2.0 Authorization Flow

The application integrates with Mastodon exclusively via the **standard OAuth 2.0 authorization code flow**. It registers a dedicated application entry on each Mastodon instance, requests only the minimal scopes required (`write:statuses`, `write:media`, and `read:accounts`), and stores the resulting access token locally. Your Mastodon password is never entered into or stored by this application.

### First-Run `.env` Admin Setup & Authentication-Gated Panel

On first launch, if `ADMIN_PASSWORD` is unset, `/login` presents a first-time setup form that writes `ADMIN_USERNAME` and `ADMIN_PASSWORD` locally to `.env` with `0600` file permissions rather than storing plaintext credentials in `xrss2mas.py`. All administrative routes are protected by the `@admin_required` decorator, and session state is checked on every request.

### Minimal Mastodon API Surface

The application requests only three OAuth scopes:

| Scope | Purpose |
|-------|---------|
| `write:statuses` | Post new statuses on your behalf |
| `write:media` | Upload extracted feed images when `(IMAGE)` is used in a template |
| `read:accounts` | Verify account credentials after OAuth |

No access to followers, messages, blocks, or any other account data is requested or stored.

### Local-Only Data Storage

All data — feed URLs, posted item history, account tokens, run logs, and settings — is stored in a local SQLite file (`rss_mastodon.db`). Nothing is transmitted to third-party analytics, telemetry, or cloud services. The database uses **WAL (Write-Ahead Logging)** mode and enforces **foreign key constraints** for referential integrity.

### OAuth State Nonce

During the OAuth authorization flow, a `secrets.token_hex(20)` nonce is generated and stored temporarily in the database. This state parameter is validated on the callback to prevent open-redirect and CSRF attacks on the OAuth flow itself. The nonce is deleted immediately after successful token exchange.

### HTML Sanitization of Feed Content

All RSS feed content is passed through `html.unescape()` and an HTML-tag-stripping regex before being included in any Mastodon status. This prevents injected markup in feed entries from propagating to posted content.

---

## Features & Advantages

- **Single-file deployment** — the entire application is `xrss2mas.py`. No build step, no asset pipeline, no template directory.
- **Multi-instance, multi-account** — connect accounts on Mastodon.social, Fosstodon, your private instance, or all three simultaneously.
- **Flexible feed-to-account mapping** — one feed can publish to many accounts; one account can receive from many feeds. Many-to-many, fully configurable.
- **Per-feed Mastofeed-style templates & hashtags** — customize each feed's post layout with `(TITLE)`, `(LINK)`, `(SUMMARY)` (auto-trimmed to keep posts ≤ 500 characters), `(FEEDTAGS)` (PascalCase `<category>` tags, capped per feed via `Max Feed Tags`), `(HASHTAGS)` (manual tags, deduplicated case-insensitively with `(FEEDTAGS)`), and `(IMAGE)`.
- **Global defaults & max post age cutoff** — configure default hashtags, post limit, max feed tags, message format, and a global `Max Post Age (Days)` cutoff (`7` days by default, `0` for unlimited) on the `/settings` page to prevent flooding timelines with old backlog entries.
- **Automatic media extraction & upload** — extracts images from `<itunes:image>`, `<image>`, `<media:content>`, `<media:thumbnail>`, image enclosures, or the first HTML `<img>` tag and attaches them via `POST /api/v2/media`.
- **WAF-compatible feed fetching** — fetches feeds with standard browser headers and a 15-second timeout, automatically using `curl_cffi` Chrome TLS/HTTP/2 impersonation when installed (with automatic fallback to `requests`) to bypass Akamai/CloudFront bot checks and tarpits.
- **Deduplication** — the `posted_items` table records every `(feed_id, account_id, item_guid)` triplet. Items are never re-posted, even across manual and scheduled runs.
- **Oldest-first posting with round-robin rotation** — within a single run, unseen items are queued oldest-first up to each feed's `post_limit`, then interleaved across linked feeds in round-robin rotation up to each account's `Max/run` cap.
- **Live scheduler countdown** — the dashboard displays a real-time progress bar and countdown to the next scheduled run, updated via client-side JavaScript without polling the server.
- **Run log** — every automatic and manual run records the number of posts, skips, errors, duration in milliseconds, and a per-item summary, viewable from the web UI.
- **Automatic schema migration** — on startup, missing columns are added to existing databases transparently, enabling in-place upgrades from earlier versions.
- **Zero external dependencies beyond pip** — Flask, APScheduler, feedparser, Requests, and python-dotenv are the only required third-party packages (plus optional `curl_cffi` for TLS-fingerprinted feeds).


---

## Installation Instructions

### Prerequisites

- Python **3.8** or later
- `pip` (Python package installer)
- Network access to your Mastodon instance(s) and RSS feed sources

### Step 1 — Clone the Repository

```bash
git clone https://github.com/xsukax/xsukax-RSS-to-Mastodon.git
cd xsukax-RSS-to-Mastodon
```

### Step 2 — Install Dependencies

```bash
pip install flask apscheduler feedparser requests python-dotenv
```

For isolated environments (recommended for production):

```bash
python -m venv venv
source venv/bin/activate          # Windows: venv\Scripts\activate
pip install flask apscheduler feedparser requests python-dotenv
```

### Step 3 — (Optional) Edit Configuration

Open `xrss2mas.py` and adjust the constants at the top of the file before the first run:

```python
MASTODON_APP_NAME    = "xsukaxRSStoMastodon"
RSS_INTERVAL_MINS    = 30        # Feed check interval in minutes
WEB_HOST             = "127.0.0.1"
WEB_PORT             = 5067
BASE_DIR             = os.path.dirname(os.path.abspath(__file__))
DB_PATH              = os.path.join(BASE_DIR, "rss_mastodon.db")
ENV_FILE             = os.path.join(BASE_DIR, ".env")
DEFAULT_POST_LIMIT   = 5         # Max new posts per feed/account pair per run
DEFAULT_MAX_FEEDTAGS = 2         # Max category hashtags generated per post (0 = none)
DEFAULT_MAX_AGE_DAYS = 7         # Ignore items older than N days (0 = no limit)
API_DELAY            = 0.7       # Seconds between Mastodon API calls
DEFAULT_MSG_FORMAT   = "(TITLE)\n\n(LINK)\n\n(FEEDTAGS) (HASHTAGS)\n\n(SUMMARY)"
```

### Step 4 — Run the Application

```bash
python xrss2mas.py
```

The application will log startup information to stdout and begin listening:

```
2026-12-06 12:00:00 [INFO] Starting xsukax RSS to Mastodon v2.1.261207-ohiofi  →  http://127.0.0.1:5067
```

Open your browser and navigate to `http://127.0.0.1:5067`

### Step 5 — Run as a System Service (Optional, Linux/systemd)

Create `/etc/systemd/system/xrss2mas.service`:

```ini
[Unit]
Description=xsukax RSS to Mastodon
After=network.target

[Service]
Type=simple
User=www-data
WorkingDirectory=/opt/xsukax-RSS-to-Mastodon
ExecStart=/opt/xsukax-RSS-to-Mastodon/venv/bin/python xrss2mas.py
Restart=on-failure
RestartSec=5

[Install]
WantedBy=multi-user.target
```

```bash
sudo systemctl daemon-reload
sudo systemctl enable --now xrss2mas
sudo journalctl -u xrss2mas -f
```

---

## Configuration Reference

Admin credentials (`ADMIN_USERNAME` and `ADMIN_PASSWORD`) are configured on first launch and stored in `.env`. All other runtime constants are defined at the top of `xrss2mas.py` (restart to apply changes):

| Constant | Default | Description |
|----------|---------|-------------|
| `MASTODON_APP_NAME` | `"xsukaxRSStoMastodon"` | OAuth application name shown on your Mastodon instance |
| `RSS_INTERVAL_MINS` | `30` | Minutes between automatic feed checks |
| `WEB_HOST` | `"127.0.0.1"` | Host to bind the Flask server |
| `WEB_PORT` | `5067` | TCP port for the web interface |
| `DB_PATH` | `<BASE_DIR>/rss_mastodon.db` | Path to the SQLite database file |
| `ENV_FILE` | `<BASE_DIR>/.env` | Path to the `.env` file storing admin credentials |
| `DEFAULT_POST_LIMIT` | `5` | Default maximum new posts per feed/account per run (overridable in `/settings`) |
| `DEFAULT_MAX_FEEDTAGS` | `2` | Default maximum `<category>` hashtags generated for `(FEEDTAGS)` (`0` = none; overridable in `/settings` and per feed) |
| `DEFAULT_MAX_AGE_DAYS` | `7` | Ignore feed items older than this many days (`0` = no age limit; configurable in `/settings`) |
| `API_DELAY` | `0.7` | Delay in seconds between consecutive Mastodon API calls |
| `DEFAULT_MSG_FORMAT` | `"(TITLE)\n\n(LINK)\n\n(FEEDTAGS) (HASHTAGS)\n\n(SUMMARY)"` | Default status template used when a feed's message format is left blank |

---

## Usage Guide

### Workflow Overview

```mermaid
flowchart TD
    A([Start xrss2mas.py]) --> B[Initialize SQLite Schema & Migrations]
    B --> C[Start APScheduler Background Thread]
    C --> D[Flask Web Server Listening on :5067]

    D --> E{User Action}
    E -->|First Run / Login| F[Save .env & Establish Admin Session]

    F --> G[Connect Mastodon Account]
    G --> G1[Enter Instance URL & Set Max/run]
    G1 --> G2[OAuth Redirect to Mastodon]
    G2 --> G3[User Authorizes App]
    G3 --> G4[Callback: Token Stored in DB]

    F --> H[Add RSS Feed]
    H --> H1[Enter Feed URL & Name]
    H1 --> H2[Set Hashtags, Post Limit & Message Format]
    H2 --> H3[Link to Account/s]
    H3 --> H4[Feed Active & Stored in DB]

    H4 --> I{Scheduler Trigger}
    I -->|Automatic — every N minutes| J
    I -->|Manual Run Now| J

    J[Fetch Active Feeds Once via requests] --> K[Parse Items with feedparser]
    K --> L{New Items?}
    L -->|No| M[Update last_fetched_at, skip]
    L -->|Yes| N[Filter Age Cutoff & Already-Posted GUIDs per Account]
    N --> O[Cap per Feed & Interleave Round-Robin up to Account Max/run]
    O --> P[Format Toot & Upload Image if Enabled]
    P --> Q[POST to Mastodon API]
    Q --> R[Store GUID in posted_items]
    R --> S[Write Run Log Entry]
    S --> I
```


### Step-by-Step Workflow

#### 1. First-Run Setup & Log In

Navigate to `http://127.0.0.1:5067`. On first launch, enter your desired admin username and password to save them to `.env` (`chmod 600`). On subsequent visits, sign in with those credentials.

#### 2. Connect a Mastodon Account

Go to **Accounts → Connect New Account**. Enter your Mastodon instance domain or URL (e.g., `mastodon.social`). You will be redirected to your Mastodon instance to authorize `write:statuses`, `write:media`, and `read:accounts`. After approval, you are returned to the Accounts page where you can also configure each account's **Max/run** post cap.

#### 3. Configure Global Settings (Optional)

Go to **Settings** to customize the defaults used to pre-fill new feeds (**Default Post Limit**, **Default Max Feed Tags**, **Default Hashtags**, and **Default Message Format**) as well as **Max Post Age (Days)** (`0` disables the age filter).

#### 4. Add RSS Feeds

Go to **Feeds → Add Feed**. Provide:

- **Feed URL** — the RSS or Atom URL (e.g., `https://example.com/feed.xml`)
- **Display Name** — a label shown in the dashboard and run logs (e.g., `"Tech News"`)
- **Hashtags** — comma-separated tags without the `#` symbol (inserted via `(HASHTAGS)`, pre-filled from Settings)
- **Post Limit (per run)** — maximum unseen items queued from this feed per run
- **Max Feed Tags** — maximum `<category>` hashtags included via `(FEEDTAGS)` (`0` disables feed tags)
- **Message Format** — custom Mastofeed-style template using `(TITLE)`, `(LINK)`, `(SUMMARY)`, `(FEEDTAGS)`, `(HASHTAGS)`, and `(IMAGE)`
- **Post to Accounts** — select one or more connected Mastodon accounts to receive this feed's posts

Feeds can be edited, paused/resumed, or deleted at any time from the **Feed List**.

#### 5. Monitor the Scheduler

The **Dashboard** displays:

- A live countdown progress bar to the next scheduled run
- Summary statistics: active/total feeds, items posted, linked accounts, and scheduler runs
- The most recent run log summary

To trigger an immediate run without waiting for the interval, click **Run Now**.

#### 6. Review the Run Log

Navigate to **Run Log** to see a detailed history of every run, including trigger type (`auto` or `manual`), posts published, errors encountered, duration in milliseconds, and a per-item summary.

### Mastodon Status Format

By default (`DEFAULT_MSG_FORMAT`), each published status follows this structure:

```text
(TITLE)

(LINK)

(FEEDTAGS) (HASHTAGS)

(SUMMARY)
```

Supported template variables:

- `(TITLE)` — the item's `<title>` tag.
- `(LINK)` — the item's permalink (`<link>` or `<guid>`).
- `(SUMMARY)` — plain-text excerpt from `<description>` or `<content:encoded>`, automatically shortened so the final status stays under 500 characters.
- `(FEEDTAGS)` — RSS `<category>` tags converted to comma-separated PascalCase hashtags (ignoring pure numeric strings and skipping tags already present in `(HASHTAGS)`).
- `(HASHTAGS)` — comma-separated custom hashtags configured on the feed.
- `(IMAGE)` — uploads and attaches the item's image (`<image>`, `<itunes:image>`, `<media:content>`, `<media:thumbnail>`, image enclosure, or first `<img>` in HTML description) without inserting text into the post body.

### Character Limit

The formatter ensures the final status is always ≤ 500 characters, trimming `(SUMMARY)` first at clean word boundaries to fit the remaining character budget (and falling back to clean truncation of the full post if a template without `(SUMMARY)` still exceeds 500 characters).

## Architecture & Data Flow

### OAuth Flow Detail

```mermaid
sequenceDiagram
    participant U as Admin Browser
    participant A as xrss2mas.py
    participant M as Mastodon Instance

    U->>A: POST /accounts/connect (instance URL)
    A->>M: POST /api/v1/apps (register application)
    M-->>A: client_id, client_secret
    A->>A: Generate state nonce, store in DB
    A-->>U: Redirect to Mastodon OAuth authorize URL

    U->>M: User logs in & authorizes
    M-->>U: Redirect to /oauth/callback?code=...&state=...

    U->>A: GET /oauth/callback
    A->>A: Validate state nonce from DB
    A->>M: POST /oauth/token (exchange code)
    M-->>A: access_token
    A->>M: GET /api/v1/accounts/verify_credentials
    M-->>A: account_name, profile_url
    A->>A: Store token in mastodon_accounts table
    A->>A: Delete state nonce from DB
    A-->>U: Redirect to Accounts page (success)
```

---

## php.ini Configuration Notes

If you are deploying `xrss2mas.py` behind a PHP-based web server environment or reverse proxy stack that includes PHP processing (e.g., a shared hosting panel or an Nginx + PHP-FPM setup used for other services on the same host), the following `php.ini` settings are relevant to ensure the Python application operates reliably alongside it.

These settings do **not** apply to the Python application itself; they govern the PHP layer on the same server.

**`/etc/php/8.x/fpm/php.ini` (or your active PHP configuration file):**

```ini
; Ensure long-running requests through the reverse proxy do not
; time out while the Python scheduler is executing feed runs.
max_execution_time = 120
max_input_time = 120
default_socket_timeout = 90

; If you use PHP upload forms on the same host, set sensible limits
; to prevent interference with other running services.
upload_max_filesize = 16M
post_max_size = 20M

; Disable unnecessary PHP output buffering that may interfere with
; proxied responses to the Flask app.
output_buffering = Off

; Recommended: disable URL-based PHP inclusion that could expose
; the SQLite database file if the web root is misconfigured.
allow_url_include = Off
allow_url_fopen = Off
expose_php = Off
```

**Nginx reverse proxy snippet** (to forward traffic to the Flask server on port 5067):

```nginx
server {
    listen 80;
    server_name yourdomain.example.com;

    location / {
        proxy_pass         http://127.0.0.1:5067;
        proxy_set_header   Host              $host;
        proxy_set_header   X-Real-IP         $remote_addr;
        proxy_set_header   X-Forwarded-For   $proxy_add_x_forwarded_for;
        proxy_set_header   X-Forwarded-Proto $scheme;
        proxy_read_timeout 120s;
        proxy_send_timeout 120s;
    }
}
```

> **Security note:** Never expose the SQLite database file (`rss_mastodon.db`) through a web-accessible directory. Ensure your web server configuration explicitly denies access to `.db` files.

---

## License

This project is licensed under the **GNU General Public License v3.0** — see the [LICENSE](https://www.gnu.org/licenses/gpl-3.0.html) file for full terms.

---

*Maintained by [@xsukax](https://github.com/xsukax) — contributions and issues welcome via the [GitHub repository](https://github.com/xsukax/xsukax-RSS-to-Mastodon).*
