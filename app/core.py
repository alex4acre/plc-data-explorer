# SPDX-License-Identifier: MIT

"""The app's state: the configuration (config.json in the active configuration) holding the watch list.

- config.json is written atomically (config.json.tmp, then rename; *.tmp is an appPrivateFile in the manifest,
  so it never ends up in a saved configuration);
- a file replaced from outside (Manage app data, loading a configuration or a backup) is picked up by
  reload_if_changed() and never overwritten with the old state.
"""

import json
import os
import threading

from app.explorer import PLC_ROOT, Explorer

MAX_WATCH = 200
DEFAULTS = {"watch": []}


class ConfigError(ValueError):
    pass


def validate(cfg: dict) -> dict:
    """The complete configuration from a (partial) one; ConfigError if a value is wrong."""
    out = dict(DEFAULTS)
    for key, value in cfg.items():
        if key not in DEFAULTS:
            raise ConfigError(f"unknown setting {key!r}")
        out[key] = value
    watch = out["watch"]
    if not isinstance(watch, list):
        raise ConfigError('"watch" must be a list')
    if len(watch) > MAX_WATCH:
        raise ConfigError(f'"watch" holds at most {MAX_WATCH} entries')
    entries = {}
    for item in watch:
        if isinstance(item, str):                       # older files: a plain address is a variable
            item = {"path": item}
        if not isinstance(item, dict) or not isinstance(item.get("path"), str) or set(item) - {"path", "type"}:
            raise ConfigError('"watch" entries are Data Layer addresses or {"path": ..., "type": "leaf"|"folder"}')
        kind = item.get("type", "leaf")
        if kind not in ("leaf", "folder"):
            raise ConfigError(f'the type of a watch entry is "leaf" or "folder", not {kind!r}')
        path = item["path"]
        if not path.startswith(PLC_ROOT + "/") or ".." in path.split("/"):
            raise ConfigError(f"{path!r} is not below {PLC_ROOT}/")
        entries.setdefault(path, {"path": path, "type": kind})      # no duplicates, order kept
    out["watch"] = list(entries.values())
    return out


class Core:

    def __init__(self, config_path: str, bus, log=print, index_bus=None):
        self.config_path = config_path
        self.bus = bus
        self.log = log
        self.lock = threading.RLock()
        self.config = self._load()
        self.file_id = self._file_id()
        self.explorer = Explorer(bus, index_bus, log)

    # --- configuration file ------------------------------------------------------------------------

    def _load(self) -> dict:
        try:
            with open(self.config_path, encoding="utf-8") as f:
                return validate(json.load(f))
        except FileNotFoundError:
            return dict(DEFAULTS)
        except (ValueError, OSError) as e:
            self.log(f"{self.config_path}: {e}; using the defaults")
            return dict(DEFAULTS)

    def _save(self):
        os.makedirs(os.path.dirname(self.config_path), exist_ok=True)
        tmp = self.config_path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(self.config, f, indent=2)
        os.replace(tmp, self.config_path)
        self.file_id = self._file_id()

    def _file_id(self):
        try:
            st = os.stat(self.config_path)
            return st.st_ino, st.st_mtime_ns, st.st_size
        except FileNotFoundError:
            return None

    def reload_if_changed(self) -> bool:
        """Pick up a config.json replaced from outside (Manage app data, loading a configuration)."""
        with self.lock:
            if self._file_id() == self.file_id:
                return False
            self.log("config.json changed, reloading")
            self.config = self._load()
            self.file_id = self._file_id()
            return True

    # --- API used by web.py and provider.py -----------------------------------------------------------

    def update_config(self, changes: dict) -> dict:
        with self.lock:
            self.config = validate({**self.config, **changes})
            self._save()
            return dict(self.config)

    def state(self) -> dict:
        return {"connected": self.bus.is_connected()}

    def start(self):
        self.explorer.start_index()

    def stop(self):
        pass
