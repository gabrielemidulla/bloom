"""Role endpoints: what each role runs."""

import dataclasses
import datetime
from typing import Annotated

import fastapi

from app import catalog
from app import problems
from app import resolve
from app import runtime
from app import schemas
from app import state
from app.api import deps

router = fastapi.APIRouter(prefix="/roles", tags=["roles"])

_Role = Annotated[
    str,
    fastapi.Path(pattern=r"^[a-z][a-z0-9-]*\.[a-z0-9_-]+$"),
]


@router.get("")
def list_roles(rt: deps.Runtime) -> list[schemas.RoleOut]:
    """Lists bound roles and every system role, bound or not.

    An unbound system role's `plan` is what binding it would choose.
    """
    bindings = rt.state.bindings()
    names = sorted(set(bindings) | set(rt.catalog.roles))
    return [role_out(rt, name, bindings.get(name)) for name in names]


@router.put("/{role}", responses=problems.responses(400, 404, 409))
async def put_role(
    role: _Role, body: schemas.RoleIn, rt: deps.Runtime
) -> schemas.RoleOut:
    """Binds a role to a catalog model or variant, or a provider's model.

    Rebinding an embedding role to another model needs
    `acknowledge_reindex`, because vectors from different models do not mix.
    """
    binding = _binding(rt, role, body)
    existing = rt.state.binding(role)
    if existing is not None:
        _check_rebind(existing, binding, body.acknowledge_reindex)
    rt.state.put_binding(binding)
    out = role_out(rt, role, binding)
    rt.bus.publish("role.updated", out)
    return out


@router.delete(
    "/{role}",
    status_code=fastapi.status.HTTP_204_NO_CONTENT,
    responses=problems.responses(404),
)
async def delete_role(role: _Role, rt: deps.Runtime) -> None:
    """Unbinds a role. Its model stays downloaded until reclaimed."""
    existing = rt.state.binding(role)
    if existing is None or not rt.state.delete_binding(role):
        raise problems.ProblemError(
            404, "role_not_found", "Unknown role", f"{role!r} is not bound."
        )
    rt.bus.publish("role.deleted", role_out(rt, role, None, existing))


def _binding(
    rt: runtime.Runtime, role: str, body: schemas.RoleIn
) -> state.Binding:
    """Turns a request into a binding, choosing a variant if needed."""
    now = datetime.datetime.now(datetime.UTC)
    remote = rt.remote_models().get(body.variant or "")
    if body.variant and ":" in body.variant:
        if remote is None:
            raise problems.ProblemError(
                404,
                "variant_not_found",
                "Unknown model",
                f"No provider offers {body.variant!r}; see GET /providers.",
            )
        if body.origin != "admin":
            raise problems.ProblemError(
                400,
                "remote_needs_admin",
                "Chosen by people only",
                "A provider's model answers outside this machine, so only "
                "an admin's choice binds one: send `origin: admin`.",
            )
        _check_role_capability(rt, role, catalog.Capability.CHAT)
        return state.Binding(
            role=role,
            capability=catalog.Capability.CHAT,
            variant=body.variant,
            keep_alive=body.keep_alive,
            origin=body.origin,
            updated_at=now,
        )
    if body.variant is not None:
        found = rt.catalog.variant(body.variant)
        if found is None or (body.model and found[0].id != body.model):
            raise problems.ProblemError(
                404,
                "variant_not_found",
                "Unknown variant",
                f"No catalog variant {body.variant!r}"
                + (f" of {body.model!r}" if body.model else "")
                + "; see GET /catalog.",
            )
        model, variant = found
    else:
        model = rt.catalog.models.get(body.model or "")
        if model is None:
            raise problems.ProblemError(
                404,
                "model_not_found",
                "Unknown model",
                f"No catalog model {body.model!r}; see GET /catalog.",
            )
        variant = _best_variant(rt, role, model)
    _check_role_capability(rt, role, model.capability)
    return state.Binding(
        role=role,
        capability=model.capability,
        model=model.id,
        variant=variant.id,
        dimensions=model.dimensions,
        keep_alive=body.keep_alive,
        origin=body.origin,
        updated_at=now,
    )


def _best_variant(
    rt: runtime.Runtime, role: str, model: catalog.Model
) -> catalog.Variant:
    facts = dataclasses.replace(rt.facts(), bindings={})
    slot = resolve.SlotIn(
        role=role,
        capability=model.capability,
        tiers=[catalog.Tier(model=model.id)],
    )
    plan = resolve.resolve(facts, slot)
    if plan.variant is None:
        raise problems.ProblemError(
            409,
            "does_not_fit",
            "Model does not fit",
            f"{plan.reason} Choose a variant explicitly to bind it anyway.",
        )
    found = rt.catalog.variant(plan.variant)
    assert found is not None
    return found[1]


def _check_role_capability(
    rt: runtime.Runtime, role: str, capability: catalog.Capability
) -> None:
    """System roles only take models of their capability."""
    default = rt.catalog.roles.get(role)
    expected = default.capability if default else None
    if expected is not None and capability != expected:
        raise problems.ProblemError(
            400,
            "capability_mismatch",
            "Wrong kind of model",
            f"{role!r} needs a {expected} model, not {capability}.",
        )


def _check_rebind(
    existing: state.Binding, new: state.Binding, acknowledged: bool
) -> None:
    if existing.capability != new.capability:
        raise problems.ProblemError(
            400,
            "capability_mismatch",
            "Wrong kind of model",
            f"{existing.role!r} is a {existing.capability} role; delete it "
            f"before binding a {new.capability} model.",
        )
    if existing.capability != catalog.Capability.EMBED or acknowledged:
        return
    if _vector_space(existing) != _vector_space(new):
        raise problems.ProblemError(
            409,
            "reindex_required",
            "Rebinding needs a reindex",
            f"{existing.role!r} embeds with {_vector_space(existing)[0]}; "
            "vectors from another model do not mix with its existing ones. "
            "Set `acknowledge_reindex` and re-embed your data.",
        )


def _vector_space(binding: state.Binding) -> tuple[str, int | None]:
    """Identifies the embedding space: same model, same vectors."""
    return binding.model or "", binding.dimensions


def role_out(
    rt: runtime.Runtime,
    role: str,
    binding: state.Binding | None,
    previous: state.Binding | None = None,
) -> schemas.RoleOut:
    """Describes a role: its binding, if any, and how it resolves.

    Args:
        rt: The runtime.
        role: The role name.
        binding: Its binding, or None if it has none.
        previous: The binding it just lost, which says its capability.
    """
    default = rt.catalog.roles.get(role)
    described = binding or previous
    if described is not None:
        capability = described.capability
    else:
        assert default is not None
        capability = default.capability
    facts = rt.facts()
    if binding is not None:
        facts = dataclasses.replace(
            facts, bindings={**facts.bindings, role: binding}
        )
    plan = resolve.resolve(
        facts,
        resolve.SlotIn(
            role=role,
            capability=capability,
            features=default.features if default else [],
        ),
    )
    return schemas.RoleOut(
        role=role,
        capability=capability,
        system=default is not None,
        binding=_binding_out(rt, binding) if binding else None,
        plan=plan,
    )


def _binding_out(
    rt: runtime.Runtime, binding: state.Binding
) -> schemas.BindingOut:
    return schemas.BindingOut(
        model=binding.model,
        variant=binding.variant,
        remote=rt.remote_models().get(binding.variant),
        dimensions=binding.dimensions,
        keep_alive=binding.keep_alive,
        origin=binding.origin,
        updated_at=binding.updated_at,
    )
