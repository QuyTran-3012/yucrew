"""Dựng plan và patch của request scaffold từ template đã đồng ý; không gọi model."""

import hashlib
import json
import re
from collections.abc import Mapping
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

from sqlalchemy import Connection, and_, select

from aegisflow.bootstrap.contracts import Template, TreeFile
from aegisflow.bootstrap.templates import TemplateError, render_tree
from aegisflow.bootstrap.wizard import preview
from aegisflow.context.outputs import OutputFacts, complete_output
from aegisflow.context.source_tree import SourceRejected, SourceTree
from aegisflow.contracts.artifacts import Acceptance, Plan
from aegisflow.contracts.base import Contract, FrozenMap, Sha256, TaskKey
from aegisflow.db import tables as t
from aegisflow.execution.adapter import StageInput
from aegisflow.execution.output_facts import PRODUCERS
from aegisflow.runtime.diff import DiffRejected, WorkDiff, compute_diff

# Bản đầu chỉ có một stack: `npm test` của template chạy vitest (quyết định E2).
SUITE = "vitest"
NO_BROWSER = "Yêu cầu này không kiểm giao diện trên trình duyệt."
_TEST_FILE = re.compile(r"\.test\.tsx?$")
_TEST_CALL = re.compile(r'\b(describe|it|test)\(\s*("(?:[^"\\\n]|\\.)*")')


class ScaffoldBlocked(ValueError):
    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


class Agreement(Contract):
    """Phần của ý định bootstrap mà chủ sở hữu đã đồng ý."""

    template_id: str
    template_version: str
    profile: str
    options: FrozenMap[str, Any]
    preview_digest: Sha256
    seed_path: str
    seed_digest: Sha256


class ScaffoldTask(Contract):
    key: TaskKey
    title: str
    depends_on: tuple[TaskKey, ...]
    files: tuple[TreeFile, ...]
    tests: tuple[str, ...]


class Scaffold(Contract):
    template: str
    digest: Sha256
    base: FrozenMap[str, bytes]
    tasks: tuple[ScaffoldTask, ...]


def load_agreement(conn: Connection, project_id: str, request_id: str) -> Agreement:
    intent, link = t.bootstrap_intent.c, t.bootstrap_link.c
    row = conn.execute(
        select(
            intent.template_id,
            intent.template_version,
            intent.profile,
            intent.options,
            intent.preview_digest,
            intent.seed_path,
            intent.seed_digest,
        )
        .join(t.bootstrap_link, link.intent_id == intent.id)
        .where(and_(link.project_id == project_id, link.request_id == request_id))
    ).first()
    if row is None:
        raise ScaffoldBlocked("not_bootstrapped")
    return Agreement.model_validate(dict(row._mapping))


def read_base(tree: SourceTree) -> Mapping[str, bytes]:
    """Nhánh gốc còn là seed thì chỉ có một file; nhiều hơn là đã có người khác ghi vào."""
    try:
        entries = tree.paths()
        if tree.ignored or len(entries) != 1:
            raise ScaffoldBlocked("base_moved")
        return {entries[0].path: tree.read(entries[0].path)}
    except SourceRejected as error:
        if error.code in ("git_failed", "revision_missing"):
            raise
        raise ScaffoldBlocked("base_moved") from None


def _tests(file: TreeFile) -> tuple[str, ...]:
    """Tên ca đúng như báo cáo JUnit của vitest: `<file>::<nhóm> > <ca>`."""
    if not _TEST_FILE.search(file.path):
        return ()
    group, names = "", []
    for call, literal in _TEST_CALL.findall(file.content):
        name = json.loads(literal)
        if call == "describe":
            group = name + " > "
        else:
            names.append(f"{file.path}::{group}{name}")
    return tuple(names)


def build(agreement: Agreement, template: Template | None, base: Mapping[str, bytes]) -> Scaffold:
    """Cùng đầu vào cho cùng kết quả; template khác bản đã đồng ý thì không sinh gì."""
    if (
        set(base) != {agreement.seed_path}
        or hashlib.sha256(base[agreement.seed_path]).hexdigest() != agreement.seed_digest
    ):
        raise ScaffoldBlocked("base_moved")
    if template is None:
        raise ScaffoldBlocked("template_changed")
    options = dict(agreement.options) | {"profile": agreement.profile}
    try:
        tree = render_tree(template, options)
        groups = preview(template, options, "off").plan
    except TemplateError:
        raise ScaffoldBlocked("template_changed") from None
    if tree.digest != agreement.preview_digest:
        raise ScaffoldBlocked("template_changed")
    files = {file.path: file for file in tree.files}
    keys = {group.key: f"TASK-{number:03d}" for number, group in enumerate(groups, 1)}
    return Scaffold(
        template=f"{template.id} {template.version}, profile {agreement.profile}",
        digest=tree.digest,
        base=base,
        tasks=tuple(
            ScaffoldTask(
                key=keys[group.key],
                title="Dựng phần nền của project" if group.key == "base" else f"Dựng {group.key}",
                depends_on=tuple(keys[name] for name in group.dependencies),
                files=tuple(files[path] for path in group.allowedFiles),
                tests=tuple(name for path in group.allowedFiles for name in _tests(files[path])),
            )
            for group in groups
        ),
    )


def _drafts(scaffold: Scaffold, *, touches_backend: bool) -> dict[str, Any]:
    """Bản nháp plan, acceptance và hai văn bản; worker bổ sung digest như với bản nháp của model."""
    criteria: list[dict[str, Any]] = []
    owned: dict[str, list[str]] = {task.key: [] for task in scaffold.tasks}
    for task in scaffold.tasks:
        for name in task.tests:
            identifier = f"AC-{len(criteria) + 1}"
            owned[task.key].append(identifier)
            criteria.append(
                {
                    "id": identifier,
                    "text": f"Ca kiểm của template đạt: {name}",
                    "how_to_check": "test",
                    "required": True,
                    "expected": "Ca kiểm được chạy và đạt.",
                    "scope": "request",
                    "test": {"suite": SUITE, "test_id": name},
                }
            )
    browser = f"AC-{len(criteria) + 1}"
    owned[scaffold.tasks[0].key].append(browser)
    criteria.append(
        {
            "id": browser,
            "text": f"{NO_BROWSER} Chủ sở hữu tự mở ứng dụng để xem nếu cần.",
            "how_to_check": "manual",
            "required": False,
            "expected": "Không có kết quả tự động cho giao diện.",
            "scope": "request",
            "manual": {
                "authorized_actor": "owner",
                "observation": "Trang chủ hiển thị đúng.",
                "receipt_scope": "head",
            },
        }
    )
    plan = {
        "tasks": [
            {
                "key": task.key,
                "title": task.title,
                "goal": f"Ghi đúng {len(task.files)} file của template {scaffold.template}. {NO_BROWSER}",
                "allowed_files": [file.path for file in task.files],
                "depends_on": list(task.depends_on),
                "tests": list(task.tests),
                "criteria": owned[task.key],
                "touches_ui": False,
                "touches_backend": touches_backend,
                "risk": "low",
            }
            for task in scaffold.tasks
        ],
        "required_suites": [SUITE],
    }
    seed = next(iter(scaffold.base))
    lines = [
        "# Dựng project từ template",
        "",
        f"Template: {scaffold.template}. Plan và mã do worker dựng từ template, không có model nào viết.",
        f"Digest bản xem trước đã đồng ý: {scaffold.digest}.",
        f"`{seed}` đã có trong nhánh gốc và được thay nội dung; mọi file khác là file mới.",
        "",
        "## Các phần việc",
    ]
    for task in scaffold.tasks:
        lines += ["", f"### {task.key}: {task.title}", "", *(f"- `{file.path}`" for file in task.files)]
    lines += [
        "",
        "## Kiểm tra",
        "",
        f"- Chạy bộ kiểm {SUITE} của template, quét bảo mật và rà soát trước khi mở PR nháp.",
        f"- {NO_BROWSER} Repository mới chưa có bản giao diện nào được duyệt để so.",
        "- Lint, kiểm kiểu và build không chạy trong yêu cầu này.",
        "",
        "## Khi cần thay đổi",
        "",
        "Yêu cầu sửa plan sẽ nhận lại đúng plan này, vì template và lựa chọn đã được đồng ý từ trước.",
        "Kiểm tra không đạt thì yêu cầu dừng ngay: sinh lại mã sẽ ra đúng kết quả cũ.",
        "",
    ]
    return {
        "acceptance": {"criteria": criteria},
        "plan": plan,
        "plan_md": "\n".join(lines),
        "requirements": f"Tạo mã đầu tiên của project theo template {scaffold.template}.\n{NO_BROWSER}\n",
    }


def task_diff(scaffold: Scaffold, task: ScaffoldTask) -> WorkDiff:
    """Patch so với cây bắt đầu của task: file của các task không trùng nhau, nên chỉ seed là có trước."""
    with TemporaryDirectory(prefix="aegisflow-scaffold-") as directory:
        before, after = Path(directory) / "before", Path(directory) / "after"
        for root, contents in (
            (before, {f.path: scaffold.base[f.path] for f in task.files if f.path in scaffold.base}),
            (after, {f.path: f.content.encode("utf-8") for f in task.files}),
        ):
            root.mkdir()
            for path, content in contents.items():
                target = root / path
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(content)
        # Không bỏ qua thư mục nào: tên domain có thể trùng tên thư mục cache.
        result = compute_diff(before, after, allowed_files=tuple(f.path for f in task.files), ignored=())
    if result.outside or not result.patch:
        raise DiffRejected("scope_violation" if result.outside else "empty_patch")
    return result


def plan_outputs(scaffold: Scaffold, stage_input: StageInput, config_digest: str) -> dict[str, bytes]:
    draft = _drafts(scaffold, touches_backend=stage_input.touches_backend)
    acceptance = complete_output("acceptance", draft["acceptance"], OutputFacts(producers=PRODUCERS))
    facts = OutputFacts(
        base_sha=stage_input.base_sha,
        workflow=stage_input.workflow,
        config_digest=config_digest,
        plan_version=stage_input.plan_version,
        acceptance=Acceptance.model_validate_json(acceptance),
        task_skills={task.key: () for task in scaffold.tasks},
        missing_skills=(),
    )
    return {"acceptance": acceptance} | {
        kind: complete_output(kind, draft[kind], facts) for kind in ("plan", "plan_md", "requirements")
    }


def task_outputs(scaffold: Scaffold, plan: Plan, key: str) -> dict[str, bytes]:
    """Chỉ sinh mã khi task trong plan đã duyệt đúng là task template cho ra."""
    task = next((item for item in scaffold.tasks if item.key == key), None)
    approved = next((item for item in plan.tasks if item.key == key), None)
    if task is None or approved is None or approved.allowed_files != tuple(f.path for f in task.files):
        raise ScaffoldBlocked("template_changed")
    work = task_diff(scaffold, task)
    handoff = {
        "decisions": [f"Mã lấy nguyên từ template {scaffold.template}."],
        "open_questions": [],
        "tests_added": list(task.tests),
    }
    facts = OutputFacts(task_key=key, changed_files=work.changed_files)
    return {"diff": work.patch, "handoff": complete_output("handoff", handoff, facts)}
