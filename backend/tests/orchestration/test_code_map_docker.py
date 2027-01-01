import shutil
from types import SimpleNamespace
from typing import cast
from unittest.mock import MagicMock
from uuid import uuid4

import pytest
from sqlalchemy import select

from aegisflow.context.manifests import load_manifest
from aegisflow.db import tables as t
from aegisflow.execution import stage_context
from aegisflow.orchestration.code_graph import graph_identity, queue
from aegisflow.orchestration.worker import WorkerService
from aegisflow.runtime.code_graph import query
from aegisflow.runtime.docker import Docker
from aegisflow.settings import Settings
from tests.orchestration import test_stage_context
from tests.runtime.test_code_graph_docker import FIXTURE, git_fixture, image_id


@pytest.mark.parametrize("large", [False, True])
def test_queued_graph_reaches_stage_prompt(
    engine, db, run_seed, bind_repository, tmp_path, monkeypatch, large
):
    files = {f"src/filler{i}.ts": f"export const value{i} = {i};\n" for i in range(30)} if large else {}
    files.update(
        {
            "src/shared.ts": "export function shared() { return 1; }\n",
            **{
                f"src/caller{i}.ts": "import { shared } from './shared';\nexport const x = shared();\n"
                for i in range(3)
            },
        }
    )

    def fixture(root, unused=None):
        copytree = shutil.copytree

        def copy_with_files(source, destination, *args, **kwargs):
            result = copytree(source, destination, *args, **kwargs)
            if source != FIXTURE:
                return result
            for name, content in files.items():
                path = destination / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(content)
            return result

        with monkeypatch.context() as patch:
            patch.setattr(shutil, "copytree", copy_with_files)
            commit = git_fixture(root)
        return root, commit

    monkeypatch.setattr(test_stage_context, "_git_repo", fixture)
    item = test_stage_context.prepared("implement", run_seed, db, tmp_path)
    for parent in (tmp_path, tmp_path.parent, tmp_path.parent.parent):
        parent.chmod(0o755)
    project, commit = item["project"], item["data"].base_sha
    repository = bind_repository(project, remote_sha=commit, clone_path=str(item["root"]))
    with engine.begin() as conn:
        queue(conn, project, repository, commit, "task", request_id=item["request"])
    install = "k30-prompt-" + uuid4().hex
    service = WorkerService(
        engine,
        MagicMock(),
        MagicMock(),
        MagicMock(),
        MagicMock(),
        "",
        data_dir=tmp_path,
        docker=cast(Docker, SimpleNamespace(install_id=install)),
        settings=Settings(database_url="unused", data_dir=tmp_path, graph_image=image_id()),
    )
    assert service.graph_cycle is not None
    assert service.graph_cycle.run(lambda: False)
    with engine.connect() as conn:
        assert conn.scalar(select(t.code_graph.c.state).where(t.code_graph.c.commit_sha == commit)) == "ready"
    callers = query(
        item["root"],
        tmp_path,
        graph_identity(project, repository),
        commit,
        "callers",
        "changed",
        install=install,
    )
    assert {"first.py", "second.py", "tests/check_core.py"} <= {entry.path for entry in callers.items}
    result = stage_context.prepare_stage(
        engine,
        clone=item["root"],
        config=item["config"],
        registry=item["registry"],
        stage_input=item["data"],
        certified=frozenset({("claude", "read"), ("claude", "edit")}),
        window_tokens=100_000,
        code_map_prompt=True,
        code_map_data_dir=tmp_path,
        code_map_install=install,
    )
    record = load_manifest(db, project, item["lease"].attempt_id)
    assert record is not None
    if large:
        assert "src/shared.ts:1 shared" in result.packet.text
        assert any(part.name == "code_map" for part in record.parts)
    else:
        assert record.manifest.code_map_reason == "small_repository"
        assert all(part.name != "code_map" for part in record.parts)
