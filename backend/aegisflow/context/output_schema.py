"""Lược đồ cho phần model được phép nộp."""

from copy import deepcopy

from aegisflow.contracts.artifacts import ARTIFACT_KINDS, DESIGN_ARTIFACT_KINDS

OUTPUT_MODELS = ARTIFACT_KINDS | DESIGN_ARTIFACT_KINDS

WORKER_FIELDS = {
    "intake_facts": (),
    "system_design": ("scope", "designer", "design_digest"),
    "system_design_review": ("design_digest", "same_cli"),
    "acceptance": ("criteria[].check_revision", "criteria[].evidence_source", "criteria[].producer"),
    "plan": (
        "version",
        "digest",
        "base_sha",
        "workflow",
        "acceptance_digest",
        "config_digest",
        "baseline_digest",
        "missing_skills",
        "package_policy",
        "design_digest",
        "tasks[].skills",
    ),
    "repro": ("test_sha256",),
    "tokens": ("digest",),
    "prototype": ("patch_sha256", "snapshot_id"),
    "handoff": ("task_key", "changed_files"),
    "review": (),
    "lessons": (),
}
# Prompt của stage không cần nêu: diff và patch lấy từ bản làm việc, intake_facts do máy ghép câu dặn.
NOT_IN_PROMPT = frozenset({"diff", "patch", "intake_facts"})
BLOBS = frozenset({"requirements", "plan_md", "design_spec"})


def draft_schema(kind: str, *, design: bool = False) -> dict | None:
    if kind in BLOBS:
        return None
    if kind not in WORKER_FIELDS:
        raise ValueError("unknown output kind")
    schema = deepcopy(OUTPUT_MODELS[kind].model_json_schema())
    if kind == "plan" and not design:
        schema["properties"].pop("uncovered")
        schema["$defs"]["PlanTask"]["properties"].pop("design_refs")
    if kind == "repro":
        schema["properties"]["command"]["description"] = "Script ID from the trusted checks configuration."
        schema["properties"]["test_id"]["description"] = "Test ID exactly as named in the test report."
    defs = schema.get("$defs", {})
    for path in WORKER_FIELDS[kind]:
        node = schema
        parts = path.split(".")
        for part in parts[:-1]:
            array = part.endswith("[]")
            node = node["properties"][part.removesuffix("[]")]
            if array:
                node = node["items"]
            if "$ref" in node:
                node = defs[node["$ref"].rsplit("/", 1)[-1]]
        name = parts[-1]
        node["properties"].pop(name, None)
        if "required" in node:
            node["required"] = [item for item in node["required"] if item != name]

    def close_objects(node):
        if isinstance(node, dict):
            if node.get("type") == "object":
                additional = node.get("additionalProperties")
                if isinstance(additional, dict):
                    node.setdefault("patternProperties", {})[r"^[\s\S]*$"] = additional
                node["additionalProperties"] = False
            for value in node.values():
                close_objects(value)
        elif isinstance(node, list):
            for value in node:
                close_objects(value)

    close_objects(schema)
    # Chỉ giữ định nghĩa còn được tham chiếu, kể cả tham chiếu đệ quy.
    used: set[str] = set()

    def visit(node):
        if isinstance(node, dict):
            ref = node.get("$ref")
            if ref:
                name = ref.rsplit("/", 1)[-1]
                if name not in used:
                    used.add(name)
                    visit(defs[name])
            for key, value in node.items():
                if key != "$defs":
                    visit(value)
        elif isinstance(node, list):
            for item in node:
                visit(item)

    visit(schema)
    if used:
        schema["$defs"] = {key: value for key, value in defs.items() if key in used}
    else:
        schema.pop("$defs", None)
    return schema
