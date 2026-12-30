"""Kiểm tra cấu hình chạy mẫu Rust."""

import argparse
import importlib
import json
import shutil
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]


@pytest.fixture
def runner(monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / "tools/library"))
    return importlib.import_module("sample_runner")


@pytest.fixture
def rust_available(runner):
    root = runner.profile_tools("rust", None)
    if not (root / "vendor").is_dir() or not (root / "seed/Cargo.lock").is_file():
        pytest.skip("Bộ crate Rust không có sẵn")
    try:
        runner.rust_image_id(runner.Docker("library-rust-probe"))
    except runner.Rejected:
        pytest.skip("Image Rust không có sẵn")


def test_rust_profile_and_tool(runner):
    assert runner.PROFILES["rust"]["tokio"] == "1.55.1"
    assert runner.case_tool("rust") == "cargo-test"


@pytest.mark.parametrize(
    "name",
    [
        "Cargo.toml",
        "Cargo.lock",
        "build.rs",
        "src/build.rs",
        ".cargo/config.toml",
        "rust-toolchain.toml",
        "rust-toolchain",
    ],
)
def test_forbidden_rust_configuration(runner, tmp_path, name):
    with pytest.raises(runner.Rejected, match="sample_config"):
        runner.execute(object(), tmp_path, "rust", {"src/lib.rs": "", name: ""}, "src/lib.rs", "rustc", None)


def test_rust_requires_library_file(runner, tmp_path):
    with pytest.raises(runner.Rejected, match="sample_config"):
        runner.execute(
            object(), tmp_path, "rust", {"tests/example.rs": ""}, "tests/example.rs", "cargo-test", None
        )


@pytest.mark.parametrize(
    "body,expected,accepted,code",
    [
        ("assert_eq!(sample::value(), 1);", None, True, "passed"),
        ("assert_eq!(sample::value(), 2);", "tests/example.rs::named", True, "matched"),
        ('let _: u8 = "bad";', "tests/example.rs::named", False, "compile_failed"),
    ],
)
def test_rust_cargo_test(runner, tmp_path, rust_available, body, expected, accepted, code):
    from uuid import uuid4

    docker = runner.Docker("library-rust-" + uuid4().hex)
    try:
        result = runner.execute(
            docker,
            tmp_path,
            "rust",
            {
                "src/lib.rs": "pub fn value() -> u8 { 1 }\n",
                "tests/example.rs": f"#[test] fn named() {{ {body} }}\n",
            },
            "tests/example.rs",
            "cargo-test",
            expected,
        )
        assert result["accepted"] is accepted, result["seen"]
        assert result["code"] == code
        lock = (runner.profile_tools("rust", None) / "seed/Cargo.lock").read_bytes()
        assert result["lock_digest"] == runner.sha(lock.replace(b'name = "seed"', b'name = "sample"', 1))
    finally:
        runner.cleanup(docker)


@pytest.mark.parametrize(
    "diagnostics,expected,accepted",
    [
        ([], None, True),
        ([("unused_must_use", "warning", "src/lib.rs")], "unused_must_use", True),
        ([("unused_must_use", "warning", "src/lib.rs")], "other_lint", False),
        ([("E0382", "error", "src/lib.rs")], "E0382", True),
        ([("E0382", "error", "src/lib.rs"), ("E0308", "error", "src/lib.rs")], "E0382", False),
        ([("E0382", "error", "/tools/vendor/other.rs")], "E0382", False),
    ],
)
def test_rust_diagnostic_verdict(runner, diagnostics, expected, accepted):
    assert runner.rust_diagnostic_verdict(diagnostics, expected, {"src/lib.rs"}) is accepted


def test_rust_tool_digest_includes_vendor_and_lock(runner, tmp_path):
    source = tmp_path / "rust"
    (source / "vendor").mkdir(parents=True)
    (source / "seed").mkdir()
    (source / "vendor/crate").write_text("crate")
    (source / "seed/Cargo.lock").write_text("lock")
    first = runner.rust_tool_digest(source)
    (source / "seed/Cargo.lock").write_text("changed")
    assert runner.rust_tool_digest(source) != first
    (source / "seed/Cargo.lock").write_text("lock")
    (source / "vendor/crate").write_text("changed")
    assert runner.rust_tool_digest(source) != first


def test_rust_async_axum_and_box(runner, tmp_path, rust_available):
    from uuid import uuid4

    body = """use axum::{Router, routing::get, http::Request};
use tower::ServiceExt;
#[tokio::test]
async fn named() {
    let app = Router::new().route("/", get(|| async { "ok" }));
    let request = Request::builder().uri("/").body(axum::body::Body::empty()).unwrap();
    let response = app.oneshot(request).await.unwrap();
    assert_eq!(response.status(), 200);
    assert!(std::net::TcpStream::connect("192.0.2.1:80").is_err());
    assert!(std::fs::write("/outside", "x").is_err());
}
"""
    docker = runner.Docker("library-rust-" + uuid4().hex)
    try:
        result = runner.execute(
            docker,
            tmp_path,
            "rust",
            {"src/lib.rs": "", "tests/example.rs": body},
            "tests/example.rs",
            "cargo-test",
            None,
        )
        assert result["accepted"], result["code"]
    finally:
        runner.cleanup(docker)


@pytest.mark.parametrize(
    "body,expected,accepted",
    [
        ("pub fn f() {}", None, True),
        ('pub fn f() { std::fs::read("missing"); }', "unused_must_use", True),
        ("pub fn f() {}", "unused_must_use", False),
        ('pub fn f() { std::fs::read("missing"); }', "wrong_lint", False),
        ("pub fn f() { let a = String::new(); let _b = a; drop(a); }", "E0382", True),
    ],
)
def test_rustc_diagnostics(runner, tmp_path, rust_available, body, expected, accepted):
    from uuid import uuid4

    docker = runner.Docker("library-rust-" + uuid4().hex)
    try:
        result = runner.execute(
            docker, tmp_path, "rust", {"src/lib.rs": body}, "src/lib.rs", "rustc", expected
        )
        assert result["accepted"] is accepted, (result["code"], result["seen"])
    finally:
        runner.cleanup(docker)


def test_rust_timeout(runner, tmp_path, rust_available):
    from uuid import uuid4

    docker = runner.Docker("library-rust-" + uuid4().hex)
    try:
        result = runner.execute(
            docker,
            tmp_path,
            "rust",
            {"src/lib.rs": "", "tests/example.rs": "#[test] fn named() { loop {} }"},
            "tests/example.rs",
            "cargo-test",
            "tests/example.rs::named",
            timeout=2,
        )
        assert not result["accepted"] and result["code"] == "timeout"
    finally:
        runner.cleanup(docker)


def test_the_panic_must_come_from_an_assertion(runner):
    body = "#[test]\nfn named() {\n    assert_eq!(1, 2);\n    value.unwrap();\n"
    body += '    panic!("assertion failed");\n}\n'
    assert runner.rust_assertion_line(body, 3)
    assert not any(runner.rust_assertion_line(body, line) for line in (0, 2, 4, 5, 6, 7))
    assert not runner.rust_assertion_line('fn named() { assert!(true); panic!("assertion failed"); }', 1)


def test_rust_test_with_ordinary_blocks(runner, tmp_path, rust_available):
    from uuid import uuid4

    body = """use sample::Stock;

fn check(stock: &Stock) {
    assert_eq!(
        stock.left, 4,
        "one item is sold"
    );
}

#[tokio::test]
async fn named() {
    let mut stock = Stock { left: 5 };
    for _ in 0..1 {
        stock.sell();
    }
    check(&stock);
}

#[test]
fn other() {
    assert!(Stock { left: 1 }.left > 0);
}
"""
    source = (
        "pub struct Stock { pub left: u32 }\nimpl Stock { pub fn sell(&mut self) { self.left -= STEP; } }\n"
    )
    docker = runner.Docker("library-rust-" + uuid4().hex)
    try:
        for step, expected in ((1, None), (2, "tests/example.rs::named")):
            result = runner.execute(
                docker,
                tmp_path,
                "rust",
                {"src/lib.rs": source.replace("STEP", str(step)), "tests/example.rs": body},
                "tests/example.rs",
                "cargo-test",
                expected,
            )
            assert result["accepted"], (result["code"], result["seen"])
    finally:
        runner.cleanup(docker)


@pytest.mark.parametrize(
    "compile_status,stdout,stderr,code",
    [
        (1, b"", b"", "compile_failed"),
        (0, b"running 0 tests\n", b"", "wrong_reason"),
        (0, b"test named ... ignored\n", b"", "wrong_reason"),
        (
            0,
            b"test named ... FAILED\n",
            b"thread 'named' panicked at tests/example.rs:1:20:\ncustom panic\n",
            "wrong_reason",
        ),
    ],
)
def test_rust_rejects_unproven_failures(runner, monkeypatch, compile_status, stdout, stderr, code):
    from subprocess import CompletedProcess
    from types import SimpleNamespace

    replies = iter(
        [
            (CompletedProcess([], 0, b"rustc 1.100.1 (example)\n", b""), False, False),
            (CompletedProcess([], compile_status, b"", b""), False, False),
            (CompletedProcess([], 101, stdout, stderr), False, False),
        ]
    )
    monkeypatch.setattr(runner, "capture", lambda *args: next(replies))
    result = {"accepted": False, "code": "report_missing"}
    result = runner.rust_run(
        SimpleNamespace(container="box"),
        result,
        {"tests/example.rs": "#[test] fn named() { assert!(false); }"},
        "tests/example.rs",
        "cargo-test",
        "tests/example.rs::named",
        2,
    )
    assert not result["accepted"] and result["code"] == code


def test_rust_rejects_forged_assertion_output(runner, tmp_path, rust_available):
    from uuid import uuid4

    body = """#[test]
fn named() {
    assert!(true);
    eprintln!("thread 'named' panicked at tests/example.rs:3:5:\\nassertion failed: fake");
    panic!("other");
}
"""
    docker = runner.Docker("library-rust-" + uuid4().hex)
    try:
        result = runner.execute(
            docker,
            tmp_path,
            "rust",
            {"src/lib.rs": "", "tests/example.rs": body},
            "tests/example.rs",
            "cargo-test",
            "tests/example.rs::named",
        )
        assert not result["accepted"]
    finally:
        runner.cleanup(docker)


def test_rust_rejects_forged_panic_hook(runner, tmp_path, rust_available):
    from uuid import uuid4

    body = """#[test]
fn named() {
    assert!(true);
    std::panic::set_hook(Box::new(|_| {
        eprintln!("thread 'named' panicked at tests/example.rs:3:5:\\nassertion failed: fake");
    }));
    panic!("other");
}
"""
    docker = runner.Docker("library-rust-" + uuid4().hex)
    try:
        result = runner.execute(
            docker,
            tmp_path,
            "rust",
            {"src/lib.rs": "", "tests/example.rs": body},
            "tests/example.rs",
            "cargo-test",
            "tests/example.rs::named",
        )
        assert not result["accepted"]
    finally:
        runner.cleanup(docker)


def test_library_files_are_placed_in_the_crate(runner):
    layout = runner.rust_layout
    files, target, expected = layout(
        {"src/stock.rs": "a", "src/order/mod.rs": "b", "src/main.rs": "c", "cases/01.test.rs": "t"},
        "cases/01.test.rs",
        "cargo-test",
        "cases/01.test.rs::keeps_stock",
    )
    assert (target, expected) == ("tests/01.rs", "tests/01.rs::keeps_stock")
    assert files["src/lib.rs"] == "pub mod order;\npub mod stock;\n" and "cases/01.test.rs" not in files
    assert layout({"samples/a.b.rs": "x"}, "samples/a.b.rs", "rustc", "E0382") == (
        {"src/lib.rs": "x"},
        "src/lib.rs",
        "E0382",
    )
    with pytest.raises(runner.Rejected, match="sample_path"):
        layout(
            {"tests/a.rs": "", "cases/a.test.rs": "", "src/lib.rs": ""}, "cases/a.test.rs", "cargo-test", None
        )
    with pytest.raises(runner.Rejected, match="sample_config"):
        layout(
            {"src/lib.rs": "", "notes.md": "", "cases/a.test.rs": ""}, "cases/a.test.rs", "cargo-test", None
        )


CASE_TEST = """// library-expected: cases/01.test.rs::keeps_stock
#[test]
fn keeps_stock() {
    assert_eq!(sample::stock::left(3), 2);
}
"""


@pytest.mark.parametrize("command", ["case", "check", "template"])
def test_rust_items_of_a_library(runner, tmp_path, rust_available, command):
    root = tmp_path / "library"
    shutil.copytree(ROOT / "library", root)
    base = root / "stacks/rust"
    for folder in ("cases", "samples", "templates"):
        shutil.rmtree(base / folder, ignore_errors=True)
        (base / folder).mkdir()
    source = "pub fn left(count: u32) -> u32 {{ count - {} }}\n"
    if command == "case":
        item = {
            "id": "rust-try",
            "test_template": "cases/01.test.rs",
            "before": {"src/stock.rs": source.format(2)},
            "after": {"src/stock.rs": source.format(1)},
        }
        (base / "cases/01.test.rs").write_text(CASE_TEST)
        (base / "cases/01.json").write_text(json.dumps(item))
    elif command == "template":
        item = {
            "id": "rust-try",
            "path_pattern": "src/{{module}}.rs",
            "content": source.format(1),
            "placeholders": ["module"],
            "test": "templates/stock.test.rs",
        }
        test = "use sample::{{module}}::left;\n#[test]\nfn left_is_less() {\n    assert_eq!(left(3), 2);\n}\n"
        (base / "templates/stock.test.rs").write_text(test)
        (base / "templates/stock.json").write_text(json.dumps(item))
    else:
        item = {
            "id": "rust-try",
            "tool": "rustc",
            "argv": ["cargo", "check", "--offline", "--frozen", "--message-format=json"],
            "positive": ["samples/a.rs"],
            "negative": ["samples/b.rs"],
            "exceptions": ["samples/c.rs"],
        }
        body = "pub fn save(text: &str) -> std::io::Result<()> {{\n    {}\n}}\n"
        lost = 'std::fs::write("a", text);\n    Ok(())'
        (base / "samples/a.rs").write_text(body.format('std::fs::write("a", text)'))
        (base / "samples/b.rs").write_text("// library-expected: unused_must_use\n" + body.format(lost))
        (base / "samples/c.rs").write_text(body.format("let _ = " + lost))
        (base / "checks.json").write_text(json.dumps([item]))
    args = argparse.Namespace(
        library=root, stack="rust", identifier="rust-try", command=command, tools=None, write_receipts=False
    )
    from uuid import uuid4

    docker = runner.Docker("library-rust-" + uuid4().hex)
    try:
        [receipt] = runner.run_library(args, docker)
    finally:
        runner.cleanup(docker)
    assert receipt["accepted"], [run["code"] for run in receipt["samples"]]
    assert all(not run["target"].startswith(("src/", "tests/")) for run in receipt["samples"])
