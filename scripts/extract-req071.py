import argparse
import json
from html.parser import HTMLParser
from pathlib import Path

BLOCKS = {
    "adlc-req071-live-receipts": 27,
    "adlc-paired-step-data": 12,
    "adlc-fallback-provider-data": 12,
    "adlc-head-retest-data": 4,
    "adlc-revoke-live-data": 3,
    "adlc-worker-crash-data": 3,
}
FIXTURE = (
    Path(__file__).resolve().parents[1] / "backend/tests/fixtures/req071/receipts.json"
)


class Scripts(HTMLParser):
    def __init__(self):
        super().__init__()
        self.blocks = {}
        self.current = None
        self.data = ""

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if "data-srcdoc" in attrs:
            nested = Scripts()
            nested.feed(attrs["data-srcdoc"])
            self.blocks.update(nested.blocks)
        if tag == "script" and attrs.get("id") in BLOCKS:
            self.current = attrs["id"]
            self.data = ""

    def handle_data(self, data):
        if self.current:
            self.data += data

    def handle_endtag(self, tag):
        if tag == "script" and self.current:
            self.blocks[self.current] = json.loads(self.data)
            self.current = None


def extract(block, name):
    rows = []

    def walk(value, stage=None, run=None):
        if isinstance(value, list):
            for child in value:
                walk(child, stage, run)
        elif isinstance(value, dict):
            stage = value.get("stage", stage)
            run = value.get("run_id", run)
            if "call_id" in value:
                if name == "adlc-req071-live-receipts":
                    source = value
                    counters = {
                        "input_uncached": source["uncached_input"],
                        "cache_read": source["cache_read"],
                        "cache_write": source["cache_write"],
                        "output_total": source["output"],
                        "reasoning_output": source["reasoning_output"],
                    }
                else:
                    source = value["raw"]["last"]
                    counters = {
                        "input_total": source["inputTokens"],
                        "input_uncached": source["inputTokens"]
                        - source["cachedInputTokens"]
                        - source["cacheWriteInputTokens"],
                        "cache_read": source["cachedInputTokens"],
                        "cache_write": source["cacheWriteInputTokens"],
                        "output_total": source["outputTokens"],
                        "reasoning_output": source["reasoningOutputTokens"],
                    }
                row = {
                    "provider_call_id": value["call_id"],
                    "source_namespace": "req071",
                    "source_block": name,
                    "provider": "openai",
                    "model": block.get("model", block.get("capture", {}).get("model")),
                    **counters,
                }
                adapter = block.get("capture", {}).get("adapter")
                if adapter:
                    row["adapter_version"] = adapter
                if run:
                    row["run_label"] = run
                if stage:
                    row["stage_label"] = stage
                rows.append(row)
            for child in value.values():
                walk(child, stage, run)

    walk(block)
    return rows


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("html", type=Path)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    document = Scripts()
    document.feed(args.html.read_text(encoding="utf-8"))
    rows = []
    for name, count in BLOCKS.items():
        extracted = extract(document.blocks[name], name)
        if len(extracted) != count:
            raise ValueError(f"{name}: expected {count}, got {len(extracted)}")
        rows.extend(extracted)
    output = json.dumps(rows, ensure_ascii=False, sort_keys=True, indent=2) + "\n"
    if args.check:
        if FIXTURE.read_bytes() != output.encode():
            raise SystemExit("fixture differs")
    else:
        FIXTURE.write_text(output, encoding="utf-8", newline="\n")


if __name__ == "__main__":
    main()
