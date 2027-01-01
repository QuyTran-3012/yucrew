"""Bộ thực thi giả cho mọi stage."""

from collections.abc import Callable, Mapping
from hashlib import sha256
from pathlib import Path
from typing import Literal

from aegisflow.contracts.artifacts import Acceptance
from aegisflow.contracts.base import canonical_json
from aegisflow.contracts.entities import ErrorKind
from aegisflow.contracts.usage import UsageRecord
from aegisflow.execution.adapter import AdapterStopped, StageInput, StageResult
from aegisflow.execution.fake_delivery_content import BUILDERS as DELIVERY_BUILDERS
from aegisflow.execution.fake_plan_content import BUILDERS as PLAN_BUILDERS
from aegisflow.execution.fake_plan_content import _acceptance, _plan
from aegisflow.orchestration.outputs import adapter_outputs, file_name
from aegisflow.orchestration.registry import Registry

BUILDERS = PLAN_BUILDERS | DELIVERY_BUILDERS


class FakeAdapter:
    def __init__(
        self,
        registry: Registry,
        *,
        tasks: Mapping[str, tuple[str, ...]] | None = None,
        script: Mapping[
            tuple[str, str | None, int],
            ErrorKind | Literal["report", "no receipt", "partial receipt", "over budget"],
        ]
        | None = None,
    ) -> None:
        self.registry = registry
        self.tasks = dict(tasks or {})
        self.script = dict(script or {})
        self.calls: dict[tuple[str, str | None], int] = {}

    def executor(self, stage_input: StageInput) -> str:
        return "simulated"

    def run(self, stage_input: StageInput, output_dir: Path, stop: Callable[[], bool]) -> StageResult:
        pair = (stage_input.stage_id, stage_input.task_key)
        count = self.calls.get(pair, 0) + 1
        self.calls[pair] = count
        error = self.script.get((*pair, count))
        stage = self.registry.stages[stage_input.stage_id]
        receipts: tuple[UsageRecord, ...] = ()
        if stage.budget is not None and stage.budget.max_tokens is not None and error != "no receipt":
            receipts = (
                UsageRecord(
                    provider="simulated",
                    adapter_namespace="fake",
                    adapter_call_key=stage_input.attempt_id,
                    input_total=stage.budget.max_tokens if error == "over budget" else 100,
                    output_total=None if error == "partial receipt" else 16,
                ),
            )
        if isinstance(error, ErrorKind):
            return StageResult(error_kind=error, receipts=receipts)
        names = sorted(adapter_outputs(stage, stage_input.workflow, stage_input.design_choice))
        head = (
            sha256(f"{stage_input.run_id}:{stage_input.generation}".encode()).hexdigest()[:40]
            if set(names) & {"diff", "patch"}
            else None
        )
        builder_input = stage_input.model_copy(update={"head_sha": head or stage_input.head_sha})
        acceptance = (
            Acceptance.model_validate_json(stage_input.artifacts["acceptance"].content)
            if "acceptance" in stage_input.artifacts
            else _acceptance()
        )
        key = stage_input.task_key or next(iter(self.tasks), "TASK-001")
        for name in names:
            if stop():
                raise AdapterStopped()
            value = (
                _plan(
                    builder_input,
                    stage_input.plan_version,
                    stage_input.base_sha,
                    acceptance,
                    self.registry,
                    key,
                    self.tasks,
                ).model_dump(mode="json")
                if name == "plan"
                else BUILDERS[name](
                    builder_input,
                    stage_input.plan_version,
                    stage_input.base_sha,
                    acceptance,
                    self.registry,
                    key,
                )
            )
            if error == "report" and isinstance(value, dict):
                if name in {"verify", "design_check", "browser_qa", "security"}:
                    value["passed"] = False
                elif name == "review":
                    value["verdict"] = "changes"
                    value["must_fix"] = [
                        dict(
                            task_key=next(iter(self.tasks), "TASK-001"),
                            file="README.md",
                            problem="Issue",
                            fix="Fix",
                        )
                    ]
            raw = value.encode() if isinstance(value, str) else canonical_json(value)
            (output_dir / file_name(name)).write_bytes(raw)
        return StageResult(head_sha=head, receipts=receipts)
