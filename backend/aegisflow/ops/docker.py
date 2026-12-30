"""Các thao tác Docker cố định cho tiến trình ops."""

import hashlib
import json
import os
import re
import time
import unicodedata
from datetime import UTC, datetime, timedelta
from subprocess import CompletedProcess
from typing import Protocol

from aegisflow.ops.services import SERVICES
from aegisflow.runtime.docker import Docker, DockerError


class OpsDocker(Docker):
    minimal_env = True


_UNITS = {
    "B": 1,
    "kB": 1000,
    "MB": 1000**2,
    "GB": 1000**3,
    "TB": 1000**4,
    "KiB": 1024,
    "MiB": 1024**2,
    "GiB": 1024**3,
    "TiB": 1024**4,
}


def _size(value: str) -> int | None:
    match = re.fullmatch(r"([0-9.]+)\s*([kKMGT]?i?B)", value)
    return int(float(match[1]) * _UNITS[match[2]]) if match and match[2] in _UNITS else None


def _old(value: object) -> bool:
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        return parsed.tzinfo is not None and parsed < datetime.now(UTC) - timedelta(hours=1)
    except ValueError:
        return False


def _state(info: dict) -> str:
    health = (info.get("Health") or {}).get("Status")
    raw = info.get("Status")
    if (
        health == "unhealthy"
        or raw == "restarting"
        or (raw == "exited" and info.get("ExitCode") not in (0, 137, 143))
    ):
        return "failed"
    if raw == "created" or health == "starting":
        return "starting"
    return {"running": "running", "exited": "stopped", "removing": "stopping"}.get(str(raw), "missing")


class DockerClient(Protocol):
    install_id: str

    def run(
        self, *args: str, stdin: bytes | None = None, timeout: float = 30, check: bool = True
    ) -> CompletedProcess[bytes]: ...


class ManagerError(Exception):
    pass


class Manager:
    def __init__(self, docker: DockerClient):
        self.docker = docker
        self._storage_last: float | None = None
        self._storage: dict = {"imagesBytes": None, "cleanableBytes": None}

    def service_container(self, service: str) -> str:
        if service not in SERVICES:
            raise ManagerError("not_supported")
        compose_service = "db" if service == "database" else service
        try:
            result = self.docker.run(
                "ps",
                "-aq",
                "--no-trunc",
                "--filter",
                f"label=aegisflow.install={self.docker.install_id}",
                "--filter",
                f"label=com.docker.compose.service={compose_service}",
            )
            ids = result.stdout.decode("ascii").split()
            if len(ids) != 1 or not ids[0].isalnum():
                raise ManagerError("docker_error")
            objects = json.loads(self.docker.run("inspect", ids[0]).stdout)
            labels = objects[0]["Config"]["Labels"]
            if (
                len(objects) != 1
                or objects[0]["Id"] != ids[0]
                or labels.get("aegisflow.install") != self.docker.install_id
                or labels.get("com.docker.compose.service") != compose_service
            ):
                raise ManagerError("docker_error")
            return ids[0]
        except (DockerError, ValueError, KeyError, IndexError, TypeError, UnicodeError):
            raise ManagerError("docker_error") from None

    def service_action(self, service: str, action: str) -> None:
        if (
            service not in SERVICES
            or action not in ("restart", "stop", "start")
            or service == "database"
            or (service in ("api", "web", "proxy") and action != "restart")
        ):
            raise ManagerError("not_supported")
        container = self.service_container(service)
        try:
            self.docker.run(action, container, timeout=90)
        except DockerError:
            raise ManagerError("docker_error") from None

    def status(self) -> dict:
        try:
            result = self.docker.run(
                "ps",
                "-aq",
                "--no-trunc",
                "--filter",
                f"label=aegisflow.install={self.docker.install_id}",
            )
            ids = result.stdout.decode("ascii").split()
            if any(not value.isalnum() for value in ids):
                raise ManagerError("docker_error")
            objects = json.loads(self.docker.run("inspect", *ids).stdout) if ids else []
            if len(objects) != len(ids) or {obj["Id"] for obj in objects} != set(ids):
                raise ManagerError("docker_error")
            found = {}
            duplicates = set()
            for obj in objects:
                labels = obj["Config"]["Labels"] or {}
                service = labels.get("com.docker.compose.service")
                service = "database" if service == "db" else service
                if labels.get("aegisflow.install") != self.docker.install_id or service not in SERVICES:
                    continue
                if service in found:
                    duplicates.add(service)
                found[service] = obj
            running = [obj["Id"] for obj in found.values() if obj["State"]["Running"]]
            stats = {}
            if running:
                try:
                    output = self.docker.run("stats", "--no-stream", "--format", "json", *running)
                    stats = {v["ID"]: v for v in map(json.loads, output.stdout.splitlines())}
                except (DockerError, ValueError, KeyError):
                    pass
            services = []
            for service in SERVICES:
                obj = None if service in duplicates else found.get(service)
                state = "failed" if service in duplicates else "missing"
                image = version = since = last_exit = restarts = cpu = memory = None
                if obj:
                    info = obj["State"]
                    state = _state(info)
                    image = obj["Config"].get("Image", "").split("@")[0] or None
                    if image and ":" in image.rsplit("/", 1)[-1]:
                        version = image.rsplit(":", 1)[1]
                    since = info.get("StartedAt") if state == "running" else None
                    restarts = obj.get("RestartCount")
                    if info.get("FinishedAt") and not info["FinishedAt"].startswith("0001-"):
                        last_exit = {"at": info["FinishedAt"], "code": info.get("ExitCode")}
                    sample = next((v for k, v in stats.items() if obj["Id"].startswith(k)), None)
                    if sample:
                        try:
                            cpu = float(sample["CPUPerc"].rstrip("%"))
                        except (ValueError, KeyError):
                            pass
                        try:
                            memory = _size(sample["MemUsage"].split("/")[0].strip())
                        except (ValueError, KeyError):
                            pass
                actions = ["logs"] if obj else []
                if obj and service != "database":
                    if state == "running":
                        actions.append("restart")
                        if service in ("worker", "timer", "preview"):
                            actions.append("stop")
                    elif state in ("stopped", "failed") and service in ("worker", "timer", "preview"):
                        actions.append("start")
                services.append(
                    {
                        "id": service,
                        "state": state,
                        "since": since,
                        "restarts": restarts,
                        "image": image,
                        "version": version,
                        "cpuPercent": cpu,
                        "memoryBytes": memory,
                        "lastExit": last_exit,
                        "actions": actions,
                        "pending": None,
                    }
                )
            now = time.monotonic()
            if self._storage_last is None or now - self._storage_last >= 60:
                try:
                    self._storage = {
                        "imagesBytes": self.images_bytes(),
                        "cleanableBytes": self.cleanable_bytes(),
                    }
                except (ManagerError, KeyError, TypeError, ValueError):
                    self._storage = {"imagesBytes": None, "cleanableBytes": None}
                self._storage_last = now
            return {"services": services, "storage": self._storage.copy()}
        except (DockerError, ValueError, KeyError, IndexError, TypeError, UnicodeError):
            raise ManagerError("docker_error") from None

    def logs(self, service: str, lines: int) -> dict:
        from aegisflow.api.system_logs import _ESCAPE
        from aegisflow.context.projection import mask_secrets

        if lines not in (200, 500, 1000):
            raise ManagerError("not_supported")
        container = self.service_container(service)
        try:
            result = self.docker.run("logs", "--timestamps", "--tail", str(lines), container)
        except DockerError:
            raise ManagerError("docker_error") from None
        groups = []
        for stream, raw in (("stdout", result.stdout), ("stderr", result.stderr)):
            decoded = _ESCAPE.sub("", raw.decode("utf-8", "replace"))
            decoded = "".join(c for c in decoded if c == "\n" or not unicodedata.category(c).startswith("C"))
            masked = mask_secrets(decoded.encode()).decode("utf-8", "replace")
            previous = datetime.min.replace(tzinfo=UTC)
            for line in masked.splitlines():
                at, separator, text = line.partition(" ")
                try:
                    if not separator:
                        raise ValueError
                    parsed = datetime.fromisoformat(at.replace("Z", "+00:00"))
                    if parsed.tzinfo is None:
                        raise ValueError
                    previous = parsed
                except ValueError:
                    text, at = line, None
                groups.append((previous, {"at": at, "stream": stream, "text": text}))
        groups.sort(key=lambda item: item[0])
        cut = len(groups) > 1000
        selected = []
        used = 0
        for _, line in reversed(groups[-1000:]):
            encoded = line["text"].encode()
            remaining = 512 * 1024 - used - bool(selected)
            if remaining <= 0:
                cut = True
                break
            if len(encoded) > remaining:
                line["text"] = encoded[-remaining:].decode("utf-8", "ignore")
                cut = True
            selected.append(line)
            used += len(line["text"].encode()) + (1 if len(selected) > 1 else 0)
            if len(encoded) > remaining:
                break
        return {"lines": list(reversed(selected)), "cut": cut}

    def _inventory(self) -> tuple[list[dict], list[dict], list[dict]]:
        try:

            def inspect_ids(list_args: tuple[str, ...], inspect_args: tuple[str, ...]) -> list[dict]:
                ids = self.docker.run(*list_args).stdout.decode("ascii").split()
                if any(not re.fullmatch(r"(?:sha256:)?[a-zA-Z0-9]+", value) for value in ids):
                    raise ManagerError("docker_error")
                if not ids:
                    return []
                objects = json.loads(self.docker.run(*inspect_args, *ids).stdout)
                if len(objects) != len(ids) or {obj["Id"] for obj in objects} != set(ids):
                    raise ManagerError("docker_error")
                return objects

            label = f"label=aegisflow.install={self.docker.install_id}"
            containers = inspect_ids(("ps", "-aq", "--no-trunc", "--filter", label), ("inspect", "--size"))
            images = inspect_ids(
                ("image", "ls", "-aq", "--no-trunc", "--filter", label), ("image", "inspect")
            )
            networks = inspect_ids(
                ("network", "ls", "-q", "--no-trunc", "--filter", label), ("network", "inspect")
            )
            return containers, images, networks
        except (DockerError, ValueError, KeyError, TypeError, UnicodeError):
            raise ManagerError("docker_error") from None

    def _items(self, containers: list[dict], images: list[dict], networks: list[dict]) -> list[dict]:
        install = self.docker.install_id
        used = {c["Image"] for c in containers}
        service_images = {
            c["Config"].get("Image")
            for c in containers
            if (c["Config"].get("Labels") or {}).get("com.docker.compose.service") in (*SERVICES, "db")
        }
        service_images.update(
            {
                os.environ.get("YUCREW_BACKEND_IMAGE", "aegisflow-backend:local"),
                os.environ.get("YUCREW_WEB_IMAGE", "aegisflow-web:local"),
                "postgres:17",
                "caddy:2.10.2-alpine",
            }
        )
        items = []
        for c in containers:
            labels = c["Config"].get("Labels") or {}
            if (
                labels.get("aegisflow.install") == install
                and not labels.get("com.docker.compose.service")
                and c["State"].get("Status") == "exited"
                and not c["State"].get("Running")
                and _old(c["State"].get("FinishedAt"))
            ):
                items.append(
                    {
                        "id": c["Id"],
                        "kind": "container",
                        "name": c["Name"].lstrip("/"),
                        "bytes": c.get("SizeRw"),
                        "createdAt": c.get("Created"),
                    }
                )
        for image in images:
            labels = (image.get("Config") or {}).get("Labels") or {}
            tags = image.get("RepoTags") or []
            if (
                labels.get("aegisflow.install") == install
                and image["Id"] not in used
                and not service_images.intersection(tags)
                and _old(image.get("Created"))
                and not self.docker.run(
                    "ps", "-aq", "--no-trunc", "--filter", f"ancestor={image['Id']}"
                ).stdout.strip()
            ):
                items.append(
                    {
                        "id": image["Id"],
                        "kind": "image",
                        "name": tags[0] if tags else image["Id"],
                        "bytes": image.get("Size"),
                        "createdAt": image.get("Created"),
                    }
                )
        for network in networks:
            if (
                (network.get("Labels") or {}).get("aegisflow.install") == install
                and not network.get("Containers")
                and not (network.get("Labels") or {}).get("com.docker.compose.network")
                and _old(network.get("Created"))
            ):
                items.append(
                    {
                        "id": network["Id"],
                        "kind": "network",
                        "name": network["Name"],
                        "bytes": None,
                        "createdAt": network.get("Created"),
                    }
                )
        return sorted(items, key=lambda item: (item["kind"], item["id"]))

    def cleanup_list(self) -> dict:
        try:
            items = self._items(*self._inventory())
            data = [[item["id"], item["name"], item["kind"]] for item in items]
            digest = hashlib.sha256(
                json.dumps(data, ensure_ascii=True, separators=(",", ":")).encode()
            ).hexdigest()
            return {"digest": digest, "items": items}
        except (DockerError, KeyError, TypeError, ValueError):
            raise ManagerError("docker_error") from None

    def cleanup(self, digest: str, ids: tuple[str, ...]) -> dict:
        listing = self.cleanup_list()
        if digest != listing["digest"]:
            raise ManagerError("cleanup_changed")
        available = {item["id"]: item for item in listing["items"]}
        removed, not_removed = [], []
        for ident in dict.fromkeys(ids):
            item = available.get(ident)
            if item is None:
                not_removed.append(ident)
                continue
            args = {"container": ("rm",), "image": ("image", "rm"), "network": ("network", "rm")}[
                item["kind"]
            ]
            try:
                self.docker.run(*args, ident)
                removed.append(ident)
            except DockerError:
                not_removed.append(ident)
        if removed:
            self._storage_last = None
        return {"removed": removed, "notRemoved": not_removed}

    def images_bytes(self) -> int:
        _, images, _ = self._inventory()
        return sum(
            image["Size"]
            for image in images
            if ((image.get("Config") or {}).get("Labels") or {}).get("aegisflow.install")
            == self.docker.install_id
        )

    def cleanable_bytes(self) -> int:
        return sum(item["bytes"] or 0 for item in self.cleanup_list()["items"])
