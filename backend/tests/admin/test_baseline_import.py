"""Kiểm tra lệnh nạp ảnh chuẩn."""

from pathlib import Path

import pytest

from aegisflow.admin.cli import main


def test_baseline_import_help(capsys):
    with pytest.raises(SystemExit) as result:
        main(["baseline-import", "--help"])
    assert result.value.code == 0
    output = capsys.readouterr().out
    assert "--project" in output
    assert "--request" in output
    assert "--folder" in output


def test_manifest_rejects_paths_and_duplicate_keys(tmp_path):
    import json

    from aegisflow.admin.baseline_import import read_manifest
    from aegisflow.design.errors import DesignRejected

    entry = {"file": "../image.png", "route": "/", "state": "ready", "viewport": "1440x900"}
    (tmp_path / "baseline.json").write_text(json.dumps([entry]))
    with pytest.raises(DesignRejected):
        read_manifest(tmp_path)
    entry["file"] = "image.png"
    (tmp_path / "baseline.json").write_text(json.dumps([entry, entry]))
    with pytest.raises(DesignRejected):
        read_manifest(tmp_path)


@pytest.fixture
def import_case(db, engine, make_project, make_request, bind_repository, tmp_path, monkeypatch):
    import json
    import shutil
    from datetime import UTC, datetime
    from types import SimpleNamespace

    from aegisflow.admin import baseline_import as module
    from aegisflow.api.blobs import BlobStore
    from aegisflow.delivery.git import run_git
    from aegisflow.design.browser_image import BrowserImage
    from aegisflow.design.ui_config import UiConfig, UiState, UiTarget

    clone = tmp_path / "clone"
    clone.mkdir()
    run_git(clone, "init", "-b", "main")
    run_git(
        clone,
        "-c",
        "user.name=Test",
        "-c",
        "user.email=test@example.invalid",
        "commit",
        "--allow-empty",
        "-m",
        "fixture",
    )
    head = run_git(clone, "rev-parse", "HEAD").decode().strip()
    project = make_project("baseline-import")
    request = make_request(project, draft=True, touches_ui=True, has_approved_baseline=True)
    binding = bind_repository(project, clone_path=str(clone), remote_sha=head)
    config = UiConfig(
        build=("true",),
        start=("true",),
        port=8000,
        ready_path="/",
        locale="en",
        theme="light",
        timezone="UTC",
        now=datetime(2026, 1, 1, tzinfo=UTC),
        states={"ready": UiState(ready=UiTarget(test_id="ready"))},
    )
    shutil.copytree(Path(__file__).resolve().parents[3] / "workflows", tmp_path / "workflows")
    ui_dir = tmp_path / "config" / "ui"
    ui_dir.mkdir(parents=True)
    (ui_dir / f"{binding}.yaml").write_text(config.model_dump_json())
    folder = tmp_path / "images"
    folder.mkdir()
    from tests.design.test_baselines import png

    image = png()
    (folder / "shot.png").write_bytes(image)
    entries = [{"file": "shot.png", "route": "/", "state": "ready", "viewport": "2x3"}]
    (folder / "baseline.json").write_text(json.dumps(entries))
    settings = SimpleNamespace(data_dir=tmp_path, browser_tools=lambda: object())
    case = SimpleNamespace(
        root=tmp_path,
        project=project,
        request=request,
        request_key="REQ-001",
        binding=binding,
        clone=clone,
        head=head,
        config=config,
        folder=folder,
        entries=entries,
        image=image,
        store=BlobStore(tmp_path / "store"),
        settings=settings,
        docker=object(),
    )
    case.image_builder = lambda *_: BrowserImage("sha256:" + "a" * 64, "Chrome test")
    case.run = lambda **kw: module.import_baseline(
        engine,
        case.store,
        case.settings,
        root=case.root,
        docker=case.docker,
        project_id=case.project,
        request_key=case.request_key,
        folder=case.folder,
        browser_image=case.image_builder,
        **kw,
    )
    return case


def test_import_readback_audit_and_newest_is_noop(import_case, engine):
    from sqlalchemy import select

    from aegisflow.db import tables as t
    from aegisflow.design.baselines import load_baseline, read_image

    c = import_case
    digest, count = c.run()
    assert count == 1
    with engine.connect() as conn:
        baseline = load_baseline(conn, project_id=c.project, request_id=c.request, digest=digest)
        assert baseline is not None
        assert baseline.base_sha == c.head
        assert read_image(c.store, baseline, baseline.images[0].key) == c.image
        rows = conn.execute(select(t.ui_baseline)).all()
        audit = conn.execute(select(t.audit_log).where(t.audit_log.c.action == "baseline.import")).one()
        assert audit.project_id == c.project
        assert audit.detail == {"digest": digest, "images": 1}
    assert c.run() == (digest, 1)
    with engine.connect() as conn:
        assert conn.execute(select(t.ui_baseline)).all() == rows
        assert conn.execute(select(t.audit_log).where(t.audit_log.c.action == "baseline.import")).all() == [
            audit
        ]


@pytest.mark.parametrize(
    "fact,code",
    [
        ("missing", "baseline_request_missing"),
        ("missing-key", "baseline_request_missing"),
        ("draft", "baseline_request_invalid"),
        ("flag", "baseline_request_invalid"),
        ("ui", "baseline_request_invalid"),
        ("workflow", "baseline_request_invalid"),
        ("config", "no_ui_config"),
        ("docker", "no_docker"),
        ("tools", "no_tools"),
        ("entries", "ui_matrix_too_large"),
        ("path", "baseline_manifest_invalid"),
        ("symlink", "baseline_image_invalid"),
        ("regular", "baseline_image_invalid"),
        ("size", "baseline_image_invalid"),
        ("dimensions", "baseline_image_invalid"),
        ("state", "ui_state_unknown"),
        ("branch", "baseline_base_unavailable"),
        ("long-route", "baseline_key_invalid"),
        ("route", "baseline_manifest_invalid"),
        ("duplicate", "baseline_manifest_invalid"),
        ("json-size", "baseline_manifest_invalid"),
        ("extra", "baseline_manifest_invalid"),
    ],
)
def test_refusal_has_no_row(import_case, engine, monkeypatch, fact, code):
    import json

    from sqlalchemy import select, update

    from aegisflow.db import tables as t
    from aegisflow.delivery.git import run_git
    from aegisflow.design.errors import DesignRejected
    from tests.design.test_baselines import png

    c = import_case
    updates = {
        "draft": {"draft": False},
        "flag": {"has_approved_baseline": False},
        "ui": {"touches_ui": False},
        "workflow": {"workflow": "refactor"},
    }
    if fact in updates:
        with engine.begin() as conn:
            conn.execute(update(t.request).where(t.request.c.id == c.request).values(**updates[fact]))
    if fact == "missing":
        c.project = "missing"
    if fact == "missing-key":
        c.request_key = "REQ-999"
    if fact == "config":
        (c.root / "config" / "ui" / f"{c.binding}.yaml").unlink()
    if fact == "docker":
        c.docker = None
    if fact == "tools":
        c.settings.browser_tools = lambda: None
    if fact == "entries":
        c.entries = [c.entries[0] | {"route": f"/{i}"} for i in range(65)]
    if fact == "path":
        c.entries[0]["file"] = "../shot.png"
    if fact in {"symlink", "regular"}:
        (c.folder / "shot.png").unlink()
        if fact == "symlink":
            (c.folder / "shot.png").symlink_to(c.clone)
        else:
            (c.folder / "shot.png").mkdir()
    if fact == "size":
        (c.folder / "shot.png").write_bytes(bytes(8 * 1024 * 1024 + 1))
    if fact == "dimensions":
        (c.folder / "shot.png").write_bytes(png(3, 3))
    if fact == "state":
        c.entries[0]["state"] = "unknown"
    if fact == "branch":
        run_git(c.clone, "branch", "-m", "main", "other")
    if fact == "long-route":
        c.entries[0]["route"] = "/" + "a" * 5000
    if fact == "route":
        c.entries[0]["route"] = "relative"
    if fact == "duplicate":
        c.entries *= 2
    if fact == "extra":
        c.entries[0]["other"] = "value"
    (c.folder / "baseline.json").write_text(
        json.dumps(c.entries) if fact != "json-size" else " " * (256 * 1024 + 1)
    )
    with pytest.raises(DesignRejected) as caught:
        c.run()
    assert caught.value.code == code
    with engine.connect() as conn:
        assert conn.execute(select(t.ui_baseline)).all() == []
        assert conn.execute(select(t.audit_log).where(t.audit_log.c.action == "baseline.import")).all() == []


def test_older_set_is_superseded(import_case, engine):
    from sqlalchemy import select

    from aegisflow.db import tables as t
    from aegisflow.design.errors import DesignRejected

    c = import_case
    first = c.run()
    (c.folder / "shot.png").write_bytes(c.image[:-1] + b"x")
    assert c.run() != first
    (c.folder / "shot.png").write_bytes(c.image)
    with pytest.raises(DesignRejected, match="^baseline_superseded$"):
        c.run()
    with engine.connect() as conn:
        assert len(conn.execute(select(t.ui_baseline)).all()) == 2


def test_draft_changes_between_check_and_write(import_case, engine):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    from sqlalchemy import select, update

    from aegisflow.db import tables as t
    from aegisflow.design.errors import DesignRejected

    c = import_case
    barrier = Barrier(2, timeout=10)
    build = c.image_builder

    def image(*args):
        barrier.wait()
        barrier.wait()
        return build(*args)

    c.image_builder = image
    with engine.connect() as other, ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(c.run)
        barrier.wait()
        with other.begin():
            other.execute(update(t.request).where(t.request.c.id == c.request).values(draft=False))
        barrier.wait()
        with pytest.raises(DesignRejected, match="^baseline_request_invalid$"):
            future.result(timeout=10)
    with engine.connect() as conn:
        assert conn.execute(select(t.ui_baseline)).all() == []


def test_cli_outputs_only_digest_count_or_code(import_case, engine, monkeypatch, capsys):
    from aegisflow.admin import cli
    from aegisflow.admin.baseline_import import import_baseline
    from aegisflow.design.errors import DesignRejected

    c = import_case
    monkeypatch.setattr(cli.Settings, "from_env", lambda _: c.settings)
    monkeypatch.setattr(cli, "make_engine", lambda _: engine)
    c.settings.database_url = "unused"
    monkeypatch.setattr(cli.shutil, "which", lambda _: "/fake/docker")
    monkeypatch.setattr(cli, "Docker", lambda _: c.docker)

    def run(*args, **kwargs):
        kwargs["root"] = c.root
        return import_baseline(*args, **kwargs, browser_image=c.image_builder)

    monkeypatch.setattr(cli, "import_baseline", run)
    args = ["baseline-import", "--project", c.project, "--request", "REQ-001", "--folder", str(c.folder)]
    assert cli.main(args) == 0
    output = capsys.readouterr()
    assert len(output.out.split()) == 2
    assert len(output.out.split()[0]) == 64
    assert output.out.split()[1] == "1"
    assert str(c.folder) not in output.out + output.err

    def reject(*args, **kwargs):
        raise DesignRejected("baseline_superseded")

    monkeypatch.setattr(cli, "import_baseline", reject)
    assert cli.main(args) == 1
    output = capsys.readouterr()
    assert output.err == "error: baseline_superseded\n"
