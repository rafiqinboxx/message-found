"""Serve the current owner application on loopback with external networking blocked."""
import argparse
from http.server import ThreadingHTTPServer
from pathlib import Path
import runpy
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT)]
from audience_intelligence.app.web import WebConfig, make_handler


def deny_external(event, args):
    if event == "socket.getaddrinfo":
        address = args[0]
    elif event in {"socket.connect", "socket.sendto", "socket.gethostbyname",
                   "socket.gethostbyaddr", "socket.gethostbyname_ex"}:
        address = args[-1]
        if isinstance(address, tuple):
            address = address[0]
    else:
        return
    if address not in {None, "localhost", "127.0.0.1", "::1"}:
        raise OSError("External networking is disabled in offline mode")


def refuse_provider(*args, **kwargs):
    raise OSError("Provider requests are disabled in offline mode")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", required=True, type=Path)
    parser.add_argument("--port", type=int, default=8126)
    args = parser.parse_args()
    sys.addaudithook(deny_external)
    launcher = ROOT / "artifacts/live_validation/full_product_20260913/serve.py"
    build = runpy.run_path(str(launcher))["build"]
    service = build(args.database.resolve(), credentials=dict.fromkeys(
        ("openai", "x", "youtube"), "offline-placeholder"), opener=refuse_provider)
    print(f"Message Found offline at http://127.0.0.1:{args.port}/login", flush=True)
    with ThreadingHTTPServer(("127.0.0.1", args.port), make_handler(service, WebConfig(False))) as server:
        server.serve_forever()


if __name__ == "__main__":
    main()
