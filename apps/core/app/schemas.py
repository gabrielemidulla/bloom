"""Request and response bodies of the API."""

import datetime
import enum
from typing import Annotated, Any, Literal
import uuid

import pydantic

from app import manager_schemas
from app import manifest
from app import models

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


class User(_Orm):
    """A person with an account."""

    id: uuid.UUID
    email: str
    name: str
    role: models.Role
    created_at: datetime.datetime


class ProfileUpdate(pydantic.BaseModel):
    """Changes to your own profile; omitted fields stay as they are."""

    name: Name | None = None
    email: Email | None = None


class PasswordChange(pydantic.BaseModel):
    """A new password, confirmed with the current one."""

    current_password: Annotated[str, pydantic.Field(max_length=256)]
    new_password: Password


class UserUpdate(pydantic.BaseModel):
    """Changes an admin makes to a user; omitted fields stay as they are."""

    name: Name | None = None
    role: models.Role | None = None


class Invitation(_Orm):
    """A pending invitation. Its link is only shown once, at creation."""

    id: uuid.UUID
    role: models.Role
    note: str
    created_at: datetime.datetime
    expires_at: datetime.datetime


class InvitationCreate(pydantic.BaseModel):
    """An invitation to create.

    Attributes:
        role: The role the new user gets.
        note: Who it is for, to recognize it in the list.
    """

    role: models.Role = models.Role.MEMBER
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
        role: The role the new account gets.
        note: Who it is for, as the admin wrote it.
        expires_at: When the link stops working.
        invited_by: Name of the admin who created it; None if their account
            was deleted since.
        instance_name: Name of this Bloom (`BLOOM_INSTANCE_NAME`).
    """

    role: models.Role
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
    name: str = pydantic.Field(validation_alias="device_name")
    created_at: datetime.datetime
    last_used_at: datetime.datetime


class Pairing(pydantic.BaseModel):
    """A single-use pairing code, to show as a QR code and as text.

    Attributes:
        code: The code, eight characters from `A-Z` and `2-9` without
            look-alikes; the device posts it to `POST /devices/pair`. Show it
            as `XXXX-XXXX` for typing.
        expires_at: When the code stops working.
        qr: The text to encode in the QR code: JSON with `v`, `urls`, `code`
            and `name`.
    """

    code: str
    expires_at: datetime.datetime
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


class Module(pydantic.BaseModel):
    """An installed module.

    Attributes:
        id: The module id, also its URL segment.
        name: Display name.
        version: Its version.
        description: One sentence about what it does.
        icon: A lucide icon name.
        builtin: Whether it ships with Bloom.
        source: Where it was installed from: `<git URL>@<ref>` or a path
            on the server; None for first-party modules.
        status: Where it is in its lifecycle.
        status_reason: Why it is blocked or failed, for people.
        download: While it is `downloading`, how far its models are.
        permissions: What it may do, shown to the admin.
        has_ui: Whether it has a UI at `/modules/{id}/ui/`.
        models: The model slots it declares.
        manifest_errors: Why its manifest is invalid, if it is.
    """

    id: str
    name: str
    version: str
    description: str
    icon: str
    builtin: bool
    source: str | None
    status: ModuleStatus
    status_reason: str | None
    download: ModuleDownload | None
    permissions: list[manifest.Permission]
    has_ui: bool
    models: list[manifest.ModelSlot]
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
        model_name: Display name of that model.
        variant: Catalog variant id (quantization, format).
        external: Upstream base URL, if an external server serves it.
        device: Where it would load, e.g. `cuda:0` or `cpu`.
        memory_mb: Expected memory use there.
        download_bytes: Bytes still to download.
        license: License of the model.
        shared_with: Other roles bound to the same variant, which share
            its loaded instance.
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
    external: str | None
    device: str | None
    memory_mb: int | None
    download_bytes: int
    license: manager_schemas.License | None
    shared_with: list[str]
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


# System.


class SystemInfo(pydantic.BaseModel):
    """About this Bloom instance.

    Attributes:
        name: The instance name.
        version: Core's version.
        public_url: The address people use to reach it, if configured.
        models_reachable: Whether core can reach the model manager.
    """

    name: str
    version: str
    public_url: str | None
    models_reachable: bool


class Event(pydantic.BaseModel):
    """Something that happened, pushed to dashboards over `GET /events`.

    Attributes:
        type: `module.state` (data: `id`, `status`, `status_reason`,
            `download`; sent again as download progress changes),
            `module.event` (data: `module`, `name`, `data`), or the model
            manager's own, unchanged: `download.*`, `instance.*` and
            `role.*` (data: the download, instance or role, as the
            `/models/*` endpoints return it).
        data: Details, as JSON.
    """

    type: str
    data: dict[str, Any]
