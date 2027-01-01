from __future__ import annotations

import os
import time
import uuid

import pytest

from aegisflow.contracts.artifacts import (
    DesignComponent,
    DesignField,
    DesignRelation,
    DesignTable,
    SystemDesign,
)
from aegisflow.runtime.design_diagram import to_candidates
from aegisflow.runtime.docker import Docker

IMAGE = os.environ.get("YUCREW_DIAGRAM_TEST_IMAGE")
pytestmark = pytest.mark.skipif(not IMAGE, reason="YUCREW_DIAGRAM_TEST_IMAGE is not configured")


def test_hostile_design_renders_as_text_in_networkless_read_only_box() -> None:
    hostile = 'label <script>globalThis.pwned=true</script> "quotes" https://example.invalid\u202e'
    design = SystemDesign(
        stack=(),
        components=(DesignComponent(id="api", name=hostile, responsibility=hostile),),
        connections=(),
        data=(),
        api=(),
        layout=(),
        decisions=(),
        assumptions=(),
        scope="full",
        designer="test",
    )
    candidate = to_candidates(design)["architecture"]
    from aegisflow.runtime.design_diagram import render

    html = render(
        Docker("diagram-test-" + uuid.uuid4().hex),
        IMAGE or "",
        candidate,
        deadline=time.monotonic() + 20,
        stop=lambda: False,
    )
    assert b"&lt;script&gt;" in html
    assert b"globalThis.pwned=true" in html
    assert b"https://example.invalid" in html
    assert b"<script>globalThis.pwned=true</script>" not in html


def test_box_has_no_network_and_only_tmpfs_is_writable() -> None:
    docker = Docker("diagram-test-" + uuid.uuid4().hex)
    probe = """
import fs from 'node:fs';
fs.writeFileSync('/tmp/diagram-probe', 'ok');
let blocked = false;
try { fs.writeFileSync('/opt/diagram-probe', 'bad'); } catch { blocked = true; }
if (!blocked || fs.readFileSync('/tmp/diagram-probe', 'utf8') !== 'ok') process.exit(2);
try { await fetch('http://1.1.1.1/', { signal: AbortSignal.timeout(1500) }); process.exit(3); }
catch { process.stdout.write('isolated'); }
"""
    result = docker.run(
        "run",
        "--rm",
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
        "--entrypoint",
        "node",
        IMAGE or "",
        "-e",
        probe,
        timeout=5,
    )
    assert result.stdout == b"isolated"


def test_data_model_and_a_large_vietnamese_architecture_render() -> None:
    from aegisflow.contracts.artifacts import DesignConnection
    from aegisflow.runtime.design_diagram import render

    design = SystemDesign(
        stack=(),
        components=tuple(
            DesignComponent(id=f"c{n}", name=f"Thành phần số {n}", responsibility="Nhận và xử lý yêu cầu")
            for n in range(12)
        ),
        connections=tuple(
            DesignConnection(id=f"l{n}", source=f"c{n}", target=f"c{n + 1}", description="gọi qua HTTP")
            for n in range(11)
        ),
        data=(
            DesignTable(
                id="message",
                name="lời_nhắn",
                fields=(DesignField(id="mid", name="id", type="uuid", key=True),),
                relations=(DesignRelation(id="r1", table="person", description="thuộc về"),),
            ),
            DesignTable(id="person", name="person", fields=(), relations=()),
        ),
        api=(),
        layout=(),
        decisions=(),
        assumptions=(),
        scope="full",
        designer="test",
    )
    for kind, candidate in to_candidates(design).items():
        html = render(
            Docker("diagram-test-" + uuid.uuid4().hex),
            IMAGE or "",
            candidate,
            deadline=time.monotonic() + 20,
            stop=lambda: False,
        ).decode()
        assert ("Thành phần số 11" if kind == "architecture" else "lời_nhắn") in html
        if out := os.environ.get("YUCREW_DIAGRAM_OUT"):
            open(f"{out}/{kind}.html", "w").write(html)


def test_missing_local_image_fails_without_pulling() -> None:
    from aegisflow.runtime.design_diagram import DiagramError, render

    docker = Docker("diagram-test-" + uuid.uuid4().hex)
    with pytest.raises(DiagramError) as error:
        render(
            docker,
            "aegisflow-diagram:missing-" + uuid.uuid4().hex,
            b"{}",
            deadline=time.monotonic() + 20,
            stop=lambda: False,
        )
    assert error.value.code == "diagram_image_missing"
    assert docker.owned("container") == ()
