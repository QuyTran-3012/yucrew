import gzip
import hashlib
import io
import tarfile

import pytest

from aegisflow.skills_import.links import ImportFailure
from aegisflow.skills_import.unpack import unpack


def archive(entries, *, link=False):
    output = io.BytesIO()
    with tarfile.open(fileobj=output, mode="w:gz") as tar:
        for name, data in entries:
            info = tarfile.TarInfo(name)
            info.mtime = 999
            info.mode = 0o777
            if link:
                info.type = tarfile.SYMTYPE
                info.linkname = "elsewhere"
            else:
                info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    return output.getvalue()


def test_select_folder_and_canonical_archive():
    entries = [("repo/a/z.txt", b"last"), ("repo/a/SKILL.md", b"hello"), ("repo/b/other", b"other")]
    first = unpack(archive(entries), "a")
    second = unpack(archive(list(reversed(entries))), "a")
    assert tuple(f.path for f in first.files) == ("SKILL.md", "z.txt")
    assert tuple(f.data for f in first.files) == (b"hello", b"last")
    assert first.archive == second.archive
    assert first.digest == hashlib.sha256(first.archive).hexdigest()
    with tarfile.open(fileobj=io.BytesIO(first.archive), mode="r:gz") as tar:
        assert all(m.mtime == 0 and m.mode == 0 and m.uid == 0 and m.gid == 0 for m in tar)


@pytest.mark.parametrize(
    "case",
    [
        "traversal",
        "absolute",
        "link",
        "hardlink",
        "device",
        "case",
        "control",
        "backslash",
        "duplicate",
        "roots",
        "sparse",
    ],
)
def test_reject_unsafe_archive(case):
    names = {
        "traversal": ["repo/../escape"],
        "absolute": ["/outside"],
        "case": ["repo/SKILL.md", "repo/skill.md"],
        "control": ["repo/a\x01b"],
        "backslash": ["repo/a\\b"],
        "duplicate": ["repo/a", "repo/a"],
        "roots": ["repo/a", "other/b"],
    }
    if case in ("hardlink", "device", "sparse"):
        output = io.BytesIO()
        with tarfile.open(fileobj=output, mode="w:gz") as tar:
            info = tarfile.TarInfo("repo/a")
            info.type = {
                "hardlink": tarfile.LNKTYPE,
                "device": tarfile.CHRTYPE,
                "sparse": tarfile.GNUTYPE_SPARSE,
            }[case]
            tar.addfile(info)
        data = output.getvalue()
    else:
        data = archive([(name, b"ok") for name in names.get(case, ["repo/a"])], link=case == "link")
    with pytest.raises(ImportFailure) as caught:
        unpack(data)
    assert caught.value.code == "unsafe_archive"


@pytest.mark.parametrize("case", ["bomb", "members", "files", "folder_size", "unpacked", "compressed"])
def test_limits(case):
    import random

    random_bytes = random.Random(1).randbytes
    if case == "bomb":
        data = archive([("repo/a/file", b"x" * 2_000_000)])
    elif case == "members":
        data = archive([(f"repo/other/{i}", b"") for i in range(20001)])
    elif case == "files":
        data = archive([(f"repo/a/{i}", b"x") for i in range(201)])
    elif case == "folder_size":
        data = archive([("repo/a/file", random_bytes(5 * 1024 * 1024 + 1))])
    elif case == "unpacked":
        data = archive([("repo/other/file", b"x" * (60 * 1024 * 1024 + 1))])
    else:
        data = b"x" * (30 * 1024 * 1024 + 1)
    with pytest.raises(ImportFailure) as caught:
        unpack(data, "a")
    assert caught.value.code == "too_large"


@pytest.mark.parametrize("case", ["truncated", "wrong_gzip", "wrong_tar", "trailer", "empty"])
def test_reject_corrupt_archive(case):
    data = archive([("repo/SKILL.md", b"hello")])
    data = {
        "truncated": data[: len(data) // 2],
        "wrong_gzip": b"not gzip",
        "wrong_tar": gzip.compress(b"not tar"),
        "trailer": data[:-5],
        "empty": b"",
    }[case]
    with pytest.raises(ImportFailure) as caught:
        unpack(data)
    assert caught.value.code == "unsafe_archive"


def test_missing_folder():
    with pytest.raises(ImportFailure, match="nothing_found"):
        unpack(archive([("repo/a/SKILL.md", b"hello")]), "b")


def test_skip_links_outside_selected_folder():
    output = io.BytesIO()
    with tarfile.open(fileobj=output, mode="w:gz") as tar:
        info = tarfile.TarInfo("repo/other/link")
        info.type = tarfile.SYMTYPE
        info.linkname = "elsewhere"
        tar.addfile(info)
        info = tarfile.TarInfo("repo/skill/SKILL.md")
        info.size = 2
        tar.addfile(info, io.BytesIO(b"ok"))
    assert unpack(output.getvalue(), "skill").files[0].data == b"ok"


def test_many_members_with_root_link_and_three_skills():
    output = io.BytesIO()
    with tarfile.open(fileobj=output, mode="w:gz") as tar:
        link = tarfile.TarInfo("repo/link")
        link.type = tarfile.SYMTYPE
        link.linkname = "elsewhere"
        tar.addfile(link)
        import random

        content = random.Random(1).randbytes(100_000)
        info = tarfile.TarInfo("repo/other/data")
        info.size = len(content)
        tar.addfile(info, io.BytesIO(content))
        for i in range(4999):
            tar.addfile(tarfile.TarInfo(f"repo/other/{i}"))
        for name in ("one", "two", "three"):
            info = tarfile.TarInfo(f"repo/skills/{name}/SKILL.md")
            info.size = 2
            tar.addfile(info, io.BytesIO(b"ok"))
    assert tuple(f.path for f in unpack(output.getvalue(), "skills").files) == (
        "one/SKILL.md",
        "three/SKILL.md",
        "two/SKILL.md",
    )


def test_filter_skips_unwanted_symlink():
    output = io.BytesIO()
    with tarfile.open(fileobj=output, mode="w:gz") as tar:
        info = tarfile.TarInfo("repo/tests/link")
        info.type = tarfile.SYMTYPE
        info.linkname = "elsewhere"
        tar.addfile(info)
        info = tarfile.TarInfo("repo/SKILL.md")
        info.size = 2
        tar.addfile(info, io.BytesIO(b"ok"))
    result = unpack(output.getvalue(), include=lambda path: not path.startswith("tests/"))
    assert [file.path for file in result.files] == ["SKILL.md"]
