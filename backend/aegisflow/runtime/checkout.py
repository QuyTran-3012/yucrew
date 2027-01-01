"""Tạo vùng làm việc từ object Git."""

import re
import shutil
from pathlib import Path

from pydantic import TypeAdapter, ValidationError

from aegisflow.context.source_tree import MAX_BATCH_BYTES, SourceRejected, SourceTree, is_protected
from aegisflow.contracts.artifacts import RepoPath
from aegisflow.contracts.base import Contract
from aegisflow.runtime.tree import TreeRejected, _name, validate_links


class CheckoutReport(Contract):
    files: int
    bytes: int
    skipped: tuple[tuple[str, str], ...]


def checkout(tree: SourceTree, target: Path, *, preserve_links: bool = False) -> CheckoutReport:
    if not target.is_dir() or any(target.iterdir()):
        raise SourceRejected("target")
    try:
        if not re.fullmatch(r"[0-9a-f]{40}", tree.sha):
            raise SourceRejected("revision_missing")
        output = tree._git("ls-tree", "-r", "-l", "-z", "--full-tree", tree.sha + "^{commit}")
        records = output.split(b"\0")[:-1]
        if len(records) > 200_000:
            raise SourceRejected("checkout_too_large")
        adapter = TypeAdapter(RepoPath)
        accepted: list[tuple[str, str, int, bool]] = []
        skipped: list[tuple[str, str]] = []
        links: dict[str, str | None] = {}
        link_paths: set[str] = set()
        total = 0
        source_total = 0
        for record in records:
            metadata, raw = record.split(b"\t", 1)
            mode, _, oid, size = metadata.split()
            if size != b"-":
                source_total += int(size)
                if source_total > 2 * 1024**3:
                    raise SourceRejected("checkout_too_large")
            try:
                path = raw.decode("utf-8")
                adapter.validate_python(path)
                _name(path)
            except (UnicodeDecodeError, ValidationError, TreeRejected):
                skipped.append((raw.decode("utf-8", "replace"), "path"))
                continue
            if mode == b"120000":
                links[path] = None
            code = None
            if is_protected(path):
                code = "protected"
            elif mode == b"120000" and not preserve_links:
                code = "symlink"
            elif mode == b"160000":
                code = "submodule"
            elif size == b"-" or int(size) > MAX_BATCH_BYTES:
                code = "too_large"
            if code:
                skipped.append((path, code))
                continue
            if mode == b"120000":
                link_paths.add(path)
            length = int(size)
            total += length
            if total > 2 * 1024**3:
                raise SourceRejected("checkout_too_large")
            accepted.append((path, oid.decode("ascii"), length, mode == b"100755"))
        start = 0
        while start < len(accepted):
            end, count = start, 0
            while end < len(accepted) and count + accepted[end][2] <= MAX_BATCH_BYTES:
                count += accepted[end][2]
                end += 1
            batch = accepted[start:end]
            data = tree._git("cat-file", "--batch", input_data=b"".join(x[1].encode() + b"\n" for x in batch))
            offset = 0
            for path, oid, size, executable in batch:
                line = data.find(b"\n", offset)
                if line < 0 or data[offset:line].split() != [oid.encode(), b"blob", str(size).encode()]:
                    raise SourceRejected("git_failed")
                offset = line + 1
                if data[offset + size : offset + size + 1] != b"\n":
                    raise SourceRejected("git_failed")
                if path in link_paths:
                    try:
                        links[path] = data[offset : offset + size].decode("utf-8")
                    except UnicodeError:
                        pass
                    offset += size + 1
                    continue
                dest = target / path
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(data[offset : offset + size])
                dest.chmod(0o755 if executable else 0o644)
                offset += size + 1
            start = end
        rejected: set[str] = set()
        # Kiểm từng gốc trên cùng bản đồ đầy đủ; không xóa link xấu trước khi xét
        # link khác, vì như vậy sẽ biến chuỗi qua link xấu thành đích bị thiếu.
        for path in sorted(link_paths):
            try:
                validate_links(links, names=(path,))
            except TreeRejected:
                skipped.append((path, "symlink"))
                rejected.add(path)
                continue
            link = links[path]
            assert link is not None
            dest = target / path
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.symlink_to(link)
        total -= sum(size for path, _, size, _ in accepted if path in rejected)
        return CheckoutReport(files=len(accepted) - len(rejected), bytes=total, skipped=tuple(skipped))
    except BaseException:
        for child in target.iterdir():
            if child.is_dir() and not child.is_symlink():
                shutil.rmtree(child)
            else:
                child.unlink()
        raise
