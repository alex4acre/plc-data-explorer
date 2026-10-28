# SPDX-License-Identifier: MIT

"""A simulated ctrlX Data Layer with the same interface as app.bus.DatalayerBus, for development and tests
on a machine without the Data Layer library (it needs Ubuntu 24.04) and without a ctrlX.

It models a PLC with two applications, as ASSUMED from the ctrlX PLC symbol configuration (not verified on a
device, see the README):
  plc/app/<App>/sym/<POU or GVL>/<variable>                          a variable is a node with a Variant value
  struct members                       are child nodes of the struct node
  array of simple types                is ONE node with an array Variant (array_int32, ...)
  array of structs                     is a node with child nodes "[0]", "[1]", ...
  enum                                 is an integer node
A second application has no "sym" node at all (no symbol configuration).
"""

import contextlib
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

    def __init__(self, type_name, value=None, fn=None, write=True, denied=False):
        self.type, self.value, self.fn, self.write, self.denied = type_name, value, fn, write, denied

    def get(self):
        return self.fn() if self.fn else self.value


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
        s + "PLC_PRG/eMode": Var("int32", 1),          # enum E_Mode: 0 Off, 1 Auto, 2 Manual
        s + "PLC_PRG/nSmall": Var("int8", -5),
        s + "PLC_PRG/nByte": Var("uint8", 200),
        s + "PLC_PRG/nShort": Var("int16", 1200),
        s + "PLC_PRG/nDint": Var("int32", 100000),
        s + "PLC_PRG/nUdint": Var("uint32", 4000000000),
        s + "PLC_PRG/nLint": Var("int64", 9000000000),
        s + "PLC_PRG/nUlint": Var("uint64", 12345678901),
        s + "PLC_PRG/aSamples": Var("array_int32", [10, 20, 30, 40, 50]),
        s + "PLC_PRG/aFlags": Var("array_bool8", [True, False, True]),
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
    for i in range(3):
        n[s + f"GVL/aAxes/[{i}]/rPos"] = Var("float64", fn=lambda i=i: round(10 * i + 5 * math.sin(_t() + i), 3), write=False)
        n[s + f"GVL/aAxes/[{i}]/bEnabled"] = Var("bool8", i != 2)
        n[s + f"GVL/aAxes/[{i}]/sName"] = Var("string", f"Axis {i + 1}")
    for i in range(30):                                                 # a longer list, to test scrolling and search
        n[s + f"Diagnostics/nTemp{i:02d}"] = Var("int16", 20 + i)
    return n


class FakeBus:

    def __init__(self, nodes: dict = None):
        self.lock = threading.RLock()
        self.nodes = nodes if nodes is not None else default_nodes()
        self.tokens = []            # the token of each session, for tests
        self.calls = []             # (operation, address), for tests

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
        with self.lock:
            self.calls.append(("browse", address))
            if address in self.nodes:
                return []                       # a variable has no children
            children = self._children(address)
            if not children:
                raise BusError(f"browse {address}: DL_INVALID_ADDRESS", "DL_INVALID_ADDRESS")
            return children

    def metadata(self, address: str) -> dict:
        with self.lock:
            var = self.nodes.get(address)
            if var is None and not self._children(address):
                raise BusError(f"metadata {address}: DL_INVALID_ADDRESS", "DL_INVALID_ADDRESS")
            leaf = var is not None
            return {"nodeClass": "Variable" if leaf else "Folder",
                    "operations": {"read": leaf, "write": leaf and var.write, "create": False, "delete": False,
                                   "browse": True},
                    "description": "", "references": {}}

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
            if kind.startswith("array_"):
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
