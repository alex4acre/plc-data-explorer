# SPDX-License-Identifier: MIT

"""An in-memory index of every node below plc/app/<App>/sym, for the path filter and its suggestions.

It is built by a background thread (at start-up, when the page is opened and on the Refresh button), with
the app's OWN Data Layer client: there is no user token at start-up, and the index only holds names. Several
refresh requests while a walk runs are coalesced into that one walk, and the finished index replaces the old
one in a single assignment, so searches never see a half-built index.
"""

import re
import threading
import time
from collections import namedtuple

from app.bus import BusError

PLC_ROOT = "plc/app"
INDEX_MAX_DEPTH = 14
INDEX_MAX_NODES = 20000      # all applications together
INDEX_MAX_SECONDS = 120
SUGGEST_MAX = 20

# segs: the names below sym, e.g. ("G1", "GantrySettings"); children: names, natural order
Node = namedtuple("Node", "path app name lname leaf parent children segs")


class Snapshot:

    def __init__(self, nodes, roots, truncated, built):
        self.nodes = nodes              # path -> Node
        self.roots = roots              # app -> names directly below sym
        self.truncated = truncated
        self.built = built              # "HH:MM:SS"
        self.variables = sum(1 for n in nodes.values() if n.leaf)


def natural_key(name: str):
    return [int(t) if t.isdigit() else t.lower() for t in re.split(r"(\d+)", name)]


def label_of(name: str) -> str:
    return f"[{name}]" if name.isdigit() else name


def part_matches(part: str, name: str) -> bool:
    """part (lower case) is a substring of the name; array elements 3 also match as "[3]"."""
    return part in name.lower() or (name.isdigit() and part in f"[{name}]")


def path_matches(parts: list, segs) -> bool:
    """True if the last len(parts) names of segs match the parts in order."""
    return len(segs) >= len(parts) and all(part_matches(p, n) for p, n in zip(parts, segs[-len(parts):]))


class SymbolIndex:

    def __init__(self, bus, log=print):
        self.bus, self.log = bus, log
        self._lock = threading.Lock()
        self._snap = None
        self._building = False
        self._error = ""
        self._thread = None
        self.builds = 0                 # finished walks, for tests

    # --- building -------------------------------------------------------------------------------------

    def refresh(self, wait=False) -> bool:
        """Start a walk in the background (wait=True: run it here). False if one is already running."""
        with self._lock:
            if self._building:
                return False
            self._building = True
        if wait:
            self._run()
        else:
            self._thread = threading.Thread(target=self._run, name="index", daemon=True)
            self._thread.start()
        return True

    def wait(self, timeout=30):
        t = self._thread
        if t is not None:
            t.join(timeout)

    def _run(self):
        try:
            snap = self._walk()
            with self._lock:
                self._snap, self._error = snap, ""
            self.log(f"Index: {snap.variables} variables, {len(snap.nodes)} nodes")
        except Exception as e:                       # keep the old index
            with self._lock:
                self._error = str(e)
            self.log(f"Index failed: {e}")
        finally:
            with self._lock:
                self._building = False
                self.builds += 1

    def _walk(self) -> Snapshot:
        nodes, roots, truncated = {}, {}, False
        end = time.monotonic() + INDEX_MAX_SECONDS
        for app in sorted(self.bus.browse(PLC_ROOT), key=natural_key):
            sym = f"{PLC_ROOT}/{app}/sym"
            queue = [(sym, 0)]
            while queue:
                path, depth = queue.pop(0)
                try:
                    names = sorted(self.bus.browse(path), key=natural_key) if depth < INDEX_MAX_DEPTH else []
                except BusError:
                    names = []
                if path == sym:
                    roots[app] = names
                else:
                    segs = tuple(path[len(sym) + 1:].split("/"))
                    nodes[path] = Node(path, app, segs[-1], segs[-1].lower(), not names, path.rsplit("/", 1)[0],
                                       names, segs)
                for name in names:
                    if len(nodes) >= INDEX_MAX_NODES or time.monotonic() > end:
                        truncated = True
                        break
                    queue.append((f"{path}/{name}", depth + 1))
        return Snapshot(nodes, roots, truncated, time.strftime("%H:%M:%S"))

    def status(self) -> dict:
        with self._lock:
            snap, building, error = self._snap, self._building, self._error
        return {"state": "building" if building else ("error" if error and not snap else "ready" if snap else "empty"),
                "variables": snap.variables if snap else 0, "built": snap.built if snap else "",
                "truncated": bool(snap and snap.truncated), "error": error}

    def snapshot(self):
        with self._lock:
            return self._snap

    # --- queries --------------------------------------------------------------------------------------

    def match(self, parts: list):
        """The nodes matched by the LAST of the (lower case) parts; None while there is no index."""
        snap = self.snapshot()
        if snap is None:
            return None
        out = []
        for n in snap.nodes.values():
            with_app = len(parts) > 1 and parts[0] == n.app.lower()
            if path_matches(parts, n.segs) or (with_app and len(n.segs) == len(parts) - 1
                                               and path_matches(parts[1:], n.segs)):
                out.append(n)
        return out

    def suggest(self, text: str) -> list:
        """Completions for the last part of a path query: [{name, insert, folder}], at most SUGGEST_MAX.
        After "G1/" these are the children of every node matched before the slash, otherwise node names
        from anywhere. Names are deduplicated, names that start with the part come first."""
        snap = self.snapshot()
        if snap is None:
            return []
        pieces = text.split("/")
        last = pieces[-1].strip().lower()
        prior = [p.strip().lower() for p in pieces[:-1] if p.strip()]
        found = {}                                   # name -> is a folder
        if not prior:
            if not last:
                return []
            for n in snap.nodes.values():
                if part_matches(last, n.name):
                    found[n.name] = found.get(n.name, False) or not n.leaf
        else:
            parents = [snap.nodes[n.path] for n in self.match(prior)]
            children = [(c, f"{n.path}/{c}") for n in parents for c in n.children]
            if len(prior) == 1:                      # "Application/" lists the top level of that application
                for app, names in snap.roots.items():
                    if prior[0] == app.lower():
                        children += [(c, f"{PLC_ROOT}/{app}/sym/{c}") for c in names]
            for name, path in children:
                if not last or part_matches(last, name):
                    found[name] = found.get(name, False) or not snap.nodes[path].leaf
        def rank(name):
            starts = name.lower().startswith(last) or label_of(name).lower().startswith(last)
            return (0 if starts else 1, natural_key(name))
        names = sorted(found, key=rank)[:SUGGEST_MAX]
        return [{"name": n, "insert": label_of(n), "folder": found[n]} for n in names]
