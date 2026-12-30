import os
import subprocess

import pytest


@pytest.fixture
def repo(tmp_path):
    env = os.environ | {
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": "/dev/null",
        "GIT_AUTHOR_NAME": "Test",
        "GIT_AUTHOR_EMAIL": "test@example.invalid",
        "GIT_COMMITTER_NAME": "Test",
        "GIT_COMMITTER_EMAIL": "test@example.invalid",
    }

    def git(*args):
        return (
            subprocess.run(
                ["git", "-c", "core.hooksPath=/dev/null", *args],
                cwd=tmp_path,
                env=env,
                check=True,
                capture_output=True,
                timeout=10,
            )
            .stdout.decode()
            .strip()
        )

    git("init", "-q")

    def commit(files):
        for name, content in files.items():
            path = tmp_path / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(content)
        git("add", "-A")
        git("commit", "-qm", "test")
        return git("rev-parse", "HEAD")

    return tmp_path, git, commit
