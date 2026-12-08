# Bloom architecture

Bloom is a self-hosted platform for running personal AI on your own hardware.
One command starts it; a multi-user dashboard manages it; **modules** add
features; one **model manager** owns every model file and all inference.

This file is the contract between the parts. If code and this file disagree,
fix one of them in the same change.

## Principles

1. **Modules never touch models.** They declare what they need and call the
   model manager. One download, one loaded instance, however many modules use it.
2. **Everything is OpenAPI.** Core, the model manager and every module describe
   their HTTP surface; clients are generated, never hand-written.
3. **Modules are sandboxed, and say what they need.** A module is its own
   process, as its own user, in a container without a network, confined by
   the kernel to its code, its data and core's socket, with a scoped token.
   Network and larger limits are declared in the manifest, shown at install
   and approved by an admin. Where this machine cannot enforce part of this,
   Bloom says so instead of pretending.
4. **Small core, narrow seams.** Each seam below is HTTP with a schema, so any
   side can be replaced without touching the other.
5. **Works on a laptop, scales to a workstation.** CPU-only is the default
   path; a GPU is an upgrade, never a requirement.

## Layout

```
apps/core        FastAPI: auth, users, devices, module supervisor + proxy,
                 gateway to the model manager, serves the built dashboard
apps/models      bloom-models: catalog, hardware, blob store, scheduler, engines
apps/web         Dashboard: React Router SPA, shadcn/ui, generated API client
apps/docs        Documentation site (Fumadocs)
packages/sdk-py  bloom-sdk: what a module's Python backend imports
packages/ui      @bloom/ui: design system, bridge and Vite plugin for UIs
modules/         First-party modules, same contract as third-party ones
catalog/         Curated model catalog (YAML)
compose.yaml     Production stack; compose.gpu.yaml adds NVIDIA; compose.dev.yaml
bloom            The one command: `./bloom up`
```

## Runtime topology

```
browser / mobile app
        │  one origin, default port 4100
        ▼
┌──────────────── core ────────────────┐      ┌──── models ────┐
│ /                dashboard (static)  │      │ catalog        │
│ /api/v1/*        core API            │ HTTP │ blob store     │
│ /api/v1/models/* ───────────────────────────▶ scheduler      │
│ /api/v1/inference/v1/* (OpenAI) ────────────▶ engines:       │
│ /api/modules/{id}/*  ──┐             │      │  llama-server  │
│ /modules/{id}/ui/*     │ unix socket │      │  speech worker │
│ /sdk/v1/*              │             │      │  sd-server     │
│ egress proxy ◀──┐      │             │      │  providers ────┼─▶ cloud
└──────┬──────────┼──────┼─────────────┘      └────────────────┘
       │          │      ▼                postgres (core only)
       ▼      ┌───┴──── sandbox: no network ───────┐
  internet    │ 127.0.0.1:4180, the proxy's socket │
  (declared   │ launcher (root, PID 1)             │
   hosts)     │ module processes (uv venv each,    │
              │   sandboxed; see Sandbox)          │
              └────────────────────────────────────┘
```

Four containers: `postgres`, `core`, `models` and `sandbox` (core's image).
Only core is published. Module processes are started by the launcher, in the
sandbox container, which has no network; they and core talk over Unix
sockets in a shared volume. Engines are children of `models`. On macOS,
`models` can run natively (for Metal) with core pointed at it by URL.
`./bloom up` and `./bloom status` end with the address to open (the public
URL, else the host's LAN address; the setup page until an admin exists) and a
terminal QR code of it, drawn by `python -m app.address` in the core
container so the host needs nothing more.

## Core (`apps/core`)

Python, FastAPI, SQLAlchemy 2, Alembic, PostgreSQL. All routes under `/api/v1`,
operation id = endpoint function name.

### Identity

- **Passwords**: argon2id. **Sessions**: opaque random tokens, stored hashed,
  sent as an `httpOnly; SameSite=Lax` cookie `bloom_session` (web) or as
  `Authorization: Bearer` (devices). No JWT for users.
- **Personal access tokens**: sessions of kind `token`, for scripts and MCP
  clients: named, shown once, stored hashed, optional expiry, listed with
  `last_used_at` and the MCP client that last used them, revoked by their
  owner. A token acts with its owner's permissions at each request, never
  more; without `allow_write` the API refuses it anything but `GET`. Routes
  that manage access (password, tokens, roles, a user's role, invitations,
  pairing, agent grants, approvals) refuse every token (`deps.NOT_A_TOKEN`,
  published as `x-bloom-session-only`).
- **Roles and permissions**: a role is a set of permissions and the modules it
  may open (`"*"` or a list of module ids). Permissions are a fixed catalog
  (`app/permissions.py`): `settings:read|manage`, `modules:read|use|manage`,
  `models:read|manage|choose`, `users:manage`, `connectors:use|manage`,
  `agent:use`, `audit:read`. Built-in roles `admin` (everything) and `member`
  (read and use, personal connectors, the assistant; not `models:choose`,
  since one person's pinned model can unload everyone else's) are
  immutable; others are created with `users:manage`. Binding a model role
  to a model (`PUT /models/roles/{role}`, which the Assignments tab and the
  model chip call) needs `models:choose` and `models:manage`; unbinding it,
  so Bloom chooses again, needs `models:manage` alone. `models:manage`
  without `models:choose` downloads, removes, loads and unloads models and
  lets Bloom choose, but never picks one. Every route declares the permission it needs
  (`deps.require`, published as `x-bloom-permission`); module requests, UI
  tokens and module listings check the role's modules (`modules:manage` opens
  all). A change applies at once. Someone always holds `admin`.
- **Modes**: each user has a `mode`, `simple` (the default, for everyone)
  or `advanced`, in `GET /auth/me` and set by them with `PATCH /auth/me`.
  Simple shows outcomes and the choices a person can make without knowing
  how a model works; Advanced adds what names or tunes the machinery: a
  model to pick, a parameter, an id, a raw payload, a measurement. A
  warning, a consent, an error's next step and the way to undo what
  Advanced set show in both. The mode changes what is shown, never what is
  allowed: no permission check reads it, and every action it reveals has
  its own permission. Interfaces read it only through `<Advanced>` and
  `useAdvanced()` of `@bloom/ui` (a lint rule, `@bloom/ui/eslint`), which
  leave advanced parts out of the page in Simple rather than disabling or
  hiding them.
- **First run**: `GET /setup/status` says whether setup is needed.
  `POST /setup` creates the first admin. The claim is atomic (a single
  transaction that fails if any user exists). If `BLOOM_SETUP_TOKEN` is set, it
  must be supplied. After that, registration is closed: admins create
  **invitations** (single-use links) for other users. Looking one up says
  who sent it and the instance's name.
- **Devices** (mobile pairing): a signed-in user creates a pairing
  (`POST /devices/pairings`), which returns a link,
  `<public URL>/pair?code=<single-use, 10 min>`, shown as a QR code and
  shareable; the app opens it as a deep link. Opened in a browser, `/pair`
  hands it to the app as `bloom://pair?url=<address>&code=<code>`. The same code also comes as
  JSON (`{"v":1,"urls":[...],"code":...,"name":"<instance>"}`) and as text.
  The code is 8 characters without look-alikes (no 0/O/1/I/L), also shown as
  `XXXX-XXXX` to type in. The app posts the code to `POST /devices/pair`
  (dash and case ignored) and receives a device token (stored hashed, listed
  and revocable per device). Wrong codes are limited per client and globally
  (5 and 30 per 10 minutes, then 429).

### API surface (v1)

| Area | Endpoints |
| --- | --- |
| setup | `GET /setup/status`, `POST /setup` |
| auth | `POST /auth/login`, `POST /auth/logout`, `GET /auth/me`, `PATCH /auth/me` (name, email, `mode`), `POST /auth/password` |
| users (`users:manage`) | `GET /users`, `PATCH /users/{id}` (name, `role_id`), `DELETE /users/{id}` |
| roles | `GET /permissions` (signed in); `GET /roles`, `POST /roles`, `PATCH /roles/{id}`, `DELETE /roles/{id}` (`users:manage`) |
| invitations | `GET /invitations`, `POST /invitations`, `DELETE /invitations/{id}` (`users:manage`); `GET /invitations/lookup/{token}`, `POST /invitations/accept` (public) |
| devices | `GET /devices`, `DELETE /devices/{id}`, `POST /devices/pairings`, `POST /devices/pair` (public) |
| tokens | `GET /tokens`, `POST /tokens` (`name`, `allow_write`, `expires_at`; the secret once), `DELETE /tokens/{id}` (own, signed in) |
| modules | `GET /modules`, `GET /modules/{id}`, `POST /modules` (install), `POST /modules/{id}/enable`, `POST /modules/{id}/disable`, `DELETE /modules/{id}`, `GET /modules/{id}/plan`, `GET/PUT /modules/{id}/settings`, `GET /modules/{id}/logs`, `POST /modules/{id}/ui-token`; `GET /modules/{id}/items?q=&limit=&cursor=`, `PATCH /modules/{id}/items/{item_id}` (rename), `DELETE /modules/{id}/items/{item_id}` (the user's own items) |
| models | `/models/*` — the model manager's API re-declared as typed endpoints (`models_*`), so the dashboard's client stays generated (`models:read`, `models:manage`); providers included, never returning a key. Binding a role to a cloud model is refused for a module slot that is `local_only` (`slot_local_only`); inference marks such a slot's requests with `X-Bloom-Local-Only`, so the model manager refuses them a cloud model too. Removing a provider re-plans the enabled modules whose roles used it |
| inference | `/inference/v1/*` — OpenAI-compatible, gateway to the model manager |
| tools | `GET /tools?q=&limit=`, `POST /tools/{name}/calls` (200, or 202 awaiting approval), `GET /tools/calls/{id}?wait=` (user or delegated module); `POST /tools/calls/{id}/approve`, `/deny` (the user's own session only); `POST /tools/calls/{id}/withdraw` (the agent that asked, while it awaits approval: its run stopped); `GET /audit` |
| agent | `GET /agent/grants`, `PUT /agent/grants` |
| connectors | `GET /connectors`, `POST /connectors`, `PATCH /connectors/{id}`, `DELETE /connectors/{id}`, `POST /connectors/{id}/refresh` (`connectors:use`; shared and private-network ones `connectors:manage`) |
| system | `GET /system/info`, `GET /events` (SSE: `module.state`, `module.event`, `module.items_changed` (to the user whose items changed), `tool.approval_requested`, `tool.approval_resolved`, and the model manager's `download.*`, `instance.*`, `role.*`) |

A `downloading` module carries `download` (bytes done and total of the
downloads it waits for), so every user sees its progress; plan, settings and
logs stay admin-only. `module.state` is sent again as that progress moves.

Errors are RFC 9457 problem documents with a stable `code`.

Outside `/api/v1`, `/mcp` is Bloom as an MCP server (below).

### Tools

One registry of things Bloom can do, for the assistant and scripts alike. A
tool has a name, title, description (for the model), `about` (one sentence
for people, what it lets the assistant do: core's own given in
`deps.tool(risk, about)`, a module's or connector's the first paragraph of
its description, at most 160 characters), JSON Schema input, permission
and risk (`read`, `write`, `destructive`). People are shown `about`, never
the description; a module's or connector's as its words, not Bloom's.

- **Core**: routes opted in with `openapi_extra=deps.tool(risk)`, named
  `core.<operation id>`, needing the route's permission. Never setup, sign-in
  and out, passwords, pairing, tokens, roles, users' roles, agent grants or
  connector secrets. They run in process, as the calling session.
- **Modules**: `@app.tool` functions, served at `GET /_bloom/tools` (read when
  the module starts) and `POST /_bloom/tools/{name}`; named `<module>.<tool>`,
  needing `modules:use` and the role's modules. The proxy refuses `/_bloom`.
- **Connectors**: below; named `mcp.<connector>.<tool>`, needing
  `connectors:use`.

A tool's result that is an object may carry `preview`: `{"image": <data URL
of a PNG, JPEG or WebP, at most 256 KB>, "href": <a dashboard path, e.g.
/m/images/g/<id>>}`, something for people to see (a picture the tool made)
rather than for a model to read. The agent never passes it to the model,
nor Bloom's MCP server to its client:
its `tool_result` event carries it, and the Assistant keeps it with the
call and shows it, linking to `href`. Data rather than a link to the module,
because a module UI may not read another module's files.

A user calling with their own session acts as themself: their role decides,
nothing asks. A module with the `tools` permission calls with its token and
`X-Bloom-Delegation`, which the proxy adds to each user request it forwards to
such a module: random, stored hashed, bound to module and session, 15 minutes
renewed on use, gone at sign-out. Its authority is the intersection of the
user's permissions (which must include `agent:use`), the user's **agent
grant** for the tool's permission (`allow`, `ask`, `deny`; defaults: read
allow, write ask) and the risk: destructive always asks, and once a
connector's result entered a run (`run_id`), its later writes ask. A call
can be riskier than its tool: `tools.CALL_RISKS` maps a tool to a check of
its arguments that returns the call's risk and a note, which the approval
shows after the description. Binding a role to a cloud model
(`core.models_put_role` with a `<provider>:<model>` variant) is
`destructive`, so it always asks, naming the provider and host; an access
token cannot do it outside the gateway (`token_not_allowed`). An asked
call waits as `awaiting_approval` with its arguments frozen for 10 minutes,
then `expired`; only the user's own session approves or denies it. Each call
carries `target`, what it acts on in people's words, resolved by core when
it is asked and kept in the audit: a module, model or provider by its name,
a module's source by host and path, anything else by its naming argument;
approvals and Activity show it, never a name guessed from the arguments.
Core looks names up only for a call it found and permitted, so a refused
call is named by its arguments alone, and a failed lookup never fails a
call. `target` and a module's or connector's `about` are text from outside
Bloom: one line, without control, bidi or other invisible characters, at
most 48 and 160 characters. A git address's user and password reach git
only, never a message, the log, the audit or `target`. Arguments
are checked against the schema (422 `invalid_arguments`). Every call,
refused and invalid ones included, goes to an append-only audit log with
secret-looking arguments redacted; `audit:read` sees everyone's.

A personal access token is an agent too, on the gateway and at `/mcp`: the
same intersection, audited as `token:<name> (<client>)`; a token without
`allow_write` sees and calls `read` tools only.

**Bloom as an MCP server**: `/mcp`, Streamable HTTP, stateless, `POST` only,
`Authorization: Bearer <access token>` (401 `token_required` otherwise),
served by the official `mcp` SDK in both eras (2026-07-28 and the
`initialize` handshake). `tools/list` is the gateway's list for the token;
`tools/call` goes through the gateway. Without elicitation, a call that
asks holds its answer up to 45 seconds for the user's approval in the
dashboard, then answers that it awaits approval (nothing ran) with its id
and expiry.

### Agent

The SDK's `bloom_sdk.agent.Agent(slot, instructions, tools, app=...)` is the
loop, on the gateway's OpenAI tool calling and core's tool gateway: pinned
tools plus the best lexical matches of the question plus `find_tools`, one
call per turn, one repair turn for bad arguments (arguments that are not
JSON are never sent back to the engine, which parses the whole history),
one nudge after an empty answer, results cut in the middle keeping their
end (where a tool says how to get the rest), a step cap. The cut lets a
whole run of maximal results fill half its slot's context window at three
characters a token (`window × 3 ÷ (2 × max_steps)`), never below 4,000;
the agent asks core for the window at the start of each run
(`GET /module/models`). It yields `delta`, `tool_call`, `approval_required`, `tool_result`,
`done` and `error` events. A slot whose catalog model lacks the `tools`
feature answers `tools_unsupported`, and the agent falls back to plain
chat with a `tools_unavailable` notice. The first-party Assistant (module
`chat`) is this loop and keeps each reply's tool calls with the conversation.

`run(messages, user, run_id=, steer=)`: before each step the loop awaits
`steer()`, which returns messages the person sent meanwhile (read at that
step boundary, so an answer it was about to end with goes on to read them)
and the person's latest `user`, whose newer delegation the following calls
use. Cancelling the run (stop) cancels the model's stream at once; a tool
call core has started is let finish and reported, and one awaiting approval
is withdrawn. A delegation that expired mid-run ends it with `error`
`delegation_invalid`: the person continues it.

**Durable chats.** A run belongs to the module process, not to the request
that started it: `send_message` saves the message and answers 202 with its
id (an `Idempotency-Key` makes a resend a no-op), and the reply goes on when
the tab closes. Each conversation is a module-owned, append-only event log
`events(conversation_id, seq, type, data, at)`: `message`, `queued` (sent
while working; becomes a `message` when read at a step boundary), `rewind`
(edit or try again), `state` (`queued`, `working`, `waiting` for approval,
`done`, `stopped` with `person`, `interrupted` or `authority`, `failed`),
`reasoning`, `delta`, `tool_call` (full arguments), `approval_required`,
`tool_result` (what the model was told, in full), `done`, `error`, `title`.
Text is saved in pieces of about a second; readers get each
piece at once as a `partial` entry with the `seq` it will be saved under.
`GET …/events?after=` (or `Last-Event-ID`) is SSE: the log after that
point, then the live tail, so every device replays a conversation and a
reconnect resumes. The model's history is read from the log, so Continue
(after a stop, an interruption or a failure) goes on from it. On start the
module marks runs it left `stopped`/`interrupted`. One run works per person
and two in all (one GPU), a run waiting for approval leaving its turn to
others; later ones wait as `queued`, at most three per person (429
`too_many_waiting`). The conversation's state is the item's
`state`; events after the last one the person read (`POST …/read`) make it
`unread`.

The delegation an unattended run acts with lives 15 minutes from its last
use, and every tool call or approval poll renews it, as does the person's
reopening the chat. A run that stays longer without one (a single model step
over 15 minutes, a wait for a turn), or whose person signed out, stops at its
next tool call as `stopped`/`authority`: the chat needs the person, who
continues it.

### Connectors

MCP servers over Streamable HTTP. Personal (owner, `connectors:use`) or
shared (`connectors:manage`). The secret is write-only, AES-GCM encrypted
with a key derived from `BLOOM_SECRET_KEY`, sent as a bearer token. Only
`connectors:manage` reaches loopback, private and other non-global addresses,
checked by resolving the host at save and before each call. Tools are listed
on save and on refresh (the health check); they are `write` unless the owner
marks them read.

## Modules

A module is a directory with a `pyproject.toml`. The manifest is the
`[tool.bloom]` table: one file, readable without running code.

```toml
[project]
name = "voice-notes"            # module id: [a-z][a-z0-9-]*, also the URL segment
version = "0.1.0"
description = "Record a thought, get a summary."
authors = [{ name = "Ada Lovelace", email = "ada@example.com" }]
requires-python = ">=3.12"
dependencies = ["bloom-sdk>=0.1,<0.2"]

[tool.bloom]
manifest = 1
name = "Voice notes"            # display name
icon = "mic"                    # lucide icon name
entrypoint = "main:app"         # ASGI app built with bloom_sdk.Module
permissions = ["models", "events", "tools"]   # shown at install
idle_timeout = 600              # seconds; 0 = always on

[tool.bloom.sandbox]            # optional; these are the defaults but network
network = ["api.example.com", "*.example.org"]  # HTTPS hosts; "*" = any
memory_mb = 1024                # per process
pids = 256                      # processes and threads
disk_mb = 2048                  # its data directory

[tool.bloom.ui]
entry = "ui/dist/index.html"    # the build of ui/, made with @bloom/ui
sdk = 1                         # the @bloom/ui major version it targets
items = { label = "Notes", icon = "notebook" }  # optional; see Items
advanced = false                # true: listed for people in Advanced only

[[tool.bloom.models]]
slot = "summarizer"             # code says models.chat("summarizer", ...)
capability = "chat"             # chat | embed | stt | tts | image
features = ["json_schema"]      # optional
required = true
local_only = false              # true: never bound to a cloud model
tiers = [                       # first that fits this machine wins
  { min_vram_gb = 24, model = "..." },
  { min_vram_gb = 8,  model = "..." },
  { device = "cpu", min_ram_gb = 8, model = "..." },
]

[[tool.bloom.models]]
slot = "transcriber"
capability = "stt"              # no tiers: use the system default for stt
```

Settings are not declared in the manifest: the module defines a Pydantic model
(`app = Module(settings=Settings)`); core stores values and the dashboard
renders the form from its JSON Schema. A property marked
`"x-bloom-advanced": true` (and given a default, which the SDK checks) is
shown in Advanced only; its value applies in both modes. Core reads the
schema at every start of the module and keeps it, so reading settings does
not start an idle module.
The module's API object carries `authors` from `[project]` and `first_party`
(shipped with Bloom), its `sandbox` as this machine enforces it (tier,
network, limits, `warnings` for what it cannot enforce) and `access_changes`.

### Lifecycle

```
install(git URL @ ref | local path) → installing (uv sync, sandboxed) → disabled
disabled → enable (bind model slots, start missing downloads)
        → downloading → idle | blocked(reason)
idle ⇄ starting → running → idle (after idle_timeout)
running → crashed → restart with backoff ×3 → failed
disabled → uninstall (code + venv removed; data and roles kept unless purge)
```

A first-party module Bloom stops shipping (`RETIRED_MODULES` in
`apps/core/app/main.py`) is gone after an upgrade as if uninstalled: it is
no longer listed, and its settings, user and data are kept. Unless a module
is installed under its id, core leaves it disabled and approving nothing
when it starts, so a module installed later under that id asks afresh, and
unbinds its model roles, which nothing could use any more.

A running module is idle once nobody has used it for `idle_timeout` and it
has no call to core open: a model's answer, an approval being waited for,
or `app.busy()` (the SDK holds `POST /module/busy` open while work runs in
the background) keep it up. That stops one hour past `idle_timeout` after a
person last used it (tool calls, its own or an agent's, do not count), so a
stuck module cannot stay up forever; its runs are then interrupted, never
lost silently. When a module's process stops, for any reason, core denies
its calls still awaiting approval: nothing waits for them any more.

Enabling approves the module's access (`permissions` and `sandbox`, stored
with the module). If its manifest later asks for more (a new permission or
host, a higher limit), it is `blocked`, with `access_changes` saying what is
new, until an admin enables it again. Enabling always binds the module's roles and downloads what is missing; the
module is `downloading` until its required models are on disk. A failed or
cancelled download leaves it `blocked` with the reason; enabling again retries.
An always-on module (`idle_timeout = 0`) starts as soon as it may run: when
enabled with its models present, when its downloads complete, and when core
starts.

### Process contract

Core installs a module's dependencies with `uv sync` into its own virtualenv
and starts it with that virtualenv's `python -m bloom_sdk.run`, in its
sandbox, with this environment:

| Variable | Meaning |
| --- | --- |
| `BLOOM_MODULE_ID` | The module id |
| `BLOOM_SOCKET` | Unix socket path to serve ASGI on |
| `BLOOM_CORE_URL` | Base URL of core, for calls back |
| `BLOOM_CORE_SOCKET` | Core's Unix socket, if set: calls back go through it (sandboxed modules have no TCP to core) |
| `BLOOM_SANDBOX` | The tier it runs in, if sandboxed (see Sandbox) |
| `HTTPS_PROXY` | The egress proxy, with its token, if it declares `network` |
| `BLOOM_MODULE_TOKEN` | Bearer token for those calls; valid for this run only |
| `BLOOM_DATA_DIR` | The module's private, persistent directory |

- Ready when `GET /_bloom/health` answers on the socket. The module also serves
  `/openapi.json`, `GET /_bloom/settings-schema` and its tools at
  `GET /_bloom/tools` and `POST /_bloom/tools/{name}`, and with `ui.items`
  `GET /_bloom/items`, `PATCH` and `DELETE /_bloom/items/{id}`. Only core
  calls `/_bloom`.
- Core proxies `/api/modules/{id}/{path}` to the socket (streaming both ways,
  SSE and WebSocket included) and adds `X-Bloom-User-Id`, `-Name`, `-Email`,
  `-Role` (the role's name), and `X-Bloom-Delegation` for a module with the
  `tools` permission. Only core can reach the socket (its directory belongs to
  the module's user and core's group), so the module trusts these.
- With its token, a module may call: `/api/v1/inference/v1/*` (its slots as the
  `model` field), `GET /api/v1/module/models` (its slots' plan, with each
  model's context window; `models` permission),
  `GET/PUT /api/v1/module/settings`, `POST /api/v1/module/events`,
  `POST /api/v1/module/items/changed` (a user's items changed),
  `POST /api/v1/module/busy` (held open: working in the background),
  and with a delegation `GET /api/v1/tools`, `POST /api/v1/tools/{name}/calls`,
  `GET /api/v1/tools/calls/{id}`, `POST /api/v1/tools/calls/{id}/withdraw`.
  Nothing else. Sandboxed, the token is
  valid only on core's Unix socket, from the module's own uid.
- Module data: `BLOOM_DATA_DIR` (the SDK offers a SQLite database with numbered,
  forward-only SQL migrations in `migrations/`). No access to core's database.

### Sandbox

The sandbox container (`sandbox` in `compose.yaml`, core's image) runs
`python -m app.launcher` as PID 1, as root and with the standard library
only, with `network_mode: none`. Core runs in its own container as `bloom`
and never as root. The two share the data volume and `run`, an in-memory
volume of sockets at `/run/bloom`: the launcher listens in `launcher/`
(only `bloom` may enter; it checks the peer's uid and serves one core at a
time) and core asks it for processes, ownership changes and deletions,
never for anything else. When core goes, the launcher stops its modules;
when the launcher goes, core exits and Compose restarts it. Neither
container needs extra capabilities, the Docker socket or Compose security
options.

- **Users.** Each module gets its own uid (from 1 900 000 001, stored with the
  module); fetching code uses 1 900 000 000. Its data directory and socket
  directory are its own (0700); code and virtualenv are root's and read-only,
  with bytecode compiled at install. Under core's data directory, each area
  holds one entry per module: `modules/` (fetched code), `venvs/`, `pythons/`
  (uv's Python), `uv-cache/` and `module-data/` (`BLOOM_DATA_DIR`); the
  launcher touches nothing else.
- **Policy.** One function, `launch(module, policy)`, takes a mechanism-neutral
  policy: user, paths to read, paths to write, hosts, limits, disk quota.
  The launcher applies it in a forked child: directories and their owners,
  the quota check, `setrlimit` (`NPROC` = `pids`, `DATA` = `memory_mb`,
  `FSIZE` = `disk_mb`, `NOFILE`, no core dumps), `oom_score_adj` 800,
  `setuid`, `no_new_privs`, Landlock, seccomp, then `exec`. It logs the
  policy into the module's log (`[bloom] Sandbox: …`).
- **Files.** Landlock, default deny. Read and execute: system paths, the
  module's code and virtualenv, uv's Pythons. Write: its data directory (with
  a private `TMPDIR`) and its socket directory.
- **Network.** The sandbox container has no interface but loopback, so no
  packet a module sends leaves it; that is the wall, because Landlock limits
  TCP by port and not by address. None by default: seccomp lets it open Unix
  sockets only. A module that declares `network` may open TCP sockets, and
  Landlock lets them connect only to the egress proxy's port on that
  loopback, where the launcher opens the proxy's listening socket and hands
  it to core, which serves it (`app/egress.py`). The proxy takes HTTPS
  `CONNECT` with the process's token, for its declared hosts only; it
  resolves the name itself, refuses loopback, private, link-local, shared and
  reserved addresses (cloud metadata included, also inside IPv6) and dotless
  names (Compose services), and connects, from core's network, to the
  address it checked. Never UDP, raw sockets, other families, TCP Fast Open
  (it connects past Landlock's rule), user namespaces or listening on TCP.
- **Core's socket.** Core listens on `/run/bloom/core/core.sock`, in a
  directory only `bloom` may enter; the launcher links it into each module's
  socket directory, which only that module may enter. A process given no
  link (an agent workspace, later) cannot reach core at all. Nothing there
  is trusted for being local: forwarded headers are ignored, the client is
  the peer's uid (`SO_PEERCRED`, so failed sign-ins count against it) and a
  module's token is valid only from its own module's uid, and only there.
- **Install.** `git` and `uv sync` run in the same sandbox, as the module's
  user (code is fetched as the fetch user, HTTPS only), with a per-module uv
  cache; their network is the proxy, to the package indexes and the git
  host. An install may run 1 024 processes.
- **Tiers** (`GET /system/info` → `sandbox`): `full` (Landlock ABI 4 or later
  and a sandbox container without a network: all of the above);
  `filesystem` (ABI 1–3, or a sandbox container given a network: a module
  that declares `network` is refused unless
  `BLOOM_ALLOW_UNCONFINED_NETWORK=1`, and then reaches anything over TCP
  that the sandbox container can reach: only the proxy and other modules
  without a network, anything with one); `uid` (no Landlock: users, limits
  and seccomp only; world-readable files are readable; same network rule).
  Core's image names the launcher's socket: if the launcher does not answer
  within 30 s (the sandbox service is missing, slow to come back, or runs
  without root, which the launcher refuses), core stops with the reason,
  and Compose restarts it; it never runs modules unconfined in its own
  container. Core run outside its container (development) has no launcher
  and is `unsandboxed`, and says so.
- **Later.** A container per module, behind the same `launch` seam, for
  hosts that want it; cgroup memory and CPU limits.

### Module UI

A module's UI is a static web app shown in a **sandboxed iframe** that fills
the dashboard's content area at `/m/{id}/*`. It is written with React, Vite
and `@bloom/ui` (`packages/ui`), the design system the dashboard itself uses:
components, page layouts, chat parts, the bridge as hooks, and a Vite plugin.

- The pnpm workspace at the root holds `packages/ui`, `apps/web` and
  `modules/*/ui`. `@bloom/ui` ships source, which each consumer's Vite
  compiles; third parties depend on it from Git
  (`github:gabrielemidulla/bloom#path:/packages/ui`).
- Core never runs Node. It serves `ui.entry`'s directory as it is: first-party
  UIs are built in the image (and in a checkout by `pnpm --recursive build`),
  third parties commit `ui/dist`. The plugin records the source's hash in
  `dist/.bloom-build.json`, and `bloom-module check` refuses a stale build.
- `bloom-module gen` writes the backend's OpenAPI schema to `ui/openapi.json`;
  the build turns it into a typed client that `useApi` sends over the bridge.

- Served from `/modules/{id}/ui/*` with `Content-Security-Policy: sandbox
  allow-scripts allow-forms allow-downloads allow-popups
  allow-popups-to-escape-sandbox` (the iframe's `sandbox` matches), so it
  always has an opaque origin and can never read the host session; links
  with `target=_blank` open a normal tab.
- A build links `/sdk/v1/tokens.css` after its own styles, so it takes the
  tokens of the Bloom serving it. `/sdk/v1/` also serves the fonts, and
  `bloom.js` and `bloom.css` for UIs written before `@bloom/ui`, frozen.
- Bridge protocol `bloom/1` over `postMessage`. After `connect()` the page has:
  `user`, `theme` and `mode` (+ change events; a host that sends no `mode`
  means `simple`), `locale`, `platform`
  (`web|ios|android`), `fetch`/`api` (`get/post/put/patch/delete`; prefixes
  `/api/modules/{id}`, attaches a 10-minute module-scoped token minted by
  `POST /modules/{id}/ui-token`, refreshes it over the bridge), `route` +
  `navigate()`, `toast()`, `confirm()`, `setTitle()` (what the page shows;
  the host puts it after the module's name, so it should not repeat it; on
  a page of its own without one, the module's name alone leads back),
  `setStatus()` (what the page's work is doing: `working` since a time,
  `queued`, `stopping`, `needs_you`, `done`, `stopped`, or null; the host
  shows it as the status pill of a chat's top bar).
- The `connect` reply lists optional host `features`. `recordAudio`: the
  host records from the microphone with its own recorder (a sandboxed page
  may not) and returns a `Blob`; offered only in secure contexts (HTTPS or
  localhost). `approveToolCall(id)`: the host reads the tool call from core,
  shows it, and approves or denies it with core as the user; the page only
  learns `approved`, `denied` or `expired`. `models`: `slotModels(slot)`
  answers one of the module's manifest model slots with its current model,
  the downloaded models that fit it, the cloud models offered for it (not
  for a `local_only` slot) and `canChange` (`models:manage`);
  `setSlotModel(slot, variant)` binds `<module>.<slot>` with the person's
  own session, after the host asks the person to agree when the model is a
  cloud one, or when the request came without their click or key in the
  page (the host reads `navigator.userActivation`, which a gesture in the
  frame sets on its ancestors too): a page cannot repoint its slot, for
  everyone, by itself. `navigate(path, {host: true})` opens a
  dashboard page from an allow-list (`HOST_ROUTE`: `/`, `/models`,
  `/modules`, `/modules/{id}`, `/settings`, optional `?tab=`, and a
  module's own pages, `/m/{id}/…`). A refused
  request rejects with `BloomBridgeError`, `code` `cancelled`, `denied` or
  `unavailable`.
- The chat's page and Home share one composer: Home sends `compose` (`text`,
  `attachmentIds`, `agentId`, `thinking`) to the chat's page, which waits
  hidden on Home at `/new?handoff=1`; the page shows the message, creates
  the chat, sends the message and answers `composed` with its route; the
  host then puts the page in place and sends `focusComposer`. When the chat
  cannot start (not made, or the message refused, e.g. `too_many_waiting`)
  the page answers `composeFailed` with why, for the person: Home stays,
  with the message back in its composer and the reason by it, and the page
  keeps the empty chat it made for the next try, so trying again makes no
  second chat. A page that failed to load is loaded again by the next
  send. Any module may use them; only the chat does.
- The same page runs in the mobile app's WebView; only the transport differs.

**Items.** A module whose UI holds a list of things, such as the Assistant's
chats, declares `ui.items` (`label`, plural, and `icon`) and serves them
(`bloom_sdk.items`): a page of the user's items, the most recent first, each
with `id`, `title`, `path` (its page in the module's UI), `updated_at`, an
optional `snippet` (a line of it, around what was searched for), `state`
(`working`, `needs_you`, `unread`, `failed` or none) and `group`, how many
of all the user's items are `needs_you` (the tab's title counts them), and
the `actions` the module allows (`rename`, `delete`). Core asks the module as the user and
answers at `/modules/{id}/items`, so the dashboard lists them in its
sidebar, the command palette and an "All …" dialog while the module's UI is
not open; when they change the module says so and core sends
`module.items_changed`. Items are data, never UI: the dashboard draws them.

A page decides its own layout inside the frame: a list keeps the page's
width and padding (`Page` of `@bloom/ui/page`), a canvas such as the Lab's
draws edge to edge.

Runtime-loaded React components and server-driven UI are deliberately out:
the first makes React a permanent ABI and puts third-party code in the admin's
origin; the second grows into a second framework.

### The Lab

The Lab (`modules/lab`, `ui.advanced`) builds and runs **workflows**:
graphs of nodes whose typed outputs feed other nodes' inputs. It is a
first-party module with no private doors: its model nodes use its own slots
(`writer`, chat; `painter`, image) through `bloom-sdk`, as any module may.

- **Workflows** are the person's items, saved as Bloom's own versioned
  JSON: `{"bloom_workflow": 1, "name", "nodes": {<id>: {"type", "version",
  "inputs": {<name>: <literal> | {"from": <node>, "output": <name>}},
  "ui": {"x", "y", "pictures_hidden"?}}}}`. Inputs go by name, never by
  position; node ids are stable names. Saving checks the shape and answers `invalid_workflow` with
  `errors[{node, input, code, detail}]` (`invalid_node_id`,
  `unknown_node_type`, `unknown_input`, `unknown_output`, `missing_node`,
  `invalid_value`, `type_mismatch`, `cycle`, `too_large`); running also
  needs every required input (`missing_input`).
- **Revisions.** Each save makes a workflow's next `revision`. A save
  (`PUT`) and a run name the revision they were made from; one saved
  meanwhile, by another tab or a rename, refuses them with 409
  `workflow_changed`, so nothing is overwritten unseen and what runs is
  what the page shows. The page then says so and offers to load the newer
  one.
- **Nodes are model slots, Lab ops or classic nodes**, nothing else.
  Sockets are `text`, `number` and `image`, and the classic nodes'
  handles; a `number` also feeds a `text` input, anything else connects
  only to its own type. A **Reroute** (`comfy.reroute`, `any` in and out,
  `NodeType.passes_on`) only leads a wire: it carries the type of what is
  wired into it (`workflow.output_type`), checked against what it feeds as
  a wire from there would be, and a run takes it out first
  (`workflow.bypass`), so it is never a step, an event or a cache key, and a
  run up to it runs up to what feeds it; one that leads to no other node
  needs nothing to run. Model nodes: `Chat` (text in, text out,
  with an optional seed) and `Generate image`, the whole pipeline with the
  settings the painter's model declares. The model manager checks those
  settings: the node types give them no range, the canvas shows only the
  fields the model takes, with the model's declared range, and the Lab
  passes the manager's refusal on, never checks them twice. Lab ops run in
  the module: Text, Template (each `{field}` of its text becomes an input;
  a field may not be named as a declared input), Number, Seed (fixed, or
  drawn at each run), Picture (one the person uploaded), Resize (fit, fill
  by cropping, or stretch), Save to gallery and Preview; and picture and
  mask steps with ComfyUI's inputs and ranges, done in numpy as ComfyUI
  does them (`ops.py`, pure and tested against it), under plain names:
  Crop, Scale, Invert colours, Blend, Extend canvas, and in category
  Masks Blank mask, Invert mask, Grow or shrink mask, Soften mask edge,
  Combine masks, Sharpen mask, Mask from picture and Picture from mask.
  A **mask** is its own socket (`mask`,
  the `socket-mask` token), kept as a one-channel PNG like a picture;
  only a mask feeds a mask.
- **Twins.** Each simple picture, mask and value node has ComfyUI's
  node as an advanced twin, its own type `comfy.<ComfyUI's class name in
  snake case>`, in ComfyUI's sections Image, Mask and Utilities, with
  ComfyUI's display name, input and output names, defaults and widget
  order: Load Image, Save Image, Preview Image, Upscale Image (By), Crop
  Image, Invert Image Colors, Blend Images, Pad Image for Outpainting,
  Create Solid Mask, Invert, Grow and Feather Mask, Combine Masks,
  Threshold Mask, Convert Image to Mask and back, Text (Multiline or not),
  Int and Float. It is declared from its simple node with what ComfyUI
  names otherwise (`workflow.TWINS`), and runs as that node's op, its
  inputs, choices and outputs renamed: never a second copy. What ComfyUI
  does that the op cannot (Load Image's mask from transparency, Save
  Image's file name, Upscale Image's method) is left out, never faked.
  Template, Seed and the model nodes have no twin. A simple node keeps
  its own name only; ComfyUI's names are its twin's.
- **Node packs.** Picture, mask, text and number nodes of ComfyUI's
  most used node packs, ComfyUI_essentials, ComfyUI-Custom-Scripts, WAS
  Node Suite, ComfyUI-KJNodes and rgthree-comfy (its Display Any and
  Image Comparer, which only show), are Lab nodes of their own
  (`comfy.<pack>.<name>`, declared and run in `packs.py`, their pure
  steps in `pack_ops.py`), advanced, in a section per pack after
  ComfyUI's, with the pack's display name, input names, defaults, ranges
  and choices, its class name as an alias and the pack named in
  `NodeType.pack`. They are Bloom's code written from what each node
  does; none of a pack's code is copied, and KJNodes' GPL is never
  imported. They take one picture, as every Lab node does, and what a
  pack does that the Lab cannot do exactly (a colour space or method
  that does not match, a batch-only input, a node's random functions) is
  left out, never approximated. What a person types is never run: Simple
  Math and Math Expression walk a parsed expression against a whitelist
  of operators, names and functions with bounds on length, depth and
  size (`expressions.py`), and text is found as written, never as a
  regular expression. Nodes that need a model, choose between branches,
  only arrange the canvas (but Reroute), or need fonts (Draw Text) or a mask carried
  through a model (Inpaint Crop and Stitch) are not built. Their steps
  run off the event loop and in time that grows with the pixels, never
  with how winding a mask is (holes are filled by union–find over runs)
  or how wide a blur is (wide ones go through the Fourier transform).
- **A linked number is checked as a typed one.** Before a node runs,
  a number a link gives into a number field is cut to whole for a whole
  field and then held to the field's range and to being finite, failing
  the node with `invalid_value` otherwise: a typed value is checked when
  the workflow is saved, a linked one only exists at run time.
- **Classic nodes** (in ComfyUI's menu sections Loaders, Conditioning,
  Sampling and Latent; Advanced only, as the whole Lab
  is) are ComfyUI's core image pipeline under its display names, with
  Bloom type ids: Load Checkpoint (`sd.load_checkpoint`: the painter's
  model), Load LoRA and Load LoRA (model only) (a library LoRA picked by
  name from those the painter takes, `GET /loras`, with a link to Models ›
  Find), CLIP Text Encode, Empty Latent Image, KSampler, VAE Encode,
  VAE Encode (for Inpainting), Set Latent Noise Mask, Upscale Latent (By),
  CLIP Set Last Layer, Model Sampling SD3, AuraFlow and Flux, Flux
  Guidance and VAE Decode. Starters build text to image, a hires fix
  and an inpaint from them and the twins, so they read as ComfyUI
  throughout.
  Their sockets `model`, `clip`, `vae`, `conditioning` and `latent` are
  **handles**: they name values inside one model manager call and are
  never data, never in `run_events` or the cache. A VAE Decode and the
  nodes that feed it through handles are one **segment**, sent whole to
  the model manager (`POST /v1/images/graph`, through `bloom-sdk`'s
  `generate_image_graph`) with every other input resolved to a value; the
  other classic nodes run as part of the segments they feed, and nothing
  else, nor are they a run's `to`. A segment's result is cached under a
  key of its structure (types, current versions, values; not node ids)
  and of the fold's version, so a change to how a graph is folded never
  reuses a picture drawn the old way. A KSampler without a seed gets one
  drawn by the Lab once a run, the same for every VAE Decode that takes
  its latent, and a second KSampler that samples what a first made has
  the first's (the engine seeds both passes alike); the node shows it
  after the run with **Keep**, which sets it. The segment is cached under
  the seed drawn, so a new run draws again and Keep reuses the picture.
  The manager names the node it refuses, and the run says it there; what
  the manager notes of a picture it drew (a hires fix drawn smaller than
  asked) is the VAE Decode's `done` event's `notes`, shown on the node.
  "Convert to nodes" turns a Generate image without a starting picture
  or references, whose seed output feeds nothing, into the classic chain
  that draws the same picture (guidance a Flux Guidance on each
  prompt); it keeps the node's id on the VAE Decode, so what took its
  picture still does, and a Save to gallery or Preview it fed becomes
  its twin.
- **Node types are versioned.** A type's `version` moves on when its
  inputs change, with a step that rewrites a node of the version before;
  a workflow is migrated when it is read or saved, so the code only ever
  sees current nodes. Each of ComfyUI's nodes lists its class names as
  `aliases` for the menu's search, and they are `advanced` (`sd.*`, the
  nodes of a model manager call, and `comfy.*`, the twins and the
  node packs' nodes): the menu
  (the button, or a right-click or double-click on the canvas, as in
  ComfyUI) lists them apart from the rest, never in one list.
- **The Lab's own limits** are only what it holds or decodes itself, each
  refused with a sentence that says what to do: 200 nodes and a million
  characters a workflow, 20,000 characters a text literal (`too_large`,
  `invalid_value`); 100,000 characters of text a node makes, measured
  before a Template is filled, and a Chat stopped once past it
  (`text_too_long`); pictures it decodes (uploads under 40 MP, kept at
  most 2048 pixels on a side; what a model sends at most 16 MP; Resize from
  16 to 4096 pixels a side; a mask or picture step's result at most
  16 MP, refused before it is made with `picture_too_large`); and 16
  model nodes a run (`too_large`), since
  each holds the one GPU for up to about a minute.
- **Runs** belong to the module's process, not to the page: a run is a
  snapshot of the saved workflow, whole or up to one node ("Run to here":
  that node and what it needs), executed in topological order, one node at
  a time, under `app.busy()`. One run works per person and up to three wait
  (429 `too_many_waiting`); a page starts one run at a time and follows it.
  The result of a model node or Resize is cached for its person for a day,
  under a key of its person, its type's current version, the values it is
  given (a drawn seed as the number drawn, a picture by its SHA-256) and,
  for a model node, the variant serving its slot. A model node without a
  seed asks again each run; a picture is kept under the seed it drew, so
  Keep reuses it. Other Lab ops cost less
  than a lookup. A model busy with other work (429) is asked again after 2,
  4, 8 … up to 30 seconds, its node `waiting` meanwhile, for up to ten
  minutes, then the node fails (`queue_full`): Bloom slows down rather than
  fails. A node that fails skips the nodes it feeds; the others go on and
  the run ends `failed`; a run that breaks outside any node ends `failed`
  with `run_failed`. Cancelling stops the run at once, waiting or working,
  and the model manager drops the job its stream carried. A model call that
  hangs holds the person's queue until they cancel, or until the module's
  idle stop makes the run `interrupted`. A run the module's stop cut short
  is `interrupted`, never resumed: running again reuses the cache.
- **A run is an event log** of its own, `run_events(run_id, seq, type,
  data, at)`: `run` (`queued`, `running`, `done`, `failed`, `cancelled`,
  `interrupted`; with an `error` when no node says why) and `node`
  (`running`, `waiting`, `cached`, `done`, `failed` with a `{code, detail}`
  for people, `skipped`, `cancelled`; with its outputs), served as SSE with
  `seq` ids and replayed after `after` or `Last-Event-ID`; the stream of a
  run that has ended ends after the replay. Progress (a fraction, a chat's
  text so far, a sampling picture's preview from the manager, on the
  Generate image or the KSampler of the pass it comes from) comes live,
  without an id, and is not kept. The stream carries at most the first
  10,000 characters of a text (`runlog.SHOWN_TEXT`), with its whole
  `length` in characters when cut; the next node, the cache and the log
  have it whole, and `GET /runs/{id}/nodes/{node}/outputs/{output}/text`
  serves it to a page that shows or copies it all. Each node
  shows under itself what it made, pictures, masks, texts and numbers, a
  Display Any what it is given and an Image Comparer its two pictures; a
  value its own field shows is not shown twice, and a node folded into a
  segment shows nothing. It has the
  shape of a conversation's log, so a platform run store can replace it
  without changing the Lab's API.
- **Media stays inside the Lab.** Pictures (uploads, results, the gallery)
  are files of its data directory named by their SHA-256 and listed per
  person; only their person reads them. Uploads are decoded two at a time,
  only under 40 MP, and kept at most 2048 pixels on a side, as in Images.
  Results live 24 hours, those of a workflow's last run as long as the
  workflow, the gallery's until deleted; runs tidy at most hourly.
- **On a phone** the canvas's nodes are a list of steps in run order,
  connected through their "from" chips and Connect menus, with results
  inline and Run at the thumb; the graph is a second view.

## Model manager (`apps/models`)

Bloom owns the files, the catalog and the scheduler, and wraps only **leaf
engines** — never another model manager, or two things would own the VRAM.

- **Engines** implement `need` (for a variant on a kind of device: the
  memory it wants for full speed, the least it runs in, and the RAM it keeps
  next to a GPU), `spawn` (given its grant), `health` and `stop` (told
  whether to keep what it saves: not on an unload by hand):
  `llamacpp` (one `llama-server` per loaded model: chat, embeddings;
  a variant with a fixed window saves its one conversation's KV cache on
  stop to `<variant>/kv/` and restores it at its next load, so that a
  restart or a reload costs no re-reading: keyed by model file, window,
  KV type and `llama-server` build, mode 0600, within 4 GiB of disk with
  saves under way, least recently used out, deleted with the variant;
  half a save never stays; a save or restore that fails only starts it
  afresh; an unload by hand saves nothing and deletes the last save),
  `speech` (Bloom worker: faster-whisper STT, Kokoro TTS),
  `sdcpp` (one stable-diffusion.cpp `sd-server` per loaded model: images).
- **Providers** (cloud models): `{id, kind, name, base_url}` and a key, kinds
  `openai`, `gemini`, `openrouter`, `anthropic` (its OpenAI SDK compatibility
  for now; a native adapter with prompt caching later) and `openai_compatible`
  (vLLM, llama.cpp, Ollama: on Runpod, Modal or one's own box), and `bloom`, a
  worker (below). Only `openai_compatible` and `bloom` take a base URL
  (`base_url_fixed` otherwise). The key is AES-GCM encrypted under a key derived
  from `BLOOM_MODELS_SECRET_KEY` (core's `BLOOM_SECRET_KEY`), bound to the
  provider's id and base URL (associated data), never returned (`has_key`) nor
  logged; it protects backups, not a compromised host. Changing the base URL
  needs the key again in the same request (`provider_key_required`), so a saved
  key is only ever sent where it was entered for. A base URL is `https`, except
  on this machine or a private network (`private`, which the dashboard warns
  about); link-local, cloud metadata, multicast and reserved addresses never.
  The name is resolved and checked again at every request, and a provider's
  redirect is never followed (`provider_error`). A provider is saved only once
  it answers `GET /models` with the key (OpenRouter's key is checked at `/key`,
  since its list is public). An admin chooses which of its models roles may use,
  with their features (`tools`, `reasoning`, `vision`, `json_schema`; the kind's
  conservative defaults, OpenRouter's own list). Such a model is the variant
  `<provider>:<model>` (catalog ids hold no colon), with no engine, chat only (a
  worker's, image only). It is not an engine of the scheduler: a request goes
  straight to the provider, takes no memory in the ledger and never shows as
  loaded. Each kind forwards an allow-list of request fields (so nothing turns
  on a provider's own web tools or storage), maps `thinking` to its own control
  (`reasoning_effort`, OpenRouter's `reasoning`, Anthropic's budget,
  `chat_template_kwargs`) for models that declare `reasoning`, always asks a
  stream for usage, sends OpenAI `max_completion_tokens` and OpenRouter
  `data_collection: deny`, and names reasoning text `reasoning_content`. Its
  failures are problems (`provider_key_rejected`, which also marks the provider
  `key_rejected`; `provider_unreachable`; `provider_rate_limited` with
  `Retry-After`; `provider_model_not_found`; `not_a_chat_model`, told by the
  provider's message as OpenAI gives no code for it; `provider_refused`;
  `provider_error`) in the provider's words with the key cut out. A stream that
  fails midway ends with an `error` event and no `[DONE]`, which the SDK raises;
  a client that leaves closes the provider's stream. A role core names in
  `X-Bloom-Local-Only` (a `local_only` slot) is never sent to a provider
  (`slot_local_only`). Removing a provider unbinds its roles and binds each
  again at once to Bloom's local choice: a system role if that model is
  downloaded, an enabled module's slots as on enable. Every signed-in person
  whose request reaches a role bound to a cloud model spends that provider
  account: there is no per-person quota.
- **Bloom workers** (pictures on another GPU): kind `bloom` is another Bloom's
  model manager run alone with its own `BLOOM_MODELS_TOKEN`, as the key; no
  other image or service. It takes a base URL and is stored and checked as
  `openai_compatible` is. It is saved only once its `GET /catalog` answers with
  the key and the API version this manager speaks (`api`; else
  `worker_incompatible`, saying which side to update, or `not_a_worker`). It
  offers its downloaded image variants as `<provider>:<variant>`, capability
  `image`, with the family and `image` settings its catalog declares, kept on
  the provider's model and carried in a plan's `remote`, where core and the Lab
  read them as a local model's. An admin chooses which roles may use them; a
  role's capability must match. A role bound to one forwards
  `/v1/images/generations` and `/v1/images/graph`, validated here by the same
  schemas, with `X-Bloom-Variant` naming the variant and `X-Bloom-Api` the
  version; a worker takes the variant only for an image variant of its own
  catalog, so workers never chain, refuses another version before it reads the
  body (`worker_incompatible`, which marks the provider `incompatible`), and
  core strips every caller's `X-Bloom-*` header. The worker may run on a host
  this Bloom does not control, so its answers are read as closely as a person's
  request: bounded in size (what its pictures can weigh, one picture to a line
  of a stream) and time (a refusal 30 s), validated as this manager's own
  answers and events (sizes and seeds in range), each picture opened as a PNG
  whose decoder says it is within the area Bloom draws the model at, whatever
  its content type says; anything else is `provider_error`. Images opens what it
  keeps as a PNG of at most 16 MP too, as the Lab does. Answers and events are
  then relayed one for one, `variant` renamed; the worker's problems keep its
  code and words, its token cut out, and name the worker where they point at its
  library or data directory (`lora_not_found`, `engine_error`); a model it no
  longer has is `worker_model_missing`; a worker unreachable or refusing the
  token is `provider_unreachable` (saying to check that the worker runs and its
  address) or `provider_key_rejected`. A worker's model it no longer offers
  stays on the provider, so its other models save in one step, marked `missing`
  by a test or a save, and the dashboard offers it to no role. A module slot
  bound to a model of another capability resolves `unsatisfied`. Nothing is
  loaded here and the ledger counts nothing for it. Its LoRAs are the worker's
  library (`GET /providers/{id}/library/entries`, which only core's module API
  calls) for its model's family, as this Bloom's family table knows it (none for
  a family it does not know), under the worker's content limits.
  `X-Bloom-Local-Only` roles are never sent (`slot_local_only`).
  `BLOOM_MODELS_PULL` (variant ids, by commas) downloads what is missing at
  start; an unknown id stops the start. Chat on another GPU stays
  `openai_compatible` (vLLM, Ollama, llama.cpp, or a worker's own `/v1`).
- **Why stable-diffusion.cpp for images**: like `llama-server`, it is one
  small native process per model on ggml, with quantized GGUF weights, CPU
  backends for every x86 level (picked at run time), CUDA, Vulkan and
  Metal, and it runs the models worth running (one-step SD-class models,
  FLUX.2 klein, Z-Image, Qwen Image). Its upstream images ship the
  binaries, so the models image copies them and compiles nothing: the
  Vulkan build for CPU hosts (its CPU backends need no GPU; about 120 MB),
  the CUDA build for NVIDIA. A diffusers worker would add torch and CUDA
  wheels, several GB, to the image and to every host, and would not run
  quantized weights on a CPU. `sd-server` reads the weights on its first
  job, so a load ends with a 64-pixel warm-up job: a load is then measured
  like any other, and a model that cannot run on a device fails there and
  falls back. Its `--max-vram` is its grant less 512 MiB, since the
  budget leaves out the CUDA context (measured at most 487 MiB over a
  budget that binds, decoding in tiles with four reference pictures); a
  model that takes reference pictures is given 192 MiB less, from a
  little above its least (FLUX.2 klein 4B with its encoder in RAM went 646
  over with four), and is reserved that much more RAM; below its weights
  and buffers it keeps weights in RAM and works more slowly. The engine
  decides how a request decodes: in one piece only when the grant is the
  whole want and the catalog says the want was measured in one piece
  (`one_piece`), and the request sends no reference pictures, in tiles
  otherwise (a picture to start from adds little to the peak, each
  reference its own tokens to sampling): decoding in one piece is not bound by `--max-vram`
  (+2.3 GB at 1024², up to 662 MiB over a budget that binds), and one that
  cannot allocate crashes the process. Its RAM need is what the catalog
  measured: `memory.ram_mb` at a full grant and `memory.min_ram_mb` at its
  least, where nearly all its weights wait in RAM, and between them a
  straight line (measured, RAM falls more slowly than the grant rises),
  never below `min_ram_mb` less what the grant adds; without them, 2,560
  MiB, and a line from 600 MiB plus what the least leaves out. A variant
  measured with `memory.encoder_in_ram` keeps its text encoders' weights
  in RAM on a GPU (`--params-backend te=cpu`): they run once per prompt,
  copied in for it, so the GPU holds the diffusion model whole. Each
  instance listens on loopback with a random API key the manager sends,
  and runs in a private empty directory, removed when it stops, that holds
  its DGL scripts and outputs: its DGL routes cannot be turned off.
  Downloads (`--autodl`) stay off, and it gets none of the manager's
  `BLOOM_*` settings. The manager calls only `img_gen`, the job routes and
  `capabilities`.
- **Catalog** (`catalog/*.yaml`): a model has a capability, features, license,
  a `maker` and the `logo` the dashboard shows (default `huggingface`), a
  one-clause `description` and optional longer `details`, and **variants** (engine, source repo/file/revision, sha256, size, memory
  estimate, devices, quality). Each file of an image variant names its
  `component` (`model`, `diffusion_model`, `llm`, `clip_l`, `clip_g`,
  `t5xxl` or `vae`) and may come from its own repo and revision (a shared
  text encoder or VAE), and an image model declares what it can do
  (`image`): its native `size`, and each setting a request may change
  with its default and range (`steps`/`max_steps`,
  `cfg_scale`/`max_cfg_scale`, `guidance`/`max_guidance`,
  `negative_prompt`, `samplers`, `schedulers`, `init_image` with
  `strength`, `mask`, `ref_images` up to 4). A setting it does not declare is fixed: a request that sets
  it is refused, never silently dropped, and modules show only the
  controls that do something. A variant's `memory` (weights, per-1k-context and overhead
  MiB) sums to what it wants for full speed; `memory.min_mb`, only where
  the engine can run in less (`sdcpp`), is the least it is granted on a
  GPU; `memory.one_piece` says an image variant's want was measured
  decoding in one piece (without it, it always decodes in tiles);
  `memory.ref_first_mb` and `memory.ref_mb` are what the first reference
  picture and each past it add to that least, for the request that sends
  them: an instance granted enough
  has the RAM that least needs reserved in place, if free; one granted
  less restarts for it once idle, planned as a first load with itself
  counted as gone, so idle neighbours are unloaded by the usual rules
  (the request cannot run without that memory: it is a need, not growth
  for speed), on its own kind of device: one on a GPU never moves to the
  CPU for it, minutes a picture, when fewer reference pictures would do.
  Unloaded, or loaded unpinned on a slower kind, it answers the same:
  such a request runs on no slower kind
  of device than the model would without its reference pictures
  (`LoadSpec.plain`); moved so to a GPU whose engine then fails, it
  stays on the CPU, as any engine that fails on a GPU does (a pinned
  model is never moved). It is refused only where it could never fit there,
  before it waits, saying how many reference pictures would, down to
  none. Grown either way, it
  keeps the larger least and RAM until it unloads (RAM after such a
  request was not measured to fall back), so a model asked for next
  shares with it at that least, or unloads it where they no longer fit. A
  `llamacpp` variant may be split in shards, carry a vision projector
  (`component: mmproj`, run on the CPU), and declare what Bloom computes
  its placement from: a fixed `context` (never shrunk; refused with a
  sentence where it cannot fit), a `kv_cache` type, `memory.experts`
  (layers whose experts may run from RAM, and what one takes on a GPU;
  those in RAM are reserved there, as they are read every token) and
  `memory.ram_mb` (its own RAM beside a GPU; on the CPU a model's RAM is
  its grant, and only what a request adds, such as LoRAs, is held beside
  it). A model that runs at
  several windows offers one variant per window over the same files: a
  window is chosen by binding, never at load time.
  A chat model may declare `sampling` for thinking and non-thinking
  requests, applied to what a local request leaves unset. A field an
  engine ignores is refused. Admins
  can add local entries in
  `<data dir>/catalog/*.yaml`.
- **Roles**: modules never name a loaded model. System roles are
  `chat.default`, `embed.default`, `stt.default`, `tts.default`,
  `image.default`; a module slot
  is the role `<module>.<slot>`. A role is bound to a catalog variant; admins
  can rebind. Sharing a role is what shares the instance.
- **Resolution** for a slot: the admin's binding (a cloud model only when
  the slot is not `local_only`) → the role's own automatic
  binding while it still satisfies capability + features → the slot's first
  tier that fits (best-quality variant that fits the largest single device,
  only of the tier's `device` kind when it names one);
  a slot without tiers shares `<capability>.default` → unsatisfied, with a
  reason. Defaults for the system roles are tiers too, in `catalog/roles.yaml`.
  Resolution never picks a cloud model, keeps one as an automatic binding,
  or lets a slot share a default role bound to one: what a module sends
  leaves this machine only when an admin bound that module's own role. A
  slot that becomes `local_only` loses its cloud model when its module is
  next enabled or core restarts.
- **Embeddings** are not interchangeable: an embed role records its model and
  dimensions, and rebinding it needs an explicit `acknowledge_reindex`.
  `POST /plan` returns this as a dry run (what will run, where, download size,
  license), which is what the install dialog shows.
- **Hardware**: NVML for GPUs, psutil + cgroup limits for RAM. A device's
  capacity is live: its size, minus what other programs use now, minus a
  fixed reserve (512 MiB per GPU, 1 GiB of RAM), at most the admin's cap.
  Resolution sizes a GPU as if empty, and RAM as three quarters of the
  machine less the reserve (at most the admin's cap), never by what was
  running at start, since every request places its model again: a
  variant whose RAM beside a GPU, at the grant that GPU gives it, does not
  fit there does not fit this computer, said before its download rather
  than refused after it. Only the scheduler reads what is free now.
  A GPU's size leaves out what its driver keeps for itself (NVML's
  `reserved`), which every reading counts as used
  (`BLOOM_MODELS_GPU_MB`, `BLOOM_MODELS_RAM_MB`). It is read before every
  load and on the reaper's 5 s tick. Other programs' memory is `used − ours`.
  NVML attributes memory to our engines' PIDs, also inside the models
  container (it reports container PIDs); each counts at most at its
  reservation, so an engine above its estimate counts against capacity.
  Where NVML lists none of our PIDs, each engine counts as what its device
  grew by during its load, a figure kept only if nothing else on the device
  started, ended or stopped meanwhile; that gives two bounds: busy and
  loading engines at that figure for what is free now, at their whole
  reservation for the reaper and, unpinned, for whether a model could ever
  fit (a pinned one counts as it does for what is free now). In RAM, an
  engine holds what the kernel does not count as available: its
  anonymous and shared
  memory, RSS less file-backed pages, which are available without a
  memory limit (sd-server keeps its weights in shared memory, which
  would otherwise read as other programs'). Its shared memory counts at
  the most it was seen to hold since it loaded, within the shared memory
  RAM holds resident in no engine: the kernel takes shared pages out of
  an engine's RSS under pressure, and they leave RAM only once written
  to swap, or when the engine unmaps them or exits. A
  cgroup's inactive page cache is not use.
  Engines see their GPU with `CUDA_DEVICE_ORDER=PCI_BUS_ID`, NVML's order.
  Resolution sizes models by each GPU's size less the reserve (what other
  programs hold at start must not fix a smaller model or the CPU for good),
  and by the RAM available at start.
- **Scheduler**: a per-device memory ledger of **grants**, single-flight
  loads. A grant lies between the least an instance's variant runs in and
  what it wants (equal for chat, embeddings and speech; a mixture of
  experts runs in less, with as many layers' experts in RAM as the grant
  falls short by, at the same window) and is its engine's
  hard budget; on a GPU it also reserves RAM on `cpu`, the engine's own and
  what the grant leaves out. One pure
  `plan()` decides each request from the ledger and live readings: reuse
  (restarting an idle instance granted less to grow it only where its
  need `regrows`: llama-server only with a fixed window, whose KV cache
  is saved across the restart; and only into free memory: a restart to
  grow never unloads another instance, nor takes the room it left for a
  warm one it unloaded while that one is not loaded again (`awaited`),
  so it never undoes a share; a
  request that cannot run in what its instance holds is no growth for
  speed, and restarts it as a first load would load it), else
  the highest rung of a ladder (free, evict cold, grant less, evict
  warm, leaving the warm room to come back at their least where all
  fit, on the device and in RAM, less on a GPU what its driver will
  hold for the loading engine without listing it, which readings count
  as other programs'; its `shared` note then says so
  while they are warm and not loaded again) that
  any device of the fastest kind offers, else wait in a bounded
  queue, else a slower kind, else refuse with the cause (`Plan.causes`).
  A request waiting for its instance to be idle, to restart it with more
  memory, keeps its place in a line of that instance's own, in the
  queue's bound: later requests for it wait behind it.
  The `Scheduler` reserves the plan atomically, stops victims, starts the
  engine once its devices are read to fit, and measures it; the reaper
  keeps the ledger true, and unloads idle instances for other programs
  only once they take more than half a device's reserve, then until all
  of it is free: the reserve absorbs small unattributed use, and the gap
  keeps it from flapping. What an instance gave up is a **note** in
  `GET /loaded` and its events; while it loads, a note also says why it
  loads again (`reloaded`: unloaded for another model, by name, or for
  other programs; `restarted`: to run faster, or with the memory a request
  needs), and a streamed chat completion that waits
  for the load starts with a `loading` chunk carrying them, which the SDK
  agent hands on as a `loading` event. The rules are in
  [the scheduler](apps/docs/content/docs/concepts/models-and-roles.mdx).
  In `apps/models/app`, `ledger.py` is what is held and what a device may
  hold, `plan.py` the pure ladder and its sentences, and `scheduler.py`
  the operational part (queue, room wait, reaper, events), each with the
  detail in its module docstring. Engines own what is
  theirs: their need on each device kind, and whether what they hold after
  a load is a footprint to learn (llama-server only, at a full grant).
- **Store**: content-addressed `blobs/sha256/<hash>`; resumable downloads with
  hash verification and progress events; references are role bindings; unbound
  variants are reclaimable ("free 12 GB"), unless being downloaded. Sizes to
  download (`download_bytes` of a plan, `bytes_total` of a download) are what
  is still to fetch when asked: files and partial files on disk do not count.
  Each stored variant says what deleting it frees (`frees_bytes`): nothing
  where another complete variant has the same files, as a model's windows do.

API (reached by clients through core at `/api/v1/models/*` and
`/api/v1/inference/v1/*`; core refuses an inference body over 100 MB,
`payload_too_large`, before reading it as JSON):

| Purpose | Endpoints |
| --- | --- |
| Inference | `POST /v1/chat/completions`, `/v1/embeddings`, `/v1/audio/transcriptions`, `/v1/audio/speech`, `/v1/images/generations`, `/v1/images/graph`; `model` is a role; chat takes Bloom's boolean `thinking`, which the manager translates per engine |
| Catalog, hardware | `GET /catalog`, `GET /hardware` |
| Plan, install | `POST /plan`, `POST /downloads`, `GET /downloads`, `DELETE /downloads/{id}`, `GET /events` (SSE) |
| Roles | `GET /roles`, `PUT /roles/{role}`, `DELETE /roles/{role}` |
| Providers | `GET /providers`, `POST /providers`, `GET`, `PATCH`, `DELETE /providers/{id}`, `POST /providers/{id}/test`, `PUT /providers/{id}/models`, `GET /providers/{id}/library/entries` (a worker's; core calls it for modules and does not proxy it) |
| Runtime | `GET /loaded`, `POST /loaded/{id}/unload`, `POST /loaded/{id}/pin` |
| Storage | `GET /storage`, `POST /storage/reclaim`, `DELETE /storage/{variant}` |
| Library | `GET /library/search`, `GET /library/sources/{source}/versions/{id}`, `GET`, `POST /library/imports`, `GET /library/entries`, `DELETE /library/entries/{id}`, `GET`, `PATCH /library/settings`, `GET /library/thumbnails/{id}` |

**Images** (`POST /v1/images/generations`, OpenAI's shape): `prompt`, `n`
(1–4), `size` (`WxH` or `auto`), `seed`, and what the bound model declares
of `steps`, `cfg_scale`, `guidance` (distilled), `negative_prompt`,
`sampler`, `scheduler`, `init_image` with `strength`, `mask_image` and
`ref_images` (pictures as base64 PNG, JPEG or WebP, at most 16 MP; the
manager decodes them itself and sends the engine PNGs it made, cropped to
the size drawn or, for references, shrunk to share 1 MP; a request with
references decodes in tiles). Anything else is
refused before the model loads, with a sentence: `feature_unsupported`,
`parameter_out_of_range`, `negative_prompt_unused` (CFG scale 1),
`init_image_required`, `invalid_image`. It is answered with `b64_json`
PNGs, each with its `seed` (image *i* uses `seed + i`; one is drawn when
none is given), and the `size`, `steps`, `cfg_scale`, `guidance`,
`strength`, `sampler`, `scheduler`, `model` and `variant` used, defaults filled in.
Core's module plan (`GET /module/models`) carries each image slot's
`image` features, so a module knows what its model can do. The Images
module keeps with every picture its recipe, a versioned JSON of what the
person chose (prompt, shape, the settings they set, the pictures given by
input id) with the seed drawn and the model and variant that drew it; a
setting left to the model stays unset, so a recipe used on another model
takes that model's defaults. What the model used is kept apart (`made`).
A picture given is deleted with the last picture that uses it, or after a
day if none does; see `modules/images/README.md`. Its Advanced composer changes the painter's
model by rebinding the slot (for everyone, with `models:choose`). A
`size` is kept as asked up to the model's native area and scaled down,
aspect kept, beyond it; sides are multiples of 16. With `stream: true` the
answer is server-sent events: `image_generation.progress` (`progress` from
0 to 1, `stage`), one `image_generation.completed` per image, or `error`
(`code`, `detail`). With `previews: true` as well (off by default, so a
caller that does not show them pays nothing) the engine is asked for a
projection of each step's latent to colour (`sd-server`'s `proj`, nearly
free), and the stream carries `image_generation.preview` (`index`, `pass`,
`step`, `total_steps`, a WebP of at most 256 pixels a side): only the latest
at each poll, each step once, made small here off the event loop; one that
cannot be read is dropped, never an error. `sd-server` counts passes over
the whole job, picture after picture; the manager splits them into the
picture's `index` and its `pass` (2 a hires fix's second). A worker's
previews are checked as its pictures are (decoded, a WebP within that size
and 64 KiB, of a picture and pass asked for), with room for them in its
stream's bound. A worker is asked for previews only when its catalog says
`previews: true`; one of the release before is sent none and draws without.
The instance is busy for the whole generation, which
the manager drives through `sd-server`'s job API and cancels when its
client goes away. `notes` (on the answer and on each `completed` event)
say what the pictures gave up: the instance's notes, `restarted` when
the request waited for its model to restart, and `tiled` when it decoded
in tiles to fit a grant below its want.

**Image graphs** (`POST /v1/images/graph`) take the same picture as a
graph of ComfyUI's classic nodes (`app/graph.py`): `model`, `stream` and
`nodes` by id, each a `type` (`sd.load_checkpoint`, `sd.encode_prompt`,
`sd.load_lora`, `sd.load_lora_model_only`, `sd.empty_latent`,
`sd.sampler`, `sd.vae_encode`, `sd.vae_encode_inpaint`,
`sd.set_latent_noise_mask`, `sd.latent_upscale(_by)`,
`sd.clip_set_last_layer`, `sd.model_sampling_{sd3,auraflow,flux}`,
`sd.flux_guidance`, `sd.vae_decode`) with its `inputs`, literals or
links `{"from", "output"}` typed by socket. One compiler, in layers: the
schema checks each node; `lower` follows the links from the one VAE Decode into frozen IR values, refusing a broken or
mistyped link with `invalid_graph`; a back-end turns the IR into a
request. Back-end B, the only one so far, folds the IR into one
`images/generations` request, so the answer, the checks, the memory and
the stream are that endpoint's: CLIP Text Encode is the prompt or the
negative prompt, sent as typed as Generate image sends it (empty is
none), Empty Latent Image the size, VAE Encode the starting picture at
its own proportions (both sizes scaled down to the model's native area
and rounded to 16, as a plain request's are), KSampler the seed, steps,
CFG, sampler and scheduler. A chain of Load LoRA nodes is the
request's `loras`; as the engine applies a LoRA at one strength, a
Load LoRA whose LoRA changes the text encoder needs its two strengths
equal, and a LoRA is the same before or after Model Sampling or CLIP Set
Last Layer, as in ComfyUI. `denoise` means what it means in ComfyUI:
the sampler runs the last `steps` steps of a schedule of `int(steps /
denoise)`, which B asks of `sd-server` as that many steps and a
strength its templates turn back into exactly `steps` (they keep
`min(floor(total × strength) + 1, total)`). A second KSampler on what
the first made, directly or through an Upscale Latent, is `sd-server`'s
`hires` pass (its steps, a strength found the same way, the upscale's
size and method), which shares the first's prompts, CFG, sampler,
scheduler, model, LoRAs and seed, so the two must agree; both passes are
scaled together so the second fits the model's native area, and the
picture's notes then say so (`scaled`, with both sizes). A mask
(Set Latent Noise Mask, or VAE Encode (for Inpainting), which greys the
picture and grows the mask as ComfyUI does) is `mask_image`, worked out
at the size drawn. CLIP Set Last Layer is `clip_skip`, Flux Guidance
`guidance`, and a Model Sampling node `flow_shift`, each only on a model
whose catalog entry declares it (`clip_skip`, `model_sampling`: the
schedule the engine shifts it by). What B cannot say (a third sampler,
two passes that disagree, an upscale by area, bislerp or with a crop, a
mask between passes or over an empty latent, prompts from two CLIP
layers, a shift the model does not take as that node's, denoise below 1
without a starting picture, a VAE Decode straight from a latent it did
not sample) is refused with `not_expressible` and a sentence saying
what to change, and every refusal of a graph names its `node`. The
handles never leave the request; Bloom's engine reads no workflow and no
node ever becomes engine source.

**The library** (`app/library.py`, Models › Find in the dashboard) holds
LoRAs found on Civitai or Hugging Face, and single-file checkpoints found
on Civitai (`kind`: `lora` or `checkpoint`; Hugging Face marks no file as
a whole checkpoint, so asking it for one is `filter_unsupported`). Search
and an offer show, before anything downloads, the name, creator, licence
in words, the disk it costs and leaves free, the family and the trigger
words, or why Bloom refuses it. Search sorts and filters as each source
can without a key (`sort`, Civitai's `period`, kind of LoRA and `rating`,
`tag`, `creator`), typed and checked here and never passed on raw; one a
source lacks is `filter_unsupported`, and none widens what the settings
allow: a `rating` past the ceiling is `rating_above_ceiling`, and a result
counts by its most mature level. A page asks the source for 100 and, while
fewer than 20 are left once what Bloom cannot use is taken out, for its
next, at most three times (a call of 100 takes Civitai 4 to 5 seconds); a
later call that fails ends the page with what was found. Two searches
reach the sources at a time, so a script cannot multiply that load, and a
source silent for 30 seconds is given up on. Cards carry the source's
downloads, likes and date, and each family its maker's `logo`. Browsing
needs no key; a Civitai offer made without one asks the download (not
followed, its body not read, within 5 seconds, through the same https and
private-address checks as any fetch) whether Civitai answers 401, and says
`key_required` if so; the answer is kept five minutes per version. Content
is the admin's call, with safe defaults: content past the ceiling
(`max_level`: PG-13 by default, then R, X or XXX; Civitai content not
rated yet counts as R) and models of real people (`allow_real_people`, off
by default) are refused until an admin changes the settings, who is then
responsible for what they add. Whatever the settings, Bloom refuses a
minor in anything past PG-13, a pickle or a file whose scans failed (they
can run code), an archived, taken-down or early-access version, a family
the engine at the pin cannot apply LoRAs to, and a disk left under 10 GB
free, or a tenth of a smaller disk (counting running imports). Hugging
Face rates nothing and marks no real people or minors, so its offers say
Bloom cannot check what they depict. Thumbnails are fetched here, four at
a time and each within 20 seconds, and re-encoded as WebP, decoded two at
a time and none past 4096 by 4096 pixels, since their RAM is outside the
ledger; past PG they are blurred until a person clicks to see them
(`reveal`), and none past the ceiling is served. Redirects are followed
only over https and never to this machine or a private address: not by
name (`localhost.` too), not by any numeric spelling of an address, and
not by the address actually connected to, so a name resolving there, or
rebound to it, is refused. An import streams into the blob store capped at
the source's size (one writer per blob at a time, shared with catalog
downloads), checks its SHA-256, reads only the safetensors header and
decides the family from its own tensor names (90% of its layers must match
an installed variant, `lora_incompatible` otherwise); it is then an entry,
`<data>/catalog/added/<id>.yaml`, deleted unless a picture uses it
(`in_use`). A checkpoint (`app/checkpoint.py`) is taken for SD 1.5 and
SDXL (Pony, Illustrious and NoobAI are SDXL) when its one file holds the
diffusion model, text encoders and VAE; the header decides, and the
source's claim is only shown beside it. Inpainting, pix2pix, refiner,
v-prediction and Playground v2.5 (EDM) files and a diffusion model alone
(a GGUF file among them) are `checkpoint_unsupported`, SD 2 and other
families `family_unsupported`, a header of nothing Bloom knows
`checkpoint_unrecognized`, and a family with no measured catalog model
`family_unmeasured`. Civitai lists a whole checkpoint's primary file as
"Model" or, on older versions, "Pruned Model". Its offer adds the settings
it draws with (`image`: ComfyUI's defaults for the family, with low steps
and CFG for a distilled base, Lightning, Hyper or LCM, and the `lcm`
sampler only for LCM; Civitai's SDXL Turbo base is not offered, since
Turbo, distilled at 512 px without guidance, was never measured here) and,
for SDXL, the shared fp16-fix VAE it downloads first (`vae_bytes`), unless
the admin asks, in Advanced, for the checkpoint's own (`own_vae`). It is
then also a catalog model with `origin` (`source`, `url`, `entry`),
assignable like any image model: its memory is its family's measured
model's, with the overhead × 1.25, always tiling (`min_mb`), until its own
first three plain pictures teach it: then max(prior, learned + 10%).
Deleting it is refused while a role is assigned to it or it is loaded
(`in_use`, saying where), and a variant whose file has gone is
`entry_file_missing`. The Civitai key and Hugging Face token are
admin-entered, write-only, encrypted with `BLOOM_SECRET_KEY`, and sent
only to their own host, never across a redirect. A source's 429 is
`source_rate_limited` with its `Retry-After`. Families (`family` on a
catalog model) that take LoRAs: SD 1.5, SDXL, FLUX.1, FLUX.2 klein 4B and
9B, Z-Image, Qwen-Image and Chroma; SDXS and SD 3 do not, and say why. SD
1.5 and SDXL take checkpoints (`checkpoints`); the others say why not
(`why_no_checkpoints`): their files mostly hold the diffusion model alone.

Images and graphs take `loras: [{id, strength}]` (at most 8): the manager
hard-links each entry's blob into the instance's own `--lora-model-dir` for
the request, so nothing a person types becomes a path; `<lora:…>` tags in
a prompt are stripped with a `lora_tag_ignored` note. A LoRA is priced
before the load, by how sd.cpp at the pin applies it, decided from the
model's own tensor types (`resolve_lora_mode`): on a model with any
quantized weight (GGUF block types, fp8 E5M2) it is applied as the
model samples, priced as measured on FLUX.2 klein 4B q4_0, its file on
the GPU's minimum and its file plus 64 MiB in RAM; on any other it is
merged into the weights. sd.cpp keeps a merged copy of the weights for
every set of LoRAs and strengths it is asked for, until it stops (its
model cache, measured: +1.8 to +5.8 GB of RAM a set on SDXL, freed
by nothing else), so a request that merges LoRAs runs only on an
instance that merged the same set (`LoadSpec.merged`), or none yet, which
takes it in place where there is room for what it adds, keeping whatever
larger least and RAM it grew for: any other restarts, as a need, with a
`restarted` note saying why it is slower, and a request without LoRAs
runs on any. A set needs no more than the last did beside its least, so
while a model the instance left room for may come back, it restarts in
what it held and keeps leaving that room; a first set too, where in place
it would take that room on its GPU, unless such a restart does not fit
either. Whatever it grows for, in place or restarted, it stays on the
devices it may still use: one that failed on the GPU stays on the CPU.
Merged, they are priced as measured on SDXL Lightning fp16, from its
least to its want: in RAM their files plus 1.4 times the weights they
change, and on the GPU 4.5 times their files more on its want and its
least, which `--max-vram` leaves out, as it overshot the budget by that
much. A grown reservation stays with the instance until it restarts or
unloads, and a neighbour never takes that room. That RAM is held beside
the grant on any device (`Need.ram_mb`, which on the CPU is only ever a
request's addition), so a loaded instance reserves it in place or
restarts for it as for reference pictures, and, as with them, a request
with LoRAs runs on no slower kind of device than the model alone
(`LoadSpec.plain`). Where it
cannot fit, it is refused (`insufficient_memory`) naming the LoRAs, and
saying whether fewer LoRAs, fewer reference pictures, either or both
would fit. Core passes the library on under `/api/v1/models/library`
(browse with `models:read`, change with `models:manage`) and tells a
module the LoRAs its slot's model takes (`GET /module/models/{slot}/loras`,
`app.models.loras`).

`models` trusts its caller (core) via a shared secret, `BLOOM_MODELS_TOKEN`.
It runs on Python 3.13, the newest version its speech dependencies support, and
keeps its own state in SQLite so it needs nothing but a data directory.

## Dashboard (`apps/web`)

React Router SPA, Tailwind v4, shadcn/ui, generated client from core's
OpenAPI. Monochrome with grainy colour art (`Art` in `@bloom/ui`); colour
otherwise only for state, and for data types and the positive/negative
prompt on the Lab's canvas (sockets and wires, the `socket-*` tokens;
prompt headers, the `node-*` tokens). Light and dark, Inter, large radii,
generous padding, quiet transitions. In production core serves the built
files.

Screens: setup (first admin, the modules to start with, a chat model), sign
in, accept invitation, home, modules (catalog, a module's page, install dialog
with what the module may do and reach and the model plan; a module that asks
for more than was approved says what, and only "Allow and turn on" enables
it), a module (`/m/{id}`), models (overview of hardware and
what is loaded, library, assignments of models to roles, providers of cloud
models, storage), people (people, the roles
editor, invitations), connectors (list, add dialog, a connector), activity
(calls waiting for approval, the audit log), settings (profile, the
assistant's grants, devices and pairing QR, connect your tools: MCP and
OpenAI addresses and access tokens, system, with the sandbox tier), and the
public `/pair` page.

Everything above exists in both modes. Simple keeps each screen to its
outcome; Advanced adds, inside `<Advanced>`, ids, raw payloads, logs,
measurements and the technical rows (the MCP and OpenAI addresses, "New
token", "Install from Git", the sandbox tier, Models › Assignments and
Providers). Wherever a cloud model is bound and answers (Models › Overview
"Ready", Assignments, a module's Models section, the chat's composer), both
modes say "Leaves this machine" with the provider: consent is never
Advanced-only. Binding a role to a cloud model first confirms which
modules will start sending data to which provider. The bridge's
`slotModels` gives each `SlotModel` its `remote` (provider name and host)
for the module to say so, and its `model` id, so a module can name what
made something. Wherever a model or cloud provider is named, `ModelMark`
(`@bloom/ui`) shows its maker's mark from the data's `logo`, never from
its id, or the maker's first letter when `logo` names no maker's mark;
other products' marks are `BrandLogo`. A module with `ui.advanced`
is listed in the sidebar, ⌘K and "Jump back in" in Advanced only; its page
opened in Simple says it is part of Advanced, with the way to turn it on.
The switch is in Settings › Profile, the user menu and ⌘K, and takes effect
at once, in open module frames too.

The Assistant is the `chat` module in the frame like any other; the dashboard
keeps no conversations, it lists the chat's items (recent chats in the
sidebar, "All chats", chats in ⌘K) and gives the chat a top bar with its
title, rename and delete. Home is a composer, with the person's other
modules that have a UI below it ("Jump back in"). The chat's page stays
mounted, hidden, under Home; sending hands it the message (`compose`) and
the composer travels to the chat's dock while the page fades in, so the
chat starts in place, with no reload. The palette's "Ask Bloom" opens Home
with the prompt in the router's location state, which Home sends; a link
from outside Bloom cannot set it, so no link sends a message as the person.
Its suggestions follow what the person may do and has: "Make an image"
only while the Images module is usable. A
command palette (⌘K) reaches every page, module and common action.

## Mobile

A native Expo app, later. It pairs by QR, keeps a device token, and shows
module UIs in a WebView through the same bridge. Nothing in the server is
web-only; that is the part that must be right now.

## Deferred, on purpose

Masks drawn in Images (the API takes them), LoRAs in Images' composer,
LoRAs with different model and text-encoder strengths, checkpoints from
Hugging Face and of families other than SD 1.5 and SDXL, choosing an image
model per request rather than per slot, splitting a model over
several GPUs, AMD/Intel GPU support, a module registry and signing,
module-to-module calls other than through tools, home-screen widgets,
container-per-module sandboxing, remote access/VPN. For the Lab: tool
nodes, runs that act with a person's delegation or a run grant, editing by
the assistant, checkpoints, classic nodes beyond the core
pipeline and a back-end that runs any graph of them (sd.cpp's DGL),
a larger second pass than the model's native area (priced, tiled),
choosing a checkpoint per node, batches, vision models (`onnx`),
ComfyUI import and sharing workflows as apps. For the agent: stdio and OAuth
connectors, OAuth and elicitation for Bloom's own MCP server, runs
without a person (schedules, triggers, run grants), sub-agents, memory, embedding-based tool retrieval, per-tool "always
allow". A typed query layer (ORM) for module databases: isolation comes from
each module's own database, and SQL with Pydantic models is enough for now.
A memory limit on the models container: under one, the cgroup counts
the page cache an engine reads (mapped weights, Qwen4's 19 GB) as used,
but the engine's own RAM leaves file pages out, so they would read as
other programs' while it is loaded and not be freed when it unloads;
the engine's file pages would have to count as its own there first.
For Bloom workers: managing a worker's models and library from this
Bloom's dashboard (its downloads and LoRAs are its own, through its API),
a worker's loaded state in Models, scale-to-zero of a worker, and speech
or embeddings through kind `bloom` (chat goes through `openai_compatible`).
