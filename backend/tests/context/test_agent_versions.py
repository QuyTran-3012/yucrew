import importlib.util
import io
import shutil
import subprocess
import sys
import tarfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier
from types import SimpleNamespace

import pytest
import yaml
from sqlalchemy import select

from aegisflow.context import agent_bundle as ab
from aegisflow.context import agent_versions as av
from aegisflow.context.config import load_context_config, skill_digest
from aegisflow.contracts.base import digest_of
from aegisflow.db import tables as t
from aegisflow.evaluation.subject import installed_subject
from aegisflow.orchestration.registry import load_registry
from tests.api.conftest import *  # noqa: F403

ROOT = Path(__file__).resolve().parents[3]


@pytest.fixture
def product(tmp_path, settings):
    root = tmp_path / "product"
    for name in (
        "config",
        "prompts",
        "workflows",
        "scripts",
        "backend/aegisflow/context",
        "backend/aegisflow/knowledge",
    ):
        shutil.copytree(ROOT / name, root / name, ignore=shutil.ignore_patterns("__pycache__"))
    skills = tmp_path / "skills"
    folder = skills / "sample"
    folder.mkdir(parents=True)
    (folder / "SKILL.md").write_text("Nội dung skill.\n")
    (folder / "asset.bin").write_bytes(bytes([255, 0, 128]))
    (folder / "control.bin").write_bytes(bytes([0, 1, 2]))
    registry = load_registry(root)
    stage = next(key for key, value in registry.stages.items() if value.kind == "llm")
    data = {
        "skills": [
            dict(
                id="sample",
                function="sample",
                stages=[stage],
                when={},
                requires=[],
                source=dict(root="shared", path="sample"),
                sha256=skill_digest(folder),
                summary="Sample",
            )
        ]
    }
    (root / "config/skills.yaml").write_text(yaml.safe_dump(data))
    return root, settings.model_copy(update={"skill_roots": f"shared={skills}"})


def row(bundle):
    return SimpleNamespace(
        version=bundle.version,
        subject=bundle.subject.model_dump(mode="json"),
        content=bundle.model_dump(mode="json"),
        content_digest=digest_of(bundle),
    )


@pytest.mark.parametrize(
    "compiler",
    (
        "50dad55912b043a98dc164182eeca3e2ad09854c05a5abe0a1d29e88e592be07",
        "cd181fd22a1176d12cbe0aa8d42184f1579a15c3de3de8d109aed4fe4493a01d",
    ),
)
def test_old_stored_configuration_keeps_selection_and_digests(product, db, compiler):
    from aegisflow.context.skills import select_skills
    from aegisflow.contracts.artifacts import Stack

    bundle = av.installed_bundle(*product)
    bundle = bundle.model_copy(update={"subject": bundle.subject.model_copy(update={"compiler": compiler})})
    before_digest = digest_of(bundle)
    with db.begin():
        av.save(db, bundle, "installed", bundle.version)
        stored = db.execute(
            select(t.agent_snapshot).where(t.agent_snapshot.c.version == bundle.version)
        ).one()
    loaded = av.load(stored)
    skill = loaded.config.skills[0]
    assert "projects" not in skill.model_dump(mode="json")
    assert "repository" not in skill.model_dump(mode="json")
    stack = Stack(lang=(), framework=(), ui=(), db=(), test=(), signals=())
    old = select_skills(skill.stages[0], loaded.config, stack, None, frozenset(), ())
    scoped = select_skills(skill.stages[0], loaded.config, stack, None, frozenset(), (), project_id="project")
    assert old == scoped
    assert old.chosen[0].id == skill.id
    assert av.load(stored).config.digest == loaded.config.digest
    assert ab.content_digest(stored.content) == before_digest


def test_roundtrip_survives_installed_changes(product, db):
    root, settings = product
    registry = load_registry(root)
    config = load_context_config(root, registry, settings.parsed_skill_roots())
    bundle = av.installed_bundle(root, settings)
    assert bundle.version == installed_subject(config, settings, root).version
    with db.begin():
        conn = db
        assert av.save(conn, bundle, "installed", bundle.version) == bundle.version
        av.save(conn, bundle, "installed", bundle.version)
        stored = conn.execute(
            select(t.agent_snapshot).where(t.agent_snapshot.c.version == bundle.version)
        ).one()
    loaded = av.load(stored)
    assert loaded.registry.digest == registry.digest
    assert loaded.config.prompts == config.prompts
    assert loaded.version == bundle.version
    source = loaded.skill_roots["shared"] / "sample"
    assert (source / "SKILL.md").read_text() == "Nội dung skill.\n"
    assert (source / "asset.bin").read_bytes() == bytes([255, 0, 128])
    assert loaded.root.stat().st_mode & 0o777 == 0o700
    prompt = next((root / "prompts/stages").glob("*.md"))
    prompt.write_text("Đã đổi bản cài.")
    assert av.load(stored).config.prompts == config.prompts
    assert av.installed_bundle(root, settings).version != bundle.version
    original_skill = settings.parsed_skill_roots()["shared"] / "sample/SKILL.md"
    original_skill.write_text("Skill trên đĩa đã đổi.")
    av.clear_cache()
    restored = av.load(stored)
    assert restored.registry.digest == registry.digest
    assert restored.config.prompts == config.prompts
    assert (restored.skill_roots["shared"] / "sample/SKILL.md").read_text() == "Nội dung skill.\n"


def test_parallel_load_once(product, monkeypatch):
    bundle = av.installed_bundle(*product)
    item = row(bundle)
    av.clear_cache()
    count = []
    original = ab.load_registry

    def read(root):
        count.append(1)
        return original(root)

    monkeypatch.setattr(ab, "load_registry", read)
    barrier = Barrier(2, timeout=10)

    def run(_):
        barrier.wait()
        return av.load(item)

    with ThreadPoolExecutor(2) as pool:
        first, second = tuple(pool.map(run, range(2)))
    assert first is second
    assert len(count) == 1
    av.clear_cache()
    assert first.root.is_dir()


@pytest.mark.parametrize(
    "kind,code",
    [
        ("missing", "snapshot_missing"),
        ("byte", "snapshot_corrupt"),
        ("path", "snapshot_invalid"),
        ("compiler", "snapshot_incompatible"),
        ("version", "snapshot_corrupt"),
    ],
)
def test_error_codes(product, kind, code):
    bundle = av.installed_bundle(*product)
    item = row(bundle)
    if kind == "missing":
        item = None
    elif kind == "byte":
        item.content["files"][0]["data"] += "x"
    elif kind == "path":
        item.content["files"][0]["path"] = "../escape"
        item.content_digest = av.content_digest(item.content)
    elif kind == "compiler":
        subject = bundle.subject.model_copy(update={"compiler": "a" * 64})
        item.content["subject"] = subject.model_dump(mode="json")
        item.subject = item.content["subject"]
        item.version = subject.version
        item.content_digest = av.content_digest(item.content)
    elif kind == "version":
        item.version = "b" * 64
    with pytest.raises(av.AgentVersionError) as error:
        av.load(item)
    assert error.value.code == code


def test_changes_load_the_edited_files(product):
    bundle = av.installed_bundle(*product)
    base = av.load(row(bundle))
    stage = base.config.skills[0].stages[0]
    role = base.registry.stages[stage].role
    changed = av.apply_changes(
        bundle,
        av.Changes(
            prompts={stage: "Prompt mới.\n"},
            skills={stage: ()},
            cli_order={role: ("codex", "claude")},
            model_tier={role: "strong"},
            token_limit={stage: 1234},
            minutes={stage: 2.5},
        ),
    )
    loaded = av.load(row(changed))
    assert loaded.config.prompts[stage] == "Prompt mới.\n"
    assert stage not in loaded.config.skills[0].stages
    assert loaded.registry.route_rules is not None
    budget = loaded.registry.stages[stage].budget
    assert budget is not None
    assert loaded.registry.route_rules.roles[role].cli == ("codex", "claude")
    assert loaded.registry.route_rules.roles[role].tier == "strong"
    assert budget.max_tokens == 1234
    assert budget.max_minutes == 2.5
    assert loaded.config.profiles == base.config.profiles
    assert loaded.registry.stages[stage].inputs == base.registry.stages[stage].inputs
    enabled = av.apply_changes(changed, av.Changes(skills={stage: ("sample",)}))
    assert stage in av.load(row(enabled)).config.skills[0].stages


@pytest.mark.parametrize(
    "kind",
    [
        "empty",
        "secret",
        "large",
        "tokens",
        "zero",
        "unknown_skill",
        "unavailable_skill",
        "cli",
        "uncertified",
        "risk",
        "stage",
        "minutes",
    ],
)
def test_changes_refused(product, kind, monkeypatch):
    bundle = av.installed_bundle(*product)
    loaded = av.load(row(bundle))
    stage = loaded.config.skills[0].stages[0]
    role = loaded.registry.stages[stage].role
    capped = next(
        workflow
        for workflow in loaded.registry.workflows.values()
        if workflow.budget and workflow.budget.max_tokens
    )
    capped_stage = next(key for key in (*capped.planning, *capped.per_task) if key in loaded.config.prompts)
    assert capped.budget is not None and capped.budget.max_tokens is not None
    values = {
        "empty": dict(prompts={stage: "  "}),
        "secret": dict(prompts={stage: "sk-" + "z" * 30}),
        "large": dict(prompts={stage: "x" * (av.MAX_PROMPT_BYTES + 1)}),
        "tokens": dict(token_limit={capped_stage: capped.budget.max_tokens + 1}),
        "zero": dict(token_limit={stage: 0}),
        "unknown_skill": dict(skills={stage: ("absent",)}),
        "unavailable_skill": dict(skills={stage: ("sample",)}),
        "cli": dict(cli_order={role: ("unsupported",)}),
        "uncertified": dict(cli_order={role: ("codex",)}),
        "risk": dict(model_tier={"developer": "cheap"}),
        "stage": dict(prompts={"absent": "text"}),
        "minutes": dict(minutes={stage: -1}),
    }
    if kind == "unavailable_skill":
        bundle = bundle.model_copy(update={"skill_root_names": ()})
        # Thiếu root vẫn giữ nội dung file; loader phải đánh dấu không khả dụng.
    if kind == "uncertified":
        monkeypatch.setattr("aegisflow.execution.claude_build.CERTIFIED", frozenset())
    with pytest.raises(ValueError):
        av.apply_changes(bundle, av.Changes.model_validate(values[kind]))


@pytest.mark.parametrize(
    "field", ["write_mode", "tools", "commands", "network", "gates", "inputs", "outputs", "scripts", "rules"]
)
def test_safety_changes_cannot_be_expressed(field):
    with pytest.raises(ValueError):
        av.Changes.model_validate({field: {}})


def test_installed_bundle_rejects_secrets_and_links(product):
    root, settings = product
    prompt = next((root / "prompts/stages").glob("*.md"))
    original = prompt.read_text()
    prompt.write_text("sk-" + "z" * 30)
    with pytest.raises(av.AgentVersionError, match="snapshot_invalid"):
        av.installed_bundle(root, settings)
    prompt.write_text(original)
    prompt.unlink()
    prompt.symlink_to(root / "workflows/stages.yaml")
    with pytest.raises(av.AgentVersionError, match="snapshot_invalid"):
        av.installed_bundle(root, settings)


def test_active_pointer_keeps_old_base(product, db, owner):
    from sqlalchemy import insert

    original = av.installed_bundle(*product)
    stage = next(iter(av.load(row(original)).config.prompts))
    edited = av.apply_changes(original, av.Changes(prompts={stage: "Bản được duyệt."}))
    with db.begin():
        assert av.effective(db, original) == original.version
        assert av.base_changed(db, original) is False
        av.save(db, original, "installed", original.version)
        av.save(db, edited, "edited", original.version)
        db.execute(
            insert(t.evaluation_version).values(
                scope="global",
                revision=1,
                subject_version=edited.version,
                subject=edited.subject.model_dump(mode="json"),
                action="activate",
                profile="test",
                reason="test",
                actor_id=owner,
                command_key="test",
            )
        )
        assert av.effective(db, original) == edited.version
        assert av.base_changed(db, original) is False
        path = product[0] / f"prompts/stages/{stage}.md"
        path.write_text("Gốc thay đổi.")
        new = av.installed_bundle(*product)
        assert av.base_changed(db, new) is True
        assert av.effective(db, new) == edited.version
        assert av.load(db, edited.version).config.prompts[stage] == "Bản được duyệt."
        with pytest.raises(av.AgentVersionError, match="snapshot_missing"):
            av.load(db, "f" * 64)


def test_save_rejects_same_version_with_different_content(product, db):
    bundle = av.installed_bundle(*product)
    files = tuple(
        item.model_copy(update={"data": item.data + "\n# comment\n"})
        if item.path == "workflows/stages.yaml"
        else item
        for item in bundle.files
    )
    other = bundle.model_copy(update={"files": files})
    assert other.version == bundle.version
    with db.begin():
        av.save(db, bundle, "installed", bundle.version)
        with pytest.raises(av.AgentVersionError, match="snapshot_corrupt"):
            av.save(db, other, "installed", bundle.version)
        stored = db.execute(select(t.agent_snapshot)).one()
        assert stored.content == bundle.model_dump(mode="json")


def test_compiler_allowlist_and_cache_bound(product, monkeypatch):
    bundle = av.installed_bundle(*product)
    old = bundle.model_copy(update={"subject": bundle.subject.model_copy(update={"compiler": "c" * 64})})
    monkeypatch.setattr(ab, "COMPATIBLE_COMPILERS", frozenset({"c" * 64}))
    assert av.load(row(old)).version == old.version
    av.clear_cache()
    first = av.load(row(bundle))
    stage = first.config.skills[0].stages[0]
    for index in range(av._CACHE_SIZE + 1):
        changed = av.apply_changes(bundle, av.Changes(prompts={stage: f"Prompt {index}."}))
        av.load(row(changed))
    assert len(av._cache) == av._CACHE_SIZE
    assert bundle.version not in av._cache
    assert (first.skill_roots["shared"] / "sample/SKILL.md").is_file()


def test_all_content_and_models_are_retained(product):
    root, settings = product
    settings = settings.model_copy(
        update={"knowledge": "on", "codex_model_cheap": "fake-cheap", "codex_model_strong": "fake-strong"}
    )
    bundle = av.installed_bundle(root, settings)
    loaded = av.load(row(bundle))
    assert loaded.knowledge == "on"
    assert loaded.model_defaults == bundle.subject.models
    assert (
        next(item.model for item in loaded.model_defaults if (item.cli, item.tier) == ("codex", "cheap"))
        == "fake-cheap"
    )
    for item in bundle.files:
        assert (loaded.root / item.path).read_bytes() == item.content()
    assert any(item.encoding == "base64" for item in bundle.files)
    assert next(item.encoding for item in bundle.files if item.path.endswith("/control.bin")) == "base64"


def test_edited_prompt_cannot_remove_submission_contract(product):
    bundle = av.installed_bundle(*product)
    stage = av.load(row(bundle)).config.skills[0].stages[0]
    # Bộ soạn prompt vẫn gắn hợp đồng nộp kết quả sau prompt stage.
    from aegisflow.context.compiler import compile_prompt

    assert callable(compile_prompt)
    edited = av.load(row(av.apply_changes(bundle, av.Changes(prompts={stage: "Nội dung mới."}))))
    assert edited.config.prompts[stage] == "Nội dung mới."
    from tests.context.test_compiler import full_input

    _, manifest, sources, inputs = full_input(stage)
    packet = compile_prompt(
        manifest,
        sources,
        inputs.model_copy(update={"stage_prompt": edited.config.prompts[stage]}),
        window_tokens=100_000,
    )
    assert "Nội dung mới." in packet.text
    assert "Results only through submit_output." in packet.text
    assert all(name in packet.text for name in inputs.outputs)


def test_model_names_cannot_carry_secrets(product):
    root, settings = product
    settings = settings.model_copy(update={"codex_model_cheap": "sk-" + "z" * 30})
    with pytest.raises(av.AgentVersionError, match="snapshot_invalid"):
        av.installed_bundle(root, settings)


def test_empty_skill_directory_is_restored(product):
    root, settings = product
    folder = settings.parsed_skill_roots()["shared"] / "sample"
    for path in folder.iterdir():
        path.unlink()
    path = root / "config/skills.yaml"
    data = yaml.safe_load(path.read_text())
    data["skills"][0]["sha256"] = skill_digest(folder)
    path.write_text(yaml.safe_dump(data))
    bundle = av.installed_bundle(root, settings)
    loaded = av.load(row(bundle))
    assert loaded.config.skills[0].available is True
    assert (loaded.skill_roots["shared"] / "sample").is_dir()


def test_executable_roundtrip_and_legacy_digest(product):
    root, settings = product
    script = settings.parsed_skill_roots()["shared"] / "sample/tool.sh"
    script.write_text("#!/bin/sh\nexit 0\n")
    script.chmod(0o700)
    data = yaml.safe_load((root / "config/skills.yaml").read_text())
    data["skills"][0]["sha256"] = skill_digest(script.parent)
    (root / "config/skills.yaml").write_text(yaml.safe_dump(data))
    bundle = av.installed_bundle(root, settings)
    loaded = av.load(row(bundle))
    assert (loaded.skill_roots["shared"] / "sample/tool.sh").stat().st_mode & 0o777 == 0o700
    ordinary = ab.BundleFile(path="plain", encoding="utf-8", data="plain")
    assert "executable" not in ordinary.model_dump(mode="json")
    legacy_files = tuple(item.model_copy(update={"executable": False}) for item in bundle.files)
    legacy = bundle.model_copy(update={"files": legacy_files})
    legacy_loaded = ab.materialize(legacy, verify_subject=False)
    from aegisflow.context.agent_bundle import bundle_settings

    subject = installed_subject(
        legacy_loaded.config, bundle_settings(legacy, legacy_loaded.root), executables=()
    )
    legacy = legacy.model_copy(update={"subject": subject})
    old = row(legacy)
    for item in old.content["files"]:
        item.pop("executable", None)
    old.content_digest = ab.content_digest(old.content)
    av.clear_cache()
    assert av.load(old).version == legacy.version
    assert old.content_digest == ab.content_digest(old.content)


def test_materialize_oserror_is_transient(product, monkeypatch):
    bundle = av.installed_bundle(*product)

    def full(*args, **kwargs):
        raise OSError("disk")

    monkeypatch.setattr(Path, "write_bytes", full)
    with pytest.raises(OSError):
        ab.materialize(bundle)


def test_executable_changes_version_without_rewriting_old_snapshot(product, db):
    root, settings = product
    path = settings.parsed_skill_roots()["shared"] / "sample/SKILL.md"
    path.chmod(0o600)
    old = av.installed_bundle(root, settings)
    with db.begin():
        av.save(db, old, "installed", old.version)
    path.chmod(0o700)
    new = av.installed_bundle(root, settings)
    assert new.version != old.version
    with db.begin():
        av.save(db, new, "installed", new.version)
    assert av.load(row(old)).version == old.version


@pytest.mark.parametrize("path", ("config", ".", "skills", "skills/shared"))
def test_invalid_file_directory_conflicts_are_verdicts(product, path):
    bundle = av.installed_bundle(*product)
    invalid = bundle.model_copy(
        update={"files": (*bundle.files, ab.BundleFile(path=path, encoding="utf-8", data="data"))}
    )
    with pytest.raises(ab.AgentVersionError) as failure:
        ab.materialize(invalid)
    assert failure.value.code == "snapshot_invalid"


def test_repository_configuration_is_pinned_without_local_skill_files(product):
    root, settings = product
    path = root / "config/skills.yaml"
    data = yaml.safe_load(path.read_text())
    data["skills"][0]["projects"] = ["p1"]
    data["skills"][0]["repository"] = {"p1": "apps/web", "archived": ""}
    data["skills"][0]["available"] = True
    path.write_text(yaml.safe_dump(data))
    bundle = av.installed_bundle(root, settings)
    loaded = av.load(row(bundle))
    skill = loaded.config.skills[0]
    assert skill.projects == ("p1",)
    assert dict(skill.repository or {}) == {"p1": "apps/web", "archived": ""}
    assert not skill.available
    assert bundle.skill_directories == ()


def test_compiler_compatibility_excludes_intermediate_digest():
    assert "ac03de2fc18c640057e7deff14b1740d82841fad1b4a17ef9112cb8eabab8723" not in ab.COMPATIBLE_COMPILERS


def test_added_skill_is_in_snapshot_and_digest_follows_files(product, tmp_path, monkeypatch):
    import hashlib

    from aegisflow.context.agent_changes import AddedSkill
    from aegisflow.skills_import.unpack import SourceFile, _canonical

    bundle = av.installed_bundle(*product)
    stage = av.load(row(bundle)).config.skills[0].stages[0]
    files = (SourceFile(path="SKILL.md", data=b"Imported instructions.\n"),)
    digest = hashlib.sha256(_canonical(files)).hexdigest()
    item = AddedSkill(
        function="new-skill",
        summary="Imported skill",
        stages=(stage,),
        source_url="https://github.com/example/repo",
        commit="a" * 40,
        archive_digest=digest,
    )
    changes = av.Changes(added_skills={"new-skill": item})
    changed = av.apply_changes(bundle, changes, added={"new-skill": files})
    loaded = av.load(row(changed))
    assert (loaded.skill_roots["added"] / "new-skill" / "SKILL.md").read_bytes() == files[0].data
    skill = next(value for value in loaded.config.skills if value.id == "new-skill")
    assert skill.available and skill.archive_digest == digest
    assert not skill.order
    assert stage in skill.stages
    from typing import cast

    from aegisflow.context.skills import select_skills
    from aegisflow.context.source_tree import SourceTree
    from aegisflow.contracts.artifacts import Stack
    from aegisflow.execution.routed_adapter import RoutedAdapter
    from aegisflow.runtime import skills as runtime_skills
    from aegisflow.runtime.docker import Docker
    from aegisflow.runtime.sandbox import Grant, Limits, Snapshot, build_spec

    stack = Stack(lang=(), framework=(), ui=(), db=(), test=(), signals=())
    chosen = select_skills(stage, loaded.config, stack, None, frozenset(), ()).chosen
    adapter = SimpleNamespace(config=loaded.config, skill_roots=loaded.skill_roots)
    mounted = RoutedAdapter._skills(
        cast(RoutedAdapter, adapter), cast(SourceTree, None), chosen, tmp_path / "box-skills"
    )
    grant = Grant(
        install_id="i", attempt_id="a", request_id="r", generation=1, policy_epoch=1, writable=False
    )

    def capture(docker, directory, received_grant, *, image):
        assert (directory / "new-skill" / "SKILL.md").read_bytes() == files[0].data
        return Snapshot(volume="skill", tree_digest="a" * 64)

    monkeypatch.setattr(runtime_skills, "import_tree", capture)
    volume = runtime_skills.skills_volume(Docker("i"), grant, mounted, image="unused")
    spec = build_spec(
        grant,
        Snapshot(volume="workspace", tree_digest="b" * 64),
        Limits(),
        image="sha256:" + "c" * 64,
        skills=volume,
    )
    assert "type=volume,src=skill,dst=/skills,readonly" in spec.argv()
    assert changed.version != bundle.version
    modified = (SourceFile(path="SKILL.md", data=b"Modified instructions.\n"),)
    with pytest.raises(av.AgentVersionError) as error:
        av.apply_changes(bundle, changes, added={"new-skill": modified})
    assert error.value.code == "snapshot_invalid"
    second = item.model_copy(update={"archive_digest": hashlib.sha256(_canonical(modified)).hexdigest()})
    assert (
        av.apply_changes(
            bundle, av.Changes(added_skills={"new-skill": second}), added={"new-skill": modified}
        ).version
        != changed.version
    )
    with pytest.raises(av.AgentVersionError) as error:
        av.apply_changes(bundle, av.Changes(added_skills={"sample": item}), added={"sample": files})
    assert error.value.code == "same_name"
    assert "added_skills" not in av.Changes().model_dump(mode="json")


@pytest.mark.parametrize("kind", ("secret", "large", "path"))
def test_added_skill_rejects_unsafe_content(product, kind):
    import hashlib

    from aegisflow.context.agent_changes import AddedSkill
    from aegisflow.skills_import.unpack import FOLDER_LIMIT, SourceFile, _canonical

    bundle = av.installed_bundle(*product)
    stage = av.load(row(bundle)).config.skills[0].stages[0]
    content = (
        (b"sk" + b"-" + b"a" * 30)
        if kind == "secret"
        else b"x" * (FOLDER_LIMIT + 1 if kind == "large" else 1)
    )
    files = (SourceFile(path="../SKILL.md" if kind == "path" else "SKILL.md", data=content),)
    item = AddedSkill(
        function="new-skill",
        summary="Imported",
        stages=(stage,),
        source_url="https://github.com/example/repo",
        commit="a" * 40,
        archive_digest=hashlib.sha256(_canonical(files)).hexdigest(),
    )
    with pytest.raises(av.AgentVersionError) as error:
        av.apply_changes(bundle, av.Changes(added_skills={"new-skill": item}), added={"new-skill": files})
    assert error.value.code == "snapshot_invalid"


def test_added_repository_skill_bundle_rejects_changed_bytes(product):
    import base64
    import hashlib

    from aegisflow.context.agent_changes import AddedSkill
    from aegisflow.skills_import.unpack import SourceFile, _canonical

    bundle = av.installed_bundle(*product)
    stage = av.load(row(bundle)).config.skills[0].stages[0]
    files = (SourceFile(path="SKILL.md", data=b"Instructions.\n"),)
    item = AddedSkill(
        function="repo-skill",
        summary="Imported",
        stages=(stage,),
        repository={"project": "apps/web"},
        source_url="https://github.com/example/repo",
        commit="a" * 40,
        archive_digest=hashlib.sha256(_canonical(files)).hexdigest(),
    )
    built = av.apply_changes(
        bundle, av.Changes(added_skills={"repo-skill": item}), added={"repo-skill": files}
    )
    assert not next(
        skill for skill in av.load(row(built)).config.skills if skill.id == "repo-skill"
    ).available
    tampered = tuple(
        file.model_copy(update={"data": base64.b64encode(b"Changed.\n").decode()})
        if file.path == "skills/added/repo-skill/SKILL.md"
        else file
        for file in built.files
    )
    with pytest.raises(av.AgentVersionError):
        av.materialize(built.model_copy(update={"files": tampered}))


def test_added_skill_can_exceed_stage_limit(product):
    import copy
    import hashlib

    from aegisflow.context.agent_changes import AddedSkill
    from aegisflow.skills_import.unpack import SourceFile, _canonical

    root, settings = product
    path = root / "config/skills.yaml"
    data = yaml.safe_load(path.read_text())
    original = data["skills"][0]
    data["skills"] = [copy.deepcopy(original) | {"id": f"existing-{index}"} for index in range(10)]
    path.write_text(yaml.safe_dump(data))
    bundle = av.installed_bundle(root, settings)
    stage = original["stages"][0]
    files = (SourceFile(path="SKILL.md", data=b"Instructions.\n"),)
    item = AddedSkill(
        function="new-skill",
        summary="Imported",
        stages=(stage,),
        source_url="https://github.com/example/repo",
        commit="a" * 40,
        archive_digest=hashlib.sha256(_canonical(files)).hexdigest(),
    )
    result = av.apply_changes(
        bundle, av.Changes(added_skills={"new-skill": item}), added={"new-skill": files}
    )
    assert any(skill.id == "new-skill" for skill in av.materialize(result).config.skills)


def test_previous_compiler_still_loads_pinned_skills(product):
    bundle = av.installed_bundle(*product)
    subject = bundle.subject.model_copy(
        update={"compiler": "5ac3df151681c84a936e68697c6458aa2fff8200e57039089d7185b8228b339f"}
    )
    pinned = bundle.model_copy(update={"subject": subject})
    assert av.materialize(pinned).config.skills[0].available


def test_empty_changes_preserve_snapshot_bytes_and_version(product):
    bundle = av.installed_bundle(*product)
    unchanged = av.apply_changes(bundle, av.Changes())
    assert unchanged.model_dump_json() == bundle.model_dump_json()
    assert unchanged.version == bundle.version


def test_added_skill_refuses_existing_folder_without_config_entry(product):
    import hashlib

    from aegisflow.context.agent_changes import AddedSkill
    from aegisflow.skills_import.unpack import SourceFile, _canonical

    bundle = av.installed_bundle(*product)
    extra = ab.BundleFile(path="skills/added/new-skill/old.txt", encoding="utf-8", data="old")
    bundle = bundle.model_copy(
        update={"files": (*bundle.files, extra), "skill_root_names": (*bundle.skill_root_names, "added")}
    )
    stage = av.materialize(bundle).config.skills[0].stages[0]
    files = (SourceFile(path="SKILL.md", data=b"Instructions.\n"),)
    item = AddedSkill(
        function="new-skill",
        summary="Imported",
        stages=(stage,),
        source_url="https://github.com/example/repo",
        commit="a" * 40,
        archive_digest=hashlib.sha256(_canonical(files)).hexdigest(),
    )
    with pytest.raises(av.AgentVersionError, match="same_name"):
        av.apply_changes(bundle, av.Changes(added_skills={"new-skill": item}), added={"new-skill": files})


def test_code_map_owner_settings_do_not_change_agent_snapshot(product, db):
    from sqlalchemy import insert

    from aegisflow.effective_settings import effective

    root, settings = product
    before = av.installed_bundle(root, settings)
    db.execute(
        insert(t.safe_setting),
        [
            {"key": "code_map_prompt", "value": "on", "revision": 1, "changed_by": "owner"},
            {"key": "code_map_prompt_tokens", "value": 200, "revision": 1, "changed_by": "owner"},
        ],
    )
    after = av.installed_bundle(root, effective(db, settings))
    assert after.version == before.version
    assert digest_of(after) == digest_of(before)
    assert after.model_dump(mode="json") == before.model_dump(mode="json")


def test_disabling_ranked_skill_removes_stage_order(product):
    root, settings = product
    path = root / "config/skills.yaml"
    data = yaml.safe_load(path.read_text())
    stage = data["skills"][0]["stages"][0]
    data["skills"][0]["order"] = {stage: 1}
    path.write_text(yaml.safe_dump(data))
    bundle = av.installed_bundle(root, settings)
    changed = av.apply_changes(bundle, av.Changes(skills={stage: ()}))
    skill = av.materialize(changed).config.skills[0]
    assert stage not in skill.stages
    assert stage not in skill.order


@pytest.mark.parametrize(
    "compiler",
    (
        "67cc97b2ee2782916bf0e7505216f75b0c2258b29b2d84e79a51f6c07cb8353f",
        "513eb6a72fb2fa4b813fa785e32861829646911ea8b2a12ca83bd74cf1bd03f8",
    ),
)
def test_compiler_before_legacy_frame_fix_remains_loadable(product, compiler):
    bundle = av.installed_bundle(*product)
    pinned = bundle.model_copy(update={"subject": bundle.subject.model_copy(update={"compiler": compiler})})
    assert av.load(row(pinned)).version == pinned.version


@pytest.fixture(scope="module", params=("644a6dff", "47deca8ad50a823d5ae5cd05ac7cef9bd209458d", "31f23f28"))
def revision_product(tmp_path_factory, request):
    """Lấy đúng nguồn đã phát hành, không checkout hay sửa kho đang làm việc."""
    root = tmp_path_factory.mktemp("revision-product")
    archive = subprocess.run(
        (
            "git",
            "archive",
            request.param,
            "config",
            "workflows",
            "prompts/stages",
            "skills/builtin",
            "library",
            "scripts",
            "backend/aegisflow/context",
            "backend/aegisflow/knowledge",
            "backend/aegisflow/library",
            "backend/aegisflow/execution/stage_context.py",
        ),
        cwd=ROOT,
        check=True,
        capture_output=True,
        timeout=30,
    ).stdout
    with tarfile.open(fileobj=io.BytesIO(archive)) as source:
        source.extractall(root, filter="data")
    return root, request.param


@pytest.fixture(params=(False, True), ids=("library-off", "library-on"))
def revision_snapshot(revision_product, request):
    from aegisflow.library.bundled import bundled
    from aegisflow.settings import Settings

    root, _ = revision_product
    settings = Settings(
        database_url="unused", data_dir=root, skill_roots=f"builtin={root / 'skills/builtin'}"
    )
    bundle = av.installed_bundle(root, settings)
    if request.param:
        found = bundled(root, settings.model_copy(update={"library": "bundled"}))
        assert found is not None
        files, policy = found
        registry = load_registry(root)
        config = load_context_config(root, registry, settings.parsed_skill_roots())
        additions = tuple(
            ab.BundleFile(path="library/" + name, encoding="utf-8", data=data)
            for name, data in sorted(files.files.items())
        )
        bundle = bundle.model_copy(
            update={
                "files": (*bundle.files, *additions),
                "library_policy": policy,
                "subject": installed_subject(
                    config,
                    settings,
                    root,
                    executables=tuple(item.path for item in bundle.files if item.executable),
                    library_policy=policy,
                ),
            }
        )
    return bundle


def test_revision_644a6dff_snapshot_loads_with_computed_compiler(revision_snapshot, revision_product):
    # Cả hai chế độ của mốc gốc và của bản ngay trước sửa đều nạp được.
    expected = {
        "644a6dff": (
            "93766422a5a9e21fe60a54c1ed0ffdd2c306aff9acf5319a507e42f89a921a8e",
            "0c20a0687d517ebc7071986db3c2a4db7f5e8ab16aa03299792cf4f615985200",
        ),
        "47deca8ad50a823d5ae5cd05ac7cef9bd209458d": (
            "89a5f2f770464eb4ef00e5bb33aa655dd7437865b7e8d3136f1624855c653a16",
            "3a646af4bcc00c637e1083a88c76e6276653897530ac68fb260c6d43d56bafe1",
        ),
        "31f23f28": (
            "7cec7d9c24318f828b1df211059716b1a3061369cc4fcf45aa486808b5c9f60c",
            "507549e519c1cec5557363bfd915afbb34209b5c83cef584bed816d6f2da7ac5",
        ),
    }
    assert (
        revision_snapshot.subject.compiler
        == expected[revision_product[1]][bool(revision_snapshot.library_policy)]
    )
    assert av.load(row(revision_snapshot)).version == revision_snapshot.version


@pytest.mark.parametrize("revision_product", ("31f23f28",), indirect=True)
def test_base_released_compilers_remain_loadable(product, revision_product):
    root, _ = revision_product
    name = "aegisflow.context.released_agent_bundle"
    spec = importlib.util.spec_from_file_location(name, root / "backend/aegisflow/context/agent_bundle.py")
    assert spec is not None and spec.loader is not None
    released = importlib.util.module_from_spec(spec)
    sys.modules[name] = released
    try:
        spec.loader.exec_module(released)
        assert released.COMPATIBLE_COMPILERS <= ab.COMPATIBLE_COMPILERS
        bundle = av.installed_bundle(*product)
        for compiler in sorted(released.COMPATIBLE_COMPILERS):
            pinned = bundle.model_copy(
                update={"subject": bundle.subject.model_copy(update={"compiler": compiler})}
            )
            assert av.load(row(pinned)).version == pinned.version
    finally:
        del sys.modules[name]


@pytest.mark.parametrize("revision_product", ("31f23f28",), indirect=True)
@pytest.mark.parametrize("stage", ("plan", "implement", "reproduce", "review"))
@pytest.mark.parametrize("enabled", (False, True), ids=("map-off", "map-on"))
def test_base_code_map_changes_only_tool_guidance(revision_product, stage, enabled):
    from aegisflow.context import code_map
    from aegisflow.context.compiler import compile_prompt
    from aegisflow.runtime.code_graph import QueryItem, QueryResult
    from tests.context.test_compiler import full_input

    root, _ = revision_product
    name = "aegisflow.context.released_code_map"
    spec = importlib.util.spec_from_file_location(name, root / "backend/aegisflow/context/code_map.py")
    assert spec is not None and spec.loader is not None
    released = importlib.util.module_from_spec(spec)
    sys.modules[name] = released
    try:
        spec.loader.exec_module(released)

        def ask(questions):
            return tuple(
                QueryResult(state="found", items=(QueryItem(path="src/a.py", line=1, name="work"),))
                for _ in questions
            )

        before = released.build_code_map(
            stage, ask, files=("src/a.py",), availability="ready" if enabled else "off"
        )
        after = code_map.build_code_map(
            stage, ask, files=("src/a.py",), availability="ready" if enabled else "off"
        )
        sentence = (
            " If a code_map tool is available, use it for structural lookups and impact checks "
            "before text search or edits."
        )
        if enabled:
            assert before.text is not None and after.text is not None
            assert after.text.count(sentence) == 1
            assert after.text.replace(sentence, "") == before.text
            assert after.reason == before.reason
            assert code_map.section_tokens(after.text) <= 1500
        else:
            assert before.model_dump() == after.model_dump()
        _, manifest, sources, inputs = full_input(stage)
        old = compile_prompt(
            manifest, sources, inputs.model_copy(update={"code_map": before}), window_tokens=100_000
        )
        new = compile_prompt(
            manifest, sources, inputs.model_copy(update={"code_map": after}), window_tokens=100_000
        )
        if enabled:
            old_frame = released.prompt_section(before)[3]
            new_frame = code_map.prompt_section(after)
            assert new_frame is not None
            assert new.text.replace(new_frame[3], old_frame) == old.text
            assert tuple(part for part in new.parts if part.name != "code_map") == tuple(
                part for part in old.parts if part.name != "code_map"
            )
        else:
            assert new.text == old.text
            assert new.model_dump_json() == old.model_dump_json()
    finally:
        del sys.modules[name]


@pytest.mark.parametrize("stage", ("plan", "implement", "reproduce", "review"))
@pytest.mark.parametrize("design_choice", (None, "auto"))
def test_revision_644a6dff_prompt_bytes(revision_product, revision_snapshot, stage, design_choice):
    from aegisflow.context.compiler import compile_prompt
    from tests.context.test_compiler import full_input
    from tests.k22.test_c16 import library

    root, _ = revision_product
    name = "aegisflow.context.revision_compiler"
    spec = importlib.util.spec_from_file_location(name, root / "backend/aegisflow/context/compiler.py")
    assert spec is not None and spec.loader is not None
    original = importlib.util.module_from_spec(spec)
    sys.modules[name] = original
    try:
        spec.loader.exec_module(original)
        _, manifest, sources, inputs = full_input(stage, design_choice=design_choice)
        prompt = next(
            item.data for item in revision_snapshot.files if item.path == f"prompts/stages/{stage}.md"
        )
        inputs = inputs.model_copy(
            update={
                "stage_prompt": prompt,
                "library": library(stage)
                if revision_snapshot.library_policy and stage != "reproduce"
                else None,
            }
        )
        before = original.compile_prompt(manifest, sources, inputs, window_tokens=100_000)
        inputs = inputs.model_copy(update={"compiler_revision": revision_snapshot.subject.compiler})
        after = compile_prompt(manifest, sources, inputs, window_tokens=100_000)
        assert after.digest == before.digest
        assert after.text == before.text
        assert tuple(part.model_dump() for part in after.parts) == tuple(
            part.model_dump() for part in before.parts
        )
    finally:
        del sys.modules[name]
