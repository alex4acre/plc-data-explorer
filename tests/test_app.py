# SPDX-License-Identifier: MIT

"""Unit tests against the simulated ctrlX (no Data Layer library needed):  python3 -m unittest -q"""

import json
import os
import sys
import time
import tempfile
import threading
import unittest
import urllib.error
import urllib.request

import app.web
from unittest import mock

from app import explorer, index
from app.bus import BusError
from app.core import ConfigError, Core
from app.explorer import Explorer, WriteError, convert
from app.fake import FakeBus, default_nodes, filler_nodes, make_sync_sample
from app import projectsync


S = "plc/app/Application/sym/"
API = "/plc-data-explorer/api/v1/"


class ConvertTest(unittest.TestCase):

    def test_ints_are_range_checked(self):
        self.assertEqual(convert("int8", "-128"), -128)
        self.assertEqual(convert("uint8", 255.0), 255)
        self.assertEqual(convert("uint16", "0x10"), 16)
        for type_name, bad in (("int8", 128), ("uint8", -1), ("int16", "40000"), ("uint32", 2**32), ("int64", 2**63)):
            with self.assertRaises(WriteError, msg=f"{type_name} {bad}"):
                convert(type_name, bad)
        for bad in ("abc", "1.5", True, ""):
            with self.assertRaises(WriteError):
                convert("int32", bad)

    def test_floats(self):
        self.assertEqual(convert("float64", "1,5"), 1.5)
        self.assertEqual(convert("float32", 3), 3.0)
        for type_name, bad in (("float64", "x"), ("float64", "nan"), ("float32", 1e39), ("float64", True)):
            with self.assertRaises(WriteError):
                convert(type_name, bad)

    def test_bool_string_array(self):
        self.assertIs(convert("bool8", "TRUE"), True)
        self.assertIs(convert("bool8", 0), False)
        with self.assertRaises(WriteError):
            convert("bool8", "maybe")
        self.assertEqual(convert("string", 12), "12")
        self.assertEqual(convert("array_int16", "[1, 2, 3]"), [1, 2, 3])
        with self.assertRaises(WriteError):
            convert("array_int8", [1, 300])
        with self.assertRaises(WriteError):
            convert("array_int8", "1, 2")
        with self.assertRaises(WriteError):
            convert("flatbuffers", {})


class ExplorerTest(unittest.TestCase):

    def setUp(self):
        self.bus = FakeBus()
        self.ex = Explorer(self.bus)
        self.ex.index.refresh(wait=True)

    def names(self, path):
        return [c["name"] for c in self.ex.children(path)]

    def test_apps_and_missing_sym(self):
        apps = {a["name"]: a for a in self.ex.apps("tok")}
        self.assertEqual(sorted(apps), ["Application", "Legacy"])
        self.assertTrue(apps["Application"]["hasSym"])
        self.assertEqual(apps["Application"]["path"], S.rstrip("/"))
        self.assertFalse(apps["Legacy"]["hasSym"])
        self.assertEqual(self.bus.tokens[-1], "tok")

    def test_browse_is_lazy_and_nested(self):
        self.bus.calls.clear()
        self.assertEqual(self.names(S.rstrip("/")), ["Diagnostics", "G1", "GVL", "PLC_PRG", "PRG_G1_Pick"])
        self.assertNotIn(("browse", S + "GVL/stConfig"), self.bus.calls)
        gvl = {c["name"]: c for c in self.ex.children(S + "GVL")}
        self.assertTrue(gvl["stConfig"]["expandable"])
        self.assertEqual(gvl["stConfig"]["count"], 3)
        self.assertEqual(gvl["aAxes"]["count"], 3)
        self.assertEqual(self.names(S + "GVL/aAxes"), ["0", "1", "2"])
        self.assertEqual([c["label"] for c in self.ex.children(S + "GVL/aAxes")], ["[0]", "[1]", "[2]"])
        self.assertEqual(self.names(S + "GVL/stConfig/stLimits"), ["bEnabled", "rMax", "rMin"])
        leaf = gvl["rSetpoint"]
        self.assertEqual((leaf["type"], leaf["value"], leaf["writable"]), ("float64", 100.0, True))
        self.assertFalse(gvl["nVersion"]["writable"])

    def test_natural_order(self):
        names = self.names(S + "Diagnostics")
        self.assertEqual(names[:3], ["nTemp00", "nTemp01", "nTemp02"])
        self.bus.nodes[S + "Diagnostics/nTemp2"] = self.bus.nodes[S + "Diagnostics/nTemp00"]
        self.assertLess(self.names(S + "Diagnostics").index("nTemp2"), self.names(S + "Diagnostics").index("nTemp10"))

    def test_only_plc_app_is_reachable(self):
        for bad in ("framework/metrics", "plc/admin", "plc/app/../admin", ""):
            with self.assertRaises(WriteError):
                self.ex.children(bad)
        with self.assertRaises(WriteError):
            self.ex.values(["plc/admin/state"])

    def test_values_are_one_batch_with_types(self):
        paths = [S + "PLC_PRG/bRun", S + "PLC_PRG/aSamples", S + "PLC_PRG/nSmall", S + "PLC_PRG/nope"]
        self.bus.tokens.clear()
        out = self.ex.values(paths, "t1")
        self.assertEqual(len(self.bus.tokens), 1)
        self.assertEqual([(v.get("type"), v.get("value")) for v in out[:3]],
                         [("bool8", True), ("array_int32", [10, 20, 30, 40, 50]), ("int8", -5)])
        self.assertIn("DL_INVALID_ADDRESS", out[3]["error"])

    def test_live_values_change(self):
        a = self.ex.values([S + "PLC_PRG/rSine"])[0]["value"]
        self.bus.nodes[S + "PLC_PRG/rSine"].fn = lambda: a + 1
        self.assertEqual(self.ex.values([S + "PLC_PRG/rSine"])[0]["value"], a + 1)

    def test_write_converts_to_the_nodes_type(self):
        r = self.ex.write(S + "PLC_PRG/nShort", "42")
        self.assertEqual((r["type"], r["value"]), ("int16", 42))
        self.assertEqual(self.ex.write(S + "PLC_PRG/rTemp", "3,5")["value"], 3.5)
        self.assertIs(self.ex.write(S + "PLC_PRG/bAlarm", True)["value"], True)
        self.assertEqual(self.ex.write(S + "PLC_PRG/aSamples/2", "7")["value"], 7)
        self.assertEqual(self.ex.values([S + "PLC_PRG/aSamples"])[0]["value"], [10, 20, 7, 40, 50])
        self.assertEqual(self.ex.write(S + "PLC_PRG/sMessage", "Hi")["value"], "Hi")

    def test_write_range_and_bad_input_do_not_reach_the_bus(self):
        for path, bad in (("PLC_PRG/nSmall", 200), ("PLC_PRG/nByte", -1), ("PLC_PRG/nShort", "abc"),
                          ("PLC_PRG/bRun", "maybe")):
            with self.assertRaises(WriteError):
                self.ex.write(S + path, bad)
        self.assertFalse([c for c in self.bus.calls if c[0] == "write"])
        self.assertEqual(self.bus.nodes[S + "PLC_PRG/nSmall"].value, -5)

    def test_read_only_is_rejected(self):
        with self.assertRaises(WriteError) as cm:
            self.ex.write(S + "GVL/nVersion", 8)
        self.assertEqual((cm.exception.code, cm.exception.status), ("READ_ONLY", 403))
        self.assertFalse([c for c in self.bus.calls if c[0] == "write"])

    def test_permission_denied_comes_through(self):
        with self.assertRaises(BusError) as cm:
            self.ex.write(S + "GVL/bEmergencyStop", True)
        self.assertEqual(cm.exception.code, "DL_PERMISSION_DENIED")

    def test_array_is_a_folder_with_element_children(self):
        pose = S + "GVL/ctrl/POSE"
        self.assertEqual(self.names(pose), [str(i) for i in range(8)])
        parent = {c["name"]: c for c in self.ex.children(S + "GVL/ctrl")}["POSE"]
        self.assertTrue(parent["expandable"] and parent["count"] == 8 and "value" not in parent)
        self.assertEqual(self.ex.values([pose])[0]["type"], "array_float32")
        self.assertEqual(self.ex.write(pose + "/3", "1.5")["value"], 1.5)
        self.assertEqual(self.ex.values([pose])[0]["value"][3], 1.5)

    def test_struct_value_is_not_editable(self):
        entry = self.ex.values([S + "GVL/aAxes"])[0]
        self.assertEqual((entry["type"], entry["writable"]), ("object", False))

    def test_enum_is_read_as_a_name_and_written_as_object_json(self):
        e = self.ex.values([S + "GVL/eZone"])[0]
        self.assertEqual((e["type"], e["value"], e["enumType"], e["writable"]),
                         ("enum", "Infeed", "enLibertyZones", True))
        self.assertEqual(e["schema"], "types/plc/app/Application/enLibertyZones")
        self.assertEqual(self.ex.enum_values(e["schema"]), ["Infeed", "GoKart_1", "GoKart_2"])
        n = len(self.bus.calls)
        self.ex.enum_values(e["schema"])                                    # cached per type
        self.assertEqual(self.ex.write(S + "GVL/eZone", "GoKart_2")["value"], "GoKart_2")
        self.assertEqual(self.bus.nodes[S + "GVL/eZone"].value, {"enLibertyZones": "GoKart_2"})
        with self.assertRaises(WriteError) as cm:
            self.ex.write(S + "GVL/eZone", "Nowhere")
        self.assertIn("GoKart_1", str(cm.exception))
        with self.assertRaises(WriteError):
            self.ex.enum_values("types/datalayer/bool8")

    def test_search_at_the_size_of_a_real_project(self):
        nodes = default_nodes()
        nodes.update(filler_nodes(1600))
        bus = FakeBus(nodes)
        ex = Explorer(bus)
        t = time.monotonic()
        r = ex.search("rval07")
        took = time.monotonic() - t
        print(f"search over {len(nodes)} variables: {took:.2f} s, {len(r['results'])} results", file=sys.stderr)
        self.assertEqual(len(r["results"]), 20)
        self.assertFalse(r["truncated"])
        self.assertLess(took, 10)
        self.assertEqual(len(ex.children("plc/app/Application/sym/G1/Grp00")), 80)

    def paths(self, query):
        return [r["path"][len(S):] for r in self.ex.search(query)["results"]]

    def test_path_filter_matches_consecutive_levels(self):
        # the match is the node of the LAST part, whose parent matches the part before
        self.assertEqual(self.paths("G1/GantrySettings"), ["G1/GantrySettings"])
        self.assertEqual(self.paths("g1/settings/stpid"), ["G1/GantrySettings/stPid"])
        self.assertEqual(self.paths("G1/rKp"), [])                  # rKp is a grandchild, not a child, of G1
        self.assertEqual(self.paths("PID/rK"), ["G1/GantrySettings/stPid/rKi", "G1/GantrySettings/stPid/rKp"])
        self.assertEqual(self.paths("zzz/GantrySettings"), [])
        self.assertEqual(self.paths("GantrySettings/zzz"), [])

    def test_path_filter_is_substring_and_case_insensitive(self):
        one = self.paths("g1")
        self.assertIn("G1", one)
        self.assertIn("PRG_G1_Pick", one)                           # any depth, substring
        self.assertEqual(self.paths("GANTRY"), self.paths("gantry"))
        self.assertEqual(self.paths(" /g1/ "), one)                 # empty parts and slashes are ignored
        self.assertEqual(self.paths("g1/rpos"), ["PRG_G1_Pick/rPos"])      # the parent only has to contain "g1"
        self.assertEqual(self.paths("gantrysettings/rpos"), [])

    def test_path_filter_array_elements(self):
        base = "G1/GantrySettings/aLimits/"
        self.assertEqual(self.paths("aLimits/[2]"), [base + "2"])
        self.assertEqual(self.paths("aLimits/2"), [base + "2"])
        self.assertEqual(self.paths("gantry/alimits/[0]"), [base + "0"])
        self.assertEqual(len(self.paths("aLimits/[")), 4)
        self.assertEqual(self.paths("aLimits/[9]"), [])

    def test_path_filter_optional_application_prefix(self):
        self.assertEqual(self.paths("Application/G1/GantrySettings"), ["G1/GantrySettings"])
        self.assertEqual(self.paths("Application/G1"), ["G1", "PRG_G1_Pick"])      # top level only
        self.assertEqual(self.paths("Application/pos"), [])
        self.assertEqual(self.paths("application/gantry"), [])       # ... and the application is exact, not a substring
        self.assertEqual(self.paths("Legacy/G1"), [])                # another application
        self.assertEqual(self.paths("Appl"), [])                     # the application is not a node

    def test_path_filter_result_info(self):
        r = self.ex.search("g1/GantrySettings")
        self.assertEqual((r["total"], r["capped"], r["indexing"]), (1, False, False))
        self.assertFalse(r["results"][0]["leaf"])
        self.assertTrue(self.ex.search("g1/nstate")["results"][0]["leaf"])
        with mock.patch.object(explorer, "SEARCH_MAX_RESULTS", 5):
            r = self.ex.search("n")
        self.assertEqual((len(r["results"]), r["capped"]), (5, True))
        self.assertGreater(r["total"], 5)
        self.assertEqual(self.ex.search("/")["results"], [])

    def test_search(self):
        r = self.ex.search("TEMP")
        paths = [x["path"] for x in r["results"]]
        self.assertIn(S + "PLC_PRG/rTemp", paths)
        self.assertIn(S + "Diagnostics/nTemp29", paths)
        self.assertEqual(len(paths), 31)
        r = self.ex.search("rmax")
        self.assertEqual([x["path"] for x in r["results"]], [S + "GVL/stConfig/stLimits/rMax"])
        self.assertTrue(r["results"][0]["leaf"])
        self.assertEqual(self.ex.search("stconfig")["results"][0]["leaf"], False)
        self.assertEqual(self.ex.search("zzz")["results"], [])
        self.assertEqual(self.ex.search("  ")["results"], [])
        self.assertEqual(self.ex.search("axes")["results"][0]["path"], S + "GVL/aAxes")

    def test_search_uses_the_index_only(self):
        self.bus.calls.clear()
        self.ex.search("gantry")
        self.ex.suggest("g1/")
        self.assertEqual(self.bus.calls, [])                    # no Data Layer call at all

    def test_index_content(self):
        snap = self.ex.index.snapshot()
        n = snap.nodes[S + "G1/GantrySettings/aLimits/2"]
        self.assertEqual((n.name, n.lname, n.leaf, n.parent, n.app), ("2", "2", True, S + "G1/GantrySettings/aLimits", "Application"))
        g = snap.nodes[S + "G1/GantrySettings"]
        self.assertFalse(g.leaf)
        self.assertEqual(g.children, ["aLimits", "bEnabled", "eZone", "nMode", "rSpeed", "stPid"])
        self.assertEqual(snap.roots["Application"][:2], ["Diagnostics", "G1"])
        self.assertEqual(snap.roots["Legacy"], [])               # an application without sym
        self.assertNotIn("plc/admin/state", snap.nodes)
        self.assertEqual(self.ex.index.status()["state"], "ready")
        self.assertGreater(self.ex.index.status()["variables"], 80)

    def test_index_limits(self):
        with mock.patch.object(index, "INDEX_MAX_NODES", 10):
            ex = Explorer(FakeBus())
            ex.index.refresh(wait=True)
        self.assertTrue(ex.search("a")["truncated"])

    def test_refresh_requests_coalesce(self):
        bus = FakeBus()
        bus.browse_delay = 0.002
        ex = Explorer(bus)
        self.assertEqual(ex.search("g1")["indexing"], True)      # no index yet: the search starts one and says so
        self.assertTrue(ex.index.status()["state"] == "building")
        self.assertEqual([ex.start_index(), ex.start_index(), ex.start_index()], [False] * 3)
        ex.index.wait()
        self.assertEqual(ex.index.builds, 1)
        self.assertEqual(ex.index.status()["state"], "ready")
        self.assertFalse(ex.search("g1")["indexing"])
        self.assertTrue(ex.start_index())                        # a later refresh starts a new walk
        ex.index.wait()
        self.assertEqual(ex.index.builds, 2)

    def test_failed_refresh_keeps_the_old_index(self):
        before = self.ex.index.snapshot()
        with mock.patch.object(self.bus, "browse", side_effect=BusError("x", "DL_FAILED")):
            self.ex.index.refresh(wait=True)
        self.assertIs(self.ex.index.snapshot(), before)
        self.assertEqual(self.ex.index.status()["state"], "ready")

    def sug(self, text):
        return [s["name"] for s in self.ex.suggest(text)]

    def test_suggestions_first_part(self):
        names = self.sug("gan")
        self.assertEqual(names, ["GantrySettings"])               # deduplicated, any depth
        self.assertEqual(self.sug("G1")[:2], ["G1", "PRG_G1_Pick"])   # prefix matches first, then the others
        self.assertEqual(self.sug(""), [])
        self.assertEqual(len(self.sug("n")), 20)                  # capped
        one = [s for s in self.ex.suggest("g1") if s["name"] == "G1"][0]
        self.assertTrue(one["folder"])
        self.assertFalse([s for s in self.ex.suggest("nstate") if s["name"] == "nState"][0]["folder"])

    def test_suggestions_after_a_slash_are_children_of_the_matches(self):
        names = self.sug("G1/")
        self.assertIn("GantrySettings", names)
        self.assertIn("rPos", names)                              # a child of PRG_G1_Pick, which also matches "G1"
        self.assertNotIn("rSpeed", names)                         # a grandchild
        self.assertEqual(self.sug("G1/gan"), ["GantrySettings"])
        self.assertEqual(self.sug("g1/GAN"), ["GantrySettings"])
        self.assertEqual(self.sug("g1/zzz"), [])
        self.assertEqual(self.sug("zzz/"), [])

    def test_suggestions_prefix_first_dedupe_and_arrays(self):
        names = self.sug("g1/gantrysettings/")
        self.assertEqual(names[0], "aLimits")
        r = self.sug("g1/gantrysettings/r")
        self.assertEqual(r[0], "rSpeed")                          # prefix match before "stPid..."-style substring ones
        self.assertEqual(self.sug("aLimits/"), ["0", "1", "2", "3"])
        el = self.ex.suggest("aLimits/[1")
        self.assertEqual([(s["name"], s["insert"]) for s in el], [("1", "[1]")])
        self.assertEqual(self.sug("Application/G1/gantry"), ["GantrySettings"])
        self.assertIn("G1", self.sug("Application/"))              # the application as the first part
        self.assertEqual(len(set(self.sug("g1/"))), len(self.sug("g1/")))

    def test_search_at_the_size_of_a_real_project(self):
        nodes = default_nodes()
        nodes.update(filler_nodes(1600))
        bus = FakeBus(nodes)
        ex = Explorer(bus)
        t = time.monotonic()
        ex.index.refresh(wait=True)
        built = time.monotonic() - t
        t = time.monotonic()
        r = ex.search("rval07")
        took = time.monotonic() - t
        print(f"index of {len(nodes)} variables: {built:.2f} s, search {took * 1000:.1f} ms, {len(r['results'])} results", file=sys.stderr)
        self.assertEqual(len(r["results"]), 20)
        self.assertFalse(r["truncated"])
        self.assertLess(took, 0.5)
        self.assertEqual(len(ex.children("plc/app/Application/sym/G1/Grp00")), 80)


class CoreTest(unittest.TestCase):

    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.dir.name, "plc-data-explorer", "config.json")
        self.core = Core(self.path, FakeBus(), log=lambda m: None)

    def tearDown(self):
        self.core.stop()
        self.dir.cleanup()

    def test_defaults_without_a_file(self):
        self.assertEqual(self.core.config["watch"], [])

    def test_watch_list_is_saved_atomically_and_survives_a_restart(self):
        self.core.update_config({"watch": [S + "GVL/rSetpoint", S + "PLC_PRG/bRun", S + "GVL/rSetpoint"]})
        with open(self.path) as f:
            self.assertEqual(json.load(f)["watch"], [{"path": S + "GVL/rSetpoint", "type": "leaf"}, {"path": S + "PLC_PRG/bRun", "type": "leaf"}])
        self.assertFalse(os.path.exists(self.path + ".tmp"))
        again = Core(self.path, FakeBus(), log=lambda m: None)
        self.assertEqual(again.config["watch"], [{"path": S + "GVL/rSetpoint", "type": "leaf"}, {"path": S + "PLC_PRG/bRun", "type": "leaf"}])

    def test_folder_entries_and_old_files(self):
        self.core.update_config({"watch": [{"path": S + "G1/GantrySettings", "type": "folder"}, S + "GVL/rSetpoint",
                                           {"path": S + "G1/GantrySettings", "type": "leaf"}]})
        self.assertEqual(self.core.config["watch"], [{"path": S + "G1/GantrySettings", "type": "folder"},
                                                     {"path": S + "GVL/rSetpoint", "type": "leaf"}])
        with open(self.path, "w") as f:                          # a file written by 1.0.x: plain addresses
            json.dump({"watch": [S + "GVL/rSetpoint"]}, f)
        self.assertTrue(self.core.reload_if_changed())
        self.assertEqual(self.core.config["watch"], [{"path": S + "GVL/rSetpoint", "type": "leaf"}])

    def test_config_lives_in_the_renamed_app_folder(self):
        import app.main
        self.assertEqual(app.main.SNAP_NAME, "plc-data-explorer")
        self.assertEqual(app.web.BASE, "/plc-data-explorer")
        with open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                               "configs", "package-assets", "plc-data-explorer.package-manifest.json")) as f:
            m = json.load(f)
        self.assertEqual(m["configuration"]["appDirectories"][0]["name"], "plc-data-explorer")
        self.assertEqual(m["services"]["proxyMapping"][0]["url"], "/plc-data-explorer")

    def test_bad_values_are_refused(self):
        for bad in ({"watch": [{"path": S + "x", "type": "dir"}]}, {"watch": [{"path": S + "x", "extra": 1}]}, {"watch": "x"}, {"watch": [1]}, {"watch": ["framework/x"]}, {"watch": ["plc/app/../x"]},
                    {"other": 1}, {"watch": ["plc/app/A/sym/x"] * 1 + [f"plc/app/A/sym/{i}" for i in range(250)]}):
            with self.assertRaises(ConfigError):
                self.core.update_config(bad)

    def test_file_replaced_from_outside_is_reloaded(self):
        self.core.update_config({"watch": [S + "GVL/rSetpoint"]})
        with open(self.path, "w") as f:
            json.dump({"watch": [S + "PLC_PRG/bRun"]}, f)
        self.assertTrue(self.core.reload_if_changed())
        self.assertEqual(self.core.config["watch"], [{"path": S + "PLC_PRG/bRun", "type": "leaf"}])
        self.assertFalse(self.core.reload_if_changed())


class ProjectSyncTest(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = self.tmp.name

    def tearDown(self):
        self.tmp.cleanup()

    def put(self, rel, data=b"x"):
        p = os.path.join(self.dir, rel)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "wb") as f:
            f.write(data if isinstance(data, bytes) else json.dumps(data).encode())

    def tool(self, folder):
        return next(t for t in projectsync.status(self.dir)["tools"] if t["folder"] == folder)

    def test_download_name_keeps_the_extension(self):
        self.assertEqual(projectsync.download_name("Untitled3.project"), "Untitled3_controller.project")
        self.assertEqual(projectsync.download_name("Untitled1.io.project"), "Untitled1_controller.io.project")

    def test_finished_sync_of_both_tools(self):
        make_sync_sample(self.dir)
        plc, io = self.tool("plc"), self.tool("io")
        self.assertEqual(plc["sets"][0]["project"]["name"], "Untitled3.project")
        self.assertEqual(plc["sets"][0]["project"]["download"], "Untitled3_controller.project")
        self.assertTrue(plc["sets"][0]["sync"]["InSyncWithRuntime"])
        self.assertEqual(plc["running"]["project"], "Untitled3.project")
        self.assertIsNone(plc["inProgress"])
        self.assertEqual(io["sets"][0]["name"], "Untitled1.io")
        self.assertEqual(io["sets"][0]["project"]["name"], "Untitled1.io.project")
        self.assertIn("Untitled1.io-AllUsers.zip", io["sets"][0]["files"])

    def test_unfinished_sync_without_project(self):
        # the user's first backup (2026-10-14): zips only, no .project, marker left behind, no Sync.json in src
        self.put("plc/src/Skyhook_.devices.zip")
        self.put("plc/src/Skyhook_-AllUsers.zip")
        self.put("plc/.__sync_in_progress", {"start": "2026-10-14T11:39:44", "computername": "JP-C-0003E"})
        plc = self.tool("plc")
        self.assertEqual(plc["sets"], [])
        self.assertEqual(len(plc["files"]), 2)
        self.assertEqual(plc["inProgress"], {"start": "2026-10-14T11:39:44", "computer": "JP-C-0003E"})

    def test_missing_folders_and_broken_json(self):
        self.assertFalse(self.tool("io")["present"])
        self.put("plc/src/A.project")
        self.put("plc/src/A.Sync.json", b"{not json")
        plc = self.tool("plc")
        self.assertIsNone(plc["sets"][0]["sync"])
        self.assertTrue(plc["errors"])


class WebTest(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.dir = tempfile.TemporaryDirectory()
        app.web.core = Core(os.path.join(cls.dir.name, "config.json"), FakeBus(), log=lambda m: None)
        app.web.core.explorer.index.refresh(wait=True)
        app.web.www_dir = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "www")
        app.web.solution_dir = os.path.join(cls.dir.name, "solution")
        app.web.fake_webdav = True
        make_sync_sample(app.web.solution_dir)
        cls.server = app.web.TcpServer(("127.0.0.1", 0), app.web.RequestHandler)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.base = f"http://127.0.0.1:{cls.server.server_address[1]}"
        cls.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        app.web.core.stop()
        cls.dir.cleanup()

    def call(self, method, path, body=None):
        data = None if body is None else json.dumps(body).encode()
        req = urllib.request.Request(self.base + path, data=data, method=method,
                                     headers={"Content-Type": "application/json"})
        try:
            with self.opener.open(req, timeout=5) as r:
                return r.status, json.loads(r.read() or b"null")
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read() or b"null")

    def test_sync_route_and_simulated_webdav(self):
        status, d = self.call("GET", API + "sync")
        self.assertEqual(status, 200)
        self.assertEqual([t["folder"] for t in d["tools"]], ["plc", "io"])
        with self.opener.open(self.base + "/solutions/webdav/appdata/plc/src/Untitled3.project", timeout=5) as r:
            self.assertTrue(r.read().startswith(b"simulated project"))
        for bad in ("plc/src/nope.project", "..%2F..%2Fetc%2Fpasswd"):
            with self.assertRaises(urllib.error.HTTPError):
                self.opener.open(self.base + "/solutions/webdav/appdata/" + bad, timeout=5)

    def test_page_is_served(self):
        with self.opener.open(self.base + "/plc-data-explorer/", timeout=5) as r:
            self.assertIn(b"<title>", r.read())

    def test_static_files_stay_inside_www(self):
        self.assertEqual(self.call("GET", "/plc-data-explorer/../app/web.py")[0], 404)

    def test_config_round_trip(self):
        self.assertEqual(self.call("PATCH", API + "config", {"watch": [S + "GVL/rSetpoint"]}), (200, app.web.core.config))
        self.assertEqual(self.call("GET", API + "config")[1]["watch"], [{"path": S + "GVL/rSetpoint", "type": "leaf"}])
        status, body = self.call("PATCH", API + "config", {"watch": ["x"]})
        self.assertEqual(status, 400)
        self.assertIn("plc/app", body["error"])

    def test_apps_and_children(self):
        apps = self.call("GET", API + "apps")[1]["apps"]
        self.assertEqual([(a["name"], a["hasSym"]) for a in apps], [("Application", True), ("Legacy", False)])
        status, body = self.call("GET", API + "children?path=" + S + "GVL")
        self.assertEqual(status, 200)
        self.assertIn("rSetpoint", [c["name"] for c in body["children"]])
        self.assertEqual(self.call("GET", API + "children?path=framework")[0], 403)

    def test_values_batch_and_write(self):
        status, body = self.call("POST", API + "values", {"paths": [S + "GVL/rSetpoint", S + "PLC_PRG/bRun"]})
        self.assertEqual([v["value"] for v in body["values"]], [100.0, True])
        status, body = self.call("PUT", API + "node?path=" + S + "GVL/rSetpoint", {"value": "12.5"})
        self.assertEqual((status, body["value"]), (200, 12.5))
        status, body = self.call("PUT", API + "node?path=" + S + "PLC_PRG/nSmall", {"value": 500})
        self.assertEqual(status, 400)
        self.assertIn("int8", body["error"])
        self.assertEqual(self.call("PUT", API + "node?path=" + S + "GVL/nVersion", {"value": 1})[1]["code"], "READ_ONLY")
        status, body = self.call("PUT", API + "node?path=" + S + "GVL/bEmergencyStop", {"value": True})
        self.assertEqual((status, body["code"]), (403, "DL_PERMISSION_DENIED"))
        self.assertEqual(self.call("PUT", API + "node?path=plc/app/Application/sym/nope", {"value": 1})[0], 502)

    def test_token_is_passed_to_the_data_layer(self):
        req = urllib.request.Request(self.base + API + "apps", headers={"Authorization": "Bearer abc.def"})
        self.opener.open(req, timeout=5).read()
        self.assertEqual(app.web.core.bus.tokens[-1], "abc.def")

    def test_suggest_and_index_routes(self):
        r = self.call("GET", API + "suggest?q=g1/gan")[1]
        self.assertEqual(r["suggestions"], [{"name": "GantrySettings", "insert": "GantrySettings", "folder": True}])
        self.assertEqual(self.call("GET", API + "index/status")[1]["state"], "ready")
        status = self.call("POST", API + "index/refresh", {})[1]
        self.assertIn(status["state"], ("building", "ready"))
        app.web.core.explorer.index.wait()
        self.assertEqual(self.call("GET", API + "index/status")[1]["state"], "ready")

    def test_search_route(self):
        r = self.call("GET", API + "search?q=setpoint")[1]
        self.assertEqual([x["path"] for x in r["results"]], [S + "GVL/rSetpoint"])

    def test_unknown_route_and_method(self):
        self.assertEqual(self.call("GET", API + "nothing")[0], 404)
        self.assertEqual(self.call("DELETE", API + "state")[0], 405)

    def test_unread_body_does_not_break_the_next_request(self):
        """The ctrlX proxy reuses connections: a body the handler ignored must be drained."""
        import http.client
        conn = http.client.HTTPConnection("127.0.0.1", self.server.server_address[1], timeout=5)
        conn.request("POST", API + "admin/cfg/save", body=b"{}", headers={"Content-Type": "application/json"})
        r = conn.getresponse()
        r.read()
        self.assertEqual(r.status, 204)
        conn.request("GET", API + "state")
        r = conn.getresponse()
        self.assertEqual(r.status, 200)
        self.assertIn("connected", json.loads(r.read()))
        conn.close()


if __name__ == "__main__":
    unittest.main()
