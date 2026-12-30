from aegisflow.execution.adapter import StageInput
from aegisflow.execution.stage_context import lease_of


def test_lease_of_preserves_authority_fields():
    value = StageInput(
        project_id="project",
        request_id="request",
        request_key="REQ-1",
        title="Title",
        description=None,
        workflow="small-change",
        touches_ui=False,
        touches_backend=True,
        stage_id="context_pack",
        task_key=None,
        run_id="run",
        attempt_id="attempt",
        generation=1,
        policy_epoch=7,
        plan_version=1,
        base_sha="a" * 40,
        head_sha=None,
        snapshot_id="snapshot",
        artifacts={},
    )
    lease = lease_of(value)
    assert (lease.project_id, lease.request_id, lease.run_id, lease.attempt_id) == (
        value.project_id,
        value.request_id,
        value.run_id,
        value.attempt_id,
    )
    assert lease.generation == value.generation
    assert lease.policy_epoch == 7


def test_write_context_pack_reads_pinned_commit(tmp_path):
    import os
    import subprocess

    from aegisflow.context.config import ContextConfig
    from aegisflow.contracts.artifacts import ContextPack, parse_artifact
    from aegisflow.execution.stage_context import write_context_pack

    env = os.environ | {
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": "/dev/null",
        "GIT_AUTHOR_NAME": "Test",
        "GIT_AUTHOR_EMAIL": "test@example.invalid",
        "GIT_COMMITTER_NAME": "Test",
        "GIT_COMMITTER_EMAIL": "test@example.invalid",
    }

    def git(*args, data=None):
        return (
            subprocess.run(
                ["git", "-c", "core.hooksPath=/dev/null", *args],
                cwd=tmp_path,
                env=env,
                input=data,
                capture_output=True,
                check=True,
                timeout=10,
            )
            .stdout.strip()
            .decode()
        )

    git("init", "-q")
    blob = git("hash-object", "-w", "--stdin", data=b"hello\n")
    tree = git("mktree", data=f"100644 blob {blob}\treadme.txt\n".encode())
    sha = git("commit-tree", tree, data=b"test\n")
    output = tmp_path / "output"
    output.mkdir()
    write_context_pack(
        tmp_path, sha, ContextConfig(profiles={}, skills=(), scripts={}, prompts={}, digest="a" * 64), output
    )
    pack = parse_artifact("context_pack", (output / "context_pack.json").read_bytes())
    assert isinstance(pack, ContextPack)
    assert pack.base_sha == sha
    assert pack.config_digest == "a" * 64
    assert pack.tree == ("readme.txt",)
