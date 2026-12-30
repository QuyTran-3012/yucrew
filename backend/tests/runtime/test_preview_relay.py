from pathlib import Path

import pytest


def test_relay_rejects_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from aegisflow.runtime.docker import Docker
    from aegisflow.runtime.preview_relay import PreviewRelay

    monkeypatch.setattr("os.getuid", lambda: 0)
    with pytest.raises(ValueError):
        PreviewRelay(Docker("test"), "network", "target", 80, tmp_path, {})


def test_relay_reaches_internal_server_and_closes(docker, image: str, tmp_path: Path) -> None:
    import socket
    import time
    from uuid import uuid4

    from aegisflow.runtime.network import NetworkPool
    from aegisflow.runtime.preview_relay import PreviewRelay

    name = "test-" + uuid4().hex
    NetworkPool().create(docker, name, internal=True, labels={"network": name})
    docker.run(
        "run",
        "--pull",
        "never",
        "-d",
        "--name",
        name + "-server",
        *docker.labels(role="test-server", network=name),
        "--network",
        name,
        image,
        "python",
        "-u",
        "-c",
        "from http.server import HTTPServer,BaseHTTPRequestHandler\n"
        "class H(BaseHTTPRequestHandler):\n"
        " def do_GET(self):\n  self.send_response(200); self.end_headers(); self.wfile.write(b'ok')\n"
        "HTTPServer(('',8080),H).serve_forever()",
    )
    relay = PreviewRelay(docker, name, name + "-server", 8080, tmp_path, {"network": name})
    try:
        relay.start()
        relay.start()
        deadline = time.monotonic() + 5
        response = b""
        while time.monotonic() < deadline:
            with socket.socket(socket.AF_UNIX) as client:
                client.settimeout(2)
                client.connect(str(relay.socket_path))
                client.sendall(b"GET / HTTP/1.0\r\nHost: server\r\n\r\n")
                while chunk := client.recv(4096):
                    response += chunk
            if b"ok" in response:
                break
            time.sleep(0.05)
        assert b"200 OK" in response and response.endswith(b"ok")
        assert relay.socket_path.stat().st_mode & 0o777 == 0o600
        assert relay.socket_path.stat().st_uid == __import__("os").getuid()
    finally:
        relay.close()
        relay.close()
    assert not relay.socket_path.exists()
