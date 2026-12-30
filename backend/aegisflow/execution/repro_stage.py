"""Worker xác nhận ca tái hiện trên base."""

import logging
from datetime import UTC, datetime
from pathlib import Path

from pydantic import ValidationError

from aegisflow.context.source_tree import SourceTree
from aegisflow.contracts.artifacts import Repro
from aegisflow.contracts.entities import ErrorKind, Scope
from aegisflow.delivery.candidate import DeliveryRejected
from aegisflow.delivery.git import GitFailed, apply_patch, commit_tree, keep
from aegisflow.execution.adapter import AdapterStopped
from aegisflow.execution.system_stages import OWNER_REASONS
from aegisflow.orchestration.outputs import file_name
from aegisflow.quality.errors import ReportRejected
from aegisflow.quality.repro import file_digests, prove_failure, repro_patch_problem
from aegisflow.quality.runner import Cancelled, CheckBlocked, run_checks

log = logging.getLogger(__name__)


def confirm_repro(
    *,
    docker,
    clone,
    stage_input,
    plan,
    scripts,
    grant,
    output_dir: Path,
    stop,
    checks=run_checks,
    install=None,
    packages_on=False,
    on_blocked=None,
):
    patch_path = output_dir / file_name("patch")
    repro_path = output_dir / file_name("repro")
    accepted = False

    def refuse(reason, kind):
        log.info("repro_stage %s", reason)
        return kind

    try:
        if stop():
            raise AdapterStopped()
        repro = Repro.model_validate_json(repro_path.read_bytes())
        script = next((s for s in scripts if s.id == repro.command and s.suite in plan.required_suites), None)
        if script is None:
            return refuse("command_invalid", ErrorKind.ARTIFACT_INVALID)
        tree = apply_patch(clone, stage_input.base_sha, patch_path.read_bytes())
        sha = commit_tree(clone, tree, stage_input.base_sha, message="AegisFlow repro", at=datetime.now(UTC))
        problem = repro_patch_problem(clone, stage_input.base_sha, sha, test_file=repro.file)
        if problem:
            return refuse(
                problem,
                ErrorKind.ARTIFACT_INVALID if problem == "test_missing" else ErrorKind.SCOPE_VIOLATION,
            )
        keep(clone, f"refs/aegisflow/{stage_input.request_id}/{stage_input.task_key}/repro", sha)
        receipt = checks(
            docker,
            SourceTree(clone, sha),
            scripts=(script,),
            grant=grant.model_copy(update={"writable": False}),
            scope=Scope.TASK,
            snapshot_id=stage_input.snapshot_id,
            head_sha=sha,
            stop=stop,
            install=install,
            packages_on=packages_on,
        )
        if stop():
            raise AdapterStopped()
        if receipt.verify is None and receipt.blocked in OWNER_REASONS and on_blocked:
            # Cùng mã mà verify gửi lên request, để chủ sở hữu biết phải làm gì.
            on_blocked(receipt.blocked)
        verdict = prove_failure(receipt, suite=script.suite, test_id=repro.test_id)
        if not verdict.accepted:
            reason = verdict.reason or "refused"
            kind = (
                ErrorKind.ENVIRONMENT_MISSING
                if reason == "environment_missing"
                else ErrorKind.TIMEOUT
                if reason == "timeout"
                else ErrorKind.TEST_FAIL
            )
            return refuse(reason, kind)
        command = (
            next((c for c in receipt.verify.commands if c.cmd == script.id), None) if receipt.verify else None
        )
        if command is None or command.exit_code is None or command.exit_code == 0:
            return refuse("command_missing", ErrorKind.TEST_FAIL)
        measured = repro.model_copy(
            update={
                "exit_code": command.exit_code,
                "output_tail": command.output_tail,
                "failed_before_fix": True,
                "failure_signature": "assertion",
                "test_sha256": file_digests(clone, sha, (repro.file,))[repro.file],
            }
        )
        repro_path.write_text(measured.model_dump_json())
        accepted = True
        return None
    except Cancelled:
        raise AdapterStopped() from None
    except CheckBlocked as error:
        if error.code == "environment_missing":
            return refuse("environment_missing", ErrorKind.ENVIRONMENT_MISSING)
        return refuse("check_blocked", ErrorKind.TEST_FAIL)
    except ReportRejected:
        return refuse("report_invalid", ErrorKind.TEST_FAIL)
    except (OSError, ValueError, ValidationError, GitFailed, DeliveryRejected):
        return refuse("artifact_invalid", ErrorKind.ARTIFACT_INVALID)
    finally:
        if not accepted:
            patch_path.unlink(missing_ok=True)
            repro_path.unlink(missing_ok=True)
