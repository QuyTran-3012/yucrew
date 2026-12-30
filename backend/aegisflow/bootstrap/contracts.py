from typing import Annotated, Literal

from pydantic import Field

from aegisflow.contracts.base import Contract, FrozenMap, Id, Sha256

SourceDir = Annotated[str, Field(pattern=r"^src(/[a-z][a-z0-9-]*)+$")]


class InputSpec(Contract):
    value_type: Literal["string", "list"] = Field(alias="type")
    pattern: Annotated[str, Field(min_length=1, max_length=500)]
    max_length: Annotated[int, Field(strict=True, ge=1, le=4096)]


class Boundary(Contract):
    """Chiều phụ thuộc giữa các thư mục; `isolate_children` tách các thư mục con của `from` khỏi nhau."""

    from_: SourceDir = Field(alias="from")
    may_not_import: tuple[SourceDir, ...] = ()
    isolate_children: bool = False


class Template(Contract):
    id: str
    version: str
    status: Literal["approved", "withdrawn"]
    stack: str
    lockfile: str
    inputs: FrozenMap[Id, InputSpec]
    profiles: FrozenMap[Id, tuple[str, ...]]
    commands: FrozenMap[Id, tuple[str, ...]]
    hosts: tuple[str, ...]
    rules: tuple[str, ...]
    skills: tuple[str, ...]
    boundaries: tuple[Boundary, ...]
    files: FrozenMap[str, str]


class TemplateRegistry(Contract):
    templates: FrozenMap[Id, FrozenMap[Id, Template]]


class TreeFile(Contract):
    path: str
    sha256: Sha256
    size: Annotated[int, Field(strict=True, ge=0)]
    content: str


class TreeManifest(Contract):
    files: tuple[TreeFile, ...]
    commands: FrozenMap[Id, tuple[str, ...]]
    hosts: tuple[str, ...]
    rules: tuple[str, ...]
    skills: tuple[str, ...]
    digest: Sha256
