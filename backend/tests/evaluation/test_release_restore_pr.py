"""P1-9: khôi phục bản sao lưu cũ hơn PR đang mở thì nhận lại PR đó, không tạo trùng."""

from uuid import uuid4

from sqlalchemy import create_engine, select

from aegisflow.admin.backup import create_backup
from aegisflow.admin.restore import restore, resume_service
from aegisflow.api.blobs import BlobStore
from aegisflow.db import tables as t
from aegisflow.db.engine import etag_of
from aegisflow.delivery.credentials import credential_ref, save_token
from tests.admin.conftest import restore_url  # noqa: F401
from tests.delivery.small_lab import small_lab  # noqa: F401
from tests.orchestration.conftest import run_jobs


def approve_plan_without_running(lab, request):
    with lab.engine.connect() as conn:
        gate = conn.execute(
            select(t.gate).where(t.gate.c.request_id == request.id, t.gate.c.kind == "plan")
        ).one()
    response = lab.client.post(
        f"/api/v1/projects/{lab.project}/requests/{request.id}/approvals",
        json={
            "gateRunId": gate.gate_run_id,
            "gate": gate.kind,
            "revision": gate.revision,
            "digest": gate.digest,
            "decision": "approve",
        },
        headers=lab.signed_in
        | {"Idempotency-Key": uuid4().hex, "If-Match": etag_of(gate.gate_run_id, gate.revision)},
    )
    assert response.status_code == 200


def test_restore_of_a_backup_older_than_the_pull_request_adopts_it(
    small_lab,  # noqa: F811
    settings,
    restore_url,  # noqa: F811
    tmp_path_factory,
):
    lab = small_lab
    request = lab.run(until=lambda row: row.status == "waiting_approval")
    approve_plan_without_running(lab, request)
    bundle = create_backup(
        settings.model_copy(update={"data_dir": lab.root}), tmp_path_factory.mktemp("backups")
    )

    opened = lab.resume(request)
    assert opened.status == "pr_open" and lab.github.creates == 1

    data_dir = tmp_path_factory.mktemp("restored") / "data"
    restore(bundle, restore_url, data_dir)
    key = tmp_path_factory.mktemp("key") / "key"
    key.write_text("fixture")
    restored = create_engine(restore_url)
    try:
        resume_service(restored, settings.model_copy(update={"key_file": key}), data_dir)
        with restored.connect() as conn:
            operations = conn.execute(select(t.external_operation)).all()
        # Bản sao lưu thật sự cũ hơn PR: nó không biết gì về PR đang mở.
        assert operations == []
        # Token không nằm trong backup; chủ sở hữu nạp lại sau restore.
        save_token(data_dir, credential_ref(lab.project, lab.repository), "gh" + "s_" + "x" * 30)
        lab.engine = restored
        store = BlobStore(data_dir)
        for target in (lab.adapter, lab.adapter.system_stages):
            target.engine, target.store = restored, store
            target.settings = target.settings.model_copy(update={"data_dir": data_dir})
        run_jobs(restored, store, lab.adapter)
        with restored.connect() as conn:
            row = conn.execute(select(t.request).where(t.request.c.id == request.id)).one()
            pull = conn.execute(
                select(t.external_operation).where(t.external_operation.c.kind == "pull_request")
            ).one()
        assert row.status == "pr_open", (row.status, row.blocked_reason)
        assert lab.github.creates == 1 and len(lab.github.pulls) == 1
        assert (pull.status, pull.receipt["number"]) == ("confirmed", lab.github.pulls[0].number)
    finally:
        restored.dispose()
