"""Thí nghiệm L1A độc lập, không thu thập bởi pytest; kết quả chỉ có metadata.

Chạy từ gốc: uv run --offline --project backend python backend/tests/runtime/claude_login_probe.py
Không tải image; mọi đối tượng Docker được gắn nhãn và dọn trong finally.

Kết quả 2026-12-29: CLI 2.1.332, Docker 29.10.2, Linux 7.0.0-56-generic,
revision nền 3786483; 150 lượt, 26 cấu hình, mỗi cấu hình ít nhất năm lượt.
Gia hạn thường: một request; mount thư mục dùng rename, mode 0600, UID/GID 1000.
Mount riêng file vẫn chạy nhưng ghi tại chỗ. Giữ phản hồi 5/20 giây vẫn chạy;
70 giây gây hai request, một invalid_grant, mất login, kể cả chỉ một container.
Chung PID namespace không sửa được lỗi 70 giây. Kill trước khi lưu để lại owner
khóa; năm lượt thử lại vẫn thất bại trong 44–46 giây. Kill sau khi lưu: thư mục
bền sống sót 5/5, copy-back mất login 5/5. Config riêng qua biến secure storage
hoạt động nhưng biến không xuất hiện trong --help. Không cần host thứ ba trong
argv đã thử; MCP rỗng, traffic phụ tắt. Không chứng minh provider thật hoặc tự
hồi sau cửa sổ thử lại. auth status tối thiểu: claudeAiOauth/accessToken, scopes.
Chọn độc quyền mỗi account, ghi login trực tiếp vào thư mục bền, config riêng;
không copy-back, dừng khi refresh không rõ kết quả. JSONL stdout chứa bằng chứng.
"""

import argparse
import concurrent.futures
import ctypes
import json
import os
import secrets
import shutil
import struct
import subprocess
import tempfile
import threading
import time
from pathlib import Path

from claude_login_provider import invented

OUTPUT_LOCK = threading.Lock()
HARDENING = tuple("--read-only --cap-drop ALL --security-opt no-new-privileges".split())


class ProbeError(Exception):
    pass


def command(*args, check=True, data=None, timeout=30):
    result = subprocess.run(args, input=data, capture_output=True, timeout=timeout)
    if check and result.returncode:
        raise ProbeError("command_failed:" + args[0] + ":" + str(result.returncode))
    return result


def wait_for(predicate, seconds=30):
    deadline = time.monotonic() + seconds
    while not predicate():
        if time.monotonic() >= deadline:
            raise ProbeError("condition_timeout")
        time.sleep(0.05)


def emit(**metadata):
    with OUTPUT_LOCK:
        print(json.dumps(metadata, ensure_ascii=False), flush=True)


def diagnostics(runs):
    codes = (
        "invalid_grant",
        "refresh",
        "lock",
        "login",
        "authentication",
        "oauth",
        "401",
        "403",
        "ebusy",
        "rename",
        "expired",
        "timeout",
        "not logged in",
    )
    result = []
    for _, home in runs:
        text = "".join(
            (home / name).read_text(errors="replace")
            for name in ("output", "error")
            if (home / name).exists()
        ).lower()
        result.append(tuple(code for code in codes if code in text))
    return result


def snapshot(root):
    return {
        str(path.relative_to(root)): dict(
            mode=oct(path.stat().st_mode & 0o777),
            uid=path.stat().st_uid,
            gid=path.stat().st_gid,
            inode=path.stat().st_ino,
            size=path.stat().st_size,
        )
        for path in root.rglob("*")
        if path.is_file() and not path.is_symlink()
    }


class Watch:
    def __init__(self, root):
        self.root = root
        self.lib = ctypes.CDLL(None, use_errno=True)
        self.fd = self.lib.inotify_init1(os.O_NONBLOCK)
        if self.fd < 0:
            raise ProbeError("inotify_failed")
        self.paths: dict[int, Path] = {}
        self.found = []
        self.failed = False
        self.stop = threading.Event()
        self.add(root)
        self.thread = threading.Thread(target=self.monitor, daemon=True)
        self.thread.start()

    def add(self, path):
        if path.is_symlink() or not path.is_dir():
            return
        wd = self.lib.inotify_add_watch(self.fd, os.fsencode(path), 0xFFF)
        if wd >= 0:
            self.paths[wd] = path
            try:
                children = tuple(path.iterdir())
            except FileNotFoundError:
                return
            for child in children:
                if child.is_file() and not child.is_symlink():
                    self.found.append(dict(path=str(child.relative_to(self.root)), mask=0, cookie=0))
                elif child.is_dir() and not child.is_symlink():
                    self.add(child)

    def drain(self):
        try:
            while True:
                data = os.read(self.fd, 65536)
                pos = 0
                while pos < len(data):
                    wd, mask, cookie, length = struct.unpack_from("iIII", data, pos)
                    if mask & 0x4000:
                        self.failed = True
                    name = data[pos + 16 : pos + 16 + length].split(b"\0")[0].decode(errors="replace")
                    parent = self.paths.get(wd)
                    if parent is None:
                        parent = self.root
                    path = parent / name
                    if mask & (2 | 4 | 8 | 64 | 128 | 256 | 512):
                        self.found.append(
                            dict(
                                time=time.monotonic(),
                                path=str(path.relative_to(self.root)),
                                mask=mask,
                                cookie=cookie,
                            )
                        )
                    if mask & 0x40000000 and mask & (256 | 128):
                        self.add(path)
                    pos += 16 + length
        except BlockingIOError:
            pass

    def monitor(self):
        try:
            while not self.stop.wait(0.005):
                self.drain()
        except OSError:
            self.failed = True

    def finish(self):
        self.stop.set()
        self.thread.join()
        self.drain()
        os.close(self.fd)
        if self.failed:
            raise ProbeError("inotify_evidence_incomplete")
        return self.found


class Experiment:
    def __init__(self, root, binary, image):
        self.root, self.binary, self.image = root, binary, image
        self.install = "login-probe-" + secrets.token_hex(6)
        self.network = self.install
        self.containers = []
        self.network_created = False
        self.provider = None
        self.ip = None
        self.serial = 0
        self.access, self.refresh = invented("oat01"), invented("ort01")

    def docker(self, *args, **kwargs):
        return command("docker", *args, **kwargs)

    def labels(self):
        return ("--label", "aegisflow.install=" + self.install)

    def start(self):
        self.docker("image", "inspect", self.image)
        command(
            "openssl",
            *"req -x509 -newkey rsa:2048 -nodes -days 1".split(),
            "-keyout",
            str(self.root / "key.pem"),
            "-out",
            str(self.root / "cert.pem"),
            "-subj",
            "/CN=login-probe",
            "-addext",
            "subjectAltName=DNS:api.anthropic.com,DNS:platform.claude.com",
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
        network_info = json.loads(self.docker("network", "inspect", self.network).stdout)[0]
        if not network_info["Internal"]:
            raise ProbeError("network_not_internal")
        provider = Path(__file__).with_name("claude_login_provider.py").resolve()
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
                f"type=bind,src={provider},dst=/provider.py,readonly",
                "--mount",
                f"type=bind,src={self.root},dst=/out",
                self.image,
                "-I",
                "/provider.py",
            )
            .stdout.decode()
            .strip()
        )
        self.containers.append(self.provider)
        self.docker("start", self.provider)
        try:
            wait_for(lambda: (self.root / "ready").exists(), 10)
        except ProbeError:
            logs = self.docker("logs", self.provider).stderr.decode(errors="replace")
            emit(
                provider_failure=tuple(
                    code
                    for code in (
                        "PermissionError",
                        "FileNotFoundError",
                        "OSError",
                        "Address already in use",
                        "Permission denied",
                        "ModuleNotFoundError",
                        "SyntaxError",
                    )
                    if code in logs
                )
            )
            raise
        info = json.loads(self.docker("inspect", self.provider).stdout)[0]
        self.ip = info["NetworkSettings"]["Networks"][self.network]["IPAddress"]

    def reset(self, hold=0, phase="after"):
        self.access, self.refresh = invented("oat01"), invented("ort01")
        settings = json.dumps(dict(access=self.access, refresh=self.refresh, hold=hold, phase=phase))
        script = (
            "import urllib.request,sys; "
            'urllib.request.urlopen(urllib.request.Request("http://127.0.0.1:8080/reset",'
            'data=sys.stdin.buffer.read(),headers={"Content-Type":"application/json"})).read()'
        )
        self.docker("exec", "-i", self.provider, "python", "-c", script, data=settings.encode())
        (self.root / "events.jsonl").write_text("")

    def credentials(self, directory, fields=None):
        directory.mkdir(exist_ok=True)
        oauth = dict(
            accessToken=self.access,
            refreshToken=self.refresh,
            expiresAt=1,
            scopes=["user:inference", "user:profile"],
            subscriptionType="max",
            rateLimitTier="default_claude_max_5x",
        )
        if fields is not None:
            oauth = {key: value for key, value in oauth.items() if key in fields}
        path = directory / ".credentials.json"
        path.write_text(json.dumps({"claudeAiOauth": oauth}))
        path.chmod(0o600)

    def launch(self, config, *, pid=None, file_only=False, secure=False, argv=None):
        self.serial += 1
        home = self.root / f"home-{self.serial}"
        home.mkdir()
        assert self.ip is not None
        (home / "config").mkdir()
        (home / "mcp.json").write_text('{"mcpServers":{}}')
        args = ["create", "--pull", "never", *self.labels(), "--network", self.network]
        args += ["--dns", self.ip, "--add-host", "api.anthropic.com:" + self.ip]
        args += ["--add-host", "platform.claude.com:" + self.ip, *HARDENING]
        args += ["--tmpfs", "/tmp:rw,nosuid,nodev,mode=1777", "--user", f"{os.getuid()}:{os.getgid()}"]
        args += "--cpus 1 --memory 2g --memory-swap 2g --pids-limit 128".split()
        args += "--workdir /home/agent --entrypoint /bin/sh".split()
        if pid:
            args += ["--pid", "container:" + pid]
        mounts = [
            (home, "/home/agent", False),
            (self.binary, "/opt/cli/cli", True),
            (self.root / "cert.pem", "/ca.pem", True),
        ]
        destination = "/home/agent/config"
        if file_only:
            mounts.append((config / ".credentials.json", destination + "/.credentials.json", False))
        else:
            mounts.append((config, destination, False))
        if secure:
            mounts[-1] = (config, "/login", False)
        for source, target, readonly in mounts:
            args += ["--mount", f"type=bind,src={source},dst={target}" + (",readonly" if readonly else "")]
        env = dict(
            HOME="/home/agent",
            CLAUDE_CONFIG_DIR="/home/agent/config",
            NODE_EXTRA_CA_CERTS="/ca.pem",
            CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC="1",
            DISABLE_AUTOUPDATER="1",
            DISABLE_TELEMETRY="1",
            DISABLE_ERROR_REPORTING="1",
            ENABLE_TOOL_SEARCH="false",
            CLAUDE_CODE_MAX_RETRIES="3",
            PATH="/usr/local/bin:/usr/bin:/bin",
        )
        if secure:
            env["CLAUDE_SECURESTORAGE_CONFIG_DIR"] = "/login"
        for key, value in env.items():
            args += ["-e", key + "=" + value]
        argv = argv or (
            "-p",
            "--output-format",
            "stream-json",
            "--verbose",
            "--tools",
            "",
            "--strict-mcp-config",
            "--mcp-config",
            "/home/agent/mcp.json",
            "--allowedTools",
            "mcp__broker__*",
            "--setting-sources",
            "",
            "--model",
            "claude-sonnet-4-6",
        )
        shell = (
            "while [ ! -f /home/agent/go ]; do sleep 0.05; done; "
            'printf probe | /opt/cli/cli "$@" > /home/agent/output 2> /home/agent/error; '
            "echo $? > /home/agent/exit; while :; do sleep 1; done"
        )
        identifier = self.docker(*args, self.image, "-c", shell, "probe", *argv).stdout.decode().strip()
        self.containers.append(identifier)
        self.docker("start", identifier)
        return identifier, home

    def remove(self, identifiers):
        for identifier in identifiers:
            self.docker("rm", "-f", identifier)
            self.containers.remove(identifier)

    def group(self, config, n=1, shared_pid=False, **kwargs):
        runs = []
        for _ in range(n):
            runs.append(self.launch(config, pid=runs[0][0] if runs and shared_pid else None, **kwargs))
        for _, home in runs:
            (home / "go").touch()
        return runs

    def finish(self, runs, seconds=40):
        wait_for(lambda: all((home / "exit").exists() for _, home in runs), seconds)
        outcomes = []
        for _, home in runs:
            error = (home / "error").read_text(errors="replace")
            output = (home / "output").read_text(errors="replace")
            if any(
                code in error + output
                for code in (
                    "UNABLE_TO_VERIFY_LEAF_SIGNATURE",
                    "SELF_SIGNED_CERT",
                    "CERT_HAS_EXPIRED",
                    "UNABLE_TO_GET_ISSUER_CERT",
                    "ERR_TLS_CERT_ALTNAME_INVALID",
                )
            ):
                raise ProbeError("cli_rejected_ca_stop")
            outcomes.append(int((home / "exit").read_text()))
        self.remove([identifier for identifier, _ in runs])
        return outcomes

    def events(self):
        path = self.root / "events.jsonl"
        return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []

    def close(self):
        selector = "label=aegisflow.install=" + self.install
        containers = self.docker("ps", "-aq", "--filter", selector).stdout.decode().split()
        for identifier in containers:
            self.docker("rm", "-f", identifier)
        networks = self.docker("network", "ls", "-q", "--filter", selector).stdout.decode().split()
        for identifier in networks:
            self.docker("network", "rm", identifier)
        self.containers.clear()
        self.network_created = False

    def case(
        self,
        name,
        repeat,
        n=1,
        hold=0,
        shared_pid=False,
        kill=None,
        file_only=False,
        exclusive=False,
        secure=False,
        unlock=False,
    ):
        self.reset(hold=hold or (120 if kill else 0), phase=kill or "after")
        started = time.monotonic()
        config = self.root / f"config-{self.serial + 1}"
        self.credentials(config)
        actual = config
        if exclusive:
            actual = self.root / f"copy-{self.serial + 1}"
            shutil.copytree(config, actual)
        before = snapshot(actual)
        watch = Watch(actual)
        runs = self.group(actual, n, shared_pid, file_only=file_only, secure=secure)
        if kill:
            marker = {"before": "entered", "after": "consumed", "model": "model"}[kill]
            wait_for(lambda: (self.root / marker).exists())
            self.docker("kill", runs[0][0])
            self.remove((runs[0][0],))
            if kill == "before":
                (self.root / "abort").touch()
            (self.root / "release").touch()
            if kill == "before":
                wait_for(lambda: (self.root / "aborted").exists())
            outcomes = ["killed"]
        else:
            outcomes = self.finish(runs, seconds=hold + 45)
            if exclusive:
                shutil.copyfile(actual / ".credentials.json", config / ".credentials.json")
        wait_for(
            lambda: (
                sum(e["kind"] == "refresh_enter" for e in self.events())
                == sum(e["kind"] in ("refresh_reply", "refresh_abort") for e in self.events())
            ),
            seconds=max(hold, 5) + 10,
        )
        changes = watch.finish()
        after = snapshot(actual)
        locks = [path for path in actual.rglob("*") if "lock" in path.name]
        if unlock:
            # Không còn CLI nào sống: khóa bỏ lại không bảo vệ ai.
            for path in locks:
                shutil.rmtree(path) if path.is_dir() else path.unlink(missing_ok=True)
        events = self.events()
        health_runs = self.group(config, secure=secure)
        health = self.finish(health_runs)
        recovery = []
        if kill in ("before", "after"):
            for _ in range(4):
                if health == [0] or any(
                    e["kind"] == "refresh_consume" and e["outcome"] == "invalid_grant"
                    for e in self.events()[len(events) :]
                ):
                    break
                retry_runs = self.group(config, secure=secure)
                retry_health = self.finish(retry_runs)
                recovery.append(
                    dict(
                        elapsed_s=round(time.monotonic() - started, 3),
                        outcomes=retry_health,
                        diagnostics=diagnostics(retry_runs),
                    )
                )
                if retry_health == [0]:
                    break
        final_events = self.events()
        corrupt_files = 0
        for path in actual.rglob("*"):
            if path.is_file() and path.suffix in (".json", ".jsonl"):
                try:
                    if path.suffix == ".json":
                        json.loads(path.read_text())
                    else:
                        for line in path.read_text().splitlines():
                            json.loads(line)
                except ValueError:
                    corrupt_files += 1
        emit(
            case=name,
            repeat=repeat,
            containers=n,
            hold=hold,
            shared_pid=shared_pid,
            duration_s=round(time.monotonic() - started, 3),
            corrupt_files=corrupt_files,
            outcomes=outcomes,
            locks=sorted(str(path.relative_to(actual)) for path in locks),
            diagnostics=diagnostics(runs),
            health=health,
            recovery=recovery,
            health_diagnostics=diagnostics(health_runs),
            health_events=final_events[len(events) :],
            renewals=sum(e["kind"] == "refresh_enter" for e in events),
            invalid_grant=sum(
                e["kind"] == "refresh_consume" and e["outcome"] == "invalid_grant" for e in events
            ),
            health_invalid_grant=sum(
                e["kind"] == "refresh_consume" and e["outcome"] == "invalid_grant"
                for e in final_events[len(events) :]
            ),
            before=before,
            after=after,
            final_credentials=snapshot(config).get(".credentials.json"),
            changes=changes,
            events=events,
            private_files=[snapshot(home / "config") for _, home in runs],
        )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--image",
        default="aegisflow-controller:d9e469bd368cfae43120904cd27a3af7b85571dcccb6e37e61f8103d1641e57f",
    )
    parser.add_argument("--binary", default=shutil.which("claude"))
    parser.add_argument("--case", default="all")
    parser.add_argument("--repeat", type=int, default=5)
    parser.add_argument("--jobs", type=int, choices=range(1, 5), default=4)
    parser.add_argument("--self-test", action="store_true")
    args = parser.parse_args()
    if args.repeat < 5:
        parser.error("Cần ít nhất năm lượt")
    if args.binary is None:
        raise ProbeError("missing_cli")
    with tempfile.TemporaryDirectory(prefix="aegisflow-login-probe-") as temporary:
        root = Path(temporary)
        binary = root / "cli"
        shutil.copyfile(Path(args.binary).resolve(), binary)
        binary.chmod(0o755)
        experiment = Experiment(root, binary, args.image)
        try:
            experiment.start()
            config = root / "version-config"
            experiment.credentials(config)
            run = experiment.group(config, argv=("--version",))
            experiment.finish(run)
            version = (run[0][1] / "output").read_text().strip()
            emit(
                cli_version=version,
                docker_version=experiment.docker(
                    "version", "--format", "{{.Client.Version}}/{{.Server.Version}}"
                )
                .stdout.decode()
                .strip(),
            )
            if args.self_test:
                emit(self_test="infrastructure_ready")
                return
            if args.case == "all" or "format" in args.case.split(","):
                fields = [
                    "accessToken",
                    "refreshToken",
                    "expiresAt",
                    "scopes",
                    "subscriptionType",
                    "rateLimitTier",
                ]
                candidates = [tuple(fields), *((field,) for field in fields), ()]
                candidates.extend((("accessToken", "scopes"),) * 5)
                for candidate in candidates:
                    experiment.reset()
                    config = root / f"format-{experiment.serial}"
                    experiment.credentials(config, candidate)
                    runs = experiment.group(config, argv=("auth", "status"))
                    outcomes = experiment.finish(runs)
                    output = (runs[0][1] / "output").read_text()
                    try:
                        logged_in = json.loads(output).get("loggedIn")
                    except ValueError:
                        logged_in = None
                    emit(case="format", keys=candidate, outcomes=outcomes, logged_in=logged_in)
                for repeat in range(1, 6):
                    runs = experiment.group(config, argv=("--help",))
                    outcomes = experiment.finish(runs)
                    output = (runs[0][1] / "output").read_text()
                    emit(
                        case="8-help",
                        repeat=repeat,
                        outcomes=outcomes,
                        secure_storage_documented="CLAUDE_SECURESTORAGE_CONFIG_DIR" in output,
                    )
            matrix = [
                ("1", dict()),
                ("2-two", dict(n=2)),
                ("2-four", dict(n=4)),
                ("6", dict(file_only=True)),
                ("7-copyback", dict(exclusive=True)),
                ("7", dict(exclusive=True, kill="model")),
                ("8-shared", dict(n=2)),
                ("8-secure", dict(n=2, secure=True)),
                ("5-before", dict(kill="before")),
                ("5-after", dict(kill="after")),
                ("5-after-save", dict(kill="model")),
                ("5-before-unlock", dict(kill="before", secure=True, unlock=True)),
                ("5-after-unlock", dict(kill="after", secure=True, unlock=True)),
                ("3-single-70", dict(hold=70)),
            ]
            for shared_pid in (False, True):
                for n in (2, 4):
                    for hold in (0, 5, 20, 70) if shared_pid else (5, 20, 70):
                        name = f"{4 if shared_pid else 3}-{n}-{hold}"
                        matrix.append((name, dict(n=n, hold=hold, shared_pid=shared_pid)))
            capacity = threading.Semaphore(4)
            admission = threading.Lock()
            abort = threading.Event()

            def run_case(item):
                name, options, repeat = item
                width = options.get("n", 1)
                with admission:
                    for _ in range(width):
                        capacity.acquire()
                try:
                    if abort.is_set():
                        return
                    with tempfile.TemporaryDirectory(prefix="aegisflow-login-probe-") as directory:
                        worker = Experiment(Path(directory), binary, args.image)
                        try:
                            worker.start()
                            worker.case(name, repeat, **options)
                        finally:
                            worker.close()
                except BaseException:
                    abort.set()
                    raise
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
                futures = [executor.submit(run_case, item) for item in selected]
                for future in concurrent.futures.as_completed(futures):
                    future.result()
        finally:
            experiment.close()


if __name__ == "__main__":
    try:
        main()
    except (ProbeError, subprocess.TimeoutExpired) as error:
        emit(error=str(error) if isinstance(error, ProbeError) else "command_timeout")
        raise SystemExit(1) from None
