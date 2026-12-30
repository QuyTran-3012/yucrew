"""Giàn đầu cuối của tri thức: lab giao hàng (engine, API, CLI giả) thêm truy hồi bật.

Repository được thêm một commit trước mọi yêu cầu: `tsconfig.json` để có stack (nguồn không có stack
thì không được đưa vào prompt) và một rule bắt buộc trong AGENTS.md.
"""

from datetime import UTC, datetime, timedelta
from uuid import uuid4

from sqlalchemy import select, update

from aegisflow.context.manifests import load_manifest
from aegisflow.db import tables as t
from aegisflow.delivery.credentials import credential_ref, save_token
from aegisflow.orchestration import recovery
from aegisflow.orchestration.policy import EnginePolicy
from tests.api.test_fake_planning import create_and_drain
from tests.api.test_knowledge import SHARED, Api, url
from tests.knowledge.test_prompt import block
from tests.orchestration.conftest import REGISTRY, run_jobs
from tests.workflows.test_bugfix_refactor import complete, configure
from tests.workflows.test_to_merge import setup_lab

RULE = "```aegisflow\ntests.required: true\n```"
LESSON = "When the default limit of list notes changes, update the expectation test too"
TITLE = "Default limit of list notes is wrong"
LEARN = REGISTRY.workflows["bugfix"].final.stages[-1]


class Knowledge:
    def __init__(self, lab, app, bind_repository, make_project):
        self.lab = setup_lab(lab, app)
        self.api = Api(lab.client, lab.signed_in)
        self.bind, self.make_project = bind_repository, make_project
        self.engine, self.project = lab.engine, lab.project
        self._commit_stack_and_rule()
        configure(self.lab, workflow="bugfix")
        self.switch("on")

    def _commit_stack_and_rule(self):
        lab = self.lab
        (lab.repo / "tsconfig.json").write_text("{}\n")
        with (lab.repo / "AGENTS.md").open("a") as rules:
            rules.write(f"\n{RULE}\n")
        lab.git(lab.repo, "add", "tsconfig.json", "AGENTS.md")
        author = ("-c", "user.name=fixture", "-c", "user.email=fixture@example.invalid")
        lab.git(lab.repo, *author, "commit", "--no-verify", "-m", "stack and rule")
        for bare in (lab.remote, lab.clone):
            lab.git(lab.repo, "push", str(bare), "main")
        lab.base = lab.git(lab.repo, "rev-parse", "HEAD")
        lab.github.intent.base_sha = lab.base
        binding = t.repository_binding
        with lab.engine.begin() as conn:
            conn.execute(update(binding).where(binding.c.id == lab.repository).values(remote_sha=lab.base))

    def switch(self, value):
        adapter = self.lab.adapter
        adapter.settings = adapter.settings.model_copy(update={"knowledge": value})

    def other_project(self):
        """Project thứ hai trên cùng nội dung repository."""
        project = self.make_project("other-" + uuid4().hex)
        with self.engine.begin() as conn:
            actor = conn.scalar(select(t.owner_credential.c.actor_id))
            conn.execute(t.project_member.insert().values(project_id=project, actor_id=actor))
        repository = self.bind(
            project,
            clone_path=str(self.lab.clone),
            remote_sha=self.lab.base,
            identity="https://github.com/example/other",
            github_repo_id=43,
        )
        save_token(self.lab.root, credential_ref(project, repository), "gh" + "s_" + "y" * 30)
        return project

    def merge_bugfix(self, lesson=LESSON):
        """Yêu cầu bugfix đến merge `verified`; bước `learn` còn chờ chạy."""
        lab = self.lab
        lab.script["lessons"] = lambda data, work: {
            "lessons": [{"text": lesson, "scope": "project", "evidence": []}],
            "proposals": [],
        }
        lab.script["review"] = lambda data, work: {
            "verdict": "approve",
            "must_fix": [],
            "follow_up": [{"title": "Improve", "why": "Follow up"}],
        }
        request = lab.run(workflow="bugfix")
        complete(lab, request)
        return request

    def learn(self, request):
        self.lab.resume(request)
        with self.engine.connect() as conn:
            run = conn.execute(
                select(t.stage_run).where(
                    t.stage_run.c.request_id == request.id, t.stage_run.c.stage_id == LEARN
                )
            ).one()
        assert run.status == "succeeded"
        return run

    def only_source(self, project):
        response = self.api.client.get(f"{url(project)}/sources")
        assert response.status_code == 200
        (item,) = response.json()["items"]
        return item

    def taught(self, lesson=LESSON):
        """Bài học đã được chủ dự án duyệt và xuất bản qua HTTP."""
        self.learn(self.merge_bugfix(lesson))
        item = self.only_source(self.project)
        self.api.publish(self.project, item["newest"]["versionId"])
        return self.only_source(self.project)

    def share(self, version_id):
        response = self.api.step(self.project, "share", version_id)
        assert response.status_code == 200, response.text
        copy = response.json()["value"]["copyVersionId"]
        self.api.publish(None, copy)
        return self.api.version(None, copy)

    def revoke(self, version_id, reason):
        response = self.api.step(self.project, "revoke", version_id, extra={"reason": reason})
        assert response.status_code == 200, response.text

    def ask(self, project=None):
        """Yêu cầu mới có từ khớp; chạy đến cửa duyệt plan."""
        lab = self.lab
        request = create_and_drain(
            lab.client,
            lab.signed_in,
            self.engine,
            lab.store,
            project or self.project,
            drain=False,
            workflow="bugfix",
            title=TITLE,
        )
        assert request is not None
        lab.github.intent.branch = "aegisflow/" + request.key
        run_jobs(self.engine, lab.store, lab.adapter)
        return request

    def recover(self, attempt_id):
        """Lease hết hạn: đường phục hồi thật kết thúc lượt bị từ chối và phát lại stage."""
        later = datetime.now(UTC) + timedelta(hours=1)
        with self.engine.connect() as conn:
            (expired,) = [
                item for item in recovery.scan_expired(conn, now=later) if item.attempt_id == attempt_id
            ]
        clear = recovery.Observations(process="stopped", external="clear")
        decision = recovery.recover(
            self.engine,
            expired,
            lambda _: clear,
            registry=REGISTRY,
            policy=EnginePolicy(),
            now=later,
        )
        assert decision.action == "requeued"
        with self.engine.begin() as conn:  # khỏi chờ backoff
            conn.execute(
                update(t.stage_run).where(t.stage_run.c.id == expired.run_id).values(not_before=None)
            )
        run_jobs(self.engine, self.lab.store, self.lab.adapter)

    def runs(self, request, stage_id):
        """(StageInput, prompt) của từng lượt CLI đã chạy cho stage này, theo thứ tự."""
        return [
            (data, text)
            for data, text in self.lab.prompts
            if data.request_id == request.id and data.stage_id == stage_id
        ]

    def passages(self, request, stage_id="plan"):
        """Nội dung đoạn tri thức của từng lượt."""
        found = [block(text) for _, text in self.runs(request, stage_id)]
        return [[item["body"] for item in value["passages"]] if value else [] for value in found]

    def manifest(self, project, attempt_id):
        with self.engine.connect() as conn:
            row = load_manifest(conn, project, attempt_id)
        assert row is not None
        return row.manifest

    def attempt(self, attempt_id):
        with self.engine.connect() as conn:
            return conn.execute(select(t.attempt).where(t.attempt.c.id == attempt_id)).one()

    def shared_sources(self):
        return self.api.client.get(f"{SHARED}/sources").json()["items"]
