"""Thí nghiệm Codex offline; stdout chỉ chứa metadata, không chứa token."""

import argparse
import concurrent.futures
import datetime
import json
import os
import shutil
import tempfile
import threading
from pathlib import Path
from types import SimpleNamespace
from typing import cast

from claude_login_probe import HARDENING, Experiment, ProbeError, Watch, command, emit, snapshot, wait_for
from codex_login_provider import jwt

from aegisflow.runtime.codex_driver import CodexDriver, find_codex_binary
from aegisflow.runtime.controller import CliSession


class CodexExperiment(Experiment):
    def start(self):
        self.docker("image", "inspect", self.image)
        # rustls không nhận một chứng chỉ vừa là CA vừa là máy chủ: cần CA riêng ký chứng chỉ máy chủ.
        request = "req -x509 -newkey rsa:2048 -nodes -days 1".split()
        ca = (
            "-keyout",
            str(self.root / "ca.key"),
            "-out",
            str(self.root / "ca.pem"),
            "-subj",
            "/CN=probe-ca",
        )
        command("openssl", *request, *ca)
        command(
            "openssl",
            *request,
            *("-CA", str(self.root / "ca.pem"), "-CAkey", str(self.root / "ca.key")),
            *("-keyout", str(self.root / "key.pem"), "-out", str(self.root / "cert.pem")),
            *("-subj", "/CN=login-probe", "-addext", "basicConstraints=critical,CA:FALSE"),
            *("-addext", "subjectAltName=DNS:chatgpt.com,DNS:auth.openai.com"),
        )
        (self.root / "seed.json").write_text(json.dumps(dict(access=self.access, refresh=self.refresh)))
        self.docker(
            "network",
            "create",
            "--internal",
            "-o",
            "com.docker.network.bridge.gateway_mode_ipv4=isolated",
            *self.labels(),
            self.network,
        )
        self.network_created = True
        assert json.loads(self.docker("network", "inspect", self.network).stdout)[0]["Internal"]
        folder = Path(__file__).parent.resolve()
        self.provider = (
            self.docker(
                "create",
                "--pull",
                "never",
                *self.labels(),
                "--network",
                self.network,
                *HARDENING,
                "--user",
                f"{os.getuid()}:{os.getgid()}",
                "--memory",
                "256m",
                "--pids-limit",
                "64",
                "--entrypoint",
                "python",
                "--mount",
                f"type=bind,src={folder},dst=/probe,readonly",
                "--mount",
                f"type=bind,src={self.root},dst=/out",
                self.image,
                "-I",
                "-c",
                "import sys,runpy; sys.path.insert(0, '/probe'); "
                "runpy.run_path('/probe/codex_login_provider.py', run_name='__main__')",
            )
            .stdout.decode()
            .strip()
        )
        self.containers.append(self.provider)
        self.docker("start", self.provider)
        wait_for(lambda: (self.root / "ready").exists(), 10)
        self.ip = json.loads(self.docker("inspect", self.provider).stdout)[0]["NetworkSettings"]["Networks"][
            self.network
        ]["IPAddress"]

    def reset(self, hold=0, phase="after", reject=0, old=False):
        self.access = jwt(-60 if old else 3600)
        self.refresh = "fake-" + os.urandom(16).hex()
        settings = json.dumps(
            dict(access=self.access, refresh=self.refresh, hold=hold, phase=phase, reject=reject)
        )
        script = 'import urllib.request,sys; urllib.request.urlopen(urllib.request.Request("http://127.0.0.1:8080/reset",data=sys.stdin.buffer.read(),headers={"Content-Type":"application/json"})).read()'
        self.docker("exec", "-i", self.provider, "python", "-c", script, data=settings.encode())
        (self.root / "events.jsonl").write_text("")

    def credentials(self, directory, old=True):  # pyright: ignore[reportIncompatibleMethodOverride]
        directory.mkdir(exist_ok=True)
        refresh = datetime.datetime.now(datetime.UTC) - datetime.timedelta(days=9 if old else 0)
        data = {
            "auth_mode": "chatgpt",
            "OPENAI_API_KEY": None,
            "tokens": {
                "id_token": jwt(),
                "access_token": self.access,
                "refresh_token": self.refresh,
                "account_id": "acct-fake",
            },
            "last_refresh": refresh.isoformat().replace("+00:00", "Z"),
        }
        path = directory / "auth.json"
        path.write_text(json.dumps(data))
        path.chmod(0o600)

    def launch(self, config, *, file_only=False, linked=False, argv=None):  # pyright: ignore[reportIncompatibleMethodOverride]
        self.serial += 1
        home = self.root / f"home-{self.serial}"
        home.mkdir()
        (home / "codex").mkdir()
        args = [
            "create",
            "--pull",
            "never",
            *self.labels(),
            "--network",
            self.network,
            "--dns",
            self.ip,
            "--add-host",
            "auth.openai.com:" + self.ip,
            "--add-host",
            "chatgpt.com:" + self.ip,
            *HARDENING,
            "--tmpfs",
            "/tmp:rw,nosuid,nodev,mode=1777",
            "--user",
            f"{os.getuid()}:{os.getgid()}",
            *(
                "--cpus 1 --memory 2g --memory-swap 2g --pids-limit 128 "
                "--workdir /home/agent --entrypoint /bin/sh"
            ).split(),
        ]
        mounts = [
            (home, "/home/agent", False),
            (self.binary, "/opt/cli/cli", True),
            (self.root / "ca.pem", "/ca.pem", True),
        ]
        mounts.append(
            (config / "auth.json", "/home/agent/codex/auth.json", False)
            if file_only
            else (config, "/login" if linked else "/home/agent/codex", False)
        )
        if linked:
            (home / "codex/auth.json").symlink_to("/login/auth.json")
        for source, target, readonly in mounts:
            args += ["--mount", f"type=bind,src={source},dst={target}" + (",readonly" if readonly else "")]
        for key, value in dict(
            HOME="/home/agent",
            CODEX_HOME="/home/agent/codex",
            SSL_CERT_FILE="/ca.pem",
            PATH="/usr/local/bin:/usr/bin:/bin",
            TZ="UTC",
            CODEX_REFRESH_TOKEN_URL_OVERRIDE="https://auth.openai.com/oauth/token",
        ).items():
            args += ["-e", key + "=" + value]
        argv = argv or self.product_argv()
        shell = (
            "while [ ! -f /home/agent/go ]; do sleep 0.05; done; "
            'printf probe | /opt/cli/cli "$@" > /home/agent/output 2> /home/agent/error; '
            "echo $? > /home/agent/exit; while :; do sleep 1; done"
        )
        identifier = self.docker(*args, self.image, "-c", shell, "probe", *argv).stdout.decode().strip()
        self.containers.append(identifier)
        self.docker("start", identifier)
        return identifier, home

    def product_argv(self):
        """Đúng argv của một lượt sản phẩm, bỏ broker; model đi qua nhà cung cấp giả."""
        session = SimpleNamespace(
            model="gpt-5.1-codex-mini",
            tools=(),
            credential="chatgpt",
            relay_url="https://chatgpt.com",
            proxy_url="",
            prompt="",
            timeout_s=1,
            attempt_id="probe",
            generation=1,
            policy_epoch=1,
            run_path=Path("/probe/run"),
        )
        argv = CodexDriver().session_config(cast(CliSession, session))["argv"][1:]
        kept = []
        for flag, value in zip(argv, (*argv[1:], ""), strict=True):
            if flag.startswith("mcp_servers.") or (flag == "-c" and value.startswith("mcp_servers.")):
                continue
            kept.append(flag)
        return tuple(kept)

    def group(self, config, n=1, **kwargs):  # pyright: ignore[reportIncompatibleMethodOverride]
        runs = [self.launch(config, **kwargs) for _ in range(n)]
        for _, home in runs:
            (home / "go").touch()
        return runs

    def case(  # pyright: ignore[reportIncompatibleMethodOverride]
        self,
        name,
        repeat,
        n=1,
        hold=0,
        old=True,
        reject=0,
        kill=None,
        file_only=False,
        linked=False,
        argv=None,
    ):
        self.reset(hold=120 if kill else hold, phase=kill or "after", reject=reject, old=old)
        config = self.root / "config"
        self.credentials(config, old)
        before = snapshot(config)
        watch = Watch(config)
        runs = self.group(config, n=n, file_only=file_only, linked=linked, argv=argv)
        if argv is None:
            wait_for(
                lambda: (
                    any(event["kind"] == "tls_error" for event in self.events())
                    or all((home / "exit").exists() for _, home in runs)
                    or any(event["kind"] == "model" for event in self.events())
                ),
                seconds=hold + 100,
            )
            if any(event["kind"] == "tls_error" for event in self.events()):
                watch.finish()
                raise ProbeError("cli_rejected_ca_stop")
        if kill:
            wait_for(lambda: (self.root / ("entered" if kill == "before" else "consumed")).exists(), 40)
            self.docker("kill", runs[0][0])
            self.remove([runs[0][0]])
            if kill == "before":
                (self.root / "abort").touch()
            (self.root / "release").touch()
            if kill == "before":
                wait_for(lambda: (self.root / "aborted").exists())
            outcomes = ["killed"]
        else:
            outcomes = self.finish(runs, seconds=hold + 100)
        changes = watch.finish()
        errors = []
        for _, home in runs:
            content = (home / "error").read_text(errors="replace").lower()
            errors.append(
                [
                    key
                    for key in (
                        "certificate",
                        "refresh",
                        "already used",
                        "sign in again",
                        "log out",
                        "401",
                        "timed out",
                        "stream",
                        "database",
                        "lock",
                    )
                    if key in content
                ]
            )
        after = snapshot(config)
        events = self.events()
        health = None
        if argv is None:
            health = self.finish(self.group(config, file_only=file_only, linked=linked), seconds=100)
        emit(
            case=name,
            errors=errors,
            repeat=repeat,
            outcomes=outcomes,
            health=health,
            linked=[(home / "codex/auth.json").is_symlink() for _, home in runs],
            before=before,
            after=after,
            changes=changes,
            events=events,
            health_events=self.events()[len(events) :],
            private_files=[snapshot(home / "codex") for _, home in runs],
        )


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--case", default="all")
    parser.add_argument("--repeat", type=int, default=5)
    parser.add_argument("--jobs", type=int, default=4, choices=range(1, 5))
    parser.add_argument(
        "--image",
        default="aegisflow-controller:d9e469bd368cfae43120904cd27a3af7b85571dcccb6e37e61f8103d1641e57f",
    )
    parser.add_argument("--binary", default=shutil.which("codex"))
    args = parser.parse_args()
    assert args.repeat >= 5
    binary = find_codex_binary(Path(args.binary))
    emit(
        cli_version=command(str(binary), "--version").stdout.decode().strip(),
        docker_version=command("docker", "version", "--format", "{{.Client.Version}}/{{.Server.Version}}")
        .stdout.decode()
        .strip(),
    )
    matrix = [
        ("old", {}),
        ("old-two", dict(n=2)),
        ("401-two", dict(n=2, old=False, reject=2)),
        ("fresh-two", dict(n=2, old=False)),
        ("file-two", dict(n=2, old=False, file_only=True)),
        ("file-old-two", dict(n=2, file_only=True)),
        ("link-old", dict(linked=True)),
        ("link-fresh-two", dict(n=2, old=False, linked=True)),
        ("link-401-two", dict(n=2, old=False, reject=2, linked=True)),
        ("kill-before", dict(kill="before")),
        ("kill-after", dict(kill="after")),
        ("status", dict(argv=("login", "status"))),
        ("help", dict(argv=("--help",))),
        ("login-help", dict(argv=("login", "--help"))),
        ("single-70", dict(hold=70)),
    ]
    matrix += [(f"hold-{delay}", dict(n=2, hold=delay)) for delay in (5, 20, 70)]
    capacity = threading.Semaphore(4)
    admission = threading.Lock()
    abort = threading.Event()

    def run(item):
        name, options, repeat = item
        width = options.get("n", 1)
        with admission:
            for _ in range(width):
                capacity.acquire()
        try:
            if abort.is_set():
                return
            with tempfile.TemporaryDirectory(prefix="aegisflow-codex-probe-") as directory:
                worker = CodexExperiment(Path(directory), binary, args.image)
                try:
                    worker.start()
                    worker.case(name, repeat, **options)
                except BaseException:
                    abort.set()
                    raise
                finally:
                    worker.close()
        finally:
            for _ in range(width):
                capacity.release()

    selected = [
        (name, options, repeat)
        for name, options in matrix
        if args.case == "all" or name in args.case.split(",")
        for repeat in range(1, args.repeat + 1)
    ]
    with concurrent.futures.ThreadPoolExecutor(max_workers=args.jobs) as executor:
        for future in concurrent.futures.as_completed([executor.submit(run, item) for item in selected]):
            future.result()


if __name__ == "__main__":
    main()
