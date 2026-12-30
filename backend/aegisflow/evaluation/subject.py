"""Version được đánh giá: digest trên những gì tiến trình này thật sự nạp để dựng một lượt chạy.

Phiên bản file CLI không nằm trong digest: nó đổi theo runtime profile lúc đang chạy, đã được ghim
ở runtime_attempt và trong biên nhận. Rule thuộc repository đích và được ghim ở context_manifest.
"""

import hashlib
import json
import os
import sys
from pathlib import Path

from pydantic import Field

from aegisflow.context.config import ConfigError, ContextConfig, load_context_config
from aegisflow.context.pack import EXTRACTOR_VERSION
from aegisflow.contracts.base import Contract, Sha256, canonical_json, digest_of
from aegisflow.contracts.library import LibraryPolicy
from aegisflow.orchestration.registry import load_registry
from aegisflow.settings import Settings

PRODUCT_ROOT = Path(__file__).resolve().parents[3]
LIBRARY_COMPILER_MODULES = ("loader.py", "scopes.py", "resolver.py", "render.py")


class ModelTier(Contract):
    cli: str
    tier: str
    model: str | None


class Subject(Contract):
    configuration: Sha256  # quyền, skill, script, prompt, registry, cấu hình UI và truy hồi
    prompts: Sha256
    skills: Sha256
    compiler: Sha256  # bộ soạn prompt và bộ tìm tri thức
    extractor: str
    models: tuple[ModelTier, ...]
    library_digest: Sha256 | None = Field(default=None, exclude_if=lambda value: value is None)

    @property
    def version(self) -> str:
        return digest_of(self)


def _digest(value: object) -> str:
    return hashlib.sha256(canonical_json(value)).hexdigest()


def _model(settings: Settings, cli: str, tier: str) -> str | None:
    try:
        return settings.default_model_for(cli, tier)
    except ValueError:
        return None


def _executables(config: ContextConfig, settings: Settings, root: Path) -> tuple[str, ...]:
    paths = set((root / "workflows").glob("*.yaml"))
    paths.update(root / f"config/{name}.yaml" for name in ("permissions", "skills", "scripts", "knowledge"))
    paths.update((root / "config/ui").glob("*.yaml"))
    paths.update((root / "prompts/stages").glob("*.md"))
    paths.update(root / script.argv[0] for script in config.scripts.values())
    names = {path.relative_to(root).as_posix() for path in paths if path.stat().st_mode & 0o100}
    roots = settings.parsed_skill_roots()
    for skill in config.skills:
        if skill.available:
            directory = roots[skill.source.root] / skill.source.path
            names.update(
                f"skills/{skill.source.root}/{skill.source.path}/{path.relative_to(directory).as_posix()}"
                for path in directory.rglob("*")
                if path.is_file() and path.stat().st_mode & 0o100
            )
    return tuple(sorted(names))


def installed_subject(
    config: ContextConfig,
    settings: Settings,
    root: Path = PRODUCT_ROOT,
    *,
    executables: tuple[str, ...] | None = None,
    library_policy: LibraryPolicy | None = None,
) -> Subject:
    from aegisflow.effective_settings import certified_settings

    settings = certified_settings(settings)
    package = root / "backend/aegisflow"
    sources = sorted(
        path for path in (package / "context").glob("*.py") if not path.name.startswith("agent_")
    )
    sources += [package / "knowledge" / name for name in ("search.py", "serve.py", "served.py")]
    if library_policy is not None:
        for name in LIBRARY_COMPILER_MODULES:
            path = package / "library" / name
            if name != "resolver.py" or path.exists():
                sources.append(path)
    stages = {key: stage.model_dump(mode="json") for key, stage in config.knowledge.items()}
    executable_paths = _executables(config, settings, root) if executables is None else executables
    return Subject(
        configuration=_digest(
            {
                "context": config.digest,
                "knowledge": {"switch": settings.knowledge, "stages": stages},
                **({"executables": list(executable_paths)} if executable_paths else {}),
            }
        ),
        prompts=_digest(dict(config.prompts)),
        skills=_digest([[skill.id, skill.sha256, skill.available] for skill in config.skills]),
        compiler=_digest([[path.name, hashlib.sha256(path.read_bytes()).hexdigest()] for path in sources]),
        library_digest=digest_of(library_policy) if library_policy is not None else None,
        extractor=str(EXTRACTOR_VERSION),
        models=tuple(
            ModelTier(cli=cli, tier=tier, model=_model(settings, cli, tier))
            for cli in ("claude", "codex")
            for tier in ("cheap", "strong")
        ),
    )


def load_installed(settings: Settings) -> Subject:
    from aegisflow.library import bundled

    registry = load_registry(PRODUCT_ROOT)
    return installed_subject(
        load_context_config(PRODUCT_ROOT, registry, settings.parsed_skill_roots()),
        settings,
        library_policy=bundled.policy(PRODUCT_ROOT, settings),
    )


def main() -> int:
    """In version đang cài và các phần của nó, để điền vào file kết quả."""
    try:
        subject = load_installed(Settings.from_env(os.environ))
    except (ConfigError, ValueError, OSError):
        print("invalid_input", file=sys.stderr)
        return 2
    print(json.dumps({"version": subject.version, "subject": subject.model_dump(mode="json")}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
