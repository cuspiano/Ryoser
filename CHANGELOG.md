## 0.9.1 — 2026-12-15

- Fixed the omnibox layout in vertical-tab mode: the address/title input now starts in the main content column, beside the sidebar, instead of being drawn underneath the sidebar.
- Applied the same geometry to Go and other prompt inputs, with clipping that respects the remaining content width.
- Added regression tests for the vertical URL bar, vertical Go prompt, and unchanged horizontal layout.

# Changelog

## 0.9.0 — merge release

- Merge the 0.7 browser/UI, forms, cookies, downloads, Google API and Lua-config work with the 0.8 CSS-aware reader, SQLite feeds and migration improvements.
- Preserve legacy Lua settings and namespaces: `tabs_layout`, `sidebar_width`, `css_frame`, `ryoser.feeds`, and `ryoser.adblock`.
- Import the old `feeds.json` subscriptions and article list into SQLite after a successful transaction; preserve feed groups and keep a backup file.
- Use real Anthropic/OpenAI-compatible SSE output in the ARC AI view, with batched UI redraws and one-shot JSON fallback for compatible gateways that ignore `stream=true`.
- Harden remote AI endpoints: require HTTPS except loopback local model servers, and reject URL-embedded credentials.
- Stabilize PTY tests by avoiding `forkpty()` from a multithreaded test runner.
- Add regression coverage for CSS variables, external stylesheets, legacy configuration, RSS migration and SSE streaming.

## 0.8.1 — SQLite feed migration fix

- Migrate missing columns in existing `feeds` and `feed_items` tables before creating indexes.
- Preserve existing subscriptions, articles, and read states during startup migration.
- Make RSS item updates work with older databases that do not have the composite unique constraint.
- Add a regression test that opens an older database schema and verifies its existing data remains usable.
