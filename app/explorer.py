# SPDX-License-Identifier: MIT

"""What the UI needs from the Data Layer, on top of the plain bus: the PLC applications and their symbol tree
(plc/app/<App>/sym/...), lazy browsing, batched typed reads, typed writes and a name search.

Every call takes the caller's bearer token, so the Data Layer applies that user's permissions.
Only addresses below plc/app/ are reachable through this class.
"""

import json
import math
import re
import threading
import time

from app.bus import BusError

PLC_ROOT = "plc/app"
SEARCH_TTL_S = 30           # how long a walked symbol tree is reused for searches
SEARCH_MAX_DEPTH = 12
SEARCH_MAX_NODES = 5000     # per application
SEARCH_MAX_SECONDS = 20
SEARCH_MAX_RESULTS = 200
OPS_TTL_S = 60              # how long a node's allowed operations are reused (they rarely change)
MAX_VALUES = 500            # paths per batched read

INT_RANGES = {
    "int8": (-2**7, 2**7 - 1), "uint8": (0, 2**8 - 1), "int16": (-2**15, 2**15 - 1), "uint16": (0, 2**16 - 1),
    "int32": (-2**31, 2**31 - 1), "uint32": (0, 2**32 - 1), "int64": (-2**63, 2**63 - 1), "uint64": (0, 2**64 - 1),
}
FLOAT32_MAX = 3.4028234663852886e38


class WriteError(ValueError):
    """A value that can't be written; status is the HTTP status for it, code a short machine-readable reason."""

    def __init__(self, message: str, code: str = "BAD_VALUE", status: int = 400):
        super().__init__(message)
        self.code, self.status = code, status


def convert(type_name: str, value):
    """The Python value to write to a node of the given type (Variant type name in lower case).
    Accepts what a UI sends (numbers, text, booleans); raises WriteError if it doesn't fit the type."""
    if type_name == "bool8":
        if isinstance(value, bool):
            return value
        text = str(value).strip().lower()
        if text in ("1", "true", "on", "yes"):
            return True
        if text in ("0", "false", "off", "no"):
            return False
        raise WriteError(f"'{value}' is not a boolean (true or false)")
    if type_name in INT_RANGES:
        lo, hi = INT_RANGES[type_name]
        if isinstance(value, bool):
            raise WriteError(f"'{value}' is not a number")
        try:
            number = int(value) if isinstance(value, int) else _number(value)
        except ValueError:
            raise WriteError(f"'{value}' is not a number") from None
        if isinstance(number, float):
            if number != int(number):
                raise WriteError(f"'{value}' is not an integer")
            number = int(number)
        if not lo <= number <= hi:
            raise WriteError(f"{number} is outside the {type_name} range {lo} to {hi}")
        return number
    if type_name in ("float32", "float64"):
        if isinstance(value, bool):
            raise WriteError(f"'{value}' is not a number")
        try:
            number = float(_number(value))
        except ValueError:
            raise WriteError(f"'{value}' is not a number") from None
        if not math.isfinite(number):
            raise WriteError(f"'{value}' is not a finite number")
        if type_name == "float32" and abs(number) > FLOAT32_MAX:
            raise WriteError(f"{number:g} is outside the float32 range")
        return number
    if type_name == "string":
        return str(value)
    if type_name.startswith("array_"):
        if isinstance(value, str):
            try:
                value = json.loads(value)
            except ValueError:
                raise WriteError("an array is written as a JSON list, e.g. [1, 2, 3]") from None
        if not isinstance(value, list):
            raise WriteError("an array is written as a JSON list, e.g. [1, 2, 3]")
        element = type_name[len("array_"):]
        return [convert(element, item) for item in value]
    raise WriteError(f"values of type {type_name} can't be edited", "UNSUPPORTED_TYPE")


def _number(value):
    """int or float from a number or text ("12", "0x1F", "1.5"); ValueError if it is neither."""
    if isinstance(value, (int, float)):
        return value
    text = str(value).strip()
    if "." not in text:
        text = text.replace(",", ".")        # decimal comma
    try:
        return int(text, 0)
    except ValueError:
        return float(text)


def natural_key(name: str):
    return [int(t) if t.isdigit() else t.lower() for t in re.split(r"(\d+)", name)]


def check_path(path: str) -> str:
    path = (path or "").strip("/")
    if path != PLC_ROOT and not path.startswith(PLC_ROOT + "/") or ".." in path.split("/"):
        raise WriteError(f"only addresses below {PLC_ROOT}/ are available", "FORBIDDEN", 403)
    return path


class Explorer:

    def __init__(self, bus):
        self.bus = bus
        self._lock = threading.Lock()
        self._index = {}        # sym path -> (time, [path], truncated)
        self._ops = {}          # node path -> (time, writable)

    # --- browsing ------------------------------------------------------------------------------------

    def apps(self, token: str = "") -> list:
        """[{name, path (of the sym node), hasSym, count}] for each PLC application."""
        with self.bus.session(token):
            names = sorted(self.bus.browse(PLC_ROOT), key=natural_key)
            out = []
            for name in names:
                sym = f"{PLC_ROOT}/{name}/sym"
                try:
                    count = len(self.bus.browse(sym))
                except BusError:
                    count = 0
                out.append({"name": name, "path": sym, "hasSym": count > 0, "count": count})
            return out

    def children(self, path: str, token: str = "") -> list:
        """The children of a node: [{name, path, expandable, count}] for nodes with children and
        [{name, path, type, value, writable}] (or "error") for variables."""
        path = check_path(path)
        out = []
        with self.bus.session(token):
            for name in sorted(self.bus.browse(path), key=natural_key):
                child = f"{path}/{name}"
                try:
                    grand = self.bus.browse(child)
                except BusError:
                    grand = []
                if grand:
                    out.append({"name": name, "path": child, "expandable": True, "count": len(grand)})
                else:
                    out.append({"name": name, "path": child, "expandable": False, **self._entry(child)})
        return out

    def _entry(self, path: str) -> dict:
        """Type, value and whether it is writable for one variable, or an error text."""
        try:
            type_name, value = self.bus.read_typed(path)
        except BusError as e:
            return {"error": str(e), "code": e.code}
        return {"type": type_name, "value": value, "writable": self._writable(path)}

    def _writable(self, path: str, fresh=False) -> bool:
        now = time.monotonic()
        with self._lock:
            hit = self._ops.get(path)
            if hit and now - hit[0] < OPS_TTL_S and not fresh:
                return hit[1]
        try:
            writable = bool(self.bus.metadata(path)["operations"].get("write"))
        except BusError:
            if fresh:
                raise
            writable = False
        with self._lock:
            if len(self._ops) > 20000:
                self._ops.clear()
            self._ops[path] = (now, writable)
        return writable

    # --- values --------------------------------------------------------------------------------------

    def values(self, paths: list, token: str = "") -> list:
        """One batched read: [{path, type, value, writable} or {path, error}] in the order asked."""
        if len(paths) > MAX_VALUES:
            raise WriteError(f"at most {MAX_VALUES} paths per request", "TOO_MANY")
        checked = [check_path(p) for p in paths]
        with self.bus.session(token):
            return [{"path": p, **self._entry(p)} for p in checked]

    def write(self, path: str, value, token: str = "") -> dict:
        """Converts value to the node's own type and writes it; returns the node as read back."""
        path = check_path(path)
        with self.bus.session(token):
            if not self._writable(path, fresh=True):
                raise WriteError("This variable is read-only", "READ_ONLY", 403)
            type_name, _ = self.bus.read_typed(path)
            self.bus.write(path, convert(type_name, value))
            return {"path": path, **self._entry(path)}

    # --- search --------------------------------------------------------------------------------------

    def _walk(self, sym: str, token: str):
        """All nodes below sym as [path], breadth first, limited in depth, count and time."""
        nodes, truncated = [], False
        queue = [(sym, 0)]
        end = time.monotonic() + SEARCH_MAX_SECONDS
        while queue:
            path, depth = queue.pop(0)
            try:
                names = sorted(self.bus.browse(path), key=natural_key)
            except BusError:
                continue
            for name in names:
                if len(nodes) >= SEARCH_MAX_NODES or time.monotonic() > end:
                    return nodes, True
                child = f"{path}/{name}"
                if depth + 1 < SEARCH_MAX_DEPTH:
                    queue.append((child, depth + 1))
                nodes.append(child)
        return nodes, truncated

    def search(self, query: str, token: str = "") -> dict:
        """{results: [{path, app, name, leaf}], truncated}: nodes whose name contains query (any case)."""
        query = query.strip().lower()
        if not query:
            return {"results": [], "truncated": False}
        results, truncated = [], False
        with self.bus.session(token):
            for app in self.apps_names():
                sym = f"{PLC_ROOT}/{app}/sym"
                now = time.monotonic()
                with self._lock:
                    hit = self._index.get(sym)
                if not hit or now - hit[0] > SEARCH_TTL_S:
                    nodes, cut = self._walk(sym, token)
                    hit = (now, nodes, cut)
                    with self._lock:
                        self._index[sym] = hit
                truncated = truncated or hit[2]
                parents = {p.rsplit("/", 1)[0] for p in hit[1]}
                for path in hit[1]:
                    name = path.rsplit("/", 1)[1]
                    if query in name.lower():
                        results.append({"path": path, "app": app, "name": name, "leaf": path not in parents})
                        if len(results) >= SEARCH_MAX_RESULTS:
                            return {"results": results, "truncated": True}
        return {"results": results, "truncated": truncated}

    def apps_names(self) -> list:
        return sorted(self.bus.browse(PLC_ROOT), key=natural_key)
