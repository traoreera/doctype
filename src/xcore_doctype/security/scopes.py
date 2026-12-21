"""Les périmètres fournis par un plugin (traoreera/doctype#96) : `match: {field: mailbox, provider: mail.mailboxes}`.

Auth ne dit pas quelles boîtes, quels entrepôts ou quelles agences un utilisateur voit : un plugin de confiance le calcule. Il
enregistre une fonction (service `doctype_scopes`), appelée une fois par requête d'utilisateur, à la porte, avant tout jugement de
droit. Tout ce qui n'aboutit pas (fonction absente, erreur, délai, réponse qui n'est pas une liste, liste trop longue) donne une
liste VIDE : la ligne de permission qui la cite n'accorde alors rien.
"""

from __future__ import annotations

import asyncio
import re
from dataclasses import replace
from typing import Any, Awaitable, Callable, Iterable

from .context import RequestContext

MAX_SCOPE_VALUES = 1000
SCOPE_TIMEOUT = 2.0
_NAME = re.compile(r"^[a-z0-9_]+\.[a-z0-9_]+$")

Provider = Callable[[RequestContext], Awaitable[Iterable[str]]]


class ScopeProviders:
    """Une instance par plugin chargé (D8). Le nom commence par celui du plugin qui enregistre, comme pour les hooks."""

    def __init__(self, log: Any, *, timeout: float = SCOPE_TIMEOUT) -> None:
        self._log, self._timeout = log, timeout
        self._items: dict[str, tuple[str, Provider]] = {}

    def register(self, owner: str, name: str, provider: Provider) -> None:
        if not _NAME.match(name) or name.split(".", 1)[0] != owner:
            raise ValueError(f"périmètre {name!r} : attendu `{owner}.<nom>`")
        if name in self._items:
            raise ValueError(f"périmètre {name!r} déjà enregistré")
        self._items[name] = (owner, provider)

    def unregister_owner(self, owner: str) -> None:
        self._items = {n: v for n, v in self._items.items() if v[0] != owner}

    def clear(self) -> None:
        self._items.clear()

    async def resolve(self, ctx: RequestContext) -> RequestContext:
        if ctx.is_system or ctx.user_id is None or not self._items:
            return ctx
        names = list(self._items)
        values = await asyncio.gather(*(self._one(ctx, n, self._items[n][1]) for n in names))
        return replace(ctx, scopes=dict(zip(names, values)))

    async def _one(self, ctx: RequestContext, name: str, provider: Provider) -> frozenset[str]:
        try:
            found = await asyncio.wait_for(provider(ctx), self._timeout)
            if not isinstance(found, (list, tuple, set, frozenset)):
                raise TypeError("la fonction doit rendre une liste de chaînes")
            values = frozenset(v for v in found if isinstance(v, str) and v)
            if len(values) > MAX_SCOPE_VALUES:
                raise ValueError(f"plus de {MAX_SCOPE_VALUES} valeurs")
            return values
        except Exception as e:  # noqa: BLE001 - échec fermé
            self._log.error("scope provider failed", provider=name, tenant=ctx.tenant_id, error=repr(e))
            return frozenset()
