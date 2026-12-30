"""README.md phải nói đúng tên lệnh, biến và cổng của lệnh yucrew."""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
README = (ROOT / "README.md").read_text()
SCRIPT = (ROOT / "yucrew").read_text()


def table(header):
    """Các dòng của bảng có cột đầu là `header`."""
    lines = iter(README.splitlines())
    for line in lines:
        if re.match(rf"\s*\| {header}\s+\|", line):
            break
    else:
        raise AssertionError(f"README thiếu bảng {header}")
    next(lines)
    rows = []
    for line in lines:
        if not line.lstrip().startswith("|"):
            break
        rows.append([cell.strip() for cell in line.strip().strip("|").split("|")])
    return rows


def defaults():
    found = dict(re.findall(r"(YUCREW_\w+)=\$\{\1:-([^}]*)\}", SCRIPT))
    del found["YUCREW_DB_NAME"]  # chỉ bộ kiểm thử đổi tên database
    return found


def test_command_table_matches_script():
    documented = {
        span.removeprefix("./yucrew ").split()[0]
        for row in table("Command")
        for span in re.findall(r"`([^`]+)`", row[0])
    }
    cases = SCRIPT.split("\ncase $command in\n", 1)[1]
    accepted = {name for label in re.findall(r"^    ([a-z|]+)\)", cases, re.M) for name in label.split("|")}
    assert documented == accepted


def test_variable_table_matches_script():
    documented = {row[0].strip("`"): row[1].strip("`") for row in table("Variable")}
    expected = {name: value.replace("$HOME", "~") for name, value in defaults().items()} | {
        "YUCREW_INSTALL": "random"
    }
    assert documented == expected


def test_config_keys_are_read_by_the_product():
    sources = SCRIPT + "".join(
        (ROOT / name).read_text() for name in ("backend/aegisflow/settings.py", "deploy/images/home-admin.py")
    )
    keys = [name for row in table("Key") for name in re.findall(r"`(YUCREW_\w+)`", row[0])]
    assert keys
    for key in keys:
        field = key.removeprefix("YUCREW_")
        assert key in sources or re.search(rf"^    {field.lower()}:", sources, re.M), key


def test_address_and_data_folder_match_script():
    address = re.search(r"printf '(https://[^:']+):%s(/\w+)\\n'", SCRIPT)
    assert address
    port = defaults()["YUCREW_CONSOLE_PORT"]
    assert re.findall(r"https://console\S+", README) == [f"{address[1]}:{port}{address[2]}"]
    folder = defaults()["YUCREW_HOME"].replace("$HOME", "~")
    assert set(re.findall(r"~/\.local/share/[\w-]+", README)) == {folder}
