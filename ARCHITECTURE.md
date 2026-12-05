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
packages/sdk-js  @bloom/sdk: bridge + styles a module's UI loads (/sdk/v1/)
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

## Core (`apps/core`)

Python, FastAPI, SQLAlchemy 2, Alembic, PostgreSQL. All routes under `/api/v1`,
operation id = endpoint function name.

### Identity

- **Passwords**: argon2id. **Sessions**: opaque random tokens, stored hashed,
  sent as an `httpOnly; SameSite=Lax` cookie `bloom_session` (web) or as
  `Authorization: Bearer` (devices). No JWT for users.
- **Roles**: `admin`, `member`.
- **First run**: `GET /setup/status` says whether setup is needed.
  `POST /setup` creates the first admin. The claim is atomic (a single
  transaction that fails if any user exists). If `BLOOM_SETUP_TOKEN` is set, it
  must be supplied. After that, registration is closed: admins create
  **invitations** (single-use links) for other users. Looking one up says
  who sent it and the instance's name.
- **Devices** (mobile pairing): a signed-in user creates a pairing
  (`POST /devices/pairings`) and is shown a QR code encoding
  `{"v":1,"urls":[...],"code":"<single-use, 10 min>","name":"<instance>"}`.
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
| users (admin) | `GET /users`, `PATCH /users/{id}`, `DELETE /users/{id}` |
| invitations | `GET /invitations`, `POST /invitations`, `DELETE /invitations/{id}` (admin); `GET /invitations/lookup/{token}`, `POST /invitations/accept` (public) |
| devices | `GET /devices`, `DELETE /devices/{id}`, `POST /devices/pairings`, `POST /devices/pair` (public) |
| modules | `GET /modules`, `GET /modules/{id}`, `POST /modules` (install), `POST /modules/{id}/enable`, `POST /modules/{id}/disable`, `DELETE /modules/{id}`, `GET /modules/{id}/plan`, `GET/PUT /modules/{id}/settings`, `GET /modules/{id}/logs`, `POST /modules/{id}/ui-token` |
| models | `/models/*` — the model manager's API re-declared as typed endpoints (`models_*`), so the dashboard's client stays generated (reads: any user; changes: admin) |
| inference | `/inference/v1/*` — OpenAI-compatible, gateway to the model manager |
| system | `GET /system/info`, `GET /events` (SSE: `module.state`, `module.event`, and the model manager's `download.*`, `instance.*`, `role.*`) |

A `downloading` module carries `download` (bytes done and total of the
downloads it waits for), so every user sees its progress; plan, settings and
logs stay admin-only. `module.state` is sent again as that progress moves.

Errors are RFC 9457 problem documents with a stable `code`.

## Modules

A module is a directory with a `pyproject.toml`. The manifest is the
`[tool.bloom]` table: one file, readable without running code.

```toml
[project]
name = "voice-notes"            # module id: [a-z][a-z0-9-]*, also the URL segment
version = "0.1.0"
description = "Record a thought, get a summary."
requires-python = ">=3.12"
dependencies = ["bloom-sdk>=0.1,<0.2"]

[tool.bloom]
manifest = 1
name = "Voice notes"            # display name
icon = "mic"                    # lucide icon name
entrypoint = "main:app"         # ASGI app built with bloom_sdk.Module
permissions = ["models", "events"]   # shown to the admin at install
idle_timeout = 600              # seconds; 0 = always on

[tool.bloom.ui]
entry = "ui/index.html"         # static files; build step optional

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
  `/openapi.json` and `GET /_bloom/settings-schema`.
- Core proxies `/api/modules/{id}/{path}` to the socket (streaming both ways,
  SSE and WebSocket included) and adds `X-Bloom-User-Id`, `-Name`, `-Email`,
  `-Role`. Only core can reach the socket, so the module trusts these.
- With its token, a module may call: `/api/v1/inference/v1/*` (its slots as the
  `model` field), `GET/PUT /api/v1/module/settings`, `POST /api/v1/module/events`.
  Nothing else.
- Module data: `BLOOM_DATA_DIR` (the SDK offers a SQLite database with numbered,
  forward-only SQL migrations in `migrations/`). No access to core's database.

### Module UI

A module's UI is a static web app shown in a **sandboxed iframe** that fills
the dashboard's content area at `/m/{id}/*`.

- Served from `/modules/{id}/ui/*` with `Content-Security-Policy: sandbox
  allow-scripts allow-forms allow-downloads allow-popups
  allow-popups-to-escape-sandbox` (the iframe's `sandbox` matches), so it
  always has an opaque origin and can never read the host session; links
  with `target=_blank` open a normal tab.
- It loads `/sdk/v1/bloom.css` (Bloom's design tokens and base components) and
  `/sdk/v1/bloom.js` (the bridge). Both are frozen per major version.
- Bridge protocol `bloom/1` over `postMessage`. After `connect()` the page has:
  `user`, `theme` (+ change events), `locale`, `platform`
  (`web|ios|android`), `fetch`/`api` (`get/post/put/patch/delete`; prefixes
  `/api/modules/{id}`, attaches a 10-minute module-scoped token minted by
  `POST /modules/{id}/ui-token`, refreshes it over the bridge), `route` +
  `navigate()`, `toast()`, `confirm()`, `setTitle()` (what the page shows;
  the host puts it after the module's name, so it should not repeat it).
- The `connect` reply lists optional host `features`. Today: `recordAudio`,
  where the host records from the microphone with its own recorder (a
  sandboxed page may not) and returns a `Blob`; offered only in secure
  contexts (HTTPS or localhost). `navigate(path, {host: true})` opens a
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
OpenAPI. Monochrome, light and dark, Geist, large radii, generous padding,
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
module-to-module calls, home-screen widgets, OS-level sandboxing of modules,
remote access/VPN.
