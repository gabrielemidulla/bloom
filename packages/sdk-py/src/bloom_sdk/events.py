"""Events a module pushes to the dashboards of its users."""

from typing import Any

from bloom_sdk import core as core_lib


class Events:
    """Publishes events; needs the `events` permission in the manifest."""

    def __init__(self, core: core_lib.Core) -> None:
        self._core = core

    async def publish(
        self,
        name: str,
        data: dict[str, Any] | None = None,
        user_id: str | None = None,
    ) -> None:
        """Sends an event to dashboards, as `module.event` on `/events`.

        Args:
            name: What happened, e.g. `note.created`.
            data: Details, as JSON.
            user_id: Deliver it only to this user; everyone if omitted.

        Raises:
            bloom_sdk.BloomError: Core refused or is unreachable.
        """
        await self._core.request(
            "POST",
            "/module/events",
            json={"name": name, "data": data or {}, "user_id": user_id},
        )
