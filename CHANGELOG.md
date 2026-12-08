# Changelog

All notable changes to this fork (`ohiofi/xsukax-RSS-to-Mastodon`) are documented in this file.

## [2.1.261207-ohiofi] - 2026-12-07

### Added
- **Global Settings Page (`/settings`):** Added a new navigation tab and settings view to configure default values applied when creating new feeds (`default_post_limit`, `default_max_feedtags`, `default_hashtags`, `default_msg_format`, and `default_max_age_days`).
- **Max Feed Tags Cap (`max_feedtags`):** Added a per-feed `Max Feed Tags` setting (defaulting to `2`, with `0` disabling category tags) and automatic SQLite schema migration so `(FEEDTAGS)` can be capped independently of manual `(HASHTAGS)`.
- **Max Post Age Filter (`default_max_age_days`):** Added publication timestamp parsing (`published_parsed` / `updated_parsed`) in `parse_feed()` and a global age cutoff (defaulting to `7` days, `0` for unlimited) in `execute_feed_run()` to prevent posting stale backlog entries when adding feeds.

### Changed
- **New Feed Pre-fill & Template Fallback:** Updated the Add Feed form to pre-populate `Hashtags`, `Post Limit`, `Max Feed Tags`, and `Message Format` from saved global preferences, and updated `format_toot()` to fall back to `default_msg_format` when a feed's template is blank.

## [2.1.0-ohiofi] - 2026-12-06

### Added
- **Per-Feed Message Formatting:** Added a Mastofeed-style `Message Format` `<textarea>` to both the Add Feed and Edit Feed forms (`message_format` column in SQLite with automatic schema migration) alongside a collapsible placeholder reference guide.
- **Template Placeholders:** Added support for `(TITLE)`, `(LINK)`, `(SUMMARY)`, `(FEEDTAGS)`, `(HASHTAGS)`, and `(IMAGE)` variables, preserving line breaks and emojis while stripping HTML and automatically shortening `(SUMMARY)` so posts stay within 500 characters.
- **Separate Manual & Category Hashtags:** Split `(HASHTAGS)` (user-specified comma-separated feed hashtags) from `(FEEDTAGS)` (RSS `<category>` tags converted to PascalCase hashtags, ignoring numeric-only strings), with case-insensitive deduplication across both variables.
- **Per-Account & Per-Feed Post Limits with Round-Robin Rotation:** Added `post_limit` settings to both Mastodon accounts (`Max/run`) and RSS feeds (`Post Limit (per run)`), interleaving unseen items across linked feeds in round-robin rotation per account (`DEFAULT_POST_LIMIT = 5`).
- **Image Attachments:** Added automatic image extraction (`<itunes:image>`, `<image>`, `<media:content>`, `<media:thumbnail>`, image enclosures, or first `<img>` in HTML descriptions) and upload via `POST /api/v2/media` when `(IMAGE)` is present in a feed's template.
- **First-Run `.env` Admin Setup:** Added an initial setup screen on `/login` when `ADMIN_PASSWORD` is unset, writing credentials locally to `.env` with `0600` file permissions instead of hardcoding them in `xrss2mas.py`.

### Changed
- **OAuth Scopes:** Updated Mastodon OAuth authorization and token exchange requests to include `write:media` alongside `write:statuses` and `read:accounts`.
- **Feed Fetching & WAF Compatibility:** Switched feed retrieval from `feedparser.parse(url)` to `requests.get(..., timeout=15)` with standard browser `User-Agent` and `Accept` headers to bypass CloudFront/WAF `403` blocks and prevent hung scheduler runs.
- **UI Responsiveness & Form Pre-fill:** Added horizontal scroll wrappers (`.tbl-wrap`) to the Feed List and Run Log tables, truncated long account handles cleanly in the account selection grid, and ensured Edit Feed pre-fills saved `hashtags`, `message_format`, and `post_limit` values.
- **Security & Paths:** Changed default `WEB_HOST` from `0.0.0.0` to `127.0.0.1`, removed plaintext credentials from startup logs, and anchored `DB_PATH` and `.env` paths to the script's directory.

## [2.0.0] - Upstream

### Added
- Initial multi-instance edition by [xsukax](https://github.com/xsukax/xsukax-RSS-to-Mastodon) under GPL-3.0