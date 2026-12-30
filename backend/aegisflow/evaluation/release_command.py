"""Lệnh đánh giá phát hành từ dữ kiện và biên nhận riêng."""

import argparse
import json
import sys
from pathlib import Path

from aegisflow.evaluation.release import (
    CodeStatus,
    Current,
    Facts,
    evaluate_release,
    load_matrix,
    receipt_from_junit,
)


def read_junit_file(base: Path, name: str) -> bytes:
    path = Path(name)
    if path.is_absolute() or not path.parts or ".." in path.parts:
        raise ValueError("invalid_junit")
    target = base
    for part in path.parts:
        target = target / part
        if target.is_symlink():
            raise ValueError("invalid_junit")
    with target.open("rb") as stream:
        data = stream.read(16 * 1024 * 1024 + 1)
    if len(data) > 16 * 1024 * 1024:
        raise ValueError("invalid_junit")
    return data


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--matrix", required=True)
    parser.add_argument("--facts", required=True)
    parser.add_argument("--json", action="store_true")
    try:
        args = parser.parse_args()
        path = Path(args.facts)
        data = json.loads(path.read_text(encoding="utf-8"))
        current = Current.model_validate(data["current"])
        receipts = []
        for item in data["receipts"]:
            fields = dict(item)
            name = fields.pop("junit")
            receipts.append(
                receipt_from_junit(read_junit_file(path.parent, name), Facts.model_validate(fields))
            )
        result = evaluate_release(
            current.profile,
            load_matrix(args.matrix),
            tuple(receipts),
            current,
            dependencies=data["dependencies"],
            capabilities=data["capabilities"],
        )
        if args.json:
            print(result.model_dump_json())
        else:
            for label, items in (
                ("dependencies", result.dependencies),
                ("evidence", result.evidence),
                ("capabilities", result.capabilities),
            ):
                print(label + ":")
                for item in items:
                    if item.state != "met":
                        name = getattr(item, "name", None) or getattr(item, "code", None)
                        reasons = [item.reason] if item.reason else []
                        if isinstance(item, CodeStatus):
                            reasons.extend(x.reason for x in item.tests if x.reason)
                        print(f"  {name}: {', '.join(reasons)}")
        return 0 if result.allowed else 1
    except Exception:
        print("invalid_input", file=sys.stderr)
        return 2
