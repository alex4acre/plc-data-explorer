# SPDX-License-Identifier: MIT

"""PLC Data Explorer: Browse, watch and write PLC application variables on the Data Layer

In the snap: UI at https://<ctrlx>/plc-data-explorer, configuration in the app data of the active
configuration (plc-data-explorer/config.json).

Development with a simulated ctrlX:  PLC_DATA_EXPLORER_FAKE=1 python3 -m app.main
                                     -> http://127.0.0.1:12736/plc-data-explorer/?token=dev
"""

import os
import signal
import threading
import time

import app.web
from app.core import Core

SNAP_NAME = "plc-data-explorer"
IN_SNAP = os.environ.get("SNAP_NAME") == SNAP_NAME
TCP_PORT = int(os.environ.get("PLC_DATA_EXPLORER_PORT", "12736"))
SRC = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

__close_app = False


def handler(signum, frame):
    global __close_app
    __close_app = True


def log(message: str):
    print(message, flush=True)


def config_path() -> str:
    if not IN_SNAP:
        return os.environ.get("PLC_DATA_EXPLORER_CONFIG", os.path.join(SRC, "data", "config.json"))
    # the active configuration appears a little after the app starts on boot
    active = os.path.join(os.environ["SNAP_COMMON"], "solutions", "activeConfiguration")
    waited = 0
    while not os.path.isdir(active) and not __close_app:
        if waited % 10 == 0:
            log(f"Waiting for the active configuration {active}")
        time.sleep(1.0)
        waited += 1
    return os.path.join(active, SNAP_NAME, "config.json")


def start_datalayer():
    """(system, bus, index_bus) - the app only reads and writes PLC variables as a client, it publishes no nodes.
    index_bus is a second client of the app's own that never gets a user token: the symbol index is built with
    it in the background (in the snap over the local ipc connection, which needs no login)."""
    if not IN_SNAP and os.environ.get("PLC_DATA_EXPLORER_FAKE"):
        from app.fake import FakeBus
        log("Using a simulated ctrlX (development mode)")
        bus = FakeBus()
        return None, bus, bus
    # outside the snap, e.g. "tcp://boschrexroth:boschrexroth@192.168.1.1?sslport=443" (needs Ubuntu 24.04)
    connection = "ipc://" if IN_SNAP else os.environ.get("DATALAYER_CONNECTION")
    if not connection:
        raise SystemExit("Set PLC_DATA_EXPLORER_FAKE=1 (simulated ctrlX) or DATALAYER_CONNECTION")
    import ctrlxdatalayer
    from app.bus import DatalayerBus
    system = ctrlxdatalayer.system.System("")
    system.start(False)
    return system, DatalayerBus(system, connection), DatalayerBus(system, connection)


def start_webserver():
    if IN_SNAP:
        # the ctrlX reverse proxy forwards /plc-data-explorer to this socket (package-manifest.json, proxyMapping)
        sock_dir = os.path.join(os.environ["SNAP_DATA"], "package-run", SNAP_NAME)
        os.makedirs(sock_dir, exist_ok=True)
        sock_file = os.path.join(sock_dir, "web.sock")
        try:
            os.unlink(sock_file)
        except OSError:
            pass
        server = app.web.UnixSocketServer(sock_file, app.web.RequestHandler)
        log(f"Listening on {sock_file}")
    else:
        server = app.web.TcpServer(("127.0.0.1", TCP_PORT), app.web.RequestHandler)
        log(f"Listening on http://127.0.0.1:{TCP_PORT}{app.web.BASE}/?token=dev")
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def main():
    signal.signal(signal.SIGINT, handler)
    signal.signal(signal.SIGTERM, handler)

    path = config_path()
    if __close_app:
        return
    system, bus, index_bus = start_datalayer()
    if __close_app:
        return
    core = Core(path, bus, log=log, index_bus=index_bus)
    core.start()
    log(f"Configuration: {path}")
    app.web.core = core
    if IN_SNAP:
        app.web.solution_dir = os.path.dirname(os.path.dirname(path))   # .../activeConfiguration
    else:
        app.web.solution_dir = os.environ.get("PLC_DATA_EXPLORER_SOLUTION", os.path.join(SRC, "data", "solution"))
        if os.environ.get("PLC_DATA_EXPLORER_FAKE"):
            from app.fake import make_sync_sample
            make_sync_sample(app.web.solution_dir)
            app.web.fake_webdav = True
    app.web.www_dir = os.path.join(os.environ["SNAP"], "www") if IN_SNAP else os.path.join(SRC, "www")
    server = start_webserver()

    last_check = time.monotonic()
    while not __close_app:
        time.sleep(0.5)
        if time.monotonic() - last_check > 5:
            last_check = time.monotonic()
            core.reload_if_changed()

    server.shutdown()
    server.server_close()
    core.stop()
    for b in {id(bus): bus, id(index_bus): index_bus}.values():
        if hasattr(b, "close"):
            b.close()
    if system is not None:
        system.stop(False)
    log("Stopped")


if __name__ == "__main__":
    main()
