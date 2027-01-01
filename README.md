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

- **Approval gates**: work stops for you at the plan, at the UI prototype when there is one, and at the pull request.
- **Accounts and models**: sign in with Claude Code or Codex, or add an API key. Choose which account and model does which job, with a fallback order for when a quota runs out.
- **Isolation**: agent steps run in Docker containers of their own, with only the permissions declared for that step.
- **Library**: rules, examples and checks for 19 stacks, among them Next.js, NestJS, FastAPI, Vue, Rust, PostgreSQL and Playwright. It is in use as soon as YuCrew is installed. For each project you confirm which stacks apply on its **Project stacks** page, with **Confirm selection**.
- **Skills**: see which skills each step uses and why. Selection follows the stage, stack, files and known facts, with at most 10 skills including dependencies. Lower-priority groups that do not fit are left out and shown under **Skills left out**; the step still runs. Some bundled skills are not attached to any stage. A skill from a link can be inspected and prepared as a draft.
- **Ask Manager**: ask about your projects in plain language. Answers link to their sources, and it can only read.
- **Cost**: tokens per project, day and step, with daily limits you set.
- **Docker & system**: service health, masked logs, disk use, permitted service actions and backups for this installation. Cleanup offers a preview and confirmation and only removes eligible resources belonging to this installation.
- **Code map and impact checks**: repository maps help find related code; verification checks affected callers and interfaces even without a map. See below for defaults and limits.
- **Manager recovery**: enabled by default, with retry limits. It can retry, change the model or split unfinished work within the approved scope and budget; it asks you when it needs a decision.

|                    Approvals                     |                   Skills                   |
| :----------------------------------------------: | :----------------------------------------: |
| ![The Approvals page](docs/images/approvals.png) | ![The Skills page](docs/images/skills.png) |

---

## How it works

```mermaid
flowchart LR
    A[Request] --> S[System design and review<br/>when needed]
    S --> B[Plan]
    B --> C{You approve<br/>the plan}
    C --> D[Implement<br/>and verify<br/>each task]
    D --> E[Verify the<br/>whole change]
    E --> F[Browser check<br/>if the UI changed]
    F --> G[Security scan]
    G --> H[Review]
    H --> I[Draft<br/>pull request]
    I --> J{You approve<br/>the pull request}
```

Requests that need UI design also get a prototype and a separate approval gate before implementation. There are separate workflows for features, bug fixes, refactors, small changes, UI features and new projects; they are plain YAML in [`workflows/`](workflows/).

For features, UI features and refactors, **System design** defaults to **Automatic**: data changes, API changes or a large change get a design of the changed parts. **Always design** requests one even for smaller work; **Skip** goes straight to planning on a repository with code. An empty repository needs a full design unless you use the quick template path. Bug fixes and small changes keep their shorter workflows and require existing code.

The design covers technologies and versions, components, connections, data, APIs, folders, decisions and assumptions. Full designs and large changes get a read-only **Design review**, preferring another CLI unless you assign the reviewer yourself. The page labels **Same AI type as designer** or **Not reviewed** when applicable. You approve the system design, review and plan together; changes invalidate that approval. **Return for changes** offers **Revise design** or **Revise plan only**.

**Architecture diagram** and **Data diagram** are rendered from the saved design with archify in an isolated container. Install and update try to build the renderer; if it is unavailable, busy or fails, the lists and tables remain available for approval. Diagrams do not call a model.

If a technology or version is outside the request's pinned Library, approval requires a choice: **Proceed and add later** records the missing rules for review; **Change to an available stack** returns to design; **Add to Library first** stops the request until it can be recreated and approved against a newer Library. The last option is locked on installations that cannot import Library content, including the standard Docker installation. A changed plan requires a new choice.

On a repository page, **Record current state** opens a separate request and costs tokens. It can write only missing documentation in `docs/architecture/current-state.md` and `docs/design-system.md`, preserving recognized equivalent documents. The server enforces that limit; source code, deletions, renames and symlinks are outside it. File and line citations are checked against the base commit; their meaning still needs review. After the pull request is merged, the default documents inform later requests.

Repository code maps are enabled by default; **Use code graph** toggles a repository's map and **Rebuild** requests a fresh one. **Settings → Add code graph to prompts** is off by default, capped at 1,500 tokens per stage, and excluded for repositories with fewer than 30 code files. The agent's map tool also needs a current map and a CLI certification covering it. Impact checks are on by default independently of prompt settings. Missing maps fall back to ordinary checks; partial results are marked incomplete and are not proof that a change is safe. Maps are rebuilt after restore rather than included in backups.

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

A new installation defaults to **simulated** execution and GitHub: no model is called and nothing is sent to GitHub. Repository creation, package installation and merging are off. You can try the workflow without an account.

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

YuCrew makes its own HTTPS certificate. Import `caddy/caddy/pki/authorities/local/root.crt` from the installation data folder into your browser's list of authorities.

Copy `backups/owner-recovery` from that folder to a safe place away from this machine. You need it if you forget the password.

### 3. Check the installation

```bash
./yucrew doctor
```

Each line should say `ok`. Tools you have not set up show `optional`, which is fine in simulated mode.

After login, the **First run guide** offers **Try it out** or **Set up for real work**. It walks through the recovery file, machine checks, run mode, CLI, GitHub project and first request. You can leave steps for **Later** and reopen it from **Settings → Open first run guide**. The trial path can create a sample project and send a simulated request.

For setup, use **Accounts & models** to check and enable a CLI and add accounts; **Assignments** to choose accounts and models for stages; **Settings → What really runs** to control real execution, GitHub, packages, repository creation and merging; and **Cost** for daily limits. **Settings → Report an error** lets you read, copy or save a masked diagnostic package; it sends nothing automatically.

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

1. Open `config` in the installation data folder and add one `KEY=VALUE` per line. Paths must be absolute and must not contain a symlink.

   | Key                                         | Value                                                                                  |
   | ------------------------------------------- | -------------------------------------------------------------------------------------- |
   | `YUCREW_CLAUDE_PATH` or `YUCREW_CODEX_PATH` | The CLI you want to use                                                                |
   | `YUCREW_GITLEAKS_PATH`                      | Gitleaks. Without it the security step stops the request.                              |
   | `YUCREW_SEMGREP_VENV`                       | Folder of the Python environment that holds Semgrep. Also needed by the security step. |

   The [Docker guide (Vietnamese)](docs/operations/docker-install.md) lists the other keys, such as those for the browser check.

2. Run `./yucrew install` again to apply the tool mounts, then certify and enable the CLI:

   ```bash
   ./yucrew certify claude
   ./yucrew enable claude
   ```

   For Codex, use `codex`. Certification runs your real CLI with a fake model and spends no model tokens. Enabling requires acceptance of the displayed terms and exceptions. You can also use **Check** on the CLI card in **Accounts & models**, then acknowledge the terms and exceptions and choose **Enable Claude Code** or **Enable Codex**.

3. Add an account in **Accounts & models**, check its models, choose assignments and set a daily limit on **Cost**.
4. In **Settings → What really runs**, enable **Run models** after confirming the costs and risks. Its backend mode is named `claude` and covers Codex too. Enable real **GitHub** for repository access and draft pull requests, and **Install packages** when the approved work needs dependencies. The page explains unmet prerequisites. Settings apply to the API immediately; the worker finishes active stages and restarts automatically.
5. Connect a repository or create one as below, then send a request. **Merge** stays off unless you enable it; otherwise merge on GitHub yourself.

After `./yucrew update`, check the CLI cards before real work. The update builds the certification image; it does not certify or enable a CLI for you. A changed binary or version needs certification again. After any successful certification, enable the CLI again before using it.

</details>

### 5. Create an app or connect existing code

Open **New project** and choose:

- **Create a new repository**: preview the Next.js + TypeScript template, check the GitHub destination and confirm **Create repository**. This needs real GitHub, **Create repositories** enabled and a **Repository creation token** saved in Settings. It creates an empty repository and a README seed first. Follow **Create the project**, save a repository-scoped token, **Connect the repository**, then **Clone the repository**. Leave **Design first (recommended)** selected and choose **Open the first request**: AI designs and reviews the app, you approve the design and plan, then YuCrew builds the scaffold. **Quick trial — skip design** uses a template plan that still needs approval. The scaffold matches the agreed preview; app-specific features need a later feature request. The first request only starts while the default branch still contains the untouched seed commit.
- **Existing repository**: enter the project name and GitHub HTTPS address, check access with a fine-grained token scoped to that repository (**Contents** and **Pull requests**, both **Read and write**), select the default branch and choose **Connect repository**. Classic tokens and SSH are not supported by this setup flow. In simulated GitHub mode, the token can be stored but no GitHub check or connection occurs; enable real GitHub and return to continue. Wait for a ready clone before sending work.

The creation token has broader permissions than a repository token; the Settings panel supports checking, replacing and removing it. Confirm the project's stacks with **Project stacks → Confirm selection** before real work.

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

On **Docker & system**, **Back up now** creates and verifies a backup; **Check again** verifies saved backups. The page shows backup dates, sizes, versions, check results and disk warnings. Data restore and password recovery remain terminal operations.

After a restore, work stays paused. Check restored data, reconnect accounts and reconcile unfinished GitHub operations. Complete the three checks on **Docker & system** and choose **Resume services**, or use:

```bash
./yucrew admin service-resume
```

If it reports `reconciliation_required`, review the affected pull requests on GitHub, then use `./yucrew admin service-resume --github-checked`.

`./yucrew uninstall --delete-data <install-name>` deletes the data as well. This cannot be undone.

</details>

<details>
<summary>Ports, data folder and other settings chosen before the first install</summary>

Time zone, language, limits and most features are on the **Settings** page. These have to be chosen **before the first install**, as environment variables:

| Variable                    | Default                    | Meaning                                                           |
| --------------------------- | -------------------------- | ----------------------------------------------------------------- |
| `YUCREW_HOME`               | user data folder, `yucrew` | Where all data lives. Use a short absolute path without symlinks. |
| `YUCREW_INSTALL`            | random                     | Name of the installation.                                         |
| `YUCREW_CONSOLE_PORT`       | `18443`                    | Console, over HTTPS                                               |
| `YUCREW_API_PORT`           | `18100`                    | API                                                               |
| `YUCREW_WEB_PORT`           | `13100`                    | Web server behind the console                                     |
| `YUCREW_DB_PORT`            | `55432`                    | PostgreSQL                                                        |
| `YUCREW_PREVIEW_PORT`       | `18102`                    | Previews                                                          |
| `YUCREW_PREVIEW_HTTPS_PORT` | `18444`                    | Previews, over HTTPS                                              |

Every port listens on `127.0.0.1` only. If you changed `YUCREW_HOME`, set it again for every later command.

</details>

---

## Cost and limits

You pay your model provider directly, through your own account or API key. The default limits are 2,000,000 tokens a day per project and 4,000,000 for the whole installation. Lower them on the **Cost** page before your first real request.

Lowering a limit does not stop a step that is already running; new steps wait. If YuCrew cannot tell what a call used, it says **Unknown** instead of showing zero. More in [Cost and limits (Vietnamese)](docs/operations/cost-and-limits.md).

---

## Security and data

- **Docker access is close to root access.** The worker, preview and system services use the Docker socket. Install YuCrew only on a machine you control, and only point it at repositories you trust.
- **Agents run real commands** inside containers. The permissions of each step are in [`config/permissions.yaml`](config/permissions.yaml), and rules in a repository cannot widen them.
- **Your code goes to the model provider you choose.** Each step sends the parts of the repository it needs.
- **Your personal logins are not touched.** YuCrew does not read your personal CLI login folders. You sign in separately, and the CLI keeps that login in the YuCrew data folder.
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
- **Changes made in the Agent Registry.** On a Docker installation you can prepare and check a draft, but not switch it on yet. That covers a skill added from a link, an edited prompt and another Library release. The built-in skills and the Library that ships with YuCrew work without this step.
- The operations guides are in Vietnamese; there are no English equivalents yet. [Installation](docs/operations/docker-install.md), [new projects](docs/operations/new-project.md), [system design](docs/operations/system-design.md), [code maps and impact checks](docs/operations/code-map.md) and [skills](docs/operations/agents.md) give more detail.
- Real-model design quality and token savings from the new skills have not been established. Offline tests do not prove those benefits, and new-project setup has not been validated against real GitHub.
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
