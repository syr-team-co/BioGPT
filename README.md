# syrBioGPT

syrBioGPT (shown as **BioGPT** in the interface) is a local AI workbench for bioinformatics and biomedical data analysis. You describe a research question in plain language. An AI Specialist writes a task card you can review, and only after you confirm it does the Specialist run the analysis inside an isolated container. Results, code and every step are kept in the project folder, so a task can be inspected, rerun or resumed.

Current version: `0.1.2` · Intended use: one machine, trusted users, Docker deployment (Linux x86_64 or Windows with WSL2)

> **This is a vibe-coding project.** See [what that means](#about-vibe-coding) below.

---

## Contents

- [About vibe coding](#about-vibe-coding)
- [What it does](#what-it-does)
- [How a task runs](#how-a-task-runs)
- [Features](#features)
- [Supported models](#supported-models)
- [Quick start](#quick-start)
- [Configuration](#configuration)
- [Data, backups and security boundary](#data-backups-and-security-boundary)
- [Development and testing](#development-and-testing)
- [Troubleshooting](#troubleshooting)
- [Known limitations](#known-limitations)
- [Documentation](#documentation)

---

## About vibe coding

Almost none of this code was typed line by line by a person. A human states the requirements and sets the direction; AI coding assistants do the design, implementation, tests and documentation. Most commits are authored by an AI assistant.

What this means for you:

- **It changes quickly, and interfaces may change.** Read the commit history and `docs/` before upgrading, and back up first.
- **Quality rests on tests and real tasks.** The repository has more than two hundred pytest files, and important changes are tried on real tasks in an isolated environment before they go live. It has not had an independent code review or security audit.
- **Treat conclusions as drafts to be checked.** The platform verifies that the planned files were delivered. It does not judge whether a scientific conclusion is correct.
- **Documentation can lag behind the code.** Where they disagree, the code and the actual behaviour are right. Issues are welcome.

---

## What it does

- **Turns an analysis into a task you confirm.** The Specialist first submits a task card with plan steps, inputs and expected outputs. You can edit it directly or ask for changes in chat. Nothing runs until you press Run.
- **Does the work in an isolated environment.** Each Specialist has its own Docker container, where it runs Python, R and shell commands, installs dependencies, and produces tables, figures and reports.
- **Keeps a complete record.** Every run stores its plan version, tool calls, output files and any failure reason. Tasks can be rerun, stopped, and resumed from where they stopped.
- **Protects the original data.** During a run only the current run's output folder is writable. Raw inputs, earlier results and other tasks are read-only.
- **Lets you change models without changing the workflow.** Claude, ChatGPT, Gemini, DeepSeek, Qwen, GLM, Kimi and any OpenAI-compatible endpoint can be connected, verified in Settings and switched with one click.

---

## How a task runs

1. **Choose a project.** In Research Workspace, select or create a project folder and put your data in it.
2. **Describe the request.** Tell the Specialist what to analyse in Specialist Chat. During chat the Specialist can only take read-only looks at the data (Quick Exec); it cannot change files.
3. **Review the task card.** The Specialist submits a task card in the state "awaiting confirmation". Saving a card never starts execution.
4. **Confirm with Run.** The platform checks that the card and the input files are the ones you saw. If the card changed in the meantime, the start is refused and you confirm again.
5. **Execution and delivery.** The Specialist works in its container and writes the deliverables to `outputs/T0xx_<task name>/`.
6. **Review and continue.** Inspect the results and the tool-call record. Edit the plan and run again, or resume an interrupted run.

**Execution profile.** New tasks start with the `source-first` profile when the deployment is configured for it (see [Configuration](#configuration)). The run follows your original request and treats the plan as guidance; where the plan and the actual data disagree, the data and the original request win. Resume keeps the profile of the run it continues.

---

## Features

### Research Workspace (`/workerspace`)

The main workspace of a project.

- **Specialist Chat**: talk to the project's Specialists, make requests, discuss and revise plans.
- **Task cards (Task Units)**: number, title, plan steps, inputs, expected outputs, planned skills, explicit requirements and assumptions. Cards can be edited directly and keep a version history. Controls: Run, Run again, Resume, Stop. Tasks can be merged or moved to the trash.
- **Task dependency graph**: dependencies between tasks are derived from their inputs and outputs.
- **Project Map and goals**: the overall goal and the current focus of the project. You accept a milestone or return it for changes.
- **Console and Tool Calls**: every command a run executed, with its output and errors.
- **Results and file changes**: preview figures and tables, see which files each task produced and their history. Saves, renames and deletions are tracked, and deletions can be restored.
- **Team**: a project can have several Specialists, each with its own environment and context.

### Task Studio (`/studio`)

An isolated environment for editing an existing figure. Pick a figure from the project and ask the AI to change colours, labels or layout and export the result.

- Project data is mounted read-only. Only the Studio task's own `scripts/`, `outputs/` and `previews/` are writable.
- The container has no network access except a restricted proxy for downloading public packages.
- Every round of edits is recorded and can be undone, restored or stopped.
- The model must accept image input.

### Specialist Hub (`/specialists`)

Where reusable Specialists are managed.

- **Identity and rules**: each Specialist has its own role, working rules, tool notes and memory files.
- **Skills**: project-private skills and built-in platform skills. Create a skill draft by hand or download one from ClawHub.
- **Environment**: dependency manifests and exact versions are recorded. A working container can be saved as an environment version, upgraded and rolled back.
- **Manage Specialist**: ask it in chat to install packages, inspect its environment, or update its own notes.
- **Sync**: compare a project's Specialist instance with the central configuration and sync in either direction.

### Other pages

| Page | Path | Purpose |
| --- | --- | --- |
| Runtime | `/runtime` | Inspect the runtimes the platform manages for a project |
| Automation | `/automation` | Describe an analysis workflow, or upload a paper as PDF to reconstruct its workflow, edit it and save it as a project reference (needs extra configuration, see [Configuration](#configuration)) |
| Artifacts | `/artifacts` | File manager: folder tree, upload, preview |
| Settings | `/settings` | Models, network proxy, context budget, memory, runtime resources, skills, system update |

### Under the hood

- **Authoritative task and file records (MapCore)**: tasks, plans, runs, outputs and dependencies are stored in PostgreSQL, enabled per project.
- **Write boundary**: during execution a kernel-level sandbox restricts project writes to the current run folder. On a kernel that cannot enforce this, the run is refused rather than left unrestricted.
- **Run binding**: a run records the provider and model it started with. Changing the default model later does not affect a run in progress.
- **No silent fallback**: when a model call fails, the run reports the error and stops. It never switches to another model or provider on its own.

---

## Supported models

Models are added in **Settings → AI Models**: Add model → choose a connection → sign in or enter an API key → choose a model → **Verify and save** → **Set as default**.

Verification sends a few very small test requests and checks four things: authentication, chat, tool calls and image input. The first three must pass before a model can be saved. Saving never changes the current default.

### Connections

| Connection | Authentication | Example models |
| --- | --- | --- |
| Claude Code login | Official Claude Code sign-in (subscription account) | `claude-opus-5-5`, `sonnet` |
| OpenAI Codex OAuth | ChatGPT account sign-in | `gpt-6.1-sol` |
| OpenAI API | API key | `gpt-5-mini` |
| Claude API | Anthropic API key | `claude-haiku-5-5` |
| Google Gemini API | Google AI Studio API key | `gemini-3.5-flash-lite`, `gemini-3.8-flash` |
| OpenRouter | API key | `google/gemini-3.5-flash-lite`, `deepseek/deepseek-v4.1-flash`, `qwen/qwen3.8-flash` |
| DeepSeek | API key | `deepseek-flash` |
| SiliconFlow | API key | `Qwen/Qwen3.8-27B`, `deepseek-ai/DeepSeek-V4.1-Flash`, `zai-org/GLM-5.3-Flash` |
| Alibaba Cloud Bailian / Qwen | API key | `qwen3.8-flash`, `qwen3.7-plus` |
| Zhipu GLM | API key | `glm-5.3-flash` |
| Moonshot Kimi | API key | `kimi-k3` |
| Custom OpenAI-compatible API | API key and Base URL | Any model the endpoint offers |
| Azure OpenAI | API key, endpoint and API version | Your deployment name |

The model list in the dialog comes from the provider's own catalogue for your key. You can pick any entry or type a model ID.

### Choosing a model

- **Tool calling is required.** The platform relies on tool calls for the model to read files and run commands. A model without tool calling cannot be used.
- **Task Studio and any step that looks at figures need image input.** A text-only model can still be saved and used for ordinary tasks; it is marked "Image test failed".
- **Passing verification is not the same as being good at analysis.** Verification shows that the connection works. Multi-step analyses are demanding, and small models tend to use many more tool calls and can fail to finish. Use a provider's flagship model for real work, and try a new model on a small task first.
- **A run can make at most 50 tool calls.** When the limit is reached the run stops unfinished and can be resumed.
- **A custom endpoint needs its Base URL.** While it is blank the platform sends no request.
- **Errors say what went wrong.** An invalid key, missing credit, a model that is not enabled for the account and a rate limit are reported as different problems.
- **Provider limits apply.** Low account tiers at some providers allow only a few requests per minute, which slows long tasks or interrupts them.
- **Credentials stay in the local backend.** The interface shows only that a key is configured and never displays it. A connection can read its key from an environment variable instead.

Design details are in [`docs/model-providers.md`](docs/model-providers.md).

---

## Quick start

### Requirements

- Docker Engine or Docker Desktop (Linux containers) with Docker Compose.
- Git.
- Linux x86_64 or Windows with WSL2 is recommended. ARM hosts such as Apple Silicon are not verified.
- Access to a Docker registry, the Python, npm and R package sources, and the model services you plan to use. On a restricted network, configure a proxy for the Docker daemon first.

Python, Node, R, Conda, PostgreSQL and Redis do not need to be installed on the host.

### Deploy

```bash
git clone https://github.com/syr-team-co/BioGPT.git
cd BioGPT
bash deploy.sh
```

Windows PowerShell (Docker Desktop):

```powershell
.\deploy.ps1
```

`deploy` checks Docker, creates a missing `.env` and database credentials, builds the images, initialises the database and waits until every service is healthy. Existing settings, model authorisations, project results and Specialist environments are not overwritten. If a task is running, deployment stops instead of terminating it. The first build downloads dependencies and can be slow.

### Start

```bash
bash start.sh
```

```powershell
.\start.ps1
```

### Open

| Service | Address |
| --- | --- |
| Interface | http://localhost:3000 |
| Backend health check | http://localhost:5000/api/healthz |

Then open **Settings → AI Models**, add and verify a model, set it as default, and start your first project in Research Workspace.

Status, logs, stopping, upgrading and migration are covered in [`README_DEPLOY.md`](README_DEPLOY.md) (in Chinese).

---

## Configuration

Most settings are made in **Settings** in the interface, with no file to edit. `.env` holds deployment-level configuration only and is created from `.env.example` on first deployment.

| Setting | Where | Notes |
| --- | --- | --- |
| Models and keys | Settings → AI Models | Recommended. Keys are stored in the backend secret store under `instance/` |
| Network proxy | Settings → Network Proxy | Proxy for model requests and Specialist runtimes |
| Ports and images | `.env` | `BIOGPT_WEB_PORT`, `BIOGPT_API_PORT`, `BIOGPT_BACKEND_IMAGE` and others |
| Keys as environment variables | `.env` | For example `OPENAI_API_KEY`, `GEMINI_API_KEY`; choose "Environment variable" in a connection's advanced settings |
| Paper PDF workflow reconstruction | `.env` | Reading a PDF on the Automation page needs the `OPENROUTER_*` and `MARKER_*` settings |

### Execution profile (source-first)

These four variables decide which profile the interface proposes when you press Run. They affect newly started tasks only; existing tasks and Resume are not changed.

```env
BIOGPT_SOURCE_FIRST=1
BIOGPT_SOURCE_FAST_EXPERIMENT=1
BIOGPT_DEFAULT_EXECUTION_PROFILE=source-first-v1
BIOGPT_DEFAULT_SOURCE_FAST_OPTIONS=conditional_finish,first_tool_timing,warm_first_tool
```

Remove the last two lines (or all four) and recreate the backend container to return new tasks to the standard profile. A change to `.env` takes effect only when the backend container is recreated; a plain restart does not re-read it. See [`docs/source-first-run.md`](docs/source-first-run.md).

---

## Data, backups and security boundary

### What to back up

| Location | Contents |
| --- | --- |
| `files/` and each project folder, including its `.biolab/` | Raw data, results, project state |
| `instance/` | Settings, keys, sign-in files, Specialist configuration, database credentials |
| PostgreSQL volume `mapcore_pg_data` | Task, plan, run, output and dependency records |
| `exports/`, `chroma_db/` | Exported files and the vector store |
| Specialist environment images | Move them separately with `docker save` / `docker load` or a registry |

Copying the repository or `instance/` does not back up the database.

### Security boundary

- The target is a **single-machine workbench for trusted users**, not a multi-tenant service.
- The backend has access to the Docker socket. Do not expose it to the public internet without authentication, TLS and network access control.
- `.env` and `instance/` contain secrets and are excluded by `.gitignore`. Do not commit them, and do not share the full output of `docker compose config`.
- Do not put API keys in project files, chat messages or screenshots.

---

## Development and testing

```bash
# Backend tests (use the repository's virtual environment)
.venv/bin/python -m pytest
.venv/bin/python -m pytest tests/test_model_provider_settings.py

# Frontend build
cd front_archive && npm run build
```

After a frontend-only change, the build can be copied into the running container:

```bash
docker cp front_archive/dist/. syrbiogpt-frontend-1:/app/dist/
```

The backend loads the repository through a bind mount, so a code change takes effect when the backend container restarts. For changes to dependencies or images, run `deploy` again.

### Code layout

```text
backend/routes/                 HTTP endpoints
backend/services/aichat/        Task Studio
backend/services/biolab/        Specialist chat, tool-call loop, container runtime
backend/services/mapcore/       Authoritative records of tasks, plans, runs and files
backend/services/runtime/       Task execution, execution profiles, acceptance
backend/services/specialist/    Specialist configuration, skills, environment versions
backend/services/shared/        Model adapters, settings, proxy
front_archive/src/pages/        Frontend pages
scripts/                        Deployment and maintenance scripts
tests/                          pytest tests
docs/                           Design notes and guides
```

---

## Troubleshooting

**Docker permission denied** (`permission denied ... docker.sock`)
Open a new terminal or run `newgrp docker`. To check quickly: `sg docker -c 'docker ps'`.

**Image or dependency downloads time out**
Usually a network problem. Configure a proxy for the Docker daemon using your
own network settings; see [deployment requirements](README_DEPLOY.md).

**Model verification fails**
Read the reason in the message. For an invalid key, check that it is complete and belongs to this provider. Missing credit and a model that is not enabled are fixed in the provider's console. For a rate limit, try again later.

**A task starts as a standard run and shows a notice**
The task card does not meet the conditions of source-first (typical for cards created long ago), so the platform used the standard profile. Submit the full request again in chat to get a new card.

**A task stays at "awaiting confirmation"**
This is the normal state. Press Run on the task card.

**Chat shows "Call rejected (not awaiting approval)"**
During chat the Specialist tried a read-only look in a form that is not allowed, such as a command with a pipe or a redirect. The platform blocked it and nothing ran. No action is needed.

**A Specialist container does not start**
Check in order: the base services are healthy; the base image `biolab-base:latest` exists (`bash start.sh` rebuilds it); the environment image bound to that Specialist still exists.

---

## Known limitations

- Single-machine deployment with no user accounts or permission isolation.
- The interface is in English only.
- A project on a Windows drive (under `/mnt/...` in WSL) has slow file access, most noticeable in projects with many files.
- The first image build depends on your network.
- Specialist environments are Docker images and must be exported and imported separately when moving to another machine.
- Providers differ widely in tool-call reliability, context length and rate limits. Try a small task after switching models.
- The platform accepts delivered files; it does not validate scientific conclusions.

## License and public source release

This is a **source-available release for non-commercial research**, not an
unrestricted open-source release. Non-commercial research use and modification
are permitted under the [syrBioGPT Non-Commercial Research License](LICENSE).
**Commercial use requires prior written permission** from the applicable
copyright holders. Redistribution outside independent platform permissions
requires separate permission. Contact the repository maintainers for licensing.
Third-party components retain their own licenses; see
[Third-party notices](THIRD_PARTY_NOTICES.md).

This repository starts with a new source snapshot. Earlier private Git history,
local deployment notes, unpublished evaluation records, runtime settings,
credentials, chats, databases, project inputs/results, and Specialist images are
not included. Configure your own model connections and local environments after
deployment. Read the [security guidance](SECURITY.md) before use.

---

## Documentation

Some documents are written in Chinese.

| Document | Contents |
| --- | --- |
| [`README_DEPLOY.md`](README_DEPLOY.md) | Deployment, start, upgrade, backup and migration |
| [`docs/model-providers.md`](docs/model-providers.md) | Design of model connections and verification |
| [`docs/gemini_integration.md`](docs/gemini_integration.md) | Gemini integration |
| [`docs/codex_oauth_models.md`](docs/codex_oauth_models.md) | Codex sign-in and available models |
| [`docs/task_units.md`](docs/task_units.md) | Task cards, plans, runs and results |
| [`docs/source-first-run.md`](docs/source-first-run.md) | The source-first execution profile and the deployment default |
| [`docs/task-studio.md`](docs/task-studio.md) | Isolation and file boundaries of Task Studio |
| [`docs/specialist_runtime_environment.md`](docs/specialist_runtime_environment.md) | Specialist runtime environment and write boundary |
| [`docs/specialist_package_system_architecture.md`](docs/specialist_package_system_architecture.md) | Dependency manifests, environment versions and rollback |
| [`docs/specialist_skill_catalog.md`](docs/specialist_skill_catalog.md) | Skill catalogue and read receipts |
| [`docs/mapcore_architecture.md`](docs/mapcore_architecture.md) | Architecture of the authoritative task and file records |
| [`docs/project_file_changes.md`](docs/project_file_changes.md) | Tracking of project file changes |
| [`docs/page_naming.md`](docs/page_naming.md) | Page names and paths |
