"""Đọc archive đã ghim cho bản nháp Registry."""

import gzip
import io
import tarfile
import zlib
from typing import BinaryIO, cast

from aegisflow.api.blobs import BlobStore
from aegisflow.context.agent_bundle import AgentVersionError
from aegisflow.contracts.artifacts import ArtifactError
from aegisflow.skills_import.links import ImportFailure
from aegisflow.skills_import.unpack import ARCHIVE_LIMIT, FOLDER_LIMIT, SourceFile, _LimitedReader


def read_archive(blobs: BlobStore, digest: str) -> tuple[SourceFile, ...]:
    if not blobs.verify(digest):
        raise AgentVersionError("not_found")
    try:
        with blobs.open(digest) as stream:
            data = stream.read(ARCHIVE_LIMIT + 1)
    except (ArtifactError, OSError):
        raise AgentVersionError("not_found") from None
    try:
        if len(data) > ARCHIVE_LIMIT:
            raise ValueError
        files = []
        size = 0
        with gzip.GzipFile(fileobj=io.BytesIO(data), mode="rb") as compressed:
            reader = _LimitedReader(compressed)
            with tarfile.open(fileobj=cast(BinaryIO, reader), mode="r|") as tar:
                for member in tar:
                    if not member.isfile() or member.issparse() or len(files) >= 200:
                        raise ValueError
                    size += member.size
                    if size > FOLDER_LIMIT:
                        raise ValueError
                    content = tar.extractfile(member)
                    if content is None:
                        raise ValueError
                    value = content.read(FOLDER_LIMIT + 1)
                    if len(value) != member.size:
                        raise ValueError
                    files.append(SourceFile(path=member.name, data=value))
            while reader.read(65536):
                pass
        return tuple(files)
    except (ValueError, OSError, EOFError, tarfile.TarError, zlib.error, ArtifactError, ImportFailure):
        raise AgentVersionError("snapshot_invalid") from None
