"""Giao một project ngoài giao dịch, ghi kết quả dưới fence."""

from collections.abc import Callable
from datetime import UTC, datetime

from sqlalchemy import Engine, select, update

from aegisflow.api.blobs import BlobStore
from aegisflow.context.agent_bundle import AgentVersionError
from aegisflow.db.tables import project_member, repository_binding, repository_profile, skill_search
from aegisflow.delivery.credentials import CredentialRejected, credential_ref, read_token
from aegisflow.delivery.github_api import GitHubClient, GitHubFailed
from aegisflow.delivery.transport import Remote
from aegisflow.skills_import import store
from aegisflow.skills_import.archive import read_archive
from aegisflow.skills_import.links import ImportFailure
from aegisflow.skills_import.pull_request import deliver_many


def run_delivery(
    engine: Engine, blobs: BlobStore, row: dict, owner: str, fence: int, valid: Callable[[], bool]
) -> None:
    item = next(item for item in row["deliveries"] if item["state"] == "queued")
    project = item["projectId"]
    code = None
    url = None
    github = None
    try:
        with engine.connect() as db:
            binding = (
                db.execute(
                    select(
                        repository_binding,
                        repository_profile.c.can_read,
                        repository_profile.c.can_push,
                        repository_profile.c.can_open_pr,
                        repository_profile.c.token_stored,
                        repository_profile.c.revision.label("profile_revision"),
                    )
                    .join(
                        repository_profile,
                        (repository_profile.c.project_id == repository_binding.c.project_id)
                        & (repository_profile.c.ref == repository_binding.c.profile_ref),
                    )
                    .where(
                        repository_binding.c.project_id == project, repository_binding.c.archived_at.is_(None)
                    )
                )
                .mappings()
                .first()
            )
        if binding is None:
            raise ImportFailure("not_found")
        if binding["status"] != "ready":
            raise ImportFailure("stale_revision")
        if not binding["token_stored"]:
            raise ImportFailure("credential_missing")
        permissions = binding["permissions"]
        if not all(binding[key] and permissions.get(key) for key in ("can_read", "can_push", "can_open_pr")):
            raise ImportFailure("forbidden")
        token = read_token(blobs.root, credential_ref(project, binding["profile_ref"]))
        github = GitHubClient.from_token(token)
        remote = Remote.from_identity(binding["identity"])

        def allowed() -> bool:
            if not valid():
                return False
            with engine.connect() as db:
                return (
                    db.scalar(
                        select(repository_binding.c.id)
                        .join(
                            repository_profile,
                            (repository_profile.c.project_id == repository_binding.c.project_id)
                            & (repository_profile.c.ref == repository_binding.c.profile_ref),
                        )
                        .join(project_member, project_member.c.project_id == repository_binding.c.project_id)
                        .where(
                            repository_binding.c.project_id == project,
                            repository_binding.c.id == binding["id"],
                            repository_binding.c.epoch == binding["epoch"],
                            repository_binding.c.permission_revision == binding["permission_revision"],
                            repository_binding.c.archived_at.is_(None),
                            repository_binding.c.status == "ready",
                            repository_profile.c.revision == binding["profile_revision"],
                            repository_profile.c.token_stored.is_(True),
                            project_member.c.actor_id == row["created_by"],
                        )
                    )
                    is not None
                )

        github.before_request = allowed
        if not allowed():
            if not valid():
                return
            raise ImportFailure("stale_revision")
        info = github.repository(remote, network_read=True)
        if (binding["github_repo_id"] is not None and binding["github_repo_id"] != info.id) or not (
            info.can_read and info.can_push and info.can_open_pr
        ):
            raise ImportFailure("forbidden")
        skills = tuple(
            (name, read_archive(blobs, digest))
            for name, digest in zip(item["names"], item["digests"], strict=True)
        )
        try:
            url = deliver_many(
                github,
                remote,
                binding["default_branch"],
                item["folder"],
                item["branchName"],
                item["digest"],
                skills,
                allowed,
            )
        except GitHubFailed as error:
            if (
                error.code not in ("unknown_outcome", "already_exists", "invalid", "head_changed")
                or not allowed()
            ):
                raise
            url = deliver_many(
                github,
                remote,
                binding["default_branch"],
                item["folder"],
                item["branchName"],
                item["digest"],
                skills,
                allowed,
            )
    except CredentialRejected:
        code = "credential_missing"
    except AgentVersionError:
        code = "not_found"
    except (GitHubFailed, ImportFailure) as error:
        code = error.code
    except (ValueError, KeyError, TypeError):
        code = "unsafe_archive"
    finally:
        if github is not None and hasattr(github, "client"):
            github.client.close()
    if not valid():
        return
    with engine.begin() as db:
        owned = store.owned_delivery(row["id"], owner, datetime.now(UTC), fence)
        current = db.execute(
            select(skill_search.c.deliveries).where(owned).with_for_update()
        ).scalar_one_or_none()
        if current is None:
            return
        updated = [
            entry | {"state": "open" if url else "failed", "url": url, "code": code}
            if entry["projectId"] == project
            else entry
            for entry in current
        ]
        db.execute(
            update(skill_search)
            .where(owned)
            .values(
                deliveries=updated,
                claim_owner=None,
                claim_expires_at=None,
                updated_at=datetime.now(UTC),
                revision=skill_search.c.revision + 1,
            )
        )
