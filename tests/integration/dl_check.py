# SPDX-License-Identifier: MIT

"""Checks app.bus.DatalayerBus and app.explorer against the REAL ctrlX Data Layer library with a local broker
(no ctrlX needed). Needs Ubuntu 24.04 (the library needs GLIBCXX_3.4.31), e.g. an LXD container set up by the
ctrlx-app-starter skill's scripts/dl_container.sh:

    scripts/dl_container.sh check <app folder>

or by hand:  apt install ./ctrlx-datalayer-*.deb;  python3 -m venv v;  v/bin/pip install ctrlx-datalayer ctrlx-fbs
             v/bin/python tests/integration/dl_check.py

The app only is a client, so this test registers a PLC-like tree as a provider (plc/app/Application/sym/...,
as probed on a CORE X3) and browses, reads and writes it through the app's classes.
"""

import os
import sys
import time

import ctrlxdatalayer
from comm.datalayer import NodeClass
from ctrlxdatalayer.metadata_utils import AllowedOperation, MetadataBuilder, ReferenceType
from ctrlxdatalayer.provider_node import ProviderNode, ProviderNodeCallbacks
from ctrlxdatalayer.variant import Result, Variant

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".."))
from app.bus import BusError, DatalayerBus  # noqa: E402
from app.explorer import Explorer, WriteError  # noqa: E402

failures = []
S = "plc/app/Application/sym/"


def check(cond, text):
    print(("ok   " if cond else "FAIL ") + text, flush=True)
    if not cond:
        failures.append(text)


class Node:
    """A provider node: a folder (children given) or a variable of a Variant type."""

    def __init__(self, provider, address, type_name=None, value=None, write=True, denied=False, children=()):
        self.provider, self.address, self.type_name = provider, address, type_name
        self.value, self.write, self.denied, self.children = value, write, denied, list(children)
        self.node = ProviderNode(ProviderNodeCallbacks(self.on_create, self.on_remove, self.on_browse,
                                                       self.on_read, self.on_write, self.on_metadata))
        assert provider.register_node(address, self.node) == Result.OK, address

    def fill(self, v, value):
        t = self.type_name
        if t.startswith("array_"):
            getattr(v, "set_" + t)(list(value))
        elif t == "bool8":
            v.set_bool8(bool(value))
        elif t == "string":
            v.set_string(str(value))
        elif t.startswith("float"):
            getattr(v, "set_" + t)(float(value))
        else:
            getattr(v, "set_" + t)(int(value))

    def on_read(self, userdata, address, data, cb):
        if self.type_name is None:
            cb(Result.UNSUPPORTED, None)
            return
        with Variant() as v:
            self.fill(v, self.value)
            cb(Result.OK, v)

    def on_write(self, userdata, address, data, cb):
        if self.type_name is None or self.denied or not self.write:
            cb(Result.PERMISSION_DENIED, None)
            return
        with Variant() as probe:
            self.fill(probe, self.value)
            if data.get_type() != probe.get_type():
                cb(Result.TYPE_MISMATCH, None)
                return
        self.value = getattr(data, "get_" + self.type_name)()
        if self.type_name.startswith("array_"):
            self.value = list(self.value)
        with Variant() as v:
            self.fill(v, self.value)
            cb(Result.OK, v)

    def on_metadata(self, userdata, address, cb):
        ops = AllowedOperation.READ | AllowedOperation.BROWSE
        if self.type_name and self.write:
            ops |= AllowedOperation.WRITE
        builder = MetadataBuilder(allowed=ops)
        if self.type_name:
            builder.set_node_class(NodeClass.NodeClass.Variable)
            builder.add_reference(ReferenceType.read(), "types/datalayer/" + self.type_name.replace("array_", "array-of-"))
        else:
            builder.set_node_class(NodeClass.NodeClass.Folder)
        cb(Result.OK, builder.build())

    def on_browse(self, userdata, address, cb):
        with Variant() as v:
            v.set_array_string(self.children)
            cb(Result.OK, v)

    def on_create(self, userdata, address, data, cb):
        cb(Result.UNSUPPORTED, None)

    def on_remove(self, userdata, address, cb):
        cb(Result.UNSUPPORTED, None)


def build_tree(provider):
    var = {
        "PLC_PRG/bRun": ("bool8", True), "PLC_PRG/nSmall": ("int8", -5), "PLC_PRG/nByte": ("uint8", 200),
        "PLC_PRG/nShort": ("int16", 1200), "PLC_PRG/nUshort": ("uint16", 65000), "PLC_PRG/nDint": ("int32", 100000),
        "PLC_PRG/nUdint": ("uint32", 4000000000), "PLC_PRG/nLint": ("int64", 9000000000),
        "PLC_PRG/nUlint": ("uint64", 12345678901), "PLC_PRG/rTemp": ("float32", 21.5),
        "PLC_PRG/rSine": ("float64", 50.25), "PLC_PRG/sMessage": ("string", "Ready"),
        "PLC_PRG/aSamples": ("array_int32", [10, 20, 30]),
        "GVL/stConfig/nId": ("int32", 42), "GVL/stConfig/sName": ("string", "Line 1"),
    }
    folders = {"": ["GVL", "PLC_PRG"], "GVL": ["nVersion", "bStop", "stConfig"], "GVL/stConfig": ["nId", "sName"],
               "PLC_PRG": sorted(k.split("/")[1] for k in var if k.startswith("PLC_PRG/"))}
    nodes = ["plc/app/Application/sym", *(S + f for f in folders if f)]
    keep = [Node(provider, "plc/app/Application/sym", children=folders[""]),
            Node(provider, "plc/app/Legacy/diag", children=[]),
            Node(provider, "plc/app/Legacy", children=["diag"]),
            Node(provider, "plc/app/Application", children=["sym"])]
    for f, kids in folders.items():
        if f:
            keep.append(Node(provider, S + f, children=kids))
    for k, (t, v) in var.items():
        keep.append(Node(provider, S + k, t, v))
    # an array as the device presents it: reads as an array AND has children 0, 1, 2
    keep[-len(var) + list(var).index("PLC_PRG/aSamples")].children = ["0", "1", "2"]
    for i, v in enumerate([10, 20, 30]):
        keep.append(Node(provider, S + f"PLC_PRG/aSamples/{i}", "int32", v))
    keep.append(Node(provider, S + "GVL/nVersion", "uint32", 7, write=False))
    keep.append(Node(provider, S + "GVL/bStop", "bool8", False, denied=True))
    return keep


def expect_error(fn, exc, text, needle=""):
    try:
        fn()
    except exc as e:
        check(needle in str(e) or needle in getattr(e, "code", ""), f"{text} ({e})")
        return
    check(False, text)


# Enums ({"<EnumType>": "<Name>"} flatbuffers objects written with write_json_sync) can't be mimicked by a local
# provider without the PLC's type files, so their conversion is covered by the unit tests only.


def main():
    system = ctrlxdatalayer.system.System("")
    system.start(True)                         # with a broker: this is the local Data Layer
    provider = system.factory().create_provider("ipc://")
    check(provider.start() == ctrlxdatalayer.variant.Result.OK, "provider started with a local broker")
    keep = build_tree(provider)
    bus = DatalayerBus(system, "ipc://")
    index_bus = DatalayerBus(system, "ipc://")          # the app's own second client for the background index (no user token)
    ex = Explorer(bus, index_bus)
    time.sleep(0.5)
    try:
        check(bus.is_connected(), "client connected")
        apps = {a["name"]: a for a in ex.apps()}
        check(sorted(apps) == ["Application", "Legacy"] and apps["Application"]["hasSym"] and not apps["Legacy"]["hasSym"],
              f"apps -> {apps}")
        top = [c["name"] for c in ex.children(S.rstrip("/"))]
        check(top == ["GVL", "PLC_PRG"], f"browse sym -> {top}")
        cfg = {c["name"]: c for c in ex.children(S + "GVL")}
        check(cfg["stConfig"]["expandable"] and cfg["stConfig"]["count"] == 2, "struct node is expandable with a count")
        check(cfg["nVersion"]["writable"] is False and cfg["bStop"]["writable"] is True, "writable flags from metadata")

        prg = {c["name"]: c for c in ex.children(S + "PLC_PRG")}
        check(prg["aSamples"]["expandable"] and prg["aSamples"]["count"] == 3 and "value" not in prg["aSamples"],
              "array node with children is a folder")
        elems = ex.children(S + "PLC_PRG/aSamples")
        check([(e["label"], e["type"], e["value"]) for e in elems] == [("[0]", "int32", 10), ("[1]", "int32", 20), ("[2]", "int32", 30)],
              "array elements are scalar children")
        check(ex.write(S + "PLC_PRG/aSamples/1", "25")["value"] == 25, "write one array element")
        ex.write(S + "PLC_PRG/aSamples/1", "20")

        # typed reads, all in one batch
        kinds = {"bRun": ("bool8", True), "nSmall": ("int8", -5), "nByte": ("uint8", 200), "nShort": ("int16", 1200),
                 "nUshort": ("uint16", 65000), "nDint": ("int32", 100000), "nUdint": ("uint32", 4000000000),
                 "nLint": ("int64", 9000000000), "nUlint": ("uint64", 12345678901), "rTemp": ("float32", 21.5),
                 "rSine": ("float64", 50.25), "sMessage": ("string", "Ready"), "aSamples": ("array_int32", [10, 20, 30])}  # a whole array still reads
        got = {v["path"].rsplit("/", 1)[1]: v for v in ex.values([S + "PLC_PRG/" + n for n in kinds] + [S + "PLC_PRG/nope"])}
        for name, (t, value) in kinds.items():
            check((got[name].get("type"), got[name].get("value")) == (t, value), f"read {name} -> {got[name]}")
        check("error" in got["nope"], f"missing variable reports an error ({got['nope'].get('error')})")

        # typed writes with conversion from UI text
        for name, text, expected in (("bRun", "false", False), ("nSmall", "-128", -128), ("nByte", "255", 255),
                                     ("nShort", "-1200", -1200), ("nUshort", "1", 1), ("nDint", "-5", -5),
                                     ("nUdint", "4294967295", 4294967295), ("nLint", "-9000000000", -9000000000),
                                     ("nUlint", "18446744073709551615", 18446744073709551615),
                                     ("rTemp", "3.5", 3.5), ("rSine", "1.25", 1.25), ("sMessage", "Hello", "Hello"),
                                     ):
            r = ex.write(S + "PLC_PRG/" + name, text)
            check(r["value"] == expected and ex.values([S + "PLC_PRG/" + name])[0]["value"] == expected, f"write {name} {text}")
        expect_error(lambda: ex.write(S + "PLC_PRG/nSmall", "128"), WriteError, "int8 out of range is refused", "int8")
        expect_error(lambda: ex.write(S + "PLC_PRG/nByte", "-1"), WriteError, "uint8 negative is refused", "uint8")
        expect_error(lambda: ex.write(S + "GVL/nVersion", "1"), WriteError, "read-only is refused", "read-only")
        expect_error(lambda: ex.write(S + "GVL/bStop", "true"), BusError, "permission denied comes through", "PERMISSION_DENIED")
        expect_error(lambda: ex.write(S + "PLC_PRG/nope", "1"), BusError, "write to a missing node fails", "")

        check(ex.search("nid")["indexing"] is True, "no index yet: the search starts one")
        ex.index.wait()
        st = ex.index.status()
        check(st["state"] == "ready" and st["variables"] >= 17, f"index built with the app's own client -> {st}")
        found = [r["path"] for r in ex.search("NID")["results"]]
        check(found == [S + "GVL/stConfig/nId"], f"search -> {found}")
        check([x["name"] for x in ex.suggest("gvl/stc")] == ["stConfig"], "suggestions from the index")
    finally:
        bus.close()
        index_bus.close()
        provider.stop()
        provider.close()
        system.stop(True)
    print("FAILED: " + "; ".join(failures) if failures else "ALL OK", flush=True)
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
