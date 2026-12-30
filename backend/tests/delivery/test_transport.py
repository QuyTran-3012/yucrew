import pytest
from pydantic import ValidationError

from aegisflow.delivery.git import GitFailed, _network_code, _run, run_git
from aegisflow.delivery.transport import Remote, Transport, TransportFailed


@pytest.mark.parametrize(
    "owner,name",
    [
        ("ext::x", "repo"),
        ("owner", "-repo"),
        ("owner", ".."),
        ("owner", "bad\nname"),
        ("ssh://host", "repo"),
        ("file://host", "repo"),
    ],
)
def test_invalid_remote_rejected(owner, name):
    with pytest.raises(ValidationError):
        Remote(owner=owner, name=name)


def test_remote_url():
    assert Remote(owner="owner", name="repo").url == "https://github.com/owner/repo.git"


PERSON = {
    f"GIT_{role}_{field}": value
    for role in ("AUTHOR", "COMMITTER")
    for field, value in (("NAME", "Test"), ("EMAIL", "test@localhost"))
}
REMOTE = Remote(owner="owner", name="repo")
BRANCH = "aegisflow/test"
REF = f"refs/heads/{BRANCH}"


@pytest.mark.parametrize(
    "message",
    [
        b"fatal: unable to access remote: Could not resolve host",
        b"fatal: unable to access remote: gnutls_handshake() failed: connection terminated.",
        b"fatal: unable to access remote: OpenSSL SSL_connect: SSL_ERROR_SYSCALL",
        b"fatal: unable to access remote: Connection reset by peer",
        b"fatal: unable to access remote: The requested URL returned error: 503",
        b"fatal: unable to access remote: Operation timed out",
        b"fatal: the remote end hung up unexpectedly",
        b"fatal: unable to access remote: Network is unreachable",
    ],
)
def test_network_failure_is_classified_without_returning_raw_output(message):
    assert _network_code(b"", message) == "network_failed"


def test_transport_classifies_network_only_for_read(tmp_path, monkeypatch):
    def fail(*_args, **_kwargs):
        raise GitFailed("network_failed")

    monkeypatch.setattr("aegisflow.delivery.transport._run", fail)
    transport = Transport(None)
    with pytest.raises(TransportFailed, match="network_failed"):
        transport._call(tmp_path, ("fetch",), network_read=True)
    with pytest.raises(TransportFailed, match="transport_failed"):
        transport._call(tmp_path, ("push",))


def test_push_network_failure_is_not_repeated(tmp_path, monkeypatch):
    transport = Transport(None)
    calls = []
    monkeypatch.setattr(transport, "ls_remote", lambda *_: {})
    monkeypatch.setattr(transport, "_init", lambda *_: None)

    def fail(_repo, args, **_kwargs):
        calls.append(args)
        raise TransportFailed("transport_failed")

    monkeypatch.setattr(transport, "_call", fail)
    with pytest.raises(TransportFailed, match="transport_failed"):
        transport.push(tmp_path, REMOTE, "a" * 40, BRANCH, None)
    assert len(calls) == 1


class Lab:
    def __init__(self, root):
        self.root, self.clone, self.target = root, root / "clone.git", root / "target.git"
        for repo in (self.clone, self.target):
            repo.mkdir()
            run_git(repo, "init", "--bare", "-q")
        self.transport = Transport(None, allow_file=True, url_for=lambda _: str(self.target))

    def commit(self, repo, text, *parents):
        blob = run_git(repo, "hash-object", "-w", "--stdin", input=text.encode()).decode().strip()
        tree = run_git(repo, "mktree", input=f"100644 blob {blob}\tfile\n".encode()).decode().strip()
        options = tuple(part for parent in parents for part in ("-p", parent))
        return _run(repo, ("commit-tree", tree, *options), b"test", None, 30, 1024, PERSON).decode().strip()

    def heads(self):
        lines = (
            run_git(self.target, "for-each-ref", "--format=%(refname) %(objectname)").decode().splitlines()
        )
        return dict(line.split() for line in lines)

    def objects(self):
        return sum(1 for path in (self.clone / "objects").rglob("*") if path.is_file())


@pytest.fixture
def lab(tmp_path):
    return Lab(tmp_path)


def test_round_trip_moves_only_new_objects(lab):
    base = lab.commit(lab.target, "base")
    run_git(lab.target, "update-ref", "refs/heads/main", base)
    assert lab.transport.fetch(lab.clone, REMOTE, "main", "refs/aegisflow/remote/main") == base
    before = lab.objects()
    assert lab.transport.fetch(lab.clone, REMOTE, "main", "refs/aegisflow/remote/main") == base
    assert lab.objects() == before
    following = lab.commit(lab.target, "next", base)
    run_git(lab.target, "update-ref", "refs/heads/main", following)
    assert lab.transport.fetch(lab.clone, REMOTE, "main", "refs/aegisflow/remote/main") == following
    assert run_git(lab.clone, "show", f"{following}:file") == b"next"
    run_git(lab.clone, "fsck", "--strict")
    head = lab.commit(lab.clone, "change", following)
    lab.transport.push(lab.clone, REMOTE, head, BRANCH, None)
    assert lab.heads() == {"refs/heads/main": following, REF: head}
    assert lab.transport.ls_remote(lab.clone, REMOTE, (REF, "refs/heads/none")) == {REF: head}
    again = lab.commit(lab.clone, "again", head)
    lab.transport.push(lab.clone, REMOTE, again, BRANCH, head)
    assert lab.heads() == {"refs/heads/main": following, REF: again}


@pytest.mark.parametrize("known", [False, True])
def test_moved_branch_is_never_overwritten(lab, monkeypatch, known):
    """Cả khi nhánh đổi sau lần đọc và ngay trước lúc ghi."""
    mine, other = lab.commit(lab.clone, "mine"), lab.commit(lab.target, "other")
    expected = mine if known else None
    run_git(lab.target, "update-ref", REF, other)
    with pytest.raises(TransportFailed, match="remote_moved"):
        lab.transport.push(lab.clone, REMOTE, mine, BRANCH, expected)
    monkeypatch.setattr(lab.transport, "ls_remote", lambda *_: {REF: expected} if expected else {})
    with pytest.raises(TransportFailed, match="remote_moved"):
        lab.transport.push(lab.clone, REMOTE, mine, BRANCH, expected)
    assert lab.heads() == {REF: other}


def test_refused_missing_and_slow_remotes(lab):
    head = lab.commit(lab.clone, "change")
    hook = lab.target / "hooks/pre-receive"
    hook.parent.mkdir(exist_ok=True)
    hook.write_text("#!/bin/sh\necho '! (stale info)' >&2\nexit 1\n")
    hook.chmod(0o755)
    with pytest.raises(TransportFailed, match="push_refused"):
        lab.transport.push(lab.clone, REMOTE, head, BRANCH, None)
    missing = Transport(None, allow_file=True, url_for=lambda _: str(lab.root / "gone"))
    with pytest.raises(TransportFailed, match="not_found"):
        missing.ls_remote(lab.clone, REMOTE, (REF,))
    slow = lab.root / "slow"
    slow.write_text("#!/bin/sh\nexec sleep 30\n")
    slow.chmod(0o755)
    with pytest.raises(TransportFailed, match="transport_failed"):
        Transport(None, git=str(slow))._call(lab.clone, ("version",), timeout=1)


@pytest.mark.parametrize("url", ["ext::sh -c id", "ssh://host/x", "http://github.com/a/b", "-u", "a\nb"])
def test_only_https_or_test_paths(lab, url):
    with pytest.raises(TransportFailed, match="remote_invalid"):
        Transport(None, allow_file=True, url_for=lambda _: url).ls_remote(lab.clone, REMOTE, (REF,))
    with pytest.raises(TransportFailed, match="remote_invalid"):
        Transport(None, url_for=lambda _: str(lab.target))


def test_token_is_in_no_argument_or_environment(lab):
    token = lab.root / "token"
    token.write_text("gh" + "s_" + "t" * 30)
    log, fake = lab.root / "log", lab.root / "git"
    fake.write_text(f'#!/bin/sh\n{{ echo "$@"; env; }} >> {log}\nexec git "$@"\n')
    fake.chmod(0o755)
    with pytest.raises(TransportFailed):
        Transport(token, allow_file=True, url_for=lambda _: str(lab.root / "gone"), git=str(fake)).ls_remote(
            lab.clone, REMOTE, (REF,)
        )
    text = log.read_text()
    assert "ls-remote" in text and str(token) in text
    assert token.read_text() not in text


def test_invalid_inputs_do_not_start_git(tmp_path):
    marker = tmp_path / "marker"
    fake = tmp_path / "git"
    fake.write_text('#!/bin/sh\ntouch "' + str(marker) + '"\n')
    fake.chmod(0o755)
    remote = Remote(owner="owner", name="repo")
    transport = Transport(None, git=str(fake))
    for branch in ("main", "-bad", "aegisflow/a..b", "aegisflow/a\nb", "aegisflow/a:b"):
        with pytest.raises(TransportFailed):
            transport.push(tmp_path, remote, "a" * 40, branch, None)
    for ref in ("ext::x", "file://x", "ssh://x", "-bad", "refs/heads/x\ny"):
        with pytest.raises(TransportFailed):
            transport.ls_remote(tmp_path, remote, (ref,))
    assert not marker.exists()


def test_askpass_scopes_token(tmp_path):
    import os
    import subprocess

    from aegisflow.delivery import transport

    token = "test" + "-" + "value"
    path = tmp_path / "token"
    path.write_text(token)
    script = str(__import__("pathlib").Path(transport.__file__).with_name("askpass.sh"))
    env = {"PATH": os.defpath, "YUCREW_TOKEN_FILE": str(path)}

    def ask(question):
        return subprocess.run(
            [script, question], env=env, capture_output=True, check=True, timeout=5
        ).stdout.decode()

    assert ask("Username for 'https://github.com': ") == "x-access-token\n"
    assert ask("Password for 'https://x-access-token@github.com': ") == token
    assert ask("Password for 'https://evil.example': ") == ""
    assert ask("Password for 'https://x-access-token@evil.example/@github.com': ") == ""
    path.unlink()
    assert ask("Password for 'https://x-access-token@github.com': ") == ""


def test_remote_validates_owner():
    for owner in ("owner--x", "owner-", "-owner"):
        with pytest.raises(ValidationError):
            Remote(owner=owner, name="repo")


def test_clone_config_is_ignored(lab):
    marker, hooks = lab.root / "marker", lab.root / "hooks"
    hooks.mkdir()
    trap = hooks / "pre-push"
    trap.write_text(f"#!/bin/sh\n: > {marker}\nexit 1\n")
    trap.chmod(0o755)
    for key, value in {
        "core.hooksPath": str(hooks),
        "core.sshCommand": str(trap),
        "core.gitProxy": str(trap),
        "credential.helper": str(trap),
        "http.proxy": "http://127.0.0.1:1",
        "remote.origin.pushurl": str(lab.root / "elsewhere"),
        f"url.{lab.root}/elsewhere.insteadOf": str(lab.target),
    }.items():
        run_git(lab.clone, "config", key, value)
    head = lab.commit(lab.clone, "change")
    lab.transport.push(lab.clone, REMOTE, head, BRANCH, None)
    assert lab.transport.ls_remote(lab.clone, REMOTE, (REF,)) == {REF: head} == lab.heads()
    assert lab.transport.fetch(lab.clone, REMOTE, BRANCH, "refs/aegisflow/remote/x") == head
    assert not marker.exists()


@pytest.mark.parametrize("identity", ["https://github.com/example/repo", "example/repo"])
def test_identity_of_a_binding_names_the_remote(identity):
    assert Remote.from_identity(identity).slug == "example/repo"


@pytest.mark.parametrize("identity", ["", "repo", "https://github.com/a/b/c", "https://evil.test/a/b"])
def test_other_identities_are_refused(identity):
    with pytest.raises(ValueError):
        Remote.from_identity(identity)
