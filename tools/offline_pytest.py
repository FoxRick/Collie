"""Run the installed pytest against this checkout with external sockets disabled."""

import runpy
import sys
from pathlib import Path


def offline(event, args):
    if event in ("socket.getaddrinfo", "socket.gethostbyname"):
        host = args[0]
    elif event in ("socket.connect", "socket.sendto") and isinstance(args[1], tuple):
        host = args[1][0]
    else:
        return
    if host not in ("localhost", "127.0.0.1", "::1", None):
        raise OSError("External network disabled in offline tests")


if __name__ == "__main__":
    sys.addaudithook(offline)
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "collie-core"))
    runpy.run_module("pytest", run_name="__main__")
