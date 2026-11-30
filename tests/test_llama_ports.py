import socket

from backend.services import llama


def _listening_socket() -> tuple[socket.socket, int]:
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.bind(("127.0.0.1", 0))
    s.listen(1)
    return s, int(s.getsockname()[1])


def test_port_bindable_rejects_port_in_use():
    s, port = _listening_socket()
    try:
        assert llama._port_bindable("127.0.0.1", port) is False
    finally:
        s.close()


def test_choose_port_skips_occupied_preferred():
    s, port = _listening_socket()
    try:
        chosen = llama._choose_port(port)
    finally:
        s.close()
    assert chosen is not None
    assert chosen != port
