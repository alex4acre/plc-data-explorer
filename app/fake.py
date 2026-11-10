# SPDX-License-Identifier: MIT

"""A simulated ctrlX Data Layer with the same interface as app.bus.DatalayerBus, for development and tests
on a machine without the Data Layer library (it needs Ubuntu 24.04) and without a ctrlX.

It models a PLC with two applications, as ASSUMED from the ctrlX PLC symbol configuration (not verified on a
device, see the README):
  plc/app/<App>/sym/<POU or GVL>/<variable>                          a variable is a node with a Variant value
  struct / function block instance     a node with child nodes (its own value, the whole struct, is never used)
  array                                reads as an array Variant AND has scalar/struct children "0", "1", ...
  enum                                 an object node {"<EnumType>": "<Name>"}, type schema
                                       types/plc/app/<App>/<EnumType> (a JSON schema listing the names)
Verified on a CORE X3 by a read-only probe. A second application has no "sym" node at all.
"""

import contextlib
import json
import math
import threading
import time

from app.bus import BusError

T0 = time.time()


def _t() -> float:
    return time.time() - T0


class Var:
    """One variable: type (Variant type name), a value or a function giving it, writable by the Data Layer ops,
    and `denied` for a variable that metadata calls writable but the write is refused (a user right)."""

    def __init__(self, type_name, value=None, fn=None, write=True, denied=False, read_type=None):
        self.type, self.value, self.fn, self.write, self.denied = type_name, value, fn, write, denied
        self.read_type = read_type

    def get(self):
        return self.fn() if self.fn else self.value


TYPES = "types/plc/app/Application/"
ENUMS = {"E_Mode": ["Off", "Auto", "Manual", "Error"], "enLibertyZones": ["Infeed", "GoKart_1", "GoKart_2"]}


def enum_var(enum_type: str, name: str) -> Var:
    return Var("flatbuffers", {enum_type: name}, read_type=TYPES + enum_type)


def default_nodes() -> dict:
    s = "plc/app/Application/sym/"
    n = {
        # non-PLC nodes, so the app can show it stays below plc/app
        "plc/admin/state": Var("string", "Running", write=False),
        "framework/metrics/system/cpu-utilisation-percent": Var("float64", 12.5, write=False),
        s + "PLC_PRG/bRun": Var("bool8", True),
        s + "PLC_PRG/bAlarm": Var("bool8", False),
        s + "PLC_PRG/nCounter": Var("uint16", fn=lambda: int(_t() * 2) % 65536, write=False),
        s + "PLC_PRG/rSine": Var("float64", fn=lambda: round(50 + 40 * math.sin(_t() / 2), 3)),
        s + "PLC_PRG/rTemp": Var("float32", 21.5),
        s + "PLC_PRG/sMessage": Var("string", "Ready"),
        s + "PLC_PRG/eMode": enum_var("E_Mode", "Auto"),
        s + "GVL/eZone": enum_var("enLibertyZones", "Infeed"),
        s + "PLC_PRG/nSmall": Var("int8", -5),
        s + "PLC_PRG/nByte": Var("uint8", 200),
        s + "PLC_PRG/nShort": Var("int16", 1200),
        s + "PLC_PRG/nDint": Var("int32", 100000),
        s + "PLC_PRG/nUdint": Var("uint32", 4000000000),
        s + "PLC_PRG/nLint": Var("int64", 9000000000),
        s + "PLC_PRG/nUlint": Var("uint64", 12345678901),

        s + "GVL/bEmergencyStop": Var("bool8", False, denied=True),
        s + "GVL/rSetpoint": Var("float64", 100.0),
        s + "GVL/sRecipe": Var("string", "Standard"),
        s + "GVL/nVersion": Var("uint32", 7, write=False),            # read-only
        s + "GVL/stConfig/nId": Var("int32", 42),
        s + "GVL/stConfig/sName": Var("string", "Line 1"),
        s + "GVL/stConfig/stLimits/rMin": Var("float64", -10.0),
        s + "GVL/stConfig/stLimits/rMax": Var("float64", 10.0),
        s + "GVL/stConfig/stLimits/bEnabled": Var("bool8", True),
        "plc/app/Legacy/diag/running": Var("bool8", True),             # an application without a "sym" node
    }
    n.update(array_nodes(s + "PLC_PRG/aSamples", "int32", [10, 20, 30, 40, 50]))
    n.update(array_nodes(s + "PLC_PRG/aFlags", "bool8", [True, False, True]))
    n.update(array_nodes(s + "GVL/ctrl/POSE", "float32", [0.0] * 8))
    n[s + "GVL/aAxes"] = Var("flatbuffers", write=False)        # array of structs: the node reads as a whole, use the children
    g = s + "G1/"
    n.update({
        g + "nState": Var("int32", 3),
        g + "bHomed": Var("bool8", True),
        g + "GantrySettings/rSpeed": Var("float64", 250.0),
        g + "GantrySettings/nMode": Var("uint16", 2),
        g + "GantrySettings/bEnabled": Var("bool8", False),
        g + "GantrySettings/eZone": enum_var("enLibertyZones", "GoKart_1"),
        g + "GantrySettings/stPid/rKp": Var("float32", 1.5),
        g + "GantrySettings/stPid/rKi": Var("float32", 0.25),
        g + "Drive/rTorque": Var("float32", fn=lambda: round(5 * math.sin(_t()), 3), write=False),
        s + "PRG_G1_Pick/rPos": Var("float64", 12.5),
        s + "PRG_G1_Pick/bBusy": Var("bool8", False),
    })
    n.update(array_nodes(g + "GantrySettings/aLimits", "float32", [-100.0, 100.0, -50.0, 50.0]))
    for i in range(3):
        n[s + f"GVL/aAxes/{i}/rPos"] = Var("float64", fn=lambda i=i: round(10 * i + 5 * math.sin(_t() + i), 3), write=False)
        n[s + f"GVL/aAxes/{i}/bEnabled"] = Var("bool8", i != 2)
        n[s + f"GVL/aAxes/{i}/sName"] = Var("string", f"Axis {i + 1}")
    for i in range(30):                                                 # a longer list, to test scrolling and search
        n[s + f"Diagnostics/nTemp{i:02d}"] = Var("int16", 20 + i)
    return n


def array_nodes(path: str, element: str, values: list) -> dict:
    """An array as the device presents it: the node reads as an array, its elements are children 0, 1, ..."""
    elements = {f"{path}/{i}": Var(element, v) for i, v in enumerate(values)}
    parent = Var("array_" + element, fn=lambda: [elements[f"{path}/{i}"].value for i in range(len(values))], write=False)
    return {path: parent, **elements}


def filler_nodes(count: int = 1600) -> dict:
    """About `count` more variables below sym/G1 (80 children per group), to test browsing and search at the size of a real project."""
    s = "plc/app/Application/sym/G1/"
    n = {}
    for g in range(count // 80):
        for i in range(80):
            n[s + f"Grp{g:02d}/rVal{i:02d}"] = Var("float32", float(i))
    return n


class FakeBus:

    def __init__(self, nodes: dict = None):
        self.lock = threading.RLock()
        self.nodes = nodes if nodes is not None else default_nodes()
        self.tokens = []            # the token of each session, for tests
        self.calls = []             # (operation, address), for tests
        self.browse_delay = 0.0     # seconds per browse, to make a walk take time

    def is_connected(self) -> bool:
        return True

    def close(self):
        pass

    @contextlib.contextmanager
    def session(self, token: str = ""):
        with self.lock:
            self.tokens.append(token)
            yield

    def _children(self, address: str) -> list:
        prefix = address.strip("/") + "/" if address.strip("/") else ""
        return sorted({p[len(prefix):].split("/")[0] for p in self.nodes if p.startswith(prefix)})

    def browse(self, address: str) -> list:
        address = address.strip("/")
        if self.browse_delay:
            time.sleep(self.browse_delay)
        with self.lock:
            self.calls.append(("browse", address))
            children = self._children(address)
            if address in self.nodes and not children:
                return []                       # a plain variable has no children
            if not children:
                raise BusError(f"browse {address}: DL_INVALID_ADDRESS", "DL_INVALID_ADDRESS")
            return children

    def metadata(self, address: str) -> dict:
        with self.lock:
            var = self.nodes.get(address)
            if var is None and not self._children(address):
                raise BusError(f"metadata {address}: DL_INVALID_ADDRESS", "DL_INVALID_ADDRESS")
            leaf = var is not None
            refs = {}
            if leaf:
                refs["readType"] = var.read_type or "types/datalayer/" + var.type.replace("array_", "array-of-")
            return {"nodeClass": "Variable" if leaf else "Folder",
                    "operations": {"read": leaf, "write": leaf and var.write, "create": False, "delete": False,
                                   "browse": True},
                    "description": "", "references": refs}

    def read_schema(self, address: str, token: str = "") -> dict:
        name = address.rsplit("/", 1)[-1]
        if address.startswith(TYPES) and name in ENUMS:
            return {"definitions": {name: {"type": "string", "enum": ENUMS[name]}}, "$ref": "#/definitions/" + name}
        raise BusError(f"read {address}: DL_INVALID_ADDRESS", "DL_INVALID_ADDRESS")

    def read_typed(self, address: str):
        with self.lock:
            self.calls.append(("read", address))
            var = self.nodes.get(address)
            if var is None:
                raise BusError(f"read {address}: DL_INVALID_ADDRESS", "DL_INVALID_ADDRESS")
            return var.type, var.get()

    def read(self, address: str):
        return self.read_typed(address)[1]

    def write(self, address: str, value):
        with self.lock:
            self.calls.append(("write", address))
            var = self.nodes.get(address)
            if var is None:
                raise BusError(f"read {address}: DL_INVALID_ADDRESS", "DL_INVALID_ADDRESS")
            if var.denied or not var.write or var.fn:
                raise BusError(f"write {address}: DL_PERMISSION_DENIED", "DL_PERMISSION_DENIED")
            ok = {"bool8": lambda v: isinstance(v, bool), "string": lambda v: isinstance(v, str),
                  "float32": lambda v: isinstance(v, (int, float)), "float64": lambda v: isinstance(v, (int, float))}
            kind = var.type
            if kind == "flatbuffers":
                good = (isinstance(var.value, dict) and isinstance(value, dict) and list(value) == list(var.value)
                        and value[next(iter(value))] in ENUMS.get(next(iter(value)), []))
                if good:
                    var.value = value
                    return
            elif kind.startswith("array_"):
                good = isinstance(value, list) and len(value) == len(var.value)
                if good and kind != "array_bool8" and kind != "array_string":
                    good = all(isinstance(x, (int, float)) and not isinstance(x, bool) for x in value)
            else:
                good = ok.get(kind, lambda v: isinstance(v, int) and not isinstance(v, bool))(value)
            if not good:
                raise BusError(f"write {address}: DL_TYPE_MISMATCH", "DL_TYPE_MISMATCH")
            var.value = float(value) if kind.startswith("float") else value

    def create(self, address: str, value):
        raise BusError(f"create {address}: DL_UNSUPPORTED", "DL_UNSUPPORTED")

    def remove(self, address: str):
        raise BusError(f"remove {address}: DL_UNSUPPORTED", "DL_UNSUPPORTED")


def make_sync_sample(solution_dir):
    """A PLC Engineering and an I/O Engineering sync set like the ones in the user's backup (2026-11-10), so the
    Project sync window has something to show. Existing files are kept."""
    import json
    import os
    def put(rel, data):
        p = os.path.join(solution_dir, rel)
        if os.path.exists(p):
            return
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "wb") as f:
            f.write(data if isinstance(data, bytes) else json.dumps(data, indent=2).encode())
    for folder, stem, pc in (("plc", "Untitled3", "plc\\Untitled3.project"), ("io", "Untitled1.io", "IO\\Untitled1.io.project")):
        sync = {"IsSynced": True, "SyncMode": 11, "InSyncWithRuntime": True, "MachineName": "SIM-PC",
                "UserName": "SIMUSER", "ProjectCompleteFilename": "C:\\Users\\simuser\\" + pc,
                "ProductProfileName": "ctrlX PLC 4.6.2", "ProductVersionText": "4.6.2"}
        put(f"{folder}/src/{stem}.project", b"simulated project file " + stem.encode())
        put(f"{folder}/src/{stem}.Sync.json", sync)
        put(f"{folder}/src/{stem}.devices.zip", b"PK")
        put(f"{folder}/src/{stem}-AllUsers.zip", b"PK")
        put(f"{folder}/run/LastLoaded.Sync.json", sync)
