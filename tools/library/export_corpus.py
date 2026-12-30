"""Xuất corpus để nhập bản nháp; approved trong file không phê duyệt nội dung.

knowledge_import luôn tạo draft; chủ sở hữu phải duyệt trong kho tri thức.
"""

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

import yaml
from aegisflow.knowledge.retrieval import load_corpus


class ExportError(ValueError):
    pass


VALIDATOR = Path(__file__).with_name("validate.mjs")


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def canonical(value: object) -> bytes:
    return (
        json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        + "\n"
    ).encode()


def export(
    root: Path,
    out: Path,
    project: str,
    *,
    cases: tuple[str, ...] = (),
    allow_draft: bool = False,
) -> None:
    result = subprocess.run(
        ["node", str(VALIDATOR), str(root), "--json"], capture_output=True, check=False
    )
    if result.returncode:
        raise ExportError("invalid library")
    validation = json.loads(result.stdout)
    if validation["errors"]:
        raise ExportError("invalid library")
    if out.is_symlink() or (out.exists() and (not out.is_dir() or any(out.iterdir()))):
        raise ExportError("output not empty")
    manifests = {
        p.parent.name: json.loads(p.read_text())
        for p in sorted(root.glob("stacks/*/stack.yaml"))
    }
    selected = []
    for path in sorted(root.glob("stacks/*/cases/*.json")):
        raw = path.read_bytes()
        case = json.loads(raw)
        if cases and case["id"] not in cases:
            continue
        if not case["rights"] or case["state"] not in (
            ("draft", "verified", "approved")
            if allow_draft
            else ("verified", "approved")
        ):
            continue
        if case["origin"] == "real" and case["project_id"] != project:
            continue
        selected.append((case, raw))
    if cases and set(cases) != {case["id"] for case, _ in selected}:
        raise ExportError("case unavailable")
    if not selected:
        raise ExportError("no cases")
    temp = Path(tempfile.mkdtemp(prefix=".library-export-", dir=out.parent))
    try:
        (temp / "entries").mkdir()
        sidecar = {"library_digest": validation["digest"], "cases": {}}
        queries = []
        sentences: dict[str, str] = {}
        for case, raw in selected:
            ident = case["id"]
            version = case["content_version"]
            if not isinstance(version, str) or not re.fullmatch(
                r"[1-9][0-9]*", version
            ):
                raise ExportError(f"invalid version: {ident}")
            stacks = sorted(
                {d for s in case["stacks"] for d in manifests[s]["detector_ids"]}
            )
            if not stacks:
                raise ExportError(f"missing detector: {ident}")
            versions = case["versions"]
            version_range = None
            # Kho so range với phiên bản của chính stack; ràng buộc của công nghệ
            # khác (vd. node trong case Next.js) chỉ ghi ở sidecar.
            own = {
                name
                for s in case["stacks"]
                for name in (
                    s,
                    *manifests[s]["detector_ids"],
                    *manifests[s]["detect_packages"],
                )
            }
            if (
                len(stacks) == 1
                and versions
                and len(versions) == 1
                and own & set(versions)
            ):
                value = next(iter(versions.values()))
                if not re.fullmatch(r"[0-9]+(?:\.[0-9]+)*", value):
                    raise ExportError(f"invalid version range: {ident}")
                version_range = [value, value]
            case_digest = digest(raw)
            body = (
                "\n".join(case[k] for k in ("symptom", "cause", "fix", "prevention"))
                + f"\nCase {ident} digest {case_digest}\n"
            )
            if not 60 <= len(body.split()) <= 200:
                raise ExportError(f"invalid passage length: {ident}")
            for sentence in re.split(r"(?<=[.!?])\s+", body):
                words = re.findall(r"\w+", sentence.casefold())
                if len(words) >= 6:
                    key = " ".join(words)
                    if key in sentences and sentences[key] != ident:
                        raise ExportError(f"shared sentence: {sentences[key]}, {ident}")
                    sentences[key] = ident
            front = {
                "id": ident,
                "version": int(version),
                "project_id": project,
                "stacks": stacks,
                "version_range": version_range,
                "tags": case["principles"],
                "title": case["title"],
                "state": "approved",
                "source": case["sources"],
            }
            # JSON là YAML; escape dấu gạch để không phá bộ tách front matter.
            header = json.dumps(front, ensure_ascii=False).replace("---", "\\u002d" * 3)
            passage = f"---\n{header}\n---\n{body}".encode()
            (temp / "entries" / f"{ident}.md").write_bytes(passage)
            sidecar["cases"][ident] = {
                "case_digest": case_digest,
                "passage_digest": digest(passage),
                "sources_digest": digest(canonical(case["sources"])),
                "rights_digest": digest(canonical(case["rights"])),
                "versions": versions,
                "library_stacks": case["stacks"],
                "detector_stacks": stacks,
                "state": case["state"],
                "draft": case["state"] == "draft",
            }
            q = {
                "project_id": project,
                "stack": stacks[0],
                "stack_version": version_range[0] if version_range else None,
                "text": case["title"] + " " + case["symptom"],
                "limit": 3,
            }
            queries.append({"query": q, "expected": [ident]})
        queries.append(
            {"query": queries[0]["query"] | {"text": "zzqx"}, "expected": []}
        )
        (temp / "queries.yaml").write_text(
            "# Chỉ kiểm tra corpus nạp được, không phải phép đo.\n"
            + yaml.safe_dump(queries, allow_unicode=True, sort_keys=True)
        )
        (temp / "sidecar.json").write_bytes(canonical(sidecar))
        load_corpus(temp)
        os.rename(temp, out)
    finally:
        if temp.exists():
            shutil.rmtree(temp)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--library", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--project", required=True)
    parser.add_argument("--case", action="append", default=[])
    parser.add_argument("--allow-draft", action="store_true")
    args = parser.parse_args()
    try:
        export(
            args.library,
            args.out,
            args.project,
            cases=tuple(args.case),
            allow_draft=args.allow_draft,
        )
    except ExportError as error:
        print(str(error))
        return 1
    except (ValueError, OSError, KeyError, TypeError):
        print("export failed")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
