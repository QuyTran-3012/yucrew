from pathlib import Path

import yaml


def test_ops_compose_has_minimum_access():
    root = Path(__file__).resolve().parents[3]
    service = yaml.safe_load((root / "deploy/compose.home.yaml").read_text())["services"]["ops"]
    assert service["cpus"] == 1
    assert service["mem_limit"] == "512m"
    assert service["read_only"] is True
    assert service["cap_drop"] == ["ALL"]
    assert service["restart"] == "unless-stopped"
    assert service["entrypoint"] == ["python", "-c"]
    mounts = service["volumes"]
    assert any("/var/run/docker.sock:/var/run/docker.sock" in mount for mount in mounts)
    assert all("/secrets/key" not in mount for mount in mounts)
    assert any("/data:" in mount and mount.endswith(":ro") for mount in mounts)
    assert "healthcheck" in service
