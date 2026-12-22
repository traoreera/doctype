"""Briques partagées des routes de l'API : une erreur du moteur devient la réponse HTTP qu'elle porte, et `filters` se lit d'une seule façon."""

from __future__ import annotations

import json
from typing import Any, Awaitable, Callable, NoReturn, TypeVar

from fastapi import HTTPException

from xcore_doctype.core.errors import DoctypeError

T = TypeVar("T")


def _raise(e: DoctypeError) -> NoReturn:
    raise HTTPException(status_code=e.status, detail=e.as_detail()) from e


async def guard(call: Awaitable[T]) -> T:
    try:
        return await call
    except DoctypeError as e:
        _raise(e)


def guard_sync(fn: Callable[[], T]) -> T:
    try:
        return fn()
    except DoctypeError as e:
        _raise(e)


def read_json(raw: str) -> Any:
    """Le JSON d'un paramètre de requête, ou `ValueError`. Des milliers de crochets débordent la pile de `json` (`RecursionError`) : pour
    l'appelant c'est la même faute, un paramètre qui ne se lit pas."""
    try:
        return json.loads(raw)
    except RecursionError:
        raise ValueError("JSON imbriqué trop profondément") from None


def parse_filters(filters: str | None) -> Any:
    """Le paramètre `filters` d'une lecture : du JSON, ou rien. Son CONTENU (champs, opérateurs) est jugé par le service."""
    try:
        return read_json(filters) if filters else None
    except ValueError:
        raise HTTPException(status_code=422, detail={"code": "validation_failed", "msg": "filters n'est pas du JSON valide"}) from None
