<div align="center">

<img src="web/public/brand/yucrew-icon.svg" width="88" height="88" alt="">

# YuCrew

[Tiếng Việt](README.vi.md)

**Run Claude Code and Codex as a small software team on your own machine.**

_Describe a change, approve the plan, and get back a draft pull request that has been tested, scanned and reviewed._

[![License](https://img.shields.io/badge/License-Apache_2.0-blue.svg)](LICENSE) [![OS](https://img.shields.io/badge/OS-Ubuntu_amd64-E95420?logo=ubuntu&logoColor=white)](#requirements) [![Docker](https://img.shields.io/badge/Docker-Compose_2.24%2B-2496ED?logo=docker&logoColor=white)](#requirements) [![Python](https://img.shields.io/badge/Python-3.12-3776AB?logo=python&logoColor=white)](backend) [![Next.js](https://img.shields.io/badge/Next.js-console-000000?logo=nextdotjs&logoColor=white)](web) [![Status](https://img.shields.io/badge/Status-early_preview-f59e0b)](#what-is-not-ready-yet)

[Overview](#overview) · [How it works](#how-it-works) · [Comparison](#comparison) · [Quick start](#quick-start) · [Commands](#commands) · [Security](#security-and-data) · [Troubleshooting](#troubleshooting) · [Contributing](CONTRIBUTING.md)

`Self-hosted` · `Claude Code + Codex` · `3 approval gates` · `19 stacks in the Library` · `Draft pull requests`

</div>

![YuCrew: a request moves from plan to draft pull request, and you approve the steps that matter](docs/images/banner.png)

> [!WARNING]
> **Early preview.** YuCrew runs on Ubuntu (amd64) and is developed by one person. Read [what is not ready yet](#what-is-not-ready-yet) before you rely on it.

---

## Overview

YuCrew puts a fixed process around the coding agents you already use. Each request is planned, built, tested, scanned and reviewed in separate steps, and every step leaves a log and a result you can open. The decisions that matter stay with you.

![The Overview page: the running pipeline, its log and the approvals that are waiting](docs/images/overview.png)

_Screenshots use the sample data of the simulated mode._

### Key capabilities

- **Approval gates**: work stops for you at the plan, at the design when there is one, and at the pull request.
- **Accounts and models**: sign in with Claude Code or Codex, or add an API key. Choose which account and model does which job, with a fallback order for when a quota runs out.
- **Isolation**: agent steps run in Docker containers of their own, with only the permissions declared for that step.
- **Library**: rules, examples and checks for 19 stacks, among them Next.js, NestJS, FastAPI, Vue, Rust, PostgreSQL and Playwright. It is in use as soon as YuCrew is installed. For each project you confirm which stacks apply on its **Project stacks** page, with **Confirm selection**.
- **Skills**: see which skill each step uses and why. You can also read the source and risks of a skill from a link and prepare it as a draft.
- **Ask Manager**: ask about your projects in plain language. Answers link to their sources, and it can only read.
- **Cost**: tokens per project, day and step, with daily limits you set.
- **System page**: the state, logs and disk use of the services in this installation.
- **Code map**: see how to [enable it and understand impact checks](docs/operations/code-map.md).

Hướng dẫn K32 bằng tiếng Việt: [thiết kế hệ thống, rà và duyệt, stack ngoài Library, ghi hiện trạng repo, sơ đồ và trần 10 skill](docs/operations/system-design.md). Hướng dẫn nêu giới hạn triển khai sơ đồ và phần chưa xác minh với model thật.

|                    Approvals                     |                   Skills                   |
| :----------------------------------------------: | :----------------------------------------: |
| ![The Approvals page](docs/images/approvals.png) | ![The Skills page](docs/images/skills.png) |

---

## How it works

```mermaid
flowchart LR
    A[Request] --> B[Plan]
    B --> C{You approve<br/>the plan}
    C --> D[Implement<br/>and verify<br/>each task]
    D --> E[Verify the<br/>whole change]
    E --> F[Browser check<br/>if the UI changed]
    F --> G[Security scan]
    G --> H[Review]
    H --> I[Draft<br/>pull request]
    I --> J{You approve<br/>the pull request}
```

Requests that need a design get a prototype and a third gate before any code is written. There are separate workflows for features, bug fixes, refactors, small changes, UI features and new projects; they are plain YAML in [`workflows/`](workflows/).

---

## Comparison

|                                         | Claude Code or Codex alone |              With YuCrew              |
| :-------------------------------------- | :------------------------: | :-----------------------------------: |
| Best for                                |   Quick edits, exploring   | Changes that need a plan and a review |
| Plan you approve before any code        |     If you ask for it      |  Every request that has a plan step   |
| Tests, security scan and review         |    If you ask for them     |         Steps of the workflow         |
| Several accounts, with a fallback order |             No             |                  Yes                  |
| Claude Code and Codex in one flow       |             No             |                  Yes                  |
| Log and result kept for each step       |      Session history       |         Per request and step          |
| Daily token limits                      |    Set by your provider    |     Per project and installation      |
| Setup                                   |          One CLI           |      Docker and a local console       |

For a one-line fix, the CLI on its own is quicker.

---

## Quick start

A new installation is **simulated**: the whole flow runs, but no model is called and nothing is sent to GitHub. You can try it without an account.

### Requirements

| Need          | Detail                                                                                           |
| ------------- | ------------------------------------------------------------------------------------------------ |
| System        | Ubuntu on amd64. Windows, WSL, ARM and macOS are not supported yet.                              |
| Docker        | Docker Engine with Compose 2.24 or newer. Your user must be able to run `docker` without `sudo`. |
| Tools         | Git and Bash. Python and Node are not needed on the host.                                        |
| Disk          | At least 5 GiB free before the first build.                                                      |
| Browser       | Any current browser on the same machine. The console listens on `127.0.0.1` only.                |
| For real work | Claude Code `2.1.319` or `2.1.332`, or Codex `0.167.0` or `0.171.0`, plus an account or API key. |

### 1. Install

Run it as your normal user, not as root. The first run builds the images, so it takes several minutes.

```bash
git clone https://github.com/QuyTran-3012/yucrew.git
cd yucrew
./yucrew install
```

It asks you to create the owner password, then prints the address of the console:

```text
https://console.yucrew.localhost:18443/login
```

### 2. Trust the certificate and keep the recovery file

YuCrew makes its own HTTPS certificate. Import this file into your browser's list of authorities:

```text
~/.local/share/yucrew/caddy/caddy/pki/authorities/local/root.crt
```

Copy `~/.local/share/yucrew/backups/owner-recovery` to a safe place away from this machine. You need it if you forget the password.

### 3. Check the installation

```bash
./yucrew doctor
```

Each line should say `ok`. Tools you have not set up show `optional`, which is fine in simulated mode. Now create a project, send a request and approve its plan to see how the pieces fit together.

<details>
<summary><b>Let your coding agent install it</b> (copy this prompt)</summary>

```text
Install YuCrew on this machine, in simulated mode.
1. Check that this is Ubuntu on amd64, that `docker compose version` is 2.24 or newer,
   that I can run `docker` without sudo, and that at least 5 GiB of disk is free. Stop and tell me if not.
2. Clone https://github.com/QuyTran-3012/yucrew.git and read its README.md.
3. Ask me to run `./yucrew install` myself in a terminal, because it asks for a password you must not see.
4. When I say it is done, run `./yucrew doctor` and explain anything that is not `ok` or `optional`.
5. Tell me the console address, and how to import the certificate and keep the recovery file.
Do not read anything in the `secrets` or `backups` folders, and do not enable real execution.
```

</details>

### 4. Switch to real work

<details>
<summary>Set up the tools, certify a CLI and enable it</summary>

1. Open `~/.local/share/yucrew/config` and add one `KEY=VALUE` per line. Paths must be absolute and must not contain a symlink.

   | Key                                         | Value                                                                                      |
   | ------------------------------------------- | ------------------------------------------------------------------------------------------ |
   | `YUCREW_CLAUDE_PATH` or `YUCREW_CODEX_PATH` | The CLI you want to use                                                                    |
   | `YUCREW_GITLEAKS_PATH`                      | Gitleaks. Without it the security step stops the request.                                  |
   | `YUCREW_SEMGREP_VENV`                       | Folder of the Python environment that holds Semgrep. Also needed by the security step.     |
   | `YUCREW_GITHUB`                             | `real`, to open real draft pull requests. The default, `simulated`, never contacts GitHub. |

   The [Docker guide](docs/operations/docker-install.md) lists the other keys, such as those for the browser check.

2. Switch to real execution:

   ```bash
   ./yucrew install --execution claude
   ```

   `claude` is the name of the real mode; it covers Codex too.

3. Certify the CLI. This tests the isolation with your copy of the CLI and a fake model, so it spends no tokens:

   ```bash
   ./yucrew certify claude
   ```

4. Read the conditions it shows, then enable it:

   ```bash
   ./yucrew enable claude
   ```

   For Codex, use `codex` in steps 3 and 4.

5. In the console, open **Accounts & models** to add an account, and **Cost** to set a daily limit.
6. Connect a GitHub repository and send a request. Merging stays off unless you turn it on; you merge the pull request on GitHub.

Certify again whenever the CLI changes. YuCrew refuses a version it has not checked.

</details>

---

## Commands

| Command                                   | What it does                                                      |
| ----------------------------------------- | ----------------------------------------------------------------- |
| `./yucrew install`                        | Installs, or repairs an existing installation. Keeps your data.   |
| `./yucrew adopt <old folder>`             | Moves an older installation into Docker. The old one is kept.     |
| `./yucrew start` / `stop` / `status`      | Starts, stops or lists the services.                              |
| `./yucrew logs [service]`                 | Shows the last 100 lines of a service.                            |
| `./yucrew doctor`                         | Checks Docker, disk space, permissions, ports and tools.          |
| `./yucrew backup` / `backups`             | Makes and verifies a backup, or lists the ones you have.          |
| `./yucrew restore <name>`                 | Replaces the current data with a backup, then stays paused.       |
| `./yucrew update`                         | Backs up, pulls the new version, builds and checks it.            |
| `./yucrew certify <cli>` / `enable <cli>` | Tests a CLI, then allows its use. `<cli>` is `claude` or `codex`. |
| `./yucrew admin …`                        | Runs an administration command.                                   |
| `./yucrew uninstall`                      | Removes the services and keeps the data.                          |

<details>
<summary>Update, back up and remove</summary>

`update` backs up first. If the new version fails its checks, it goes back to the old one, and anything written after that backup can be lost. A backup on the same disk does not help when the disk fails, so copy the `backups` folder elsewhere.

After a restore, check your data and then let work start again:

```bash
./yucrew admin service-resume
```

`./yucrew uninstall --delete-data <install-name>` deletes the data as well. This cannot be undone.

</details>

<details>
<summary>Ports, data folder and other settings chosen before the first install</summary>

Time zone, language, limits and most features are on the **Settings** page. These have to be chosen **before the first install**, as environment variables:

| Variable                    | Default                 | Meaning                                                           |
| --------------------------- | ----------------------- | ----------------------------------------------------------------- |
| `YUCREW_HOME`               | `~/.local/share/yucrew` | Where all data lives. Use a short absolute path without symlinks. |
| `YUCREW_INSTALL`            | random                  | Name of the installation.                                         |
| `YUCREW_CONSOLE_PORT`       | `18443`                 | Console, over HTTPS                                               |
| `YUCREW_API_PORT`           | `18100`                 | API                                                               |
| `YUCREW_WEB_PORT`           | `13100`                 | Web server behind the console                                     |
| `YUCREW_DB_PORT`            | `55432`                 | PostgreSQL                                                        |
| `YUCREW_PREVIEW_PORT`       | `18102`                 | Previews                                                          |
| `YUCREW_PREVIEW_HTTPS_PORT` | `18444`                 | Previews, over HTTPS                                              |

Every port listens on `127.0.0.1` only. If you changed `YUCREW_HOME`, set it again for every later command.

</details>

---

## Cost and limits

You pay your model provider directly, through your own account or API key. The default limits are 2,000,000 tokens a day per project and 4,000,000 for the whole installation. Lower them on the **Cost** page before your first real request.

Lowering a limit does not stop a step that is already running; new steps wait. If YuCrew cannot tell what a call used, it says **Unknown** instead of showing zero. More in [Cost and limits](docs/operations/cost-and-limits.md).

---

## Security and data

- **Docker access is close to root access.** The worker, preview and system services use the Docker socket. Install YuCrew only on a machine you control, and only point it at repositories you trust.
- **Agents run real commands** inside containers. The permissions of each step are in [`config/permissions.yaml`](config/permissions.yaml), and rules in a repository cannot widen them.
- **Your code goes to the model provider you choose.** Each step sends the parts of the repository it needs.
- **Your personal logins are not touched.** YuCrew does not read `~/.claude` or `~/.codex`. You sign in separately, and the CLI keeps that login in the YuCrew data folder.
- **Backups do not contain logins.** After a restore you sign in to your accounts again.

Found a security problem? Use **Report a vulnerability** on the Security tab instead of opening an issue.

---

## Troubleshooting

| You see                                 | Do this                                                                      |
| --------------------------------------- | ---------------------------------------------------------------------------- |
| The browser warns about the certificate | Import `root.crt` as in step 2 of the quick start, then restart the browser. |
| `home_permissions_fix_chmod_700`        | Run `chmod 700` on the data folder.                                          |
| `command_already_running`               | Another `./yucrew` command is still working. Wait for it to finish.          |
| `compose_version_requires_2_24`         | Update the Docker Compose plugin.                                            |
| `home_path_invalid` or `home_symlink`   | Choose an absolute path without spaces or symlinks for `YUCREW_HOME`.        |
| A port is already in use                | Before the first install, choose other ports in [Commands](#commands).       |
| An account needs a new sign-in          | Open **Accounts & models**, sign in again, then check the account.           |

For anything else, start with `./yucrew doctor` and `./yucrew logs worker`.

---

## What is not ready yet

- Windows (WSL2), macOS and ARM.
- **The Manager's automatic recovery.** It can retry, change the model or split a failed task by itself, but its permission tests are not finished. Until they are, turn off **The Manager fixes errors on its own** on the **Settings** page.
- **Changes made in the Agent Registry.** On a Docker installation you can prepare and check a draft, but not switch it on yet. That covers a skill added from a link, an edited prompt and another Library release. The built-in skills and the Library that ships with YuCrew work without this step.
- Moving an older, non-Docker installation to Docker with one command.
- The documentation in `docs/` is in Vietnamese only.
- No independent security review has been done.

---

## Project layout

| Folder                | Contents                                                       |
| --------------------- | -------------------------------------------------------------- |
| `yucrew`              | The install and operations command                             |
| `backend/`            | API, worker and database (Python 3.12, FastAPI, PostgreSQL 17) |
| `web/`                | Console (Next.js, React, TypeScript)                           |
| `workflows/`          | Steps and gates of each kind of request                        |
| `config/`, `prompts/` | Permissions, checks and stage prompts                          |
| `library/`, `skills/` | Stack rules and built-in skills                                |
| `deploy/`             | Docker images and Compose files                                |
| `docs/operations/`    | User and operations guides                                     |

You may still see `aegisflow` in package, container and label names. It is the project's earlier internal name.

---

## Contributing and licence

To work on the code, read [CONTRIBUTING.md](CONTRIBUTING.md).

YuCrew is licensed under [Apache-2.0](LICENSE); see [NOTICE](NOTICE). Bundled third-party skills keep their own licences in their folders.

YuCrew is not made or endorsed by Anthropic or OpenAI. Claude Code and Codex belong to their owners, and their terms apply when you use them here.
