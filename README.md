# AgentHub 2.0

**[English](#english) · [Deutsch](#deutsch) · [中文](#中文)**

AgentHub coordinates Codex sessions, reviews, worktrees, approvals and cost tracking on one Windows machine. Claude Code, the Codex DeepSeek profile and Antigravity are optional.

The [visual workflow editor](docs/v2.0.md) connects Python, FreeCAD, Kratos and MATLAB jobs. Start with the [synthetic temperature example](examples/research/README.md) using Python alone, then compare runs and export results as CSV or JSON.

![AgentHub workflow editor with a FreeCAD section feeding Kratos and MATLAB](docs/images/studio-v2.png)

```
Claude Code ─┐                          ┌─> claude -p ...
Codex ───────┼─ MCP (HTTP) ─> AgentHub ─┼─> codex exec ...  (optional DeepSeek profile)
Antigravity ─┘   127.0.0.1:8765         └─> Antigravity: bridge sidecar opens a new chat
                    │
                    ├─ %AGENTHUB_HOME%\data\hub.db   (roles / results / timestamps, default D:\AgentHub)
                    └─ http://127.0.0.1:8765/        web console
```

---

<a id="english"></a>

## English

### What it does

- A single Codex installation can handle an entire project. AgentHub schedules roles, checks changes and records review decisions.
- Local data includes roles, task summaries, timing, costs, acceptance notes and ticket history. Messages clear on read and full call output clears on first retrieval. Check logs stay in the data folder.
- How agents should communicate, save tokens and keep their own notes is written in the skill [`skills/agenthub-protocol/SKILL.md`](skills/agenthub-protocol/SKILL.md).
- A built-in web console shows the active agents, their roles, a conversation timeline, call history, token use, plan limits, and each agent's model and reasoning effort.

### Install

Keep private projects outside this checkout or in the ignored top-level `research/` directory. The [examples](examples/research/) are public and tracked by Git. Store local configuration, logs and backups outside the checkout.

The code folder can live anywhere (for example `D:\Code\AgentHub`). The data folder is `AGENTHUB_HOME`, default `D:\AgentHub`; it holds `data\`, `logs\`, `work\` (git worktrees for tickets) and local config overrides `config\agents.json` and `config\rules.json`.

```powershell
git clone https://github.com/adkl1117/AgentHub.git D:\Code\AgentHub
cd D:\Code\AgentHub
powershell -ExecutionPolicy Bypass -File scripts\install.ps1
```

`install.ps1`:

- Finds a working Python 3.10+ (it skips the Microsoft Store `python` stub and also looks for Anaconda), creates `.venv` in the code folder and installs the dependencies. If none is found, pass `-Python <full path to python.exe>`.
- Creates `data\` and `logs\` in the data folder; the pip cache goes to `.cache\` there. To use another data folder, set `AGENTHUB_HOME` first or pass `-DataHome <path>`.
- Copies the skills into each tool's skills folder.
- Checks whether `claude`, `codex` and `agy` work. If only the desktop apps are installed, `bin\claude.cmd` and `bin\codex.cmd` call the CLI bundled with the desktop app, and `start.bat` appends `bin\` to `PATH`.
- Before the first Claude sub-agent run, start `claude` once in a terminal and type `/login`. The desktop app's sign-in is not shared with the CLI.

It does **not** change the tools' own config files.

### Start

Double-click `start.bat` in the code folder. It starts the server from the code folder's `.venv`, writes data to `AGENTHUB_HOME`, and opens <http://127.0.0.1:8765/> after a few seconds. If the server is already running, it only opens the console.

**Single instance.** On start the server takes an exclusive lock on `agenthub.lock` in `AGENTHUB_HOME\data` and writes the pid, Python, code folder and port to `agenthub.pid.json`. A second instance exits and tells you who is running. The port is also bound exclusively, so two processes on Windows can never share it. To check which instance you reach, open <http://127.0.0.1:8765/api/health> (the console header also shows pid and code folder) or look at the `hub` field returned by `hub_agents`.

### Connect the tools

| Tool | How |
|---|---|
| Codex | Copy the `[mcp_servers.agenthub]` section of [`codex-config.toml`](config/snippets/codex-config.toml) into `%USERPROFILE%\.codex\config.toml` once. The remaining integrations are optional. |
| Claude Code | [`config/snippets/claude-code.md`](config/snippets/claude-code.md): one `claude mcp add` command |
| Codex + DeepSeek | Append [`config/snippets/codex-config.toml`](config/snippets/codex-config.toml) to `%USERPROFILE%\.codex\config.toml` (skip the `[model_providers.deepseek]` part if you already have it), save [`codex-deepseek.config.toml`](config/snippets/codex-deepseek.config.toml) as `%USERPROFILE%\.codex\deepseek.config.toml`, and set `DEEPSEEK_API_KEY` |
| Antigravity | [`config/snippets/antigravity.md`](config/snippets/antigravity.md): merge into `%USERPROFILE%\.gemini\config\mcp_config.json`. The Windows build has no `agy` CLI, so to let other agents call it, install the "AgentHub bridge" sidecar and enable it in the Automations panel; the steps are in the same file |
| Claude desktop chat | Chat only speaks stdio, so use the proxy `agenthub.stdio_proxy`: merge `mcpServers` from [`config/snippets/claude-desktop.json`](config/snippets/claude-desktop.json) into `claude_desktop_config.json` (Store build: `%LOCALAPPDATA%\Claude-Data\claude_<id>\`), then fully quit and reopen the app. claude.ai on the web and cloud sessions cannot reach your machine |

### Leading a project with Codex

Follow the [lead workflow](skills/agenthub-lead/SKILL.md) in Codex.

- Start with one session for related tasks. Delegate independent changes with separate write scopes.
- **Codex (sub-agent)** writes code and tests. Default model `gpt-6.3-astra`, with reasoning effort `medium` for coding and `high` for read-only work (planning, research, review), set as `default_model` / `default_effort` / `default_effort_readonly` in `config/agents.json`; values passed to `hub_call` win.
- The `build_review` and `research_build_review` templates use Codex throughout. Automation opens a fresh read-only session for each review. The default `pr` rule waits for your approval before merging locally.
- To require a different platform for ticket reviews, configure a second reviewer platform and set `review_policy` to `cross_platform` in `config/rules.json`. Local overrides in `AGENTHUB_HOME\config` take precedence.

After installing the skills, ask Codex to run the workflow.

```
/agenthub-lead for <repo path>, do <one-line goal>
```

Note: if `D:\AgentHub\config\agents.json` exists, it **replaces** the code folder's `config/agents.json` completely. `hub.agents_file` in `hub_agents` shows which one is in effect.

### Several agents with separate duties

The skill [`skills/agenthub-project/SKILL.md`](skills/agenthub-project/SKILL.md) explains how to split duties. There are two ways:

- **Collaboration project** (one or more tools): AgentHub runs the roles in dependency order, in parallel where possible, and passes each role's conclusion on. A reviewer's "changes" sends the work back once; after that it is your call. Start it on the console page "Projects" or with `hub_project_start`. Templates are in `config/teams.json`.
- Preview a plan with `hub_project_preview`. Passing `policy={}` selects balanced scheduling at medium complexity, normally two independent roles at a time with a ceiling of three. Omitting `policy` preserves existing role settings. See [v0.6](docs/v0.6.md).
- Enable **Review each node** or set `policy.node_review=true` to require an independent, read-only Codex review one reasoning level higher (capped at xhigh). The author explains each acceptance or rejection. Only the reviewer can approve, within two rounds.
- [v0.7 project handoff](docs/v0.7.md) records decisions and artifact fingerprints, then checks them before resuming interrupted projects.
- [v1.0 portfolio](docs/v1.0.md) coordinates project priorities, resource budgets and local reports. See [engineering jobs](docs/v0.8.md), [parameter sweeps](docs/v0.9.md) and [backup and recovery](docs/backup.md).
- [v2.0 visual workflow studio](docs/v2.0.md) connects registered solvers, creates reviewed drafts from a prompt, runs complete graphs in batches and compares results.
- [v1.5 research guide](docs/v1.5.md) covers custom solvers, cross-tool workflows, convergence checks and reviewed Codex runs. Try the [four examples](examples/research/README.md).
- **Codex squad** (inside one Codex call): pass `team=[{name, responsibility, …}]` to `hub_call` and Codex spawns one internal sub-agent per role. They share the write access of the leading Codex agent, so no single role can be made read-only. Your own Codex config is not changed.

### The console

Open <http://127.0.0.1:8765/>. The left sidebar switches between "Needs you", "Projects", "Work streams", "Tickets", "Agents & messages" and "Release & push"; demo projects with a `play` entry also appear there. The interface is available in English and Chinese.

- **Command structure**: nested circles; an outer circle calls the inner ones.
- **Conversation**: shown like a chat. ▼ is an order from above, ▲ a report from below; filter by team. Message bodies are gone after reading, so only roles and result summaries remain.
- **Model and reasoning effort**: every agent and call shows a "model · effort" tag. Hover to see where it came from: reported by the CLI, requested at dispatch, platform default, backfilled from local session logs, or self-reported at `hub_register`. Claude's effort is read from its local session, Codex's from the CLI output (`effort_from` in `config/agents.json`), and Antigravity's model from its local chat database.
- **Tokens**: read from each tool's output and summed into today's usage. Claude reports `usage` in its JSON, Codex prints `tokens used` at the end. Antigravity calls through the bridge are not counted unless the sub-agent self-reports.
- **Saving tokens**: every new agent pays for its own fixed instructions and reads the files again, so one agent for several small related questions is cheapest. Single Codex calls switch off Codex's built-in sub-agent tools (`solo_args` in `config/agents.json`), and rework continues in the old session if it ended within 20 minutes (`resume_within_min`).
- **Limits**: DeepSeek balance via the official `/user/balance` API (needs `DEEPSEEK_API_KEY`); Claude 5-hour and weekly limits from the official status line (run `.venv\Scripts\python scripts\install_claude_statusline.py` once, see `config/snippets/claude-code.md`); Codex 5-hour and weekly limits via Codex's official interface. All refresh every minute. Antigravity has no official query API.

AgentHub never reads any tool's login tokens and never calls private APIs.

### MCP tools

| Tool | Purpose |
|---|---|
| `hub_register` | A lead agent registers and gets an `agent_id`; it may pass its `model` and `effort` |
| `hub_status` | Update status and a one-line note; also returns the unread count |
| `hub_agents` | Who is active, what they do, and which platforms can be called. `active_only=false` returns at most the last 50, including finished, failed and expired |
| `hub_send` / `hub_inbox` | Send and read messages; at most 2000 characters each, deleted after reading |
| `hub_ask` | Ask the parent (or you) a question and wait for the answer |
| `hub_call` | Start a sub-agent (`claude` / `codex` / `codex-deepseek` / `antigravity`); returns a `call_id` at once. For rework, pass `resume_call_id` to carry on in the finished call's session |
| `hub_result` | Get the result, optionally waiting up to `wait_sec` seconds |
| `hub_continue` / `hub_cancel` / `hub_calls` | Answer a sub-agent that is waiting for you (`waiting_for_parent`) so it carries on in the same session, cancel a call, list calls |
| `hub_project_start` / `hub_project` / `hub_project_retry` / `hub_project_cancel` | Start a collaboration project, follow it, retry unfinished roles, cancel it |
| `hub_project_preview` / `hub_quality` / `hub_acceptance` | Preview a schedule, inspect quality and costs, or record a decision on a completed call you dispatched directly. A quality decision does not approve a merge. |
| `hub_done` | A sub-agent reports what it finished (at most 500 characters); automation tickets also pass `outcome`; optional `tokens` self-report for bridge platforms |
| `hub_costs` | Cost of finished calls over `days` days (default 7) by platform and model; also in the console and at `GET /api/costs?days=7` |
| `hub_preflight` | Run a platform's preflight check |
| `hub_event` | Report an issue to the automation desk, which deduplicates, queues and dispatches it |

A registered agent that shows working/waiting/idle but has had no activity and no running call for 6 hours (`Settings.stale_agent_hours`, env `AGENTHUB_STALE_HOURS`) is marked `expired`. Calling `hub_register` or `hub_status` with the old id makes it active again.

### Automation tickets

From the top of the console you can submit feedback, a bug or a code change request. AgentHub deduplicates and queues it according to `config/rules.json` and assigns a suitable agent. Code changes are made in a separate git worktree, checked, reviewed by a different agent, and then wait in "Needs you". After you approve the merge it is merged into the local main branch and re-checked; you can then tag a release with one click and push to GitHub by pressing "Push to cloud" twice. <http://127.0.0.1:8765/flow> shows each ticket as a pipeline with its content, progress and who handled each step. Details: [docs/automation.md](docs/automation.md).

### Safe defaults

- **Local only**: the server binds to `127.0.0.1`. If `AGENTHUB_TOKEN` is set, `/mcp` requires an `Authorization: Bearer` header.
- **Sub-agents are read-only by default; write access is approved one by one**: when a lead calls with `write=true`, the request appears under "Needs you" with caller, callee, role, task and folder, and you choose "Allow write", "Run read-only" or "Deny". Undecided requests are cancelled after 30 minutes. `AGENTHUB_ALLOW_WRITE=1` makes write the global default. Automation tickets get write access from `rules.json`.
  - **Grants**: choose "Allow & grant" on a request (1/4/8/24 hours, for the folder or up to two levels above it) or create one under "Manual grant"; writes by that platform in that folder are then allowed without asking (`write_decision` is `grant:<id>`). Grants can be revoked and expire on their own. Only the console can create grants; agents have no tool for it.
  - **Autopilot**: at the top of "Needs you" you can turn on autopilot for 1–24 hours (the API allows up to 72) and pick which requests it approves: write requests (allowed once, no lasting grant), merge approvals (tickets that passed checks and review are merged into the local main branch; if the post-merge check fails the merge is reverted automatically), and one automatic retry of a failed ticket (only when it ran out of retries or budget, hit an internal error, or the agent changed nothing; another platform is used if available). Requests already waiting are handled too. Release, push, closing, sending back, converting to a code change, anything an agent explicitly asks you to judge, and failed merges always stay with you. Manual approval returns when the time is up or when you press "End autopilot". State lives in `data/autopilot.json` and survives a restart while still valid. Every automatic decision is logged; calls show `write_decision` `autopilot`, ticket steps show "Autopilot", and the sidebar shows "Autopilot on · time left".
  - **Write scope**: `write_paths` in `hub_call` lists the files/folders that may change (default: the whole `cwd`). The write scopes of calls running at the same time must not overlap. When a call ends in a git repo, `git status` is compared and changes outside the scope are recorded as `scope_violations`, flagged in the summary and reported to the parent; nothing is rolled back. Outside git this check is skipped.
  - **Protected folders** (optional, off by default): a separate check that also works outside git. List the folders to watch in `AGENTHUB_HOME\config\scope.json` (example: [`config/scope.example.json`](config/scope.example.json)). When a command-line write call's `cwd` equals `root`, AgentHub records file sizes and modification times in those folders before and after the run and returns a `scope_report`: changes inside `write_paths`, changes that may belong to a parallel call, and changes outside the scope. It only reports: nothing is blocked or rolled back. It does not see folders that are not listed or edits that leave size and modification time unchanged, and it cannot tell who made a change. If a folder cannot be read completely the report says `complete: false`. Delete the file to turn the check off.
- **Call limits** allow two levels of calls and up to five concurrent CLI processes by default. Use `--max-concurrent 1` through `5` to set the limit. The default timeout is ten minutes per call.
- **Settings**: these limits live in `Settings` in `agenthub/config.py`. `AGENTHUB_HOME` is the data folder (default `D:\AgentHub`), `AGENTHUB_PORT` the port (default 8765).

### Command-line flags to verify

How each platform is started is defined in [`config/agents.json`](config/agents.json). If a flag is wrong, change only this file. Codex's `--sandbox`, `--output-last-message` and reading the task from stdin with `-` were checked against `codex exec --help` of codex-cli 0.171. An old `codex.exe` may remain in `%LOCALAPPDATA%\OpenAI\Codex\bin` and fails on the newer desktop app's `config.toml`; keep it off `PATH`.

### Collaboration demo: Star Courier

`demo/star-courier` is the skeleton of an original small game (playable but bare); its interface is in `CONTRACT.md`. Running

```powershell
.venv\Scripts\python scripts\demo_collab.py
```

copies it into a repo under the data folder (default `D:\AgentHub\demo\star-courier`), adds it to the local rules and submits 4 tickets: engine to Claude Code, art and UI to Codex, levels to Codex·DeepSeek. Each is built on its own branch, checked, reviewed by another agent and merged once it passes; then Claude integrates and polishes. Watch it under "Work streams" and play it under "Demo projects". Without DeepSeek, add `--assign levels=codex`. For Codex alone, pass `--assign engine=codex --assign levels=codex --assign polish=codex`.

### Development

```bash
pip install -e ".[test]"
pytest -q
```

Tests use `tests/fake_agent.py` to simulate sub-agents, so none of the three tools need to be installed.

---

<a id="deutsch"></a>

## Deutsch

### Was es macht

- Codex allein genügt. AgentHub verteilt Aufgaben, prüft Änderungen und dokumentiert die Ergebnisse. Claude Code, das DeepSeek-Profil und Antigravity sind optional.
- Rollen, Zusammenfassungen, Zeiten, Kosten, Abnahmen und Ticketverläufe werden lokal gespeichert. Nachrichten werden nach dem Lesen gelöscht, vollständige Ausgaben nach dem ersten Abruf. Prüfprotokolle bleiben im Datenordner.
- Wie Agenten kommunizieren, Tokens sparen und eigene Notizen führen, steht im Skill [`skills/agenthub-protocol/SKILL.md`](skills/agenthub-protocol/SKILL.md).
- Eine eingebaute Web-Konsole zeigt aktive Agenten, Rollen, einen Gesprächsverlauf, die Aufrufhistorie, Token-Verbrauch, Kontingente sowie Modell und Denkstufe jedes Agenten.

### Installation

Speichern Sie private Projekte außerhalb des Repositories oder im von Git ignorierten Ordner `research/` auf der obersten Ebene. Die [Beispiele](examples/research/) sind öffentlich und versioniert. Bewahren Sie lokale Konfigurationen, Protokolle und Sicherungen außerhalb des Repositories auf.

Der Code-Ordner kann beliebig liegen (z. B. `D:\Code\AgentHub`). Der Datenordner ist `AGENTHUB_HOME`, standardmäßig `D:\AgentHub`; dort liegen `data\`, `logs\`, `work\` (Git-Worktrees für Tickets) und lokale Konfigurationsüberschreibungen `config\agents.json` und `config\rules.json`.

```powershell
git clone https://github.com/adkl1117/AgentHub.git D:\Code\AgentHub
cd D:\Code\AgentHub
powershell -ExecutionPolicy Bypass -File scripts\install.ps1
```

`install.ps1`:

- Sucht ein funktionierendes Python 3.10+ (überspringt den `python`-Platzhalter aus dem Microsoft Store und findet auch Anaconda), legt `.venv` im Code-Ordner an und installiert die Abhängigkeiten. Wird keins gefunden, `-Python <vollständiger Pfad zu python.exe>` angeben.
- Legt `data\` und `logs\` im Datenordner an; der pip-Cache kommt nach `.cache\`. Für einen anderen Datenordner vorher `AGENTHUB_HOME` setzen oder `-DataHome <Pfad>` angeben.
- Kopiert die Skills in den Skill-Ordner jedes Werkzeugs.
- Prüft, ob `claude`, `codex` und `agy` funktionieren. Sind nur die Desktop-Apps installiert, rufen `bin\claude.cmd` und `bin\codex.cmd` die mitgelieferte CLI auf, und `start.bat` hängt `bin\` an `PATH` an.
- Vor dem ersten Claude-Sub-Agenten einmal `claude` im Terminal starten und `/login` eingeben. Die Anmeldung der Desktop-App gilt nicht für die CLI.

Die Konfigurationsdateien der Werkzeuge selbst werden **nicht** verändert.

### Starten

`start.bat` im Code-Ordner doppelklicken. Der Server läuft aus dem `.venv` des Code-Ordners, schreibt Daten nach `AGENTHUB_HOME` und öffnet nach einigen Sekunden <http://127.0.0.1:8765/>. Läuft der Server schon, wird nur die Konsole geöffnet.

**Nur eine Instanz.** Beim Start sperrt der Server `agenthub.lock` in `AGENTHUB_HOME\data` exklusiv und schreibt PID, Python, Code-Ordner und Port nach `agenthub.pid.json`. Eine zweite Instanz beendet sich und nennt die laufende. Auch der Port wird exklusiv gebunden. Welche Instanz antwortet, zeigt <http://127.0.0.1:8765/api/health> (auch im Konsolenkopf) oder das Feld `hub` von `hub_agents`.

### Werkzeuge anbinden

| Werkzeug | Vorgehen |
|---|---|
| Codex | Den Abschnitt `[mcp_servers.agenthub]` aus [`codex-config.toml`](config/snippets/codex-config.toml) einmal in `%USERPROFILE%\.codex\config.toml` einfügen. Alle weiteren Anbindungen sind optional. |
| Claude Code | [`config/snippets/claude-code.md`](config/snippets/claude-code.md): ein `claude mcp add`-Befehl |
| Codex + DeepSeek | [`config/snippets/codex-config.toml`](config/snippets/codex-config.toml) an `%USERPROFILE%\.codex\config.toml` anhängen (den Teil `[model_providers.deepseek]` überspringen, falls vorhanden), [`codex-deepseek.config.toml`](config/snippets/codex-deepseek.config.toml) als `%USERPROFILE%\.codex\deepseek.config.toml` speichern und `DEEPSEEK_API_KEY` setzen |
| Antigravity | [`config/snippets/antigravity.md`](config/snippets/antigravity.md): in `%USERPROFILE%\.gemini\config\mcp_config.json` einfügen. Die Windows-Version hat keine `agy`-CLI; damit andere Agenten sie aufrufen können, den Sidecar „AgentHub-Bridge“ installieren und im Automations-Panel aktivieren (Schritte in derselben Datei) |
| Claude-Desktop-Chat | Der Chat spricht nur stdio, daher den Proxy `agenthub.stdio_proxy` nutzen: `mcpServers` aus [`config/snippets/claude-desktop.json`](config/snippets/claude-desktop.json) in `claude_desktop_config.json` übernehmen (Store-Version: `%LOCALAPPDATA%\Claude-Data\claude_<id>\`), dann die App ganz beenden und neu öffnen. claude.ai im Web und Cloud-Sitzungen erreichen den eigenen Rechner nicht |

### Projekte mit Codex leiten

Der [Skill für die Projektleitung](skills/agenthub-lead/SKILL.md) beschreibt den Ablauf.

- Zusammenhängende Aufgaben in einer Sitzung bearbeiten. Für unabhängige Änderungen getrennte Schreibbereiche festlegen.
- **Codex (Sub-Agent)** schreibt Code und Tests. Standardmodell `gpt-6.3-astra`, Denkstufe `medium` beim Programmieren und `high` bei reinen Leseaufgaben (Planung, Recherche, Review), festgelegt als `default_model` / `default_effort` / `default_effort_readonly` in `config/agents.json`; Werte aus `hub_call` haben Vorrang.
- `build_review` und `research_build_review` nutzen durchgehend Codex. Automatisierte Tickets starten für jedes Review eine neue Sitzung mit Leserechten. Die Standardregel `pr` wartet vor dem lokalen Merge auf Ihre Freigabe.
- Für Reviews auf einer anderen Plattform in `config/rules.json` eine zweite Plattform eintragen und `review_policy` auf `cross_platform` setzen. Lokale Dateien in `AGENTHUB_HOME\config` haben Vorrang.

Nach der Installation der Skills in Codex starten.

```
/agenthub-lead für <Repo-Pfad>: <Ziel in einem Satz>
```

Hinweis: Existiert `D:\AgentHub\config\agents.json`, **ersetzt** sie `config/agents.json` im Code-Ordner vollständig. `hub.agents_file` in `hub_agents` zeigt, welche gilt.

### Mehrere Agenten mit eigenen Aufgaben

Der Skill [`skills/agenthub-project/SKILL.md`](skills/agenthub-project/SKILL.md) erklärt, wie man Aufgaben aufteilt. Es gibt zwei Wege:

- **Gemeinschaftsprojekt** (mit einem oder mehreren Werkzeugen): AgentHub startet die Rollen nach ihren Abhängigkeiten, wo möglich parallel, und reicht die Ergebnisse weiter. Verlangt der Prüfer Änderungen, geht die Arbeit einmal zurück; danach entscheiden Sie. Start auf der Konsolenseite „Projects“ oder mit `hub_project_start`. Vorlagen stehen in `config/teams.json`.
- `hub_project_preview` zeigt den Plan vor dem Start. Mit `policy={}` plant AgentHub im Modus `balanced` bei mittlerer Komplexität üblicherweise zwei unabhängige Rollen gleichzeitig, höchstens drei. Ohne `policy` bleiben die bisherigen Rolleneinstellungen erhalten. Siehe [v0.6](docs/v0.6.md).
- Mit **Review each node** oder `policy.node_review=true` prüft ein unabhängiger Codex-Agent jede Abgabe mit einer höheren Denkstufe (maximal xhigh) und nur mit Lesezugriff. Der ausführende Agent begründet jede Annahme oder Ablehnung. Nur der Prüfer kann die Abgabe innerhalb von zwei Runden freigeben.
- [Projektübergabe ab v0.7](docs/v0.7.md) speichert Entscheidungen und Dateiprüfsummen und prüft die Ergebnisse vor der Wiederaufnahme.
- [Projektübersicht ab v1.0](docs/v1.0.md) mit Prioritäten, Budgets und lokalen Berichten. Siehe [Berechnungen](docs/v0.8.md), [Parameterstudien](docs/v0.9.md) und [Datensicherung](docs/backup.md).
- [Visueller Workflow-Editor ab v2.0](docs/v2.0.md) für eigene Rechenprogramme, geprüfte Entwürfe, Iterationen, Parameterstudien und Ergebnisvergleiche.
- [Forschungsfunktionen ab v1.5](docs/v1.5.md) mit eigenen Rechenprogrammen, mehrstufigen Abläufen, Konvergenzprüfung und geprüften Codex-Vorschlägen. Dazu gibt es [vier Beispiele](examples/research/README.md).
- **Codex-Team** (innerhalb eines Codex-Aufrufs): `team=[{name, responsibility, …}]` an `hub_call` übergeben, und Codex startet je Rolle einen internen Sub-Agenten. Alle teilen sich die Schreibrechte des leitenden Codex-Agenten; eine einzelne Rolle lässt sich nicht auf Nur-Lesen setzen. Ihre eigene Codex-Konfiguration bleibt unverändert.

### Die Konsole

<http://127.0.0.1:8765/> öffnen. Die linke Seitenleiste wechselt zwischen „Needs you“, „Projects“, „Work streams“, „Tickets“, „Agents & messages“ und „Release & push“; Demo-Projekte mit `play`-Eintrag erscheinen dort ebenfalls. Die Oberfläche gibt es auf Englisch und Chinesisch; Schaltflächen werden hier mit ihren englischen Namen genannt.

- **Befehlsstruktur**: verschachtelte Kreise; ein äußerer Kreis ruft die inneren auf.
- **Gespräche**: wie ein Chat. ▼ ist eine Anweisung von oben, ▲ ein Bericht nach oben; nach Team filterbar. Nachrichtentexte sind nach dem Lesen gelöscht, sichtbar bleiben Rollen und Ergebniszusammenfassungen.
- **Modell und Denkstufe**: Jeder Agent und jeder Aufruf trägt ein Etikett „Modell · Denkstufe“. Beim Überfahren steht die Quelle: von der CLI gemeldet, beim Aufruf angegeben, Plattform-Standard, aus lokalen Sitzungsprotokollen nachgetragen oder bei `hub_register` selbst angegeben. Claudes Denkstufe kommt aus der lokalen Sitzung, die von Codex aus der CLI-Ausgabe (`effort_from` in `config/agents.json`), das Modell von Antigravity aus dessen lokaler Chat-Datenbank.
- **Tokens**: aus der Ausgabe jedes Werkzeugs gelesen und zum Tagesverbrauch summiert. Claude meldet `usage` im JSON, Codex gibt am Ende `tokens used` aus. Antigravity-Aufrufe über die Bridge werden nur gezählt, wenn der Sub-Agent selbst meldet.
- **Tokens sparen**: Jeder neue Agent bezahlt seine festen Anweisungen und liest die Dateien erneut; für mehrere kleine, verwandte Fragen ist ein einziger Agent am günstigsten. Einzelne Codex-Aufrufe schalten die eingebauten Sub-Agent-Werkzeuge von Codex ab (`solo_args` in `config/agents.json`), und Nacharbeit läuft in der alten Sitzung weiter, wenn diese vor höchstens 20 Minuten endete (`resume_within_min`).
- **Kontingente**: DeepSeek-Guthaben über die offizielle API `/user/balance` (braucht `DEEPSEEK_API_KEY`); Claudes 5-Stunden- und Wochenlimit aus der offiziellen Statuszeile (einmal `.venv\Scripts\python scripts\install_claude_statusline.py` ausführen, siehe `config/snippets/claude-code.md`); Codex' 5-Stunden- und Wochenlimit über die offizielle Codex-Schnittstelle. Alles wird jede Minute aktualisiert. Für Antigravity gibt es keine offizielle Abfrage.

AgentHub liest niemals Anmelde-Tokens der Werkzeuge und ruft keine nicht-öffentlichen APIs auf.

### MCP-Werkzeuge

| Werkzeug | Zweck |
|---|---|
| `hub_register` | Ein Leit-Agent meldet sich an und erhält eine `agent_id`; optional mit `model` und `effort` |
| `hub_status` | Status und Notiz in einem Satz aktualisieren; liefert auch die Zahl ungelesener Nachrichten |
| `hub_agents` | Wer aktiv ist, was er tut und welche Plattformen aufrufbar sind. `active_only=false` liefert höchstens die letzten 50, auch beendete, fehlgeschlagene und abgelaufene |
| `hub_send` / `hub_inbox` | Nachrichten senden und lesen; je höchstens 2000 Zeichen, nach dem Lesen gelöscht |
| `hub_ask` | Dem Auftraggeber (oder dir) eine Frage stellen und auf die Antwort warten |
| `hub_call` | Einen Sub-Agenten starten (`claude` / `codex` / `codex-deepseek` / `antigravity`); liefert sofort eine `call_id`. Für Nacharbeit `resume_call_id` angeben, dann geht es in der Sitzung des beendeten Aufrufs weiter |
| `hub_result` | Ergebnis abrufen, optional bis zu `wait_sec` Sekunden warten |
| `hub_continue` / `hub_cancel` / `hub_calls` | Einem wartenden Sub-Agenten (`waiting_for_parent`) antworten, damit er in derselben Sitzung weiterarbeitet, einen Aufruf abbrechen, Aufrufe auflisten |
| `hub_project_start` / `hub_project` / `hub_project_retry` / `hub_project_cancel` | Gemeinschaftsprojekt starten, verfolgen, offene Rollen wiederholen, abbrechen |
| `hub_project_preview` / `hub_quality` / `hub_acceptance` | Zeitplan anzeigen, Qualität und Kosten vergleichen oder eine selbst beauftragte, abgeschlossene Arbeit bewerten. Die Bewertung erteilt keine Merge-Freigabe. |
| `hub_done` | Ein Sub-Agent meldet, was er erledigt hat (höchstens 500 Zeichen); Automatisierungs-Tickets geben zusätzlich `outcome` an; optional selbst gemeldete `tokens` für Bridge-Plattformen |
| `hub_costs` | Kosten beendeter Aufrufe der letzten `days` Tage (Standard 7) nach Plattform und Modell; auch in der Konsole und unter `GET /api/costs?days=7` |
| `hub_preflight` | Die Vorabprüfung einer Plattform ausführen |
| `hub_event` | Ein Problem an die Automatisierungszentrale melden, die es dedupliziert, einreiht und verteilt |

Ein angemeldeter Agent mit Status working/waiting/idle, der 6 Stunden lang (`Settings.stale_agent_hours`, Umgebungsvariable `AGENTHUB_STALE_HOURS`) keine Aktivität und keinen laufenden Aufruf hatte, wird als `expired` markiert. `hub_register` oder `hub_status` mit der alten ID macht ihn wieder aktiv.

### Automatisierungs-Tickets

Oben in der Konsole lassen sich Feedback, Fehler oder Änderungswünsche einreichen. AgentHub dedupliziert und reiht sie nach `config/rules.json` ein und weist einen passenden Agenten zu. Code-Änderungen entstehen in einem eigenen Git-Worktree, werden geprüft, von einem anderen Agenten begutachtet und warten dann unter „Needs you“. Nach deiner Freigabe wird in den lokalen Hauptzweig gemergt und erneut geprüft; danach lässt sich mit einem Klick ein Release taggen, und zweimal „Push to cloud“ schiebt es zu GitHub. <http://127.0.0.1:8765/flow> zeigt jedes Ticket als Pipeline mit Inhalt, Fortschritt und Bearbeiter jedes Schritts. Details: [docs/automation.md](docs/automation.md).

### Sichere Voreinstellungen

- **Nur lokal**: Der Server bindet an `127.0.0.1`. Ist `AGENTHUB_TOKEN` gesetzt, verlangt `/mcp` einen Header `Authorization: Bearer`.
- **Sub-Agenten sind standardmäßig schreibgeschützt; Schreibrechte werden einzeln freigegeben**: Ruft ein Leit-Agent mit `write=true` auf, erscheint die Anfrage unter „Needs you“ mit Aufrufer, Aufgerufenem, Rolle, Aufgabe und Ordner, und du wählst „Allow write“, „Run read-only“ oder „Deny“. Unentschiedene Anfragen verfallen nach 30 Minuten. `AGENTHUB_ALLOW_WRITE=1` macht Schreiben zum globalen Standard. Automatisierungs-Tickets erhalten Schreibrechte laut `rules.json`.
  - **Freigaben**: Auf einer Anfrage „Allow & grant“ wählen (1/4/8/24 Stunden, für den Ordner oder bis zu zwei Ebenen darüber) oder unter „Manual grant“ anlegen; Schreibzugriffe dieser Plattform in diesem Ordner laufen dann ohne Rückfrage (`write_decision` ist `grant:<id>`). Freigaben lassen sich widerrufen und laufen von selbst ab. Nur die Konsole kann Freigaben anlegen; Agenten haben dafür kein Werkzeug.
  - **Autopilot**: Oben unter „Needs you“ lässt sich der Autopilot für 1–24 Stunden einschalten (über die API bis 72) und festlegen, was er freigibt: Schreibanfragen (einmalig erlaubt, keine dauerhafte Freigabe), Merge-Freigaben (Tickets mit bestandener Prüfung und Begutachtung werden in den lokalen Hauptzweig gemergt; scheitert die Prüfung danach, wird der Merge automatisch rückgängig gemacht) und ein automatischer Wiederholungsversuch für fehlgeschlagene Tickets (nur bei ausgeschöpften Versuchen oder Budget, internem Fehler oder wenn der Agent nichts geändert hat; wenn möglich mit einer anderen Plattform). Bereits wartende Anfragen werden mitbehandelt. Release, Push, Abschließen, Zurückschicken, Umwandeln in eine Code-Änderung, alles, was ein Agent ausdrücklich dir vorlegt, und fehlgeschlagene Merges bleiben immer bei dir. Nach Ablauf oder mit „End autopilot“ gilt wieder die manuelle Freigabe. Der Zustand liegt in `data/autopilot.json` und überdauert einen Neustart, solange er gültig ist. Jede automatische Entscheidung wird protokolliert; Aufrufe zeigen `write_decision` `autopilot`, Ticket-Schritte „Autopilot“, die Seitenleiste „Autopilot on“ mit Restzeit.
  - **Schreibbereich**: `write_paths` in `hub_call` nennt die änderbaren Dateien/Ordner (Standard: das ganze `cwd`). Die Schreibbereiche gleichzeitig laufender Aufrufe dürfen sich nicht überschneiden. Endet ein Aufruf in einem Git-Repo, wird `git status` verglichen; Änderungen außerhalb des Bereichs werden als `scope_violations` erfasst, in der Zusammenfassung markiert und dem Auftraggeber gemeldet, aber nicht zurückgerollt. Außerhalb von Git entfällt diese Prüfung.
  - **Geschützte Ordner** (optional, standardmäßig aus): eine eigene Prüfung, die auch außerhalb von Git funktioniert. Die zu überwachenden Ordner stehen in `AGENTHUB_HOME\config\scope.json` (Beispiel: [`config/scope.example.json`](config/scope.example.json)). Entspricht das `cwd` eines schreibenden Kommandozeilen-Aufrufs genau `root`, hält AgentHub vor und nach dem Lauf Größe und Änderungszeit der Dateien in diesen Ordnern fest und liefert einen `scope_report`: Änderungen innerhalb von `write_paths`, Änderungen, die zu einem parallelen Aufruf gehören können, und Änderungen außerhalb des Bereichs. Es wird nur gemeldet, nichts blockiert oder zurückgerollt. Ordner, die nicht in der Liste stehen, werden nicht geprüft. Bleiben Dateigröße und Änderungszeit unverändert, werden inhaltliche Änderungen nicht erkannt. Wer etwas geändert hat, lässt sich nicht feststellen. Lässt sich ein Ordner nicht vollständig lesen, steht im Bericht `complete: false`. Zum Abschalten die Datei löschen.
- **Aufrufgrenzen** sind zwei Ebenen und standardmäßig höchstens fünf gleichzeitige CLI-Prozesse. Die Grenze lässt sich mit `--max-concurrent` auf 1 bis 5 setzen. Pro Aufruf gelten standardmäßig zehn Minuten.
- **Einstellungen**: Diese Grenzen stehen in `Settings` in `agenthub/config.py`. `AGENTHUB_HOME` ist der Datenordner (Standard `D:\AgentHub`), `AGENTHUB_PORT` der Port (Standard 8765).

### Zu prüfende Kommandozeilen-Parameter

Wie jede Plattform gestartet wird, steht in [`config/agents.json`](config/agents.json). Ist ein Parameter falsch, nur diese Datei ändern. Codex' `--sandbox`, `--output-last-message` und das Lesen der Aufgabe von stdin mit `-` wurden mit `codex exec --help` von codex-cli 0.171 geprüft. In `%LOCALAPPDATA%\OpenAI\Codex\bin` kann eine alte `codex.exe` liegen, die an der `config.toml` der neueren Desktop-App scheitert; sie gehört nicht in den `PATH`.

### Kollaborations-Demo: Star Courier

`demo/star-courier` ist das Gerüst eines eigenen kleinen Spiels (spielbar, aber schlicht); die Schnittstelle steht in `CONTRACT.md`. Der Aufruf

```powershell
.venv\Scripts\python scripts\demo_collab.py
```

kopiert es in ein Repo im Datenordner (Standard `D:\AgentHub\demo\star-courier`), trägt es in die lokalen Regeln ein und reicht 4 Tickets ein: Engine an Claude Code, Grafik und Oberfläche an Codex, Level an Codex·DeepSeek. Jedes entsteht auf einem eigenen Branch, wird geprüft, von einem anderen Agenten begutachtet und nach bestandener Prüfung gemergt; danach integriert und poliert Claude. Zuschauen unter „Work streams“, spielen unter „Demo projects“. Ohne DeepSeek `--assign levels=codex` anhängen. Für einen reinen Codex-Durchlauf `--assign engine=codex --assign levels=codex --assign polish=codex` anhängen.

### Entwicklung

```bash
pip install -e ".[test]"
pytest -q
```

Die Tests simulieren Sub-Agenten mit `tests/fake_agent.py`; keines der drei Werkzeuge muss installiert sein.

---

<a id="中文"></a>

## 中文

### 做什么

在一台 Windows 电脑上用 **Codex** 协调调研、编程、审查和交付。Claude Code、DeepSeek 配置档和 Antigravity 可按需接入。

- AgentHub 按依赖分派任务、隔离工单改动、运行检查、记录审查意见并管理合并审批。
- 本地保存角色、任务摘要、用时、用量、验收记录和工单历史。消息正文读后删除，子 agent 完整输出首次取走后清空。检查日志保存在数据目录。
- 各 agent 怎么沟通、怎么省 token、怎么自己做记录，写在 skill [`skills/agenthub-protocol/SKILL.md`](skills/agenthub-protocol/SKILL.md) 里。
- 自带网页控制台，实时显示在岗 agent、职责、沟通时间线、历史调用、token 用量、额度，以及每个 agent 的模型和思考强度。

### 安装

私人项目请放在仓库外或根目录下已被 Git 忽略的 `research/` 中。[示例目录](examples/research/) 由 Git 跟踪，内容会公开。请将本机配置、运行日志和备份保存在仓库外。

代码目录放哪都行（例如 `D:\Code\AgentHub`）；数据目录是 `AGENTHUB_HOME`，默认 `D:\AgentHub`，里面放 `data\`、`logs\`、`work\`（工单的 worktree）和本机的配置覆盖 `config\agents.json`、`config\rules.json`。

```powershell
git clone https://github.com/adkl1117/AgentHub.git D:\Code\AgentHub
cd D:\Code\AgentHub
powershell -ExecutionPolicy Bypass -File scripts\install.ps1
```

`install.ps1` 会做这些事：

- 自动找一个能用的 Python 3.10+（会跳过微软商店的 `python` 占位程序，也会找 Anaconda），在代码目录的 `.venv` 建虚拟环境并安装依赖。找不到时用 `-Python <python.exe 完整路径>` 指定。
- 在数据目录建好 `data\` 和 `logs\`，pip 缓存放在数据目录的 `.cache\`。数据目录不想用默认值时，先设环境变量 `AGENTHUB_HOME` 或加 `-DataHome <路径>`。
- 把 skill 复制到三个工具各自的 skills 目录。
- 检查 `claude`、`codex`、`agy` 三个命令能不能用。只装了桌面版、没有独立命令行时，`bin\claude.cmd` 和 `bin\codex.cmd` 会去调用桌面版自带的 CLI，`start.bat` 会把 `bin\` 加到 PATH 末尾。
- 第一次用 Claude 子 agent 前，要在终端里运行一次 `claude` 并输入 `/login`。桌面版的登录不会自动带给命令行。

它**不会**改动三个工具的配置文件。

### 启动

双击代码目录里的 `start.bat`：它用代码目录的 `.venv` 启动服务，数据写到 `AGENTHUB_HOME`（默认 `D:\AgentHub`），几秒后浏览器会自动打开 <http://127.0.0.1:8765/>。服务已经在运行时，再双击只会打开控制台，不会起第二个。

**只允许一个实例。** 服务启动时会在数据目录（`AGENTHUB_HOME\data`）里对 `agenthub.lock` 加独占锁，并把 pid、python、代码目录、端口写进 `agenthub.pid.json`；第二个实例会直接退出并告诉你谁在运行。端口也用独占方式监听，避免 Windows 上两个进程绑同一端口、请求随机落到不同实例。想确认连的是哪个实例：访问 <http://127.0.0.1:8765/api/health>（控制台标题旁也显示 pid 和代码目录），或看 `hub_agents` 返回里的 `hub` 字段。旧的 `D:\AgentHub\start.bat` 是旧版本，应停用，只用代码目录里的 `start.bat`。

### 把 AgentHub 接进三个工具

| 工具 | 说明 |
|---|---|
| Codex | 将 [`codex-config.toml`](config/snippets/codex-config.toml) 的 `[mcp_servers.agenthub]` 段加入 `%USERPROFILE%\.codex\config.toml`，已有该段时只更新字段。其余接入方式均可选。 |
| Claude Code | [`config/snippets/claude-code.md`](config/snippets/claude-code.md)：一条 `claude mcp add` 命令 |
| Codex + DeepSeek | 把 [`config/snippets/codex-config.toml`](config/snippets/codex-config.toml) 追加到 `%USERPROFILE%\.codex\config.toml`（已有 `[model_providers.deepseek]` 就跳过那一段），把 [`codex-deepseek.config.toml`](config/snippets/codex-deepseek.config.toml) 存成 `%USERPROFILE%\.codex\deepseek.config.toml`，并设置环境变量 `DEEPSEEK_API_KEY` |
| Antigravity | [`config/snippets/antigravity.md`](config/snippets/antigravity.md)：合并进 `%USERPROFILE%\.gemini\config\mcp_config.json`。Windows 版没有 `agy` 命令行，别的 agent 要调它得装“AgentHub 桥接” sidecar 并在 Automations 面板启用，同一文件里有步骤 |
| Claude 桌面版的聊天 | 聊天只认 stdio，用转接程序 `agenthub.stdio_proxy`：把 [`config/snippets/claude-desktop.json`](config/snippets/claude-desktop.json) 的 `mcpServers` 合并进 `claude_desktop_config.json`（商店版在 `%LOCALAPPDATA%\Claude-Data\claude_<id>\`），完全退出桌面版再打开。网页版 claude.ai 和云端会话连不到本机，用不了 |

这些配置文件本身在 C 盘用户目录里，因为它们属于各个工具，我们只往里加几行。

### 用 Codex 主控项目

[主控工作流程](skills/agenthub-lead/SKILL.md) 说明了如何规划、分派和验收。

- 相关小任务尽量在同一会话处理。独立改动可以并行，每个任务单独指定写入范围。
- **Codex（子 agent）**：写代码和测试。默认模型 `gpt-6.3-astra`，编程用推理强度 `medium`，只读的思考类工作（规划、调研、审查）用 `high`，写在 `config/agents.json` 的 `default_model` / `default_effort` / `default_effort_readonly`，`hub_call` 不传 model/effort 时就用它们（传了就以传的为准）。
- `build_review` 和 `research_build_review` 模板默认全程使用 Codex。自动化工单每次审查都开独立只读会话。默认 `pr` 规则会等你批准后才合并到本地主分支。
- 如果要求工单跨平台审查，在 `config/rules.json` 增加可用的审查平台，并将 `review_policy` 设为 `cross_platform`。`AGENTHUB_HOME\config` 下的本机同名文件优先。

安装或更新 skills 后，在 Codex 里输入下面的指令。

```
/agenthub-lead 给 <仓库路径> 做 <一句话目标>
```

注意：如果 `D:\AgentHub\config\agents.json` 存在，它会**整份**覆盖代码目录里的 `config/agents.json`。改了代码目录的配置后，要么删掉那份覆盖，要么同步过去。`hub_agents` 返回的 `hub.agents_file` 显示实际生效的是哪一份。

### 多个 agent 各担一职

怎么划分职责写在 skill [`skills/agenthub-project/SKILL.md`](skills/agenthub-project/SKILL.md) 里。有两种方式：

- **合作项目**（单平台或跨平台）：AgentHub 按依赖顺序推进各个角色，能并行就并行，并把上游结论交给下游。审查要求修改时自动返工一次，之后由你决定。在控制台「合作项目」页发起，或用 `hub_project_start`。模板在 `config/teams.json`。
- 使用 `hub_project_preview` 预览调度计划。传 `policy={}` 时按 `balanced` 模式和 `medium` 复杂度规划，通常并行两个独立角色，上限三个。省略 `policy` 保留原有角色设置。详见 [v0.6 说明](docs/v0.6.md)。
- 勾选 **逐节点审查** 或传 `policy.node_review=true`，每个节点交付后由高一档的只读 Codex 审查，最高为 xhigh。执行者逐条说明采纳或拒绝的理由，最多审查两轮，只有审查者能放行。
- [v0.7 项目交接](docs/v0.7.md) 按仓库和提交保存决策依据及产物指纹。服务重启后核对已有成果，再选择恢复或重派。
- [v1.0 多项目管理](docs/v1.0.md) 统一查看优先级、预算、资源和交付记录。另见 [工程计算](docs/v0.8.md)、[参数扫描](docs/v0.9.md) 及 [备份恢复](docs/backup.md)。
- [v2.0 可视化工作流](docs/v2.0.md) 支持拖放连线、脚本导入、自然语言建图、收敛迭代、整图扫描与结果比较。
- [v1.5 通用科研计算](docs/v1.5.md) 支持自定义求解程序、跨软件工作流、收敛性分析和经独立审查的 Codex 自动重算。可以从[四个示例](examples/research/README.md)开始。
- **Codex 小队**（在一次 Codex 调用内部）：给 `hub_call` 传 `team=[{name, responsibility, …}]`，Codex 会为每个角色派一个内部子 agent。它们共用 Codex 组长的写权限，不能单独把某个角色设成只读。不会改动你自己的 Codex 配置。

### 控制台

打开 <http://127.0.0.1:8765/>：左边栏切换「待你决定」「合作项目」「工作串」「工单与提交」「agent 与沟通」「发布与推送」，配置了 `play` 的演示项目也会出现在左边栏里，点开就能玩。界面有中文和英文两种。

- **指挥关系**：用嵌套的圈表示，外圈包含内圈，就是外圈在调用内圈。
- **沟通**：按聊天的样子显示。▼ 表示上级下达，▲ 表示下级汇报，可以按团队筛选。消息正文读后就删了，这里只显示职责和结果摘要。
- **模型和思考强度**：每个 agent 和每次调用旁边都有「模型 · 思考强度」标签，鼠标悬停能看到来源：CLI 实际报告、派活时指定、平台默认配置、从本机会话记录补录，或 agent 在 `hub_register` 时自报。Claude 的思考强度从本机会话读，Codex 的从 CLI 输出读（`config/agents.json` 里的 `effort_from`），Antigravity 的模型从本机对话库读。
- **token**：从各家输出里读出每次调用花的 token，汇总成今日用量，已完成的调用也会逐条显示。Claude 读 JSON 里的 `usage`；Codex 读结尾的 `tokens used`。经桥接调用的 Antigravity 只有子 agent 自报时才记。
- **省 token**：每多开一个 agent 就要重付一遍固定说明、重读一遍文件，几个相关的小问题交给一个 agent 最省。单个 Codex 调用会关掉 Codex 自带的派子 agent 功能（`config/agents.json` 的 `solo_args`）；返工在 20 分钟内（`resume_within_min`）接着原会话做。
- **额度**（每分钟刷新）：
  - DeepSeek 余额：用官方的 `/user/balance` 接口查，需要先设置 `DEEPSEEK_API_KEY`。
  - Claude 的 5 小时和每周限额：来自官方状态栏，运行一次 `.venv\Scripts\python scripts\install_claude_statusline.py` 配置，Claude Code 开着时每分钟推送一次，见 `config/snippets/claude-code.md`。
  - Codex 的 5 小时和每周限额：走 Codex 官方接口。
  - Antigravity：官方没有提供查询接口，请在 Antigravity 里查看。

各家的登录令牌一律不读取，也不调用非公开接口。

### MCP 工具一览

| 工具 | 作用 |
|---|---|
| `hub_register` | 主 agent 登记自己，拿到 `agent_id`；知道自己的模型或思考强度时可填 `model` / `effort` |
| `hub_status` | 更新状态和一句话备注，顺便返回未读消息数 |
| `hub_agents` | 看谁在岗、负责什么，以及可以调用哪些平台；`active_only` 可传 true/false（也认 "true"/"false"），传 false 时最多返回最近 50 条，含已完成、失败和已过期的 |
| `hub_send` / `hub_inbox` | 传话和收信。单条不超过 2000 字，读后删除 |
| `hub_ask` | 要上级（或你）确认才能继续时提问并等回答 |
| `hub_call` | 派一个子 agent（`claude` / `codex` / `codex-deepseek` / `antigravity`），立刻返回 `call_id`。返工时传 `resume_call_id`，接着已结束那次调用的会话做 |
| `hub_result` | 查结果，可以等最多 `wait_sec` 秒 |
| `hub_continue` / `hub_cancel` / `hub_calls` | 答复正在等你的子 agent（`waiting_for_parent`），让它在原会话里继续；取消调用；列出调用 |
| `hub_project_start` / `hub_project` / `hub_project_retry` / `hub_project_cancel` | 发起合作项目、查看进度、重试没完成的角色、取消 |
| `hub_project_preview` / `hub_quality` / `hub_acceptance` | 预览调度、查看质量与成本、为自己直接派发且已完成的任务记录验收意见。质量标注不批准合并。 |
| `hub_done` | 子 agent 交差，写"完成了什么"（不超过 500 字）；自动化工单还要传 `outcome`；可选 `tokens`（整数）自报用量，只对拿不到用量的桥接平台（antigravity）生效，成本统计里单独标为自报 |
| `hub_costs` | 近 `days` 天（默认 7）终态调用的成本：按平台、平台+模型汇总调用数、成败、tokens 总和/平均、平均/总耗时，拿不到 tokens 的调用单独计数；控制台有同样的"成本对比"表，接口 `GET /api/costs?days=7` |
| `hub_preflight` | 运行某个平台的预检命令 |
| `hub_event` | 向自动化中台报告一个要处理的问题，中台去重、排队、派单 |

登记过的 agent 如果状态是 working/waiting/idle，却超过 6 小时（`Settings.stale_agent_hours`，环境变量 `AGENTHUB_STALE_HOURS` 可改）没有任何动静、也没有进行中的调用，会在服务启动时和之后的列表/刷新时被标为 `expired`（控制台显示"已过期"，不再算在岗）。用旧 id 再 `hub_register` 或 `hub_status` 会恢复为 working。

### 自动化工单

控制台顶部可以提交意见、报错或改代码请求，AgentHub 会按 `config/rules.json` 去重、排队、派给合适的 agent，需要改代码时在独立的 git worktree 里改、跑检查、换另一个 agent 审查，最后停在控制台的「待你决定」。你点「批准合并」后合进本地主分支并复检，之后可以一键打 tag 发布，连点两次「推送到云端」才会推到 GitHub。<http://127.0.0.1:8765/flow> 是蓝色调的「工作串」视图，每张工单一条流水线，显示内容、进度和每一步的处理人。详见 [docs/automation.md](docs/automation.md)。

### 安全默认值

- **只监听本机**：服务只绑定 `127.0.0.1`。设置环境变量 `AGENTHUB_TOKEN` 后，`/mcp` 需要带 `Authorization: Bearer` 头。
- **子 agent 默认只读，写权限逐个请求授权**：主 agent 用 `write=true` 调用时，请求会出现在控制台「待你决定」，显示谁要派谁、职责、任务和工作目录，你对这一次选「允许写入」「只读运行」或「拒绝」；30 分钟没人决定会自动取消。想省掉逐个确认，可在启动前设置 `AGENTHUB_ALLOW_WRITE=1` 作为全局默认。自动化工单的写权限仍按 rules.json 自动授予。
  - **按授权自动放行**：在请求卡片上选「允许并授权」（1/4/8/24 小时，目录可选请求目录或它的上两级），或在控制台「手动授权」，之后该平台在该目录下的写入不再询问（`write_decision` 为 `grant:<id>`）；可随时撤销、到期自动失效。只有控制台能创建授权，agent 没有这样的工具。
  - **远程托管模式**：控制台「待你决定」顶部可以开启托管（1–24 小时，接口最多 72 小时），勾选哪些请求自动通过：写权限请求（自动「允许写入」，只放行那一次，不建长期授权）、批准合并（检查和审查都通过的工单自动合进本地主分支，合并后复检没过就自动撤销合并）、失败工单自动重试一次（只限重派次数/预算用完、内部错误、agent 没改出东西这几种，有别的平台就换人，没有就原平台再试）。开启时已经挂着的请求也一并处理。发布、推送、结案、退回修改、转为改代码、agent 明确要你判断的事、合并失败始终留给你。到期自动恢复人工审批，也可随时「结束托管」；状态存在 `data/autopilot.json`，服务重启后仍在有效期内就继续生效。每次自动处理都记在托管记录里，调用的 `write_decision` 为 `autopilot`，工单步骤里标成「托管自动」；侧边栏会显示「托管中 · 剩余时间」。
  - **写入范围**：`hub_call` 的 `write_paths` 写明可改的文件/目录（缺省整个 `cwd`）。进行中调用的范围不能重叠，重叠会被拒绝；结束时若 `cwd` 是 git 仓库，会对比 `git status`，范围外的新改动记为 `scope_violations`、在摘要里标注并通知上级，不会自动回滚；非 git 目录跳过检测（`scope_check` 为 skipped）。
  - **受保护目录**（可选，默认关闭）：另一项独立的检查，非 git 目录也能用。在 `AGENTHUB_HOME\config\scope.json` 里列出要看住的目录，示例见 [`config/scope.example.json`](config/scope.example.json)。命令行写任务的 `cwd` 和 `root` 完全一致时，AgentHub 在任务前后各记一次这些目录里文件的大小和修改时间，在 `scope_report` 里分三类报告：`write_paths` 以内的改动、可能属于同期其他任务的改动、范围以外的改动。它只提示，不拦截也不还原。清单外的目录它不查，大小和修改时间都没变的内容改动它发现不了，也看不出是谁改的。有目录没读完时会写 `complete: false`。删掉这个文件就关闭。
- **调用限制**为两层，CLI 子进程默认最多同时运行五个，启动参数 `--max-concurrent` 可设为 1 到 5。每次调用默认 10 分钟超时，超时会结束整个进程树。
- **常用设置项**：上面这些限制在 `agenthub/config.py` 的 `Settings` 里修改。另外 `AGENTHUB_HOME` 是数据目录，默认 `D:\AgentHub`；`AGENTHUB_PORT` 是端口，默认 8765。

### 命令参数需要核对的地方

每个平台怎么启动写在 [`config/agents.json`](config/agents.json) 里。参数不对时只改这个文件，不用动代码。

Codex 的 `--sandbox`、`--output-last-message` 和用 `-` 从标准输入读任务这几个参数已经用 codex-cli 0.171 的 `codex exec --help` 核对过。注意 `%LOCALAPPDATA%\OpenAI\Codex\bin` 里可能留着旧版 codex.exe，它读新版桌面端写的 config.toml 会报错，别把它放进 PATH。

### 跨 agent 协作演示：星港快递

`demo/star-courier` 是一个原创小游戏的骨架（能玩但很简陋），接口写在它的 `CONTRACT.md`。运行

```powershell
.venv\Scripts\python scripts\demo_collab.py
```

会把它复制成数据目录下的 `demo\star-courier` 仓库（默认 `D:\AgentHub\demo\star-courier`），往本机规则里加上这个项目，然后提交 4 张工单：引擎给 Claude Code，美术和界面给 Codex，关卡给 Codex·DeepSeek。每张都在自己的分支里写，跑检查，换另一个 agent 审查，通过后自动合并。4 张都完成后，再交给 Claude 做整合打磨。过程在「工作串」里看，做完在左边栏「演示项目」里玩。没配 DeepSeek 时加 `--assign levels=codex`。 只用 Codex 时加 `--assign engine=codex --assign levels=codex --assign polish=codex`。

### 开发

```bash
pip install -e ".[test]"
pytest -q
```

测试用 `tests/fake_agent.py` 模拟子 agent，不需要真的装三个工具。
