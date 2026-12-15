# Ryoser

**A keyboard-first, low-data terminal browser with a CSS-aware reader, integrated AI, and a customizable TUI.**

[![Version](https://img.shields.io/badge/version-0.9.1-e0643c.svg)](CHANGELOG.md)
[![Python](https://img.shields.io/badge/python-3.9%2B-3776ab.svg?logo=python&logoColor=white)](https://www.python.org/)
[![License: MIT](https://img.shields.io/badge/license-MIT-2ea44f.svg)](LICENSE)
[![Platform](https://img.shields.io/badge/platform-Linux%20%2F%20POSIX-555.svg)](#requirements)

Ryoser is a terminal-based web browser built around one idea: **keep the useful structure of the web while avoiding the cost and complexity of loading an entire modern browser page.** Its built-in Reader turns HTML into a navigable terminal interface, adapts a bounded subset of site CSS, and keeps track of network usage. Around that reader are tabs, workspaces, history, bookmarks, downloads, forms, offline reading, RSS/Atom feeds, Lua customization, AI assistance, and optional external browser engines.

Ryoser is an independent project. It is not affiliated with Carbonyl, Browsh, Anthropic, OpenAI, Google, or Ryoku.

> **Current version: 0.9.1 — pre-1.0 development release.** This patch fixes the address bar and Go prompt being obscured by the vertical tab sidebar. Version 0.9.0 merged the 0.7 browser/UI foundation with the CSS Reader, SQLite feed storage, migration improvements, and streaming AI work from the 0.8 development line. Back up your Ryoser data before upgrading; see [UPGRADE.md](UPGRADE.md).

---

## At a glance

- **Low-data browsing:** compressed requests, caching, conditional validation, per-page data budgets, and offline fallback.
- **A visual terminal Reader:** headings, links, forms, code, colours, navigation, and framed content panels—not just a plain-text dump.
- **CSS adaptation:** a bounded subset of inline and external CSS is translated into terminal styles.
- **Keyboard-first interface:** tabs, horizontal or vertical tab layouts, workspaces, link hints, history, bookmarks, and a command palette.
- **ARC AI:** page questions, summaries, and translation with real SSE streaming when the provider supports it.
- **Feed Center:** RSS 2.0, RDF, and Atom subscriptions with unread tracking and local SQLite storage.
- **Built-in ad/tracker filtering:** conservative offline host and HTML-element rules.
- **Optional external engines:** Carbonyl and Browsh for pages that need browser features the built-in Reader does not implement.
- **Customizable with Lua:** themes, search engines, key bindings, commands, layout, and browser behavior.

## Screenshots

### The built-in Reader

Ryoser aims to preserve a website's visual hierarchy, colours, navigation, and content blocks in a terminal-friendly layout.

<p align="center">
  <img src="docs/images/reader-styled.png" alt="Ryoser rendering a styled coffee shop website with a dark terminal theme" width="900">
</p>

<p align="center">
  <img src="docs/images/reader-multi-column.png" alt="Ryoser rendering a blog page with article cards, navigation, and a sidebar" width="760">
</p>

<p align="center">
  <img src="docs/images/reader-full-page.png" alt="Full-page view of a website rendered by the Ryoser Reader" width="760">
</p>

### Tabs and workspaces

Choose a horizontal tab bar or a persistent vertical sidebar. Workspaces help keep multiple browsing contexts organized.

<table>
  <tr>
    <td width="50%">
      <img src="docs/images/tabs-horizontal.png" alt="Ryoser with a horizontal tab bar" width="100%">
      <p align="center"><sub>Horizontal tabs</sub></p>
    </td>
    <td width="50%">
      <img src="docs/images/tabs-vertical.png" alt="Ryoser with a vertical tab sidebar" width="100%">
      <p align="center"><sub>Vertical tabs</sub></p>
    </td>
  </tr>
</table>

<p align="center">
  <img src="docs/images/workspaces-and-tabs.png" alt="Ryoser workspace and tab list while reading a technical article" width="900">
</p>

### ARC AI

ARC AI can stream text from supported providers and progressively update the response view. The screenshots show the thinking and response states.

<table>
  <tr>
    <td width="50%">
      <img src="docs/images/arc-ai-thinking.png" alt="ARC AI thinking state in the Ryoser terminal interface" width="100%">
      <p align="center"><sub>Thinking</sub></p>
    </td>
    <td width="50%">
      <img src="docs/images/arc-ai-streaming.png" alt="ARC AI response progressively appearing in the terminal interface" width="100%">
      <p align="center"><sub>Streaming response</sub></p>
    </td>
  </tr>
</table>

### Feed Center and ad blocking

<p align="center">
  <img src="docs/images/feed-center.png" alt="Ryoser Feed Center showing subscribed RSS sources and recent articles" width="760">
</p>

<p align="center">
  <img src="docs/images/ad-blocker.png" alt="Ryoser ad blocker status and per-site filtering information" width="760">
</p>

### Search and commands

<p align="center">
  <img src="docs/images/search-command.png" alt="Ryoser command interface showing search and ad blocker commands" width="760">
</p>

---

## Why Ryoser?

Many websites transfer large amounts of scripts, images, fonts, trackers, and layout resources before their actual content becomes readable. Ryoser takes a different approach: its built-in Reader fetches and parses HTML, extracts useful content, and renders it as terminal cells. It does not execute the website's JavaScript or download page images and web fonts.

That makes the Reader useful for text-focused browsing, limited connections, remote shells, and keyboard-driven workflows. It is not intended to reproduce every pixel of a graphical browser. When a page depends on JavaScript or browser APIs, Ryoser can hand it to an optional external engine.

## How the Reader works

```text
                  Website
                     │
                     ▼
              HTTP / cache layer
                     │
                     ▼
                 HTML parser
                     │
          ┌──────────┼──────────┐
          ▼          ▼          ▼
       Content    CSS subset   Ad filtering
       model      and cascade  rules
          └──────────┼──────────┘
                     ▼
             Terminal document
                     │
                     ▼
           Cell-based TUI renderer
```

The Reader converts document structure into terminal blocks and styled text runs. Links and supported form controls remain interactive. When CSS adaptation is enabled, Ryoser collects inline styles and a bounded number of linked stylesheets, applies supported selectors and declarations, then maps the results into terminal colours, emphasis, spacing, and borders.

### CSS support

The Reader supports a deliberately limited subset of CSS, including:

- Foreground and background colours, mapped to terminal style roles.
- Bold, italic, underline, and selected typography and line-height values.
- Borders and framed panels; nested sections can become nested terminal frames.
- Selected spacing and whitespace declarations.
- `display: none` and `visibility: hidden`.
- Common tag, class, ID, attribute, descendant, and direct-child selectors.
- CSS custom properties such as `var(--accent)` with simple fallbacks.

Stylesheet loading is bounded to **4 external stylesheets**, **20 KiB per stylesheet**, and **48 KiB total CSS per page**. This keeps style adaptation from overwhelming the data budget.

**CSS is parsed as data; page scripts and CSS code are not executed.** Unsupported selectors and declarations are ignored. The Reader does not implement browser-grade Grid/Flexbox geometry, pseudo-element content, background images, CSS animations, web fonts, or JavaScript-driven layouts.

## Features

### Low-data networking

Ryoser's built-in network layer is designed to avoid unnecessary transfers:

- Requests compressed responses when supported.
- Reuses HTTP connections and supports conditional cache validation.
- Caches page content and can fall back to saved or stale cached content when offline or when a request fails.
- Applies a configurable per-page transfer budget (default: **256 KiB**).
- Retries selected failures and can preserve content received before a connection is interrupted.
- Uses a `Save-Data` request hint where applicable.
- Tracks network usage in the interface.

The Reader is the low-data engine. Carbonyl and Browsh are optional full-browser alternatives and can use substantially more bandwidth and system resources.

### Tabs, workspaces, and navigation

- Multiple tabs with an engine indicator.
- Horizontal tab bar or vertical tab sidebar.
- Workspaces for organizing browsing contexts.
- Tab switching, session restoration, and undo-close.
- Address bar with history suggestions and named search shortcuts.
- Vimium-style link hints for visible links and supported form controls.
- Back/forward navigation, find-in-page, focus mode, and a command palette.
- Local history and bookmarks.

To choose a layout, set `ryoser.opt.tab_layout` to `"horizontal"` or `"vertical"`. In vertical mode, `ryoser.opt.tab_sidebar_width` controls the sidebar width (14–48 columns). Use `M-x` → `toggle-tab-layout` to switch layouts during a session.

### Forms, cookies, and downloads

The Reader supports common text-oriented HTML form controls, including text and password inputs, checkboxes, radio buttons, selects, and submit controls. Supported GET and POST forms can be submitted. Password values are masked in the terminal interface.

Cookie behavior can be configured as `persistent`, `session`, or `off`. Persistent cookies are stored locally. The download manager supports progress display, unique filenames, and resume/retry behavior for supported interrupted downloads. The default download directory is `~/Downloads/ryoser`.

### Offline reading and read-later

- `M-s` saves the current Reader page for offline use.
- `M-a` queues a URL to fetch later; the Saved view can fetch queued items when connectivity returns.
- `M-v` opens saved pages and the read-later queue.
- `M-o` toggles Reader offline mode.
- `ryoser --save URL...` fetches pages for offline reading without opening the interactive UI.

Offline mode controls the built-in page-fetch and feed-refresh paths. It is not a system-wide firewall: separately configured AI and Google integrations are independent network services when invoked.

### Ad and tracker filtering

The built-in blocker uses offline host rules and conservative HTML/CSS element heuristics. It can filter known advertising and tracking hosts and hide high-confidence advertising containers. Custom domains, allow-list entries, and keyword rules can be configured.

It is **not** a complete EasyList/uBlock-compatible filter engine. First-party ads, newly created domains, and content injected later by JavaScript may remain—especially in external browser engines.

### RSS and Atom Feed Center

The Feed Center supports RSS 2.0, RDF, and Atom. You can add feed URLs directly or subscribe to feeds discovered on the current website. Feed refresh runs in a background worker; subscriptions, items, and read state are stored in the local SQLite database.

### Optional external engines

For websites that require JavaScript or browser features not implemented by the Reader, Ryoser can launch:

- **Carbonyl** — a terminal Chromium renderer.
- **Browsh** — a terminal browser interface based on Firefox.

These are optional, separately installed applications and are not bundled with Ryoser. They are heavier than the built-in Reader and retain their own licenses and dependencies.

### Lua customization

Ryoser uses a small sandboxed Lua subset for configuration. You can customize themes, search engines, tab layout, browser behavior, commands, and key bindings. The interpreter does not expose unrestricted filesystem or dynamic code-loading APIs.

## Requirements

- Python **3.9 or newer**.
- Linux or another compatible POSIX terminal environment. Linux is the primary target.
- A UTF-8 terminal with ANSI/VT control-sequence support. 256 colours are recommended; truecolour can be enabled when supported by the terminal.
- No third-party Python packages are required for the built-in application.

Optional components:

- Carbonyl: Node.js and npm for the provided installer.
- Browsh: a compatible Firefox installation and a separate Browsh installation.
- AI: access to an Anthropic or OpenAI-compatible endpoint. A local OpenAI-compatible server can also be used.
- Google: a Google Cloud project and OAuth Desktop application credentials.

Native Windows terminals are not currently a verified target. WSL may work as a POSIX-like environment, but is not part of the verified platform matrix.

## Installation

### Install from GitHub

```bash
git clone https://github.com/cuspiano/Ryoser.git
cd Ryoser
./install.sh
```

The installer places the launcher in `~/.local/bin/ryoser` and the application package under `~/.local/share/ryoser/lib/ryoser` by default. It checks for Python 3.9+ and does not install third-party Python packages.

If `~/.local/bin` is not on your `PATH`, add it to your shell configuration. For Bash or Zsh:

```bash
export PATH="$HOME/.local/bin:$PATH"
```

Create a configuration file (recommended):

```bash
ryoser --init-config
```

Start Ryoser:

```bash
ryoser
```

### Optional engines

Carbonyl can be installed using the provided script after installing Node.js and npm:

```bash
./install-carbonyl.sh
```

Install Browsh separately by following its [official installation instructions](https://github.com/browsh-org/browsh).

### Uninstall

From the source checkout:

```bash
./uninstall.sh
```

The uninstaller removes the launcher and installed application package. It keeps browser data, cache, history, bookmarks, and downloads. Delete the Ryoser data directory yourself only if you intentionally want to remove that data.

## Quick start

```bash
# Open a website
ryoser https://example.com

# Search using the configured default search engine
ryoser "terminal browsers"

# Choose an engine for the first tab
ryoser --engine reader https://example.com
ryoser --engine carbonyl https://example.com
ryoser --engine browsh https://example.com

# Fetch pages for offline reading
ryoser --save https://example.com https://example.org

# Start in Reader offline mode
ryoser --offline

# Render a page to standard output
ryoser --dump https://example.com -w 80
```

Use `M-x` inside Ryoser to open the command palette. It lists available commands and their key bindings.

## Configuration

The configuration file is normally located at:

```text
~/.config/ryoser/config.lua
```

Generate a documented template with `ryoser --init-config`. The repository also includes [`config.example.lua`](config.example.lua). After editing the file, use `M-x` → `reload-config` to apply changes during a session.

### Example configuration

```lua
-- Reader and layout
ryoser.opt.engine = "reader"
ryoser.opt.budget_kb = 256
ryoser.opt.reader_css = true
ryoser.opt.adblock = true

-- Tabs
ryoser.opt.tab_layout = "vertical" -- horizontal | vertical
ryoser.opt.tab_sidebar_width = 28

-- Theme
ryoser.theme.preset = "night" -- ryoku | night | paper | mono
ryoser.theme.truecolor = true

-- Search engines
ryoser.search.default = "https://html.duckduckgo.com/html/?q=%s"
ryoser.search.engines.w = "https://en.wikipedia.org/w/index.php?search=%s"
ryoser.search.engines.fa = "https://fa.wikipedia.org/w/index.php?search=%s"

-- RSS / Atom
ryoser.rss.auto_discover = true
ryoser.rss.feeds = {
  "https://example.com/feed.xml",
}

-- Language and cookies
ryoser.opt.accept_language = "en"
ryoser.opt.cookies = "persistent" -- persistent | session | off
```

### Custom commands and key bindings

```lua
ryoser.command("wiki-fa", "Search Persian Wikipedia", function()
  ryoser.prompt("Persian Wikipedia", "", function(query)
    ryoser.open("https://fa.wikipedia.org/w/index.php?search=" .. ryoser.urlencode(query))
  end)
end)

ryoser.bind("M-k", "wiki-fa")
ryoser.bind_reader("x", "close-tab")
```

The Lua implementation is a sandboxed subset. It supports the documented configuration constructs, tables, functions, control flow, and selected standard-library helpers. It does not expose unrestricted `io`, `require`, or dynamic code loading. A step limit helps stop runaway scripts. Legacy 0.7 configuration aliases are retained where possible; see the example configuration and [UPGRADE.md](UPGRADE.md) for compatibility notes.

## ARC AI

ARC AI can ask questions about the current page, summarize it, and translate extracted page text. Supported provider modes:

- `anthropic` — Anthropic Messages API.
- `openai` — OpenAI-compatible Chat Completions APIs, including compatible hosted gateways and local model servers.

When a provider returns Server-Sent Events, Ryoser streams text deltas into the AI view. Some compatible gateways ignore `stream=true` and return a normal JSON response; Ryoser accepts that response as a non-incremental fallback.

### OpenAI-compatible example

Keep API keys in environment variables rather than committing them to `config.lua`:

```bash
export OPENAI_API_KEY="your-api-key"
```

```lua
ryoser.ai.provider = "openai"
ryoser.ai.base_url = "https://api.openai.com/v1"
ryoser.ai.api_key = os.getenv("OPENAI_API_KEY")
ryoser.ai.model = "your-model-id"
ryoser.ai.language = "en"
ryoser.ai.max_chars = 12000
ryoser.ai.max_tokens = 1024
```

### Anthropic example

```bash
export ANTHROPIC_API_KEY="your-api-key"
```

```lua
ryoser.ai.provider = "anthropic"
ryoser.ai.api_key = os.getenv("ANTHROPIC_API_KEY")
ryoser.ai.model = "your-supported-model-id"
ryoser.ai.language = "en"
```

For a local OpenAI-compatible server, set `ryoser.ai.base_url` to its loopback endpoint, for example `http://localhost:11434/v1`, and choose a model available on that server. Loopback HTTP endpoints are allowed for local model servers; non-local AI endpoints must use HTTPS. Do not put credentials in the endpoint URL.

Default actions:

- `M-i` — ask a question about the current page.
- `M-I` — summarize the current page.
- `translate` — translate page text from the command palette.
- In the AI view, `a` asks a follow-up and `y` copies the answer.

Ryoser sends extracted page text—not the original HTML, images, or scripts—to the configured provider. The text is limited by `ryoser.ai.max_chars`, and Ryoser asks for confirmation before page text is sent by default. Review the content and provider settings before approving.

## Google integrations

Ryoser can access Gmail, Google Drive, and Google Calendar through Google's REST APIs. It does not attempt to render Google's JavaScript-heavy web applications. Authentication uses OAuth 2.0 authorization-code flow with PKCE and a loopback redirect.

The supported scopes are read-only:

- Gmail: `gmail.readonly`
- Drive: `drive.readonly`
- Calendar: `calendar.readonly`

### Setup

1. Create a project in the [Google Cloud Console](https://console.cloud.google.com/).
2. Enable the Gmail API, Google Drive API, and Google Calendar API as needed.
3. Configure the OAuth consent screen.
4. Create an OAuth client ID with application type **Desktop app**.
5. Set the client ID and secret through environment variables:

```bash
export GOOGLE_CLIENT_ID="your-client-id"
export GOOGLE_CLIENT_SECRET="your-client-secret"
```

Then add the following to `config.lua`:

```lua
ryoser.google.client_id = os.getenv("GOOGLE_CLIENT_ID")
ryoser.google.client_secret = os.getenv("GOOGLE_CLIENT_SECRET")
ryoser.google.scopes = { "gmail", "drive", "calendar" }
```

6. Run `M-x google-login` inside Ryoser and complete authorization in a regular browser.

The token file is stored locally with restrictive permissions. Use `google-logout` to revoke stored authorization. Google API availability and OAuth consent-screen settings are controlled by Google and your Cloud project. The integration is read-only; sending email and modifying Drive or Calendar data are not supported.

## Keyboard shortcuts

`M-` means **Alt**. If your terminal does not send Alt combinations correctly, press `Ctrl+\\` first, then the key. Use `M-x` to see the commands and current bindings.

| Shortcut | Action |
|---|---|
| `M-l` | Focus the address/search bar |
| `M-x` | Open the command palette |
| `M-t` / `M-w` | New tab / close tab |
| `M-n` / `M-p` | Next tab / previous tab |
| `M-j` | Open tab switcher |
| `M-u` | Reopen the last closed tab |
| `M-h` | History |
| `M-b` / `M-m` | Bookmarks / bookmark current page |
| `M-d` | Downloads |
| `M-f` | RSS/Atom Feed Center |
| `M-s` / `M-a` | Save offline / add to read-later queue |
| `M-v` | Open saved pages and read-later queue |
| `M-o` | Toggle offline mode |
| `M-e` | Reopen current page in another engine |
| `M-r` | Reload |
| `M-i` / `M-I` | Ask AI / summarize page |
| `M-q` | Quit |

Common Reader keys:

| Key | Action |
|---|---|
| `j` / `k` or arrows | Scroll |
| `Space` / `Page Up` / `Page Down` | Page scrolling |
| `Enter` | Open selected link or activate a form control |
| `[` / `]` | Select previous / next link |
| `f` / `F` | Show link hints / open hinted link in a new tab |
| `1`–`9` | Open a numbered link |
| `H` / `L` | Back / forward |
| `/` | Find text in the page |
| `e` | Toggle focus mode |
| `i` / `I` | Ask AI / summarize |
| `S` | Download the selected link |
| `Q` | Add the selected link to read later |
| `q` | Close the current tab |

## Command-line reference

```text
ryoser [options] [target ...]

-e, --engine {reader,carbonyl,browsh,auto}
--downloads DIR       Set the downloads directory for this run
--config FILE         Use a specific Lua configuration file
--init-config         Create a documented config.lua and exit
--offline             Use saved/cached pages; do not fetch page URLs
--budget KB           Set the per-page transfer budget (default: 256 KiB)
--save                Fetch target URLs for offline reading, then exit
--dump                Render a page to standard output and exit
-w, --width WIDTH     Output width for --dump (default: 80)
--no-focus            Keep navigation/footer content in --dump output
--clear-cache         Clear the Reader page cache and exit
--version             Print the installed version
```

Run `ryoser --help` for the options supported by your installed version.

## Data locations and privacy

By default, Ryoser stores local data under:

```text
~/.local/share/ryoser/
├── ryoser.db       # history, bookmarks, settings, feeds, and feed items
├── cache/          # cached page content and metadata
├── cookies.lwp     # persistent cookies, when enabled
└── google.json     # Google OAuth token data, when configured
```

The configuration file is normally `~/.config/ryoser/config.lua`. Downloads are stored in `~/Downloads/ryoser` unless changed.

| Environment variable | Purpose |
|---|---|
| `XDG_CONFIG_HOME` | Base directory for configuration |
| `RYOSER_CONFIG` | Explicit path to `config.lua` |
| `XDG_DATA_HOME` | Base directory for application data |
| `RYOSER_HOME` | Explicit Ryoser data directory |
| `XDG_BIN_HOME` | Installation directory for the launcher |
| `RYOSER_DOWNLOAD_DIR` | Default download directory |

Privacy notes:

- The built-in Reader does not execute site JavaScript or download page images, videos, or web fonts.
- Linked CSS files may be requested when CSS adaptation is enabled; stylesheet requests are subject to the limits described above.
- Cookies can be disabled or limited to the current session.
- History, bookmarks, feed data, cached pages, and OAuth token data are stored locally.
- AI features send extracted page text to the provider you configure. This is separate from ordinary page browsing and requires confirmation by default.
- Google access requires explicit OAuth authorization and uses read-only scopes.
- Do not commit `config.lua`, `.env` files, API keys, OAuth secrets, cookies, databases, or personal browsing data.

## Project structure

```text
Ryoser/
├── bin/
│   └── ryoser              # CLI launcher
├── ryoser/
│   ├── cli.py              # command-line entry point
│   ├── shell.py            # interactive TUI and tab management
│   ├── web.py              # HTTP, caching, HTML parsing, page model
│   ├── css.py              # CSS parsing and style adaptation
│   ├── css_reader.py       # reader-facing CSS integration
│   ├── term.py             # terminal input, colours, and cell renderer
│   ├── pages.py            # built-in application pages and views
│   ├── ai.py               # AI providers and SSE handling
│   ├── feeds.py            # Feed Center and feed management
│   ├── rss.py              # RSS/RDF/Atom parsing
│   ├── adblock.py          # ad and tracker filtering
│   ├── store.py            # SQLite storage and migrations
│   ├── config.py           # configuration and themes
│   ├── luacfg.py           # sandboxed Lua subset
│   ├── google.py           # Google OAuth and API integration
│   ├── downloads.py        # download manager
│   └── engine.py           # optional external browser engines
├── tests/                  # unit and pseudo-terminal tests
├── docs/images/            # README screenshots
├── config.example.lua      # documented configuration template
├── install.sh
├── install-carbonyl.sh
├── uninstall.sh
├── CHANGELOG.md
├── UPGRADE.md
└── LICENSE
```

## Development and tests

Clone the repository and work from its root directory. The built-in application uses only the Python standard library.

Compile-check the source:

```bash
python3 -m compileall -q ryoser tests
```

Run the test suite:

```bash
python3 -m unittest discover -s tests -v
```

The tests cover the HTTP/cache layer, transfer budgets, offline behavior, HTML and CSS rendering, ad filtering, RSS parsing and migration, Lua configuration, forms and cookies, downloads, AI provider responses and streaming, Google OAuth/API flows, and terminal interaction through pseudo-terminals. Some interactive PTY tests can be sensitive to terminal and process timing; investigate failures in the relevant test module and record your Python version and terminal environment.

## Known limitations

Ryoser is not a drop-in replacement for a graphical browser. Important limitations:

- **No JavaScript execution in the built-in Reader.** Sites that depend on JavaScript, client-side routing, or script-generated content may be incomplete.
- **No page images, video, or web-font rendering** in the built-in Reader.
- **CSS is a bounded subset.** It does not implement full browser layout, full Grid/Flexbox geometry, pseudo-element content, CSS animations, or background images.
- **Ad blocking is conservative.** It is not EasyList/uBlock-compatible; first-party and dynamically inserted ads may remain, especially in external engines.
- **External engines are separate applications.** They can use substantially more bandwidth and system resources than the built-in Reader.
- **AI streaming depends on provider support.** SSE-compatible endpoints stream progressively; compatible endpoints that return one-shot JSON are displayed as a single update.
- **Google access is read-only.** Sending email and modifying Drive or Calendar data are not supported.
- **Right-to-left shaping depends on the terminal.** Ryoser does not implement full bidirectional reordering or Arabic glyph shaping itself.
- **Lua support is a subset.** It is intentionally not a complete Lua runtime and omits unrestricted filesystem and module access.

## Contributing

Contributions, bug reports, and focused feature proposals are welcome. Before opening a pull request:

1. Keep changes scoped and preserve the low-data behavior of the built-in Reader.
2. Add or update tests for behavior changes, especially parsing, storage migrations, terminal input, and network handling.
3. Run the compilation check and relevant tests.
4. Document new configuration keys and commands in `config.example.lua` and the README.
5. Never include API keys, OAuth secrets, cookies, tokens, databases, or personal browsing data in commits or issue reports.

For bug reports, include the Ryoser version, Python version, operating system, terminal emulator, engine in use, and a minimal reproduction. Remove private URLs, page contents, credentials, and tokens from logs before sharing them.

## License

Ryoser is released under the [MIT License](LICENSE). Optional external engines such as Carbonyl and Browsh are separate projects and remain subject to their own licenses and terms.

---

<p align="center">
  <sub>Built with care for the terminal. · <a href="https://github.com/cuspiano/Ryoser">GitHub repository</a></sub>
</p>
