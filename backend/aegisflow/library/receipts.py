"""Biên lai chứng minh từng mục, không phải cả file: mã biên lai được ghi ngược vào chính file chứa mục đó.

Cách băm và ghép mẫu phải trùng `tools/library/sample_runner.py`; test so hai bên.
"""

import hashlib
import json
import re
from collections.abc import Mapping
from typing import Any

from aegisflow.contracts.base import Contract
from aegisflow.library.loader import Code, LibraryError


class Sample(Contract):
    kind: str
    target: str
    samples_digest: str
    expected: str | None


def _canonical(value: Any) -> bytes:
    return (json.dumps(value, sort_keys=True, ensure_ascii=True, separators=(",", ":")) + "\n").encode()


def _hash(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def _error(code: Code) -> LibraryError:
    return LibraryError(code)


def subject_digest(item: dict[str, Any]) -> str:
    excluded = (
        {"receipt", "tool_digest", "image_digest", "config_digest"}
        if "receipt" in item
        else {"verification", "state"}
    )
    return _hash(_canonical({k: v for k, v in item.items() if k not in excluded}))


def _expected(body: str) -> str | None:
    match = re.search(r"(?m)^\s*(?://|--|/\*|#)\s*library-expected:\s*([A-Za-z0-9_./:-]+)", body)
    return match[1] if match else None


def template_files(item: dict[str, Any], files: Mapping[str, str]) -> dict[str, str]:
    def fill(value: str) -> str:
        for name in item["placeholders"]:
            value = value.replace("{{" + name + "}}", "sample")
        if "{{" in value:
            raise _error("receipt_invalid")
        return value

    test = item["test"]
    name = fill(item["path_pattern"])
    if name == test:
        raise _error("receipt_invalid")
    prefix = test.removesuffix(".test.mjs") + ".app/"
    helpers = {path[len(prefix) :]: fill(value) for path, value in files.items() if path.startswith(prefix)}
    if name in helpers or test in helpers:
        raise _error("receipt_invalid")
    body = fill(files[test])
    marker = "-- library-template\n"
    if test.endswith(".test.sql") and marker in body:
        if body.count(marker) != 1 or helpers or name <= "000-library-setup.sql":
            raise _error("receipt_invalid")
        setup, body = body.split(marker)
        return {"000-library-setup.sql": setup, name: fill(item["content"]), test: body}
    return {**helpers, name: fill(item["content"]), test: body}


def samples(kind: str, item: dict[str, Any], files: Mapping[str, str]) -> tuple[Sample, ...]:
    result: list[Sample] = []

    def add(category: str, values: dict[str, str], target: str, expected: str | None) -> None:
        result.append(
            Sample(kind=category, target=target, samples_digest=_hash(_canonical(values)), expected=expected)
        )

    try:
        if kind == "check":
            for category in ("positive", "negative", "exceptions"):
                if not item[category]:
                    raise _error("receipt_invalid")
                for name in item[category]:
                    body = files[name]
                    expected = _expected(body) if category == "negative" else None
                    if category == "negative" and expected is None:
                        raise _error("receipt_invalid")
                    add(category, {name: body}, name, expected)
        elif kind in ("case", "template", "file_template"):
            test = item["test_template"] if kind == "case" else item["test"]
            body = files[test]
            if kind == "case":
                expected = _expected(body)
                if expected is None:
                    raise _error("receipt_invalid")
                for category in ("before", "after"):
                    if test in item[category]:
                        raise _error("receipt_invalid")
                    add(
                        category,
                        {**item[category], test: body},
                        test,
                        expected if category == "before" else None,
                    )
            else:
                add("template", template_files(item, files), test, None)
        else:
            raise _error("receipt_invalid")
    except (KeyError, TypeError, ValueError):
        raise _error("receipt_invalid") from None
    return tuple(result)


def verify(
    kind: str, item: dict[str, Any], files: Mapping[str, str], receipt_bytes: bytes, digest: str
) -> None:
    if not receipt_bytes:
        raise _error("receipt_missing")
    if _hash(receipt_bytes) != digest:
        raise _error("receipt_changed")
    try:
        receipt = json.loads(receipt_bytes)
        if (
            not isinstance(receipt, dict)
            or set(receipt)
            != {"runner_digest", "subject_digest", "subject", "date", "samples", "accepted", "format_version"}
            or receipt["format_version"] != "1.0.0"
            or not isinstance(receipt["samples"], list)
        ):
            raise _error("receipt_invalid")
        if receipt["accepted"] is not True or any(
            run.get("accepted") is not True for run in receipt["samples"]
        ):
            raise _error("receipt_failed")
        if receipt["subject"] != item["id"] or receipt["subject_digest"] != subject_digest(item):
            raise _error("receipt_stale")
        actual = [
            (run["kind"], run["target"], run["samples_digest"], run["expected"]) for run in receipt["samples"]
        ]
        wanted = [(s.kind, s.target, s.samples_digest, s.expected) for s in samples(kind, item, files)]
        if sorted(actual, key=str) != sorted(wanted, key=str):
            raise _error("receipt_stale")
        pins = item if kind == "check" else (item.get("verification") or {})
        if any(
            pins.get(key) is not None and any(run.get(key) != pins[key] for run in receipt["samples"])
            for key in ("tool_digest", "image_digest", "config_digest")
        ):
            raise _error("receipt_stale")
    except (ValueError, TypeError, KeyError, AttributeError):
        raise _error("receipt_invalid") from None
