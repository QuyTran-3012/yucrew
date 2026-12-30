"""Dữ liệu snapshot và thư mục riêng giữ nguyên nội dung đã ghim."""

import base64
import hashlib
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Literal

from pydantic import Field, PrivateAttr

from aegisflow.api.secret_filter import find_secrets
from aegisflow.context.config import ContextConfig, load_context_config
from aegisflow.contracts.base import Contract, FrozenMap, canonical_json
from aegisflow.contracts.library import LibraryPolicy, LibraryReleaseContent
from aegisflow.evaluation.subject import ModelTier, Subject, installed_subject
from aegisflow.library import loader
from aegisflow.orchestration.registry import Registry, load_registry
from aegisflow.settings import Settings

COMPATIBLE_COMPILERS: frozenset[str] = frozenset(
    {
        "9de7617b24ecbc08db040fd3d0cedaac32618b162a826bd313c471c882c885a6",
        "5ac3df151681c84a936e68697c6458aa2fff8200e57039089d7185b8228b339f",
        "50dad55912b043a98dc164182eeca3e2ad09854c05a5abe0a1d29e88e592be07",
    }
)


class AgentVersionError(ValueError):
    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


class BundleFile(Contract):
    path: str
    encoding: Literal["utf-8", "base64"]
    data: str
    executable: bool = Field(default=False, strict=True, exclude_if=lambda value: not value)

    def content(self) -> bytes:
        return self.data.encode() if self.encoding == "utf-8" else base64.b64decode(self.data, validate=True)


class Bundle(Contract):
    subject: Subject
    files: tuple[BundleFile, ...]
    skill_root_names: tuple[str, ...]
    skill_directories: tuple[str, ...] = ()
    knowledge: Literal["off", "on"]
    library_policy: LibraryPolicy | None = Field(default=None, exclude_if=lambda value: value is None)

    @property
    def version(self) -> str:
        return self.subject.version


class LoadedVersion(Contract):
    version: str
    registry: Registry
    config: ContextConfig
    skill_roots: FrozenMap[str, Path]
    model_defaults: tuple[ModelTier, ...]
    knowledge: Literal["off", "on"]
    root: Path
    library: LibraryReleaseContent | None = None
    library_policy: LibraryPolicy | None = None
    _folder: TemporaryDirectory[str] | None = PrivateAttr(default=None)


def content_digest(content: object) -> str:
    return hashlib.sha256(canonical_json(content)).hexdigest()


def safe_path(name: str) -> Path:
    path = Path(name)
    if (
        not name
        or not path.parts
        or path.is_absolute()
        or ".." in path.parts
        or "\\" in name
        or path.as_posix() != name
        or any(ord(c) < 32 for c in name)
    ):
        raise AgentVersionError("snapshot_invalid")
    return path


def bundle_file(path: Path, name: str) -> BundleFile:
    safe_path(name)
    if path.is_symlink() or any(parent.is_symlink() for parent in path.parents):
        raise AgentVersionError("snapshot_invalid")
    data = path.read_bytes()
    executable = bool(path.stat().st_mode & 0o100)
    if find_secrets(data) or find_secrets(name.encode()):
        raise AgentVersionError("snapshot_invalid")
    try:
        text = data.decode("utf-8")
    except UnicodeError:
        text = None
    if text is not None and not any(ord(char) < 32 and char not in "\t\r\n" for char in text):
        return BundleFile(path=name, encoding="utf-8", data=text, executable=executable)
    return BundleFile(
        path=name, encoding="base64", data=base64.b64encode(data).decode("ascii"), executable=executable
    )


def bundle_settings(bundle: Bundle, root: Path) -> Settings:
    models = {f"{item.cli}_model_{item.tier}": item.model for item in bundle.subject.models}
    expected = {f"{cli}_model_{tier}" for cli in ("claude", "codex") for tier in ("cheap", "strong")}
    if set(models) != expected or len(bundle.subject.models) != len(expected):
        raise AgentVersionError("snapshot_invalid")
    return Settings.model_validate(
        dict(database_url="unused", data_dir=root, knowledge=bundle.knowledge, **models)
    )


def check_secrets(bundle: Bundle) -> None:
    if find_secrets(canonical_json(bundle.model_dump(mode="json"))):
        raise AgentVersionError("snapshot_invalid")


def materialize(bundle: Bundle, *, verify_subject: bool = True) -> LoadedVersion:
    check_secrets(bundle)
    paths = tuple(safe_path(item.path) for item in bundle.files)
    directories = {parent for path in paths for parent in path.parents}
    for name in bundle.skill_root_names:
        if len(safe_path(name).parts) != 1:
            raise AgentVersionError("snapshot_invalid")
        directory = Path("skills") / name
        directories.update((directory, *directory.parents))
    for name in bundle.skill_directories:
        directory = safe_path(name)
        if len(directory.parts) < 3 or directory.parts[0] != "skills":
            raise AgentVersionError("snapshot_invalid")
        directories.update((directory, *directory.parents))
    if len(set(paths)) != len(paths) or set(paths).intersection(directories):
        raise AgentVersionError("snapshot_invalid")
    folder = TemporaryDirectory(prefix="aegisflow-agent-")
    root = Path(folder.name)
    try:
        names: set[str] = set()
        for item in bundle.files:
            relative = safe_path(item.path)
            if item.path in names:
                raise AgentVersionError("snapshot_invalid")
            names.add(item.path)
            data = item.content()
            if find_secrets(data) or find_secrets(item.path.encode()):
                raise AgentVersionError("snapshot_invalid")
            target = root / relative
            target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            target.write_bytes(data)
            target.chmod(0o700 if item.executable else 0o600)
        roots = {}
        for name in bundle.skill_root_names:
            if len(safe_path(name).parts) != 1 or name in roots:
                raise AgentVersionError("snapshot_invalid")
            roots[name] = root / "skills" / name
            roots[name].mkdir(parents=True, exist_ok=True, mode=0o700)
        for name in bundle.skill_directories:
            directory = safe_path(name)
            if len(directory.parts) < 3 or directory.parts[0] != "skills":
                raise AgentVersionError("snapshot_invalid")
            (root / directory).mkdir(parents=True, exist_ok=True, mode=0o700)
        for directory in root.rglob("*"):
            if directory.is_dir():
                directory.chmod(0o700)
        library_files = {
            item.path[len("library/") :]: item.content().decode("utf-8")
            for item in bundle.files
            if item.path.startswith("library/")
        }
        if bool(library_files) != (bundle.library_policy is not None):
            raise AgentVersionError("snapshot_invalid")
        library = None
        if bundle.library_policy is not None:
            library = loader.parse(library_files, bundle.library_policy.library_digest)
        registry = load_registry(root)
        config = load_context_config(root, registry, roots)
        settings = bundle_settings(bundle, root)
        current = installed_subject(
            config,
            settings,
            executables=tuple(sorted(item.path for item in bundle.files if item.executable)),
            library_policy=bundle.library_policy,
        )
        if bundle.subject.compiler not in {current.compiler, *COMPATIBLE_COMPILERS}:
            raise AgentVersionError("snapshot_incompatible")
        actual = current.model_copy(update={"compiler": bundle.subject.compiler})
        if verify_subject and actual != bundle.subject:
            raise AgentVersionError("snapshot_corrupt")
        result = LoadedVersion(
            version=actual.version,
            registry=registry,
            config=config,
            skill_roots=roots,
            model_defaults=bundle.subject.models,
            knowledge=bundle.knowledge,
            root=root,
            library=library,
            library_policy=bundle.library_policy,
        )
        result._folder = folder
        return result
    except AgentVersionError:
        folder.cleanup()
        raise
    except OSError:
        folder.cleanup()
        raise
    except (ValueError, TypeError, loader.LibraryError):
        folder.cleanup()
        raise AgentVersionError("snapshot_invalid") from None
