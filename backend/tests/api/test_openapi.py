import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]


def test_export_preserves_snapshot_request_properties():
    result = subprocess.run(
        [sys.executable, "-m", "aegisflow.api.export_openapi", "--check"],
        cwd=ROOT,
        capture_output=True,
        check=False,
    )
    assert result.returncode == 0
    schema = json.loads((ROOT / "contracts/openapi.json").read_text())
    components = schema["components"]["schemas"]
    request_ref = components["ConsoleSnapshot"]["properties"]["requests"]["items"]["$ref"]
    assert {"headSha", "data"} <= components[request_ref.rsplit("/", 1)[-1]]["properties"].keys()
