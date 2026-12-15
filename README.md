# Ryoser

**A keyboard-first terminal browser with a low-data reader, a CSS-aware page view, and an integrated AI assistant.**

[![Version](https://img.shields.io/badge/version-0.9.0-5965e0.svg)](CHANGELOG.md)
[![Python](https://img.shields.io/badge/python-3.9%2B-3776ab.svg?logo=python&logoColor=white)](https://www.python.org/)
[![License: MIT](https://img.shields.io/badge/license-MIT-2ea44f.svg)](LICENSE)

Ryoser is a terminal-based web browser built around a simple idea: **make the useful parts of the web readable without loading the entire modern web stack.** Its built-in reader converts HTML into a navigable terminal interface, applies a bounded subset of site CSS, and keeps track of the data it transfers. Tabs, history, bookmarks, downloads, forms, offline reading, RSS/Atom feeds, Lua configuration, AI assistance, and optional full browser engines are integrated into one keyboard-driven application.

Ryoser is an independent project. It is not a fork of, or affiliated with, Carbonyl, Browsh, or the services that can be configured as AI providers.

> **Current release: 0.9.0 — pre-1.0 merge release.** This version combines the 0.7 browser and terminal UI with the CSS Reader, SQLite feed storage, migration fixes, and streaming AI work from the 0.8 development line. See [CHANGELOG.md](CHANGELOG.md) and [UPGRADE.md](UPGRADE.md) before upgrading an existing installation.

## Contents

- [Highlights](#highlights)
- [How the built-in reader works](#how-the-built-in-reader-works)
- [Features](#features)
- [Requirements](#requirements)
- [Installation](#installation)
- [Quick start](#quick-start)
- [Configuration](#configuration)
- [AI assistant](#ai-assistant)
- [RSS and Atom feeds](#rss-and-atom-feeds)
- [Google integrations](#google-integrations)
- [Keyboard shortcuts](#keyboard-shortcuts)
- [Command-line options](#command-line-options)
- [Data locations and privacy](#data-locations-and-privacy)
- [Project structure](#project-structure)
- [Development and tests](#development-and-tests)
- [Known limitations](#known-limitations)
- [Contributing](#contributing)
- [License](#license)

## Highlights

- **Low-data browsing:** gzip/deflate support, connection reuse, conditional cache validation, bounded page downloads, retries, and stale/offline cache fallback.
- **A structured terminal Reader:** headings, links, forms, semantic sections, code, colours, and framed content panels instead of a single unstructured text dump.
- **Bounded CSS adaptation:** selected site styles are translated into terminal colours, emphasis, spacing, visibility, and borders. A small number of external stylesheets can be fetched under strict byte limits.
- **Keyboard-first navigation:** tabs, link hints, history suggestions, a command palette, bookmarks, find, and configurable key bindings.
- **Offline workflow:** save pages locally, queue links to read later, and browse saved content without a network connection.
- **ARC AI:** ask questions, summarize, or translate page content with progressive Server-Sent Events (SSE) output from supported providers.
- **Feed inbox:** subscribe to RSS 2.0, RDF, and Atom feeds, refresh them asynchronously, and keep unread state in the local database.
- **Optional browser engines:** open JavaScript-heavy sites with Carbonyl or Browsh while retaining Ryoser's tab bar and browser controls.
- **Customizable terminal UI:** Lua configuration, themes, horizontal or vertical tabs, and user-defined commands.

## How the built-in reader works

The built-in Reader is deliberately not a full graphical browser. It fetches a page, parses its HTML, and maps the document structure into terminal rows and styled text runs. Links and form controls remain interactive.

When CSS adaptation is enabled, Ryoser collects inline styles and a bounded set of linked stylesheets. It evaluates a deliberately small, non-executing subset of CSS and maps supported declarations into terminal style roles. The result is intended to preserve a page's **visual hierarchy and structure**—not to reproduce every browser pixel.

A simplified view of the rendering path:

```text
HTTP response
     │
     ▼
HTML parser ────────► links, forms, headings, landmarks
     │
     ├──► bounded CSS collection and cascade
     │
     ├──► ad / tracker element filtering
     │
     ▼
terminal document blocks
     │
     ▼
cell-based terminal renderer
```

### CSS support and limits

The Reader supports a useful subset of common text-oriented CSS, including:

- Foreground and background colours.
- Bold and italic emphasis, text decoration, and selected font sizing/line-height values.
- Borders and framed panels, including nested content sections.
- Selected spacing and whitespace properties.
- `display: none` and `visibility: hidden`.
- Common tag, class, ID, attribute, descendant, and direct-child selectors.
- CSS custom properties such as `var(--accent)` with simple fallbacks.

Stylesheet fetching is capped at **four external stylesheets**, **20 KiB per file**, and **48 KiB total CSS** per page. These limits are intentional: stylesheets can be large, and the Reader should remain useful on constrained connections.

CSS is parsed as data; Ryoser does not execute CSS code, JavaScript, or page scripts. Unsupported declarations and selectors are ignored.

## Features

### Low-data network layer

Ryoser is designed to avoid unnecessary transfers:

- Requests compressed page content when supported by the server.
- Reuses HTTP connections where possible.
- Uses `ETag` and `Last-Modified` validators for conditional requests.
- Caches pages and uses cached copies when the network is unavailable.
- Applies a per-page transfer budget (default: **256 KiB**); additional content can be requested when available.
- Retries selected failed requests with backoff and can display content received before a connection drops.
- Refuses non-readable response types in the Reader and routes downloads through the download manager.
- Sends the `Save-Data: on` request hint.

The status area reports transfer information so you can see how much data a page or session uses.

### Tabs and navigation

- Multiple tabs with reader, Carbonyl, or Browsh engine indicators.
- Horizontal tab bar or vertical tab sidebar.
- Tab switching, tab restore, and undo-close.
- Address/search bar with history suggestions and named search shortcuts.
- Vimium-style link hints for links and supported form controls.
- Back/forward navigation, find-in-page, focus mode, and a command palette.
- History and bookmarks stored locally.

Set `ryoser.opt.tab_layout` to `"horizontal"` or `"vertical"`. In vertical mode, `ryoser.opt.tab_sidebar_width` controls the sidebar width (14–48 columns). The command palette also provides `toggle-tab-layout`.

### Forms, cookies, and downloads

The Reader supports common text-oriented HTML form controls, including text/password fields, checkboxes, radio buttons, selects, and submit controls. It can submit supported GET and POST forms. Password values are masked in the terminal UI.

Cookie handling can be configured as `persistent`, `session`, or `off`. Persistent cookies are stored locally; disabling cookies is useful when browsing pages that do not require a login.

The download manager supports progress display, unique filenames, retry/resume for supported interrupted downloads, and a configurable destination directory. The default destination is `~/Downloads/ryoser`.

### Offline reading and read-later queue

- `M-s` saves the current Reader page for offline use.
- `M-a` queues the current page or selected link to fetch later.
- `M-v` opens the Saved page, where queued URLs can be fetched when connectivity returns.
- `M-o` toggles the Reader's offline mode. Page navigation then uses available saved or cached content, and feed refresh is disabled.
- `ryoser --save URL...` can fetch and save pages without opening the interactive interface.

Offline mode governs the built-in page-fetch and feed-refresh paths; separately configured AI and Google integrations are independent network services if you invoke them. It is not a system-wide network firewall.

### Built-in ad and tracker filtering

The Reader includes an offline filter for known advertising/tracking hosts and high-confidence advertising containers in HTML. Custom domains and keyword rules can also be configured.

The blocker is intentionally conservative to avoid hiding ordinary page content. It is not a complete EasyList/uBlock-compatible filter engine and cannot remove adverts injected later by JavaScript in external browser engines.

### Optional browser engines

The built-in Reader is fast and lightweight, but some websites require JavaScript or browser features it does not implement. Ryoser can hand those pages to optional external engines:

- **Carbonyl** — terminal Chromium renderer.
- **Browsh** — terminal browser interface that uses Firefox.

These engines are optional and are not bundled with Ryoser. They use more resources and network data than the built-in Reader. Ryoser keeps its surrounding tab and navigation interface where supported, while keystrokes inside an engine are forwarded to that engine.

## Requirements

- Python **3.9 or newer**.
- A POSIX-style terminal environment. Linux is the primary target; Ryoser uses terminal facilities such as `termios` and `tty`.
- A UTF-8 terminal with ANSI/VT control-sequence support. A 256-colour terminal is recommended; truecolour can be enabled in the configuration.
- No third-party Python packages are required for the built-in application.

Native Windows terminals are not currently supported. A Linux environment such as WSL may be suitable, but is not part of the verified platform matrix.

Optional components:

- Carbonyl requires Node.js and npm for the provided installation script.
- Browsh requires a compatible Firefox installation and a separate Browsh installation.
- AI features require access to a supported AI endpoint. A local OpenAI-compatible model server can be used without a remote API key.
- Google features require a Google Cloud project and OAuth desktop credentials.

## Installation

### Install from a Git clone

Replace `YOUR_USERNAME` with the owner of your GitHub repository:

```bash
git clone https://github.com/YOUR_USERNAME/ryoser.git
cd ryoser
./install.sh
```

The installer checks for Python 3, then installs the launcher to `~/.local/bin/ryoser` and the application package under `~/.local/share/ryoser/lib/ryoser` by default. It does not install Python dependencies.

If `~/.local/bin` is not on your `PATH`, add it using the instructions for your shell. For example, with Bash or Zsh:

```bash
export PATH="$HOME/.local/bin:$PATH"
```

Create a configuration file (optional, but recommended):

```bash
ryoser --init-config
```

Then start Ryoser:

```bash
ryoser
```

### Optional: install Carbonyl

```bash
./install-carbonyl.sh
```

This script installs Carbonyl globally through npm. Install Node.js/npm first if they are not present. Browsh must be installed separately; see the [Browsh releases](https://github.com/browsh-org/browsh/releases) and its installation documentation.

### Uninstall

From the source checkout, run:

```bash
./uninstall.sh
```

The uninstaller removes Ryoser's installed launcher and application package. It leaves browser data and downloads in place. Review the script before running it if you have a customized installation layout.

## Quick start

```bash
# Open a website
ryoser example.com

# Search the web
ryoser '? lightweight terminal browsers'

# Start with a selected engine
ryoser --engine reader https://example.com
ryoser --engine carbonyl https://example.com
ryoser --engine browsh https://example.com

# Save pages for later offline reading
ryoser --save https://example.com https://example.org

# Start in Reader offline mode (open cached/saved pages)
ryoser --offline

# Render a page to standard output
ryoser --dump https://example.com -w 80
```

Use `M-x` inside Ryoser to open the command palette. It lists available commands and their key bindings.

## Configuration

Ryoser uses a Lua-style configuration file at:

```text
~/.config/ryoser/config.lua
```

The file is created with `ryoser --init-config`. The repository also includes [`config.example.lua`](config.example.lua), which documents available settings. Reload a changed configuration from inside the application with `M-x` → `reload-config`.

Example configuration:

```lua
-- Reader and layout
ryoser.opt.engine = "reader"
ryoser.opt.budget_kb = 256
ryoser.opt.reader_css = true
ryoser.opt.adblock = true
ryoser.opt.tab_layout = "vertical"
ryoser.opt.tab_sidebar_width = 28

-- Theme
ryoser.theme.preset = "night" -- ryoku | night | paper | mono
ryoser.theme.truecolor = true

-- Search
ryoser.search.default = "https://html.duckduckgo.com/html/?q=%s"
ryoser.search.engines.w = "https://en.wikipedia.org/w/index.php?search=%s"
ryoser.search.engines.fa = "https://fa.wikipedia.org/w/index.php?search=%s"

-- RSS / Atom
ryoser.rss.auto_discover = true
ryoser.rss.feeds = {
  "https://example.com/feed.xml",
}

-- Optional custom ad/tracker rules
ryoser.adblock.domains = { "ads.example" }
ryoser.adblock.keywords = { "sponsored-widget" }

-- Language and cookie behavior
ryoser.opt.accept_language = "en"
ryoser.opt.cookies = "persistent" -- persistent | session | off
```

### Custom commands and key bindings

The configuration can define commands and bind them to keys:

```lua
ryoser.command("wiki", "Search Wikipedia", function()
  ryoser.prompt("Wikipedia search", "", function(query)
    ryoser.open("https://en.wikipedia.org/w/index.php?search=" .. ryoser.urlencode(query))
  end)
end)

ryoser.bind("M-k", "wiki")
ryoser.bind_reader("x", "close-tab")
```

The embedded configuration language is a **sandboxed Lua subset** implemented in Python. It supports the table, function, control-flow, and standard-library features documented in the example configuration. It does not provide unrestricted Lua or general filesystem access; facilities such as `io`, `require`, and dynamic code loading are not exposed. A step limit is used to stop runaway scripts.

Legacy configuration names from the 0.7 line are retained as aliases where possible, including `tabs_layout`, `sidebar_width`, `css_frame`, `ryoser.feeds`, and `ryoser.adblock`.

## AI assistant

Ryoser's ARC AI interface can ask questions about the current page, summarize it, and translate its extracted text. The supported provider modes are:

- `anthropic` — Anthropic Messages API.
- `openai` — OpenAI-compatible Chat Completions APIs, including compatible hosted gateways and local model servers.

When the provider supports Server-Sent Events, responses are streamed into the AI view as they arrive. Compatible gateways that ignore `stream=true` and return a normal JSON response are also supported, but those responses arrive in one update rather than token by token.

### OpenAI-compatible example

Set the API key in your environment rather than committing it to `config.lua`:

```bash
export OPENAI_API_KEY="your-api-key"
```

Then configure Ryoser:

```lua
ryoser.ai.provider = "openai"
ryoser.ai.base_url = "https://api.openai.com/v1"
ryoser.ai.api_key = os.getenv("OPENAI_API_KEY")
ryoser.ai.model = "YOUR_MODEL_ID"
ryoser.ai.language = "en"
ryoser.ai.max_chars = 12000
ryoser.ai.max_tokens = 1024
```

### Anthropic example

```lua
ryoser.ai.provider = "anthropic"
ryoser.ai.api_key = os.getenv("ANTHROPIC_API_KEY")
ryoser.ai.model = "YOUR_SUPPORTED_ANTHROPIC_MODEL"
ryoser.ai.language = "en"
```

For a local OpenAI-compatible server, set `ryoser.ai.base_url` to its loopback endpoint (for example, `http://localhost:11434/v1`) and select a model that the server provides. HTTP is permitted for loopback model servers; non-local AI endpoints must use HTTPS. Do not put credentials in the endpoint URL.

Default AI actions:

- `M-i` — ask a question about the current page.
- `M-I` — summarize the current page.
- `translate` — translate the current page using the configured language.

Ryoser sends extracted page text—not the original HTML, images, or scripts—to the configured provider. The text is limited by `ryoser.ai.max_chars`. Before page content is sent, Ryoser asks for confirmation by default; review the page and provider settings before approving.

## RSS and Atom feeds

The feed inbox supports RSS 2.0, RDF, and Atom. You can add a feed URL directly or subscribe to feeds discovered from the current website. Feed refresh runs in a background worker so the terminal interface remains responsive.

- `M-f` opens the feed inbox.
- `M-x` → `feed-add` adds a feed or subscribes to feeds discovered on the current page.
- `M-x` → `refresh-feeds` refreshes subscriptions.
- `M-x` → `manage-feeds` opens the subscription manager.
- In the feed inbox, `r` refreshes, `u` toggles unread-only view, and `x` marks the selected item as read.

Subscriptions, feed items, and read state are stored in the local SQLite database. When upgrading from an older 0.7 installation, Ryoser imports the legacy `feeds.json` file into SQLite and renames the original to `feeds.json.imported` after a successful import. Keep that file until you have verified the imported subscriptions and articles.

## Google integrations

Ryoser can access Gmail, Google Drive, and Google Calendar through Google's official REST APIs. It does **not** attempt to render Google's JavaScript-heavy web applications. The integration uses OAuth 2.0 authorization-code flow with PKCE and a loopback redirect.

All supported Google scopes are read-only:

- Gmail: `gmail.readonly`
- Drive: `drive.readonly`
- Calendar: `calendar.readonly`

### Setup

1. Create a project in the [Google Cloud Console](https://console.cloud.google.com/).
2. Enable the Gmail API, Google Drive API, and Google Calendar API as needed.
3. Configure an OAuth consent screen.
4. Create an OAuth client ID with application type **Desktop app**.
5. Put the client ID and client secret in `config.lua` (prefer environment variables):

```lua
ryoser.google.client_id = os.getenv("GOOGLE_CLIENT_ID")
ryoser.google.client_secret = os.getenv("GOOGLE_CLIENT_SECRET")
ryoser.google.scopes = { "gmail", "drive", "calendar" }
```

6. Run `M-x google-login` inside Ryoser and complete authorization in a regular browser.

The token file is stored locally with restrictive permissions. Use `google-logout` to revoke the stored authorization. Google API availability and OAuth consent-screen settings are controlled by Google and your Cloud project.

The integration is read-only: it does not send email or modify Google Drive files or Calendar events.

## Keyboard shortcuts

`M-` means **Alt**. If your terminal does not send Alt combinations correctly, press `Ctrl+\` first, then the key. The command palette (`M-x`) and the in-app help page show the current bindings; bindings can be customized in `config.lua`.

| Shortcut | Action |
|---|---|
| `M-l` | Focus the address/search bar |
| `M-x` | Open the command palette |
| `M-t` / `M-w` | New tab / close tab |
| `M-n` / `M-p` | Next tab / previous tab |
| `M-j` | Pick a tab |
| `M-u` | Reopen the last closed tab |
| `M-h` | History |
| `M-b` / `M-m` | Bookmarks / bookmark current page |
| `M-d` | Downloads |
| `M-f` | RSS/Atom feed inbox |
| `M-s` / `M-a` | Save for offline / add to read-later queue |
| `M-v` | Saved pages and read-later queue |
| `M-o` | Toggle offline mode |
| `M-e` | Reopen the current page in the next engine |
| `M-r` | Reload |
| `M-i` / `M-I` | Ask AI / summarize page |
| `M-q` | Quit |

Common Reader-tab keys:

| Key | Action |
|---|---|
| `j` / `k` or arrow keys | Scroll |
| `Space` / `Page Up` / `Page Down` | Page scrolling |
| `Enter` | Open the selected link or activate a form control |
| `[` / `]` | Select previous / next link |
| `f` / `F` | Show link hints / open hinted link in a new tab |
| `1`–`9` | Open a numbered link |
| `H` / `L` | Back / forward |
| `/` | Find text in the page |
| `e` | Toggle focus mode |
| `i` / `I` | Ask AI / summarize |
| `S` | Download the selected link |
| `Q` | Add the selected link to the read-later queue |
| `q` | Close the current tab |

## Command-line options

```text
ryoser [options] [target ...]

-e, --engine {reader,carbonyl,browsh,auto}
--downloads DIR     Set the downloads folder for this run
--config FILE       Use a specific Lua configuration file
--init-config       Create a documented config.lua and exit
--offline           Enable Reader offline mode; use saved/cached pages
--budget KB         Set the per-page transfer budget (default: 256 KiB)
--save              Fetch target URLs for offline reading, without opening the UI
--dump              Render a page to standard output
-w, --width WIDTH   Set output width for --dump
--no-focus          Keep navigation/footer content in --dump output
--clear-cache       Clear the Reader page cache and exit
--version           Print the installed version
```

Run `ryoser --help` for the options supported by your installed version.

## Data locations and privacy

By default, Ryoser keeps its user data under:

```text
~/.local/share/ryoser/
├── ryoser.db       # history, bookmarks, settings, feeds, and feed items
├── cache/          # cached page content and metadata
├── cookies.lwp     # persistent cookies, when enabled
└── google.json     # Google OAuth token data, when configured
```

The configuration file is normally `~/.config/ryoser/config.lua`; downloads are stored in `~/Downloads/ryoser` unless changed.

The following environment variables can change these locations:

| Variable | Purpose |
|---|---|
| `XDG_CONFIG_HOME` | Base directory for configuration |
| `RYOSER_CONFIG` | Explicit path to `config.lua` |
| `XDG_DATA_HOME` | Base directory for Ryoser data |
| `RYOSER_HOME` | Explicit Ryoser data directory |
| `XDG_BIN_HOME` | Installation directory for the launcher |
| `RYOSER_DOWNLOAD_DIR` | Default download directory |

Privacy considerations:

- The built-in Reader does not execute site JavaScript or load page images, videos, or web fonts.
- The Reader may request linked CSS files when CSS adaptation is enabled; those requests are subject to the stylesheet limits described above.
- Cookies can be disabled or limited to the current session.
- Browser history, bookmarks, feed data, cached pages, and OAuth token data are stored locally.
- AI features send extracted page text to the provider you configure. This is separate from ordinary page browsing and requires confirmation by default.
- Google integration uses read-only API scopes, but authorizing it still grants access to the data covered by the scopes you select.
- The ad blocker is a content filter, not an anonymity tool or a substitute for a network-level privacy solution.

Do not commit API keys, OAuth client secrets, token files, cookies, or personal browser data to a public repository.

## Project structure

```text
ryoser/
├── bin/                  # Command-line launcher
├── ryoser/               # Application package
│   ├── ai.py              # AI providers and SSE response streaming
│   ├── adblock.py         # Host and HTML element filtering
│   ├── cli.py             # Command-line interface and startup
│   ├── config.py          # Configuration loading and validation
│   ├── css.py             # Bounded CSS collection, selector matching, cascade
│   ├── downloads.py       # Download manager
│   ├── engine.py          # External engine process integration
│   ├── google.py           # Google OAuth and read-only API clients
│   ├── luacfg.py          # Sandboxed Lua-subset interpreter
│   ├── pages.py           # Internal pages: history, feeds, downloads, help
│   ├── rss.py             # RSS/RDF/Atom parsing
│   ├── shell.py           # Interactive UI, tabs, key dispatch and jobs
│   ├── store.py           # SQLite persistence and migrations
│   ├── term.py            # Terminal input, theme and cell renderer
│   └── web.py             # HTTP, cache, HTML parsing and page model
├── tests/                 # Unit and pseudo-terminal integration tests
├── config.example.lua     # Documented configuration template
├── install.sh             # Local user installation
├── install-carbonyl.sh    # Optional Carbonyl installer
├── uninstall.sh           # Local user uninstall
├── CHANGELOG.md
├── UPGRADE.md
└── LICENSE
```

## Development and tests

Clone the repository and work from its root directory. The built-in application uses only the Python standard library, so no package installation step is required for development.

Compile-check the source:

```bash
python3 -m compileall -q ryoser tests
```

Run the test suite:

```bash
python3 -m unittest discover -s tests -v
```

The tests cover the HTTP/cache layer, transfer budgets, offline behavior, HTML and CSS rendering, ad filtering, feed parsing and migration, Lua configuration, forms and cookies, downloads, AI provider responses and streaming, Google OAuth/API flows, and terminal interaction through pseudo-terminals.

Some interactive tests depend on POSIX pseudo-terminal behavior and can be sensitive to terminal or process timing. When investigating a failure, run the affected test module or test case separately and record the Python version and terminal environment.

## Known limitations

Ryoser is intentionally not a drop-in replacement for a graphical browser. The following limitations are important:

- **No JavaScript execution in the built-in Reader.** Sites that depend on JavaScript, client-side routing, or script-generated content may be incomplete.
- **No images, video, or web-font rendering** in the built-in Reader.
- **CSS is a bounded subset.** It does not implement the full CSS specification, browser layout, full Grid/Flexbox geometry, pseudo-element content, CSS animations, or background images.
- **Ad blocking is conservative.** It uses built-in host and HTML heuristics rather than full EasyList/uBlock filter syntax. First-party or dynamically inserted advertisements may remain, especially in external engines.
- **External engines are separate applications.** They can use substantially more bandwidth and system resources than the Reader.
- **AI requires a configured endpoint.** Streaming depends on provider/gateway SSE compatibility; supported JSON fallbacks are not incremental.
- **Google access is read-only.** Sending email and modifying Drive or Calendar data are not supported.
- **Right-to-left shaping depends on the terminal.** Ryoser passes Persian/Arabic text through but does not implement full bidirectional reordering or Arabic glyph shaping itself.
- **Lua support is a subset.** It is not a complete Lua runtime and intentionally omits general-purpose file and module access.

## Contributing

Contributions, bug reports, and focused feature proposals are welcome.

Before opening a pull request:

1. Keep changes scoped and preserve the low-data behavior of the built-in Reader.
2. Add or update tests for behavior changes, especially around parsing, storage migrations, and terminal input.
3. Run the compilation check and relevant tests.
4. Document new configuration keys and commands in `config.example.lua` and the README.
5. Never include API keys, OAuth secrets, cookies, tokens, or personal browsing data in commits or issue reports.

For bug reports, include the Ryoser version, Python version, operating system, terminal emulator, engine in use, and a minimal reproduction where possible. Remove private URLs, page contents, credentials, and tokens from logs before sharing them.

## License

Ryoser is released under the [MIT License](LICENSE). Optional external engines such as Carbonyl and Browsh are separate projects and remain subject to their own licenses and terms.
