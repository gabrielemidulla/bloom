"""What a role may do: the permission catalog and the built-in roles.

Permissions are constants in code; a role is a set of them plus the modules
its users may open. There are no deny rules, groups or hierarchy.
"""

import dataclasses
import uuid


@dataclasses.dataclass(frozen=True)
class Permission:
    """One thing a role may allow.

    Attributes:
        name: Stable identifier, `<area>:<verb>`.
        title: Short label, for people.
        description: What it allows, for people.
    """

    name: str
    title: str
    description: str


CATALOG = (
    Permission(
        "settings:read",
        "See system information",
        "See the instance's name, version and whether the model manager is "
        "reachable.",
    ),
    Permission(
        "settings:manage",
        "Manage the instance",
        "Change instance-wide settings.",
    ),
    Permission(
        "modules:read",
        "See modules",
        "See the modules their role may open.",
    ),
    Permission(
        "modules:use",
        "Use modules",
        "Open the modules their role may open, and use their tools.",
    ),
    Permission(
        "modules:manage",
        "Manage modules",
        "Install, enable, disable, configure and uninstall modules, and see "
        "every module.",
    ),
    Permission(
        "models:read",
        "See models",
        "See the model catalog, hardware, roles, downloads and storage.",
    ),
    Permission(
        "models:manage",
        "Manage models",
        "Download and delete models, bind roles, unload and pin instances, "
        "and add, change and remove cloud providers.",
    ),
    Permission(
        "models:choose",
        "Choose models and parameters",
        "Pick the model and tune its parameters per chat and per image, "
        "instead of letting Bloom choose.",
    ),
    Permission(
        "users:manage",
        "Manage people",
        "Invite people, change their names and roles, remove them, and edit "
        "roles.",
    ),
    Permission(
        "connectors:use",
        "Use connectors",
        "Connect their own MCP servers and use the tools of connectors.",
    ),
    Permission(
        "connectors:manage",
        "Manage connectors",
        "Add connectors for everyone, including ones on the local network.",
    ),
    Permission(
        "agent:use",
        "Use the assistant's tools",
        "Let the assistant call tools on their behalf, within their own "
        "permissions and agent grants.",
    ),
    Permission(
        "audit:read",
        "Read the audit log",
        "See every tool call, by anyone. Without it, people see their own.",
    ),
)
NAMES = frozenset(permission.name for permission in CATALOG)

ADMIN_ROLE_ID = uuid.UUID("00000000-0000-0000-0000-00000000000a")
MEMBER_ROLE_ID = uuid.UUID("00000000-0000-0000-0000-00000000000b")
ADMIN = "admin"
MEMBER = "member"
# Every module, in `roles.modules`.
ALL_MODULES = "*"

# Built-in roles are defined here, not in their rows, so that a new
# permission reaches them with the code that needs it.
BUILTIN = {
    ADMIN_ROLE_ID: sorted(NAMES),
    MEMBER_ROLE_ID: [
        "agent:use",
        "connectors:use",
        "models:read",
        "modules:read",
        "modules:use",
        "settings:read",
    ],
}
