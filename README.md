# PLC Explorer

Browse, watch and write PLC application variables on the Data Layer

A ctrlX CORE app (snap, core24, Python 3.12 in the snap). Generated from the ctrlx-app-starter template.

- **Web UI / REST:** `https://<ctrlx>/plc-explorer` (sidebar entry "PLC Explorer"); REST under `/plc-explorer/api/v1`, protected by the ctrlX proxy (bearer token).
- **Data Layer:** client only (no nodes published). Every read and write uses the logged-in user's token (`set_auth_token`), so ctrlX permissions apply.
- **Configuration:** `plc-explorer/config.json` in the app data of the active configuration holds the watch list (`{"watch": ["plc/app/Application/sym/GVL/x", ...]}`); saved with ctrlX configurations and backups.

## Use

- Tree: one root per PLC application under `plc/app` (the `sym` level is hidden), then POUs/GVLs, variables, struct members, array elements. Nodes are browsed when expanded. An application without symbols shows "No variables published - add a Symbol configuration in PLC Engineering".
- Values of visible variables refresh every 0.5 s in ONE batched request (`POST /values`); changed values flash. The data type is the tooltip of a value.
- Writing: switch "Write enabled" (off after every reload). Click a value, Enter writes, Esc cancels; booleans are a toggle. The text is converted to the node's own type (bool, int8..uint64 with range check, float32/64, string, arrays as a JSON list); read-only variables (metadata) get no edit field. Errors (bad input, read-only, DL_PERMISSION_DENIED, other Data Layer errors) show under the variable.
- Filter: case-insensitive name search over the whole symbol tree. The backend walks the tree breadth first (depth 12, 5000 nodes, 20 s per application) and caches the walk for 30 s; results are a flat list, click reveals the variable in the tree.
- Watch list: `+` pins a variable, `x` removes it; saved in config.json.

## What is assumed about the real PLC tree (not verified on a controller)

Documented: PLC symbols are published below `plc/app/<Application>/sym/` when a symbol configuration exists (the SDK only mentions `plc/app/Appl/...` addresses in its OPC UA mapping docs); Data Layer nodes carry a Variant value and metadata with allowed operations; arrays of simple types are Variant arrays (`array_int32`, ...).

Assumed (the fake and the dl_check follow these; check them on a device):
- POUs/GVLs are child nodes of `sym`, variables are child nodes of those, struct members child nodes of the struct node.
- An array of simple types is one node with an array Variant (shown as `[1, 2, 3]`, edited as a JSON list of the same length).
- An array of structs is a node with children named `[0]`, `[1]`, ... (the app shows any node with children as expandable, so other naming works too).
- An enum is an integer node (the value is shown as a number, no enumeration names).
- A variable has no children (browse is empty or fails); a struct node has children and no value.
- A node's allowed write operation in metadata means writable; the write can still be refused with DL_PERMISSION_DENIED.
- Structs/other flatbuffers values read as JSON objects are shown but not editable.
- 64-bit values above 2^53 lose precision in the browser (JSON numbers).
- The search cache is shared by all users (it holds only names, but a user without browse rights on a node could see its name from another user's walk).

## Layout

| Path | What |
| --- | --- |
| `app/main.py` | start-up: config path, Data Layer (or the fake), web server (unix socket in the snap, TCP in development) |
| `app/core.py` | configuration file (the watch list) |
| `app/explorer.py` | PLC tree browsing, batched reads, typed write conversion, search |
| `app/bus.py` | Data Layer client: browse/metadata/read/write with plain Python values and a per-call user token (flatbuffers as JSON) |
| `app/fake.py` | simulated PLC with two applications, same interface, for development and tests |
| `app/web.py` | REST routes and static files |
| `www/` | the UI (plain HTML/JS/CSS, no build step) |
| `configs/package-assets/plc-explorer.package-manifest.json` | proxy mapping, sidebar menu, app data folder, configuration load/save hooks |
| `snap/snapcraft.yaml` | snap definition; `deps` part = third-party libraries only, so code-only rebuilds are fast |
| `deb/` | the ctrlx-datalayer .deb whose `libcomm_datalayer.so` is bundled |

## Develop

    PLC_EXPLORER_FAKE=1 python3 -m app.main          # http://127.0.0.1:12736/plc-explorer/?token=dev
    python3 -m unittest -q                       # unit tests against the fake
    python3 tests/ui/ui_check.py <folder>        # headless Firefox check (see the file for set-up)
    tests/integration/dl_check.py                # real Data Layer library, Ubuntu 24.04 only

## Build and install

    snapcraft pack --build-for=amd64 --use-lxd 2>&1 | tee build.log     # ctrlX COREvirtual
    snapcraft pack --build-for=arm64 --use-lxd 2>&1 | tee build.log     # ctrlX CORE X3/X5/X7

Bump `version` in `snap/snapcraft.yaml` and `pyproject.toml` for every build you install.
Install: ctrlX web UI → Settings → Apps → enable "Allow installation from unknown source" → Install from file.
Logs: `sudo snap logs -f plc-explorer` over SSH (app output does not always reach the web Logbook).
