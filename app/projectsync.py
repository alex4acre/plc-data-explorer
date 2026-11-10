# SPDX-License-Identifier: MIT

"""Project sync files of ctrlX PLC Engineering and ctrlX I/O Engineering in the active configuration.

When an engineering tool syncs a project to the controller, it stores it in its app folder of the active
configuration (found in the user's backups, PLC Engineering 4.6.2, 2026-11-10):

    plc/src/<name>.project            the complete project (byte-identical to the file on the PC)
    plc/src/<name>.Sync.json          sync status: IsSynced, InSyncWithRuntime, MachineName, UserName, ...
    plc/src/<name>.libs.zip, .devices.zip, -AllUsers.zip, .Device.Application*.zip
    plc/run/LastLoaded.Sync.json      the same status for the project that was last downloaded (running)
    plc/.__sync_in_progress           written when a sync starts, removed when it finishes
                                      (JSON: start, computername, commandline)

I/O Engineering does the same in io/ (<name> is then e.g. "Untitled1.io": Untitled1.io.project).

The app only reads these files. The page downloads them over the ctrlX solutions WebDAV share
(/solutions/webdav/appdata/<folder>/src/<file>), so ctrlX checks the user's permissions.
"""

import json
import os
import time

TOOLS = (("plc", "PLC Engineering"), ("io", "I/O Engineering"))
MARKER = ".__sync_in_progress"
SYNC_KEYS = ("IsSynced", "InSyncWithRuntime", "MachineName", "UserName", "ProjectCompleteFilename",
             "ProductVersionText", "ProductProfileName")


def _read_json(path):
    """(dict or None, error text or None); a missing file is (None, None)."""
    try:
        with open(path, "r", encoding="utf-8-sig") as f:
            data = json.load(f)
        return (data if isinstance(data, dict) else None), None
    except FileNotFoundError:
        return None, None
    except (OSError, ValueError) as e:
        return None, f"{os.path.basename(path)}: {e}"


def _iso(t):
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(t))


def _pc_name(path):
    """Base name of a Windows path such as C:\\Users\\x\\Untitled3.project."""
    return (path or "").replace("\\", "/").rsplit("/", 1)[-1]


def download_name(project_file):
    """Untitled3.project -> Untitled3_controller.project, Untitled1.io.project -> Untitled1_controller.io.project,
    so the download doesn't replace the user's own file of the same name."""
    stem, dot, rest = project_file.partition(".")
    return f"{stem}_controller{dot}{rest}" if dot else project_file + "_controller"


def tool_status(solution_dir, folder, title):
    base = os.path.join(solution_dir, folder)
    out = {"folder": folder, "tool": title, "present": os.path.isdir(base), "sets": [], "files": [],
           "running": None, "inProgress": None, "errors": []}
    if not out["present"]:
        return out
    src = os.path.join(base, "src")
    try:
        names = sorted(os.listdir(src))
    except FileNotFoundError:
        names = []
    except OSError as e:
        out["errors"].append(f"{folder}/src: {e}")
        names = []
    for n in names:
        p = os.path.join(src, n)
        if os.path.isfile(p):
            st = os.stat(p)
            out["files"].append({"name": n, "size": st.st_size, "modified": _iso(st.st_mtime)})
    files = {f["name"]: f for f in out["files"]}

    # one set per <name>.Sync.json, and a <name>.project without one (older tools, partly copied folders)
    stems = {n[:-len(".Sync.json")] for n in files if n.endswith(".Sync.json")}
    stems |= {n[:-len(".project")] for n in files if n.endswith(".project")}
    for stem in stems:
        sync, err = _read_json(os.path.join(src, stem + ".Sync.json"))
        if err:
            out["errors"].append(err)
        proj = files.get(stem + ".project")
        out["sets"].append({
            "name": stem,
            "project": proj and dict(proj, download=download_name(proj["name"])),
            "sync": {k: sync.get(k) for k in SYNC_KEYS} if sync else None,
            "files": [n for n in files if n == stem or n.startswith(stem + ".") or n.startswith(stem + "-")],
        })
    out["sets"].sort(key=lambda s: (s["project"] or {}).get("modified", ""), reverse=True)

    running, err = _read_json(os.path.join(base, "run", "LastLoaded.Sync.json"))
    if err:
        out["errors"].append(err)
    if running:
        out["running"] = {"project": _pc_name(running.get("ProjectCompleteFilename")),
                          **{k: running.get(k) for k in SYNC_KEYS}}

    marker = os.path.join(base, MARKER)
    if os.path.exists(marker):
        info, _ = _read_json(marker)
        info = info or {}
        out["inProgress"] = {"start": info.get("start") or _iso(os.stat(marker).st_mtime),
                             "computer": info.get("computername")}
    return out


def status(solution_dir):
    """Both tools' sync status; solution_dir is the active configuration folder."""
    return {"tools": [tool_status(solution_dir, folder, title) for folder, title in TOOLS]}
