import pytest

from aegisflow.api.blobs import BlobStore
from aegisflow.context.agent_bundle import AgentVersionError
from aegisflow.skills_import.archive import read_archive
from aegisflow.skills_import.unpack import SourceFile, _canonical


def test_archive_reader_checks_digest_and_rejects_corruption(tmp_path):
    store = BlobStore(tmp_path)
    files = (SourceFile(path="SKILL.md", data=b"Instructions.\n"),)
    digest = store.write(_canonical(files))
    assert read_archive(store, digest) == files
    with pytest.raises(AgentVersionError, match="not_found"):
        read_archive(store, "a" * 64)
    malformed = store.write(b"invalid gzip archive")
    with pytest.raises(AgentVersionError, match="snapshot_invalid"):
        read_archive(store, malformed)


def test_archive_reader_limits_expanded_trailing_data(tmp_path):
    import gzip

    from aegisflow.skills_import.unpack import UNPACKED_LIMIT

    store = BlobStore(tmp_path)
    digest = store.write(gzip.compress(b"\x00" * (UNPACKED_LIMIT + 1)))
    with pytest.raises(AgentVersionError, match="snapshot_invalid"):
        read_archive(store, digest)


def test_archive_removed_after_verification_is_not_found(tmp_path, monkeypatch):
    store = BlobStore(tmp_path)
    digest = store.write(_canonical((SourceFile(path="SKILL.md", data=b"Instructions.\n"),)))
    verify = store.verify

    def disappear(value):
        valid = verify(value)
        store._path(value).unlink()
        return valid

    monkeypatch.setattr(store, "verify", disappear)
    with pytest.raises(AgentVersionError, match="not_found"):
        read_archive(store, digest)


@pytest.mark.parametrize("kind", ("directory", "symlink", "hardlink", "too_many"))
def test_archive_rejects_non_files_and_excess_files(tmp_path, kind, monkeypatch):
    import io
    import tarfile

    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as tar:
        if kind == "too_many":
            for index in range(201):
                tar.addfile(tarfile.TarInfo(f"file-{index}"), io.BytesIO(b""))
        else:
            member = tarfile.TarInfo("entry")
            member.type = {
                "directory": tarfile.DIRTYPE,
                "symlink": tarfile.SYMTYPE,
                "hardlink": tarfile.LNKTYPE,
            }[kind]
            member.linkname = "target"
            tar.addfile(member)
    extract = tarfile.TarFile.extractfile

    def extract_member(tar, member):
        if not member.isfile():
            return io.BytesIO(b"")
        return extract(tar, member)

    monkeypatch.setattr(tarfile.TarFile, "extractfile", extract_member)
    store = BlobStore(tmp_path)
    digest = store.write(buffer.getvalue())
    with pytest.raises(AgentVersionError, match="snapshot_invalid"):
        read_archive(store, digest)
