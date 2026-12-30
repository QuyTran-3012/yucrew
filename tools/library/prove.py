"""Chứng minh từng mục và ghi bằng chứng nguyên tử."""

from __future__ import annotations

import argparse
import fcntl
import json
import os
import re
import tempfile
from contextlib import ExitStack
from functools import cache
from pathlib import Path
from typing import Any

import sample_runner as runner
from aegisflow.library.lifecycle import _receipt
from aegisflow.library.loader import LibraryError
from aegisflow.library.receipts import verify


def atomic(path: Path, data: bytes) -> None:
    fd, name = tempfile.mkstemp(prefix=".proof-", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as out:
            out.write(data)
            out.flush()
            os.fsync(out.fileno())
        os.replace(name, path)
    finally:
        if os.path.exists(name):
            os.unlink(name)


def patch(text: str, identifier: str, changes: dict[str, Any]) -> str:
    decoder = json.JSONDecoder()
    spans: list[dict[str, tuple[int, int]]] = []

    def ws(i: int) -> int:
        while i < len(text) and text[i].isspace():
            i += 1
        return i

    def value(i: int) -> int:
        i = ws(i)
        if text[i] == "[":
            i = ws(i + 1)
            while text[i] != "]":
                i = ws(value(i))
                if text[i] == ",":
                    i = ws(i + 1)
                else:
                    break
            return i + 1
        if text[i] == "{":
            fields: dict[str, tuple[int, int]] = {}
            i = ws(i + 1)
            while text[i] != "}":
                key, i = decoder.raw_decode(text, i)
                i = ws(i)
                start = ws(i + 1)
                end = value(start)
                fields[key] = (start, end)
                i = ws(end)
                if text[i] == ",":
                    i = ws(i + 1)
                else:
                    break
            if "id" in fields and json.loads(text[slice(*fields["id"])]) == identifier:
                spans.append(fields)
            return i + 1
        return decoder.raw_decode(text, i)[1]

    value(0)
    if len(spans) != 1 or not changes.keys() <= spans[0].keys():
        raise runner.Rejected("item_invalid")
    replacements = [
        (spans[0][key], json.dumps(val, ensure_ascii=False))
        for key, val in changes.items()
    ]
    for (start, end), content in sorted(replacements, reverse=True):
        text = text[:start] + content + text[end:]
    return text


def collect(root: Path, stack: str | None, identifier: str | None):
    bases = (
        [root / "stacks" / runner.safe_name(stack)]
        if stack
        else sorted((root / "stacks").iterdir())
    )
    found = []
    for base in bases:
        manifest = json.loads(runner.read_source(base, "stack.yaml"))
        path = base / runner.safe_name(manifest["checks_path"])
        for item in json.loads(runner.read_source(base, manifest["checks_path"])):
            found.append((base, path, "check", item))
        for folder, kind in (("cases", "case"), ("templates", "template")):
            for path in sorted((base / folder).glob("*.json")):
                item = json.loads(
                    runner.read_source(base, path.relative_to(base).as_posix())
                )
                found.append((base, path, kind, item))
    selected = [
        entry for entry in found if identifier is None or entry[3]["id"] == identifier
    ]
    if not selected:
        raise runner.Rejected("item_missing")
    return selected


@cache
def tools_digest(profile: str, tools: Path | None) -> str:
    if profile == "rust":
        return runner.rust_tool_digest(runner.profile_tools(profile, tools))
    with tempfile.TemporaryDirectory(
        dir=runner.ROOT, prefix=".library-pins-"
    ) as folder:
        return runner.copy_tools(
            runner.profile_tools(profile, tools), Path(folder), runner.PROFILES[profile]
        )[1]


def current_pins(
    docker: Any, base: Path, kind: str, item: dict[str, Any], tools: Path | None
) -> dict[str, str]:
    manifest = json.loads(runner.read_source(base, "stack.yaml"))
    profile = manifest["sample_profile"]
    profile = "node" if profile == "nodejs" else profile
    tool = (
        {"typescript": "tsc", "nodejs": "node", "postgresql": "psql"}.get(
            item.get("tool"), item.get("tool")
        )
        if kind == "check"
        else runner.case_tool(profile)
    )
    if kind == "check" and item["argv"] == ["node", "--check"]:
        tool = "node-check"
    tool_digest = tools_digest(profile, tools)
    sample_files: dict[str, str] = {}
    target = ""
    if kind == "case":
        target = item["test_template"]
        sample_files = {
            **item["before"],
            **item["after"],
            target: runner.read_source(base, target).decode(),
        }
    elif kind == "template":
        target = item["test"]
        sample_files = runner.template_files(
            item,
            {
                name: runner.read_source(base, name).decode()
                for name in runner.template_names(base, item)
            },
        )
    app_mode = runner.sample_mode(profile, tool, sample_files, target)
    image = (
        runner.rust_image_id(docker)
        if profile == "rust"
        else runner.browser_image_id(docker)
        if app_mode and (app_mode.browser or app_mode.name == "next")
        else runner.image_id(docker, tool == "psql")
    ).removeprefix("sha256:")
    config = runner.run_config_digest(tool, app_mode)
    if runner.database_sample(profile, tool) or tool == "psql":
        image, config = runner.database_facts(
            docker,
            "sha256:" + image,
            config,
            server_image="sha256:" + image if tool == "psql" else None,
            kind=runner.DATABASE_PROFILES.get(profile, "postgresql"),
        )
    return {"tool_digest": tool_digest, "image_digest": image, "config_digest": config}


def proof_digest(kind: str, item: dict[str, Any]) -> str | None:
    return (
        item.get("receipt")
        if kind == "check"
        else (item.get("verification") or {}).get("receipt_digest")
    )


def prove(args: argparse.Namespace, docker: Any) -> int:
    root = args.library.resolve()
    lock_path = Path(tempfile.gettempdir()) / (
        "aegisflow-library-" + runner.sha(os.fsencode(str(root))) + ".lock"
    )
    fd = os.open(lock_path, os.O_CREAT | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print("library_locked")
            return 1
        return _prove(args, docker, root)


def _prove(args: argparse.Namespace, docker: Any, root: Path) -> int:
    entries = collect(root, args.stack, args.identifier)
    entries.sort(
        key=lambda entry: (
            json.loads(runner.read_source(entry[0], "stack.yaml"))["sample_profile"]
            == "postgresql"
        )
    )
    failed = False
    with ExitStack() as resources:
        shared = resources.enter_context(runner.shared_tools(docker, runner.ROOT))
        databases: dict[Path, dict[str, str]] = {}
        if args.identifier is None:
            bases = (
                [root / "stacks" / runner.safe_name(args.stack)]
                if args.stack
                else sorted((root / "stacks").iterdir())
            )
            for base in bases:
                manifest = json.loads(runner.read_source(base, "stack.yaml"))
                profile = manifest["sample_profile"]
                profile = "node" if profile == "nodejs" else profile
                # Định dạng không có chỗ giữ bằng chứng cho mẫu test đứng riêng: chạy lại mỗi lần.
                for index, name in enumerate(manifest["test_templates"], 1):
                    code = "accepted"
                    try:
                        files, target = runner.test_template_files(base, name)
                        result = runner.execute(
                            docker,
                            runner.ROOT,
                            profile,
                            files,
                            target,
                            runner.case_tool(profile),
                            None,
                            tools=args.tools,
                            shared=shared,
                            resources=resources,
                            database=databases.setdefault(base, {}),
                        )
                        if not result["accepted"]:
                            code = result.get("code", "sample_failed")
                    except (
                        runner.Rejected,
                        runner.DockerError,
                        OSError,
                        ValueError,
                        KeyError,
                        TypeError,
                    ):
                        code = "sample_failed"
                    print(f"{base.name}-test-{index}", code, flush=True)
                    failed |= code != "accepted"
        for base, path, kind, item in entries:
            profile = json.loads(runner.read_source(base, "stack.yaml"))[
                "sample_profile"
            ]
            digest = proof_digest(kind, item)
            try:
                if digest and not re.fullmatch(r"[0-9a-f]{64}", digest):
                    raise runner.Rejected("receipt_invalid")
                if digest and not args.force:
                    receipt_data = _receipt(root, digest)
                    file_names = (
                        [
                            n
                            for category in ("positive", "negative", "exceptions")
                            for n in item[category]
                        ]
                        if kind == "check"
                        else (
                            [item["test_template"]]
                            if kind == "case"
                            else runner.template_names(base, item)
                        )
                    )
                    files = {
                        name: runner.read_source(base, name).decode()
                        for name in file_names
                    }
                    verify(
                        "file_template" if kind == "template" else kind,
                        item,
                        files,
                        receipt_data,
                        digest,
                    )
                    receipt = json.loads(receipt_data)
                    if receipt["runner_digest"] == runner.runner_digest() and all(
                        all(
                            run.get(k) == v
                            for k, v in current_pins(
                                docker, base, kind, item, args.tools
                            ).items()
                        )
                        for run in receipt["samples"]
                    ):
                        print(item["id"], "accepted", flush=True)
                        continue
            except (
                OSError,
                LibraryError,
                runner.Rejected,
                runner.DockerError,
                ValueError,
                KeyError,
                TypeError,
            ):
                pass
            try:
                run_args = argparse.Namespace(
                    library=root,
                    stack=base.name,
                    identifier=item["id"],
                    command=kind,
                    tools=args.tools,
                    write_receipts=False,
                    proving=True,
                    jobs=1
                    if profile in runner.DATABASE_PROFILES or profile == "postgresql"
                    else args.jobs,
                )
                receipt = runner._run_library(
                    run_args, docker, resources, databases.setdefault(base, {}), shared
                )[0]
                accepted = receipt["accepted"]
                code = next(
                    (
                        run.get("code", "sample_failed")
                        for run in receipt["samples"]
                        if not run["accepted"]
                    ),
                    "sample_failed",
                )
                if accepted:
                    pins = {
                        key: receipt["samples"][0][key]
                        for key in ("tool_digest", "image_digest", "config_digest")
                    }
                    if any(
                        any(run.get(k) != v for k, v in pins.items())
                        for run in receipt["samples"]
                    ):
                        raise runner.Rejected("hash_changed")
                    directory = root / "receipts"
                    if directory.is_symlink():
                        raise runner.Rejected("sample_path")
                    directory.mkdir(exist_ok=True)
                    data = runner.canonical(receipt)
                    digest = runner.sha(data)
                    target = directory / (digest + ".json")
                    if target.is_symlink():
                        raise runner.Rejected("sample_path")
                    if target.exists():
                        if not runner._receipt_bytes_match(target, digest):
                            raise runner.Rejected("receipt_changed")
                    else:
                        atomic(target, data)
                    if kind == "check":
                        changes = {**pins, "receipt": digest}
                    else:
                        fields = [
                            "harness_digest",
                            "check_digest",
                            "framework_version",
                            "argv",
                            "cwd",
                            "expected",
                            "before_result",
                            "after_result",
                            "exception_result",
                            "date",
                        ]
                        verification = (
                            dict.fromkeys(fields)
                            | pins
                            | {
                                "receipt_digest": digest,
                                "harness_digest": receipt["runner_digest"],
                                "date": receipt["date"],
                                "argv": receipt["samples"][0].get("argv"),
                                "cwd": receipt["samples"][0].get("cwd"),
                                "expected": next(
                                    (
                                        run.get("expected")
                                        for run in receipt["samples"]
                                        if run.get("expected")
                                    ),
                                    None,
                                ),
                                "before_result": "accepted" if kind == "case" else None,
                                "after_result": "accepted",
                            }
                        )
                        changes = {"verification": verification, "state": "verified"}
                else:
                    changes = (
                        (
                            {
                                "receipt": None,
                                "tool_digest": None,
                                "image_digest": None,
                                "config_digest": None,
                            }
                            if kind == "check"
                            else {"verification": None, "state": "draft"}
                        )
                        if digest
                        else {}
                    )
            except (
                LibraryError,
                runner.Rejected,
                runner.DockerError,
                OSError,
                ValueError,
                KeyError,
                TypeError,
            ) as error:
                accepted = False
                code = getattr(error, "code", "input_invalid")
                changes = (
                    (
                        {
                            "receipt": None,
                            "tool_digest": None,
                            "image_digest": None,
                            "config_digest": None,
                        }
                        if kind == "check"
                        else {"verification": None, "state": "draft"}
                    )
                    if digest
                    else {}
                )
            if changes:
                source = path.read_text()
                updated = patch(source, item["id"], changes)
                if updated != source:
                    atomic(path, updated.encode())
            print(item["id"], "accepted" if accepted else code, flush=True)
            failed |= not accepted
    named = {proof_digest(kind, item) for _, _, kind, item in collect(root, None, None)}
    folder = root / "receipts"
    if folder.is_dir() and not folder.is_symlink():
        for path in folder.iterdir():
            if (
                re.fullmatch(r"[0-9a-f]{64}\.json", path.name)
                and path.stem not in named
                and path.is_file()
                and not path.is_symlink()
            ):
                path.unlink()
    return int(failed)
