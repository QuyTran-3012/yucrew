"""Lưu snapshot bất biến; nạp ngoài giao dịch giữ khóa của worker."""

from collections import OrderedDict
from collections.abc import Mapping
from pathlib import Path
from threading import RLock
from typing import Any, Literal

from sqlalchemy import Connection, select
from sqlalchemy.dialects.postgresql import insert

from aegisflow.context.agent_bundle import COMPATIBLE_COMPILERS as COMPATIBLE_COMPILERS
from aegisflow.context.agent_bundle import (
    AgentVersionError,
    Bundle,
    BundleFile,
    LoadedVersion,
    bundle_file,
    bundle_settings,
    check_secrets,
    content_digest,
    materialize,
)
from aegisflow.context.agent_changes import MAX_PROMPT_BYTES as MAX_PROMPT_BYTES
from aegisflow.context.agent_changes import Changes as Changes
from aegisflow.context.agent_changes import apply_changes as apply_changes
from aegisflow.context.config import load_context_config
from aegisflow.contracts.library import LibraryPolicy
from aegisflow.db.tables import agent_snapshot
from aegisflow.evaluation.pointer import active_version
from aegisflow.evaluation.subject import installed_subject
from aegisflow.orchestration.registry import load_registry
from aegisflow.settings import Settings

_CACHE_SIZE = 8
_cache: OrderedDict[str, tuple[str, LoadedVersion]] = OrderedDict()
_cache_lock = RLock()
# Bản lưu không đổi được, nên bản mã này không nạp nổi thì lần sau cũng vậy; dựng lại mỗi lần mất cả giây.
_unloadable: set[tuple[str, str]] = set()
_state_cache: OrderedDict[tuple[str, str, str], str] = OrderedDict()


def installed_bundle(root: Path, settings: Settings) -> Bundle:
    from aegisflow.effective_settings import certified_settings
    from aegisflow.library.bundled import bundled

    settings = certified_settings(settings)
    try:
        registry = load_registry(root)
        roots = settings.parsed_skill_roots()
        config = load_context_config(root, registry, roots)
        paths = set((root / "workflows").glob("*.yaml"))
        paths.update(
            root / f"config/{name}.yaml" for name in ("permissions", "skills", "scripts", "knowledge")
        )
        paths.update((root / "config/ui").glob("*.yaml"))
        paths.update((root / "prompts/stages").glob("*.md"))
        paths.update(root / script.argv[0] for script in config.scripts.values())
        files = {
            path.relative_to(root).as_posix(): bundle_file(path, path.relative_to(root).as_posix())
            for path in paths
        }
        available_roots = set()
        directories = set()
        for skill in config.skills:
            if not skill.available:
                continue
            available_roots.add(skill.source.root)
            directory = roots[skill.source.root] / skill.source.path
            directories.add(f"skills/{skill.source.root}/{skill.source.path}")
            for path in directory.rglob("*"):
                if path.is_symlink():
                    raise AgentVersionError("snapshot_invalid")
                if path.is_file():
                    relative = path.relative_to(directory).as_posix()
                    name = f"skills/{skill.source.root}/{skill.source.path}/{relative}"
                    files[name] = bundle_file(path, name)
        bundle = Bundle(
            subject=installed_subject(
                config,
                settings,
                root,
                executables=tuple(key for key in sorted(files) if files[key].executable),
            ),
            files=tuple(files[key] for key in sorted(files)),
            skill_root_names=tuple(sorted(available_roots)),
            skill_directories=tuple(sorted(directories)),
            knowledge=settings.knowledge,
        )
        check_secrets(bundle)
        library = bundled(root, settings)
        return with_library(bundle, library[0].files, library[1]) if library else bundle
    except AgentVersionError:
        raise
    except (ValueError, OSError):
        raise AgentVersionError("snapshot_invalid") from None


def with_library(
    bundle: Bundle,
    files: Mapping[str, str] | None,
    policy: LibraryPolicy | None,
    *,
    loaded_base: LoadedVersion | None = None,
) -> Bundle:
    if (files is None) != (policy is None):
        raise AgentVersionError("snapshot_invalid")
    retained = tuple(item for item in bundle.files if not item.path.startswith("library/"))
    additions = tuple(
        BundleFile(path="library/" + name, encoding="utf-8", data=data)
        for name, data in sorted((files or {}).items())
    )
    edited = bundle.model_copy(update={"files": retained + additions, "library_policy": policy})
    loaded = loaded_base or materialize(bundle)
    subject = installed_subject(
        loaded.config,
        bundle_settings(edited, loaded.root),
        executables=tuple(sorted(item.path for item in edited.files if item.executable)),
        library_policy=policy,
    )
    result = edited.model_copy(update={"subject": subject})
    materialize(result)
    return result


def save(
    conn: Connection,
    bundle: Bundle,
    origin: Literal["installed", "edited"],
    base_version: str,
    *,
    validated: bool = False,
) -> str:
    if not validated:
        materialize(bundle)
    content = bundle.model_dump(mode="json")
    digest = content_digest(content)
    conn.execute(
        insert(agent_snapshot)
        .values(
            version=bundle.version,
            base_version=base_version,
            content_digest=digest,
            content=content,
            subject=bundle.subject.model_dump(mode="json"),
            origin=origin,
        )
        .on_conflict_do_nothing(index_elements=["version"])
    )
    existing = conn.execute(select(agent_snapshot).where(agent_snapshot.c.version == bundle.version)).one()
    if (
        existing.content_digest != digest
        or existing.content != content
        or existing.subject != content["subject"]
    ):
        raise AgentVersionError("snapshot_corrupt")
    return bundle.version


def clear_cache() -> None:
    with _cache_lock:
        _cache.clear()
        _unloadable.clear()
        _state_cache.clear()


def load(conn_or_row: Any, version: str | None = None) -> LoadedVersion:
    """Connection cần version; Row đã đọc được nạp mà không truy vấn hay giữ khóa."""
    row = conn_or_row
    if isinstance(row, Connection):
        row = row.execute(select(agent_snapshot).where(agent_snapshot.c.version == version)).first()
    if row is None:
        raise AgentVersionError("snapshot_missing")
    try:
        if content_digest(row.content) != row.content_digest:
            raise AgentVersionError("snapshot_corrupt")
        bundle = Bundle.model_validate(row.content)
        if bundle.version != row.version or bundle.subject.model_dump(mode="json") != row.subject:
            raise AgentVersionError("snapshot_corrupt")
        with _cache_lock:
            cached = _cache.get(bundle.version)
            if cached is not None and cached[0] == row.content_digest:
                _cache.move_to_end(bundle.version)
                return cached[1]
            # Cùng một phiên bản chỉ dựng thư mục một lần, không có khóa DB ở đây.
            loaded = materialize(bundle)
            _cache[bundle.version] = (row.content_digest, loaded)
            while len(_cache) > _CACHE_SIZE:
                _cache.popitem(last=False)
            return loaded
    except AgentVersionError:
        raise
    except (ValueError, TypeError, AttributeError):
        raise AgentVersionError("snapshot_invalid") from None


def load_installed(bundle: Bundle) -> LoadedVersion:
    digest = content_digest(bundle.model_dump(mode="json"))
    with _cache_lock:
        entry = _cache.get(bundle.version)
        if entry is not None and entry[0] == digest:
            _cache.move_to_end(bundle.version)
            return entry[1]
        loaded = materialize(bundle)
        _cache[bundle.version] = (digest, loaded)
        while len(_cache) > _CACHE_SIZE:
            _cache.popitem(last=False)
        return loaded


def load_for_display(row: Any) -> LoadedVersion | None:
    """Như load nhưng trả None và nhớ lại bản không nạp được. Đường chạy việc vẫn phải gọi load."""
    key = (row.version, row.content_digest)
    if key in _unloadable:
        return None
    try:
        return load(row)
    except AgentVersionError:
        _unloadable.add(key)
        return None


def cached(version: str) -> LoadedVersion | None:
    """Bản lưu không đổi được, nên bản đã nạp trong tiến trình này dùng lại mà không đọc DB."""
    with _cache_lock:
        entry = _cache.get(version)
        return entry[1] if entry else None


def effective(conn: Connection, installed: Bundle) -> str:
    return active_version(conn) or installed.version


AgentVersionState = Literal[
    "ok", "snapshot_incompatible", "snapshot_missing", "snapshot_corrupt", "snapshot_invalid"
]


def version_state(conn: Connection, installed: Bundle | None) -> AgentVersionState | None:
    version = active_version(conn)
    if version is None:
        return "ok" if installed is not None else None
    digest = conn.scalar(select(agent_snapshot.c.content_digest).where(agent_snapshot.c.version == version))
    if digest is None:
        return "snapshot_missing"
    compiler = installed.subject.compiler if installed else ""
    key = (version, digest, compiler)
    with _cache_lock:
        state = _state_cache.get(key)
        if state is None:
            try:
                load(conn, version)
                state = "ok"
            except AgentVersionError as error:
                state = error.code
            _state_cache[key] = state
            while len(_state_cache) > _CACHE_SIZE:
                _state_cache.popitem(last=False)
        else:
            _state_cache.move_to_end(key)
        return state  # type: ignore[return-value]


def base_changed(conn: Connection, installed: Bundle) -> bool:
    version = active_version(conn)
    if version is None:
        return False
    base = conn.scalar(select(agent_snapshot.c.base_version).where(agent_snapshot.c.version == version))
    if base is None:
        raise AgentVersionError("snapshot_missing")
    return base != installed.version
