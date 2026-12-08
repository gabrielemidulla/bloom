"""Provider endpoints: providers, workers among them, and their models."""

import datetime
import re
from typing import Annotated

import fastapi

from app import library
from app import problems
from app import providers
from app import runtime
from app import schemas
from app import state
from app.api import deps
from app.api import roles as roles_api

router = fastapi.APIRouter(prefix="/providers", tags=["providers"])

_Id = Annotated[str, fastapi.Path(pattern=r"^[a-z][a-z0-9-]*$")]
_ERRORS = problems.responses(400, 404, 409, 429, 502)


@router.get("")
def list_providers(rt: deps.Runtime) -> list[schemas.ProviderOut]:
    """Lists cloud providers and the models they offer, without keys."""
    roles = _roles(rt)
    return [_out(rt, p, roles) for p in rt.state.providers().values()]


@router.post("", status_code=201, responses=_ERRORS)
async def create_provider(
    body: schemas.ProviderIn, rt: deps.Runtime
) -> schemas.ProviderCheck:
    """Adds a provider once it answers with its model list.

    Nothing is saved if the provider cannot be reached or refuses the key.
    It offers no model to roles until some are chosen with
    `PUT /providers/{id}/models`. Only `openai_compatible` and `bloom`
    take a base URL; the others have their provider's. A `bloom` worker
    is saved only once its catalog says it is a Bloom model manager
    speaking this one's version (`not_a_worker`, `worker_incompatible`).
    """
    fixed = providers.BASE_URLS.get(body.kind)
    if fixed and body.base_url:
        raise _fixed(body.kind)
    base_url = (fixed or body.base_url or "").rstrip("/")
    if not base_url:
        raise problems.ProblemError(
            400,
            "base_url_required",
            "Base URL required",
            "Give the worker's address, e.g. https://gpu.example.com:4101."
            if body.kind == state.Kind.BLOOM
            else "Give the server's base URL, up to and including /v1.",
        )
    name = (body.name or "").strip() or providers.NAMES[body.kind]
    provider = state.Provider(
        id=_new_id(rt, name),
        kind=body.kind,
        name=name,
        base_url=base_url,
        private=await providers.check_base_url(base_url),
    )
    api_key = body.api_key.get_secret_value() if body.api_key else None
    sealed = _seal(rt, provider, api_key)
    available = await providers.list_models(rt.client, provider, api_key)
    provider.checked_at = _now()
    rt.state.put_provider(provider, sealed)
    return _check(rt, provider, available)


@router.get("/{provider_id}", responses=problems.responses(404))
def get_provider(provider_id: _Id, rt: deps.Runtime) -> schemas.ProviderOut:
    """Returns a provider and the models it offers."""
    return _out(rt, _get(rt, provider_id), _roles(rt))


@router.patch("/{provider_id}", responses=_ERRORS)
async def update_provider(
    provider_id: _Id, body: schemas.ProviderUpdate, rt: deps.Runtime
) -> schemas.ProviderOut:
    """Renames a provider, or changes its URL or key.

    A new URL or key is kept only once the provider answers with it. A new
    URL needs the key again, in the same request, if the provider has one:
    a saved key never goes to an address it was not entered for.
    """
    provider = _get(rt, provider_id)
    if body.name is not None:
        provider.name = body.name.strip() or provider.name
    sealed = None
    if body.base_url is not None or body.api_key is not None:
        api_key = (
            body.api_key.get_secret_value() or None
            if body.api_key is not None
            else rt.api_key(provider)
        )
        if body.base_url is not None:
            if provider.kind in providers.BASE_URLS:
                raise _fixed(provider.kind)
            if body.api_key is None and api_key:
                word = providers.secret(provider.kind)
                raise problems.ProblemError(
                    400,
                    "provider_key_required",
                    f"{word.capitalize()} required",
                    f"Enter {provider.name}'s {word} again with the new "
                    f"address: a saved {word} is only sent where it was "
                    "entered for.",
                )
            provider.base_url = body.base_url.rstrip("/")
            provider.private = await providers.check_base_url(provider.base_url)
        await providers.list_models(rt.client, provider, api_key)
        # Sealed again for the address it now goes to, or removed.
        sealed = _seal(rt, provider, api_key) or b""
        provider.status, provider.status_detail = "ok", None
        provider.checked_at = _now()
    rt.state.put_provider(provider, sealed)
    return _out(rt, provider, _roles(rt))


@router.delete(
    "/{provider_id}", status_code=204, responses=problems.responses(404)
)
def delete_provider(provider_id: _Id, rt: deps.Runtime) -> None:
    """Removes a provider and its key; roles bound to its models unbind.

    A system role is bound at once to the local model Bloom would choose
    for it, if that model is downloaded; nothing is downloaded unasked.
    Core re-plans module roles the same way.
    """
    provider = _get(rt, provider_id)
    for role, binding in rt.state.bindings().items():
        remote = binding.remote
        if not remote or remote[0] != provider.id:
            continue
        rt.state.delete_binding(role)
        local = _local(rt, role)
        if local is None:
            rt.bus.publish(
                "role.deleted", roles_api.role_out(rt, role, None, binding)
            )
        else:
            rt.state.put_binding(local)
            rt.bus.publish("role.updated", roles_api.role_out(rt, role, local))
    rt.state.delete_provider(provider.id)


def _local(rt: runtime.Runtime, role: str) -> state.Binding | None:
    """Returns a system role's choice of a downloaded model, if it has one."""
    if role not in rt.catalog.roles:
        return None
    plan = roles_api.role_out(rt, role, None).plan
    found = rt.catalog.variant(plan.variant or "")
    if plan.status != "ok" or not plan.downloaded or found is None:
        return None
    model, variant = found
    return state.Binding(
        role=role,
        capability=model.capability,
        model=model.id,
        variant=variant.id,
        dimensions=model.dimensions,
        origin="auto",
        updated_at=datetime.datetime.now(datetime.UTC),
    )


@router.post("/{provider_id}/test", responses=_ERRORS)
async def test_provider(
    provider_id: _Id, rt: deps.Runtime
) -> schemas.ProviderCheck:
    """Asks the provider for its models, which also tests its key.

    The provider's status records the outcome: `key_rejected` or
    `unreachable` when it fails, `ok` again when it answers. A worker's
    models it offers take what its catalog says of them now, and one it no
    longer has is marked `missing`.
    """
    provider = _get(rt, provider_id)
    try:
        available = await providers.list_models(
            rt.client, provider, rt.api_key(provider)
        )
    except problems.ProblemError as error:
        providers.record(rt.state, provider, error)
        raise
    providers.record(rt.state, provider, None)
    provider = _get(rt, provider_id)
    if provider.kind == state.Kind.BLOOM:
        listed = {model.model: model for model in available}
        provider.models = [
            _named(listed[model.model], model.name)
            if model.model in listed
            else model.model_copy(update={"missing": True})
            for model in provider.models
        ]
        rt.state.put_provider(provider)
    return _check(rt, provider, available)


@router.put("/{provider_id}/models", responses=_ERRORS)
async def set_provider_models(
    provider_id: _Id, body: schemas.ProviderModelsIn, rt: deps.Runtime
) -> schemas.ProviderOut:
    """Chooses the models a provider offers to roles, with their features.

    A model a role is bound to stays offered until that role is changed.
    A worker's models are its downloaded image models, asked of it now:
    their features, family and settings are what its catalog says, not
    the request's. One it offered and no longer has stays, marked
    `missing`, so that the others can be saved; a role bound to it is told
    so when it draws (`worker_model_missing`).
    """
    provider = _get(rt, provider_id)
    listed: dict[str, state.RemoteModel] | None = None
    if provider.kind == state.Kind.BLOOM:
        found = await providers.list_models(
            rt.client, provider, rt.api_key(provider)
        )
        listed = {model.model: model for model in found}
        # What changed while the worker was asked is kept.
        provider = _get(rt, provider_id)
    offered = {model.model: model for model in provider.models}
    roles = _roles(rt)
    kept = {model.model for model in body.models}
    for model in provider.models:
        bound = roles.get(f"{provider.id}:{model.model}")
        if model.model not in kept and bound:
            raise problems.ProblemError(
                409,
                "remote_model_in_use",
                "Model in use",
                f"{model.name} answers for {', '.join(bound)}. Bind those "
                "roles to another model first.",
            )
    chosen = []
    for model in body.models:
        if listed is None:
            chosen.append(
                state.RemoteModel(
                    model=model.model,
                    name=(model.name or "").strip() or model.model,
                    features=sorted(set(model.features)),
                    context=model.context,
                )
            )
        elif model.model in listed:
            chosen.append(_named(listed[model.model], model.name))
        elif model.model in offered:
            gone = offered[model.model].model_copy(update={"missing": True})
            chosen.append(_named(gone, model.name))
        else:
            raise problems.ProblemError(
                404,
                "provider_model_not_found",
                "Model not found",
                f"{provider.name} has no downloaded image model "
                f"{model.model!r}. Download it on the worker (for instance "
                "with BLOOM_MODELS_PULL), then test the provider.",
            )
    provider.models = chosen
    rt.state.put_provider(provider)
    return _out(rt, provider, roles)


@router.get("/{provider_id}/library/entries", responses=_ERRORS)
async def list_worker_library_entries(
    provider_id: _Id, rt: deps.Runtime
) -> list[library.LibraryEntryOut]:
    """Lists a worker's library: the LoRAs its image models draw with.

    The worker's admin fills it, under the worker's own content settings;
    a role bound to one of its models draws with these, by id.
    """
    provider = _get(rt, provider_id)
    if provider.kind != state.Kind.BLOOM:
        raise problems.ProblemError(
            400,
            "provider_has_no_library",
            "No library",
            f"{provider.name} is not a Bloom worker, so it has no library.",
        )
    try:
        return await providers.worker_library(
            rt.client, provider, rt.api_key(provider)
        )
    except problems.ProblemError as error:
        providers.record(rt.state, provider, error)
        raise


def _named(model: state.RemoteModel, name: str | None) -> state.RemoteModel:
    """A worker's model under the name an admin gave it, if any."""
    return model.model_copy(update={"name": (name or "").strip() or model.name})


def _get(rt: runtime.Runtime, provider_id: str) -> state.Provider:
    provider = rt.state.provider(provider_id)
    if provider is None:
        raise problems.ProblemError(
            404,
            "provider_not_found",
            "Unknown provider",
            f"No provider {provider_id!r}; see GET /providers.",
        )
    return provider


def _new_id(rt: runtime.Runtime, name: str) -> str:
    base = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
    if not base or not base[0].isalpha():
        base = f"p-{base}".rstrip("-")
    taken = set(rt.state.providers())
    found, number = base, 2
    while found in taken:
        found, number = f"{base}-{number}", number + 1
    return found


def _fixed(kind: state.Kind) -> problems.ProblemError:
    return problems.ProblemError(
        400,
        "base_url_fixed",
        "Base URL is fixed",
        f"{providers.NAMES[kind]} has one address. Add a provider of kind "
        "openai_compatible for another.",
    )


def _seal(
    rt: runtime.Runtime, provider: state.Provider, api_key: str | None
) -> bytes | None:
    if not api_key:
        return None
    secret = rt.settings.secret_key
    if secret is None:
        raise problems.ProblemError(
            409,
            "secret_key_missing",
            "No secret key",
            "The model manager has no BLOOM_MODELS_SECRET_KEY to encrypt "
            "the key with. Set it to core's BLOOM_SECRET_KEY and restart it.",
        )
    return providers.encrypt(secret.get_secret_value(), provider, api_key)


def _roles(rt: runtime.Runtime) -> dict[str, list[str]]:
    """Roles bound to providers' models, by variant id."""
    found: dict[str, list[str]] = {}
    for role, binding in rt.state.bindings().items():
        if binding.remote:
            found.setdefault(binding.variant, []).append(role)
    return found


def _model_out(
    provider: state.Provider,
    model: state.RemoteModel,
    exposed: bool,
    roles: dict[str, list[str]],
) -> schemas.RemoteModelOut:
    variant = f"{provider.id}:{model.model}"
    return schemas.RemoteModelOut(
        variant=variant,
        model=model.model,
        name=model.name,
        capability=model.capability,
        features=model.features,
        context=model.context,
        family=model.family,
        image=model.image,
        exposed=exposed,
        roles=roles.get(variant, []),
        missing=model.missing,
    )


def _out(
    rt: runtime.Runtime,
    provider: state.Provider,
    roles: dict[str, list[str]],
) -> schemas.ProviderOut:
    return schemas.ProviderOut(
        id=provider.id,
        kind=provider.kind,
        name=provider.name,
        base_url=provider.base_url,
        host=providers.host(provider.base_url),
        logo=providers.logo(provider.kind, provider.base_url),
        has_key=bool(rt.state.provider_key(provider.id)),
        private=provider.private,
        status=provider.status,
        status_detail=provider.status_detail,
        checked_at=provider.checked_at,
        models=[_model_out(provider, m, True, roles) for m in provider.models],
    )


def _check(
    rt: runtime.Runtime,
    provider: state.Provider,
    available: list[state.RemoteModel],
) -> schemas.ProviderCheck:
    roles = _roles(rt)
    offered = {model.model: model for model in provider.models}
    return schemas.ProviderCheck(
        provider=_out(rt, provider, roles),
        available=[
            _model_out(
                provider, offered.get(m.model, m), m.model in offered, roles
            )
            for m in available
        ],
    )


def _now() -> datetime.datetime:
    return datetime.datetime.now(datetime.UTC)
