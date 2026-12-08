"""Request and response bodies of the API."""

import datetime
import enum
from typing import Annotated, Any, Literal
import uuid

import pydantic

from app import manager_schemas
from app import manifest
from app import models
from app import permissions

Name = Annotated[
    str,
    pydantic.StringConstraints(
        strip_whitespace=True, min_length=1, max_length=models.NAME_MAX_LENGTH
    ),
]
# An email is only a sign-in name here: Bloom never sends mail, so addresses
# on home domains such as `me@home.lan` must be accepted.
Email = Annotated[
    str,
    pydantic.StringConstraints(
        strip_whitespace=True,
        to_lower=True,
        max_length=models.EMAIL_MAX_LENGTH,
        pattern=r"^[^@\s]+@[^@\s]+$",
    ),
]
Password = Annotated[str, pydantic.Field(min_length=8, max_length=256)]
# What the dashboard shows a person: outcomes only, or the machinery too.
Mode = Literal["simple", "advanced"]


class _Orm(pydantic.BaseModel):
    model_config = pydantic.ConfigDict(from_attributes=True)


# Identity.


class SetupStatus(pydantic.BaseModel):
    """Whether this instance still needs its first admin.

    Attributes:
        needs_setup: No user exists yet.
        requires_token: Setup needs the token set in `BLOOM_SETUP_TOKEN`.
    """

    needs_setup: bool
    requires_token: bool


class SetupRequest(pydantic.BaseModel):
    """The first admin, created by `POST /setup`."""

    name: Name
    email: Email
    password: Password
    setup_token: str = ""


class LoginRequest(pydantic.BaseModel):
    """Credentials to sign in with."""

    email: Email
    password: Annotated[str, pydantic.Field(max_length=256)]


class User(pydantic.BaseModel):
    """A person with an account.

    Attributes:
        id: Their id.
        email: Their sign-in name.
        name: Their display name.
        role: The name of their role.
        role_id: The id of their role.
        created_at: When the account was created.
    """

    id: uuid.UUID
    email: str
    name: str
    role: str
    role_id: uuid.UUID
    created_at: datetime.datetime

    @classmethod
    def of(cls, user: models.User) -> "User":
        """Describes a user for the API."""
        return cls(
            id=user.id,
            email=user.email,
            name=user.name,
            role=user.role.name,
            role_id=user.role_id,
            created_at=user.created_at,
        )


class Me(User):
    """The signed-in user, and what their role allows.

    Attributes:
        mode: What the dashboard shows them: `simple` (outcomes) or
            `advanced` (also models, parameters, ids and raw details). It
            changes what is shown, never what they may do.
        permissions: The permissions of their role.
        modules: The modules their role may open: `*` for all.
    """

    mode: Mode
    permissions: list[str]
    modules: Literal["*"] | list[str]


class ProfileUpdate(pydantic.BaseModel):
    """Changes to your own profile; omitted fields stay as they are."""

    name: Name | None = None
    email: Email | None = None
    mode: Mode | None = None


class PasswordChange(pydantic.BaseModel):
    """A new password, confirmed with the current one."""

    current_password: Annotated[str, pydantic.Field(max_length=256)]
    new_password: Password


class UserUpdate(pydantic.BaseModel):
    """Changes to a user; omitted fields stay as they are.

    Attributes:
        name: Their new display name.
        role_id: The id of their new role.
    """

    name: Name | None = None
    role_id: uuid.UUID | None = None


class Invitation(pydantic.BaseModel):
    """A pending invitation. Its link is only shown once, at creation.

    Attributes:
        id: Its id.
        role: The name of the role the new user gets.
        role_id: The id of that role.
        note: Who it is for.
        created_at: When it was created.
        expires_at: When it stops working.
    """

    id: uuid.UUID
    role: str
    role_id: uuid.UUID
    note: str
    created_at: datetime.datetime
    expires_at: datetime.datetime

    @classmethod
    def of(cls, invitation: models.Invitation) -> "Invitation":
        """Describes an invitation for the API."""
        return cls(
            id=invitation.id,
            role=invitation.role.name,
            role_id=invitation.role_id,
            note=invitation.note,
            created_at=invitation.created_at,
            expires_at=invitation.expires_at,
        )


class InvitationCreate(pydantic.BaseModel):
    """An invitation to create.

    Attributes:
        role_id: The id of the role the new user gets; `member` if omitted.
        note: Who it is for, to recognize it in the list.
    """

    role_id: uuid.UUID = permissions.MEMBER_ROLE_ID
    note: Annotated[
        str,
        pydantic.StringConstraints(
            strip_whitespace=True, max_length=models.NAME_MAX_LENGTH
        ),
    ] = ""


class CreatedInvitation(pydantic.BaseModel):
    """A new invitation and its single-use link.

    Attributes:
        invitation: The invitation.
        token: The secret to accept it with. It cannot be shown again.
        url: The link to send, if core knows its public address.
    """

    invitation: Invitation
    token: str
    url: str | None


class InvitationLookup(pydantic.BaseModel):
    """What someone holding an invitation link is invited to, and as what.

    Attributes:
        role: The name of the role the new account gets.
        note: Who it is for, as the admin wrote it.
        expires_at: When the link stops working.
        invited_by: Name of the admin who created it; None if their account
            was deleted since.
        instance_name: Name of this Bloom (`BLOOM_INSTANCE_NAME`).
    """

    role: str
    note: str
    expires_at: datetime.datetime
    invited_by: str | None
    instance_name: str


class InvitationAccept(pydantic.BaseModel):
    """The account to create with an invitation."""

    token: str
    name: Name
    email: Email
    password: Password


class Device(_Orm):
    """A paired device, such as a phone with the Bloom app."""

    id: uuid.UUID
    name: str
    created_at: datetime.datetime
    last_used_at: datetime.datetime | None


class Pairing(pydantic.BaseModel):
    """A single-use pairing code, as a link and as text.

    Attributes:
        code: The code, eight characters from `A-Z` and `2-9` without
            look-alikes; the device posts it to `POST /devices/pair`. Show it
            as `XXXX-XXXX` for typing.
        expires_at: When the code stops working.
        url: `<address>/pair?code=<code>`, at the public URL if one is set:
            show it as the QR code, or share it. The app opens it as a link
            and pairs with the code.
        qr: The same for apps that scan JSON: `v`, `urls` (every address
            of this instance, the public one first), `code` and `name`.
    """

    code: str
    expires_at: datetime.datetime
    url: str
    qr: str


class PairRequest(pydantic.BaseModel):
    """A device redeeming a pairing code.

    Attributes:
        code: The code from the QR code, or as typed: with or without the
            dash, in any case.
        name: What to call the device, e.g. "Ada's phone".
    """

    code: str
    name: Name


class PairedDevice(pydantic.BaseModel):
    """A device that was just paired.

    Attributes:
        token: The device's bearer token. It cannot be shown again.
        device: The device.
        user: Who the device acts as.
    """

    token: str
    device: Device
    user: User


class AccessToken(_Orm):
    """A personal access token, for scripts and MCP clients.

    It acts as its owner with their permissions at the time of each
    request, never more; without `allow_write` it only reads.

    Attributes:
        id: Its id.
        name: What its owner called it.
        allow_write: Whether it may change things. Through MCP, its changes
            still wait for its owner's approval, as the assistant's do.
        client_name: The MCP client that last used it, as it names itself.
        created_at: When it was created.
        last_used_at: When it was last used, to the minute; None if never.
        expires_at: When it stops working; None if never.
    """

    id: uuid.UUID
    name: str
    allow_write: bool
    client_name: str | None
    created_at: datetime.datetime
    last_used_at: datetime.datetime | None
    expires_at: datetime.datetime | None


class AccessTokenCreate(pydantic.BaseModel):
    """A new personal access token.

    Attributes:
        name: What it is for, e.g. the client using it.
        allow_write: Whether it may change things; it only reads otherwise.
        expires_at: When it stops working, in the future; None for never.
    """

    name: Name
    allow_write: bool = False
    expires_at: datetime.datetime | None = None

    @pydantic.field_validator("expires_at")
    @classmethod
    def _in_the_future(
        cls, value: datetime.datetime | None
    ) -> datetime.datetime | None:
        if value is None:
            return None
        if value.tzinfo is None:
            raise ValueError("Give the time zone, e.g. 2027-01-01T00:00:00Z.")
        if value <= datetime.datetime.now(datetime.UTC):
            raise ValueError("Choose a time in the future.")
        return value


class CreatedAccessToken(pydantic.BaseModel):
    """A new personal access token and its secret.

    Attributes:
        access_token: The token.
        token: The secret to send as `Authorization: Bearer`. It cannot be
            shown again.
    """

    access_token: AccessToken
    token: str


class Permission(pydantic.BaseModel):
    """Something a role may allow.

    Attributes:
        name: Its stable identifier, e.g. `modules:manage`.
        title: A short label, for people.
        description: What it allows, for people.
    """

    name: str
    title: str
    description: str


ModuleAccess = Annotated[
    Literal["*"]
    | list[
        Annotated[str, pydantic.StringConstraints(pattern=manifest.ID_PATTERN)]
    ],
    pydantic.Field(
        description="The modules the role may open: `*` for every module, "
        "or their ids."
    ),
]
PermissionName = Literal[tuple(sorted(permissions.NAMES))]


class Role(pydantic.BaseModel):
    """A role: what its users may do, and which modules they may open.

    Attributes:
        id: Its id.
        name: Its name, unique.
        builtin: Whether it ships with Bloom (`admin`, `member`); built-in
            roles cannot be changed or deleted.
        permissions: What its users may do.
        modules: The modules its users may open.
        users: How many users have it.
    """

    id: uuid.UUID
    name: str
    builtin: bool
    permissions: list[str]
    modules: ModuleAccess
    users: int


class RoleCreate(pydantic.BaseModel):
    """A role to create."""

    name: Name
    permissions: list[PermissionName] = []
    modules: ModuleAccess = []


class RoleUpdate(pydantic.BaseModel):
    """Changes to a role; omitted fields stay as they are."""

    name: Name | None = None
    permissions: list[PermissionName] | None = None
    modules: ModuleAccess | None = None


# Modules.


class ModuleStatus(enum.StrEnum):
    """Where a module is in its lifecycle.

    `downloading` is an enabled module waiting for its required models; it
    becomes `idle` when they are downloaded, or `blocked` if one fails.
    """

    INSTALLING = "installing"
    DISABLED = "disabled"
    DOWNLOADING = "downloading"
    BLOCKED = "blocked"
    IDLE = "idle"
    STARTING = "starting"
    RUNNING = "running"
    CRASHED = "crashed"
    FAILED = "failed"


class ModuleDownload(pydantic.BaseModel):
    """How far the downloads a `downloading` module waits for are.

    Attributes:
        bytes_done: Bytes fetched so far.
        bytes_total: Bytes to fetch in all; 0 until the model manager says.
    """

    bytes_done: int
    bytes_total: int


class SandboxTier(enum.StrEnum):
    """How much of the module sandbox this machine enforces.

    `full`: own user, files (Landlock), network through the egress proxy
    only, system calls (seccomp) and limits. `filesystem`: the same without
    network confinement (Landlock before Linux 6.7). `uid`: own user,
    seccomp and limits only (no Landlock). `unsandboxed`: modules run as
    core (development, or a container without root).
    """

    FULL = "full"
    FILESYSTEM = "filesystem"
    UID = "uid"
    UNSANDBOXED = "unsandboxed"


class SandboxInfo(pydantic.BaseModel):
    """What this machine enforces on modules, probed when core starts.

    Attributes:
        tier: How much of the sandbox applies.
        landlock_abi: The kernel's Landlock version; 0 without Landlock.
        unconfined_network: Whether modules that ask for the network run
            although it cannot be confined (BLOOM_ALLOW_UNCONFINED_NETWORK).
        warnings: What this means, for people; show them to admins.
    """

    tier: SandboxTier
    landlock_abi: int
    unconfined_network: bool
    warnings: list[str]


class ModuleSandbox(pydantic.BaseModel):
    """What a module's process may reach and use, from its manifest.

    It always has its own data directory, its socket and core's API, and
    nothing else unless listed here.

    Attributes:
        tier: How much of it this machine enforces.
        network: Hosts it may reach over HTTPS (`*.<domain>` for
            subdomains, `*` for any); empty for no network.
        memory_mb: Memory each of its processes may allocate.
        pids: Processes and threads it may run at once.
        disk_mb: Space its data may take.
        warnings: What to know before allowing it, for people.
    """

    tier: SandboxTier
    network: list[str]
    memory_mb: int
    pids: int
    disk_mb: int
    warnings: list[str]


class Module(pydantic.BaseModel):
    """An installed module.

    Attributes:
        id: The module id, also its URL segment.
        name: Display name.
        version: Its version.
        description: One sentence about what it does.
        icon: A lucide icon name.
        builtin: Whether it ships with Bloom.
        first_party: Whether the Bloom team makes it: it ships in Bloom's
            own repository.
        authors: Who made it, from its `[project] authors`.
        source: Where it was installed from: `<git URL>@<ref>` or a path
            on the server; None for first-party modules.
        status: Where it is in its lifecycle.
        status_reason: Why it is blocked or failed, for people.
        download: While it is `downloading`, how far its models are.
        permissions: What it may do, shown to the admin.
        has_ui: Whether it has a UI at `/modules/{id}/ui/`.
        advanced: Whether its UI is listed in Advanced mode only.
        items: What its items are, if it lists them in the dashboard
            (`GET /modules/{id}/items`).
        models: The model slots it declares.
        sandbox: What its process may reach and use; None if its manifest
            is invalid. Show it, with `permissions`, before enabling it.
        access_changes: What it asks for beyond what an admin approved,
            one sentence each; enabling it again approves them. Until then
            it is `blocked`.
        manifest_errors: Why its manifest is invalid, if it is.
    """

    id: str
    name: str
    version: str
    description: str
    icon: str
    builtin: bool
    first_party: bool
    authors: list[manifest.Author]
    source: str | None
    status: ModuleStatus
    status_reason: str | None
    download: ModuleDownload | None
    permissions: list[manifest.Permission]
    has_ui: bool
    advanced: bool = False
    items: manifest.Items | None = None
    models: list[manifest.ModelSlot]
    sandbox: ModuleSandbox | None
    access_changes: list[str]
    manifest_errors: list[str]


class ModuleInstall(pydantic.BaseModel):
    """Where to install a module from.

    Attributes:
        source: A git URL, or an absolute path on the server.
        ref: For git, the branch, tag or commit; the default branch if empty.
    """

    source: Annotated[str, pydantic.StringConstraints(strip_whitespace=True)]
    ref: str = ""


class ModuleSlotPlan(pydantic.BaseModel):
    """How a module's model slot will be served.

    Attributes:
        slot: The slot name in the manifest.
        role: Its model manager role, `<module>.<slot>`.
        capability: What the model must do.
        required: Whether the module cannot be enabled without it.
        status: `ready` (bound or bindable, files present), `download`
            (enabling downloads it first) or `unsatisfied`.
        source: Why this model: `admin` or `binding` (the role is bound
            already), `tier` (the module's preference that fits) or
            `default` (the system default for its capability).
        model: Catalog model id, if a local model serves it.
        model_name: Display name of that model, or of the provider's.
        variant: Catalog variant id (quantization, format).
        remote: The cloud provider's model, if one answers: what the
            module sends it leaves this machine.
        device: Where it would load, e.g. `cuda:0` or `cpu`.
        memory_mb: Expected memory use there.
        context: The context window its model runs with, in tokens, if
            known: how much one request may hold, its answer included.
        download_bytes: Bytes still to download.
        license: License of the model.
        shared_with: Other roles bound to the same variant, which share
            its loaded instance.
        image: What its image model can do, for image slots (a worker's
            as the worker declares it): the settings a request may change,
            and their ranges.
        reason: Why this model, or why none, for people.
    """

    slot: str
    role: str
    capability: manifest.Capability
    required: bool
    status: Literal["ready", "download", "unsatisfied"]
    source: Literal["admin", "binding", "tier", "default"] | None
    model: str | None
    model_name: str | None
    variant: str | None
    remote: manager_schemas.Remote | None
    device: str | None
    memory_mb: int | None
    context: int | None
    download_bytes: int
    license: manager_schemas.License | None
    shared_with: list[str]
    image: manager_schemas.ImageDefaults | None = None
    reason: str


class ModulePlan(pydantic.BaseModel):
    """What enabling a module will run and download, as a dry run.

    Attributes:
        can_enable: Whether every required slot can be served; enabling
            then downloads what is missing.
        download_bytes: Bytes to download first, for all slots.
        disk_free_bytes: Free space where models are stored.
        slots: One plan per model slot.
    """

    can_enable: bool
    download_bytes: int
    disk_free_bytes: int | None
    slots: list[ModuleSlotPlan]


class ModuleLora(pydantic.BaseModel):
    """A LoRA in the library that a slot's model can draw with.

    Attributes:
        id: Its id, which `loras` in an image request and Load LoRA name.
        name: Its name for people.
        trained_words: Words that call it up in a prompt.
        covers: The parts of the model it changes: `model`,
            `text_encoder`.
    """

    id: str
    name: str
    trained_words: list[str]
    covers: list[str]


class ModuleLoras(pydantic.BaseModel):
    """The LoRAs a slot's image model can take.

    Attributes:
        family: The model's family, or None when nothing serves the slot
            or its model belongs to none.
        family_name: The family's name for people.
        supported: Whether Bloom applies LoRAs to that family.
        why_not: Why not, in words, when it does not.
        loras: The library's LoRAs for that family, newest first; empty
            when it takes none.
    """

    family: str | None
    family_name: str | None
    supported: bool
    why_not: str | None
    loras: list[ModuleLora]


class InstalledModule(pydantic.BaseModel):
    """A module just installed, and what enabling it would take.

    Attributes:
        module: The module, `installing` its dependencies.
        plan: The plan for its model slots, or None if the model manager
            could not be asked.
    """

    module: Module
    plan: ModulePlan | None


class ModuleSettings(pydantic.BaseModel):
    """A module's settings and the JSON Schema of the form to edit them.

    Attributes:
        settings_schema: JSON Schema of the settings, from the module; sent
            as `schema`, a name pydantic reserves.
        values: The stored values.
    """

    model_config = pydantic.ConfigDict(serialize_by_alias=True)

    settings_schema: dict[str, Any] = pydantic.Field(alias="schema")
    values: dict[str, Any]


class ModuleLogs(pydantic.BaseModel):
    """The most recent lines a module printed, oldest first."""

    lines: list[str]


class UiToken(pydantic.BaseModel):
    """A token for a module's UI to call that module's API.

    Attributes:
        token: Send it as `Authorization: Bearer` to `/api/modules/{id}/`.
        expires_at: When it stops working; mint another before then.
    """

    token: str
    expires_at: datetime.datetime


class ModuleEvent(pydantic.BaseModel):
    """An event a module publishes to the dashboard.

    Attributes:
        name: What happened, e.g. `note.created`.
        data: Details, as JSON.
        user_id: Deliver only to this user's sessions; everyone if omitted.
    """

    name: Annotated[
        str, pydantic.StringConstraints(pattern=r"^[a-z][a-z0-9_.-]*$")
    ]
    data: dict[str, Any] = {}
    user_id: uuid.UUID | None = None


class ItemGroup(pydantic.BaseModel):
    """Who or what an item belongs to, e.g. the agent of a chat.

    Attributes:
        id: Its id.
        name: Its name, for people.
        seed: Seeds the art drawn for it.
    """

    id: str
    name: str
    seed: str


class ModuleItem(pydantic.BaseModel):
    """One of a module's things, as the dashboard lists it.

    Attributes:
        id: Its id within the module.
        title: Its title, one line.
        path: The module's own route that opens it: open
            `/m/{module}{path}`.
        updated_at: When it last changed.
        snippet: A line of its content; when searching, the one that
            matched.
        state: What it waits for: `working`, `needs_you`, `unread` or
            `failed`; None when there is nothing to say.
        group: Who or what it belongs to, if anything.
    """

    id: str
    title: str
    path: str
    updated_at: datetime.datetime
    snippet: str | None = None
    state: Literal["working", "needs_you", "unread", "failed"] | None = None
    group: ItemGroup | None = None


class ModuleItems(pydantic.BaseModel):
    """A page of a module's items for the signed-in user.

    Attributes:
        items: Newest first; best match first when searching.
        next_cursor: Pass it as `cursor` for the next page; None at the end.
        needs_you: How many of the user's items, on any page and whatever
            `q` is, need them (`state` `needs_you`).
        actions: What people may do to them from the dashboard: `rename`,
            `delete`.
    """

    items: list[ModuleItem]
    next_cursor: str | None = None
    needs_you: pydantic.NonNegativeInt = 0
    actions: list[Literal["rename", "delete"]] = []


class ModuleItemIn(pydantic.BaseModel):
    """A new title for an item."""

    title: Annotated[
        str,
        pydantic.StringConstraints(
            strip_whitespace=True, min_length=1, max_length=200
        ),
    ]


class ItemsChanged(pydantic.BaseModel):
    """Whose items a module changed.

    Attributes:
        user_id: Tell only this user's dashboards; everyone's if omitted.
    """

    user_id: uuid.UUID | None = None


# Tools.

Risk = Literal["read", "write", "destructive"]
GrantMode = Literal["deny", "ask", "allow"]
ToolStatus = Literal[
    "awaiting_approval",
    "running",
    "ok",
    "error",
    "denied",
    "expired",
    "invalid",
]


class Tool(pydantic.BaseModel):
    """A tool: something the assistant, or you, may call.

    Attributes:
        name: `core.<operation id>`, `<module>.<tool>` or
            `mcp.<connector>.<tool>`.
        title: A short label, for people.
        description: What it does and how to call it, for the model.
        about: What it lets the assistant do, in one sentence, for people.
        input_schema: JSON Schema of its arguments, an object.
        permission: The permission it needs.
        risk: `read`, `write`, or `destructive` (the assistant always asks
            before running those).
        source: `core`, `module` or `connector`.
    """

    name: str
    title: str
    description: str
    about: str
    input_schema: dict[str, Any]
    permission: str
    risk: Risk
    source: Literal["core", "module", "connector"]


class ToolCallRequest(pydantic.BaseModel):
    """A call of a tool.

    Attributes:
        args: Its arguments, as its `input_schema` describes them.
        run_id: The agent run it belongs to, chosen by the caller. Once a
            connector's result is in a run, its later writes always ask.
    """

    args: dict[str, Any] = {}
    run_id: (
        Annotated[str, pydantic.StringConstraints(min_length=1, max_length=64)]
        | None
    ) = None


class ToolCall(pydantic.BaseModel):
    """A call of a tool, as core recorded it.

    Title, description, about, target and risk come from core, never from
    what a model wrote: show these when asking for approval.

    Attributes:
        id: Its id.
        tool: The tool's name.
        title: The tool's title.
        description: The tool's description, for the model, then what makes
            this call riskier than the tool, if anything.
        about: The tool's `about`, for people, then the same.
        target: What it acts on, in people's words: a module's or model's
            name, a provider's, or the argument that names it.
        risk: The tool's risk.
        args: The arguments, with secret-looking values redacted.
        status: `awaiting_approval`, `running` (approved, still
            running), `ok`, `error`, `denied` (refused,
            or the user denied it), `expired` (nobody approved it in
            time) or `invalid` (the arguments did not fit the schema).
        result: What the tool returned, when `ok`.
        error: What went wrong, for people.
        run_id: The agent run it belongs to.
        actor: `user`, or the module that called for the user.
        at: When it was requested.
        expires_at: Until when it may be approved, while it waits.
    """

    id: uuid.UUID
    tool: str
    title: str
    description: str
    about: str
    target: str | None
    risk: Risk
    args: dict[str, Any]
    status: ToolStatus
    result: Any = None
    error: str | None
    run_id: str | None
    actor: str
    at: datetime.datetime
    expires_at: datetime.datetime | None


class AuditEntry(pydantic.BaseModel):
    """One tool call in the audit log.

    Attributes:
        id: The call's id.
        at: When it was requested.
        user_id: Whose authority it used; None if they were deleted.
        actor: `user`, or the module that called for the user.
        run_id: The agent run it belongs to.
        tool: The tool's name.
        target: What it acts on, in people's words, as `ToolCall.target`.
        args: Its arguments, with secret-looking values redacted.
        risk: The tool's risk.
        decision: `allow`, `ask` or `deny`.
        approved_by: Who approved it, if it asked.
        outcome: How it ended, as `ToolCall.status`.
        ms: How long it ran, in milliseconds.
    """

    model_config = pydantic.ConfigDict(from_attributes=True)

    id: uuid.UUID
    at: datetime.datetime
    user_id: uuid.UUID | None
    actor: str
    run_id: str | None
    tool: str
    target: str | None
    args: dict[str, Any] = pydantic.Field(validation_alias="args_redacted")
    risk: Risk
    decision: GrantMode
    approved_by: uuid.UUID | None
    outcome: ToolStatus
    ms: int | None


class AuditPage(pydantic.BaseModel):
    """A page of the audit log, newest first.

    Attributes:
        entries: The calls.
        next_before: Pass as `before` for the next page; None at the end.
    """

    entries: list[AuditEntry]
    next_before: datetime.datetime | None


class AgentGrant(pydantic.BaseModel):
    """How the assistant may use one of your permissions.

    Attributes:
        permission: The permission.
        mode: `deny`: never; `ask`: ask you each time; `allow`: without
            asking, except destructive tools, which always ask.
    """

    permission: PermissionName
    mode: GrantMode


class AgentGrants(pydantic.BaseModel):
    """Your agent grants, and the defaults where you set none.

    Attributes:
        grants: The grants you set.
        defaults: What applies to a permission without a grant: read
            tools are allowed, writes ask, destructive tools always ask.
    """

    grants: list[AgentGrant]
    defaults: dict[Risk, GrantMode]


# Connectors.

ConnectorName = Annotated[
    str, pydantic.StringConstraints(pattern=r"^[a-z][a-z0-9-]{0,39}$")
]


class ConnectorTool(pydantic.BaseModel):
    """A tool a connector's server offers.

    Attributes:
        name: Its name on the server; Bloom calls it
            `mcp.<connector>.<name>`.
        title: Its title.
        description: Its description, as the server wrote it.
        read: Whether the owner marked it as only reading; otherwise the
            assistant asks before each call.
    """

    name: str
    title: str
    description: str
    read: bool


class Connector(pydantic.BaseModel):
    """An MCP server whose tools Bloom offers.

    Attributes:
        id: Its id.
        name: Its name, in its tools' names.
        url: Its Streamable HTTP endpoint.
        shared: Whether everyone may use it; otherwise only its owner.
        owner_id: Who added it, for a personal connector.
        has_secret: Whether a secret is set. The secret is never returned.
        enabled: Whether its tools are offered.
        tools: Its tools, as last listed.
        status: `ok`, or `error` when it last failed.
        error: Why it last failed, for people.
        refreshed_at: When its tools were last listed.
    """

    id: uuid.UUID
    name: str
    url: str
    shared: bool
    owner_id: uuid.UUID | None
    has_secret: bool
    enabled: bool
    tools: list[ConnectorTool]
    status: Literal["ok", "error"]
    error: str | None
    refreshed_at: datetime.datetime | None


class ConnectorCreate(pydantic.BaseModel):
    """A connector to add.

    Attributes:
        name: Lowercase letters, digits and dashes, unique.
        url: Its Streamable HTTP endpoint, usually ending in `/mcp`.
        secret: A bearer token, if the server needs one. Write-only.
        shared: Offer it to everyone; needs `connectors:manage`.
    """

    name: ConnectorName
    url: Annotated[
        str,
        pydantic.StringConstraints(strip_whitespace=True, max_length=2048),
    ]
    secret: str | None = None
    shared: bool = False


class ConnectorUpdate(pydantic.BaseModel):
    """Changes to a connector; omitted fields stay as they are.

    Attributes:
        url: A new endpoint.
        secret: A new bearer token; an empty string removes it.
        enabled: Whether its tools are offered.
        read_tools: The tools that only read, which the assistant may run
            without asking. The server's own hints are not trusted.
    """

    url: (
        Annotated[
            str,
            pydantic.StringConstraints(strip_whitespace=True, max_length=2048),
        ]
        | None
    ) = None
    secret: str | None = None
    enabled: bool | None = None
    read_tools: list[str] | None = None


# System.


class SystemInfo(pydantic.BaseModel):
    """About this Bloom instance.

    Attributes:
        name: The instance name.
        version: Core's version.
        public_url: The address people use to reach it, if configured.
        models_reachable: Whether core can reach the model manager.
        sandbox: What this machine enforces on modules.
    """

    name: str
    version: str
    public_url: str | None
    models_reachable: bool
    sandbox: SandboxInfo


class Event(pydantic.BaseModel):
    """Something that happened, pushed to dashboards over `GET /events`.

    Attributes:
        type: `module.state` (data: `id`, `status`, `status_reason`,
            `download`; sent again as download progress changes),
            `module.event` (data: `module`, `name`, `data`),
            `module.items_changed` (data: `module`; list its items again),
            or the model
            manager's own, unchanged: `download.*`, `instance.*` and
            `role.*` (data: the download, instance or role, as the
            `/models/*` endpoints return it), and, to its user only,
            `tool.approval_requested` and `tool.approval_resolved` (data:
            the tool call, as `GET /tools/calls/{id}` returns it).
        data: Details, as JSON.
    """

    type: str
    data: dict[str, Any]
