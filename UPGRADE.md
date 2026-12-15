# Upgrading an existing Ryoser installation

Ryoser 0.9.1 is based on the 0.7 application you supplied and includes the CSS Reader, SQLite feed store, and AI streaming work from the 0.8 development line.

## 1. Back up your current data and configuration

The installer replaces only the installed Python package under `~/.local/share/ryoser/lib/ryoser`. Your browser data and Lua configuration live outside that package, but make a backup before upgrading:

```sh
stamp=$(date +%Y%m%d-%H%M%S)
[ ! -d "$HOME/.local/share/ryoser" ] || cp -a "$HOME/.local/share/ryoser" "$HOME/.local/share/ryoser.backup-$stamp"
[ ! -d "$HOME/.config/ryoser" ] || cp -a "$HOME/.config/ryoser" "$HOME/.config/ryoser.backup-$stamp"
```

If you use custom `XDG_DATA_HOME` or `XDG_CONFIG_HOME`, back up those corresponding Ryoser directories instead.

## 2. Install the merged build

Extract the archive and run:

```sh
cd ryoser-0.9.1
./install.sh
```

The installer replaces the application package, not `ryoser.db`, cookies, cached pages, downloads, the Lua configuration, or your other user data.

## 3. Start Ryoser

```sh
ryoser --version
ryoser
```

If no configuration exists yet, create one with `ryoser --init-config`. Do not overwrite an existing `config.lua` unless you have saved your custom settings; the old 0.7 setting names `tabs_layout`, `sidebar_width`, and `css_frame` remain accepted as aliases.

## 4. Feed migration

The old JSON feed file is imported into SQLite during startup. The original `feeds.json` is renamed to `feeds.json.imported` only after a successful import. Keep that backup until you have checked your subscriptions and unread articles in `M-f`.

Older SQLite feed schemas are migrated additively. Existing subscriptions and article read states are retained; the migration does not rebuild or discard the browser history, bookmarks, downloads, or saved pages.
