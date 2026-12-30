import ast
import itertools
from collections import defaultdict
from pathlib import Path

API_ROOT = Path(__file__).resolve().parents[2] / "aegisflow/api"
EXPECTED_DUPLICATE_PAIRS = {
    (
        "aegisflow.api.ask_manager.Empty",
        "aegisflow.api.previews.Empty",
    ),
    (
        "aegisflow.api.accounts.RevisionBody",
        "aegisflow.api.agent_drafts.RevisionBody",
    ),
    (
        "aegisflow.api.accounts.RevisionBody",
        "aegisflow.api.library_commands.RevisionBody",
    ),
    (
        "aegisflow.api.agent_drafts.RevisionBody",
        "aegisflow.api.library_commands.RevisionBody",
    ),
}


def test_api_contract_names_are_unique_except_explicit_legacy_pairs():
    contracts: dict[str, list[str]] = defaultdict(list)
    for path in API_ROOT.glob("*.py"):
        module = f"aegisflow.api.{path.stem}"
        tree = ast.parse(path.read_text())
        for node in tree.body:
            if isinstance(node, ast.ClassDef) and any(
                isinstance(base, ast.Name) and base.id == "Contract" for base in node.bases
            ):
                contracts[node.name].append(f"{module}.{node.name}")

    duplicate_pairs = {
        pair
        for members in contracts.values()
        if len(members) > 1
        for pair in itertools.combinations(sorted(members), 2)
    }
    assert duplicate_pairs == EXPECTED_DUPLICATE_PAIRS
