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
3. **Isolation by process, honesty about trust.** A module is its own process
   with its own virtualenv and a scoped token. That is isolation, not a
   sandbox: installing a module is an admin decision.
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
│ /sdk/v1/*              ▼             │      │  external URL  │
│   module processes (uv venv each)    │      └────────────────┘
└──────────────────────────────────────┘
        │
     postgres (core only)
```

Three containers: `postgres`, `core`, `models`. Only core is published. Module
processes are children of core. Engines are children of `models`. On macOS,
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
- **Roles and permissions**: a role is a set of permissions and the modules it
  may open (`"*"` or a list of module ids). Permissions are a fixed catalog
  (`app/permissions.py`): `settings:read|manage`, `modules:read|use|manage`,
  `models:read|manage`, `users:manage`, `connectors:use|manage`, `agent:use`,
  `audit:read`. Built-in roles `admin` (everything) and `member` (read and use,
  personal connectors, the assistant) are immutable; others are created with
  `users:manage`. Every route declares the permission it needs
  (`deps.require`, published as `x-bloom-permission`); module requests, UI
  tokens and module listings check the role's modules (`modules:manage` opens
  all). A change applies at once. Someone always holds `admin`.
- **First run**: `GET /setup/status` says whether setup is needed.
  `POST /setup` creates the first admin. The claim is atomic (a single
  transaction that fails if any user exists). If `BLOOM_SETUP_TOKEN` is set, it
  must be supplied. After that, registration is closed: admins create
  **invitations** (single-use links) for other users. Looking one up says
  who sent it and the instance's name.
- **Devices** (mobile pairing): a signed-in user creates a pairing
  (`POST /devices/pairings`), which returns a link,
  `<public URL>/pair?code=<single-use, 10 min>`, shown as a QR code and
  shareable; the app opens it as a deep link. The same code also comes as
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
| auth | `POST /auth/login`, `POST /auth/logout`, `GET /auth/me`, `PATCH /auth/me`, `POST /auth/password` |
| users (`users:manage`) | `GET /users`, `PATCH /users/{id}` (name, `role_id`), `DELETE /users/{id}` |
| roles | `GET /permissions` (signed in); `GET /roles`, `POST /roles`, `PATCH /roles/{id}`, `DELETE /roles/{id}` (`users:manage`) |
| invitations | `GET /invitations`, `POST /invitations`, `DELETE /invitations/{id}` (`users:manage`); `GET /invitations/lookup/{token}`, `POST /invitations/accept` (public) |
| devices | `GET /devices`, `DELETE /devices/{id}`, `POST /devices/pairings`, `POST /devices/pair` (public) |
| modules | `GET /modules`, `GET /modules/{id}`, `POST /modules` (install), `POST /modules/{id}/enable`, `POST /modules/{id}/disable`, `DELETE /modules/{id}`, `GET /modules/{id}/plan`, `GET/PUT /modules/{id}/settings`, `GET /modules/{id}/logs`, `POST /modules/{id}/ui-token` |
| models | `/models/*` — the model manager's API re-declared as typed endpoints (`models_*`), so the dashboard's client stays generated (`models:read`, `models:manage`) |
| inference | `/inference/v1/*` — OpenAI-compatible, gateway to the model manager |
| tools | `GET /tools?q=&limit=`, `POST /tools/{name}/calls` (200, or 202 awaiting approval), `GET /tools/calls/{id}?wait=` (user or delegated module); `POST /tools/calls/{id}/approve`, `/deny` (the user's own session only); `GET /audit` |
| agent | `GET /agent/grants`, `PUT /agent/grants` |
| connectors | `GET /connectors`, `POST /connectors`, `PATCH /connectors/{id}`, `DELETE /connectors/{id}`, `POST /connectors/{id}/refresh` (`connectors:use`; shared and private-network ones `connectors:manage`) |
| system | `GET /system/info`, `GET /events` (SSE: `module.state`, `module.event`, `tool.approval_requested`, `tool.approval_resolved`, and the model manager's `download.*`, `instance.*`, `role.*`) |

A `downloading` module carries `download` (bytes done and total of the
downloads it waits for), so every user sees its progress; plan, settings and
logs stay admin-only. `module.state` is sent again as that progress moves.

Errors are RFC 9457 problem documents with a stable `code`.

### Tools

One registry of things Bloom can do, for the assistant and scripts alike. A
tool has a name, title, description, JSON Schema input, permission and risk
(`read`, `write`, `destructive`).

- **Core**: routes opted in with `openapi_extra=deps.tool(risk)`, named
  `core.<operation id>`, needing the route's permission. Never setup, sign-in
  and out, passwords, pairing, tokens, roles, users' roles, agent grants or
  connector secrets. They run in process, as the calling session.
- **Modules**: `@app.tool` functions, served at `GET /_bloom/tools` (read when
  the module starts) and `POST /_bloom/tools/{name}`; named `<module>.<tool>`,
  needing `modules:use` and the role's modules. The proxy refuses `/_bloom`.
- **Connectors**: below; named `mcp.<connector>.<tool>`, needing
  `connectors:use`.

A user calling with their own session acts as themself: their role decides,
nothing asks. A module with the `tools` permission calls with its token and
`X-Bloom-Delegation`, which the proxy adds to each user request it forwards to
such a module: random, stored hashed, bound to module and session, 15 minutes
renewed on use, gone at sign-out. Its authority is the intersection of the
user's permissions (which must include `agent:use`), the user's **agent
grant** for the tool's permission (`allow`, `ask`, `deny`; defaults: read
allow, write ask) and the risk: destructive always asks, and once a
connector's result entered a run (`run_id`), its later writes ask. An asked
call waits as `awaiting_approval` with its arguments frozen for 10 minutes,
then `expired`; only the user's own session approves or denies it. Arguments
are checked against the schema (422 `invalid_arguments`). Every call,
refused and invalid ones included, goes to an append-only audit log with
secret-looking arguments redacted; `audit:read` sees everyone's.

### Agent

The SDK's `bloom_sdk.agent.Agent(slot, instructions, tools, app=...)` is the
loop, on the gateway's OpenAI tool calling and core's tool gateway: pinned
tools plus the best lexical matches of the question plus `find_tools`, one
call per turn, one repair turn for bad arguments, results cut to 4,000
characters, a step cap. It yields `delta`, `tool_call`, `approval_required`,
`tool_result`, `done` and `error` events. A slot whose catalog model lacks the
`tools` feature answers `tools_unsupported`, and the agent falls back to plain
chat with a `tools_unavailable` notice. The first-party Assistant (module
`chat`) is this loop and keeps each reply's tool calls with the conversation.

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

[tool.bloom.ui]
entry = "ui/dist/index.html"    # the build of ui/, made with @bloom/ui
sdk = 1                         # the @bloom/ui major version it targets

[[tool.bloom.models]]
slot = "summarizer"             # code says models.chat("summarizer", ...)
capability = "chat"             # chat | embed | stt | tts | image
features = ["json_schema"]      # optional
required = true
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
renders the form from its JSON Schema. Core reads the schema at every start of
the module and keeps it, so reading settings does not start an idle module.
The module's API object carries `authors` from `[project]` and `first_party`
(shipped with Bloom).

### Lifecycle

```
install(git URL @ ref | local path) → installing (uv sync) → disabled
disabled → enable (bind model slots, start missing downloads)
        → downloading → idle | blocked(reason)
idle ⇄ starting → running → idle (after idle_timeout)
running → crashed → restart with backoff ×3 → failed
disabled → uninstall (code + venv removed; data and roles kept unless purge)
```

Enabling always binds the module's roles and downloads what is missing; the
module is `downloading` until its required models are on disk. A failed or
cancelled download leaves it `blocked` with the reason; enabling again retries.
An always-on module (`idle_timeout = 0`) starts as soon as it may run: when
enabled with its models present, when its downloads complete, and when core
starts.

### Process contract

Core starts a module with `uv run --project <dir> python -m bloom_sdk.run`
and this environment:

| Variable | Meaning |
| --- | --- |
| `BLOOM_MODULE_ID` | The module id |
| `BLOOM_SOCKET` | Unix socket path to serve ASGI on |
| `BLOOM_CORE_URL` | Base URL of core, for calls back |
| `BLOOM_MODULE_TOKEN` | Bearer token for those calls; valid for this run only |
| `BLOOM_DATA_DIR` | The module's private, persistent directory |

- Ready when `GET /_bloom/health` answers on the socket. The module also serves
  `/openapi.json`, `GET /_bloom/settings-schema` and its tools at
  `GET /_bloom/tools` and `POST /_bloom/tools/{name}`. Only core calls
  `/_bloom`.
- Core proxies `/api/modules/{id}/{path}` to the socket (streaming both ways,
  SSE and WebSocket included) and adds `X-Bloom-User-Id`, `-Name`, `-Email`,
  `-Role` (the role's name), and `X-Bloom-Delegation` for a module with the
  `tools` permission. Only core can reach the socket, so the module trusts
  these.
- With its token, a module may call: `/api/v1/inference/v1/*` (its slots as the
  `model` field), `GET/PUT /api/v1/module/settings`, `POST /api/v1/module/events`,
  and with a delegation `GET /api/v1/tools`, `POST /api/v1/tools/{name}/calls`,
  `GET /api/v1/tools/calls/{id}`. Nothing else.
- Module data: `BLOOM_DATA_DIR` (the SDK offers a SQLite database with numbered,
  forward-only SQL migrations in `migrations/`). No access to core's database.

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
  `user`, `theme` (+ change events), `locale`, `platform`
  (`web|ios|android`), `fetch`/`api` (`get/post/put/patch/delete`; prefixes
  `/api/modules/{id}`, attaches a 10-minute module-scoped token minted by
  `POST /modules/{id}/ui-token`, refreshes it over the bridge), `route` +
  `navigate()`, `toast()`, `confirm()`, `setTitle()` (what the page shows;
  the host puts it after the module's name, so it should not repeat it).
- The `connect` reply lists optional host `features`. `recordAudio`: the
  host records from the microphone with its own recorder (a sandboxed page
  may not) and returns a `Blob`; offered only in secure contexts (HTTPS or
  localhost). `approveToolCall(id)`: the host reads the tool call from core,
  shows it, and approves or denies it with core as the user; the page only
  learns `approved`, `denied` or `expired`. `navigate(path, {host: true})` opens a
  dashboard page from an allow-list (`HOST_ROUTE`: `/`, `/models`,
  `/modules`, `/modules/{id}`, `/settings`, optional `?tab=`). A refused
  request rejects with `BloomBridgeError`, `code` `cancelled`, `denied` or
  `unavailable`.
- The same page runs in the mobile app's WebView; only the transport differs.

Runtime-loaded React components and server-driven UI are deliberately out:
the first makes React a permanent ABI and puts third-party code in the admin's
origin; the second grows into a second framework.

## Model manager (`apps/models`)

Bloom owns the files, the catalog and the scheduler, and wraps only **leaf
engines** — never another model manager, or two things would own the VRAM.

- **Engines** implement `estimate`, `spawn`, `health`, `stop`:
  `llamacpp` (one `llama-server` per loaded model: chat, embeddings),
  `speech` (Bloom worker: faster-whisper STT, Kokoro TTS),
  `external` (any OpenAI-compatible URL).
- **Catalog** (`catalog/*.yaml`): a model has a capability, features, license
  and **variants** (engine, source repo/file/revision, sha256, size, memory
  estimate, devices, quality). Admins can add local entries in
  `<data dir>/catalog/*.yaml`.
- **Roles**: modules never name a loaded model. System roles are
  `chat.default`, `embed.default`, `stt.default`, `tts.default`; a module slot
  is the role `<module>.<slot>`. A role is bound to a catalog variant; admins
  can rebind. Sharing a role is what shares the instance.
- **Resolution** for a slot: the admin's binding → the role's own automatic
  binding while it still satisfies capability + features → the slot's first
  tier that fits (best-quality variant that fits the largest single device);
  a slot without tiers shares `<capability>.default` → unsatisfied, with a
  reason. Defaults for the system roles are tiers too, in `catalog/roles.yaml`.
- **Embeddings** are not interchangeable: an embed role records its model and
  dimensions, and rebinding it needs an explicit `acknowledge_reindex`.
  `POST /plan` returns this as a dry run (what will run, where, download size,
  license), which is what the install dialog shows.
- **Hardware**: NVML for GPUs, psutil + cgroup limits for RAM; admin-overridable.
- **Scheduler**: per-device memory ledger, single-flight loads, 10% headroom.
  Load on demand; unload after keep-alive (default 5 min); evict idle instances
  LRU; pinned instances stay; if only busy instances block, queue (bounded,
  then 429 + `Retry-After`); CPU fallback if the variant allows. Estimates are
  priors: actual usage is measured after load and remembered.
- **Store**: content-addressed `blobs/sha256/<hash>`; resumable downloads with
  hash verification and progress events; references are role bindings; unbound
  variants are reclaimable ("free 12 GB"), unless being downloaded. Sizes to
  download (`download_bytes` of a plan, `bytes_total` of a download) are what
  is still to fetch when asked: files and partial files on disk do not count.

API (reached by clients through core at `/api/v1/models/*` and
`/api/v1/inference/v1/*`):

| Purpose | Endpoints |
| --- | --- |
| Inference | `POST /v1/chat/completions`, `/v1/embeddings`, `/v1/audio/transcriptions`, `/v1/audio/speech`; `model` is a role; chat takes Bloom's boolean `thinking`, which the manager translates per engine |
| Catalog, hardware | `GET /catalog`, `GET /hardware` |
| Plan, install | `POST /plan`, `POST /downloads`, `GET /downloads`, `DELETE /downloads/{id}`, `GET /events` (SSE) |
| Roles | `GET /roles`, `PUT /roles/{role}`, `DELETE /roles/{role}` |
| Runtime | `GET /loaded`, `POST /loaded/{id}/unload`, `POST /loaded/{id}/pin` |
| Storage | `GET /storage`, `POST /storage/reclaim` |

`models` trusts its caller (core) via a shared secret, `BLOOM_MODELS_TOKEN`.
It runs on Python 3.13, the newest version its speech dependencies support, and
keeps its own state in SQLite so it needs nothing but a data directory.

## Dashboard (`apps/web`)

React Router SPA, Tailwind v4, shadcn/ui, generated client from core's
OpenAPI. Monochrome, light and dark, Inter, large radii, generous padding,
quiet transitions. In production core serves the built files.

Screens: setup (first admin), sign in, accept invitation, home, modules
(installed, install dialog with the model plan), a module (`/m/{id}`), models
(hardware, library, roles, loaded, storage), settings (profile, users and
invitations, devices and pairing QR, system).

## Mobile

A native Expo app, later. It pairs by QR, keeps a device token, and shows
module UIs in a WebView through the same bridge. Nothing in the server is
web-only; that is the part that must be right now.

## Deferred, on purpose

Image generation (the `image` capability is reserved), splitting a model over
several GPUs, AMD/Intel GPU support, a module registry and signing,
module-to-module calls other than through tools, home-screen widgets, OS-level
sandboxing of modules, remote access/VPN. For the agent: stdio and OAuth
connectors, Bloom as an MCP server (`/mcp` with personal access tokens),
background runs, sub-agents, memory, embedding-based tool retrieval,
per-tool "always allow".
