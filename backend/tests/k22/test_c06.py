import shutil
from pathlib import Path
from types import SimpleNamespace

import pytest

from aegisflow.context import agent_bundle as ab
from aegisflow.context import agent_versions as av
from aegisflow.context.agent_bundle import AgentVersionError, Bundle, BundleFile, content_digest, materialize
from aegisflow.contracts.library import LibraryPolicy
from aegisflow.evaluation.subject import Subject
from aegisflow.library import loader
from tests.api.conftest import *  # noqa: F403

ROOT = Path(__file__).resolve().parents[3]


@pytest.fixture
def bundle(settings):
    return av.installed_bundle(ROOT, settings)


@pytest.fixture
def release():
    return loader.read_library(ROOT / "library")


def attach(bundle, release):
    return av.with_library(bundle, release.files, LibraryPolicy(library_digest=release.digest, stages=()))


def test_legacy_fixture():
    subject = Subject(
        configuration="1" * 64,
        prompts="2" * 64,
        skills="3" * 64,
        compiler="4" * 64,
        extractor="fixture",
        models=(),
    )
    bundle = Bundle(subject=subject, files=(), skill_root_names=(), knowledge="off")
    assert bundle.version == "fc2424249391aa96286e0eba2842cdac0b75877c620cd541d632fc034a1620ad"
    assert "library_digest" not in bundle.model_dump(mode="json")["subject"]
    assert "library_policy" not in bundle.model_dump(mode="json")
    assert bundle.model_dump(mode="json") == {
        "subject": {
            "configuration": "1" * 64,
            "prompts": "2" * 64,
            "skills": "3" * 64,
            "compiler": "4" * 64,
            "extractor": "fixture",
            "models": [],
        },
        "files": [],
        "skill_root_names": [],
        "skill_directories": [],
        "knowledge": "off",
    }


def test_attach_remove_and_policy_changes(bundle, release):
    attached = attach(bundle, release)
    assert attached.version != bundle.version
    assert av.with_library(attached, None, None) == bundle
    assert attached.library_policy is not None
    policy = attached.library_policy.model_copy(update={"case_tokens": 1999})
    assert av.with_library(bundle, release.files, policy).version != attached.version
    files = dict(release.files)
    files["foundation/rules.md"] += "\n"
    digest = loader._digest(files)
    assert (
        av.with_library(bundle, files, policy.model_copy(update={"library_digest": digest})).version
        != attached.version
    )


def test_reject_incomplete_or_changed_library(bundle, release):
    attached = attach(bundle, release)
    files = tuple(f for f in attached.files if f.path != "library/format.json")
    for bad in (
        attached.model_copy(update={"files": files}),
        attached.model_copy(update={"library_policy": None}),
        bundle.model_copy(update={"library_policy": attached.library_policy}),
    ):
        with pytest.raises(AgentVersionError, match="snapshot_(invalid|corrupt)"):
            materialize(bad)


def test_saved_release_cached_and_immutable(bundle, release, db, monkeypatch, tmp_path):
    source = tmp_path / "library"
    shutil.copytree(ROOT / "library", source)
    attached = attach(bundle, loader.read_library(source))
    with db.begin():
        av.save(db, attached, "edited", bundle.version)
        row = db.execute(
            av.select(av.agent_snapshot).where(av.agent_snapshot.c.version == attached.version)
        ).one()
    print("snapshot bytes:", len(str(row.content).encode()))
    shutil.rmtree(source)
    av.clear_cache()
    count = 0
    original = loader.parse

    def counted(*args):
        nonlocal count
        count += 1
        return original(*args)

    monkeypatch.setattr(loader, "parse", counted)
    assert av.load(row).library_policy == attached.library_policy
    assert av.load(row).library is not None
    assert count == 1
    content = dict(row.content)
    content["files"] = list(content["files"])
    index = next(i for i, f in enumerate(content["files"]) if f["path"].startswith("library/"))
    content["files"][index] = dict(content["files"][index], data="changed")
    corrupt = SimpleNamespace(
        content=content, content_digest=content_digest(content), version=row.version, subject=row.subject
    )
    av.clear_cache()
    with pytest.raises(AgentVersionError, match="snapshot_(invalid|corrupt)"):
        av.load(corrupt)


def test_prompt_edit_preserves_library(bundle, release):
    attached = attach(bundle, release)
    stage = next(iter(materialize(attached).config.prompts))
    edited = av.apply_changes(attached, av.Changes(prompts={stage: "A valid prompt.\n"}))
    assert materialize(edited).library_policy == attached.library_policy


def test_library_compiler_changes_only_library_versions(bundle, release, monkeypatch):
    attached = attach(bundle, release)
    original = Path.read_bytes

    def changed(path):
        data = original(path)
        return data + b"\n" if path.name == "loader.py" and path.parent.name == "library" else data

    monkeypatch.setattr(Path, "read_bytes", changed)
    assert materialize(bundle).version == bundle.version
    with pytest.raises(AgentVersionError, match="snapshot_incompatible"):
        materialize(attached)
    monkeypatch.setattr(ab, "COMPATIBLE_COMPILERS", frozenset({attached.subject.compiler}))
    assert materialize(attached).version == attached.version


def test_library_files_must_pass_guards(bundle, release):
    attached = attach(bundle, release)
    file = next(f for f in attached.files if f.path.startswith("library/"))
    for extra in (
        file,
        BundleFile(path="library/../escape", encoding="utf-8", data="x"),
        BundleFile(path="library/unknown", encoding="utf-8", data="x"),
    ):
        bad = attached.model_copy(update={"files": (*attached.files, extra)})
        with pytest.raises(AgentVersionError, match="snapshot_(invalid|corrupt)"):
            materialize(bad)


@pytest.mark.parametrize("module", ["loader.py", "scopes.py", "resolver.py"])
def test_every_listed_library_module_counts(bundle, release, monkeypatch, module):
    attached = attach(bundle, release)
    original = Path.read_bytes
    monkeypatch.setattr(
        Path,
        "read_bytes",
        lambda path: original(path) + (b"\n" if path.parts[-2:] == ("library", module) else b""),
    )
    assert attach(bundle, release).subject.compiler != attached.subject.compiler
    assert materialize(bundle).version == bundle.version


def test_secret_in_a_library_file_is_never_stored(bundle, release, db):
    files = dict(release.files)
    files["foundation/rules.md"] += "\naws_access_key_id = " + "AKIA" + "Z7QW3N5R8T2V4X6Y" + "\n"
    digest = loader._digest(files)
    with db.begin(), pytest.raises(AgentVersionError) as error:
        attached = av.with_library(bundle, files, LibraryPolicy(library_digest=digest, stages=()))
        av.save(db, attached, "edited", bundle.version)
    assert "AKIA" not in str(error.value)
