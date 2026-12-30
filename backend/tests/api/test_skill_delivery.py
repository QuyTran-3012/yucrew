from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest
from sqlalchemy import delete, insert, select, update

from aegisflow.api.blobs import BlobStore
from aegisflow.db import tables as t
from aegisflow.delivery.credentials import credential_ref, save_token
from aegisflow.delivery.github_api import GitHubFailed
from aegisflow.skills_import import delivery, store


@pytest.mark.parametrize(
    ("scenario", "code"),
    [
        ("status", "stale_revision"),
        ("token", "credential_missing"),
        *((f"profile_{key}", "forbidden") for key in ("can_read", "can_push", "can_open_pr")),
        *((f"binding_{key}", "forbidden") for key in ("can_read", "can_push", "can_open_pr")),
        ("repo_id", "forbidden"),
        *(
            (f"changed_{key}", "cancelled")
            for key in ("epoch", "permission_revision", "revision", "member", "archived")
        ),
        ("changed_unknown", "unknown_outcome"),
        *((f"github_{key}", "forbidden") for key in ("can_read", "can_push", "can_open_pr")),
    ],
)
def test_delivery_rejects_missing_authority(
    engine, db, owner, member_project, bind_repository, tmp_path, monkeypatch, scenario, code
):
    project = member_project("Delivery")
    ref = bind_repository(project, identity="team/repo", github_repo_id=1)
    with engine.begin() as conn:
        other_actor = uuid4().hex
        conn.execute(insert(t.actor).values(id=other_actor, kind="worker", name="worker"))
        conn.execute(insert(t.project_member).values(project_id=project, actor_id=other_actor))
        conn.execute(
            update(t.repository_profile)
            .where(t.repository_profile.c.project_id == project)
            .values(token_stored=True, can_read=True, can_push=True, can_open_pr=True)
        )
        if scenario == "status":
            conn.execute(
                update(t.repository_binding)
                .where(t.repository_binding.c.project_id == project)
                .values(status="registered")
            )
        elif scenario == "token":
            conn.execute(
                update(t.repository_profile)
                .where(t.repository_profile.c.project_id == project)
                .values(token_stored=False)
            )
        elif scenario.startswith("profile_"):
            conn.execute(
                update(t.repository_profile)
                .where(t.repository_profile.c.project_id == project)
                .values(**{scenario[8:]: False})
            )
        elif scenario.startswith("binding_"):
            permissions: dict[str, bool] = dict.fromkeys(("can_read", "can_push", "can_open_pr"), True)
            permissions[scenario[8:]] = False
            conn.execute(
                update(t.repository_binding)
                .where(t.repository_binding.c.project_id == project)
                .values(permissions=permissions)
            )
    blobs = BlobStore(tmp_path)
    save_token(tmp_path, credential_ref(project, ref), "github_" + "pat_" + "x" * 40)
    writes = []
    clients = []

    class FakeGitHub:
        @classmethod
        def from_token(cls, token):
            clients.append(True)
            return cls()

        def repository(self, remote, *, network_read):
            permissions: dict[str, bool] = dict.fromkeys(("can_read", "can_push", "can_open_pr"), True)
            if scenario.startswith("github_"):
                permissions[scenario[7:]] = False
            return SimpleNamespace(id=2 if scenario == "repo_id" else 1, **permissions)

    monkeypatch.setattr(delivery, "GitHubClient", FakeGitHub)
    monkeypatch.setattr(delivery, "read_archive", lambda *args: ())
    calls = []

    def fake_delivery(github, remote, base, folder, name, digest, skills, valid):
        calls.append(True)
        if not scenario.startswith("changed_"):
            writes.append(True)
            return "https://github.com/team/repo/pull/1"
        assert github.before_request is valid
        assert valid() and github.before_request()
        change = scenario[8:]
        with engine.begin() as conn:
            if change in ("epoch", "permission_revision"):
                column = t.repository_binding.c[change]
                conn.execute(
                    update(t.repository_binding)
                    .where(t.repository_binding.c.project_id == project)
                    .values({change: column + 1})
                )
            elif change == "revision":
                conn.execute(
                    update(t.repository_profile)
                    .where(t.repository_profile.c.project_id == project)
                    .values(revision=t.repository_profile.c.revision + 1)
                )
            elif change == "archived":
                conn.execute(
                    update(t.repository_binding)
                    .where(t.repository_binding.c.project_id == project)
                    .values(archived_at=datetime.now(UTC))
                )
            else:
                conn.execute(
                    delete(t.project_member).where(
                        t.project_member.c.project_id == project, t.project_member.c.actor_id == owner
                    )
                )
        if change == "unknown":
            raise GitHubFailed("unknown_outcome")
        assert not valid()
        assert not github.before_request()
        raise GitHubFailed("cancelled")

    monkeypatch.setattr(delivery, "deliver_many", fake_delivery)
    search_id = uuid4().hex
    now = datetime.now(UTC)
    item = {
        "projectId": project,
        "state": "queued",
        "names": ["sample"],
        "digests": ["a" * 64],
        "folder": "",
        "branchName": "sample",
        "digest": "a" * 64,
    }
    with engine.begin() as conn:
        store.create(conn, search_id, {"kind": "need", "text": "help"}, owner, now)
        conn.execute(
            update(t.skill_search)
            .where(t.skill_search.c.id == search_id)
            .values(state="ready", deliveries=[item])
        )
        row = store.claim_delivery(conn, "worker", now, timedelta(minutes=5))
    assert row is not None
    delivery.run_delivery(engine, blobs, row, "worker", row["claim_count"], lambda: True)
    with engine.connect() as conn:
        result = conn.scalar(select(t.skill_search.c.deliveries).where(t.skill_search.c.id == search_id))[0]
    assert result["state"] == "failed"
    assert result["code"] == code
    if scenario == "status":
        assert clients == []
    assert writes == []
    assert len(calls) == (1 if scenario.startswith("changed_") else 0)
