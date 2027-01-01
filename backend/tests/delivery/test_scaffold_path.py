"""Đi hết đường từ biểu mẫu tới PR nháp: mỗi bước dùng kết quả thật của bước trước.

Chỉ giả ba thứ: GitHub (API của bootstrap và của PR), model rà soát và sandbox kiểm tra/quét.
Git thật: remote là kho bare trong thư mục tạm, clone do vòng repository của worker tạo.
"""

import base64
import json
from functools import partial
from pathlib import Path

import httpx
import pytest
from sqlalchemy import select

from aegisflow.admin import cli
from aegisflow.contracts.artifacts import Verify, VerifyCommand, VerifySuite
from aegisflow.db import tables as t
from aegisflow.delivery.github_api import GitHubClient
from aegisflow.delivery.transport import Transport
from aegisflow.execution.checks import run_security, run_verify
from aegisflow.orchestration import worker
from aegisflow.orchestration.outputs import adapter_outputs
from aegisflow.quality.runner import SuiteReceipt
from aegisflow.quality.security import SecurityReceipt
from tests.api.test_bootstrap import BODY, URL
from tests.api.test_bootstrap_intents import counts, enable
from tests.api.test_bootstrap_link import link
from tests.bootstrap.scaffold_support import TEMPLATE, rendered
from tests.bootstrap.test_worker import FakeGitHub
from tests.delivery.test_repositories import git
from tests.orchestration.conftest import REGISTRY, run_jobs

TARGET = {"owner": "Example", "name": "demo", "visibility": "private", "branch": "main"}
SEED = "# demo\n"
# Đúng những gì trang gửi: chỉ có danh sách mà profile đang chọn dùng tới.
SCALARS = {name: BODY["options"][name] for name in ("project_name", "package_name", "description")}
P1 = BODY | {"options": SCALARS}
P2 = BODY | {"profile": "P2", "options": SCALARS | {"integrations": ["mail"]}}


class PathGitHub(FakeGitHub):
    """API giả nhưng seed là commit thật trong remote bare, để clone thấy đúng nó."""

    def __init__(self, remote: Path):
        super().__init__()
        self.remote = remote

    def __call__(self, request):
        if request.method == "PUT" and "/contents/" in request.url.path:
            self.calls.append((request.method, request.url.path))
            data = json.loads(request.content)
            self.content = base64.b64decode(data["content"])
            self.commits = [{"sha": self.commit(request.url.path.rsplit("/", 1)[1])}]
            return httpx.Response(201, json={"commit": self.commits[0]})
        response = super().__call__(request)
        if request.method == "POST" and self.repo is not None:
            self.repo |= {"private": True, "archived": False, "permissions": {"pull": True, "push": True}}
        return response

    def commit(self, name: str) -> str:
        work = self.remote.parent / "seed"
        git(self.remote.parent, "init", "-q", "-b", "main", str(work))
        (work / name).write_bytes(self.content)
        git(work, "add", name)
        git(work, "-c", "user.name=t", "-c", "user.email=t@localhost", "commit", "-qm", "Initialize project")
        git(work, "push", "-q", str(self.remote), "main")
        return git(work, "rev-parse", "HEAD")

    def made(self, method: str, part: str) -> int:
        return sum(verb == method and part in path for verb, path in self.calls)


class Lane:
    def __init__(self, lab, app, engine, monkeypatch, database_url):
        self.lab, self.app, self.engine, self.monkeypatch = lab, app, engine, monkeypatch
        self.client, self.headers, self.root = lab.client, lab.signed_in, lab.root
        self.remote = self.root / "demo.git"
        git(self.root, "init", "-q", "--bare", "-b", "main", str(self.remote))
        self.github = PathGitHub(self.remote)
        transport = httpx.Client(transport=httpx.MockTransport(self.github))
        monkeypatch.setattr(worker, "GitHubClient", lambda token: GitHubClient(token, client=transport))
        monkeypatch.setattr(
            worker,
            "Transport",
            lambda token: Transport(token, allow_file=True, url_for=lambda _: str(self.remote)),
        )
        monkeypatch.setenv("YUCREW_DATABASE_URL", database_url)
        monkeypatch.setenv("YUCREW_DATA_DIR", str(self.root))

    def operator(self, *arguments, secret=None):
        """Lệnh quản trị đúng như chủ máy chủ gõ; token nhập ẩn."""
        if secret is not None:
            self.monkeypatch.setattr(cli.getpass, "getpass", lambda prompt: secret)
        assert cli.main(list(arguments)) == 0

    def cycle(self, **settings):
        chosen = self.lab.settings.model_copy(update={"bootstrap": "on"} | settings)
        return worker.RepositoryCycle(self.engine, data_dir=self.root, settings=chosen)

    def post(self, url, body, key=None, status=200):
        headers = self.headers | ({"Idempotency-Key": key} if key else {})
        response = self.client.post(url, json=body, headers=headers)
        assert response.status_code == status, response.text
        return response.json()

    def preview_and_compare(self):
        one, two = (self.post(URL + "/previews", body) for body in (P1, P2))
        diff = self.post(URL + "/previews/compare", {"left": P1, "right": P2})
        assert "src/adapters/mail/adapter.ts" in diff["added"] and diff["removed"] == []
        assert one["digest"] != two["digest"]
        return two

    def consent(self):
        body = P2 | {"target": TARGET}
        shown = self.post(URL + "/targets", body)
        return body | {
            "consentDigest": shown["consentDigest"],
            "allowedOperations": ["create_repository", "create_seed"],
        }

    def agree_and_create(self):
        identifier = self.post(URL + "/intents", self.consent(), "agree")["value"]["intentId"]
        self.operator("github-bootstrap-token-set", secret="github" + "_pat_" + "b" * 40)
        cycle = self.cycle()
        for _ in range(4):
            cycle()
        assert self.client.get(f"{URL}/intents/{identifier}").json()["status"] == "done"
        return identifier

    def project_and_connection(self, identifier):
        project = link(self.client, self.headers, identifier).json()["value"]["projectId"]
        self.operator(
            "profile-grant", "--project", project, "--ref", "default", "--read", "--push", "--open-pr"
        )
        self.operator(
            "github-token-set", "--project", project, "--ref", "default", secret="gh" + "s_" + "r" * 30
        )
        self.post(
            f"/api/v1/projects/{project}/bootstrap/repository",
            {"profileRef": "default"},
            "connect",
            status=201,
        )
        cycle = self.cycle()
        for _ in range(3):
            cycle()
        self.clone(project)
        for _ in range(3):
            cycle()
        view = self.client.get(f"{URL}/intents/{identifier}").json()
        assert (view["repository"], view["baseMatchesSeed"]) == ("ready", True), view
        return project

    def clone(self, project):
        """Worker đã kiểm quyền; lệnh clone là nút kế tiếp trên trang."""
        base = f"/api/v1/projects/{project}/repositories"
        binding = self.rows(t.repository_binding, t.repository_binding.c.project_id == project)[0]
        shown = self.client.get(f"{base}/{binding.id}")
        assert shown.json()["data"]["status"] == "registered", shown.text
        response = self.client.post(
            f"{base}/{binding.id}/clone",
            json={"revision": shown.json()["data"]["revision"]},
            headers=self.headers | {"Idempotency-Key": "clone", "If-Match": shown.json()["etag"]},
        )
        assert response.status_code == 202, response.text

    def rows(self, table, *where):
        with self.engine.connect() as conn:
            return conn.execute(select(table).where(*where)).all()


def check_sandbox(seen):
    """Chỉ thay sandbox: run_verify thật chọn lệnh, so nhánh gốc và ghi báo cáo."""

    def verify(**kw):
        def checks(docker, source, **kwargs):
            if "package.json" not in {entry.path for entry in source.paths()}:
                # Nhánh gốc chỉ có seed: sandbox thật cũng không chạy được vitest ở đó.
                return SuiteReceipt(verify=None, blocked="environment_missing")
            names = [
                test
                for entry in source.paths()
                for task in kw["plan"].tasks
                for test in task.tests
                if test.startswith(entry.path + "::")
            ]
            seen.append(("verify", source.sha))
            suite = VerifySuite(
                id="vitest",
                executed=len(names),
                passed=len(names),
                failed=0,
                skipped=0,
                test_ids=tuple(names),
            )
            report = Verify(
                scope=kwargs["scope"],
                snapshot_id=kwargs["snapshot_id"],
                head_sha=kwargs["head_sha"],
                commands=(VerifyCommand(cmd="vitest", exit_code=0, duration_s=0.0, output_tail="ran"),),
                suites=(suite,),
                passed=True,
            )
            return SuiteReceipt(verify=report, blocked=None)

        return run_verify(**kw, checks=checks)

    def scan(docker, clone, *, base_sha, head_sha, **options):
        seen.append(("security", head_sha))
        return SecurityReceipt(
            status="done", reason=None, scanners=(), findings=(), base_sha=base_sha, head_sha=head_sha
        )

    return verify, partial(run_security, scan=scan)


@pytest.fixture
def path(small_lab, app, engine, monkeypatch, database_url):
    return Lane(small_lab, app, engine, monkeypatch, database_url)


def test_form_to_draft_pull_request(path):
    enable(path.app)
    lab, engine = path.lab, path.engine
    shown = path.preview_and_compare()
    identifier = path.agree_and_create()
    seed = path.github.commits[0]["sha"]
    project = path.project_and_connection(identifier)

    binding = path.rows(t.repository_binding, t.repository_binding.c.project_id == project)[0]
    lab.project, lab.repository, lab.clone, lab.remote = (
        project,
        binding.id,
        Path(binding.clone_path),
        path.remote,
    )
    lab.base = lab.github.intent.base_sha = seed
    lab.github.repo_id = lab.github.intent.github_repo_id = binding.github_repo_id
    seen: list[tuple[str, str]] = []
    lab.adapter.system_stages.verify, lab.adapter.system_stages.security = check_sandbox(seen)

    opened = path.post(f"/api/v1/projects/{project}/bootstrap/scaffold", {}, "scaffold", status=201)["value"]
    lab.github.intent.branch = "aegisflow/" + opened["key"]
    mine = (t.request.c.project_id == project,)
    run_jobs(engine, lab.store, lab.adapter)
    request = path.rows(t.request, *mine)[0]
    assert request.status == "waiting_approval"
    assert not seen and not lab.pushes and not lab.prompts

    row = lab.resume(request)
    assert row.status == "pr_open", row.blocked_reason
    head = git(path.remote, "rev-parse", f"refs/heads/aegisflow/{row.key}")
    assert head == row.head_sha

    tree = rendered("P2", integrations=["mail"])
    assert tree.digest == shown["digest"]
    expected = {"README.md": SEED.encode()} | {file.path: file.content.encode() for file in tree.files}
    listed = git(path.remote, "ls-tree", "-r", "--name-only", head).splitlines()
    assert sorted(listed) == sorted(expected)
    for name in listed:
        assert git(path.remote, "show", f"{head}:{name}") == expected[name].decode().strip()
    assert git(path.remote, "rev-list", "main").splitlines() == [seed]
    assert git(path.remote, "merge-base", "main", head) == seed

    digest = path.rows(t.artifact, t.artifact.c.project_id == project, t.artifact.c.kind == "plan_md")
    with lab.store.open(digest[0].blob_sha256) as handle:
        plan = handle.read().decode()
    assert f"{TEMPLATE.id} {TEMPLATE.version}, profile P2" in plan and tree.digest in plan

    # Model chỉ được gọi để rà soát; kiểm tra và quét đều chạm đúng commit được đẩy.
    assert len(lab.prompts) == 1 and lab.prompts[0][0].head_sha == head
    assert ("security", head) in seen and ("verify", head) in seen
    assert "review" in {
        key
        for run in path.rows(t.stage_run, t.stage_run.c.request_id == row.id)
        if run.status == "succeeded"
        for key in adapter_outputs(REGISTRY.stages[run.stage_id], "scaffold")
    }

    # Mỗi hiệu ứng ra ngoài đúng một lần.
    assert path.github.made("POST", "/repos") == 1
    assert path.github.made("PUT", "/contents/") == 1
    mine = t.repository_operation.c.project_id == project
    assert sorted(op.action for op in path.rows(t.repository_operation, mine)) == ["check-access", "clone"]
    assert len(lab.pushes) == lab.github.creates == 1
    assert {op.status for op in path.rows(t.bootstrap_operation)} == {"confirmed"}
    assert len(path.rows(t.bootstrap_operation)) == 2


def test_switched_off_previews_but_sends_nothing(path):
    path.preview_and_compare()
    refused = path.client.post(
        URL + "/intents", json=path.consent(), headers=path.headers | {"Idempotency-Key": "agree"}
    )
    assert refused.status_code == 422 and refused.json()["reasons"] == ["bootstrap_off"]
    assert counts(path.engine) == (0, 0)
    path.operator("github-bootstrap-token-set", secret="github" + "_pat_" + "b" * 40)
    cycle = path.cycle(bootstrap="off")
    # Vòng đầu chỉ xếp hàng bản đồ mã của repository đang nối, không gọi GitHub.
    assert any(not cycle() for _ in range(3))
    assert path.github.calls == []


def test_switching_off_after_agreement_stops_before_github(path):
    enable(path.app)
    path.post(URL + "/intents", path.consent(), "agree")
    path.operator("github-bootstrap-token-set", secret="github" + "_pat_" + "b" * 40)
    off = path.cycle(bootstrap="off")
    for _ in range(3):
        off()
    assert path.github.calls == []
    assert counts(path.engine) == (1, 0)
