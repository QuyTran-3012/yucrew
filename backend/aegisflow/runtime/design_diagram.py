"""Pure candidate shaping and output checks for system design diagrams."""

from __future__ import annotations

import json
import re
import subprocess
import threading
import time
import uuid
from collections.abc import Callable
from html.parser import HTMLParser
from typing import Literal
from urllib.parse import urlsplit

from aegisflow.contracts.artifacts import SystemDesign
from aegisflow.runtime.docker import Docker, DockerError

FRAME_CSP = (
    "default-src 'none'; "  # Deny every resource category unless explicitly opened below.
    "script-src 'none'; "  # The rendered diagram is static and needs no executable content.
    "style-src 'unsafe-inline'; "  # Keep the self-contained diagram styles working.
    "img-src data:; font-src data:; "  # Permit only embedded images and fonts.
    "connect-src 'none'; "  # Block fetch, WebSocket, EventSource and other connections.
    "frame-src 'none'; "  # Prevent nested frames from loading content.
    "object-src 'none'; "  # Disable plugins and embedded documents.
    "base-uri 'none'; "  # Prevent a base element from changing relative URL resolution.
    "form-action 'none'; "  # Prevent form submissions.
    "navigate-to 'none'"  # Block document navigation where the browser supports this directive.
)
# An empty sandbox blocks scripts, navigation, popups, downloads and same-origin access.
FRAME_SANDBOX = ""
DiagramLanguage = Literal["vi", "en"]


def _language(value: str) -> DiagramLanguage:
    if value == "vi":
        return "vi"
    if value == "en":
        return "en"
    raise ValueError("language must be 'vi' or 'en'")


class DiagramError(Exception):
    """A stable diagram rendering failure code."""

    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


def _json_bytes(value: object) -> bytes:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


_BIDI_CONTROLS = re.compile("[\\u061c\\u200e\\u200f\\u202a-\\u202e\\u2066-\\u2069]")


def _drawing_text(value: str) -> str:
    """Remove directional controls that can reorder labels in the viewer."""
    return _BIDI_CONTROLS.sub("", value)


def to_candidates(
    design: SystemDesign, *, language: str = "en"
) -> dict[Literal["architecture", "erd"], bytes]:
    """Convert validated design text to Archify native JSON candidates."""
    selected_language = _language(language)
    result: dict[Literal["architecture", "erd"], bytes] = {}
    if design.components:
        result["architecture"] = _json_bytes(
            {
                "schema_version": 1,
                "diagram_type": "architecture",
                "meta": {
                    "title": "System architecture",
                    "output": "diagram.html",
                    "feedback_links": False,
                    "locale": selected_language,
                },
                "layout": {"mode": "auto"},
                "components": [
                    {
                        "id": component.id,
                        "type": "service",
                        "label": _drawing_text(component.name),
                        "detail": _drawing_text(component.responsibility),
                    }
                    for component in design.components
                ],
                "connections": [
                    {
                        "id": connection.id,
                        "from": connection.source,
                        "to": connection.target,
                        "label": _drawing_text(connection.description),
                    }
                    for connection in design.connections
                ],
            }
        )
    if design.data:
        result["erd"] = _json_bytes(
            {
                "schema_version": 1,
                "diagram_type": "erd",
                "meta": {
                    "title": "Data model",
                    "output": "diagram.html",
                    "feedback_links": False,
                    "locale": selected_language,
                },
                "entities": [
                    {
                        "id": table.id,
                        "label": _drawing_text(table.name),
                        "attributes": [
                            {
                                "name": _drawing_text(field.name),
                                "type": _drawing_text(field.type),
                                **({"key": "pk"} if field.key else {}),
                            }
                            for field in table.fields
                        ],
                    }
                    for table in design.data
                ],
                "relationships": [
                    {
                        "id": relation.id,
                        "from": table.id,
                        "to": relation.table,
                        "label": _drawing_text(relation.description),
                        "fromCardinality": "many",
                        "toCardinality": "one",
                    }
                    for table in design.data
                    for relation in table.relations
                ],
            }
        )
    return result


_CSS_URL = re.compile(r"url\(\s*(['\"]?)(.*?)\1\s*\)", re.IGNORECASE | re.DOTALL)
_CSS_IMPORT = re.compile(r"@import\s+(?:url\(\s*)?(['\"])(.*?)\1", re.IGNORECASE | re.DOTALL)
_FETCH_TARGET = re.compile(r"\bfetch\s*\(\s*(['\"])(.*?)\1", re.IGNORECASE | re.DOTALL)


def _external_reference(value: str, *, allow_data: bool = False) -> bool:
    target = value.strip().replace("\\", "/")
    if not target or target.startswith(("#", "/")) and not target.startswith("//"):
        return False
    parsed = urlsplit(target)
    if parsed.scheme:
        return not (allow_data and parsed.scheme.casefold() == "data")
    return target.startswith("//") or bool(parsed.netloc)


class _HTMLGuard(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.rejected = False
        self._text_mode: str | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        folded = tag.casefold()
        values = {key.casefold(): value or "" for key, value in attrs}
        if folded in {"form", "base"}:
            self.rejected = True
        if folded == "meta" and values.get("http-equiv", "").strip().casefold() == "refresh":
            self.rejected = True
        for key in ("src", "href", "action", "formaction", "poster", "xlink:href"):
            if key in values and _external_reference(values[key], allow_data=(key == "src")):
                self.rejected = True
        if any(
            _external_reference(match.group(2), allow_data=True)
            for match in _CSS_URL.finditer(values.get("style", ""))
        ):
            self.rejected = True
        if folded in {"script", "style"}:
            self._text_mode = folded

    def handle_endtag(self, tag: str) -> None:
        if tag.casefold() == self._text_mode:
            self._text_mode = None

    def handle_data(self, data: str) -> None:
        if self._text_mode == "style":
            self.rejected |= any(
                _external_reference(match.group(2), allow_data=True) for match in _CSS_URL.finditer(data)
            )
            self.rejected |= any(_external_reference(match.group(2)) for match in _CSS_IMPORT.finditer(data))
        elif self._text_mode == "script":
            self.rejected |= any(
                _external_reference(match.group(2)) for match in _FETCH_TARGET.finditer(data)
            )


def check_html(raw: bytes) -> bytes:
    """Reject active HTML references that could escape the isolated frame."""
    if len(raw) > 2 * 1024 * 1024:
        raise DiagramError("diagram_too_large")
    try:
        text = raw.decode("utf-8")
        guard = _HTMLGuard()
        guard.feed(text)
        guard.close()
    except (UnicodeDecodeError, ValueError):
        raise DiagramError("diagram_failed") from None
    if guard.rejected:
        raise DiagramError("diagram_failed")
    return raw


def _remove_late(docker: Docker, name: str) -> None:
    """Hết giờ ở client không có nghĩa Docker không tạo hộp: chờ ngắn và xóa hộp đến muộn."""
    until = time.monotonic() + 2
    while time.monotonic() < until:
        try:
            listed = docker.run("ps", "-aq", "--filter", f"name=^{name}$", timeout=0.5, check=False)
            if listed.stdout.strip():
                docker.run("rm", "-f", name, timeout=5, check=False)
                return
        except DockerError:
            pass
        time.sleep(0.1)


def render(
    docker: Docker,
    image: str,
    candidate: bytes,
    *,
    deadline: float,
    stop: Callable[[], bool],
) -> bytes:
    """Render one candidate in a short lived, networkless container."""
    name = "aegisflow-diagram-" + uuid.uuid4().hex
    created = False
    finished = threading.Event()
    cancelled = threading.Event()
    removed = threading.Event()
    monitor: threading.Thread | None = None
    timeout = max(0.001, min(20.0, deadline - time.monotonic()))
    argv = (
        "create",
        "--interactive",
        "--name",
        name,
        *docker.labels(diagram="render"),
        "--network",
        "none",
        "--read-only",
        "--cap-drop",
        "ALL",
        "--security-opt",
        "no-new-privileges",
        "--memory",
        "128m",
        "--cpus",
        "0.5",
        "--pids-limit",
        "32",
        "--tmpfs",
        "/tmp:rw,noexec,nosuid,size=8m",
        "--user",
        "10001:10001",
        "--pull",
        "never",
        image,
    )
    try:
        if stop() or time.monotonic() >= deadline:
            raise DiagramError("diagram_timeout")
        try:
            creation = docker.run(*argv, timeout=timeout, check=False)
        except DockerError as exc:
            if exc.code == "docker_timeout":
                _remove_late(docker, name)
            raise
        if creation.returncode:
            raise DiagramError("diagram_image_missing")
        created = True

        def watch_stop() -> None:
            while not finished.wait(0.1):
                if stop():
                    cancelled.set()
                    try:
                        result = docker.run("rm", "-f", name, timeout=5, check=False)
                        if result.returncode == 0:
                            removed.set()
                    except (DockerError, OSError, subprocess.TimeoutExpired):
                        pass
                    return

        monitor = threading.Thread(target=watch_stop, daemon=True)
        monitor.start()
        if stop() or time.monotonic() >= deadline:
            raise DiagramError("diagram_timeout")
        result = docker.run_capped(
            "start",
            "--attach",
            "--interactive",
            name,
            stdin=candidate,
            timeout=max(0.001, min(20.0, deadline - time.monotonic())),
            check=False,
            output_cap=2 * 1024 * 1024,
        )
        if cancelled.is_set() or stop() or time.monotonic() >= deadline:
            raise DiagramError("diagram_timeout")
        if result.returncode:
            if result.stdout == b"diagram_too_large":
                raise DiagramError("diagram_too_large")
            raise DiagramError("diagram_failed")
        if len(result.stdout) > 2 * 1024 * 1024 or b"\x00AF_OUTPUT_CLIPPED\x00" in result.stdout:
            raise DiagramError("diagram_too_large")
        return check_html(result.stdout)
    except DockerError as exc:
        if exc.code == "docker_timeout":
            raise DiagramError("diagram_timeout") from None
        if not created:
            raise DiagramError("diagram_image_missing") from None
        raise DiagramError("diagram_failed") from None
    except (OSError, subprocess.TimeoutExpired):
        raise DiagramError("diagram_failed") from None
    finally:
        finished.set()
        if monitor is not None:
            monitor.join()
        if created:
            try:
                result = (
                    docker.run("rm", "-f", name, timeout=5, check=False) if not removed.is_set() else None
                )
                if result is not None and result.returncode:
                    raise DiagramError("diagram_failed")
            except (DockerError, OSError, subprocess.TimeoutExpired):
                raise DiagramError("diagram_failed") from None
