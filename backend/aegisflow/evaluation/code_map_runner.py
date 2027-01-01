"""Lệnh đo đối chứng; chỉ in metadata đã giới hạn."""

import argparse
import os
import sys
from pathlib import Path

from aegisflow.evaluation.code_map_repository import validate_source_repository
from aegisflow.evaluation.code_map_trial import (
    Run,
    Slot,
    render,
    report,
    run_schedule,
    schedule,
)
from aegisflow.settings import Settings


def arm_settings(base: Settings, arm: str) -> Settings:
    return base.model_copy(update={"code_map_prompt": arm, "impact_check": True})


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Đo implement + verify bằng worker thật, plan một task thủ công.",
        epilog=(
            "Ứng dụng đã cài: /opt/aegisflow/backend/.venv/bin/python "
            "/opt/aegisflow/scripts/measure-code-map.py --runs 3 --expect-per-run N "
            "--max-tokens M --out /var/lib/aegisflow/measurement. "
            "Thêm --source-repository /source với kho Git chứa revision đã ghim, mount chỉ đọc. "
            "Chạy bằng user worker cùng YUCREW_* như worker; gắn thư mục dữ liệu cùng đường dẫn, "
            "binary CLI đã runtime-certify, key_file, Docker socket và mã ứng dụng /opt/aegisflow. "
            "PostgreSQL scratch aegisflow_test qua YUCREW_TEST_DATABASE_URL cần quyền CREATE SCHEMA. "
            "Dùng Settings.from_env và builder của worker; runtime-certify --report chỉ nhập chứng nhận. "
            "Đo thật chỉ do người điều phối chạy; --dry-run không dùng tài khoản thật. "
            "YUCREW_GRAPH_IMAGE phải là digest image Graphify đã cài, không tải image."
        ),
    )
    parser.add_argument("--runs", type=int, default=3)
    parser.add_argument("--expect-per-run", type=int, required=True)
    parser.add_argument("--max-tokens", type=int, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--source-repository", type=Path, help="Kho Git chứa revision đã ghim (chỉ đọc).")
    parser.add_argument("--only-one", nargs=2, metavar=("ARM", "TASK"))
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)
    try:
        slots = schedule(args.runs)
        if args.only_one:
            arm, task = args.only_one
            if arm not in ("off", "on") or task not in ("task-1", "task-2"):
                raise ValueError("invalid_slot")
            slots = tuple(s for s in slots if (s.arm, s.task) == (arm, task))[:1]
        if args.dry_run:
            base = Settings(
                database_url="unused",
                data_dir=Path("/tmp/measurement"),
                execution="claude",
                graph_image=os.environ.get("YUCREW_GRAPH_IMAGE"),
            )
        else:
            base = Settings.from_env(os.environ)
            if base.execution != "claude":
                raise ValueError("real_runtime_required")
        cli = "codex" if base.codex_path is not None and base.claude_path is None else "claude"
        model = "fake-cli" if args.dry_run else base.model_for(cli, "strong")
        # Kiểm tên trước khi in để không nhận email, đường dẫn hoặc secret từ môi trường.
        report(model, (), completed=False)
        print(
            f"runs={len(slots)} cli={cli} model={model} "
            f"estimate={len(slots) * args.expect_per_run} limit={args.max_tokens}",
            flush=True,
        )
        if args.expect_per_run <= 0 or args.max_tokens <= 0:
            raise ValueError("invalid_budget")
        if len(slots) * args.expect_per_run > args.max_tokens:
            raise ValueError("estimate_exceeds_limit")
        if args.out.exists():
            raise ValueError("output_exists")
        from aegisflow.evaluation.code_map_worker import execute

        root = Path(__file__).resolve().parents[3]
        source_repository = args.source_repository if args.source_repository is not None else root
        validate_source_repository(source_repository)
        scratch_url = os.environ.get("YUCREW_TEST_DATABASE_URL")
        if scratch_url is None:
            raise ValueError("scratch_database_required")
        if base.graph_image is None:
            raise ValueError("graph_image_required")
        args.out.mkdir(parents=True, mode=0o700)

        def run(slot: Slot) -> Run:
            print(f"round={slot.round} arm={slot.arm} task={slot.task}", flush=True)
            return execute(
                slot,
                root=root,
                scratch_url=scratch_url,
                base=arm_settings(base, slot.arm),
                dry_run=args.dry_run,
                cli=cli,
                source_repository=source_repository,
            )

        runs = run_schedule(
            slots, expect_per_run=args.expect_per_run, max_tokens=args.max_tokens, execute=run
        )
        value = report(model, runs, completed=len(runs) == len(slots) and all(not r.cut_off for r in runs))
        raw, markdown = render(value)
        (args.out / "report.json").write_text(raw)
        (args.out / "report.md").write_text(markdown)
        print(markdown, end="")
        return 0 if value.completed else 1
    except Exception as error:
        allowed = {
            "too_few_rounds",
            "invalid_slot",
            "invalid_budget",
            "estimate_exceeds_limit",
            "output_exists",
            "scratch_database_required",
            "graph_image_required",
            "measurement_graph_not_ready",
            "real_runtime_required",
            "measurement_source_revision_unavailable",
            "measurement_temporary_path_unsafe",
            "measurement_cleanup_unsafe",
        }
        print(
            str(error)
            if isinstance(error, ValueError) and str(error) in allowed
            else "measurement_failed:" + type(error).__name__,
            file=sys.stderr,
        )
        return 2
