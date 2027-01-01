"""Kiểm lệnh Bash bằng Docker/Git giả, không chạm bản cài của chủ máy."""

import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]

FAKE = """#!{python}
import json, os, pathlib, signal, sys
args = sys.argv[1:]
root = pathlib.Path(os.environ['FAKE_ROOT'])
with (root / 'calls').open('a') as f:
    f.write(json.dumps([pathlib.Path(sys.argv[0]).name, *args]) + '\\n')
joined = ' '.join(args)
point = os.environ.get('FAIL_AT')
matches = args[-3:] == ['stop', '--timeout', '60'] if point == 'stop-all' else bool(point and point in joined)
if matches and not (root / 'failed').exists():
    (root / 'failed').touch()
    if os.environ.get('INTERRUPT'):
        os.kill(os.getppid(), signal.SIGKILL)
    sys.exit(1)
if pathlib.Path(sys.argv[0]).name == 'git':
    if args[:1] == ['-C']: args = args[2:]
    if args[:2] == ['status', '--porcelain']: print(os.environ.get('DIRTY', ''))
    elif args[:2] == ['branch', '--show-current']: print(os.environ.get('BRANCH', 'main'))
    elif args[:2] == ['rev-parse', 'HEAD']: print('b' * 40 if (root / 'pulled').exists() else 'a' * 40)
    elif args[:1] == ['pull']: (root / 'pulled').touch()
    sys.exit(0)
if os.environ.get('FOREIGN') and '--format' in args and 'label=com.docker.compose.project=p-unit' in args:
    print('foreign-container another-install')
elif (args[:2] in (['container', 'ls'], ['network', 'ls'], ['image', 'ls'])
      and '-q' in args and 'label=aegisflow.install=p-unit' in args):
    print('owned-' + args[0])
elif args[:1] == ['info']: print('x86_64')
elif args[:2] == ['compose', 'version']: print('5.8.1')
elif args[:2] == ['image', 'inspect']:
    if 'aegisflow.install' in joined:
        print('foreign' if os.environ.get('FOREIGN_IMAGE') else os.environ['YUCREW_INSTALL'])
    else: print('sha256:' + 'a' * 64)
elif '--home-pause' in args: print('resume')
elif '--home-override' in args: print('{"services":{}}')
elif 'backup' in args:
    home = pathlib.Path(os.environ['YUCREW_HOME'])
    bundle = home / 'backups' / 'bundle-test'
    bundle.mkdir(parents=True, exist_ok=True)
    (bundle / 'manifest.json').write_text('{}')
    print(bundle)
elif 'owner-init' in args:
    marker = root / 'owner'
    if marker.exists(): sys.exit(3)
    marker.touch()
"""


@pytest.fixture
def shell(tmp_path):
    binary = tmp_path / "bin"
    binary.mkdir()
    for tool in ("docker", "git"):
        path = binary / tool
        path.write_text(FAKE.replace("{python}", sys.executable))
        path.chmod(0o755)
    home = tmp_path / "home"
    env = dict(
        os.environ,
        PATH=f"{binary}:{os.environ['PATH']}",
        YUCREW_HOME=str(home),
        YUCREW_INSTALL="p-unit",
        FAKE_ROOT=str(tmp_path),
    )

    def run(*args, answer="", **extra):
        return subprocess.run(
            ("bash", str(ROOT / "yucrew"), *args),
            env=env | extra,
            input=answer,
            capture_output=True,
            text=True,
            timeout=20,
        )

    def calls():
        path = tmp_path / "calls"
        return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []

    return home, run, calls


def test_install_twice_keeps_private_secrets_and_owner(shell):
    home, run, calls = shell
    first = run("install", "--execution", "simulated")
    assert first.returncode == 0, first.stderr
    original = {p.name: p.read_bytes() for p in (home / "secrets").iterdir()}
    second = run("install", "--execution", "simulated")
    assert second.returncode == 0, second.stderr
    assert original == {p.name: p.read_bytes() for p in (home / "secrets").iterdir()}
    assert home.stat().st_mode & 0o777 == 0o700
    assert all(p.stat().st_mode & 0o777 == 0o600 for p in (home / "secrets").iterdir())
    recorded = json.dumps(calls()) + first.stdout + first.stderr + second.stdout + second.stderr
    assert all(value.decode().strip() not in recorded for value in original.values())
    assert any("owner-init" in call and "-T" not in call for call in calls())
    assert all("--env-file" in call for call in calls() if call[1:2] == ["compose"] and "version" not in call)


def test_refused_restore_changes_nothing(shell):
    _, run, calls = shell
    assert run("install").returncode == 0
    before = len(calls())
    result = run("restore", "bundle-test")
    assert result.returncode != 0
    assert not any("stop" in call or "restore" in call for call in calls()[before:])


def test_uninstall_filters_every_removal_and_keeps_data(shell):
    home, run, calls = shell
    assert run("install").returncode == 0
    (home / "data" / "keep").touch()
    assert run("uninstall").returncode == 0
    assert (home / "data" / "keep").exists()
    assert any("label=aegisflow.install=p-unit" in call for call in calls())
    assert not any("prune" in call or "--rmi" in call for call in calls())
    removed = [call for call in calls() if "rm" in call and "--rm" not in call]
    assert len(removed) == 3
    assert all(any(argument.startswith("owned-") for argument in call) for call in removed)
    assert not any("foreign-container" in call for call in calls())
    assert run("uninstall", "--delete-data", "wrong").returncode != 0
    assert (home / "data" / "keep").exists()


@pytest.mark.parametrize("extra", [{"DIRTY": " M changed"}, {"BRANCH": "other"}])
def test_update_refuses_changed_checkout(shell, extra):
    _, run, calls = shell
    assert run("install").returncode == 0
    before = len(calls())
    assert run("update", **extra).returncode != 0
    assert not any("pull" in call for call in calls()[before:])


@pytest.mark.parametrize(
    "point",
    [
        "image inspect",
        "backup",
        "verify-backup",
        "pull",
        "build",
        "stop --timeout 60 worker",
        "stop-all",
        "--home-override",
        "run --rm -T migrate",
        "up --detach --wait",
    ],
)
@pytest.mark.parametrize("interrupted", [False, True])
def test_update_recovers_every_interrupted_step(shell, point, interrupted):
    home, run, calls = shell
    assert run("install").returncode == 0
    failed = run("update", FAIL_AT=point, INTERRUPT="1" if interrupted else "")
    assert failed.returncode != 0
    recovered = run("start")
    assert recovered.returncode == 0, recovered.stderr
    assert not (home / "update-state").exists()
    assert any("up" in call for call in calls())
    if point in ("stop-all", "--home-override", "run --rm -T migrate", "up --detach --wait"):
        assert any("--home-reset" in call for call in calls())
        assert any("restore" in call for call in calls())
        assert any("--github-checked" in call for call in calls())


def test_config_is_data_never_shell(shell):
    home, run, _ = shell
    assert run("install").returncode == 0
    sentinel = home / "executed"
    (home / "config").write_text(f"YUCREW_EXECUTION=$(touch {sentinel})\n")
    assert run("start").returncode != 0
    assert not sentinel.exists()


def test_update_success_publishes_one_revision(shell):
    home, run, calls = shell
    assert run("install").returncode == 0
    assert run("update").returncode == 0
    assert (home / "revision").read_text().strip() == "b" * 40
    assert not (home / "update-state").exists()
    assert any("verify-backup" in call for call in calls())
    assert any("migrate" in call for call in calls())


def test_enable_requires_explicit_acceptance(shell):
    _, run, calls = shell
    assert run("install").returncode == 0
    assert run("enable", "codex").returncode != 0
    assert not any("runtime-enable" in call for call in calls())


def test_home_symlink_is_refused(shell, tmp_path):
    home, run, _ = shell
    other = tmp_path / "other"
    other.mkdir()
    home.symlink_to(other, target_is_directory=True)
    assert run("install").returncode != 0
    assert list(other.iterdir()) == []


def test_foreign_compose_project_is_never_removed(shell):
    home, run, calls = shell
    assert run("install").returncode == 0
    before = len(calls())
    assert run("uninstall", FOREIGN="1").returncode != 0
    assert home.is_dir()
    assert not any("down" in call or "rm" in call for call in calls()[before:])


def test_certification_receives_readonly_config(shell):
    home, run, calls = shell
    assert run("install").returncode == 0
    assert run("certify", "claude").returncode == 0
    certify = next(call for call in calls() if "--certify" in call)
    assert f"{home}/config:{home}/config:ro" in certify
    record = next(call for call in calls() if "runtime-certify" in call)
    assert record[-2:] == ["--report", f"{home}/data/certification/claude/report.json"]


def test_failed_certification_does_not_record_or_enable_profile(shell):
    home, run, calls = shell
    assert run("install").returncode == 0
    before = len(calls())
    result = run("certify", "claude", FAIL_AT="--certify")
    assert result.returncode != 0
    assert not any("runtime-certify" in call for call in calls()[before:])


def test_interrupted_restart_after_restore_does_not_restore_twice(shell):
    home, run, calls = shell
    assert run("install").returncode == 0
    assert run("update", FAIL_AT="run --rm -T migrate", INTERRUPT="1").returncode != 0
    (home.parent / "failed").unlink()
    assert run("start", FAIL_AT="up --detach --wait --wait-timeout", INTERRUPT="1").returncode != 0
    restores = sum("--home-reset" in call for call in calls())
    assert run("start").returncode == 0
    assert sum("--home-reset" in call for call in calls()) == restores


def test_new_version_is_committed_before_enabling_work(shell):
    home, run, calls = shell
    assert run("install").returncode == 0
    assert run("update", FAIL_AT="service-resume", INTERRUPT="1").returncode != 0
    assert run("start").returncode == 0
    assert (home / "revision").read_text().strip() == "b" * 40
    assert not any("--home-reset" in call for call in calls())
    pause = next(index for index, call in enumerate(calls()) if "--home-pause" in call)
    backup = next(index for index, call in enumerate(calls()) if "backup" in call)
    assert pause < backup


@pytest.mark.parametrize("changed", ["branch", "commit"])
def test_reinstall_cannot_retag_a_different_checkout_as_the_installed_revision(shell, changed):
    home, run, calls = shell
    assert run("install").returncode == 0
    extra = {"BRANCH": "other"} if changed == "branch" else {}
    if changed == "commit":
        (home.parent / "pulled").touch()
    before = len(calls())
    assert run("install", **extra).returncode != 0
    assert not any("build" in call for call in calls()[before:])
    assert (home / "branch").read_text().strip() == "main"


def test_build_never_retags_a_foreign_image(shell):
    _, run, calls = shell
    assert run("install", FOREIGN_IMAGE="1").returncode != 0
    assert not any("build" in call for call in calls())


def test_install_refuses_a_folder_it_did_not_create(shell):
    home, run, calls = shell
    (home / "data").mkdir(parents=True)
    home.chmod(0o700)
    (home / "data" / "real").write_text("keep")
    result = run("install")
    assert result.returncode != 0 and "home_not_empty" in result.stderr
    assert (home / "data" / "real").read_text() == "keep"
    assert not (home / "secrets").exists()
    assert not any("build" in call for call in calls())


def test_interrupted_first_install_can_continue(shell):
    _, run, _ = shell
    assert run("install", FAIL_AT="build", INTERRUPT="1").returncode != 0
    result = run("install")
    assert result.returncode == 0, result.stderr


def test_delete_data_removes_only_what_the_command_created(shell):
    home, run, _ = shell
    assert run("install").returncode == 0
    (home / "my-notes").write_text("keep")
    result = run("uninstall", "--delete-data", "p-unit")
    assert result.returncode == 0, result.stderr
    assert [p.name for p in home.iterdir()] == ["my-notes"]


def test_delete_data_leaves_no_folder_behind(shell):
    home, run, _ = shell
    assert run("install").returncode == 0
    assert run("uninstall", "--delete-data", "p-unit").returncode == 0
    assert not home.exists()


def test_delete_data_refuses_another_home_before_touching_docker(shell):
    home, run, calls = shell
    assert run("install").returncode == 0
    (home / ".aegisflow-home").write_text("other\n")
    before = len(calls())
    assert run("uninstall", "--delete-data", "p-unit").returncode != 0
    assert (home / "secrets" / "key").exists()
    assert not any("down" in call or "rm" in call for call in calls()[before:])


def test_restoring_the_same_backup_twice_keeps_both_previous_folders(shell):
    home, run, calls = shell
    assert run("install").returncode == 0
    assert run("backup").returncode == 0
    for mark in ("first", "second"):
        (home / "data" / mark).touch()
        before = len(calls())
        result = run("restore", "bundle-test", answer="p-unit\n")
        assert result.returncode == 0, result.stderr
        names = [" ".join(call) for call in calls()[before:]]
        backup = next(i for i, call in enumerate(names) if " backup" in call)
        assert names[backup].endswith("--keep bundle-test")
        assert backup < next(i for i, call in enumerate(names) if "--home-reset" in call)
        time.sleep(1.1)
    kept = {p.name for folder in (home / "restore-preserved").iterdir() for p in folder.rglob("*")}
    assert {"first", "second"} <= kept


def test_restore_without_a_fresh_backup_needs_a_second_yes(shell):
    home, run, calls = shell
    assert run("install").returncode == 0
    assert run("backup").returncode == 0
    before = len(calls())
    assert run("restore", "bundle-test", answer="p-unit\n", FAIL_AT="backup --target").returncode != 0
    assert not any("--home-reset" in call for call in calls()[before:])
    (home.parent / "failed").unlink()
    result = run("restore", "bundle-test", answer="p-unit\nreplace\n", FAIL_AT="backup --target")
    assert result.returncode == 0, result.stderr


def test_restore_of_a_damaged_backup_stops_nothing(shell):
    _, run, calls = shell
    assert run("install").returncode == 0
    assert run("backup").returncode == 0
    before = len(calls())
    assert run("restore", "bundle-test", answer="p-unit\n", FAIL_AT="verify-backup").returncode != 0
    assert not any("stop" in call or "--home-reset" in call for call in calls()[before:])


def test_failed_first_install_keeps_its_name_and_can_be_removed(shell):
    home, run, calls = shell
    named = {"YUCREW_INSTALL": ""}
    assert "build_web_failed" in run("install", FAIL_AT="web.Dockerfile", **named).stderr
    name = (home / ".aegisflow-home").read_text().strip()
    assert not (home / "compose-vars").exists()
    before = len(calls())
    removed = run("uninstall", "--delete-data", name, **named)
    assert removed.returncode == 0, removed.stderr
    assert any(f"label=aegisflow.install={name}" in call for call in calls()[before:])
    assert not (home / "secrets").exists()


def test_admin_password_login_is_forwarded(shell):
    _, run, calls = shell
    assert run("install").returncode == 0
    assert run("admin", "password-login", "off").returncode == 0
    assert any(call[-3:] == ["--admin", "password-login", "off"] for call in calls())


def test_graph_image_built_and_digest_supplied_to_worker(shell):
    _, run, calls = shell
    assert run("install").returncode == 0
    assert any(
        call[1:2] == ["build"] and any(arg.endswith("/deploy/runtime/graph.Dockerfile") for arg in call)
        for call in calls()
    )
    import yaml

    compose = yaml.safe_load((ROOT / "deploy/compose.home.yaml").read_text())
    assert "YUCREW_GRAPH_IMAGE" in compose["services"]["worker"]["environment"]


def test_graph_image_build_failure_does_not_break_install(shell):
    _, run, calls = shell
    result = run("install", FAIL_AT="graph.Dockerfile")
    assert result.returncode == 0
    assert any("graph.Dockerfile" in " ".join(call) for call in calls())


def test_ci_builds_graph_image_with_install_label():
    script = (ROOT / "scripts/ci-images.sh").read_text()
    assert "aegisflow-graph:ci-images" in script
    assert "deploy/runtime/graph.Dockerfile" in script
    assert "aegisflow.install=ci-images" in script


def test_ci_graph_build_requires_the_existing_pinned_base():
    script = (ROOT / "scripts/ci-images.sh").read_text()
    assert "deploy/runtime/{checks,node,sandbox}.Dockerfile" in script
    assert 'docker image inspect "$graph_base"' in script


def test_ci_refuses_foreign_graph_image_tag():
    script = (ROOT / "scripts/ci-images.sh").read_text()
    assert 'index .Config.Labels "aegisflow.install"' in script
    assert '"$graph_label" == ci-images' in script


def test_graph_image_survives_start_stop_and_failed_reinstall(shell):
    home, run, _ = shell
    assert run("install").returncode == 0
    before = next(
        line
        for line in (home / "compose-vars").read_text().splitlines()
        if line.startswith("YUCREW_GRAPH_IMAGE=")
    )
    assert before == "YUCREW_GRAPH_IMAGE=sha256:" + "a" * 64
    assert run("stop").returncode == 0
    assert before in (home / "compose-vars").read_text().splitlines()
    assert run("start").returncode == 0
    assert before in (home / "compose-vars").read_text().splitlines()
    assert run("install").returncode == 0
    assert before in (home / "compose-vars").read_text().splitlines()
    result = run("install", FAIL_AT="graph.Dockerfile")
    assert result.returncode == 0
    assert "Code map is not available" in result.stderr
    assert before in (home / "compose-vars").read_text().splitlines()


def test_rollback_pins_graph_image_alongside_other_images(shell):
    home, run, calls = shell
    assert run("install").returncode == 0
    variables = home / "compose-vars"
    variables.write_text(
        variables.read_text().replace(
            "YUCREW_GRAPH_IMAGE=sha256:" + "a" * 64, "YUCREW_GRAPH_IMAGE=aegisflow-graph:p-unit-old"
        )
    )
    assert run("update", FAIL_AT="run --rm -T migrate").returncode != 0
    assert "YUCREW_GRAPH_IMAGE=sha256:" + "a" * 64 in variables.read_text().splitlines()
    assert any(
        call[-1] == "aegisflow-graph:p-unit-old" and call[1:3] == ["image", "inspect"] for call in calls()
    )


def test_graph_build_failure_reports_unavailability(shell):
    home, run, _ = shell
    result = run("install", FAIL_AT="graph.Dockerfile")
    assert result.returncode == 0
    assert "Code map is not available" in result.stderr
    assert "YUCREW_GRAPH_IMAGE=unavailable" in (home / "compose-vars").read_text().splitlines()
