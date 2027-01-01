"""Đo kiểm ảnh hưởng trên 15 commit đơn gần nhất, chỉ đọc lịch sử Git."""

import argparse
import json
import os
import platform
import subprocess
import tempfile
import time
from collections import OrderedDict
from pathlib import Path

from aegisflow.orchestration.graph_cycle import image_digest
from aegisflow.quality.impact import check_impact
from aegisflow.runtime.code_graph import GraphError, parse_sources


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", type=Path, default=Path.cwd())
    parser.add_argument("--image", default=os.environ.get("YUCREW_GRAPH_IMAGE"))
    parser.add_argument("--count", type=int, default=15)
    parser.add_argument("--output", type=Path, default=Path("/tmp/impact-history.json"))
    parser.add_argument(
        "--uses",
        action="store_true",
        help="Tương thích lệnh cũ; luôn xác nhận nơi dùng",
    )
    args = parser.parse_args()

    def git(*argv: str) -> str:
        return (
            subprocess.check_output(
                ("git", "-C", str(args.repo), *argv),
                stderr=subprocess.DEVNULL,
                timeout=10,
            )
            .decode()
            .strip()
        )

    image = None
    try:
        image = image_digest(args.image)
    except GraphError:
        pass
    versions = {
        "python": platform.python_version(),
        "git": git("--version"),
        "image": image,
        "mode": "without_map",
    }
    print(json.dumps(versions), flush=True)
    commits = git(
        "rev-list", "--no-merges", f"--max-count={args.count}", "HEAD"
    ).splitlines()
    total = 0
    rows = []
    parsed = OrderedDict()
    with tempfile.TemporaryDirectory(prefix="aegisflow-impact-history-") as scratch:
        for commit in reversed(commits):
            before = git("rev-parse", commit + "^")
            deadline = time.monotonic() + 60.0

            def syntax(sources, end=deadline):
                if image is None:
                    return (None,) * len(sources)
                missing = tuple(dict.fromkeys(s for s in sources if s not in parsed))
                if missing:
                    parsed.update(
                        zip(
                            missing,
                            parse_sources(
                                missing,
                                install="impact-history",
                                image=image,
                                deadline_s=max(0.0, end - time.monotonic()),
                            ),
                            strict=True,
                        )
                    )
                values = tuple(parsed[s] for s in sources)
                for source in sources:
                    parsed.move_to_end(source)
                while (
                    len(parsed) > 512
                    or sum(len(key[1]) for key in parsed) > 8 * 1024 * 1024
                ):
                    parsed.popitem(last=False)
                return values

            result = check_impact(
                args.repo,
                Path(scratch),
                "history",
                before,
                commit,
                install="impact-history",
                allowed_files=("**/*",),
                syntax_parser=syntax,
            )
            total += result.counts.broken
            row = {"commit": commit, **result.model_dump(mode="json")}
            rows.append(row)
            print(json.dumps(row), flush=True)
            if args.uses:
                print(f"broken={result.counts.broken} state={result.state}", flush=True)
                for place in result.places:
                    if place.state == "broken":
                        print(
                            f"{place.path}:{place.line} {place.name} {place.reason}",
                            flush=True,
                        )
    summary = {"commits": len(commits), "broken": total}
    args.output.write_text(
        json.dumps({**versions, **summary, "rows": rows}, ensure_ascii=False, indent=2)
        + "\n"
    )
    print(json.dumps(summary), flush=True)


if __name__ == "__main__":
    main()
