from __future__ import annotations

import shutil
import struct
import subprocess
import zlib
from collections.abc import Sequence
from pathlib import Path

import pytest

from aegisflow.design.browser_image import BrowserImage, BrowserTools, browser_image
from aegisflow.design.errors import DesignRejected
from aegisflow.design.pixels import compare_pixels, within
from aegisflow.runtime.docker import Docker


def png(width: int, height: int, pixel: tuple[int, int, int, int]) -> bytes:
    return png_data(width, height, [pixel] * (width * height))


def png_data(width: int, height: int, pixels: Sequence[tuple[int, int, int, int]]) -> bytes:
    raw = b"".join(
        b"\0" + b"".join(bytes(p) for p in pixels[y * width : (y + 1) * width]) for y in range(height)
    )

    def chunk(kind: bytes, data: bytes) -> bytes:
        body = kind + data
        return struct.pack(">I", len(data)) + body + struct.pack(">I", zlib.crc32(body))

    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(raw))
        + chunk(b"IEND", b"")
    )


def real_docker() -> Docker:
    try:
        subprocess.run(("docker", "version"), capture_output=True, timeout=20, check=True)
    except (OSError, subprocess.SubprocessError):
        pytest.skip("Docker is unavailable")
    if not Path("/opt/google/chrome/chrome").is_file():
        pytest.skip("Chrome is unavailable")
    return Docker("browser-u1-test")


def real_image(docker: Docker) -> BrowserImage:
    return browser_image(
        docker,
        BrowserTools(
            chrome=Path("/opt/google/chrome/chrome"),
            node=Path(shutil.which("node") or "node-not-found"),
            playwright=Path(__file__).parents[3] / "web/node_modules/playwright-core",
            axe=Path(__file__).parents[3] / "web/node_modules/axe-core/axe.min.js",
            fonts=(Path("/usr/share/fonts/truetype/dejavu"), Path("/usr/share/fonts/truetype/liberation")),
        ),
    )


def test_one_channel_pixel_difference_is_exact() -> None:
    docker = real_docker()
    image = real_image(docker)
    left = png(1440, 900, (10, 20, 30, 255))
    right = png_data(1440, 900, [(10, 20, 31, 255)] + [(10, 20, 30, 255)] * (1440 * 900 - 1))
    diff = compare_pixels(docker, image, {"one": (left, right)})["one"]
    assert diff.different == 1
    assert not within(diff, 0)


def test_ppm_limit_is_inclusive_and_one_pixel_more_fails() -> None:
    docker = real_docker()
    image = real_image(docker)
    reference = png(100, 100, (1, 2, 3, 255))
    equal = (1, 2, 3, 255)
    changed = (1, 2, 4, 255)
    exact = png_data(100, 100, [changed] * 100 + [equal] * 9900)
    one_more = png_data(100, 100, [changed] * 101 + [equal] * 9899)
    at_limit = compare_pixels(docker, image, {"k": (reference, exact)})["k"]
    assert at_limit.different == 100
    assert within(at_limit, 10000)
    assert not within(at_limit, 9999)
    above = compare_pixels(docker, image, {"k": (reference, one_more)})["k"]
    assert above.different == 101
    assert not within(above, 10000)


def test_size_mismatch_is_reported_without_decoding() -> None:
    docker = real_docker()
    diff = compare_pixels(
        docker,
        BrowserImage("sha256:" + "a" * 64, "chrome"),
        {"k": (png(2, 1, (0, 0, 0, 255)), png(1, 1, (0, 0, 0, 255)))},
    )["k"]
    assert diff.reason == "size_mismatch"


def test_huge_png_dimensions_are_rejected_before_decoding() -> None:
    docker = real_docker()
    image = BrowserImage("sha256:" + "a" * 64, "chrome")
    huge = (
        png(1, 1, (0, 0, 0, 255))[:16] + struct.pack(">II", 100_000, 100_000) + png(1, 1, (0, 0, 0, 255))[24:]
    )
    with pytest.raises(DesignRejected, match="compare_invalid"):
        compare_pixels(docker, image, {"k": (huge, huge)})


def test_malformed_png_is_unreadable() -> None:
    diff = compare_pixels(
        Docker("browser-u1-test"), BrowserImage("sha256:" + "a" * 64, "chrome"), {"k": (b"nope", b"nope")}
    )["k"]
    assert diff.reason == "unreadable"


def test_equal_truncated_png_is_not_accepted() -> None:
    truncated = png(1, 1, (1, 2, 3, 255))[:33]
    diff = compare_pixels(
        Docker("browser-u1-test"), BrowserImage("sha256:" + "a" * 64, "chrome"), {"k": (truncated, truncated)}
    )["k"]
    assert diff.reason == "unreadable"


def test_ldd_preserves_library_link_name(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from aegisflow.design.browser_image import _ldd

    library = tmp_path / "libexample.so.1.0"
    library.write_bytes(b"library")
    link = tmp_path / "libexample.so.1"
    link.symlink_to(library.name)
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda *args, **kwargs: subprocess.CompletedProcess(
            args, 0, f"libexample.so.1 => {link} (0x1)\n".encode()
        ),
    )
    assert _ldd(tmp_path / "executable") == (link,)


def test_oversized_matrix_is_rejected_with_matrix_code() -> None:
    pairs = {str(i): (b"a", b"b") for i in range(65)}
    with pytest.raises(DesignRejected, match="ui_matrix_too_large"):
        compare_pixels(Docker("browser-u1-test"), BrowserImage("sha256:" + "a" * 64, "chrome"), pairs)


@pytest.mark.parametrize(
    "answer",
    [
        {},
        {"k": {"width": 1, "height": 1, "total": 1, "different": 0, "mask": ""}, "extra": {}},
        {"k": {"width": 1, "height": 1, "total": 2, "different": 0, "mask": ""}},
        {"k": {"width": 1, "height": 1, "total": 1, "different": -1, "mask": ""}},
    ],
)
def test_compare_rejects_invalid_container_answer(answer: dict) -> None:
    import json

    class StubDocker(Docker):
        def run(self, *args, **kwargs):
            return subprocess.CompletedProcess(args, 0, json.dumps(answer).encode())

    image = BrowserImage("sha256:" + "a" * 64, "chrome")
    data = png(1, 1, (1, 2, 3, 255))
    with pytest.raises(DesignRejected, match="compare_invalid"):
        compare_pixels(StubDocker("browser-test"), image, {"k": (data, data)})


def test_browser_image_input_and_base_change_tag(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import aegisflow.design.browser_image as module

    source = tmp_path / "input"
    source.write_bytes(b"one")
    monkeypatch.setattr(module, "_inputs", lambda tools: (("input", source, 0o644),))
    base = ["sha256:" + "a" * 64]
    monkeypatch.setattr(module, "ensure_image", lambda docker: base[0])
    tags: list[str] = []
    monkeypatch.setattr(module, "_build", lambda docker, tag, inputs, image: tags.append(tag))

    class StubDocker(Docker):
        def run(self, *args, **kwargs):
            if args[0] == "run":
                return subprocess.CompletedProcess(args, 0, b"Chrome test")
            return subprocess.CompletedProcess(
                args, 0, ("sha256:" + "b" * 64).encode() if args[-1] in tags else b""
            )

    tools = BrowserTools(source, source, source, source, ())
    docker = StubDocker("browser-test")
    module.browser_image(docker, tools)
    source.write_bytes(b"changed")
    module.browser_image(docker, tools)
    base[0] = "sha256:" + "c" * 64
    module.browser_image(docker, tools)
    assert len(set(tags)) == 3
    source.unlink()
    with pytest.raises(DesignRejected, match="browser_missing"):
        module.browser_image(docker, tools)
