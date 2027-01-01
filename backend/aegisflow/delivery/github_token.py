"""Liên kết bản nháp token với project và profile."""

from datetime import datetime, timedelta

from sqlalchemy import Connection, func, insert, select, update
from sqlalchemy.exc import IntegrityError

from aegisflow.admin.profiles import grant_profile, valid_profile_ref
from aegisflow.db.tables import bootstrap_token, repository_profile, runtime_box_key
from aegisflow.db.tables import github_token_draft as DRAFT
from aegisflow.runtime.sealed_box import Binding, seal

BOOTSTRAP_OWNER = "aegisflow:bootstrap-token-owner"


def binding(project: str | None, profile: str, draft: str, key_id: str, purpose: str = "save") -> Binding:
    bootstrap = purpose in ("bootstrap_save", "bootstrap_remove")
    if bootstrap != (project is None) or bootstrap != (profile == "bootstrap"):
        raise DraftError("binding_scope")
    return Binding(
        table="github_token_draft:" + purpose,
        row_id=draft,
        owner_id=BOOTSTRAP_OWNER if bootstrap else project or "",
        credential_version=profile,
        key_id=key_id,
    )


class DraftError(ValueError):
    pass


def create(
    conn: Connection,
    project: str | None,
    profile: str,
    identity: str,
    token: str,
    can_read: bool,
    can_push: bool,
    can_open_pr: bool,
    *,
    now: datetime | None = None,
    repository_url: str | None = None,
    purpose: str = "save",
) -> None:
    bootstrap = purpose in ("bootstrap_save", "bootstrap_remove")
    if (
        not valid_profile_ref(profile)
        or not token
        or len(token) > 8192
        or purpose not in ("save", "remove", "bootstrap_save", "bootstrap_remove")
        or bootstrap != (project is None)
        or bootstrap != (profile == "bootstrap")
    ):
        raise DraftError("invalid_input")
    if conn.scalar(
        select(DRAFT.c.id).where(
            DRAFT.c.project_id.is_(None) if bootstrap else DRAFT.c.project_id == project,
            DRAFT.c.profile_ref == profile,
            DRAFT.c.state.in_(("pending", "checking", "saving")),
        )
    ):
        raise DraftError("profile_busy")
    key = conn.execute(select(runtime_box_key)).mappings().one_or_none()
    if key is None:
        raise DraftError("box_unavailable")
    instant = now or conn.execute(select(func.clock_timestamp())).scalar_one()
    cipher = seal(
        key["public_key"], binding(project, profile, identity, key["key_id"], purpose), token.encode()
    )
    try:
        with conn.begin_nested():
            conn.execute(
                insert(DRAFT).values(
                    id=identity,
                    project_id=project,
                    profile_ref=profile,
                    profile_revision=conn.scalar(
                        select(repository_profile.c.revision).where(
                            repository_profile.c.project_id == project, repository_profile.c.ref == profile
                        )
                    ),
                    repository_url=repository_url,
                    purpose=purpose,
                    can_read=can_read,
                    can_push=can_push,
                    can_open_pr=can_open_pr,
                    ciphertext=cipher,
                    key_id=key["key_id"],
                    created_at=instant,
                    expires_at=instant + timedelta(minutes=10),
                )
            )
    except IntegrityError:
        raise DraftError("profile_busy") from None


def _end(conn: Connection, identity: str, state: str, code: str | None = None) -> None:
    conn.execute(
        update(DRAFT)
        .where(DRAFT.c.id == identity)
        .values(
            state=state,
            result_code=code or state,
            completed_at=func.clock_timestamp(),
            ciphertext=None,
            key_id=None,
            worker_id=None,
            lease_expires_at=None,
            revision=DRAFT.c.revision + 1,
        )
    )


def claim(conn: Connection, identity: str, worker: str, *, now: datetime | None = None):
    row = conn.execute(select(DRAFT).where(DRAFT.c.id == identity).with_for_update()).mappings().one_or_none()
    instant = now or conn.execute(select(func.clock_timestamp())).scalar_one()
    if row is None or row["state"] not in ("pending", "checking"):
        return None
    if row["expires_at"] <= instant:
        _end(conn, identity, "expired")
        return None
    if row["state"] == "checking" and row["lease_expires_at"] > instant:
        return None
    result = dict(row) | {
        "state": "checking",
        "worker_id": worker,
        "revision": row["revision"] + 1,
        "lease_expires_at": min(row["expires_at"], instant + timedelta(minutes=2)),
    }
    conn.execute(
        update(DRAFT)
        .where(DRAFT.c.id == identity)
        .values(**{k: result[k] for k in ("state", "worker_id", "revision", "lease_expires_at")})
    )
    return result


def cancel(conn: Connection, identity: str, revision: int) -> None:
    row = conn.execute(select(DRAFT).where(DRAFT.c.id == identity).with_for_update()).mappings().one_or_none()
    if row is None or row["state"] not in ("pending", "checking") or row["revision"] != revision:
        raise DraftError("draft_conflict")
    _end(conn, identity, "cancelled")


def expire(conn: Connection, *, now: datetime | None = None) -> int:
    instant = now or conn.execute(select(func.clock_timestamp())).scalar_one()
    ids = conn.scalars(
        select(DRAFT.c.id)
        .where(DRAFT.c.state.in_(("pending", "checking")), DRAFT.c.expires_at <= instant)
        .order_by(DRAFT.c.id)
        .with_for_update(skip_locked=True)
    ).all()
    for identity in ids:
        _end(conn, identity, "expired")
    return len(ids)


def _checked(row, token, mode, client):
    from aegisflow.delivery.credentials import _valid_token
    from aegisflow.delivery.github_api import GitHubClient, GitHubFailed
    from aegisflow.delivery.transport import Remote

    if row["purpose"] == "remove":
        return "removed"
    if row["purpose"] == "bootstrap_remove":
        return "removed"
    if not _valid_token(token):
        raise DraftError("invalid_token")
    if mode == "simulated":
        return "simulated"
    if row["purpose"] == "bootstrap_save":
        github = GitHubClient.from_token(token, client=client)
        try:
            try:
                github._request("GET", f"{github.base}/user")
            except GitHubFailed as error:
                code = "no_access" if error.code in ("auth_failed", "forbidden") else "check_failed"
                raise DraftError(code) from None
            permissions = github.last_permissions
            if permissions is None:
                return "checked"
            if not any(scope in permissions for scope in ("repo", "public_repo")):
                raise DraftError("missing_repo")
            return "checked:" + ",".join(permissions)
        finally:
            if client is None:
                github.client.close()
    if not row["repository_url"]:
        raise DraftError("no_repository")
    remote = Remote.from_identity(row["repository_url"])
    github = GitHubClient.from_token(token, client=client)
    try:
        try:
            info = github.repository(remote)
        except GitHubFailed as error:
            raise DraftError(
                "no_access" if error.code in ("auth_failed", "forbidden", "not_found") else "check_failed"
            ) from None
        if not info.can_read:
            raise DraftError("missing_can_read")
        for name in ("can_read", "can_push", "can_open_pr"):
            if row[name] and not getattr(info, name):
                raise DraftError("missing_" + name)
        if row["can_open_pr"]:
            try:
                github._request(
                    "GET", f"{github.base}/repos/{remote.owner}/{remote.name}/pulls", params={"per_page": "1"}
                )
            except GitHubFailed:
                raise DraftError("missing_can_open_pr") from None
        return "checked"
    finally:
        if client is None:
            github.client.close()


def _run_locked(engine, data_dir, box, identity, worker, *, mode, client):
    from aegisflow.admin.github import remove_token
    from aegisflow.db.tables import audit_log
    from aegisflow.delivery.credentials import CredentialRejected, credential_ref, save_token
    from aegisflow.runtime.sealed_box import BoxError

    with engine.begin() as conn:
        row = conn.execute(select(DRAFT).where(DRAFT.c.id == identity)).mappings().one()
        if row["state"] != "saving":
            row = claim(conn, identity, worker)
            if row is None:
                return False
    try:
        if row["state"] != "saving" and row["project_id"] is not None:
            with engine.connect() as conn:
                revision = conn.scalar(
                    select(repository_profile.c.revision).where(
                        repository_profile.c.project_id == row["project_id"],
                        repository_profile.c.ref == row["profile_ref"],
                    )
                )
            if revision != row["profile_revision"]:
                raise DraftError("stale_profile")
        token = box.open(
            binding(row["project_id"], row["profile_ref"], identity, row["key_id"], row["purpose"]),
            row["ciphertext"],
        ).decode("ascii")
        code = row["result_code"] if row["state"] == "saving" else _checked(row, token, mode, client)
        if row["state"] != "saving":
            with engine.begin() as conn:
                current = (
                    conn.execute(select(DRAFT).where(DRAFT.c.id == identity).with_for_update())
                    .mappings()
                    .one()
                )
                now = conn.scalar(select(func.clock_timestamp()))
                if (
                    current["state"] != "checking"
                    or current["worker_id"] != worker
                    or current["revision"] != row["revision"]
                    or current["lease_expires_at"] <= now
                ):
                    return False
                if current["expires_at"] <= now:
                    _end(conn, identity, "expired", "expired")
                    return True
                revision = conn.scalar(
                    select(repository_profile.c.revision).where(
                        repository_profile.c.project_id == row["project_id"],
                        repository_profile.c.ref == row["profile_ref"],
                    )
                )
                if revision != row["profile_revision"]:
                    raise DraftError("stale_profile")
                conn.execute(
                    update(DRAFT).where(DRAFT.c.id == identity).values(state="saving", result_code=code)
                )
        if row["purpose"] in ("remove", "bootstrap_remove"):
            if row["purpose"] == "bootstrap_remove":
                from aegisflow.db.tables import safe_setting

                with engine.connect() as conn:
                    setting = conn.scalar(
                        select(safe_setting.c.value).where(safe_setting.c.key == "bootstrap")
                    )
                if setting == "on":
                    raise DraftError("bootstrap_enabled")
                from aegisflow.delivery.credentials import remove_token_file

                remove_token_file(data_dir, "bootstrap")
            else:
                remove_token(engine, data_dir, row["project_id"], row["profile_ref"], locked=True)
        else:
            save_token(
                data_dir,
                "bootstrap"
                if row["purpose"] == "bootstrap_save"
                else credential_ref(row["project_id"], row["profile_ref"]),
                token,
            )
        if row["purpose"] in ("bootstrap_save", "bootstrap_remove"):
            stored = row["purpose"] == "bootstrap_save"
            parts = code.split(":", 1)
            code = parts[0]
            conn_values = {
                "id": "bootstrap",
                "stored": stored,
                "stored_at": func.clock_timestamp() if stored else None,
                "checked_at": func.clock_timestamp(),
                "result_code": code,
                "permissions": {"scopes": parts[1].split(",")} if len(parts) == 2 else None,
            }
            with engine.begin() as conn:
                saved = conn.execute(
                    select(bootstrap_token.c.id).where(bootstrap_token.c.id == "bootstrap").with_for_update()
                ).scalar_one_or_none()
                if saved is None:
                    conn.execute(insert(bootstrap_token).values(**conn_values, revision=1))
                else:
                    conn.execute(
                        update(bootstrap_token)
                        .where(bootstrap_token.c.id == "bootstrap")
                        .values(**conn_values, revision=bootstrap_token.c.revision + 1)
                    )
        else:
            grant_profile(
                engine,
                row["project_id"],
                row["profile_ref"],
                can_read=row["can_read"],
                can_push=row["can_push"],
                can_open_pr=row["can_open_pr"],
            )
        with engine.begin() as conn:
            if row["project_id"] is not None:
                conn.execute(
                    update(repository_profile)
                    .where(
                        repository_profile.c.project_id == row["project_id"],
                        repository_profile.c.ref == row["profile_ref"],
                    )
                    .values(
                        token_stored=row["purpose"] == "save",
                        token_stored_at=func.clock_timestamp() if row["purpose"] == "save" else None,
                        token_checked_at=func.clock_timestamp(),
                        token_result=code,
                        revision=repository_profile.c.revision + 1,
                    )
                )
            _end(conn, identity, "saved", code)
            conn.execute(
                insert(audit_log).values(
                    project_id=row["project_id"], action="github.token.finish", detail={"result": code}
                )
            )
        return True
    except (DraftError, CredentialRejected) as error:
        code = str(error)
    except (BoxError, UnicodeError):
        code = "invalid_token"
    except Exception:
        with engine.connect() as conn:
            if conn.scalar(select(DRAFT.c.state).where(DRAFT.c.id == identity)) == "saving":
                return False
        code = "check_failed"
    with engine.begin() as conn:
        current = conn.execute(select(DRAFT).where(DRAFT.c.id == identity).with_for_update()).mappings().one()
        if current["state"] == "saving" or (
            current["state"] == "checking"
            and current["worker_id"] == worker
            and current["revision"] == row["revision"]
        ):
            if current["project_id"] is None:
                saved = (
                    conn.execute(
                        select(bootstrap_token).where(bootstrap_token.c.id == "bootstrap").with_for_update()
                    )
                    .mappings()
                    .one_or_none()
                )
                values = {"checked_at": func.clock_timestamp(), "result_code": code}
                if saved is None:
                    conn.execute(insert(bootstrap_token).values(id="bootstrap", stored=False, **values))
                elif not saved["stored"]:
                    # Token đang lưu vẫn tốt khi token mới bị từ chối: mã lỗi nằm ở bản nháp.
                    conn.execute(
                        update(bootstrap_token)
                        .where(bootstrap_token.c.id == "bootstrap")
                        .values(**values, revision=bootstrap_token.c.revision + 1)
                    )
            _end(conn, identity, "failed", code)
    return True


def run_check(engine, data_dir, box, identity, worker, *, mode="simulated", client=None):
    from aegisflow.admin.owner import OwnerError
    from aegisflow.delivery.token_lock import profile_lock

    with engine.connect() as conn:
        initial = conn.execute(select(DRAFT).where(DRAFT.c.id == identity)).mappings().one_or_none()
    if initial is None or initial["state"] not in ("pending", "checking", "saving"):
        return False
    try:
        with profile_lock(
            engine,
            initial["project_id"] or BOOTSTRAP_OWNER,
            initial["profile_ref"],
        ):
            return _run_locked(engine, data_dir, box, identity, worker, mode=mode, client=client)
    except OwnerError:
        if initial["project_id"] is None:
            return False
        with engine.begin() as conn:
            current = (
                conn.execute(select(DRAFT).where(DRAFT.c.id == identity).with_for_update()).mappings().one()
            )
            if current["state"] == "pending":
                _end(conn, identity, "failed", "profile_busy")
        return True


def cycle(engine, data_dir, box, worker, *, mode="simulated"):
    from sqlalchemy import or_

    if mode == "real" and recheck_stored(engine, data_dir):
        return True

    with engine.begin() as conn:
        expired = expire(conn)
        identity = conn.scalar(
            select(DRAFT.c.id)
            .where(
                or_(
                    DRAFT.c.state.in_(("pending", "saving")),
                    (DRAFT.c.state == "checking") & (DRAFT.c.lease_expires_at <= func.clock_timestamp()),
                )
            )
            .order_by(DRAFT.c.created_at, DRAFT.c.id)
            .limit(1)
        )
    return (
        run_check(engine, data_dir, box, identity, worker, mode=mode)
        if identity
        else bool(expired or reconcile_stored(engine, data_dir))
    )


def recheck_stored(engine, data_dir, *, client=None) -> bool:
    """Check one previously simulated token outside a transaction under its profile lock."""
    from aegisflow.admin.owner import OwnerError
    from aegisflow.db.tables import repository_binding
    from aegisflow.delivery.credentials import CredentialRejected, credential_ref, read_token
    from aegisflow.delivery.token_lock import profile_lock

    # Project chưa nối repo thì chưa có gì để hỏi GitHub: để nguyên cho tới khi có binding.
    with engine.connect() as conn:
        profile = (
            conn.execute(
                select(repository_profile, repository_binding.c.url.label("repository_url"))
                .join(
                    repository_binding,
                    (repository_binding.c.project_id == repository_profile.c.project_id)
                    & (repository_binding.c.profile_ref == repository_profile.c.ref)
                    & repository_binding.c.archived_at.is_(None),
                )
                .where(
                    repository_profile.c.token_stored.is_(True),
                    repository_profile.c.token_result.in_(("simulated", "not_checked")),
                )
                .order_by(repository_profile.c.project_id, repository_profile.c.ref)
                .limit(1)
            )
            .mappings()
            .one_or_none()
        )
    if profile is None:
        return False
    try:
        with profile_lock(engine, profile["project_id"], profile["ref"]):
            try:
                token = read_token(data_dir, credential_ref(profile["project_id"], profile["ref"]))
                row = dict(profile) | {"purpose": "save"}
                code = _checked(row, token, "real", client)
            except (DraftError, CredentialRejected) as error:
                code = str(error)
            with engine.begin() as conn:
                conn.execute(
                    update(repository_profile)
                    .where(
                        repository_profile.c.project_id == profile["project_id"],
                        repository_profile.c.ref == profile["ref"],
                        repository_profile.c.revision == profile["revision"],
                        repository_profile.c.token_result.in_(("simulated", "not_checked")),
                    )
                    .values(token_checked_at=func.clock_timestamp(), token_result=code)
                )
            return True
    except OwnerError:
        return False


def invalidate_restored_tokens(conn: Connection) -> None:
    from sqlalchemy import delete

    conn.execute(delete(DRAFT))
    conn.execute(
        update(repository_profile).values(
            token_stored=False,
            token_stored_at=None,
            token_checked_at=None,
            token_result=None,
            revision=repository_profile.c.revision + 1,
        )
    )


def reconcile_stored(engine, data_dir) -> int:
    from sqlalchemy import DateTime, Integer, Text, cast, column, values

    from aegisflow.delivery.credentials import credential_ref, token_modified_at

    with engine.connect() as conn:
        rows = tuple(
            conn.execute(
                select(repository_profile)
                .where(repository_profile.c.token_result.is_(None))
                .order_by(repository_profile.c.project_id, repository_profile.c.ref)
                .limit(100)
            ).mappings()
        )
    if not rows:
        return 0
    facts = tuple(
        (
            row["project_id"],
            row["ref"],
            row["revision"],
            token_modified_at(data_dir, credential_ref(row["project_id"], row["ref"])),
        )
        for row in rows
    )
    seen = values(
        column("project_id", Text),
        column("ref", Text),
        column("revision", Integer),
        column("stored_at", DateTime(timezone=True)),
        name="seen",
    ).data(facts)
    with engine.begin() as conn:
        result = conn.execute(
            update(repository_profile)
            .where(
                repository_profile.c.project_id == seen.c.project_id,
                repository_profile.c.ref == seen.c.ref,
                repository_profile.c.revision == seen.c.revision,
                repository_profile.c.token_result.is_(None),
            )
            .values(
                token_stored=seen.c.stored_at.is_not(None),
                # Mọi dòng đều NULL thì Postgres coi cột này là text.
                token_stored_at=cast(seen.c.stored_at, DateTime(timezone=True)),
                token_result="not_checked",
            )
        )
        return result.rowcount
