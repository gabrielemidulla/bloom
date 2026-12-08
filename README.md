<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset=".github/assets/icon-dark.svg">
    <img src=".github/assets/icon-light.svg" width="72" alt="Bloom">
  </picture>
</p>

<h1 align="center">Bloom</h1>

<p align="center">
  Personal AI that runs on your own hardware.<br>
  One command to start, a dashboard to manage it, modules to make it yours.
</p>

---

Bloom is a self-hosted platform for local AI. You install **modules** — chat,
voice notes, whatever someone builds next — and Bloom's **model manager**
owns every model file and all inference, so modules share models instead of
each bringing its own copy.

- **One command.** `./bloom up` builds and starts everything with Docker.
- **Fits your machine.** A laptop CPU works. With a GPU, Bloom picks larger
  models; before you enable a module it shows exactly what will run, where,
  and how much it will download.
- **One copy of every model.** Two modules that need speech-to-text share one
  download and one loaded instance. Models load on demand and unload when idle.
- **Multi-user.** The first person to open it becomes the admin and invites
  the rest. Phones pair by QR code.
- **Built to be extended.** A module is a small Python project with a manifest
  and an optional web UI. Each runs in its own process and virtualenv,
  sandboxed as its own user with no network unless it declares hosts, and
  describes its API with OpenAPI. Humans and coding agents can write one in
  minutes.

## Start

You need Docker with Compose v2. For GPU acceleration, an NVIDIA GPU and the
[NVIDIA Container Toolkit](https://docs.nvidia.com/datacenter/cloud-native/container-toolkit/install-guide.html).

```sh
git clone https://github.com/gabrielemidulla/bloom.git
cd bloom
./bloom up
```

Open http://localhost:4100 and create the admin account.

| Command | What it does |
| --- | --- |
| `./bloom up` | Build and start Bloom |
| `./bloom down` | Stop it; your data is kept |
| `./bloom logs` | Follow the logs |
| `./bloom status` | Show what is running |
| `./bloom update` | Pull the latest version and restart |

To serve Bloom on a domain, deploy `compose.yaml` with
[Dokploy](https://dokploy.com) (or any reverse proxy) and point the domain at
the `core` service, port 4100. Set `BLOOM_PUBLIC_URL` to that address.

## Write a module

```toml
# pyproject.toml
[project]
name = "poems"
version = "0.1.0"
dependencies = ["bloom-sdk>=0.1,<0.2"]

[tool.bloom]
manifest = 1
name = "Poems"
icon = "feather"
entrypoint = "main:app"
permissions = ["models"]

[[tool.bloom.models]]
slot = "writer"
capability = "chat"
```

```python
# main.py
import bloom_sdk

app = bloom_sdk.Module(title="Poems")


@app.post("/poem")
async def write_poem(topic: str, user: bloom_sdk.User) -> str:
    """Writes a poem for the signed-in user."""
    return await app.models.chat(
        "writer",
        [{"role": "user", "content": f"A poem for {user.name} about {topic}."}],
    )
```

The module never names, downloads or loads a model: it asks for its `writer`
slot, and Bloom decides which model that is on this machine.
`bloom-module new` scaffolds a complete module, including a UI; see
[Your first module](apps/docs/content/docs/build/first-module.mdx).

## How it fits together

```
apps/core        API, sign-in, module supervisor, gateway to the models
apps/models      Model manager: catalog, downloads, scheduler, engines
apps/web         Dashboard
apps/docs        Documentation
packages/sdk-py  bloom-sdk, for a module's Python backend
packages/ui      @bloom/ui, for a module's UI
modules/         First-party modules
catalog/         The model catalog
```

[ARCHITECTURE.md](ARCHITECTURE.md) is the contract between these parts.
[AGENTS.md](AGENTS.md) is how we work on them — read both before changing
anything.

## Develop

```sh
make install   # dependencies for every project
make db        # PostgreSQL for core's tests, on port 54329
make ci        # everything CI runs
make api       # after changing an endpoint: export schemas, regenerate the client
```

## License

[Apache-2.0](LICENSE). Models in the catalog carry their own licenses, shown
before you download them.
