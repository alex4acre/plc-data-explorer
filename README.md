# PLC Data Explorer

(History: versions 1.0.x were called `plc-explorer` / "PLC Explorer"; 1.1.0 is a new app, `plc-data-explorer`, with its own app data folder - nothing is migrated, remove the old app.)

Browse, watch and write PLC application variables on the Data Layer

A ctrlX CORE app (snap, core24, Python 3.12 in the snap). Generated from the ctrlx-app-starter template.

- **Web UI / REST:** `https://<ctrlx>/plc-data-explorer` (sidebar entry "PLC Data Explorer"); REST under `/plc-data-explorer/api/v1`, protected by the ctrlX proxy (bearer token).
- **Data Layer:** client only (no nodes published). Every read and write uses the logged-in user's token (`set_auth_token`), so ctrlX permissions apply.
- **Configuration:** `plc-data-explorer/config.json` in the app data of the active configuration holds the watch list (`{"watch": ["plc/app/Application/sym/GVL/x", ...]}`); saved with ctrlX configurations and backups.

## Use

- Tree: one root per PLC application under `plc/app` (the `sym` level is hidden), then POUs/GVLs, variables, struct members, array elements. Nodes are browsed when expanded. An application without symbols shows "No variables published - add a Symbol configuration in PLC Engineering".
- Values of visible variables refresh every 0.5 s in ONE batched request (`POST /values`); changed values flash. The data type is the tooltip of a value.
- Writing: switch "Write enabled" (off after every reload). Click a value, Enter writes, Esc cancels; booleans are a toggle. The text is converted to the node's own type (bool, int8..uint64 with range check, float32/64, string, arrays as a JSON list); read-only variables (metadata) get no edit field. Errors (bad input, read-only, DL_PERMISSION_DENIED, other Data Layer errors) show under the variable.
- Filter: a path, parts separated by `/` (`G1/Gantry`): each part is a case-insensitive substring of a node name, the parts match consecutive levels, array elements also as `[0]`; an exact application name may come first. The result is the normal tree pruned to the matches (ancestors shown, matched nodes marked and opened one level, deeper folders open on click); up to 200 matches. The index walk is limited to depth 14, 20000 nodes and 120 s.
- Watch list: `+` pins a variable or a folder (POU, struct, FB instance, array), `x` removes it; saved in config.json as `{"path": ..., "type": "leaf"|"folder"}` (older plain-address entries are variables). A pinned folder is a collapsible group (open/closed state kept in the browser) that browses like the tree; closed groups are not polled.
- Search index: the path filter and its suggestions run on an in-memory index of every node below `plc/app/<App>/sym`, built in the background at start-up, on every page load and with the Refresh button (a walk already running is reused; the finished index replaces the old one at once; no periodic rebuild). It is built with a second Data Layer client of the app itself (no user token; in the snap the local ipc connection) and holds names only. Values and writes always use the user's token. Until the first index exists a search says "Indexing...".
- Suggestions (switch next to the filter, on by default, remembered in the browser): while typing, a drop-down offers completions for the last path part (children of the nodes matched before the `/`; node names from anywhere for the first part). Nothing is highlighted at first.
  - Up/Down move the highlight and fill the box with the highlighted item (no slash); the list and the filtered tree stay as they are. Esc then closes the list and restores the text typed before arrowing; a second Esc clears the filter.
  - Enter is the final selection: the filled text (or the typed text if nothing is highlighted) is used, no slash is added (also for folders), the list closes and the tree updates at once. A mouse click does the same.
  - `/` with an item highlighted fills it, appends `/` and shows its children (nothing highlighted); on a leaf it behaves like Enter (leaves have no children, so no slash). Without a highlight `/` is an ordinary character. Tab acts like `/` (on the first item if none is highlighted).
  - Typing after arrowing continues from the filled text: the highlight resets and the suggestions narrow again.

## The real PLC tree (probed read-only on a CORE X3)

Verified:
- `plc/app/Application/sym` holds the POUs/GVLs (G1, GVL, HMI, IO, ...); over 1500 nodes, G1 alone has 80 children.
- Nodes with children are folders: structs and function block instances read as type `object` (the whole struct) and their members are children; the parent value is neither polled nor edited.
- Arrays: the parent reads as an array (`POSE` -> 8 floats, metadata extension `arrayDimensions`) AND has scalar children `0`, `1`, ... The UI shows them as folders with elements labelled `[0]`, `[1]`, each editable on its own; whole arrays are not edited.
- Enums are `object` nodes without children: value `{"<EnumType>": "<Name>"}`, metadata readType/writeType `types/plc/app/Application/<EnumType>`. That type node holds a JSON schema (`definitions.<EnumType>.enum` lists the names). The UI shows the name; with writing on it offers a drop-down (names fetched once per type, `GET /api/v1/enum`). A write sends the same object form as JSON (`write_json_sync`).
- Metadata: `operations.read/write`; leaf types seen: bool8, int8, int32, uint8/16/32/64, float32, float64, string, object (enum).

Still unverified on a device (the fake and `dl_check` follow the above):
- Reading the enum type node through the Python client: the app tries a string/flatbuffers read and falls back to the REST API (`https://localhost/automation/api/v2/nodes/...`) with the caller's token.
- Writing an enum with `write_json_sync` (a local provider can't mimic the PLC's flatbuffers type; covered by unit tests with the fake only).
- 64-bit values above 2^53 lose precision in the browser (JSON numbers).
- The search cache is shared by all users (names only).
- Index walk: breadth first, depth 14, 20000 nodes, 120 s; with 1686 variables the fake needs about 1 s and a search takes milliseconds.
- The app's own Data Layer client builds the index without a user token: over the snap's ipc connection this should see the whole tree, but if that client has fewer rights than a logged-in user the index would miss nodes (not verified on a device).

## Layout

| Path | What |
| --- | --- |
| `app/main.py` | start-up: config path, Data Layer (or the fake), web server (unix socket in the snap, TCP in development) |
| `app/core.py` | configuration file (the watch list) |
| `app/explorer.py` | PLC tree browsing, batched reads, typed write conversion, search |
| `app/index.py` | the symbol index: background walk, path matching, suggestions |
| `app/bus.py` | Data Layer client: browse/metadata/read/write with plain Python values and a per-call user token (flatbuffers as JSON) |
| `app/fake.py` | simulated PLC with two applications, same interface, for development and tests |
| `app/web.py` | REST routes and static files |
| `www/` | the UI (plain HTML/JS/CSS, no build step) |
| `configs/package-assets/plc-data-explorer.package-manifest.json` | proxy mapping, sidebar menu, app data folder, configuration load/save hooks |
| `snap/snapcraft.yaml` | snap definition; `deps` part = third-party libraries only, so code-only rebuilds are fast |
| `deb/` | the ctrlx-datalayer .deb whose `libcomm_datalayer.so` is bundled |

## Develop

    PLC_DATA_EXPLORER_FAKE=1 python3 -m app.main          # http://127.0.0.1:12736/plc-data-explorer/?token=dev
    python3 -m unittest -q                       # unit tests against the fake
    python3 tests/ui/ui_check.py <folder>        # headless Firefox check (see the file for set-up)
    tests/integration/dl_check.py                # real Data Layer library, Ubuntu 24.04 only

## Build and install

    snapcraft pack --build-for=amd64 --use-lxd 2>&1 | tee build.log     # ctrlX COREvirtual
    snapcraft pack --build-for=arm64 --use-lxd 2>&1 | tee build.log     # ctrlX CORE X3/X5/X7

Bump `version` in `snap/snapcraft.yaml` and `pyproject.toml` for every build you install.
Install: ctrlX web UI → Settings → Apps → enable "Allow installation from unknown source" → Install from file.
Logs: `sudo snap logs -f plc-data-explorer` over SSH (app output does not always reach the web Logbook).
