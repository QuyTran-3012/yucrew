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

# Tính từ nguồn Git tại 644a6dff; lần lượt không Library và có Library.
# Hai bản này dùng khung Authority cả với request chưa có design_choice.
REVISION_644A6DFF_COMPILERS = frozenset(
    {
        "93766422a5a9e21fe60a54c1ed0ffdd2c306aff9acf5319a507e42f89a921a8e",
        "0c20a0687d517ebc7071986db3c2a4db7f5e8ab16aa03299792cf4f615985200",
    }
)

# Bản ngay trước sửa tương thích này đã coi tài liệu hiện trạng là bắt buộc.
CURRENT_STATE_REQUIRED_COMPILERS = frozenset(
    {
        "89a5f2f770464eb4ef00e5bb33aa655dd7437865b7e8d3136f1624855c653a16",
        "3a646af4bcc00c637e1083a88c76e6276653897530ac68fb260c6d43d56bafe1",
    }
)

COMPATIBLE_COMPILERS: frozenset[str] = frozenset(
    {
        *REVISION_644A6DFF_COMPILERS,
        *CURRENT_STATE_REQUIRED_COMPILERS,
        # Revision trước khi phục hồi khung prompt của yêu cầu trước K32.
        "67cc97b2ee2782916bf0e7505216f75b0c2258b29b2d84e79a51f6c07cb8353f",
        "513eb6a72fb2fa4b813fa785e32861829646911ea8b2a12ca83bd74cf1bd03f8",
        "37a55105a4681e89c411f4e5b8226b8e1f4a5ff36280eec5ae721021fdf35cac",
        "7731be00ed0b1526dcb558c14cf1f62b9c06f415aa4098a95e673db702fe9149",
        "3fc3e2055ba5cb568257cee0eb802ba84f5c994c1db2a88ad00768bd672f4f29",
        "2d944b141c36e085a3e02a485472827a72561abb174c009919b806a831fb3abd",
        "8b86b4b6b2dab15e87abc56d768fc758dd2adbd16813791d9995f977b0bf352e",
        "0cb82f5f33c997cae767659accddc2444ceeb32a793a5af6da9102d0df2cd5f9",
        "d47d92f71e9c88be9e728f6a68b2e365d81be25a781cf1ba040f95323532584c",
        "058116545b6d0a5090e46024f95415685027eb27926dc80b7b7bf9061a1d0b32",
        "cd181fd22a1176d12cbe0aa8d42184f1579a15c3de3de8d109aed4fe4493a01d",
        "9de7617b24ecbc08db040fd3d0cedaac32618b162a826bd313c471c882c885a6",
        "5ac3df151681c84a936e68697c6458aa2fff8200e57039089d7185b8228b339f",
        "50dad55912b043a98dc164182eeca3e2ad09854c05a5abe0a1d29e88e592be07",
        # Bản ghim do các bản YuCrew cài trước ngày 2027-01-01 tạo ra.
        "261b64a99a87bc7c911c6b1df183d5280b28a5201ac34b2ca6dff3255334d43a",
        "e0f46e93079534fa09d40e5ebf7c166dba9229db435fa524cfecaa22f3518200",
        "4ac21a28824374faca4749b54deef505de71beeecf96d43b2eab054bf071f8c9",
        # Tính từ Git tại 31f23f28; lần lượt không Library và có Library.
        # Bản mới chỉ thêm câu hướng dẫn trong section code map tùy chọn.
        "7cec7d9c24318f828b1df211059716b1a3061369cc4fcf45aa486808b5c9f60c",
        "507549e519c1cec5557363bfd915afbb34209b5c83cef584bed816d6f2da7ac5",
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
