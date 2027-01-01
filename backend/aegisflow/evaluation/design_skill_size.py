"""Đo phần prompt tăng do skill thiết kế, hoàn toàn ngoại tuyến."""

import json
from pathlib import Path

from aegisflow.context.compiler import PromptInputs, compile_prompt
from aegisflow.context.config import load_context_config
from aegisflow.context.estimate import estimate
from aegisflow.context.resolver import resolve
from aegisflow.context.sources import SourceBundle
from aegisflow.contracts.artifacts import ContextPack, DesignSystem, Stack, StackSignal
from aegisflow.orchestration.registry import load_registry


def measure(root: Path) -> list[dict]:
    """So cùng đầu vào có/không skill; cộng riêng trường hợp đọc mọi file skill."""
    registry = load_registry(root)
    config = load_context_config(root, registry, {"builtin": root / "skills/builtin"})
    rows = []
    for artifact in ("system_design", "system_design_review"):
        stage_id = next(
            key
            for key, stage in registry.stages.items()
            if any(output.name == artifact for output in stage.outputs)
        )
        for scope, large, api, data, package in (
            ("delta", False, False, False, None),
            ("delta", True, True, False, None),
            ("full", False, True, True, "pg"),
            ("full", False, True, True, "pymongo"),
            ("full", False, True, True, "mysql2"),
            ("full", False, True, True, "redis"),
        ):
            stack = Stack(
                lang=(),
                framework=(),
                ui=(),
                db=(),
                test=(),
                signals=()
                if package is None
                else (StackSignal(source="package.json", evidence=f"line 1: {package}"),),
            )
            pack = ContextPack(
                base_sha="a" * 40,
                summary="Đầu vào cố định để đo E7",
                tree=(),
                symbols={},
                commands={},
                rule_sources=(),
                size_bytes=0,
                config_digest=config.digest,
                extractor_version="e7-offline-v1",
                design_system=DesignSystem(
                    token_sources=(), tokens={}, components=(), preview_mode="static_html"
                ),
                stack=stack,
            )
            sources = SourceBundle(sha=pack.base_sha, items=(), skipped=())
            manifest = resolve(
                stage_id,
                registry,
                config,
                pack,
                sources,
                None,
                request_tags=frozenset(),
                repo_skills=(),
                certified=frozenset({("claude", "read")}),
                facts={
                    "design_full": scope == "full",
                    "design_large": large,
                    "api_change": api,
                    "data_change": data,
                },
            )
            inputs = PromptInputs(
                design_choice="auto",
                base_sha=pack.base_sha,
                workflow="feature",
                request_key="size-check",
                title="Đo dung lượng skill",
                description=None,
                stage_prompt=config.prompts[stage_id],
                outputs=(),
                artifacts={},
                pack=pack,
                slice=None,
                task=None,
                dependency_handoffs={},
                repair=None,
            )
            off = compile_prompt(
                manifest.model_copy(update={"skills": ()}), sources, inputs, window_tokens=1_000_000
            )
            on = compile_prompt(manifest, sources, inputs, window_tokens=1_000_000)
            per_skill = []
            for skill in manifest.skills:
                paths = tuple(
                    path for path in (root / "skills/builtin" / skill.id).rglob("*") if path.is_file()
                )
                per_skill.append(
                    {
                        "id": skill.id,
                        "sha256": skill.sha256,
                        "summary_tokens": next(
                            part.tokens for part in on.parts if part.name == "skill/" + skill.id
                        ),
                        "files": len(paths),
                        "file_tokens": sum(estimate(path.read_text()) for path in paths),
                    }
                )
            files = sum(item["file_tokens"] for item in per_skill)
            delta = on.estimated_tokens - off.estimated_tokens
            rows.append(
                {
                    "stage": stage_id,
                    "scope": scope,
                    "large": large,
                    "database": package,
                    "skills": [skill.id for skill in manifest.skills],
                    "per_skill": per_skill,
                    "skipped": [
                        item.model_dump() for item in manifest.skipped if item.reason == "over_limit"
                    ],
                    "prompt_off": off.estimated_tokens,
                    "prompt_on": on.estimated_tokens,
                    "prompt_delta": delta,
                    "file_tokens": files,
                    "total_added": delta + files,
                }
            )
    return rows


if __name__ == "__main__":
    from aegisflow.evaluation.subject import PRODUCT_ROOT

    print(json.dumps(measure(PRODUCT_ROOT), ensure_ascii=False, indent=2))
