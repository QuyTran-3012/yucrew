"""Ý định và seed dùng chung cho test scaffold."""

import hashlib
from pathlib import Path

from aegisflow.bootstrap.scaffold import Agreement
from aegisflow.bootstrap.templates import load_templates, render_tree

ROOT = Path(__file__).resolve().parents[3]
SEED = b"# demo\n"
TEMPLATE = load_templates(ROOT).templates["next-web"]["1.0.1"]
OPTIONS = {
    "project_name": "Demo",
    "package_name": "demo",
    "description": "",
    "integrations": [],
    "domains": [],
}


def rendered(profile="P1", **options):
    return render_tree(TEMPLATE, OPTIONS | options | {"profile": profile})


def agreement(profile="P1", **options):
    return Agreement(
        template_id=TEMPLATE.id,
        template_version=TEMPLATE.version,
        profile=profile,
        options=OPTIONS | options,
        preview_digest=rendered(profile, **options).digest,
        seed_path="README.md",
        seed_digest=hashlib.sha256(SEED).hexdigest(),
    )
