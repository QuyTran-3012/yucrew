"""Kho kết quả dẫn xuất, kiểm digest nguồn và HTML trước khi phục vụ."""

import hashlib
import json
import os
import stat
import tempfile
from pathlib import Path
from typing import Literal

from aegisflow.api.blobs import BlobStore
from aegisflow.contracts.artifacts import MAX_ARTIFACT_BYTES, ArtifactError, SystemDesign
from aegisflow.contracts.base import Contract
from aegisflow.runtime.design_diagram import DiagramError, check_html

Kind = Literal["architecture", "erd"]
Language = Literal["en", "vi"]
Failure = Literal["diagram_image_missing", "diagram_timeout", "diagram_too_large", "diagram_failed"]


class Result(Contract):
    source_digest: str
    image: str
    kind: Kind
    language: Language
    html: str | None = None
    html_digest: str | None = None
    error: Failure | None = None


def load_design(root: Path, digest: str, size: int) -> SystemDesign:
    with BlobStore(root).open(digest) as handle:
        raw = handle.read(MAX_ARTIFACT_BYTES + 1)
    if len(raw) > MAX_ARTIFACT_BYTES or len(raw) != size or hashlib.sha256(raw).hexdigest() != digest:
        raise ArtifactError("artifact_corrupt")
    return SystemDesign.model_validate_json(raw)


def result_path(root: Path, digest: str, image: str, kind: Kind, language: Language) -> Path:
    # Phiên bản cache thay đổi khi quy tắc sinh hoặc kiểm kết quả thay đổi.
    key = hashlib.sha256(json.dumps((1, digest, image, kind, language)).encode()).hexdigest()
    return root / "diagrams" / key[:2] / (key + ".json")


def read_result(root: Path, digest: str, image: str, kind: Kind, language: Language) -> Result | None:
    path = result_path(root, digest, image, kind, language)
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return None
    except OSError:
        raise DiagramError("diagram_failed") from None
    try:
        with os.fdopen(fd, "rb") as handle:
            if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
                raise ValueError
            raw = handle.read(16 * 1024 * 1024 + 1)
        if len(raw) > 16 * 1024 * 1024:
            raise ValueError
        result = Result.model_validate_json(raw)
        if (result.source_digest, result.image, result.kind, result.language) != (
            digest,
            image,
            kind,
            language,
        ):
            raise ValueError
        if result.error is not None:
            if result.html is not None or result.html_digest is not None:
                raise ValueError
        else:
            if result.html is None:
                raise ValueError
            html = check_html(result.html.encode())
            if hashlib.sha256(html).hexdigest() != result.html_digest:
                raise ValueError
        return result
    except (ValueError, OSError):
        raise DiagramError("diagram_failed") from None


def write_result(root: Path, result: Result) -> None:
    path = result_path(root, result.source_digest, result.image, result.kind, result.language)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o750)
    fd, temporary = tempfile.mkstemp(prefix=".tmp-", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(result.model_dump_json().encode())
            os.fchmod(handle.fileno(), 0o440)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)
