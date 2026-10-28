# SPDX-License-Identifier: MIT

"""What the UI needs from the Data Layer, on top of the plain bus: the PLC applications and their symbol tree
(plc/app/<App>/sym/...), lazy browsing, batched typed reads, typed writes and a name search.

Every call takes the caller's bearer token, so the Data Layer applies that user's permissions.
Only addresses below plc/app/ are reachable through this class.
"""

import json
import math
import threading
import time

from app.bus import BusError
from app.index import SymbolIndex, natural_key

PLC_ROOT = "plc/app"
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


def check_path(path: str) -> str:
    path = (path or "").strip("/")
    if path != PLC_ROOT and not path.startswith(PLC_ROOT + "/") or ".." in path.split("/"):
        raise WriteError(f"only addresses below {PLC_ROOT}/ are available", "FORBIDDEN", 403)
    return path


class Explorer:

    def __init__(self, bus, index_bus=None, log=print):
        self.bus = bus
        self.index = SymbolIndex(index_bus or bus, log)
        self._lock = threading.Lock()
        self._ops = {}          # node path -> (time, (writable, read type))
        self._enums = {}        # enum schema node -> allowed names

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
        [{name, label, path, type, value, writable}] (or "error") for variables. Nodes with children are folders
        (structs, function block instances, arrays) whatever they read as themselves."""
        path = check_path(path)
        out = []
        with self.bus.session(token):
            for name in sorted(self.bus.browse(path), key=natural_key):
                child = f"{path}/{name}"
                try:
                    grand = self.bus.browse(child)
                except BusError:
                    grand = []
                # array elements are children named 0, 1, ... (the array node itself reads as an array too)
                label = f"[{name}]" if name.isdigit() else name
                if grand:
                    out.append({"name": name, "label": label, "path": child, "expandable": True, "count": len(grand)})
                else:
                    out.append({"name": name, "label": label, "path": child, "expandable": False, **self._entry(child)})
        return out

    def _entry(self, path: str) -> dict:
        """Type, value and whether it is writable for one variable, or an error text.

        Enums are "object" nodes on the device ({"<EnumType>": "<Name>"}); they show as type "enum" with the
        name as value, the enum type and the schema node to take the allowed names from. Any other object
        (a struct read as a whole) is shown but never editable."""
        try:
            type_name, value = self.bus.read_typed(path)
        except BusError as e:
            return {"error": str(e), "code": e.code}
        writable, read_type = self._meta(path)
        if type_name in ("flatbuffers", "object"):
            if isinstance(value, dict) and len(value) == 1 and isinstance(next(iter(value.values())), str):
                enum_type, name = next(iter(value.items()))
                return {"type": "enum", "value": name, "writable": writable, "enumType": enum_type,
                        "schema": read_type}
            return {"type": "object", "value": value, "writable": False}
        return {"type": type_name, "value": value, "writable": writable}

    def _meta(self, path: str, fresh=False):
        """(writable, read type address) from the metadata, cached for OPS_TTL_S (fresh=True: ask again and raise)."""
        now = time.monotonic()
        with self._lock:
            hit = self._ops.get(path)
            if hit and now - hit[0] < OPS_TTL_S and not fresh:
                return hit[1]
        try:
            md = self.bus.metadata(path)
            result = (bool(md["operations"].get("write")), md["references"].get("readType", ""))
        except BusError:
            if fresh:
                raise
            result = (False, "")
        with self._lock:
            if len(self._ops) > 20000:
                self._ops.clear()
            self._ops[path] = (now, result)
        return result

    def enum_values(self, schema: str, token: str = "") -> list:
        """The allowed names of an enum type from its JSON schema node (types/plc/app/...), cached per type."""
        schema = (schema or "").strip("/")
        if not schema.startswith("types/plc/app/") or ".." in schema.split("/"):
            raise WriteError("only enum types below types/plc/app/ are available", "FORBIDDEN", 403)
        with self._lock:
            if schema in self._enums:
                return self._enums[schema]
        with self.bus.session(token):
            doc = self.bus.read_schema(schema, token)
        names = []
        defs = doc.get("definitions", {}) if isinstance(doc, dict) else {}
        want = schema.rsplit("/", 1)[1]
        for key in [want] + list(defs):
            if isinstance(defs.get(key), dict) and isinstance(defs[key].get("enum"), list):
                names = [str(n) for n in defs[key]["enum"]]
                break
        if not names:
            raise WriteError(f"no enum values found in {schema}", "NO_ENUM", 502)
        with self._lock:
            self._enums[schema] = names
        return names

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
            writable, read_type = self._meta(path, fresh=True)
            if not writable:
                raise WriteError("This variable is read-only", "READ_ONLY", 403)
            type_name, current = self.bus.read_typed(path)
            if type_name in ("flatbuffers", "object") and isinstance(current, dict) and len(current) == 1:
                enum_type = next(iter(current))
                names = self.enum_values(read_type, token)
                if str(value) not in names:
                    raise WriteError(f"'{value}' is not a value of {enum_type} ({', '.join(names)})")
                self.bus.write(path, {enum_type: str(value)})        # written as JSON, the form it is read in
            else:
                self.bus.write(path, convert("object" if type_name == "flatbuffers" else type_name, value))
            return {"path": path, **self._entry(path)}

    # --- search and suggestions (from the index) -----------------------------------------------------

    def start_index(self):
        """Build the index in the background (start-up, page load, Refresh button)."""
        return self.index.refresh()

    def search(self, query: str, token: str = "") -> dict:
        """Path filter: {results: [{path, app, name, leaf}], total, capped, truncated, indexing}.

        The query is split at "/"; each part is a case-insensitive substring of a node name and the parts
        must match consecutive levels (part 2 a direct child of part 1, ...). A result is the node matched
        by the LAST part. Array elements (children 0, 1, ...) also match as [0], [1]. The application name
        may be given as an exact first part (Application/G1) but is not part of the path otherwise.
        truncated: the index hit a limit; capped: more than SEARCH_MAX_RESULTS matches; indexing: no index yet."""
        parts = [p.strip().lower() for p in query.split("/") if p.strip()]
        empty = {"results": [], "total": 0, "capped": False, "truncated": False, "indexing": False}
        if not parts:
            return empty
        found = self.index.match(parts)
        if found is None:
            self.index.refresh()
            return {**empty, "indexing": True}
        found.sort(key=lambda n: natural_key(n.path))
        results = [{"path": n.path, "app": n.app, "name": n.name, "leaf": n.leaf} for n in found[:SEARCH_MAX_RESULTS]]
        return {"results": results, "total": len(found), "capped": len(found) > SEARCH_MAX_RESULTS,
                "truncated": self.index.snapshot().truncated, "indexing": False}

    def suggest(self, text: str) -> list:
        return self.index.suggest(text)

    def apps_names(self) -> list:
        return sorted(self.bus.browse(PLC_ROOT), key=natural_key)
