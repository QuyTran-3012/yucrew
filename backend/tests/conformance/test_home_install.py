"""Nghiệm thu lệnh thật trong bản cài riêng; không dùng dữ liệu của chủ máy."""

import json
import os
import pty
import secrets
import select
import shutil
import subprocess
import tempfile
import time
from pathlib import Path
from uuid import uuid4

from tests.conformance.test_home_compose import free_ports

ROOT = Path(__file__).resolve().parents[3]


class Install:
    def __init__(self, root, home):
        self.root = root
        self.home = home
        self.name = "p-" + uuid4().hex[:12]
        self.password = secrets.token_urlsafe(24)
        self.env = dict(
            os.environ,
            YUCREW_HOME=str(home),
            YUCREW_INSTALL=self.name,
            YUCREW_DB_NAME="aegisflow_test",
            BUILDX_CONFIG=str(ROOT / ".buildx"),
            DOCKER_CONFIG=str(ROOT / ".docker-cli"),
            GIT_CONFIG_NOSYSTEM="1",
            GIT_CONFIG_GLOBAL="/dev/null",
        )
        for key, port in zip(
            ("DB", "API", "WEB", "CONSOLE", "PREVIEW", "PREVIEW_HTTPS"), free_ports(6), strict=True
        ):
            self.env[f"YUCREW_{key}_PORT"] = str(port)
        self.address = "https://console.yucrew.localhost:" + self.env["YUCREW_CONSOLE_PORT"]

    def run(self, *args, answer=None, check=True):
        if answer is None and args[:1] != ("install",):
            result = subprocess.run(
                (str(self.root / "yucrew"), *args),
                env=self.env,
                input="",
                text=True,
                capture_output=True,
                timeout=1200,
            )
            assert not check or result.returncode == 0, result.stderr[-2000:]
            return result
        master, slave = pty.openpty()
        process = subprocess.Popen(
            (str(self.root / "yucrew"), *args),
            env=self.env,
            stdin=slave,
            stdout=slave,
            stderr=slave,
            start_new_session=True,
        )
        os.close(slave)
        transcript = b""
        sent = 0
        deadline = time.monotonic() + 1200
        try:
            while process.poll() is None:
                assert time.monotonic() < deadline, "home_command_timeout"
                if not select.select([master], [], [], 0.1)[0]:
                    continue
                try:
                    block = os.read(master, 65536)
                except OSError:
                    break
                transcript += block
                prompts = (b"New owner password:", b"Repeat password:") if answer is None else (b"Type ",)
                if sent < len(prompts) and prompts[sent] in transcript:
                    os.write(master, ((self.password if answer is None else answer) + "\n").encode())
                    sent += 1
            code = process.wait(timeout=10)
            leaked = self.password.encode() in transcript
            assert not leaked, "password_echoed"
            assert not check or code == 0, transcript[-2000:].decode(errors="replace")
            return subprocess.CompletedProcess(args, code, transcript.decode(errors="replace"), "")
        finally:
            if process.poll() is None:
                process.kill()
                process.wait()
            os.close(master)

    def query(self, sql):
        revision = (self.home / "revision").read_text().strip()
        result = subprocess.run(
            (
                "docker",
                "compose",
                "--env-file",
                str(self.home / "compose-vars"),
                "--project-name",
                self.name,
                "--file",
                str(self.home / "releases" / revision / "compose.home.yaml"),
                "exec",
                "-T",
                "db",
                "psql",
                "-U",
                "aegisflow",
                "-d",
                "aegisflow_test",
                "-Atc",
                sql,
            ),
            env=self.env,
            capture_output=True,
            text=True,
            check=True,
            timeout=30,
        )
        return result.stdout.strip()

    def project_name_count(self):
        return int(self.query("SELECT count(*) FROM project WHERE name='Home acceptance'"))

    def cleanup(self):
        for kind, command in (
            ("container", ("rm", "-f")),
            ("network", ("network", "rm")),
            ("volume", ("volume", "rm")),
            ("image", ("image", "rm", "-f")),
        ):
            options = ("--all",) if kind in {"container", "image"} else ()
            result = subprocess.run(
                ("docker", kind, "ls", *options, "-q", "--filter", f"label=aegisflow.install={self.name}"),
                capture_output=True,
                text=True,
                env=self.env,
                check=True,
            )
            for identifier in set(result.stdout.split()):
                subprocess.run(
                    ("docker", *command, identifier), env=self.env, check=True, capture_output=True
                )


def git(folder, *args):
    env = dict(os.environ, GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL="/dev/null")
    result = subprocess.run(
        ("git", "-C", str(folder), *args), env=env, check=True, capture_output=True, text=True
    )
    return result.stdout.strip()


def repository(path):
    path.mkdir()
    # Chỉ sao chép file được theo dõi và các file của brief, không mang cấu hình cá nhân.
    tracked = git(ROOT, "ls-files").splitlines()
    extras = ["yucrew", "deploy/images/home-admin.py"]
    for name in dict.fromkeys(tracked + extras):
        relative = Path(name)
        if any(
            part.startswith((".env", ".claude", ".codex", ".gemini", ".ssh", ".agy-profiles"))
            for part in relative.parts
        ):
            continue
        source = ROOT / relative
        if source.is_file():
            target = path / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, target)
            target.chmod(source.stat().st_mode & 0o777)
    git(path, "init", "-b", "home-test")
    git(path, "config", "user.name", "Home install test")
    git(path, "config", "user.email", "home-test@localhost")
    git(path, "add", ".")
    git(path, "commit", "-m", "home-install-base")


def test_home_compose_always_includes_idle_capable_preview():
    import yaml

    compose = yaml.safe_load((ROOT / "deploy/compose.home.yaml").read_text())
    preview = compose["services"]["preview"]
    assert "profiles" not in preview
    assert preview["restart"] == "unless-stopped"


BROWSER = r"""
const { chromium, expect } = require(process.env.PLAYWRIGHT_MODULE);
let secret = '-';
(async () => {
  let input = ''; for await (const chunk of process.stdin) input += chunk;
  const {address, password} = JSON.parse(input); secret = password;
  const browser = await chromium.launch({channel:'chrome',
    args:['--no-sandbox','--ignore-certificate-errors']});
  try {
    const page = await browser.newPage({ignoreHTTPSErrors:true});
    await page.goto(address + '/login');
    await page.getByLabel('Password', {exact:true}).fill(password);
    await page.getByRole('button', {name:'Sign in', exact:true}).click();
    await expect(page).toHaveURL(/\/overview/, {timeout:30000});
    const session = await (await page.request.get(address + '/api/v1/session')).json();
    const projects = await (await page.request.get(address + '/api/v1/projects')).json();
    const project = projects.find(p => p.name === 'Home acceptance');
    const headers = {'Origin':address, 'X-CSRF-Token':session.csrfToken,
      'Idempotency-Key':crypto.randomUUID()};
    const repositories = address + '/api/v1/projects/' + project.projectId + '/repositories';
    const registered = await page.request.post(repositories,
      {headers, data:{url:'https://github.com/example/home-acceptance', profileRef:'home'}});
    expect(registered.status()).toBe(201);
    let repository;
    const reaches = status => expect.poll(async () => {
      repository = (await (await page.request.get(repositories)).json()).items[0];
      return repository?.status;
    }, {timeout:90000}).toBe(status);
    // Kiểm quyền xong repo mới ở "registered"; phải bấm Clone thì mới dùng được.
    await reaches('registered');
    const detail = repositories + '/' + repository.repository_id;
    const current = await (await page.request.get(detail)).json();
    const cloned = await page.request.post(detail + '/clone', {
      headers: {...headers, 'Idempotency-Key':crypto.randomUUID(), 'If-Match':current.etag},
      data: {revision:current.data.revision}});
    expect(cloned.status(), 'clone').toBeLessThan(300);
    await reaches('ready');
    await page.goto(address + '/requests');
    await page.getByRole('combobox', {name:'Project', exact:true}).selectOption({label:'Home acceptance'});
    await page.getByRole('button', {name:'New request', exact:true}).click();
    const dialog = page.getByRole('dialog');
    await dialog.getByLabel('Title', {exact:true}).fill('Home simulated request');
    await dialog.getByRole('radio', {name:/Small change/}).check();
    await dialog.getByRole('button', {name:'Create request', exact:true}).click();
    await page.getByRole('link', {name:'View pending approval'}).click({timeout:90000});
    await page.getByRole('button', {name:/Approve plan v/}).click();
    await expect(page.getByText('Decision recorded', {exact:true})).toBeVisible();
  } finally { await browser.close(); }
})().catch(e => {
  const why = String(e.message).split('\n').slice(0, 6).join(' | ');
  console.error('home_browser_failed', why.replaceAll(secret, '***')); process.exitCode=1;});
"""


def test_home_install_lifecycle_and_migration_rollback():
    temporary = Path(tempfile.mkdtemp(prefix="p-home-", dir="/tmp"))
    home = temporary / "home"
    clone = temporary / "clone"
    install = Install(clone, home)
    try:
        repository(clone)
        upstream = temporary / "upstream"
        git(temporary, "clone", "--bare", str(clone), str(upstream))
        git(clone, "remote", "add", "origin", str(upstream))
        git(clone, "fetch", "origin")
        git(clone, "branch", "--set-upstream-to=origin/home-test")
        install.run("install", "--execution", "simulated")
        install.run("install", "--execution", "simulated")
        for command in ("start", "status", "logs", "doctor"):
            install.run(command)
        install.run("stop")
        install.run("start")
        # Library đi kèm có hiệu lực ngay, và API với worker tính ra cùng một phiên bản.
        assert install.query("SELECT state FROM library_release") == "approved"
        assert (
            install.query("SELECT bool_and(content ? 'library_policy'), count(*) FROM agent_snapshot")
            == "t|1"
        )
        project = install.run("admin", "project-create", "--name", "Home acceptance").stdout.strip()
        install.run(
            "admin", "profile-grant", "--project", project, "--ref", "home", "--read", "--push", "--open-pr"
        )
        browser = subprocess.run(
            ("node", "-e", BROWSER),
            input=json.dumps(dict(address=install.address, password=install.password)),
            env=install.env | {"PLAYWRIGHT_MODULE": str(ROOT / "web/node_modules/@playwright/test")},
            capture_output=True,
            text=True,
            timeout=180,
        )
        assert browser.returncode == 0, browser.stderr[-2000:]
        bundle = Path(install.run("backup").stdout.strip()).name
        assert "verified" in install.run("backups").stdout
        assert install.run("restore", bundle, check=False).returncode != 0
        install.run("restore", bundle, answer=install.name)
        install.run("admin", "service-resume", "--github-checked")
        before = (home / "revision").read_text()
        candidate = temporary / "candidate"
        git(temporary, "clone", str(upstream), str(candidate))
        git(candidate, "config", "user.name", "Home install test")
        git(candidate, "config", "user.email", "home-test@localhost")
        git(candidate, "commit", "--allow-empty", "-m", "home-install-next")
        git(candidate, "push", "origin", "home-test")
        install.run("update")
        assert (home / "revision").read_text() != before
        good = (home / "revision").read_text()
        assert install.project_name_count() == 1
        compose = candidate / "deploy/compose.home.yaml"
        value = compose.read_text().replace(
            "c.commit(); c.close(); e.dispose()",
            "c.exec_driver_sql('UPDATE project SET name=chr(88)'); c.commit(); "
            "c.close(); e.dispose(); raise RuntimeError('test_migration_failure')",
        )
        assert value != compose.read_text()
        compose.write_text(value)
        git(candidate, "add", "deploy/compose.home.yaml")
        git(candidate, "commit", "-m", "home-install-broken-migration")
        git(candidate, "push", "origin", "home-test")
        assert install.run("update", check=False).returncode != 0
        install.run("start")
        assert (home / "revision").read_text() == good
        assert install.project_name_count() == 1
        assert not (home / "update-state").exists()
        install.run("status")
        install.run("uninstall")
        assert (home / "data").is_dir()
    finally:
        install.cleanup()
        shutil.rmtree(temporary)
