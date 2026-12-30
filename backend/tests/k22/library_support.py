import hashlib
import json
from pathlib import Path
from typing import Any

from aegisflow.library.receipts import samples, subject_digest

PINS = {"tool_digest": "1" * 64, "image_digest": "2" * 64, "config_digest": "3" * 64}


def receipt_for(kind: str, item: dict[str, Any], files: dict[str, str]) -> dict[str, Any]:
    return {
        "format_version": "1.0.0",
        "subject": item["id"],
        "subject_digest": subject_digest(item),
        "runner_digest": "a" * 64,
        "date": "2026-12-27",
        "samples": [{**s.model_dump(), **PINS, "accepted": True} for s in samples(kind, item, files)],
        "accepted": True,
    }


def encode(receipt: Any) -> tuple[bytes, str]:
    data = json.dumps(receipt, sort_keys=True).encode()
    return data, hashlib.sha256(data).hexdigest()


def prove(root: Path, *, cases: bool = True) -> None:
    """Ghi biên lai giả lập rồi ghi mã của nó ngược vào file, như công cụ thật sẽ làm."""
    (root / "receipts").mkdir(exist_ok=True)

    def stamp(kind: str, base: Path, item: dict[str, Any]) -> str:
        names = [p for p in base.rglob("*") if p.is_file()]
        files = {p.relative_to(base).as_posix(): p.read_text() for p in names}
        data, digest = encode(receipt_for(kind, item, files))
        (root / "receipts" / f"{digest}.json").write_bytes(data)
        return digest

    for base in (root / "stacks").iterdir():
        path = base / "checks.json"
        checks = json.loads(path.read_text())
        path.write_text(json.dumps([{**c, **PINS, "receipt": stamp("check", base, c)} for c in checks]))
        for path in sorted((base / "cases").glob("*.json")) if cases else ():
            item = json.loads(path.read_text())
            fields = (
                "harness_digest check_digest framework_version argv cwd expected before_result "
                "after_result exception_result date"
            )
            proof = dict.fromkeys(fields.split()) | PINS | {"receipt_digest": stamp("case", base, item)}
            path.write_text(json.dumps({**item, "state": "verified", "verification": proof}))

        for path in sorted((base / "templates").glob("*.json")) if cases else ():
            item = json.loads(path.read_text())
            fields = (
                "harness_digest check_digest framework_version argv cwd expected before_result "
                "after_result exception_result date"
            )
            proof = (
                dict.fromkeys(fields.split()) | PINS | {"receipt_digest": stamp("file_template", base, item)}
            )
            path.write_text(json.dumps({**item, "state": "verified", "verification": proof}))


def copy_unproven(source: Path, destination: Path) -> Path:
    """Chép thư viện thật và bỏ bằng chứng của nó, để test tự dựng trạng thái cần có."""
    import shutil

    shutil.copytree(source, destination, ignore=shutil.ignore_patterns("receipts"))
    for base in (destination / "stacks").iterdir():
        path = base / "checks.json"
        checks = json.loads(path.read_text())
        bare = [{**c, **dict.fromkeys(PINS), "receipt": None} for c in checks]
        path.write_text(json.dumps(bare, ensure_ascii=False, indent=2) + "\n")
        for path in (*(base / "cases").glob("*.json"), *(base / "templates").glob("*.json")):
            item = json.loads(path.read_text())
            bare = {**item, "state": "draft", "verification": None}
            path.write_text(json.dumps(bare, ensure_ascii=False, indent=2) + "\n")
    return destination


def small_library(
    destination: Path, sources: tuple[tuple[str, str | None], ...], *, mixed: dict[int, str] | None = None
) -> Path:
    """Dựng hai stack và thay nguồn của các rule nền đầu tiên."""
    import re
    import shutil

    source = Path(__file__).resolve().parents[3] / "library"
    copy_unproven(source, destination)
    for stack in (destination / "stacks").iterdir():
        if stack.name not in {"typescript", "react"}:
            shutil.rmtree(stack)
    path = destination / "foundation" / "rules.md"
    body = path.read_text()
    matches = list(re.finditer(r"(?<=```json library-rule\n)[^\n]+", body))
    entries = list(enumerate(zip(matches, sources, strict=False)))
    for index, (match, (digest, parent)) in reversed(entries):
        obj = json.loads(match.group())
        obj["sources"][0]["source_digest"] = digest
        obj["sources"][0]["parent_digest"] = parent
        if mixed and index in mixed:
            obj["sources"].append({**obj["sources"][0], "source_digest": mixed[index], "parent_digest": None})
        body = body[: match.start()] + json.dumps(obj, ensure_ascii=False) + body[match.end() :]
    path.write_text(body)
    prove(destination, cases=False)
    return destination
