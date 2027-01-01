from __future__ import annotations

import json
import re
import shutil
import subprocess
import tempfile
import time
from hashlib import sha256
from pathlib import Path
from typing import Any

import pytest

from aegisflow.contracts.artifacts import (
    DesignComponent,
    DesignConnection,
    DesignField,
    DesignRelation,
    DesignTable,
    SystemDesign,
)
from aegisflow.runtime import design_diagram
from aegisflow.runtime.docker import Docker


def design(**changes: Any) -> SystemDesign:
    values: dict[str, Any] = {
        "stack": (),
        "components": (DesignComponent(id="api", name="API", responsibility="Serve requests"),),
        "connections": (),
        "data": (
            DesignTable(
                id="users",
                name="Users",
                fields=(DesignField(id="user-id", name="id", type="uuid", key=True),),
                relations=(),
            ),
        ),
        "api": (),
        "layout": (),
        "decisions": (),
        "assumptions": (),
        "scope": "full",
        "designer": "test",
    }
    values.update(changes)
    return SystemDesign(**values)


def test_candidates_are_stable_and_keep_hostile_design_text_as_json_strings() -> None:
    hostile = 'name <script>alert("x")</script>\x01\u202e ' + "w" * 500
    model = design(
        components=(DesignComponent(id="api", name=hostile, responsibility=hostile),),
        data=(
            DesignTable(
                id="users",
                name=hostile,
                fields=(DesignField(id="user-id", name=hostile, type=hostile, key=True),),
                relations=(),
            ),
        ),
    )
    first = design_diagram.to_candidates(model)
    second = design_diagram.to_candidates(model)
    assert first == second
    assert set(first) == {"architecture", "erd"}
    assert "\u202e" not in first["architecture"].decode()
    assert "\u202e" not in first["erd"].decode()
    assert "<script>" in json.loads(first["architecture"].decode())["components"][0]["label"]
    assert "<script>" in json.loads(first["erd"].decode())["entities"][0]["label"]


def test_candidates_reject_an_unknown_language() -> None:
    with pytest.raises(ValueError, match="language must be 'vi' or 'en'"):
        design_diagram.to_candidates(design(), language="fr")


def test_candidates_set_language_without_translating_design_names() -> None:
    model = design(
        components=(DesignComponent(id="one", name="One", responsibility="One detail"),),
        data=(
            DesignTable(
                id="one-table",
                name="One",
                fields=(DesignField(id="id", name="id", type="uuid", key=True),),
                relations=(),
            ),
        ),
    )
    candidates = design_diagram.to_candidates(model, language="vi")
    architecture = json.loads(candidates["architecture"])
    erd = json.loads(candidates["erd"])
    assert architecture["meta"]["locale"] == "vi"
    assert erd["meta"]["locale"] == "vi"
    assert architecture["components"][0]["label"] == "One"
    assert erd["entities"][0]["label"] == "One"


@pytest.mark.parametrize(
    ("language", "expected"),
    (
        (
            "en",
            (
                "Legend",
                "Frontend",
                "Backend",
                "Database",
                "Cloud",
                "Security",
                "Message bus",
                "External",
                "Primary key",
                "Foreign key",
                "Unique key",
                "One",
                "Many",
                "Optional",
            ),
        ),
        (
            "vi",
            (
                "Chú giải",
                "Giao diện",
                "Máy chủ",
                "Cơ sở dữ liệu",
                "Đám mây",
                "Bảo mật",
                "Bus thông điệp",
                "Bên ngoài",
                "Khóa chính",
                "Khóa ngoại",
                "Khóa duy nhất",
                "Một",
                "Nhiều",
                "Tùy chọn",
            ),
        ),
    ),
)
def test_renderer_localizes_every_fixed_legend_word_without_translating_design_names(
    language: str, expected: tuple[str, ...]
) -> None:
    architecture = {
        "schema_version": 1,
        "diagram_type": "architecture",
        "meta": {"title": "One", "output": "diagram.html", "feedback_links": False, "locale": language},
        "layout": {"mode": "auto"},
        "components": [
            {"id": kind, "type": kind, "label": "One", "detail": "detail"}
            for kind in ("frontend", "backend", "database", "cloud", "security", "messagebus", "external")
        ],
        "connections": [],
    }
    erd = {
        "schema_version": 1,
        "diagram_type": "erd",
        "meta": {"title": "One", "output": "diagram.html", "feedback_links": False, "locale": language},
        "entities": [
            {
                "id": "users",
                "label": "One",
                "attributes": [
                    {"name": "id", "type": "uuid", "key": "pk"},
                    {"name": "team_id", "type": "uuid", "key": "fk"},
                    {"name": "slug", "type": "text", "key": "uk"},
                ],
            },
            {"id": "teams", "label": "teams", "attributes": []},
        ],
        "relationships": [
            {
                "id": "team-link",
                "from": "users",
                "to": "teams",
                "label": "belongs to",
                "fromCardinality": "many",
                "toCardinality": "one",
                "fromOptional": True,
            }
        ],
    }
    outputs = []
    for candidate in (architecture, erd):
        result = subprocess.run(
            ["node", "deploy/runtime/diagram-render.mjs"],
            input=json.dumps(candidate).encode(),
            capture_output=True,
            check=False,
            timeout=20,
        )
        assert result.returncode == 0, result.stderr.decode(errors="replace")
        html = result.stdout.decode()
        assert "One" in html
        outputs.append(html)
    combined = "".join(outputs)
    for word in expected:
        assert word in combined


def test_renderer_rejects_an_unknown_language() -> None:
    candidate = {
        "schema_version": 1,
        "diagram_type": "architecture",
        "meta": {"title": "Native input", "output": "diagram.html", "feedback_links": False, "locale": "fr"},
        "layout": {"mode": "auto"},
        "components": [{"id": "api", "type": "backend", "label": "API", "detail": "serve"}],
        "connections": [],
    }
    result = subprocess.run(
        ["node", "deploy/runtime/diagram-render.mjs"],
        input=json.dumps(candidate).encode(),
        capture_output=True,
        check=False,
        timeout=20,
    )
    assert result.returncode != 0
    assert result.stdout == b"diagram_failed"


def test_node_renderer_repairs_long_text_and_emits_archify_dark_styles() -> None:
    long_text = "Preserve the complete design explanation and its important behavior " * 8
    model = design(
        components=(DesignComponent(id="api", name=long_text, responsibility=long_text),),
        connections=(DesignConnection(id="c", source="api", target="api", description=long_text),),
        data=(
            DesignTable(
                id="users",
                name=long_text,
                fields=(DesignField(id="field", name=long_text, type=long_text, key=True),),
                relations=(DesignRelation(id="team-link", table="teams", description=long_text),),
            ),
            DesignTable(id="teams", name="Teams", fields=(), relations=()),
        ),
    )
    candidates = design_diagram.to_candidates(model)
    outputs = []
    for candidate in candidates.values():
        result = subprocess.run(
            ["node", "deploy/runtime/diagram-render.mjs"],
            input=candidate,
            capture_output=True,
            check=False,
            timeout=20,
        )
        assert result.returncode == 0, result.stderr.decode(errors="replace")
        html = result.stdout.decode()
        assert "<script" not in html.casefold()
        assert 'data-theme="dark"' in html
        assert "@font-face" not in html and "https://" not in html
        assert long_text.rstrip() in html
        outputs.append(html)
    assert len(outputs) == 2


def test_renderer_defines_every_archify_paint_variable_and_detects_a_missing_one() -> None:
    erd = {
        "schema_version": 1,
        "diagram_type": "erd",
        "meta": {"title": "Variable coverage", "output": "diagram.html", "feedback_links": False},
        "entities": [
            {
                "id": "users",
                "label": "Users",
                "attributes": [{"name": "id", "type": "uuid", "key": "pk"}],
            }
        ],
        "relationships": [],
    }
    architecture = {
        "schema_version": 1,
        "diagram_type": "architecture",
        "meta": {"title": "Variable coverage", "output": "diagram.html", "feedback_links": False},
        "layout": {"mode": "auto"},
        "components": [{"id": "api", "type": "backend", "label": "API", "detail": "Serve"}],
        "connections": [],
    }

    def undefined_variables(css: str, svg: str) -> set[str]:
        declared = set(re.findall(r"--([\w-]+)\s*:", css))
        used_without_fallback = set(re.findall(r"var\(--([\w-]+)(?!\s*,)", css + svg))
        return used_without_fallback - declared

    first_style = None
    first_svg = None
    for candidate in (architecture, erd):
        result = subprocess.run(
            ["node", "deploy/runtime/diagram-render.mjs"],
            input=json.dumps(candidate).encode(),
            capture_output=True,
            check=False,
            timeout=20,
        )
        assert result.returncode == 0, result.stderr.decode(errors="replace")
        html = result.stdout.decode()
        style = re.search(r"<style>(.*?)</style>", html, re.DOTALL)
        svg = re.search(r"<svg\b.*?</svg>", html, re.DOTALL)
        assert style is not None and svg is not None
        assert undefined_variables(style.group(1), svg.group(0)) == set()
        if first_style is None:
            first_style = style.group(1)
            first_svg = svg.group(0)

    assert first_style is not None and first_svg is not None
    defined = re.search(r"--external-stroke\s*:", first_style)
    assert defined is not None
    broken = first_style[: defined.start()] + first_style[defined.end() :]
    assert "external-stroke" in undefined_variables(broken, first_svg)


def test_node_renderer_handles_contract_maximum_design_and_empty_table_fields() -> None:
    name = "x" * 150
    components = tuple(
        DesignComponent(id=f"service-{index}", name=name, responsibility=name) for index in range(20)
    )
    connections = tuple(
        DesignConnection(
            id=f"link-{index}",
            source=f"service-{index % 20}",
            target=f"service-{(index + 1) % 20}",
            description=name,
        )
        for index in range(40)
    )
    tables = tuple(
        DesignTable(
            id=f"table-{index}",
            name=name,
            fields=tuple(
                DesignField(
                    id=f"f-{index}-{field}",
                    name=f"n{field}".ljust(20, "n"),
                    type="varchar".ljust(20, "t"),
                    key=field == 0,
                )
                for field in range(40)
            ),
            relations=(),
        )
        for index in range(30)
    )
    model = design(components=components, connections=connections, data=tables)
    started = time.monotonic()
    for candidate in design_diagram.to_candidates(model).values():
        result = subprocess.run(
            ["node", "deploy/runtime/diagram-render.mjs"],
            input=candidate,
            capture_output=True,
            check=False,
            timeout=20,
        )
        assert time.monotonic() - started < 40
        assert result.returncode in {0, 1}, result.stderr.decode(errors="replace")
        assert result.returncode == 0 or result.stdout == b"diagram_too_large"


def test_relation_to_table_without_fields_is_renderable() -> None:
    model = design(
        components=(),
        data=(
            DesignTable(
                id="users",
                name="Users",
                fields=(DesignField(id="id", name="id", type="uuid", key=True),),
                relations=(DesignRelation(id="team", table="teams", description="belongs to"),),
            ),
            DesignTable(id="teams", name="Teams", fields=(), relations=()),
        ),
    )
    candidate = design_diagram.to_candidates(model)["erd"]
    result = subprocess.run(
        ["node", "deploy/runtime/diagram-render.mjs"],
        input=candidate,
        capture_output=True,
        check=False,
        timeout=20,
    )
    assert result.returncode == 0, result.stderr.decode(errors="replace")
    assert b"teams" in result.stdout


def test_candidates_omit_empty_diagram_kinds() -> None:
    candidates = design_diagram.to_candidates(design(components=(), data=()))
    assert candidates == {}


def test_candidates_map_components_and_relationships() -> None:
    model = design(
        components=(
            DesignComponent(id="api", name="API", responsibility="Serve"),
            DesignComponent(id="db", name="DB", responsibility="Store"),
        ),
        connections=(DesignConnection(id="c", source="api", target="db", description="queries"),),
        data=(
            DesignTable(
                id="users",
                name="Users",
                fields=(DesignField(id="id", name="id", type="uuid", key=True),),
                relations=(DesignRelation(id="r", table="teams", description="belongs to"),),
            ),
            DesignTable(id="teams", name="Teams", fields=(), relations=()),
        ),
    )
    candidates = design_diagram.to_candidates(model)
    arch = json.loads(candidates["architecture"])
    erd = json.loads(candidates["erd"])
    assert len(arch["components"]) == 2 and len(arch["connections"]) == 1
    assert len(erd["entities"]) == 2 and len(erd["relationships"]) == 1
    assert erd["entities"][0]["attributes"][0]["key"] == "pk"


def test_check_html_blocks_external_origins_and_active_elements() -> None:
    assert "script-src 'none'" in design_diagram.FRAME_CSP
    assert design_diagram.FRAME_SANDBOX == ""
    accepted = b"<html><body>https://example.invalid text</body></html>"
    assert design_diagram.check_html(accepted) == accepted
    for raw in (
        b'<img src="https://example.invalid/a">',
        b'<a href="//example.invalid/a">x</a>',
        b"<style>x{background:url(https://example.invalid)}</style>",
        b'<style>@import "https://example.invalid/a.css"</style>',
        b'<div style="background:url(https://example.invalid/a)"></div>',
        b"<script>fetch('https://example.invalid/data')</script>",
        b'<form action="/submit"></form>',
        b'<base href="/">',
        b'<meta http-equiv="refresh" content="0;url=/x">',
    ):
        with pytest.raises(design_diagram.DiagramError) as error:
            design_diagram.check_html(raw)
        assert error.value.code == "diagram_failed"


class FakeDocker(Docker):
    def __init__(self, result: subprocess.CompletedProcess[bytes] | None = None, *, fail: str | None = None):
        self.calls: list[tuple[tuple[str, ...], bytes | None, float]] = []
        self.result = result or subprocess.CompletedProcess((), 0, b"<html></html>", b"hidden")
        self.fail = fail

    def run(self, *args: str, stdin: bytes | None = None, timeout: float = 30, check: bool = True):
        self.calls.append((args, stdin, timeout))
        if args[0] == "create" and self.fail == "create":
            raise design_diagram.DockerError("docker_failed")
        if args[0] == "create" and self.fail == "create_timeout":
            raise design_diagram.DockerError("docker_timeout")
        if args[0] == "ps":
            late = sum(call[0][0] == "ps" for call in self.calls) >= 2
            return subprocess.CompletedProcess(args, 0, b"box-id" if late else b"", b"")
        if args[0] == "start" and self.fail == "start":
            raise design_diagram.DockerError("docker_failed")
        if args[0] == "start" and self.fail == "start_timeout":
            raise design_diagram.DockerError("docker_timeout")
        if args[0] == "start":
            return self.result
        return subprocess.CompletedProcess(args, 0, b"box-id", b"")

    def run_capped(
        self,
        *args: str,
        stdin: bytes | None = None,
        timeout: float = 30,
        check: bool = True,
        output_cap: int,
    ):
        return self.run(*args, stdin=stdin, timeout=timeout, check=check)

    def labels(self, **kv: str) -> list[str]:
        return ["--label", "aegisflow.install=test-install", "--label", "aegisflow.diagram=render"]


def test_render_uses_exact_sealed_box_arguments_and_cleans_up() -> None:
    docker = FakeDocker()
    output = design_diagram.render(
        docker, "diagram-image", b'{"x":1}', deadline=time.monotonic() + 20, stop=lambda: False
    )
    assert output == b"<html></html>"
    create = docker.calls[0][0]
    assert create == (
        "create",
        "--interactive",
        "--name",
        create[3],
        "--label",
        "aegisflow.install=test-install",
        "--label",
        "aegisflow.diagram=render",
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
        "diagram-image",
    )
    assert docker.calls[1][0][:3] == ("start", "--attach", "--interactive")
    assert docker.calls[1][1] == b'{"x":1}'
    assert docker.calls[-1][0][0] == "rm"


def test_render_maps_all_error_codes_and_always_cleans_up() -> None:
    cases = (
        (FakeDocker(fail="create"), "diagram_image_missing"),
        (FakeDocker(), "diagram_timeout"),
        (FakeDocker(fail="start_timeout"), "diagram_timeout"),
        (
            FakeDocker(subprocess.CompletedProcess((), 0, b"x" * (2 * 1024 * 1024 + 1), b"")),
            "diagram_too_large",
        ),
        (FakeDocker(subprocess.CompletedProcess((), 1, b"", b"private")), "diagram_failed"),
        (FakeDocker(subprocess.CompletedProcess((), 1, b"diagram_too_large", b"")), "diagram_too_large"),
        (FakeDocker(fail="start"), "diagram_failed"),
    )
    for docker, expected in cases:
        stop = (lambda: True) if expected == "diagram_timeout" and not docker.fail else (lambda: False)
        with pytest.raises(design_diagram.DiagramError) as error:
            design_diagram.render(docker, "diagram-image", b"{}", deadline=time.monotonic() + 20, stop=stop)
        assert error.value.code == expected
        if docker.fail != "create" and docker.calls and docker.calls[0][0][0] == "create":
            assert docker.calls[-1][0][0] == "rm"


def test_render_removes_a_box_that_appears_after_create_timed_out() -> None:
    docker = FakeDocker(fail="create_timeout")
    with pytest.raises(design_diagram.DiagramError) as error:
        design_diagram.render(
            docker, "diagram-image", b"{}", deadline=time.monotonic() + 20, stop=lambda: False
        )
    assert error.value.code == "diagram_timeout"
    name = docker.calls[0][0][3]
    assert docker.calls[-1][0] == ("rm", "-f", name)


def test_render_cleans_up_when_stop_arrives_after_create() -> None:
    docker = FakeDocker()
    calls = 0

    def stop() -> bool:
        nonlocal calls
        calls += 1
        return calls >= 2

    with pytest.raises(design_diagram.DiagramError) as error:
        design_diagram.render(docker, "diagram-image", b"{}", deadline=time.monotonic() + 20, stop=stop)
    assert error.value.code == "diagram_timeout"
    assert docker.calls[-1][0][0] == "rm"


def test_vendor_manifest_matches_every_file_hash() -> None:
    root = Path(__file__).resolve().parents[3] / "deploy/vendor/archify"
    readme = (root / "README.md").read_text()
    listed = dict(re.findall(r"^\| `([^`]+)` \| `([0-9a-f]{64})` \|$", readme, re.MULTILINE))
    actual = {
        path.relative_to(root).as_posix(): sha256(path.read_bytes()).hexdigest()
        for path in root.rglob("*")
        if path.is_file() and path.name != "README.md"
    }
    assert listed == actual


def test_renderer_runs_with_only_its_script_and_vendored_files() -> None:
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node.js is not available")
    from pathlib import Path

    root = Path(__file__).resolve().parents[3]
    with tempfile.TemporaryDirectory() as temporary:
        isolated = Path(temporary)
        runtime = isolated / "deploy/runtime"
        runtime.mkdir(parents=True)
        shutil.copyfile(root / "deploy/runtime/diagram-render.mjs", runtime / "diagram-render.mjs")
        shutil.copytree(root / "deploy/vendor/archify", isolated / "deploy/vendor/archify")
        candidate = {
            "schema_version": 1,
            "diagram_type": "architecture",
            "meta": {"title": "Native input", "output": "diagram.html", "feedback_links": False},
            "layout": {"mode": "auto"},
            "components": [{"id": "api", "type": "service", "label": "API", "detail": "serve"}],
            "connections": [],
        }
        result = subprocess.run(
            [node, str(runtime / "diagram-render.mjs")],
            input=json.dumps(candidate).encode(),
            capture_output=True,
            timeout=20,
            check=False,
        )
    assert result.returncode == 0, result.stderr.decode(errors="replace")
    assert b"<svg" in result.stdout
