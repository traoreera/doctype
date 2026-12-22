"""L'organisation d'un appel IPC, et les canaux où elle peut parler."""

from __future__ import annotations

from ..utils import InvalidChannel, is_broadcast_channel


def call_tenant() -> str | None:
    """L'organisation que porte l'appel en cours (posée par xcore), ou `None` : une tâche de fond, un opérateur, un hôte sans organisations."""
    from xcore.kernel.tenancy import _current_tenant_id

    tenant = _current_tenant_id.get(None)
    return None if tenant in (None, "", "default") else str(tenant)


def own_channels(channels: list[str]) -> list[str]:
    """Un canal de diffusion porte le texte à tous ses abonnés : fait POUR une organisation, l'appel ne vise que le sien."""
    tenant = call_tenant()
    if tenant is not None:
        for channel in channels:
            if is_broadcast_channel(channel) and channel != f"tenant-{tenant}":
                raise InvalidChannel(f"Le canal « {channel} » n'est pas celui de l'organisation de l'appel.")
    return channels
