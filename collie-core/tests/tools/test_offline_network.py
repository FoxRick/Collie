"""Check the offline pytest audit hook without making real network requests."""

import runpy
from pathlib import Path

import pytest

guard = runpy.run_path(str(Path(__file__).resolve().parents[3] / "tools" / "offline_pytest.py"))[
    "offline"
]


@pytest.mark.parametrize(
    ("event", "args"),
    [
        ("socket.getaddrinfo", ("example.invalid", 443)),
        ("socket.gethostbyname", ("example.invalid",)),
        ("socket.connect", (None, ("192.0.2.1", 443))),
        ("socket.sendto", (None, ("2001:db8::1", 443, 0, 0))),
    ],
)
def test_external_network_is_blocked(event, args):
    with pytest.raises(OSError, match="External network disabled"):
        guard(event, args)


def test_local_sockets_remain_available():
    guard("socket.getaddrinfo", ("localhost", 80))
    guard("socket.connect", (None, ("127.0.0.1", 80)))
    guard("socket.sendto", (None, ("::1", 80, 0, 0)))
    guard("socket.connect", (None, "local-ipc"))
