#!/usr/bin/env python3
"""
xsukax RSS to Mastodon — Multi-Instance Edition
=================================================
Single-file cross-platform Python web app.
Supports multiple Mastodon accounts, per-feed Mastofeed-style message formats,
PascalCase category hashtags, image uploads, per-account/per-feed round-robin
post limits, and a live scheduler timer.

Install:  pip install flask apscheduler feedparser requests python-dotenv
Run:      python xrss2mas.py
Access:   http://127.0.0.1:5067

@author   xsukax
@forked   ohiofi (2026-12-06) — Added .env first-run credential setup, per-feed Mastofeed-style
          message templates, separate (FEEDTAGS)/(HASHTAGS) with deduplication, media uploads
          (write:media), per-account/per-feed round-robin post limits, and browser User-Agent
          headers for WAF compatibility.
@version  2.1.261207-ohiofi
@license  GPL-3.0 (https://www.gnu.org/licenses/gpl-3.0.html)
"""

from datetime import datetime
from functools import wraps
import html as _html
import importlib.util as _ilu
import json
import calendar
import logging
import os
import re
import secrets
import sqlite3
import sys
import threading
import time
from urllib.parse import urlencode, urlparse

# ══════════════════════════════════════════════════════════════════════════════
#  CONFIGURATION  ─  Edit and restart to apply
# ══════════════════════════════════════════════════════════════════════════════
MASTODON_APP_NAME    = "xsukaxRSStoMastodon"
RSS_INTERVAL_MINS    = 30        # Feed check interval in minutes
WEB_HOST             = "127.0.0.1"
WEB_PORT             = 5067
BASE_DIR             = os.path.dirname(os.path.abspath(__file__))
DB_PATH              = os.path.join(BASE_DIR, "rss_mastodon.db")
ENV_FILE             = os.path.join(BASE_DIR, ".env")
DEFAULT_POST_LIMIT   = 5         # Max new posts per feed/account pair per run
DEFAULT_MAX_FEEDTAGS = 2
DEFAULT_MAX_AGE_DAYS = 7         # Ignore items older than N days (0 = no limit)
API_DELAY            = 0.7       # Seconds between Mastodon API calls
DEFAULT_MSG_FORMAT   = "(TITLE)\n\n(LINK)\n\n(FEEDTAGS) (HASHTAGS)\n\n(SUMMARY)"
# ══════════════════════════════════════════════════════════════════════════════

# ─── Dependency guard ─────────────────────────────────────────────────────────
_missing = [p for p in ("requests","feedparser","flask","apscheduler","dotenv") if not _ilu.find_spec(p)]
if _missing:
    sys.exit("Missing: pip install " + " ".join(_missing))

from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.interval import IntervalTrigger
from dotenv import load_dotenv
import feedparser
from flask import (Flask, g, jsonify, redirect, render_template_string,
                   request, session, url_for)
import requests

try:
    from curl_cffi import requests as _http
    _USE_CFFI = True
except ImportError:
    _http = requests
    _USE_CFFI = False

# ENV_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env")
load_dotenv(ENV_FILE)

ADMIN_USERNAME = os.getenv("ADMIN_USERNAME", "")
ADMIN_PASSWORD = os.getenv("ADMIN_PASSWORD", "")

def save_admin_env(username: str, password: str) -> None:
    global ADMIN_USERNAME, ADMIN_PASSWORD
    lines = []
    if os.path.exists(ENV_FILE):
        with open(ENV_FILE, "r", encoding="utf-8") as f:
            lines = [
                ln for ln in f.read().splitlines()
                if not ln.startswith(("ADMIN_USERNAME=", "ADMIN_PASSWORD="))
            ]
    # Escape backslashes/quotes for safe .env parsing
    safe_user = username.replace("\\", "\\\\").replace('"', '\\"')
    safe_pass = password.replace("\\", "\\\\").replace('"', '\\"')
    lines.append(f'ADMIN_USERNAME="{safe_user}"')
    lines.append(f'ADMIN_PASSWORD="{safe_pass}"')

    with open(ENV_FILE, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    os.chmod(ENV_FILE, 0o600)

    ADMIN_USERNAME = username
    ADMIN_PASSWORD = password


APP_NAME    = "xsukax RSS to Mastodon"
APP_VERSION = "2.1.261207-ohiofi"

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
    handlers=[logging.StreamHandler(sys.stdout)]
)
logger = logging.getLogger("rss_mastodon")
logging.getLogger("apscheduler").setLevel(logging.WARNING)

app = Flask(__name__)


# ══════════════════════════════════════════════════════════════════════════════
#  DATABASE
# ══════════════════════════════════════════════════════════════════════════════

_SCHEMA = """
CREATE TABLE IF NOT EXISTS mastodon_accounts (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    instance_url  TEXT NOT NULL DEFAULT '',
    client_id     TEXT NOT NULL DEFAULT '',
    client_secret TEXT NOT NULL DEFAULT '',
    access_token  TEXT NOT NULL DEFAULT '',
    account_name  TEXT NOT NULL DEFAULT '',
    account_url   TEXT NOT NULL DEFAULT '',
    post_limit    INTEGER NOT NULL DEFAULT 5,
    created_at    TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE TABLE IF NOT EXISTS feeds (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    url             TEXT UNIQUE NOT NULL,
    name            TEXT NOT NULL DEFAULT '',
    hashtags        TEXT NOT NULL DEFAULT '',
    message_format  TEXT NOT NULL DEFAULT '',
    post_limit      INTEGER NOT NULL DEFAULT 5,
    max_feedtags    INTEGER NOT NULL DEFAULT 2,
    active          INTEGER NOT NULL DEFAULT 1,
    last_fetched_at TEXT,
    last_status     TEXT NOT NULL DEFAULT 'pending',
    created_at      TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE TABLE IF NOT EXISTS feed_accounts (
    feed_id    INTEGER NOT NULL,
    account_id INTEGER NOT NULL,
    PRIMARY KEY (feed_id, account_id),
    FOREIGN KEY (feed_id)    REFERENCES feeds(id)             ON DELETE CASCADE,
    FOREIGN KEY (account_id) REFERENCES mastodon_accounts(id) ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS posted_items (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    feed_id    INTEGER NOT NULL,
    account_id INTEGER NOT NULL,
    item_guid  TEXT    NOT NULL,
    posted_at  TEXT    NOT NULL DEFAULT (datetime('now')),
    UNIQUE(feed_id, account_id, item_guid),
    FOREIGN KEY (feed_id)    REFERENCES feeds(id)             ON DELETE CASCADE,
    FOREIGN KEY (account_id) REFERENCES mastodon_accounts(id) ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS settings (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS run_log (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    triggered   TEXT    NOT NULL DEFAULT 'auto',
    posted      INTEGER NOT NULL DEFAULT 0,
    skipped     INTEGER NOT NULL DEFAULT 0,
    errors      INTEGER NOT NULL DEFAULT 0,
    duration_ms INTEGER NOT NULL DEFAULT 0,
    summary     TEXT    NOT NULL DEFAULT '',
    ran_at      TEXT    NOT NULL DEFAULT (datetime('now'))
);
"""

# Columns to add if upgrading from an older schema
_MIGRATIONS = [
    ("feeds", "hashtags", "TEXT NOT NULL DEFAULT ''"),
    ("feeds", "message_format", "TEXT NOT NULL DEFAULT ''"),
    ("feeds", "post_limit", f"INTEGER NOT NULL DEFAULT {DEFAULT_POST_LIMIT}"),
    ("feeds", "max_feedtags", f"INTEGER NOT NULL DEFAULT {DEFAULT_MAX_FEEDTAGS}"),
    ("mastodon_accounts", "post_limit", f"INTEGER NOT NULL DEFAULT {DEFAULT_POST_LIMIT}"),
]

BROWSER_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
    "Accept": "application/rss+xml, application/xml, text/xml;q=0.9, */*;q=0.8",
}

def open_db() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def get_db() -> sqlite3.Connection:
    if "db" not in g:
        g.db = open_db()
    return g.db

@app.before_request
def _require_initial_setup():
    if not ADMIN_PASSWORD and request.endpoint not in ("login", "static"):
        return redirect(url_for("login"))

@app.teardown_appcontext
def _close_db(_):
    db = g.pop("db", None)
    if db:
        db.close()


def init_schema() -> None:
    conn = open_db()
    try:
        conn.executescript(_SCHEMA)
        for table, col, defn in _MIGRATIONS:
            try:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} {defn}")
                conn.commit()
            except Exception:
                pass
        # Seed default preferences if not yet present
        defaults = {
            "default_post_limit":   str(DEFAULT_POST_LIMIT),
            "default_max_feedtags": str(DEFAULT_MAX_FEEDTAGS),
            "default_max_age_days": str(DEFAULT_MAX_AGE_DAYS),
            "default_msg_format":   DEFAULT_MSG_FORMAT,
            "default_hashtags":     "",
        }
        for k, v in defaults.items():
            conn.execute("INSERT OR IGNORE INTO settings (key, value) VALUES (?, ?)", (k, v))
        conn.commit()
        # Migrate legacy mastodon_config → mastodon_accounts (one-time)
        try:
            old = conn.execute("SELECT * FROM mastodon_config WHERE id=1").fetchone()
            if old and old["access_token"]:
                if conn.execute("SELECT COUNT(*) FROM mastodon_accounts").fetchone()[0] == 0:
                    conn.execute(
                        "INSERT INTO mastodon_accounts "
                        "(instance_url,client_id,client_secret,access_token,account_name,account_url) "
                        "VALUES(?,?,?,?,?,?)",
                        (old["instance_url"], old["client_id"], old["client_secret"],
                         old["access_token"], old["account_name"], old.get("account_url",""))
                    )
                    conn.commit()
        except Exception:
            pass
    finally:
        conn.close()


# ─── Settings helpers (thread-safe, own connection) ───────────────────────────

def cfg_get(key: str, default: str = "") -> str:
    conn = open_db()
    try:
        row = conn.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
        return row["value"] if row else default
    finally:
        conn.close()


def cfg_set(key: str, value: str) -> None:
    conn = open_db()
    try:
        conn.execute("INSERT OR REPLACE INTO settings (key,value) VALUES(?,?)", (key, value))
        conn.commit()
    finally:
        conn.close()


def get_or_create_secret() -> str:
    k = cfg_get("flask_secret_key")
    if not k:
        k = secrets.token_hex(32)
        cfg_set("flask_secret_key", k)
    return k

def get_pref(conn, key: str, fallback: str) -> str:
    row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
    return row["value"] if row and row["value"] is not None else fallback

def set_pref(conn, key: str, value: str) -> None:
    conn.execute(
        "INSERT INTO settings (key, value) VALUES (?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (key, str(value)),
    )

# ── Mastodon account helpers ───────────────────────────────────────────────────

def accounts_all() -> list:
    conn = open_db()
    try:
        return [dict(r) for r in
                conn.execute("SELECT * FROM mastodon_accounts ORDER BY id").fetchall()]
    finally:
        conn.close()


def account_by_id(aid: int) -> dict:
    conn = open_db()
    try:
        row = conn.execute("SELECT * FROM mastodon_accounts WHERE id=?", (aid,)).fetchone()
        return dict(row) if row else {}
    finally:
        conn.close()


def any_account_connected() -> bool:
    conn = open_db()
    try:
        return conn.execute(
            "SELECT COUNT(*) FROM mastodon_accounts WHERE access_token!=''"
        ).fetchone()[0] > 0
    finally:
        conn.close()


def account_display(a: dict) -> str:
    host = urlparse(a.get("instance_url","")).hostname or a.get("instance_url","")
    return f"{a.get('account_name','?')} @ {host}"


# ══════════════════════════════════════════════════════════════════════════════
#  RSS PARSING
# ══════════════════════════════════════════════════════════════════════════════

def _extract_image_url(e, raw_html: str) -> str:
    # 1. <itunes:image> or <image>
    img_field = getattr(e, "image", None)
    if isinstance(img_field, dict) and img_field.get("href"):
        return img_field["href"].strip()
    if isinstance(img_field, str) and img_field.strip():
        return img_field.strip()
    # 2. <media:content> / <media:thumbnail>
    for media in getattr(e, "media_content", []) or []:
        if media.get("url"):
            return media["url"].strip()
    for thumb in getattr(e, "media_thumbnail", []) or []:
        if thumb.get("url"):
            return thumb["url"].strip()
    # 3. Image enclosures
    for enc in getattr(e, "enclosures", []) or []:
        if enc.get("type", "").startswith("image/") and (enc.get("href") or enc.get("url")):
            return (enc.get("href") or enc.get("url")).strip()
    # 4. First <img> tag in HTML description/content
    if raw_html:
        m = re.search(r'<img[^>]+src=["\']([^"\']+)["\']', raw_html, re.IGNORECASE)
        if m:
            return _html.unescape(m.group(1)).strip()
    return ""

def _extract_categories(e) -> list:
    cats = []
    for tag in getattr(e, "tags", []) or []:
        term = (tag.get("term") or tag.get("label") or "").strip()
        if term:
            cats.append(term)
    return cats

def parse_feed(url: str) -> list:
    try:
        if _USE_CFFI:
            resp = _http.get(url, impersonate="chrome", timeout=15)
        else:
            resp = _http.get(url, headers=BROWSER_HEADERS, timeout=15)
        resp.raise_for_status()
        parsed = feedparser.parse(resp.content)
        items  = []
        for e in parsed.entries:
            link  = getattr(e, "link", "").strip()
            guid  = (getattr(e, "id", None) or link or "").strip()
            if not link and guid.startswith(("http://", "https://")):
                link = guid
            title = _html.unescape(getattr(e, "title", "Untitled").strip())

            raw_desc = ""
            if hasattr(e, "summary"):
                raw_desc = e.summary
            elif getattr(e, "content", None):
                raw_desc = e.content[0].get("value", "")

            image_url  = _extract_image_url(e, raw_desc)
            categories = _extract_categories(e)

            pub_struct = getattr(e, "published_parsed", None) or getattr(e, "updated_parsed", None)
            pub_ts     = calendar.timegm(pub_struct) if pub_struct else None

            desc = _html.unescape(re.sub(r"<[^>]+>", " ", raw_desc))
            desc = re.sub(r"\s+", " ", desc).strip()

            if guid:
                items.append({
                    "guid":         guid,
                    "title":        title,
                    "link":         link,
                    "desc":         desc,
                    "image":        image_url,
                    "categories":   categories,
                    "published_ts": pub_ts,
                })
        if not items:
            logger.warning("Feed returned 0 items [%s] (status=%s, bozo=%s)",
                           url, resp.status_code, getattr(parsed, "bozo_exception", None))
        return items
    except Exception as exc:
        logger.error("Feed parse [%s]: %s", url, exc)
        return []

# ══════════════════════════════════════════════════════════════════════════════
#  MASTODON POSTING
# ══════════════════════════════════════════════════════════════════════════════

def _truncate_clean(text: str, max_len: int) -> str:
    if max_len <= 0:
        return ""
    if len(text) <= max_len:
        return text
    if max_len == 1:
        return "…"
    cut = text[: max_len - 1]
    if " " in cut:
        cut = cut.rsplit(" ", 1)[0]
    return cut.rstrip(" ,;:-") + "…"


def format_toot(item: dict, feed: dict) -> tuple:
    """Returns (status_text, wants_image_bool)."""
    default_tpl = cfg_get("default_msg_format", DEFAULT_MSG_FORMAT)
    tpl = (feed.get("message_format") or "").strip() or default_tpl
    wants_image = "(IMAGE)" in tpl

    # Remove (IMAGE) token and collapse any blank lines it leaves behind
    text = re.sub(r"[ \t]*\(IMAGE\)[ \t]*", "", tpl)
    text = re.sub(r"\n{3,}", "\n\n", text).strip()

    title = (item.get("title") or "").strip()
    link  = (item.get("link") or "").strip()
    desc  = (item.get("desc") or "").strip()

    # 1. Build (HASHTAGS) from user-specified feed hashtags (preserving order & casing)
    seen = set()
    manual_tags = []
    for raw in (feed.get("hashtags") or "").split(","):
        cleaned = re.sub(r"[^A-Za-z0-9]", "", raw.strip().lstrip("#"))
        if not cleaned or cleaned.isdigit():
            continue
        key = cleaned.lower()
        if key not in seen:
            seen.add(key)
            manual_tags.append(f"#{cleaned}")
    manual_tags_str = ", ".join(manual_tags)

    # 2. Build (FEEDTAGS) from RSS <category> tags, capped at max_feedtags
    raw_max_ft = feed.get("max_feedtags")
    max_ft = int(raw_max_ft) if raw_max_ft is not None else int(cfg_get("default_max_feedtags", str(DEFAULT_MAX_FEEDTAGS)))

    feed_tags = []
    if max_ft > 0:
        for raw in (item.get("categories") or []):
            words = re.findall(r"[A-Za-z0-9]+", _html.unescape(str(raw)))
            if not words:
                continue
            pascal_case_tag = "".join(w[0].upper() + w[1:] for w in words)
            if pascal_case_tag.isdigit():
                continue
            key = pascal_case_tag.lower()
            if key not in seen:
                seen.add(key)
                feed_tags.append(f"#{pascal_case_tag}")
                if len(feed_tags) >= max_ft:
                    break
    feed_tags_str = ", ".join(feed_tags)

    text = text.replace("(TITLE)", title)
    text = text.replace("(LINK)", link)
    text = text.replace("(FEEDTAGS)", feed_tags_str)
    text = text.replace("(HASHTAGS)", manual_tags_str)

    # Clean up extra spaces/commas if either (FEEDTAGS) or (HASHTAGS) is empty
    text = re.sub(r"[ \t]{2,}", " ", text)
    text = re.sub(r" *\n *", "\n", text)
    text = re.sub(r"\n{3,}", "\n\n", text).strip()

    if "(SUMMARY)" in text:
        without_summary = text.replace("(SUMMARY)", "")
        remaining = 500 - len(without_summary)
        trimmed_desc = _truncate_clean(desc, remaining) if (desc and remaining > 10) else ""
        text = text.replace("(SUMMARY)", trimmed_desc)
        text = re.sub(r"\n{3,}", "\n\n", text).strip()

    if len(text) > 500:
        text = _truncate_clean(text, 500)

    return text, wants_image


def _upload_image(instance_url: str, access_token: str, image_url: str) -> str:
    if not image_url:
        return ""
    try:
        img_resp = requests.get(
            image_url,
            headers={"User-Agent": f"{APP_NAME}/{APP_VERSION}"},
            timeout=15,
        )
        img_resp.raise_for_status()
        ctype = img_resp.headers.get("Content-Type", "image/jpeg").split(";")[0].strip()
        if not ctype.startswith("image/"):
            return ""
        media_resp = requests.post(
            instance_url.rstrip("/") + "/api/v2/media",
            headers={"Authorization": f"Bearer {access_token}"},
            files={"file": ("image", img_resp.content, ctype)},
            timeout=30,
        )
        if media_resp.status_code in (200, 202):
            return str(media_resp.json().get("id", ""))
    except Exception as exc:
        logger.warning("Image upload skipped [%s]: %s", image_url, exc)
    return ""


def execute_feed_run(triggered_by: str = "auto") -> tuple:
    """
    Core scheduler job.
    Fetches each active feed once, then interleaves unseen items per account
    using round-robin rotation across linked feeds, enforcing both per-feed
    and per-account post_limit caps.
    """
    conn = open_db()
    try:
        feeds = [dict(r) for r in
                 conn.execute("SELECT * FROM feeds WHERE active=1 ORDER BY id").fetchall()]
        if not feeds:
            return 0, 0, 0, ["No active feeds."]

        accounts = [dict(r) for r in
                    conn.execute("SELECT * FROM mastodon_accounts WHERE access_token != '' ORDER BY id").fetchall()]
        if not accounts:
            return 0, 0, 0, ["No Mastodon accounts connected."]

        max_age_days = int(get_pref(conn, "default_max_age_days", str(DEFAULT_MAX_AGE_DAYS)) or 0)
        cutoff_ts = (time.time() - max_age_days * 86400) if max_age_days > 0 else 0

        posted = skipped = errors = 0
        lines  = []

        # 1. Fetch & parse each active feed once
        feed_items = {}
        for feed in feeds:
            has_accs = conn.execute(
                "SELECT 1 FROM feed_accounts fa JOIN mastodon_accounts ma ON ma.id=fa.account_id "
                "WHERE fa.feed_id=? AND ma.access_token!=''", (feed["id"],)
            ).fetchone()
            if not has_accs:
                lines.append(f"⚠ No accounts linked: {feed['name']}")
                continue

            items = parse_feed(feed["url"])
            conn.execute(
                "UPDATE feeds SET last_fetched_at=datetime('now'),last_status=? WHERE id=?",
                ("ok" if items else "error", feed["id"])
            )
            conn.commit()

            if not items:
                errors += 1
                lines.append(f"✗ Fetch failed: {feed['url']}")
            else:
                feed_items[feed["id"]] = (feed, items)

        # 2. For each account, rotate linked feeds & interleave up to account['post_limit']
        for acc in accounts:
            lbl = account_display(acc)
            acc_limit = max(1, int(acc.get("post_limit") or DEFAULT_POST_LIMIT))

            linked = [dict(r) for r in conn.execute("""
                SELECT f.* FROM feeds f
                JOIN feed_accounts fa ON fa.feed_id = f.id
                WHERE fa.account_id = ? AND f.active = 1
                ORDER BY f.id
            """, (acc["id"],)).fetchall()]

            linked = [f for f in linked if f["id"] in feed_items]
            if not linked:
                continue

            # Rotate starting feed based on saved round-robin cursor
            rr_key = f"rr_idx_{acc['id']}"
            offset = int(cfg_get(rr_key, "0") or 0) % len(linked)
            rotated = linked[offset:] + linked[:offset]
            cfg_set(rr_key, str((offset + 1) % len(linked)))

            # Build per-feed queues capped by each feed's post_limit (oldest-first)
            queues = []
            for f in rotated:
                _, raw_items = feed_items[f["id"]]
                unseen = [
                    i for i in raw_items
                    if (not cutoff_ts or not i.get("published_ts") or i["published_ts"] >= cutoff_ts)
                    and not conn.execute(
                        "SELECT 1 FROM posted_items WHERE feed_id=? AND account_id=? AND item_guid=?",
                        (f["id"], acc["id"], i["guid"])
                    ).fetchone()
                ]
                unseen = list(reversed(unseen))
                f_limit = max(1, int(f.get("post_limit") or DEFAULT_POST_LIMIT))
                queues.append((f, unseen[:f_limit]))
                skipped += max(0, len(unseen) - f_limit)

            # Interleave 1 post per feed in rotation until acc_limit is reached
            to_post = []
            while len(to_post) < acc_limit and any(q for _, q in queues):
                for f, q in queues:
                    if q and len(to_post) < acc_limit:
                        to_post.append((f, q.pop(0)))

            # Any remaining queued items deferred due to acc_limit count as skipped this run
            skipped += sum(len(q) for _, q in queues)

            # 3. Publish selected items for this account
            for feed, item in to_post:
                try:
                    status_text, wants_image = format_toot(item, feed)
                    if not status_text and not wants_image:
                        continue

                    media_ids = []
                    if wants_image and item.get("image"):
                        mid = _upload_image(acc["instance_url"], acc["access_token"], item["image"])
                        if mid:
                            media_ids.append(mid)

                    payload = {"status": status_text, "visibility": "public"}
                    if media_ids:
                        payload["media_ids[]"] = media_ids

                    resp = requests.post(
                        acc["instance_url"].rstrip("/") + "/api/v1/statuses",
                        data=payload,
                        headers={"Authorization": f"Bearer {acc['access_token']}"},
                        timeout=15,
                    )
                    data = resp.json()
                    if data.get("id"):
                        conn.execute(
                            "INSERT OR IGNORE INTO posted_items (feed_id,account_id,item_guid) VALUES(?,?,?)",
                            (feed["id"], acc["id"], item["guid"])
                        )
                        conn.commit()
                        posted += 1
                        lines.append(f"✓ [{lbl}] ({feed['name']}) {item['title'][:55]}")
                    else:
                        errors += 1
                        lines.append(f"✗ [{lbl}] API: {data.get('error', resp.text[:50])}")
                except Exception as exc:
                    errors += 1
                    lines.append(f"✗ [{lbl}] Exception: {str(exc)[:70]}")
                time.sleep(API_DELAY)

        return posted, skipped, errors, lines
    finally:
        conn.close()


def run_job(triggered_by: str = "auto") -> None:
    logger.info("Feed run starting (trigger: %s)", triggered_by)
    t0 = time.time()
    try:
        p, s, e, lines = execute_feed_run(triggered_by)
        ms = int((time.time() - t0) * 1000)
        conn = open_db()
        try:
            conn.execute(
                "INSERT INTO run_log (triggered,posted,skipped,errors,duration_ms,summary) "
                "VALUES(?,?,?,?,?,?)",
                (triggered_by, p, s, e, ms, "\n".join(lines[:40]))
            )
            conn.commit()
        finally:
            conn.close()
        logger.info("Run done — posted:%d skipped:%d errors:%d (%dms)", p, s, e, ms)
    except Exception as exc:
        logger.error("Run exception: %s", exc)


# ══════════════════════════════════════════════════════════════════════════════
#  SCHEDULER
# ══════════════════════════════════════════════════════════════════════════════

scheduler = BackgroundScheduler(daemon=True)


def start_scheduler() -> None:
    scheduler.add_job(run_job, IntervalTrigger(minutes=RSS_INTERVAL_MINS),
                      id="feed_run", replace_existing=True,
                      kwargs={"triggered_by": "auto"})
    if not scheduler.running:
        scheduler.start()
    logger.info("Scheduler running — interval: %d min", RSS_INTERVAL_MINS)


def next_run_info() -> tuple:
    """Returns (display_str, unix_ts, secs_remaining, pct_elapsed)."""
    try:
        job = scheduler.get_job("feed_run")
        if job and job.next_run_time:
            nrt  = job.next_run_time
            now  = datetime.now(tz=nrt.tzinfo)
            secs = max(0, int((nrt - now).total_seconds()))
            pct  = min(100, int(100 - secs / (RSS_INTERVAL_MINS * 60) * 100))
            return nrt.strftime("%b %d, %H:%M:%S"), int(nrt.timestamp()), secs, pct
    except Exception:
        pass
    return "—", 0, 0, 100


# ══════════════════════════════════════════════════════════════════════════════
#  AUTH & CSRF
# ══════════════════════════════════════════════════════════════════════════════

def admin_required(f):
    @wraps(f)
    def _w(*a, **kw):
        if not session.get("admin"):
            return redirect(url_for("login"))
        return f(*a, **kw)
    return _w


def get_csrf() -> str:
    if "csrf" not in session:
        session["csrf"] = secrets.token_hex(24)
    return session["csrf"]


def ok_csrf() -> bool:
    return secrets.compare_digest(session.get("csrf",""), request.form.get("_t",""))


def flash(msg: str, ftype: str = "ok") -> None:
    session["flash_msg"]  = msg
    session["flash_type"] = ftype


# ══════════════════════════════════════════════════════════════════════════════
#  TEMPLATE
# ══════════════════════════════════════════════════════════════════════════════

TEMPLATE = r"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{{ APP_NAME }}{% if page %} · {{ page|replace('_',' ')|title }}{% endif %}</title>
<link rel="icon" type="image/svg+xml" href="data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 24 24'%3E%3Crect width='24' height='24' rx='5' fill='%23f26522'/%3E%3Ccircle cx='6.5' cy='17.5' r='2' fill='%23fff'/%3E%3Cpath d='M4.5 11.5a8 8 0 0 1 8 8' fill='none' stroke='%23fff' stroke-width='2.4' stroke-linecap='round'/%3E%3Cpath d='M4.5 6a13.5 13.5 0 0 1 13.5 13.5' fill='none' stroke='%23fff' stroke-width='2.4' stroke-linecap='round'/%3E%3C/svg%3E">
<style>
*{box-sizing:border-box;margin:0;padding:0}
body{font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,sans-serif;background:#f6f8fa;color:#24292f;font-size:14px;line-height:1.5;min-height:100vh}
a{color:#0969da;text-decoration:none}a:hover{text-decoration:underline}
.hdr{background:#24292f;height:52px;padding:0 20px;display:flex;align-items:center;justify-content:space-between;position:sticky;top:0;z-index:200;box-shadow:0 1px 0 rgba(255,255,255,.06)}
.brand{display:flex;align-items:center;gap:9px;color:#fff;font-weight:600;font-size:14px;text-decoration:none!important}
.brand:hover{color:#e6edf3;text-decoration:none!important}
.hnav{display:flex;align-items:center;gap:2px}
.hnav a{color:#8b949e;font-size:13px;padding:6px 11px;border-radius:6px;transition:background .12s,color .12s}
.hnav a:hover{color:#e6edf3;background:rgba(255,255,255,.08);text-decoration:none}
.hnav a.on{color:#fff;background:rgba(255,255,255,.12)}
.hnav .out{color:#f85149}.hnav .out:hover{background:rgba(248,81,73,.12)}
.wrap{max-width:980px;margin:28px auto;padding:0 16px}
.ph{margin-bottom:22px}.ph h1{font-size:20px;font-weight:700}.ph p{color:#57606a;font-size:13px;margin-top:3px}
.al{padding:10px 14px;border-radius:6px;margin-bottom:18px;font-size:13px;display:flex;gap:8px;border:1px solid;align-items:flex-start}
.ok{background:#dafbe1;border-color:#4ac26b;color:#116329}.er{background:#ffebe9;border-color:#ff8182;color:#a40e26}
.wn{background:#fff8c5;border-color:#d4a72c;color:#7d4e00}.inf{background:#ddf4ff;border-color:#54aeff;color:#0550ae}
.card{background:#fff;border:1px solid #d0d7de;border-radius:6px;margin-bottom:20px;overflow:hidden}
.ch{padding:12px 16px;border-bottom:1px solid #d0d7de;display:flex;align-items:center;justify-content:space-between;background:#f6f8fa}
.ch h2{font-size:14px;font-weight:600}.cb{padding:16px}
.sg{display:grid;grid-template-columns:repeat(auto-fit,minmax(145px,1fr));gap:12px;margin-bottom:20px}
.sc{background:#fff;border:1px solid #d0d7de;border-radius:6px;padding:18px 14px;text-align:center;position:relative;overflow:hidden}
.sc::after{content:'';position:absolute;top:0;left:0;right:0;height:3px}
.c-blue::after{background:#0969da}.c-green::after{background:#1a7f37}.c-purple::after{background:#6639ba}.c-orange::after{background:#bc4c00}
.sn{font-size:26px;font-weight:700;line-height:1.2}.sl{font-size:12px;color:#57606a;margin-top:5px}
.sched{display:flex;align-items:center;gap:14px;padding:14px 16px;background:#fff;border:1px solid #d0d7de;border-radius:6px;margin-bottom:20px;flex-wrap:wrap}
.sdot{width:10px;height:10px;border-radius:50%;flex-shrink:0;transition:background .5s}
.sd-on{background:#1a7f37;box-shadow:0 0 0 3px #dafbe1}.sd-idle{background:#0969da;box-shadow:0 0 0 3px #ddf4ff}.sd-off{background:#6e7781;box-shadow:0 0 0 3px #eaeef2}
.si{flex:1 1 200px}.si strong{font-size:13px;color:#24292f;display:block}.si span{font-size:12px;color:#57606a}
.pw{flex:1 1 220px}.pl{font-size:11px;color:#57606a;margin-bottom:5px;display:flex;justify-content:space-between;align-items:center}
.pl strong{font-size:13px;color:#24292f}
.pb{background:#eaeef2;border-radius:99px;height:8px;overflow:hidden;box-shadow:inset 0 1px 2px rgba(0,0,0,.06)}
.pf{height:100%;border-radius:99px;transition:width .9s cubic-bezier(.4,0,.2,1);background:linear-gradient(90deg,#0969da,#54aeff)}
.pf.pfo{background:linear-gradient(90deg,#bc4c00,#e16a2e)}.pf.pfg{background:linear-gradient(90deg,#1a7f37,#57ab5a)}
.fg{margin-bottom:14px}
label{display:block;font-size:13px;font-weight:600;margin-bottom:5px}label .h{font-weight:400;color:#57606a;font-size:12px;margin-left:4px}
input[type=text],input[type=number],input[type=password],input[type=url],input[type=search],textarea{width:100%;padding:8px 12px;border:1px solid #d0d7de;border-radius:6px;font-size:13px;font-family:inherit;background:#fff;outline:none;transition:border-color .15s,box-shadow .15s}
input:focus,textarea:focus{border-color:#0969da;box-shadow:0 0 0 3px rgba(9,105,218,.15)}
.row{display:flex;gap:10px;flex-wrap:wrap;align-items:flex-end}.row .fg{flex:1;min-width:180px;margin-bottom:0}
.acc-grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(220px,1fr));gap:8px;margin-top:6px}
.acc-check{display:flex;align-items:center;gap:8px;padding:8px 12px;border:1px solid #d0d7de;border-radius:6px;cursor:pointer;transition:background .12s,border-color .12s;background:#fff}
.acc-check:hover{background:#f6f8fa;border-color:#0969da}
.acc-check input[type=checkbox]{accent-color:#0969da;width:15px;height:15px;cursor:pointer;flex-shrink:0}
.acc-check-label{font-size:12px;line-height:1.4;min-width:0;flex:1}
.acc-check-label strong{display:block;color:#24292f;font-size:13px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.acc-check-label span{display:block;color:#57606a;font-size:11px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.acc-check.selected{border-color:#0969da;background:#ddf4ff}
.btn{display:inline-flex;align-items:center;gap:5px;padding:5px 16px;border-radius:6px;font-size:13px;font-weight:500;cursor:pointer;border:1px solid rgba(31,35,40,.15);line-height:20px;white-space:nowrap;text-decoration:none!important;transition:filter .12s,opacity .12s}
.btn:active{filter:brightness(.92)}
.bp{background:#1a7f37;color:#fff}.bp:hover{background:#2c974b;color:#fff}
.bd{background:#cf222e;color:#fff}.bd:hover{background:#a40e26;color:#fff}
.bs{background:#f6f8fa;color:#24292f;border-color:#d0d7de}.bs:hover{background:#eaeef2;color:#24292f}
.bm{background:#6364ff;color:#fff}.bm:hover{background:#5252d4;color:#fff}
.bo{background:#bc4c00;color:#fff}.bo:hover{background:#953800;color:#fff}
.sm{padding:3px 10px;font-size:12px}
.tbl-wrap{width:100%;overflow-x:auto;-webkit-overflow-scrolling:touch}
table{width:100%;border-collapse:collapse}
th{background:#f6f8fa;padding:8px 9px;text-align:left;font-size:11px;font-weight:600;color:#57606a;text-transform:uppercase;letter-spacing:.4px;border-bottom:1px solid #d0d7de;white-space:nowrap}
td{padding:8px 9px;border-bottom:1px solid #eaeef2;vertical-align:middle}
tr:last-child td{border-bottom:none}tr:hover td{background:#f6f8fa}
.b{display:inline-flex;align-items:center;gap:3px;padding:2px 8px;border-radius:20px;font-size:11px;font-weight:600;border:1px solid;white-space:nowrap}
.bg{background:#dafbe1;color:#1a7f37;border-color:#4ac26b40}.br{background:#ffebe9;color:#a40e26;border-color:#ff818240}
.bb{background:#ddf4ff;color:#0550ae;border-color:#54aeff40}.bp2{background:#fbefff;color:#6e40c9;border-color:#d2b4ff40}
.bgy{background:#eaeef2;color:#57606a;border-color:#d0d7de}.byw{background:#fff8c5;color:#7d4e00;border-color:#d4a72c40}
.borg{background:#fff1e5;color:#bc4c00;border-color:#fb8f4430}
.tag-pill{display:inline-flex;align-items:center;padding:1px 7px;border-radius:20px;font-size:11px;background:#e8f3ff;color:#0550ae;border:1px solid #b6d4fb;margin:1px}
.acc-card{display:flex;align-items:center;gap:12px;padding:14px;border:1px solid #d0d7de;border-radius:6px;background:#fff;margin-bottom:10px}
.acc-av{width:40px;height:40px;border-radius:50%;background:#6364ff;display:flex;align-items:center;justify-content:center;font-size:18px;flex-shrink:0}
.acc-info{flex:1}.acc-info strong{display:block;font-size:14px;color:#24292f}.acc-info span{font-size:12px;color:#57606a}
.acc-stat{font-size:12px;color:#57606a;margin-top:2px}
.ll{font-family:'SFMono-Regular',Consolas,monospace;font-size:11px;padding:3px 0;border-bottom:1px solid #eaeef2;color:#57606a;white-space:pre-wrap}
.ll:last-child{border-bottom:none}.ll.ok{color:#1a7f37}.ll.er{color:#a40e26}.ll.wn{color:#7d4e00}
.emp{text-align:center;padding:44px 16px;color:#57606a}.emp p{font-size:14px;margin-top:10px}
.step{display:flex;gap:12px;margin-bottom:12px;align-items:flex-start}
.stn{width:22px;height:22px;border-radius:50%;background:#0969da;color:#fff;font-size:11px;font-weight:700;display:flex;align-items:center;justify-content:center;flex-shrink:0;margin-top:2px}
.stp{font-size:13px;color:#57606a;line-height:1.5}
.lw{min-height:100vh;display:flex;align-items:center;justify-content:center;padding:16px}
.lb{background:#fff;border:1px solid #d0d7de;border-radius:8px;padding:40px 32px;width:100%;max-width:340px}
.llo{text-align:center;margin-bottom:28px}.llo h1{font-size:18px;font-weight:700;margin-top:10px}.llo p{font-size:12px;color:#57606a;margin-top:2px}
.ft{text-align:center;padding:20px;color:#8b949e;font-size:12px;margin-top:8px;border-top:1px solid #eaeef2}
.hint-txt{font-size:12px;color:#57606a;margin-top:4px}
.fmt-help{margin-top:6px;border:1px solid #d0d7de;border-radius:6px;background:#f6f8fa;padding:7px 11px;font-size:12px;color:#57606a}
.fmt-help summary{cursor:pointer;font-weight:600;color:#0969da;user-select:none}
.fmt-help summary:hover{text-decoration:underline}
.fmt-help-body{margin-top:8px;padding-top:8px;border-top:1px solid #d0d7de;line-height:1.55}
.fmt-help-body ul{margin:6px 0 8px 18px}
.fmt-help-body li{margin-bottom:3px}
.fmt-help-body code{background:#eaeef2;padding:1px 5px;border-radius:4px;font-size:11px;color:#24292f}
@media(max-width:640px){.hdr{height:auto;flex-direction:column;align-items:flex-start;padding:10px 16px;gap:8px}.hnav{flex-wrap:wrap}.sg{grid-template-columns:1fr 1fr}.row{flex-direction:column}}
</style>
</head>
<body>

{# ════ LOGIN / FIRST-RUN SETUP ═════════════════════════════════════════════ #}
{% if page == "login" %}
<div class="lw">
  <div class="lb">
    <div class="llo">
      <h1>{{ APP_NAME }}</h1>
      <p>{{ 'First-Time Admin Setup' if needs_setup else 'Admin Portal' }}</p>
    </div>
    {% if error %}<div class="al er">⚠️ {{ error }}</div>{% endif %}
    {% if needs_setup %}
    <div class="al inf" style="margin-bottom:16px">🔒 Credentials will be saved locally to <code>.env</code> (<code>chmod 600</code>).</div>
    <form method="POST" action="/login">
      <input type="hidden" name="_t" value="{{ csrf }}">
      <div class="fg"><label>Admin Username</label><input type="text" name="username" value="{{ default_user }}" autofocus required autocomplete="username"></div>
      <div class="fg"><label>Admin Password</label><input type="password" name="password" required autocomplete="new-password"></div>
      <div class="fg" style="margin-bottom:20px"><label>Confirm Password</label><input type="password" name="confirm_password" required autocomplete="new-password"></div>
      <button type="submit" class="btn bp" style="width:100%;justify-content:center;padding:7px">Save to .env &amp; Continue</button>
    </form>
    {% else %}
    <form method="POST" action="/login">
      <input type="hidden" name="_t" value="{{ csrf }}">
      <div class="fg"><label>Username</label><input type="text" name="username" autofocus required autocomplete="username"></div>
      <div class="fg" style="margin-bottom:20px"><label>Password</label><input type="password" name="password" required autocomplete="current-password"></div>
      <button type="submit" class="btn bp" style="width:100%;justify-content:center;padding:7px">Sign in</button>
    </form>
    {% endif %}
  </div>
</div>

{% else %}
{# ════ APP SHELL ═══════════════════════════════════════════════════════════ #}
<header class="hdr">
  <a class="brand" href="/">
    {{ APP_NAME }}
  </a>
  <nav class="hnav">
    <a href="/" class="{{ 'on' if page=='dashboard' else '' }}">Dashboard</a>
    <a href="/feeds" class="{{ 'on' if page in ('feeds','feeds_edit') else '' }}">Feeds <span class="b bb" style="font-size:10px;padding:1px 6px">{{ feed_count }}</span></a>
    <a href="/accounts" class="{{ 'on' if page=='accounts' else '' }}">Accounts <span class="b {{ 'bg' if mc_connected else 'br' }}" style="font-size:10px;padding:1px 6px">{{ total_accounts }}</span></a>
    <a href="/log" class="{{ 'on' if page=='log' else '' }}">Run Log</a>
    <a href="/settings" class="{{ 'on' if page=='settings' else '' }}">Settings</a>
    <a href="/logout" class="out">Logout</a>
  </nav>
</header>

<div class="wrap">
{% if flash_msg %}
<div class="al {{ flash_type }}">{{ '✅' if flash_type=='ok' else '⚠️' }} {{ flash_msg }}</div>
{% endif %}

{# ─── DASHBOARD ─────────────────────────────────────────────────────────── #}
{% if page == "dashboard" %}
<div class="ph"><h1>Dashboard</h1><p>Live status of your RSS → Mastodon bridge</p></div>

<div class="sched" id="sched-bar">
  {% if not mc_connected %}
    <div class="sdot sd-off"></div>
    <div class="si"><strong>Scheduler Inactive</strong><span>Add a Mastodon account to activate auto-posting</span></div>
  {% else %}
    <div class="sdot sd-idle" id="sched-dot"></div>
    <div class="si">
      <strong>⏱ Auto-Scheduler Active</strong>
      <span>Every {{ RSS_INTERVAL_MINS }}m · Next run: <strong id="nrt">{{ next_run_str }}</strong></span>
    </div>
    <div class="pw">
      <div class="pl"><span>Elapsed</span><strong id="ppct">{{ pct }}%</strong></div>
      <div class="pb"><div class="pf" id="pbar" style="width:{{ pct }}%"></div></div>
      <div style="text-align:right;font-size:11px;color:#57606a;margin-top:4px">⏳ <span id="countdown">--</span> remaining</div>
    </div>
  {% endif %}
</div>

<div class="sg">
  <div class="sc c-blue"><div class="sn">{{ active_feeds }}/{{ feed_count }}</div><div class="sl">📡 Active/Total Feeds</div></div>
  <div class="sc c-green"><div class="sn">{{ posted_total }}</div><div class="sl">🐘 Items Posted</div></div>
  <div class="sc c-purple"><div class="sn">{{ total_accounts }}</div><div class="sl">🔗 Linked Accounts</div></div>
  <div class="sc c-orange"><div class="sn">{{ run_count }}</div><div class="sl">⚙️ Scheduler Runs</div></div>
</div>

{% if last_log %}
<div class="card">
  <div class="ch"><h2>📋 Last Run</h2><span class="b bgy">{{ last_log.ran_at }}</span></div>
  <div class="cb">
    <div style="display:flex;gap:8px;flex-wrap:wrap;margin-bottom:12px">
      <span class="b bg">✓ {{ last_log.posted }} posted</span>
      {% if last_log.errors %}<span class="b br">✗ {{ last_log.errors }} errors</span>{% endif %}
      <span class="b bb">⚙ {{ last_log.triggered }}</span>
      <span class="b bgy">⏱ {{ last_log.duration_ms }}ms</span>
    </div>
    {% if last_log.summary %}
    <div style="max-height:120px;overflow-y:auto;border:1px solid #d0d7de;border-radius:6px;padding:8px 10px">
      {% for ln in last_log.summary.split('\n') %}{% if ln.strip() %}
      <div class="ll {{ 'ok' if ln.startswith('✓') else 'er' if ln.startswith('✗') else 'wn' }}">{{ ln }}</div>
      {% endif %}{% endfor %}
    </div>
    {% endif %}
  </div>
</div>
{% endif %}

<div class="card">
  <div class="ch"><h2>⚡ Actions</h2></div>
  <div class="cb" style="display:flex;gap:10px;flex-wrap:wrap;align-items:center">
    {% if mc_connected %}
      <a href="/run/now" class="btn bp" onclick="return confirm('Run a full feed check now?')">▶ Run Now</a>
      <a href="/feeds" class="btn bs">📡 Manage Feeds</a>
    {% else %}
      <div class="al inf" style="margin:0;flex:1">💡 <a href="/accounts">Add a Mastodon account</a> to start auto-posting.</div>
    {% endif %}
  </div>
</div>

{# ─── FEEDS ──────────────────────────────────────────────────────────────── #}
{% elif page == "feeds" %}
<div class="ph"><h1>RSS Feeds</h1><p>Checked every {{ RSS_INTERVAL_MINS }} minutes · assign each feed to one or more Mastodon accounts</p></div>

<div class="card">
  <div class="ch"><h2>➕ Add Feed</h2></div>
  <div class="cb">
    <form method="POST" action="/feeds/add">
      <input type="hidden" name="_t" value="{{ csrf }}">
      <div class="row">
        <div class="fg"><label>Feed URL <span style="color:#cf222e">*</span></label><input type="url" name="url" placeholder="https://example.com/rss.xml" required></div>
        <div class="fg"><label>Display Name <span class="h">(optional)</span></label><input type="text" name="name" placeholder="My Blog"></div>
      </div>
      <div class="row" style="margin-top:4px">
        <div class="fg" style="flex:3">
          <label>Hashtags <span class="h">comma-separated, without # (inserted by (HASHTAGS))</span></label>
          <input type="text" name="hashtags" value="{{ prefs.default_hashtags }}" placeholder="python, news, opensource">
        </div>
        <div class="fg" style="flex:1;min-width:120px">
          <label>Post Limit <span class="h">(per run)</span></label>
          <input type="number" name="post_limit" min="1" max="50" value="{{ prefs.default_post_limit }}" required>
        </div>
        <div class="fg" style="flex:1;min-width:130px">
          <label>Max Feed Tags <span class="h">(0 = none)</span></label>
          <input type="number" name="max_feedtags" min="0" max="20" value="{{ prefs.default_max_feedtags }}" required>
        </div>
      </div>
      <div class="fg" style="margin-top:4px">
        <label>Message Format <span class="h">variables: (TITLE), (LINK), (SUMMARY), (FEEDTAGS), (HASHTAGS), (IMAGE)</span></label>
        <textarea name="message_format" rows="9" placeholder="(TITLE)&#10;&#10;(LINK)&#10;&#10;(FEEDTAGS) (HASHTAGS)&#10;&#10;(SUMMARY)">{{ prefs.default_msg_format }}</textarea>
        <details class="fmt-help">
          <summary>ℹ️ Format of the message &amp; placeholder variables</summary>
          <div class="fmt-help-body">
            <p>Use placeholder variables: <code>(TITLE)</code>, <code>(LINK)</code>, <code>(IMAGE)</code>, <code>(SUMMARY)</code>, <code>(FEEDTAGS)</code>, <code>(HASHTAGS)</code></p>
            <ul>
              <li><code>(TITLE)</code> is the <code>&lt;title&gt;</code> tag.</li>
              <li><code>(LINK)</code> is the permalink in the item. Usually <code>&lt;link&gt;</code> or <code>&lt;guid&gt;</code>.</li>
              <li><code>(SUMMARY)</code> contains the first sentences from <code>&lt;description&gt;</code> or <code>&lt;content:encoded&gt;</code>.</li>
              <li><code>(FEEDTAGS)</code> are the strings in each <code>&lt;category&gt;</code> tag, converted to comma-separated hashtags. <code>"Personal"</code>, <code>"Stuff I like"</code> becomes <code>#Personal, #StuffILike</code>. Numeric-only (<code>"123"</code>) strings are ignored for lack of Mastodon support. Any character that is not a letter or a number (including spaces) gets removed, and then each word is capitalized like PascalCase.</li>
              <li><code>(HASHTAGS)</code> inserts the custom hashtags configured in the Hashtags field above.</li>
              <li><code>(IMAGE)</code> will upload the picture for that item. Usually at <code>&lt;image&gt;</code> or <code>&lt;itunes:image&gt;</code> — alternatively, it will try with the first picture inside the HTML of the description, if there is one.</li>
              <li>You can use line breaks and emojis, but no HTML.</li>
            </ul>
            <p><strong>Examples:</strong></p>
            <ul>
              <li><code>New post! (TITLE) Read more here (LINK)</code></li>
              <li><code>(IMAGE) (FEEDTAGS) (HASHTAGS)</code></li>
              <li><code>(TITLE) (SUMMARY) (IMAGE)</code></li>
            </ul>
          </div>
        </details>
      </div>
      {% if all_accounts %}
      <div class="fg">
        <label>Post to Accounts <span style="color:#cf222e">*</span></label>
        <div class="acc-grid">
          {% for a in all_accounts %}
          <label class="acc-check" id="ck-{{ a.id }}">
            <input type="checkbox" name="accounts" value="{{ a.id }}" onchange="toggleAccCard(this)">
            <div class="acc-check-label">
              <strong title="{{ a.account_name }}">{{ a.account_name }}</strong>
              <span>{{ a.instance_url|replace('https://','') }}</span>
            </div>
          </label>
          {% endfor %}
        </div>
      </div>
      {% else %}
      <div class="al wn" style="margin-top:8px">⚠️ No Mastodon accounts connected. <a href="/accounts">Add one first</a>.</div>
      {% endif %}
      <div style="margin-top:6px"><button type="submit" class="btn bp">Add Feed</button></div>
    </form>
  </div>
</div>

<div class="card">
  <div class="ch"><h2>📡 Feed List</h2>
    <div style="display:flex;gap:6px"><span class="b bg">✓ {{ active_feeds }} active</span><span class="b bgy">{{ feed_count - active_feeds }} paused</span></div>
  </div>
  {% if not feeds %}
  <div class="emp">
    <svg width="48" height="48" fill="none" stroke="#d0d7de" stroke-width="1.5" viewBox="0 0 24 24"><path d="M3.75 3v11.25A2.25 2.25 0 006 16.5h2.25M3.75 3h-1.5m1.5 0h16.5m0 0h1.5m-1.5 0v11.25A2.25 2.25 0 0118 16.5h-2.25m-7.5 0h7.5m-7.5 0l-1 3m8.5-3l1 3" stroke-linecap="round" stroke-linejoin="round"/></svg>
    <p>No feeds yet. Add an RSS or Atom URL above.</p>
  </div>
  {% else %}
  <div class="tbl-wrap">
    <table>
      <thead><tr><th>Feed</th><th>Hashtags</th><th>Accounts</th><th>Status</th><th>Posted</th><th>Last Fetch</th><th>Actions</th></tr></thead>
      <tbody>
      {% for f in feeds %}
      <tr>
      <td style="max-width:220px">
          <div style="font-weight:600;font-size:13px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis" title="{{ f.name }}">{{ f.name }}</div>
          <a href="{{ f.url }}" target="_blank" title="{{ f.url }}" style="display:block;font-family:monospace;font-size:11px;color:#57606a;white-space:nowrap;overflow:hidden;text-overflow:ellipsis">{{ f.url }}</a>
      </td>
      <td>
          {% if f.hashtags %}
          {% for t in f.hashtags.split(',') %}{% if t.strip() %}
          <span class="tag-pill">#{{ t.strip().lstrip('#') }}</span>
          {% endif %}{% endfor %}
          {% else %}<span style="color:#8b949e;font-size:12px">—</span>{% endif %}
      </td>
      <td>
          {% if f.linked_accounts %}
          {% for a in f.linked_accounts %}
          <div style="font-size:11px;white-space:nowrap">
              <span class="b bb" style="margin-bottom:2px">{{ a.account_name }}</span>
          </div>
          {% endfor %}
          {% else %}<span class="b br">⚠ None</span>{% endif %}
      </td>
      <td>
          {% if not f.active %}<span class="b bgy">⏸ Paused</span>
          {% elif f.last_status == 'ok' %}<span class="b bg">✓ OK</span>
          {% elif f.last_status == 'error' %}<span class="b br">✗ Error</span>
          {% else %}<span class="b byw">○ Pending</span>{% endif %}
      </td>
      <td><span class="b bp2">📤 {{ f.post_count }}</span></td>
      <td style="font-size:12px;color:#57606a;white-space:nowrap">{{ f.last_fetched_at or '—' }}</td>
      <td>
          <div style="display:flex;gap:4px;flex-wrap:wrap">
          <a href="/feeds/edit/{{ f.id }}" class="btn bs sm">✏ Edit</a>
          <a href="/feeds/toggle/{{ f.id }}" class="btn bs sm">{{ '▶' if not f.active else '⏸' }}</a>
          <a href="/feeds/delete/{{ f.id }}" class="btn bd sm" onclick="return confirm('Delete this feed?')">✕</a>
          </div>
      </td>
      </tr>
      {% endfor %}
      </tbody>
    </table>
  </div>
  {% endif %}
</div>

{# ─── FEEDS EDIT ─────────────────────────────────────────────────────────── #}
{% elif page == "feeds_edit" %}
<div class="ph">
  <h1>✏ Edit Feed</h1>
  <p><a href="/feeds">← Back to Feeds</a></p>
</div>
<div class="card">
  <div class="ch"><h2>{{ feed_obj.name }}</h2><span class="b bgy" style="font-family:monospace;font-size:11px">{{ feed_obj.url[:55] }}{% if feed_obj.url|length>55 %}…{% endif %}</span></div>
  <div class="cb">
    <form method="POST" action="/feeds/edit/{{ feed_obj.id }}">
      <input type="hidden" name="_t" value="{{ csrf }}">
      <div class="row">
        <div class="fg"><label>Display Name</label><input type="text" name="name" value="{{ feed_obj.name }}" required></div>
        <div class="fg"><label>Feed URL</label><input type="url" name="url" value="{{ feed_obj.url }}" required></div>
      </div>
      <div class="row" style="margin-top:4px">
        <div class="fg" style="flex:3">
          <label>Hashtags <span class="h">comma-separated, without # symbol, inserted with the <code>(HASHTAGS)</code> variable</span></label>
          <input type="text" name="hashtags" value="{{ feed_obj.hashtags or '' }}" placeholder="python, news, tech">
        </div>
        <div class="fg" style="flex:1;min-width:120px">
          <label>Post Limit <span class="h">(per run)</span></label>
          <input type="number" name="post_limit" min="1" max="50" value="{{ feed_obj.post_limit or DEFAULT_POST_LIMIT }}" required>
        </div>
        <div class="fg" style="flex:1;min-width:130px">
          <label>Max Feed Tags <span class="h">(0 = none)</span></label>
          <input type="number" name="max_feedtags" min="0" max="20" value="{{ feed_obj.max_feedtags if feed_obj.max_feedtags is not none else prefs.default_max_feedtags }}" required>
        </div>
      </div>
      <div class="fg" style="margin-top:4px">
        <label>Message Format <span class="h"> variables: <code>(TITLE)</code>, <code>(LINK)</code>, <code>(IMAGE)</code>, <code>(SUMMARY)</code>, <code>(FEEDTAGS)</code>, <code>(HASHTAGS)</code></span></label>
        <textarea name="message_format" rows="9" placeholder="(TITLE)&#10;&#10;(LINK)&#10;&#10;(FEEDTAGS) (HASHTAGS)&#10;&#10;(SUMMARY)">{{ feed_obj.message_format or DEFAULT_MSG_FORMAT }}</textarea>
        <details class="fmt-help">
          <summary>ℹ️ How to use placeholder variables</summary>
          <div class="fmt-help-body">
            <p>Use placeholder variables: <code>(TITLE)</code>, <code>(LINK)</code>, <code>(IMAGE)</code>, <code>(SUMMARY)</code>, <code>(FEEDTAGS)</code>, <code>(HASHTAGS)</code></p>
            <ul>
              <li><code>(TITLE)</code> is the <code>&lt;title&gt;</code> tag.</li>
              <li><code>(LINK)</code> is the permalink in the item. Usually <code>&lt;link&gt;</code> or <code>&lt;guid&gt;</code>.</li>
              <li><code>(SUMMARY)</code> contains the first sentences from <code>&lt;description&gt;</code> or <code>&lt;content:encoded&gt;</code>, automatically shortened so the overall post stays under 500 characters.</li>
              <li><code>(FEEDTAGS)</code> are the strings in each <code>&lt;category&gt;</code> tag, converted to comma-separated hashtags. <code>"Personal"</code>, <code>"Stuff I like"</code> becomes <code>#Personal, #StuffILike</code>. Numeric-only (<code>"123"</code>) strings are ignored for lack of Mastodon support. Any character that is not a letter or a number (including spaces) gets removed, and then each word is capitalized like PascalCase.</li>
              <li><code>(HASHTAGS)</code> inserts the custom hashtags configured in the Hashtags field above.</li>
              <li><code>(IMAGE)</code> will upload the picture for that item. Usually at <code>&lt;image&gt;</code> or <code>&lt;itunes:image&gt;</code> — alternatively, it will try with the first picture inside the HTML of the description, if there is one.</li>
              <li>You can use line breaks and emojis, but no HTML.</li>
            </ul>
            <p><strong>Examples:</strong></p>
            <ul>
              <li><code>New post! (TITLE) Read more here (LINK)</code></li>
              <li><code>(IMAGE) (FEEDTAGS) (HASHTAGS)</code></li>
              <li><code>(TITLE) (SUMMARY) (IMAGE)</code></li>
            </ul>
          </div>
        </details>
      </div>
      <div class="fg">
        <label>Post to Accounts</label>
        {% if all_accounts %}
        <div class="acc-grid">
          {% for a in all_accounts %}
          <label class="acc-check {{ 'selected' if a.id in feed_account_ids else '' }}" id="ck-{{ a.id }}">
            <input type="checkbox" name="accounts" value="{{ a.id }}"
                   {{ 'checked' if a.id in feed_account_ids else '' }}
                   onchange="toggleAccCard(this)">
            <div class="acc-check-label">
              <strong title="{{ a.account_name }}">{{ a.account_name }}</strong>
              <span>{{ a.instance_url|replace('https://','') }}</span>
            </div>
          </label>
          {% endfor %}
        </div>
        {% else %}
        <div class="al wn">⚠️ No Mastodon accounts connected. <a href="/accounts">Add one first</a>.</div>
        {% endif %}
      </div>
      <div style="display:flex;gap:8px">
        <button type="submit" class="btn bp">Save Changes</button>
        <a href="/feeds" class="btn bs">Cancel</a>
      </div>
    </form>
  </div>
</div>

{# ─── ACCOUNTS ───────────────────────────────────────────────────────────── #}
{% elif page == "accounts" %}
<div class="ph"><h1>🐘 Mastodon Accounts</h1><p>Connect multiple accounts — even different users on the same instance</p></div>

<div class="card">
  <div class="ch"><h2>➕ Connect New Account</h2></div>
  <div class="cb">
    <div class="al inf" style="margin-bottom:14px">💡 The app self-registers on your instance via the public API — no manual setup needed. Works with Mastodon, Pleroma, Akkoma, Pixelfed, and more.</div>
    <form method="POST" action="/accounts/connect">
      <input type="hidden" name="_t" value="{{ csrf }}">
      <div class="row">
        <div class="fg"><label>Mastodon Instance URL</label><input type="text" name="instance" placeholder="mastodon.social" required></div>
        <div style="padding-top:18px"><button type="submit" class="btn bm">🐘 Authorize</button></div>
      </div>
    </form>
  </div>
</div>

<div class="card">
  <div class="ch"><h2>🔗 Connected Accounts</h2><span class="b bb">{{ total_accounts }} account{{ 's' if total_accounts != 1 else '' }}</span></div>
  <div class="cb">
    {% if not accounts %}
    <div class="emp" style="padding:28px 16px">
      <p>No accounts connected yet. Use the form above to add your first account.</p>
    </div>
    {% else %}
    {% for a in accounts %}
    <div class="acc-card">
      <div class="acc-av">🐘</div>
      <div class="acc-info">
        <strong title="{{ a.account_name }}">{{ a.account_name }}</strong>
        <span>{{ a.instance_url }}</span>
        <div class="acc-stat">
          <span class="b bgy" style="margin-right:4px">📤 {{ a.feed_count }} feed{{ 's' if a.feed_count != 1 else '' }}</span>
          <span class="b bp2">✓ {{ a.post_count }} posted</span>
        </div>
      </div>
      <div style="display:flex;gap:6px;align-items:center;flex-wrap:wrap;flex-shrink:0">
        <form method="POST" action="/accounts/limit/{{ a.id }}" style="display:flex;align-items:center;gap:4px">
          <input type="hidden" name="_t" value="{{ csrf }}">
          <label style="margin:0;font-size:11px;color:#57606a;font-weight:500">Max/run:</label>
          <input type="number" name="post_limit" min="1" max="50" value="{{ a.post_limit or DEFAULT_POST_LIMIT }}" style="width:62px;padding:3px 6px;font-size:12px">
          <button type="submit" class="btn bs sm">Save</button>
        </form>
        {% if a.account_url %}<a href="{{ a.account_url }}" target="_blank" class="btn bs sm">Profile ↗</a>{% endif %}
        <a href="/accounts/disconnect/{{ a.id }}" class="btn bd sm"
           onclick="return confirm('Disconnect {{ a.account_name }}? All feed links for this account will be removed.')">Disconnect</a>
      </div>
    </div>
    {% endfor %}
    {% endif %}
  </div>
</div>

<div class="card">
  <div class="ch"><h2>ℹ️ OAuth Flow</h2></div>
  <div class="cb">
    <div class="step"><div class="stn">1</div><p class="stp">Calls <code>POST /api/v1/apps</code> on the instance to self-register an OAuth client — automatic.</p></div>
    <div class="step"><div class="stn">2</div><p class="stp">Redirects you to your Mastodon instance to grant <em>write:statuses</em> + <em>read:accounts</em>.</p></div>
    <div class="step"><div class="stn">3</div><p class="stp">Exchanges the authorization code for an access token via <code>POST /oauth/token</code>.</p></div>
    <div class="step"><div class="stn">4</div><p class="stp">Token stored <strong>only in your local SQLite file</strong>. Nothing sent to third parties. Revoke any time from Mastodon settings.</p></div>
  </div>
</div>

{# ─── RUN LOG ────────────────────────────────────────────────────────────── #}
{% elif page == "log" %}
<div class="ph"><h1>Run Log</h1><p>Last 100 scheduler runs</p></div>
<div class="card">
  <div class="ch"><h2>📜 History</h2>
    {% if run_logs %}<a href="/log/clear" class="btn bd sm" onclick="return confirm('Clear all log entries?')">Clear</a>{% endif %}
  </div>
  {% if not run_logs %}
  <div class="emp">
    <svg width="40" height="40" fill="none" stroke="#d0d7de" stroke-width="1.5" viewBox="0 0 24 24"><path d="M19.5 14.25v-2.625a3.375 3.375 0 00-3.375-3.375h-1.5A1.125 1.125 0 0113.5 7.125v-1.5a3.375 3.375 0 00-3.375-3.375H8.25m0 12.75h7.5m-7.5 3H12M10.5 2.25H5.625c-.621 0-1.125.504-1.125 1.125v17.25c0 .621.504 1.125 1.125 1.125h12.75c.621 0 1.125-.504 1.125-1.125V11.25a9 9 0 00-9-9z" stroke-linecap="round" stroke-linejoin="round"/></svg>
    <p>No runs recorded yet.</p>
  </div>
  {% else %}
  <div class="tbl-wrap">
    <table>
        <thead><tr><th>Date & Time</th><th>Trigger</th><th>Posted</th><th>Errors</th><th>Duration</th><th>Detail</th></tr></thead>
        <tbody>
        {% for r in run_logs %}
        <tr>
        <td style="white-space:nowrap;font-size:13px">{{ r.ran_at }}</td>
        <td><span class="b {{ 'borg' if r.triggered=='manual' else 'bb' }}">{{ r.triggered }}</span></td>
        <td><span class="b {{ 'bg' if r.posted > 0 else 'bgy' }}">✓ {{ r.posted }}</span></td>
        <td>{% if r.errors %}<span class="b br">✗ {{ r.errors }}</span>{% else %}<span style="color:#57606a">—</span>{% endif %}</td>
        <td style="font-size:12px;color:#57606a">{{ r.duration_ms }}ms</td>
        <td>
            {% if r.summary %}
            <details>
            <summary style="cursor:pointer;font-size:12px;color:#0969da">View</summary>
            <div style="margin-top:6px;border:1px solid #d0d7de;border-radius:6px;padding:6px 10px;max-height:140px;overflow-y:auto">
                {% for ln in r.summary.split('\n') %}{% if ln.strip() %}
                <div class="ll {{ 'ok' if ln.startswith('✓') else 'er' if ln.startswith('✗') else 'wn' }}">{{ ln }}</div>
                {% endif %}{% endfor %}
            </div>
            </details>
            {% else %}<span style="color:#57606a;font-size:12px">—</span>{% endif %}
        </td>
        </tr>
        {% endfor %}
        </tbody>
    </table>
  </div>
  {% endif %}
</div>
{# ─── SETTINGS ───────────────────────────────────────────────────────────── #}
{% elif page == "settings" %}
<div class="ph"><h1>⚙️ Settings</h1><p>Global defaults applied when adding new RSS feeds</p></div>

<div class="card">
  <div class="ch"><h2>📡 Default Feed Preferences</h2></div>
  <div class="cb">
    <form method="POST" action="/settings">
      <input type="hidden" name="_t" value="{{ csrf }}">
      <div class="row">
        <div class="fg">
          <label>Default Post Limit <span class="h">(max items per feed per run)</span></label>
          <input type="number" name="default_post_limit" min="1" max="50" value="{{ prefs.default_post_limit }}" required>
        </div>
        <div class="fg">
          <label>Default Max Feed Tags <span class="h">(max tags pulled from feed items, 0 = none)</span></label>
          <input type="number" name="default_max_feedtags" min="0" max="20" value="{{ prefs.default_max_feedtags }}" required>
        </div>
      </div>
      <div class="row" style="margin-top:4px">
        <div class="fg" style="flex:3">
          <label>Default Hashtags <span class="h">comma-separated, without # symbol, any hashtags that you specify here will pre-fill new feeds</span></label>
          <input type="text" name="default_hashtags" value="{{ prefs.default_hashtags }}" placeholder="news, tech">
        </div>
        <div class="fg" style="flex:1;min-width:140px">
          <label>Max Post Age (Days) <span class="h">(0 = no limit)</span></label>
          <input type="number" name="default_max_age_days" min="0" max="365" value="{{ prefs.default_max_age_days }}" required>
        </div>
      </div>
      <div class="fg" style="margin-top:4px">
        <label>Default Message Format <span class="h">variables: <code>(TITLE)</code>, <code>(LINK)</code>, <code>(SUMMARY)</code>, <code>(FEEDTAGS)</code>, <code>(HASHTAGS)</code>, <code>(IMAGE)</code></span></label>
        <textarea name="default_msg_format" rows="5" required>{{ prefs.default_msg_format }}</textarea>
        <details class="fmt-help">
          <summary>ℹ️ How to use placeholder variables</summary>
          <div class="fmt-help-body">
            <p>Use placeholder variables: <code>(TITLE)</code>, <code>(LINK)</code>, <code>(IMAGE)</code>, <code>(SUMMARY)</code>, <code>(FEEDTAGS)</code>, <code>(HASHTAGS)</code></p>
            <ul>
              <li><code>(TITLE)</code> is the <code>&lt;title&gt;</code> tag.</li>
              <li><code>(LINK)</code> is the permalink in the item. Usually <code>&lt;link&gt;</code> or <code>&lt;guid&gt;</code>.</li>
              <li><code>(SUMMARY)</code> contains the first sentences from <code>&lt;description&gt;</code> or <code>&lt;content:encoded&gt;</code>, automatically shortened so the overall post stays under 500 characters.</li>
              <li><code>(FEEDTAGS)</code> are the strings in each <code>&lt;category&gt;</code> tag, converted to comma-separated hashtags. <code>"Personal"</code>, <code>"Stuff I like"</code> becomes <code>#Personal, #StuffILike</code>. Numeric-only (<code>"123"</code>) strings are ignored for lack of Mastodon support. Any character that is not a letter or a number (including spaces) gets removed, and then each word is capitalized like PascalCase.</li>
              <li><code>(HASHTAGS)</code> inserts the custom hashtags configured in the Hashtags field above.</li>
              <li><code>(IMAGE)</code> will upload the picture for that item. Usually at <code>&lt;image&gt;</code> or <code>&lt;itunes:image&gt;</code> — alternatively, it will try with the first picture inside the HTML of the description, if there is one.</li>
              <li>You can use line breaks and emojis, but no HTML.</li>
            </ul>
            <p><strong>Examples:</strong></p>
            <ul>
              <li><code>New post! (TITLE) Read more here (LINK)</code></li>
              <li><code>(IMAGE) (FEEDTAGS) (HASHTAGS)</code></li>
              <li><code>(TITLE) (SUMMARY) (IMAGE)</code></li>
            </ul>
          </div>
        </details>
      </div>
      <div style="margin-top:6px"><button type="submit" class="btn bp">Save Settings</button></div>
    </form>
  </div>
</div>
{% endif %}

</div><!-- /wrap -->
<div class="ft"><strong>{{ APP_NAME }}</strong> v{{ APP_VERSION }} · <a href="https://www.gnu.org/licenses/gpl-3.0.html" target="_blank">GPL-3.0</a> · Built by xsukax</div>
{% endif %}

<script>
/* ── Account checkbox style toggle ───────────────────────────────────────── */
function toggleAccCard(el) {
  el.closest('.acc-check').classList.toggle('selected', el.checked);
}
/* Pre-mark any already-checked boxes on page load */
document.querySelectorAll('.acc-check input[type=checkbox]:checked').forEach(function(el){
  el.closest('.acc-check').classList.add('selected');
});

/* ── Live scheduler timer ────────────────────────────────────────────────── */
(function(){
  var DATA = {
    nextTs:   {{ next_run_unix | int }},
    interval: {{ interval_secs | int }},
    active:   {{ 'true' if mc_connected else 'false' }}
  };
  if (!DATA.active) return;

  var pbar     = document.getElementById('pbar');
  var ppct     = document.getElementById('ppct');
  var nrt      = document.getElementById('nrt');
  var cdwn     = document.getElementById('countdown');
  var lastSync = Math.floor(Date.now() / 1000);

  function fmt(s) {
    if (s <= 0) return 'any moment…';
    var m = Math.floor(s / 60), r = s % 60;
    return (m > 0 ? m + 'm ' : '') + r + 's';
  }

  function tick() {
    var now = Math.floor(Date.now() / 1000);
    var rem = Math.max(0, DATA.nextTs - now);
    var pct = Math.min(100, Math.round((DATA.interval - rem) / DATA.interval * 100));

    if (pbar) {
      pbar.style.width = pct + '%';
      pbar.className = 'pf' + (pct >= 95 ? ' pfg' : pct >= 75 ? ' pfo' : '');
    }
    if (ppct) ppct.textContent = pct + '%';
    if (cdwn) cdwn.textContent = fmt(rem);
    if (nrt && rem <= 0) nrt.textContent = 'running…';

    /* Re-sync with server every 90 seconds */
    if (now - lastSync >= 90) {
      lastSync = now;
      fetch('/api/status')
        .then(function(r){ return r.json(); })
        .then(function(d){
          if (d.next_run_ts && d.next_run_ts > 0) DATA.nextTs = d.next_run_ts;
        })
        .catch(function(){});
    }
  }

  setInterval(tick, 1000);
  tick();
})();
</script>
</body>
</html>
"""


# ══════════════════════════════════════════════════════════════════════════════
#  RENDER HELPER
# ══════════════════════════════════════════════════════════════════════════════


def render(page: str, **extra):
    db = get_db()
    feed_count   = db.execute("SELECT COUNT(*) FROM feeds").fetchone()[0]
    active_fds   = db.execute("SELECT COUNT(*) FROM feeds WHERE active=1").fetchone()[0]
    total_accs   = db.execute(
        "SELECT COUNT(*) FROM mastodon_accounts WHERE access_token!=''"
    ).fetchone()[0]
    posted_tot   = db.execute("SELECT COUNT(*) FROM posted_items").fetchone()[0]
    run_count    = db.execute("SELECT COUNT(*) FROM run_log").fetchone()[0]

    nxt_str, nxt_unix, _, pct = next_run_info()

    ctx = dict(
        page=page, APP_NAME=APP_NAME, APP_VERSION=APP_VERSION,
        DEFAULT_MSG_FORMAT=DEFAULT_MSG_FORMAT,
        RSS_INTERVAL_MINS=RSS_INTERVAL_MINS, API_DELAY=API_DELAY,
        DEFAULT_POST_LIMIT=DEFAULT_POST_LIMIT,
        DEFAULT_MAX_FEEDTAGS=DEFAULT_MAX_FEEDTAGS,
        DEFAULT_MAX_AGE_DAYS=DEFAULT_MAX_AGE_DAYS,
        feed_count=feed_count, active_feeds=active_fds,
        total_accounts=total_accs, mc_connected=total_accs > 0,
        posted_total=posted_tot, run_count=run_count,
        next_run_str=nxt_str, next_run_unix=nxt_unix,
        interval_secs=RSS_INTERVAL_MINS * 60, pct=pct,
        csrf=get_csrf(),
        flash_msg=session.pop("flash_msg", ""),
        flash_type=session.pop("flash_type", "ok"),
        prefs={
            "default_post_limit":   get_pref(db, "default_post_limit", str(DEFAULT_POST_LIMIT)),
            "default_max_feedtags": get_pref(db, "default_max_feedtags", str(DEFAULT_MAX_FEEDTAGS)),
            "default_max_age_days": get_pref(db, "default_max_age_days", str(DEFAULT_MAX_AGE_DAYS)),
            "default_msg_format":   get_pref(db, "default_msg_format", DEFAULT_MSG_FORMAT),
            "default_hashtags":     get_pref(db, "default_hashtags", ""),
        },
        last_log=None, feeds=[], run_logs=[],
        accounts=[], all_accounts=[], feed_obj=None, feed_account_ids=[],
    )
    ctx.update(extra)
    return render_template_string(TEMPLATE, **ctx)


# ══════════════════════════════════════════════════════════════════════════════
#  ROUTES
# ══════════════════════════════════════════════════════════════════════════════

# ─── Auth ─────────────────────────────────────────────────────────────────────

@app.route("/login", methods=["GET", "POST"])
def login():
    if session.get("admin") and ADMIN_PASSWORD:
        return redirect(url_for("dashboard"))

    needs_setup = not bool(ADMIN_PASSWORD)
    error = None

    if request.method == "POST":
        if not ok_csrf():
            error = "Security token mismatch."
        elif needs_setup:
            u  = request.form.get("username", "").strip()
            p1 = request.form.get("password", "")
            p2 = request.form.get("confirm_password", "")
            if not u or not p1:
                error = "Username and password are required."
            elif p1 != p2:
                error = "Passwords do not match."
            else:
                save_admin_env(u, p1)
                session.clear()
                session["admin"] = True
                session.permanent = True
                flash("Admin credentials saved to .env.")
                return redirect(url_for("dashboard"))
        else:
            if (secrets.compare_digest(request.form.get("username", ""), ADMIN_USERNAME) and
                secrets.compare_digest(request.form.get("password", ""), ADMIN_PASSWORD)):
                session.clear()
                session["admin"] = True
                session.permanent = True
                return redirect(url_for("dashboard"))
            error = "Invalid credentials."

    return render_template_string(
        TEMPLATE, page="login", APP_NAME=APP_NAME, APP_VERSION=APP_VERSION,
        error=error, needs_setup=needs_setup, default_user=ADMIN_USERNAME,
        csrf=get_csrf(), flash_msg="", flash_type="ok", prefs={},
        feed_count=0, active_feeds=0, total_accounts=0, mc_connected=False,
        posted_total=0, run_count=0, RSS_INTERVAL_MINS=RSS_INTERVAL_MINS,
        API_DELAY=API_DELAY, POST_LIMIT=DEFAULT_POST_LIMIT,
        next_run_unix=0, interval_secs=0, pct=0, next_run_str="—",
    )


@app.route("/logout")
def logout():
    session.clear()
    return redirect(url_for("login"))


# ─── Dashboard ────────────────────────────────────────────────────────────────

@app.route("/")
@app.route("/dashboard")
@admin_required
def dashboard():
    db  = get_db()
    ll  = db.execute("SELECT * FROM run_log ORDER BY id DESC LIMIT 1").fetchone()
    return render("dashboard", last_log=dict(ll) if ll else None)


# ─── API: live timer data ──────────────────────────────────────────────────────

@app.route("/api/status")
@admin_required
def api_status():
    _, nxt_unix, secs, pct = next_run_info()
    return jsonify({"next_run_ts": nxt_unix, "secs_remaining": secs,
                    "pct": pct, "interval_secs": RSS_INTERVAL_MINS * 60})


# ─── Feeds ────────────────────────────────────────────────────────────────────

def _load_feeds(db) -> list:
    """Return feeds enriched with linked account info and post counts."""
    rows = db.execute("SELECT * FROM feeds ORDER BY created_at DESC").fetchall()
    result = []
    for f in rows:
        f = dict(f)
        f["post_count"] = db.execute(
            "SELECT COUNT(*) FROM posted_items WHERE feed_id=?", (f["id"],)
        ).fetchone()[0]
        f["linked_accounts"] = [dict(r) for r in db.execute("""
            SELECT ma.id, ma.account_name, ma.instance_url
            FROM mastodon_accounts ma
            JOIN feed_accounts fa ON fa.account_id = ma.id
            WHERE fa.feed_id = ?
        """, (f["id"],)).fetchall()]
        result.append(f)
    return result


@app.route("/feeds")
@admin_required
def feeds():
    db   = get_db()
    accs = [dict(r) for r in db.execute(
        "SELECT * FROM mastodon_accounts WHERE access_token!='' ORDER BY id"
    ).fetchall()]
    return render("feeds", feeds=_load_feeds(db), all_accounts=accs)


@app.route("/feeds/add", methods=["POST"])
@admin_required
def feeds_add():
    if not ok_csrf():
        flash("Security error.", "er")
        return redirect(url_for("feeds"))

    db       = get_db()
    url      = request.form.get("url", "").strip()
    name     = request.form.get("name", "").strip()
    hashtags = request.form.get("hashtags", "").strip()
    msg_fmt  = request.form.get("message_format", "").strip() or get_pref(db, "default_msg_format", DEFAULT_MSG_FORMAT)
    accs     = request.form.getlist("accounts")

    try:
        post_limit = max(1, int(request.form.get("post_limit") or get_pref(db, "default_post_limit", str(DEFAULT_POST_LIMIT))))
    except ValueError:
        post_limit = DEFAULT_POST_LIMIT

    try:
        max_feedtags = max(0, min(20, int(request.form.get("max_feedtags", get_pref(db, "default_max_feedtags", str(DEFAULT_MAX_FEEDTAGS))))))
    except ValueError:
        max_feedtags = DEFAULT_MAX_FEEDTAGS

    if not url.startswith(("http://", "https://")):
        flash("Invalid feed URL.", "er")
        return redirect(url_for("feeds"))

    try:
        from urllib.parse import urlparse as _up
        db.execute(
            "INSERT INTO feeds (url,name,hashtags,message_format,post_limit,max_feedtags) VALUES(?,?,?,?,?,?)",
            (url, name or (_up(url).hostname or url), hashtags, msg_fmt, post_limit, max_feedtags),
        )
        db.commit()
        fid = db.execute("SELECT id FROM feeds WHERE url=?", (url,)).fetchone()["id"]
        for aid in accs:
            try:
                db.execute("INSERT INTO feed_accounts (feed_id,account_id) VALUES(?,?)",
                           (fid, int(aid)))
            except Exception:
                pass
        db.commit()
        flash("Feed added.")
    except sqlite3.IntegrityError:
        flash("That feed URL already exists.", "er")
    return redirect(url_for("feeds"))


@app.route("/feeds/edit/<int:fid>", methods=["GET", "POST"])
@admin_required
def feeds_edit(fid: int):
    db = get_db()
    fo = db.execute("SELECT * FROM feeds WHERE id=?", (fid,)).fetchone()
    if not fo:
        flash("Feed not found.", "er")
        return redirect(url_for("feeds"))
    fo = dict(fo)

    if request.method == "POST":
        if not ok_csrf():
            flash("Security error.", "er")
            return redirect(url_for("feeds"))
        name     = request.form.get("name", "").strip()
        url      = request.form.get("url", "").strip()
        hashtags = request.form.get("hashtags", "").strip()
        msg_fmt  = request.form.get("message_format", "").strip() or get_pref(db, "default_msg_format", DEFAULT_MSG_FORMAT)
        accs     = request.form.getlist("accounts")

        try:
            post_limit = max(1, int(request.form.get("post_limit") or get_pref(db, "default_post_limit", str(DEFAULT_POST_LIMIT))))
        except ValueError:
            post_limit = DEFAULT_POST_LIMIT

        try:
            max_feedtags = max(0, min(20, int(request.form.get("max_feedtags", DEFAULT_MAX_FEEDTAGS))))
        except ValueError:
            max_feedtags = DEFAULT_MAX_FEEDTAGS

        if not url.startswith(("http://", "https://")):
            flash("Invalid URL.", "er")
        else:
            db.execute(
                "UPDATE feeds SET name=?,url=?,hashtags=?,message_format=?,post_limit=?,max_feedtags=? WHERE id=?",
                (name, url, hashtags, msg_fmt, post_limit, max_feedtags, fid),
            )
            db.execute("DELETE FROM feed_accounts WHERE feed_id=?", (fid,))
            for aid in accs:
                try:
                    db.execute("INSERT INTO feed_accounts (feed_id,account_id) VALUES(?,?)",
                               (fid, int(aid)))
                except Exception:
                    pass
            db.commit()
            flash("Feed updated.")
            return redirect(url_for("feeds"))

    cur_ids = [r["account_id"] for r in
               db.execute("SELECT account_id FROM feed_accounts WHERE feed_id=?", (fid,)).fetchall()]
    accs    = [dict(r) for r in db.execute(
        "SELECT * FROM mastodon_accounts WHERE access_token!='' ORDER BY id"
    ).fetchall()]
    return render("feeds_edit", feed_obj=fo, all_accounts=accs, feed_account_ids=cur_ids)


@app.route("/feeds/toggle/<int:fid>")
@admin_required
def feeds_toggle(fid: int):
    db = get_db()
    db.execute("UPDATE feeds SET active=1-active WHERE id=?", (fid,))
    db.commit()
    return redirect(url_for("feeds"))


@app.route("/feeds/delete/<int:fid>")
@admin_required
def feeds_delete(fid: int):
    db = get_db()
    db.execute("DELETE FROM feeds WHERE id=?", (fid,))
    db.commit()
    flash("Feed deleted.")
    return redirect(url_for("feeds"))


# ─── Mastodon Accounts ────────────────────────────────────────────────────────

@app.route("/accounts")
@admin_required
def accounts_page():
    db   = get_db()
    rows = [dict(r) for r in db.execute(
        "SELECT * FROM mastodon_accounts WHERE access_token!='' ORDER BY id"
    ).fetchall()]
    for a in rows:
        a["feed_count"] = db.execute(
            "SELECT COUNT(*) FROM feed_accounts WHERE account_id=?", (a["id"],)
        ).fetchone()[0]
        a["post_count"] = db.execute(
            "SELECT COUNT(*) FROM posted_items WHERE account_id=?", (a["id"],)
        ).fetchone()[0]
    return render("accounts", accounts=rows)


@app.route("/accounts/connect", methods=["POST"])
@admin_required
def accounts_connect():
    if not ok_csrf():
        flash("Security error.", "er")
        return redirect(url_for("accounts_page"))

    instance = request.form.get("instance", "").strip().rstrip("/")
    if not instance:
        flash("Invalid instance URL.", "er")
        return redirect(url_for("accounts_page"))
    if not instance.startswith(("http://", "https://")):
        instance = f"https://{instance}"

    try:
        resp     = requests.post(f"{instance}/api/v1/apps", data={
            "client_name":   MASTODON_APP_NAME,
            "redirect_uris": url_for("oauth_callback", _external=True),
            "scopes":        "write:statuses write:media read:accounts",
            "website":       url_for("dashboard", _external=True),
        }, timeout=15)
        app_data = resp.json()
    except Exception as exc:
        flash(f"App registration failed: {exc}", "er")
        return redirect(url_for("accounts_page"))

    if not app_data.get("client_id"):
        flash(f"Registration error: {app_data.get('error', resp.text[:80])}", "er")
        return redirect(url_for("accounts_page"))

    state = secrets.token_hex(20)
    cfg_set(f"oauth_{state}", json.dumps({
        "instance":      instance,
        "client_id":     app_data["client_id"],
        "client_secret": app_data["client_secret"],
    }))

    auth_url = f"{instance}/oauth/authorize?" + urlencode({
        "client_id":     app_data["client_id"],
        "redirect_uri":  url_for("oauth_callback", _external=True),
        "response_type": "code",
        "scope":         "write:statuses write:media read:accounts",
        "state":         state,
    })
    return redirect(auth_url)


@app.route("/oauth/callback")
def oauth_callback():
    code  = request.args.get("code","")
    state = request.args.get("state","")

    pending_json = cfg_get(f"oauth_{state}")
    if not code or not pending_json:
        flash("OAuth error: invalid state.", "er")
        return redirect(url_for("accounts_page"))

    try:
        pending = json.loads(pending_json)
    except Exception:
        flash("OAuth error: corrupted state.", "er")
        return redirect(url_for("accounts_page"))

    try:
        tok = requests.post(f"{pending['instance']}/oauth/token", data={
            "client_id":     pending["client_id"],
            "client_secret": pending["client_secret"],
            "redirect_uri":  url_for("oauth_callback", _external=True),
            "grant_type":    "authorization_code",
            "code":          code,
            "scope":         "write:statuses write:media read:accounts",
        }, timeout=15).json()
    except Exception as exc:
        flash(f"Token exchange failed: {exc}", "er")
        return redirect(url_for("accounts_page"))

    if not tok.get("access_token"):
        flash(f"Token error: {tok.get('error','unknown')}", "er")
        return redirect(url_for("accounts_page"))

    try:
        acct = requests.get(
            f"{pending['instance']}/api/v1/accounts/verify_credentials",
            headers={"Authorization": f"Bearer {tok['access_token']}"},
            timeout=10,
        ).json()
    except Exception:
        acct = {}

    account_name = "@" + acct.get("acct","unknown")
    account_url  = acct.get("url","")

    conn = open_db()
    try:
        existing = conn.execute(
            "SELECT id FROM mastodon_accounts WHERE instance_url=? AND account_name=?",
            (pending["instance"], account_name)
        ).fetchone()
        if existing:
            conn.execute("""UPDATE mastodon_accounts
                SET client_id=?,client_secret=?,access_token=?,account_url=?
                WHERE id=?""",
                (pending["client_id"], pending["client_secret"],
                 tok["access_token"], account_url, existing["id"]))
            conn.commit()
            flash(f"Re-authorized {account_name} on {urlparse(pending['instance']).hostname}.")
        else:
            conn.execute("""INSERT INTO mastodon_accounts
                (instance_url,client_id,client_secret,access_token,account_name,account_url)
                VALUES(?,?,?,?,?,?)""",
                (pending["instance"], pending["client_id"], pending["client_secret"],
                 tok["access_token"], account_name, account_url))
            conn.commit()
            flash(f"✅ Connected {account_name} on {urlparse(pending['instance']).hostname}!")
        # Clean up state key
        conn.execute("DELETE FROM settings WHERE key=?", (f"oauth_{state}",))
        conn.commit()
    finally:
        conn.close()

    session["admin"] = True
    return redirect(url_for("accounts_page"))


@app.route("/accounts/disconnect/<int:aid>")
@admin_required
def accounts_disconnect(aid: int):
    conn = open_db()
    try:
        conn.execute("DELETE FROM mastodon_accounts WHERE id=?", (aid,))
        conn.commit()
    finally:
        conn.close()
    flash("Account disconnected.")
    return redirect(url_for("accounts_page"))

@app.route("/accounts/limit/<int:aid>", methods=["POST"])
@admin_required
def accounts_limit(aid: int):
    if not ok_csrf():
        flash("Security error.", "er")
        return redirect(url_for("accounts_page"))
    try:
        limit = max(1, int(request.form.get("post_limit") or DEFAULT_POST_LIMIT))
    except ValueError:
        limit = DEFAULT_POST_LIMIT
    db = get_db()
    db.execute("UPDATE mastodon_accounts SET post_limit=? WHERE id=?", (limit, aid))
    db.commit()
    flash("Account post limit updated.")
    return redirect(url_for("accounts_page"))

# ─── Manual run ───────────────────────────────────────────────────────────────

@app.route("/run/now")
@admin_required
def run_now():
    threading.Thread(target=run_job, kwargs={"triggered_by":"manual"}, daemon=True).start()
    flash("Manual run started — check the Run Log in a few seconds.")
    return redirect(url_for("dashboard"))


# ─── Run log ──────────────────────────────────────────────────────────────────

@app.route("/log")
@admin_required
def run_log():
    db   = get_db()
    rows = db.execute("SELECT * FROM run_log ORDER BY id DESC LIMIT 100").fetchall()
    return render("log", run_logs=[dict(r) for r in rows])


@app.route("/log/clear")
@admin_required
def log_clear():
    db = get_db()
    db.execute("DELETE FROM run_log")
    db.commit()
    flash("Run log cleared.")
    return redirect(url_for("run_log"))


# ─── Global Settings ──────────────────────────────────────────────────────────

@app.route("/settings", methods=["GET", "POST"])
@admin_required
def settings_page():
    db = get_db()
    if request.method == "POST":
        if not ok_csrf():
            flash("Security error.", "er")
            return redirect(url_for("settings_page"))

        try:
            post_limit = max(1, min(50, int(request.form.get("default_post_limit") or DEFAULT_POST_LIMIT)))
        except ValueError:
            post_limit = DEFAULT_POST_LIMIT

        try:
            max_feedtags = max(0, min(20, int(request.form.get("default_max_feedtags", DEFAULT_MAX_FEEDTAGS))))
        except ValueError:
            max_feedtags = DEFAULT_MAX_FEEDTAGS

        try:
            max_age_days = max(0, min(365, int(request.form.get("default_max_age_days", DEFAULT_MAX_AGE_DAYS))))
        except ValueError:
            max_age_days = DEFAULT_MAX_AGE_DAYS

        msg_fmt  = request.form.get("default_msg_format", "").strip() or DEFAULT_MSG_FORMAT
        hashtags = request.form.get("default_hashtags", "").strip()

        set_pref(db, "default_post_limit", str(post_limit))
        set_pref(db, "default_max_feedtags", str(max_feedtags))
        set_pref(db, "default_max_age_days", str(max_age_days))
        set_pref(db, "default_msg_format", msg_fmt)
        set_pref(db, "default_hashtags", hashtags)
        db.commit()
        flash("Settings saved.")
        return redirect(url_for("settings_page"))

    return render("settings")



# ══════════════════════════════════════════════════════════════════════════════
#  ENTRY POINT
# ══════════════════════════════════════════════════════════════════════════════

def main():
    init_schema()
    app.secret_key = get_or_create_secret()
    start_scheduler()
    logger.info("Starting %s v%s  →  http://%s:%d", APP_NAME, APP_VERSION, WEB_HOST, WEB_PORT)
    # logger.info("Login: %s / %s", ADMIN_USERNAME, ADMIN_PASSWORD)
    logger.info("Admin credentials loaded from configuration (hidden)")
    app.run(host=WEB_HOST, port=WEB_PORT, debug=False, use_reloader=False)


if __name__ == "__main__":
    main()
