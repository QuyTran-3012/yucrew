"""CLI đăng nhập giả cho worker kiểm thử."""

import sys
from pathlib import Path

CLAUDE_SCREENS = (
    (
        "\x1b7\x1b[r\x1b8\x1b[?25h\x1b[?25l\x1b[?2004h\x1b[?2031h"
        "\x1b[?1004h\x1b[31mWelcome\x1b[9Gto\x1b[12GClau"
        "de\x1b[19GCode\x1b[24G\x1b[37m\x1b[2mv2.1.332\x1b["
        "22m\x1b[39m\r\r\n\r\r\n\x1b[2G\x1b[1mThis\x1b[7Gwill\x1b"
        "[12Gguide\x1b[18Gyou\x1b[22Gthrough\x1b[30Gl"
        "ong-lived\x1b[41G(1-year)\x1b[50Gauth\x1b[55"
        "Gtoken\x1b[61Gsetup\x1b[67Gfor\x1b[71Gyour\x1b["
        "76GClaude\x1b[83Gaccount.\x1b[92GClaude\x1b["
        "99Gsubscription\x1b[112Grequired.\x1b[22m"
        "\r\r\n\r\r\n\x1b]11;?\x07\x1b[c\x1b[2GBrowser\x1b[10Gdid"
        "n't\x1b[17Gopen?\x1b[23GUse\x1b[27Gthe\x1b[31GU"
        "RL\x1b[35Gbelow\x1b[41Gto\x1b[44Gsign\x1b[49Gin"
        "\x1b[52G\x1b[37m\x1b[2m(c\x1b[55Gto\x1b[58Gcopy)\x1b["
        "22m\x1b[39m\r\r\n\r\r\n\x1b]8;id=k81jks;https:/"
        "/claude.ai/oauth/authorize?I4hOKp1r"
        "r9mt8y5oM6aT1Qy_SHaXMoBcSMHrsS_YX3d"
        "A\x07\x1b[37m\x1b[2mhttps://claude.ai/oauth/"
        "authorize?I4hOKp1rr9mt8y5oM6aT1Qy_S"
        "HaXMoBcSMHrsS_YX3dA\x1b[22m\x1b[39m\x1b]8;;\x07"
        "\r\r\n\r\r\n\x1b[2GPaste\x1b[8Gcode\x1b[13Ghere\x1b[1"
        "8Gif\x1b[21Gprompted\r\r\n\x1b[2G\x1b[97m╭─────"
        "───╮\x1b[39m\r\r\n\x1b[2G\x1b[97m│\x1b[4G\x1b[39m\x1b[7m"
        " \x1b[8192G\x1b[27m\x1b[97m│\x1b[39m\r\r\n\x1b[2G\x1b[97"
        "m╰────────╯\x1b[39m\r\r\n\x1b[3C\x1b[2A\x1b[>0q\x1b[?"
        "u\x1b]7501;?\x07\x1b[c"
    ),
    (
        "\x1b[3D\x1b[2B\r\x1b[3C\x1b[2A************estate"
        "\x1b[7m \x1b[27m\r\r\n\r\n\x1b[21C\x1b[2A\x1b[21D\x1b[2B\x1b["
        "2K\x1b[1A\x1b[2K\x1b[1A\x1b[2K\x1b[1A\x1b[2K\x1b[1A\x1b[2K\x1b"
        "[G\x1b[1A\r\x1b[1C\x1b[3A\x1b[95m✘\x1b[39m \x1b[95mOAu"
        "th error: Couldn't get an answer fr"
        "om the sign-in service (EAI_AGAIN)."
        " Check your internet connection, th"
        "en try again.\r\x1b[2B\x1b[39m \x1b[97mPress "
        "\x1b[1mEnter\x1b[22m to retry\x1b[39m\x1b[K\r\x1b[1"
        "B\x1b[K\r\x1b[1B\x1b[K\r\x1b[1B\x1b[K\r\x1b[1B\x1b[K\r\x1b[1B\x1b["
        "K\r\x1b[4A"
    ),
    (
        "\x1b[2K\x1b[1A\x1b[2K\x1b[G\x1b[1A\r\x1b[1C\x1b[1A\x1b[97m✻\x1b"
        "[4G\x1b[39mRetrying sign-in…\x1b[K\r\x1b[1B\x1b["
        "K\r\x1b[1B\x1b[K\r\x1b[1A\r\x1b[1C\x1b[1A\x1b[97m✽\x1b[39m\r"
        "\r\n\r\x1b[1C\x1b[1A\x1b[97m✶\x1b[39m\r\r\n\r\x1b[1C\x1b[1A\x1b"
        "[97m*\x1b[39m\r\r\n\r\x1b[1C\x1b[1A\x1b[97m✢\x1b[39m\r\r"
        "\n\r\x1b[1C\x1b[1A\x1b[97m·\x1b[39m\r\r\n\r\x1b[1C\x1b[1A\x1b["
        "97m✢\x1b[39m\r\r\n\x1b[2K\x1b[G\x1b[1A\x1b[K\x1b[2GBrows"
        "er\x1b[10Gdidn't\x1b[17Gopen?\x1b[23GUse\x1b[27"
        "Gthe\x1b[31GURL\x1b[35Gbelow\x1b[41Gto\x1b[44Gs"
        "ign\x1b[49Gin\x1b[52G\x1b[37m\x1b[2m(c\x1b[55Gto\x1b["
        "58Gcopy)\x1b[22m\x1b[39m\r\r\n\r\r\n\x1b]8;id=k81j"
        "ks;https://claude.ai/oauth/authoriz"
        "e?I4hOKp1rr9mt8y5oM6aT1Qy_SHaXMoBcS"
        "MHrsS_YX3dA\x07\x1b[37m\x1b[2mhttps://claude"
        ".ai/oauth/authorize?I4hOKp1rr9mt8y5"
        "oM6aT1Qy_SHaXMoBcSMHrsS_YX3dA\x1b[22m\x1b"
        "[39m\x1b]8;;\x07\r\r\n\r\r\n\x1b[2GPaste\x1b[8Gcode\x1b["
        "13Ghere\x1b[18Gif\x1b[21Gprompted\r\r\n\x1b[2G\x1b"
        "[97m╭────────╮\x1b[39m\r\r\n\x1b[2G\x1b[97m│\x1b[4"
        "G\x1b[39m\x1b[7m \x1b[8192G\x1b[27m\x1b[97m│\x1b[39m\r"
        "\r\n\x1b[2G\x1b[97m╰────────╯\x1b[39m\r\r\n\x1b[3C\x1b["
        "2A"
    ),
)

_CLAUDE = r"""
import os, socket, subprocess, sys, tty
from pathlib import Path
if sys.argv[1:] == ["auth", "status"]:
    sys.exit(0)
if sys.argv[1:] != ["auth", "login"]:
    sys.exit(2)
if "BROWSER" in os.environ:
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen()
    port = listener.getsockname()[1]
    link = ("https://claude.com/cai/oauth/authorize?redirect_uri=http%3A%2F%2Flocalhost%3A"
            + str(port) + "%2Fcallback")
    subprocess.run([os.environ["BROWSER"], link], check=True)
    print("https://claude.ai/oauth/authorize", flush=True)
    conn, _ = listener.accept()
    conn.close()
    listener.close()
    path = Path(os.environ["CLAUDE_SECURESTORAGE_CONFIG_DIR"]) / ".credentials.json"
    path.write_text("fake")
    path.chmod(0o600)
    sys.exit(0)
tty.setraw(0)
link = ("https://claude.ai/oauth/authorize?redirect_uri="
        "https%3A%2F%2Fplatform.claude.com%2Foauth%2Fcode%2Fcallback")
prompt = link + "\nPaste code here if prompted\n"
screens = (prompt, "OAuth error\nPress Enter to retry\n", prompt)
def show(text):
    os.write(1, text.encode())
def read_field():
    result = b""
    while True:
        char = os.read(0, 1)
        if char == b"\r":
            return result.decode()
        result += char
show(screens[0])
while True:
    entered = read_field()
    if entered == "test-code-ok":
        break
    show(screens[1])
    read_field()
    show(screens[2])
path = Path(os.environ["CLAUDE_SECURESTORAGE_CONFIG_DIR"]) / ".credentials.json"
path.write_text("fake")
path.chmod(0o600)
"""

_CODEX = r"""
import base64, json, os, secrets, socket, sys, time
from pathlib import Path
if sys.argv[1:] == ["debug", "models"]:
    print(json.dumps({"models": [{"slug": name} for name in ("light-model", "strong-model", "no-access")]}))
    sys.exit(0)
if sys.argv[1:] == ["login"]:
    listener = socket.socket()
    # Như CLI thật: kết nối cũ còn sót trên cổng không cản việc mở lại.
    listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    listener.bind(("127.0.0.1", 1455))
    listener.listen()
    print("Starting local login server on http://localhost:1455.\n"
          "https://auth.openai.com/oauth/authorize", flush=True)
    conn, _ = listener.accept()
    conn.close()
    listener.close()
else:
    print("https://auth.openai.com/codex/device\nABCD-12345", flush=True)
    time.sleep(2)
subject = secrets.token_hex(16)
claims = base64.urlsafe_b64encode(json.dumps({"sub": subject}).encode()).decode().rstrip("=")
login = {"auth_mode": "chatgpt", "OPENAI_API_KEY": None, "last_refresh": "2026-12-26",
         "tokens": {"id_token": "fake." + claims + "." + secrets.token_hex(16),
                    "access_token": secrets.token_hex(16), "refresh_token": secrets.token_hex(16),
                    "account_id": "account-" + secrets.token_hex(16)}}
Path(os.environ["CODEX_HOME"], "auth.json").write_text(json.dumps(login))
"""


def fake_clis(folder: Path) -> dict[str, Path]:
    paths = {}
    for name, source in (("claude", _CLAUDE), ("codex", _CODEX)):
        path = folder / ("fake-" + name)
        path.write_text("#!" + sys.executable + "\n" + source)
        path.chmod(0o700)
        paths[name] = path
    return paths
