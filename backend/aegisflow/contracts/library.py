import re
from datetime import datetime
from typing import Annotated, Any, Literal, Self, get_args

from pydantic import (
    AfterValidator,
    Field,
    SerializerFunctionWrapHandler,
    field_validator,
    model_serializer,
    model_validator,
)

from aegisflow.contracts.base import Contract, FrozenMap, Revision, Sha256, canonical_json, digest_of


def _safe_path(value: str) -> str:
    if (
        not value
        or len(value) > 1024
        or value.startswith("/")
        or any(x in ("", ".", "..") for x in value.split("/"))
        or any(ord(c) < 32 or ord(c) == 127 or c == "\\" for c in value)
    ):
        raise ValueError("invalid path")
    return value


SafePath = Annotated[str, Field(strict=True), AfterValidator(_safe_path)]
NonEmpty = Annotated[str, Field(strict=True, min_length=1)]
LibraryKind = Literal[
    "rule", "review", "check", "syntax", "structure", "file_template", "test_template", "case"
]


def _invalid_path(value: str) -> bool:
    try:
        _safe_path(value)
    except ValueError:
        return True
    return False


class LibrarySource(Contract):
    path: SafePath | None
    anchor: Annotated[str, Field(min_length=1, max_length=1024, strict=True)] | None
    source_digest: (
        Annotated[str, Field(min_length=1, max_length=1024, strict=True, pattern="^[0-9a-f]{64}$")] | None
    )
    author: Annotated[str, Field(min_length=1, max_length=1024, strict=True)] | None
    license: Annotated[str, Field(min_length=1, max_length=1024, strict=True)] | None
    attribution: Annotated[str, Field(min_length=1, max_length=1024, strict=True)] | None
    scope: Annotated[str, Field(min_length=1, max_length=1024, strict=True)]
    parent_digest: (
        Annotated[str, Field(min_length=1, max_length=1024, strict=True, pattern="^[0-9a-f]{64}$")] | None
    )
    url: Annotated[str, Field(min_length=1, max_length=2048, strict=True, pattern="^https://[^\\s]+$")] | None
    accessed: (
        Annotated[
            str, Field(min_length=10, max_length=10, strict=True, pattern="^[0-9]{4}-[0-9]{2}-[0-9]{2}$")
        ]
        | None
    )
    repository: (
        Annotated[str, Field(min_length=1, max_length=200, strict=True, pattern="^[a-z0-9]+(?:-[a-z0-9]+)*$")]
        | None
    )

    @model_validator(mode="after")
    def validate_conditions(self) -> Self:
        if (
            ((self.path is None) == (self.url is None))
            or (self.url is not None and self.accessed is None)
            or (self.path is not None and (self.repository is None or self.source_digest is None))
        ):
            raise ValueError("invalid library object")
        return self


class LibraryVerification(Contract):
    harness_digest: (
        Annotated[str, Field(min_length=1, max_length=1024, strict=True, pattern="^[0-9a-f]{64}$")] | None
    )
    check_digest: (
        Annotated[str, Field(min_length=1, max_length=1024, strict=True, pattern="^[0-9a-f]{64}$")] | None
    )
    config_digest: (
        Annotated[str, Field(min_length=1, max_length=1024, strict=True, pattern="^[0-9a-f]{64}$")] | None
    )
    tool_digest: (
        Annotated[str, Field(min_length=1, max_length=1024, strict=True, pattern="^[0-9a-f]{64}$")] | None
    )
    image_digest: (
        Annotated[str, Field(min_length=1, max_length=1024, strict=True, pattern="^[0-9a-f]{64}$")] | None
    )
    framework_version: Annotated[str, Field(min_length=1, max_length=1024, strict=True)] | None
    argv: (
        Annotated[
            tuple[Annotated[str, Field(min_length=1, max_length=1024, strict=True)], ...],
            Field(min_length=0, max_length=256),
        ]
        | None
    )
    cwd: SafePath | None
    expected: Annotated[str, Field(min_length=1, max_length=1024, strict=True)] | None
    before_result: Annotated[str, Field(min_length=1, max_length=1024, strict=True)] | None
    after_result: Annotated[str, Field(min_length=1, max_length=1024, strict=True)] | None
    exception_result: Annotated[str, Field(min_length=1, max_length=1024, strict=True)] | None
    date: (
        Annotated[
            str, Field(min_length=1, max_length=1024, strict=True, pattern="^[0-9]{4}-[0-9]{2}-[0-9]{2}$")
        ]
        | None
    )
    receipt_digest: (
        Annotated[str, Field(min_length=1, max_length=1024, strict=True, pattern="^[0-9a-f]{64}$")] | None
    )


class LibraryRule(Contract):
    id: Annotated[
        str, Field(min_length=1, max_length=1024, strict=True, pattern="^[a-z0-9]+(?:-[a-z0-9]+)*$")
    ]
    version: Annotated[str, Field(min_length=1, max_length=1024, strict=True)]
    scope: Annotated[str, Field(min_length=1, max_length=1024, strict=True)]
    level: Literal["required", "advisory"]
    key: Annotated[str, Field(min_length=1, max_length=1024, strict=True)] | None
    value: Annotated[str, Field(min_length=1, max_length=1024, strict=True)] | None
    principles: Annotated[
        tuple[Literal["S", "O", "L", "I", "D", "DRY", "KISS", "YAGNI"], ...],
        Field(min_length=0, max_length=256),
    ]
    sources: Annotated[tuple[LibrarySource, ...], Field(min_length=1, max_length=256)]
    checks: Annotated[tuple[str, ...], Field(min_length=0, max_length=256)]

    @model_validator(mode="after")
    def validate_conditions(self) -> Self:
        if (self.key is None) != (self.value is None):
            raise ValueError("invalid library object")
        return self


class LibraryCase(Contract):
    id: Annotated[
        str, Field(min_length=1, max_length=1024, strict=True, pattern="^[a-z0-9]+(?:-[a-z0-9]+)*$")
    ]
    content_version: Annotated[str, Field(min_length=1, max_length=1024, strict=True)]
    stacks: Annotated[tuple[str, ...], Field(min_length=1, max_length=256)]
    versions: (
        Annotated[
            FrozenMap[NonEmpty, Annotated[str, Field(min_length=1, max_length=1024, strict=True)]],
            Field(min_length=0, max_length=256),
        ]
        | None
    )
    version_independent: Annotated[bool, Field(strict=True)]
    kind: Annotated[str, Field(min_length=1, max_length=1024, strict=True)]
    principles: Annotated[
        tuple[Literal["S", "O", "L", "I", "D", "DRY", "KISS", "YAGNI"], ...],
        Field(min_length=0, max_length=256),
    ]
    title: Annotated[str, Field(min_length=1, max_length=1024, strict=True)]
    symptom: Annotated[str, Field(min_length=1, max_length=4096, strict=True)]
    cause: Annotated[str, Field(min_length=1, max_length=4096, strict=True)]
    fix: Annotated[str, Field(min_length=1, max_length=4096, strict=True)]
    before: Annotated[
        FrozenMap[NonEmpty, Annotated[str, Field(min_length=1, max_length=65536, strict=True)]],
        Field(min_length=1, max_length=256),
    ]
    after: Annotated[
        FrozenMap[NonEmpty, Annotated[str, Field(min_length=1, max_length=65536, strict=True)]],
        Field(min_length=1, max_length=256),
    ]
    prevention: Annotated[str, Field(min_length=1, max_length=4096, strict=True)]
    primary_gate: Literal["check", "test", "review"]
    check_ids: Annotated[tuple[str, ...], Field(min_length=0, max_length=256)]
    test_template: SafePath | None
    origin: Literal["real", "illustrated"]
    project_id: (
        Annotated[
            str, Field(min_length=1, max_length=1024, strict=True, pattern="^[a-z0-9]+(?:-[a-z0-9]+)*$")
        ]
        | None
    )
    sources: Annotated[tuple[LibrarySource, ...], Field(min_length=1, max_length=256)]
    rights: Annotated[str, Field(min_length=1, max_length=1024, strict=True)] | None
    state: Literal["draft", "verified", "approved"]
    verification: LibraryVerification | None

    @model_validator(mode="after")
    def validate_conditions(self) -> Self:
        if (
            (
                self.state != "draft"
                and (self.verification is None or self.verification.receipt_digest is None)
            )
            or (self.rights is None and self.state != "draft")
            or (self.origin == "real" and self.project_id is None)
            or ((self.versions is None) != self.version_independent)
            or (any(_invalid_path(p) for p in (*self.before, *self.after)))
        ):
            raise ValueError("invalid library object")
        return self


class LibraryCheck(Contract):
    id: Annotated[
        str, Field(min_length=1, max_length=1024, strict=True, pattern="^[a-z0-9]+(?:-[a-z0-9]+)*$")
    ]
    rule_ids: Annotated[tuple[str, ...], Field(min_length=0, max_length=256)]
    case_ids: Annotated[tuple[str, ...], Field(min_length=0, max_length=256)]
    tool: Annotated[str, Field(min_length=1, max_length=1024, strict=True)]
    tool_version: Annotated[str, Field(min_length=1, max_length=1024, strict=True)] | None
    tool_digest: (
        Annotated[str, Field(min_length=1, max_length=1024, strict=True, pattern="^[0-9a-f]{64}$")] | None
    )
    image_digest: (
        Annotated[str, Field(min_length=1, max_length=1024, strict=True, pattern="^[0-9a-f]{64}$")] | None
    )
    config_digest: (
        Annotated[str, Field(min_length=1, max_length=1024, strict=True, pattern="^[0-9a-f]{64}$")] | None
    )
    argv: Annotated[
        tuple[Annotated[str, Field(min_length=1, max_length=1024, strict=True)], ...],
        Field(min_length=1, max_length=256),
    ]
    cwd: SafePath
    timeout_s: Annotated[int, Field(strict=True, ge=1, le=1048576)]
    memory_mb: Annotated[int, Field(strict=True, ge=1, le=1048576)]
    scope: Annotated[str, Field(min_length=1, max_length=1024, strict=True)]
    baseline_allowed: Annotated[bool, Field(strict=True)]
    mode: Literal["advisory", "blocking"]
    positive: Annotated[tuple[SafePath, ...], Field(min_length=0, max_length=256)]
    negative: Annotated[tuple[SafePath, ...], Field(min_length=0, max_length=256)]
    exceptions: Annotated[tuple[SafePath, ...], Field(min_length=0, max_length=256)]
    receipt: (
        Annotated[str, Field(min_length=1, max_length=1024, strict=True, pattern="^[0-9a-f]{64}$")] | None
    )

    @model_validator(mode="after")
    def validate_conditions(self) -> Self:
        if self.mode == "blocking" and (
            not self.positive or not self.negative or not self.exceptions or self.receipt is None
        ):
            raise ValueError("invalid library object")
        return self


class LibraryFileTemplate(Contract):
    id: Annotated[
        str, Field(min_length=1, max_length=1024, strict=True, pattern="^[a-z0-9]+(?:-[a-z0-9]+)*$")
    ]
    content_version: Annotated[str, Field(min_length=1, max_length=1024, strict=True)]
    kind: Annotated[str, Field(min_length=1, max_length=1024, strict=True)]
    path_pattern: SafePath
    content: Annotated[str, Field(min_length=1, max_length=65536, strict=True, repr=False)]
    placeholders: Annotated[
        tuple[
            Annotated[str, Field(min_length=1, max_length=1024, strict=True, pattern="^[a-z][a-z0-9_]*$")],
            ...,
        ],
        Field(min_length=0, max_length=256),
    ]
    rule_ids: Annotated[tuple[str, ...], Field(min_length=0, max_length=256)]
    test: SafePath
    versions: (
        Annotated[
            FrozenMap[NonEmpty, Annotated[str, Field(min_length=1, max_length=1024, strict=True)]],
            Field(min_length=0, max_length=256),
        ]
        | None
    )
    sources: Annotated[tuple[LibrarySource, ...], Field(min_length=1, max_length=256)]
    rights: Annotated[str, Field(min_length=1, max_length=1024, strict=True)] | None
    state: Literal["draft", "verified", "approved"]
    verification: LibraryVerification | None

    @model_validator(mode="after")
    def validate_conditions(self) -> Self:
        if (
            (
                self.state != "draft"
                and (self.verification is None or self.verification.receipt_digest is None)
            )
            or (self.rights is None and self.state != "draft")
            or (
                set(re.findall(r"\{\{([^{}]+)\}\}", self.content + " " + self.path_pattern))
                != set(self.placeholders)
            )
        ):
            raise ValueError("invalid library object")
        return self


class LibraryStack(Contract):
    id: Annotated[
        str, Field(min_length=1, max_length=1024, strict=True, pattern="^[a-z0-9]+(?:-[a-z0-9]+)*$")
    ]
    content_version: Annotated[str, Field(min_length=1, max_length=1024, strict=True)]
    detector_ids: Annotated[
        tuple[
            Annotated[
                str, Field(min_length=1, max_length=1024, strict=True, pattern="^[a-z0-9]+(?:-[a-z0-9]+)*$")
            ],
            ...,
        ],
        Field(min_length=0, max_length=256),
    ]
    requires: Annotated[tuple[str, ...], Field(min_length=0, max_length=256)]
    detect_packages: Annotated[
        tuple[Annotated[str, Field(min_length=1, max_length=1024, strict=True)], ...],
        Field(min_length=0, max_length=256),
    ]
    scopes: Annotated[
        tuple[Annotated[str, Field(min_length=1, max_length=1024, strict=True)], ...],
        Field(min_length=1, max_length=256),
    ]
    supports: Annotated[
        FrozenMap[NonEmpty, Annotated[str, Field(min_length=1, max_length=1024, strict=True)]],
        Field(min_length=0, max_length=256),
    ]
    rule_paths: Annotated[tuple[SafePath, ...], Field(min_length=1, max_length=256)]
    review_path: SafePath
    checks_path: SafePath
    test_templates: Annotated[tuple[SafePath, ...], Field(min_length=0, max_length=256)]
    syntax_path: SafePath | None = None
    structure_path: SafePath | None = None
    file_templates: Annotated[tuple[SafePath, ...], Field(min_length=0, max_length=256)] | None = None
    cases: Annotated[tuple[str, ...], Field(min_length=0, max_length=256)]
    source_digests: Annotated[
        FrozenMap[
            NonEmpty,
            Annotated[str, Field(min_length=1, max_length=1024, strict=True, pattern="^[0-9a-f]{64}$")],
        ],
        Field(min_length=0, max_length=256),
    ]
    sample_profile: Annotated[str, Field(min_length=1, max_length=1024, strict=True)]

    @model_serializer(mode="wrap")
    def serialize_stack(self, handler: SerializerFunctionWrapHandler) -> dict[str, Any]:
        data: dict[str, Any] = handler(self)
        if self.file_templates is None:
            data.pop("file_templates", None)
        return data

    @field_validator("file_templates", mode="before")
    @classmethod
    def validate_file_templates(cls, value: object) -> object:
        if value is None:
            raise ValueError("invalid templates")
        return value


class LibraryRelease(Contract):
    state: Literal["draft", "verified", "approved"]
    version: Annotated[str, Field(min_length=1, max_length=1024, strict=True)]
    digest: Annotated[str, Field(min_length=1, max_length=1024, strict=True, pattern="^[0-9a-f]{64}$")]
    receipt: (
        Annotated[str, Field(min_length=1, max_length=1024, strict=True, pattern="^[0-9a-f]{64}$")] | None
    )

    @model_validator(mode="after")
    def validate_conditions(self) -> Self:
        if self.state != "draft" and self.receipt is None:
            raise ValueError("invalid library object")
        return self


class LibraryItem(Contract):
    id: NonEmpty
    kind: LibraryKind
    content: str = Field(repr=False)
    digest: Sha256

    @model_validator(mode="after")
    def validate_digest(self) -> Self:
        # SHA-256 của JSON chuẩn UTF-8, khóa sắp xếp, không khoảng trắng.
        if self.digest != digest_of(self, {"digest"}):
            raise ValueError("invalid item digest")
        return self


class LibraryRuleContent(Contract):
    metadata: LibraryRule
    metadata_digest: Sha256
    prose: LibraryItem

    @model_validator(mode="after")
    def validate_digest(self) -> Self:
        if digest_of(self.metadata) != self.metadata_digest:
            raise ValueError("invalid metadata digest")
        if self.prose.kind != "rule":
            raise ValueError("item in the wrong section")
        return self


class LibraryStackContent(Contract):
    metadata: LibraryStack
    metadata_digest: Sha256
    rules: tuple[LibraryRuleContent, ...]
    review: LibraryItem
    checks: tuple[LibraryItem, ...]
    cases: tuple[LibraryItem, ...]
    syntax: LibraryItem | None
    structure: LibraryItem | None
    file_templates: FrozenMap[SafePath, LibraryItem]
    test_templates: FrozenMap[SafePath, LibraryItem]

    @model_validator(mode="after")
    def validate_digest(self) -> Self:
        if digest_of(self.metadata) != self.metadata_digest:
            raise ValueError("invalid metadata digest")
        # Loại quyết định luật thu hồi, nên không được đặt nhầm ngăn.
        sections: tuple[tuple[LibraryKind, tuple[LibraryItem | None, ...]], ...] = (
            ("review", (self.review,)),
            ("check", self.checks),
            ("case", self.cases),
            ("syntax", (self.syntax,)),
            ("structure", (self.structure,)),
            ("file_template", tuple(self.file_templates.values())),
            ("test_template", tuple(self.test_templates.values())),
        )
        if any(item is not None and item.kind != kind for kind, items in sections for item in items):
            raise ValueError("item in the wrong section")
        return self


class LibraryReleaseContent(Contract):
    format_version: NonEmpty
    foundation_rules: tuple[LibraryRuleContent, ...]
    stacks: tuple[LibraryStackContent, ...]

    @model_validator(mode="after")
    def validate_size(self) -> Self:
        if len(canonical_json(self.model_dump(mode="json"))) > 8 * 1024 * 1024:
            raise ValueError("library too large")
        return self


class LibraryLimits(Contract):
    """Phần chủ dự án được chỉnh cho một stage; trần nằm ở đây, không chỗ nào khác."""

    stage_id: NonEmpty
    foundation_tokens: Annotated[int, Field(strict=True, ge=0, le=1200)] = 1200
    stack_tokens: Annotated[int, Field(strict=True, ge=0, le=3000)] = 3000
    total_tokens: Annotated[int, Field(strict=True, ge=0, le=10000)] = 10000


class LibraryStagePolicy(LibraryLimits):
    kinds: tuple[LibraryKind, ...]


class LibraryPolicy(Contract):
    library_digest: Sha256
    stages: tuple[LibraryStagePolicy, ...]
    cases_stacks: tuple[NonEmpty, ...] = ()
    case_passages: Annotated[int, Field(strict=True, ge=0, le=3)] = 3
    case_tokens: Annotated[int, Field(strict=True, ge=0, le=2000)] = 2000


class LibraryScope(Contract):
    path: SafePath | Literal["."]  # "." là gốc repo
    stack_id: NonEmpty
    versions: FrozenMap[NonEmpty, NonEmpty]

    @model_validator(mode="after")
    def validate_versions(self) -> Self:
        if any(
            not re.fullmatch(r"[0-9]+(?:\.[0-9]+){0,2}(?:-[0-9A-Za-z.-]+)?(?:\+[0-9A-Za-z.-]+)?", value)
            for value in self.versions.values()
        ):
            raise ValueError("invalid version")
        return self


class LibraryBinding(Contract):
    scopes: tuple[LibraryScope, ...]
    revision: Revision
    confirmed_by: NonEmpty
    confirmed_at: datetime

    @model_validator(mode="after")
    def validate_scopes(self) -> Self:
        if len(canonical_json(self.model_dump(mode="json"))) > 1024 * 1024:
            raise ValueError("binding too large")
        pairs = [(scope.path, scope.stack_id) for scope in self.scopes]
        if len(pairs) != len(set(pairs)):
            raise ValueError("duplicate scope")
        # Một thư mục có thể dùng nhiều stack (Next.js và PostgreSQL) nhưng chỉ có một bản của mỗi công nghệ.
        known: dict[tuple[str, str], str] = {}
        for scope in self.scopes:
            for name, version in scope.versions.items():
                if known.setdefault((scope.path, name), version) != version:
                    raise ValueError("conflicting versions")
        return self


class LibraryReference(Contract):
    release_digest: Sha256
    item_id: NonEmpty
    item_digest: Sha256
    kind: LibraryKind


class LibraryRevocation(Contract):
    source_digest: Sha256
    reason: Literal["outdated", "rights"]


def revocation_blocks(
    reason: Literal["outdated", "rights"], kind: LibraryKind, *, pinned: bool, later_attempt: bool
) -> bool:
    if reason != "outdated" or kind not in get_args(LibraryKind):
        return True
    return not pinned or (kind == "case" and later_attempt)
