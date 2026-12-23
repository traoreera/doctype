"""Clés d'API (palier 70, inventaire M) : un secret `xdtk_…` par utilisateur, pour les intégrations HTTP.

Une clé n'est JAMAIS stockée : la table `xdt_api_key` garde son empreinte SHA-256 et son préfixe d'affichage. Elle vaut les
droits de son propriétaire AU MOMENT de l'appel — les grants sont redemandés à xauth (`xauth.user.permissions`, le même appel
que xflow fait pour ses runs) : révoquer un rôle ferme aussi la clé, et une clé volée ne survit pas à la perte des droits.

Ce que coûte l'identité d'un appel par clé. xcore la demande DEUX fois par requête (son middleware, puis la route) : la clé est
donc relue deux fois — une révocation vaut dès la requête suivante, sans rien retenir d'une requête à l'autre —, mais rien
n'est ÉCRIT à chaque fois. « Dernière utilisation » est une indication pour qui gère ses clés, pas un journal : elle est posée
au plus une fois par `LAST_USED_EVERY` et par clé (mesuré sur un fichier SQLite : deux écritures validées par requête faisaient
22 ms d'identité, et prenaient deux fois le verrou d'écriture de la base pour une simple lecture), et une écriture manquée
— base occupée — ne refuse jamais l'appel : avant, elle faisait répondre 401 à une clé valable.

- La gestion passe par l'API ordinaire (`/api-keys`, une session) : chacun gère SES clés, le secret n'est rendu qu'à la création ;
- l'usage est `Authorization: Bearer xdtk_…` sur les routes HTTP — `context.http_context` aiguille ce préfixe vers
  `ApiKeyService.principal`, qui rend un `AuthPayload` comme celui d'un jeton. Le chemin IPC (actions xcore) n'accepte que les
  jetons d'xauth : une clé ne sert qu'à l'API REST.
"""

from __future__ import annotations

import hashlib
import secrets
import time
from datetime import UTC, datetime
from typing import Any, Awaitable, Callable, Mapping

from sqlalchemy import select, update

from xcore_doctype.security.context import API_KEY_PREFIX, RequestContext
from xcore_doctype.store.tables import SystemTables
from xcore_doctype.core.errors import ContextError, NotFound, ValidationFailed

Clock = Callable[[], datetime]
GRANTS_ACTION = "xauth.user.permissions"  # l'action d'xauth (et de dev-auth) qui rend les grants d'un membre, comme xflow
GRANTS_PLUGIN = "auth"
GRANTS_TTL = 60.0  # les droits d'une clé sont redemandés au plus une fois par minute et par membre
# Sans réponse d'xauth la clé n'a AUCUN droit (échec fermé) — mais ce « rien » n'est pas une réponse : il se redemande vite,
# sinon un redémarrage d'xauth d'une seconde refusait une intégration pendant une minute entière.
GRANTS_RETRY = 5.0
LAST_USED_EVERY = 60.0  # secondes : « dernière utilisation » est écrite au plus une fois par période, par clé et par processus
MAX_LABEL = 140


def _now() -> datetime:
    return datetime.now(UTC)


def _digest(secret: str) -> str:
    return hashlib.sha256(secret.encode()).hexdigest()


class ApiKeyService:
    """Le cycle de vie des clés d'un tenant : création, liste, révocation, et la résolution d'un `Bearer xdtk_…` en principal."""

    def __init__(
        self,
        db: Any,
        tables: SystemTables,
        *,
        caller: Callable[..., Awaitable[Any]] | None = None,
        plugin_name: str = "",
        grants: Callable[[str, str], Awaitable[list[str]]] | None = None,
        grants_ttl: float = GRANTS_TTL,
        last_used_every: float = LAST_USED_EVERY,
        clock: Clock = _now,
        logger: Any = None,
    ) -> None:
        self._db, self._t, self._clock = db, tables.api_keys, clock
        self._caller, self._me, self._log = caller, plugin_name, logger
        self._grants_fn = grants  # injectable en test ; sinon l'action `xauth.user.permissions` via `caller`
        self._ttl = grants_ttl
        self._cache: dict[tuple[str, str], tuple[float, list[str]]] = {}  # (tenant, membre) -> (échéance, grants)
        # (tenant, clé) -> l'instant de la dernière écriture de `last_used`. Seule une clé VALABLE y entre (après `_find`) :
        # sa taille est celle de la table, jamais celle de ce qu'un inconnu envoie.
        self._stamp_every = last_used_every
        self._stamped: dict[tuple[str, str], float] = {}

    # ── Gestion (une session, routes `/api-keys`) ─────────────
    async def create(self, ctx: RequestContext, label: Any) -> dict[str, Any]:
        """Une clé pour l'appelant : le secret complet n'est rendu QU'ICI, la base n'en garde que l'empreinte."""
        ctx.require_identity()
        label = (label or "").strip() if isinstance(label, str) else ""
        if not label or len(label) > MAX_LABEL:
            raise ValidationFailed(f"label attendu : 1 à {MAX_LABEL} caractères")
        secret = f"{API_KEY_PREFIX}{secrets.token_urlsafe(32)}"
        row = {
            "tenant_id": ctx.tenant_id, "id": secrets.token_hex(16), "key_hash": _digest(secret),
            "prefix": secret[:16], "owner": ctx.owner_id, "label": label,
            "creation": self._clock(), "last_used": None, "revoked_at": None,
        }
        async with self._db.session() as session:
            await session.execute(self._t.insert().values(**row))
            await session.commit()
        return {"id": row["id"], "label": label, "prefix": row["prefix"], "key": secret, "creation": row["creation"].isoformat()}

    async def list(self, ctx: RequestContext) -> list[dict[str, Any]]:
        """Les clés de l'appelant (actives ou révoquées), les plus récentes d'abord. Jamais l'empreinte."""
        ctx.require_identity()
        t = self._t
        async with self._db.session() as session:
            rows = (
                await session.execute(
                    select(t).where(t.c.tenant_id == ctx.tenant_id, t.c.owner == ctx.owner_id).order_by(t.c.creation.desc())
                )
            ).mappings().all()
        return [
            {
                "id": r["id"], "label": r["label"], "prefix": r["prefix"], "creation": r["creation"].isoformat(),
                "last_used": r["last_used"].isoformat() if r["last_used"] else None,
                "revoked": r["revoked_at"] is not None,
            }
            for r in rows
        ]

    async def revoke(self, ctx: RequestContext, key_id: str) -> dict[str, Any]:
        """Révoque LA clé de l'appelant (idempotent : une clé déjà révoquée le reste). Une clé d'un autre ne se voit pas."""
        ctx.require_identity()
        t = self._t
        async with self._db.session() as session:
            res = await session.execute(
                update(t)
                .where(t.c.tenant_id == ctx.tenant_id, t.c.id == key_id, t.c.owner == ctx.owner_id, t.c.revoked_at.is_(None))
                .values(revoked_at=self._clock())
            )
            if res.rowcount == 0:
                known = (
                    await session.execute(
                        select(t.c.id).where(t.c.tenant_id == ctx.tenant_id, t.c.id == key_id, t.c.owner == ctx.owner_id)
                    )
                ).first()
                if known is None:
                    raise NotFound("api_key_not_found", "Clé introuvable")
            await session.commit()
        return {"id": key_id, "revoked": True}

    # ── Usage : un Bearer `xdtk_…` devient un principal ───────
    async def principal(self, request: Any) -> Mapping[str, Any]:
        """Le `AuthPayload` d'une clé d'API, ou `ContextError` 401. Appelé par `http_context` AVANT le jeton d'xauth."""
        scheme, _, token = request.headers.get("authorization", "").partition(" ")
        token = token.strip()
        tenant = getattr(request.state, "tenant_id", None)
        if scheme.lower() != "bearer" or not token.startswith(API_KEY_PREFIX) or not tenant:
            raise ContextError("invalid_api_key", 401, "Clé d'API invalide")
        return await self.principal_by_token(token, tenant=tenant)

    async def principal_by_token(self, token: str, *, tenant: str | None = None) -> Mapping[str, Any]:
        """La même chose, depuis le jeton seul : le backend d'auth d'xcore 2.11 le demande AVANT que le tenant soit connu."""
        if not token.startswith(API_KEY_PREFIX):
            raise ContextError("invalid_api_key", 401, "Clé d'API invalide")
        row = await self._find(tenant, _digest(token))
        if row is not None and tenant is None:
            tenant = row["tenant_id"]
        if row is None or row["revoked_at"] is not None or tenant is None:
            raise ContextError("invalid_api_key", 401, "Clé d'API invalide")
        await self._stamp(tenant, row["id"])
        permissions = await self._permissions(tenant, row["owner"])
        return {"sub": row["owner"], "permissions": permissions, "user": {"id": row["owner"], "tenant_id": tenant}}

    async def _stamp(self, tenant: str, key_id: str) -> None:
        """Pose `last_used`, au plus une fois par période et par clé. Jamais dans la lecture du droit, et jamais un refus."""
        now = time.monotonic()
        last = self._stamped.get((tenant, key_id))
        if last is not None and now - last < self._stamp_every:
            return
        # Marqué AVANT d'écrire : les deux portes d'une requête et les appels simultanés d'une même clé n'écrivent qu'une
        # fois. Et gardé si l'écriture échoue : une base occupée n'est pas sollicitée de nouveau à chaque appel.
        self._stamped[(tenant, key_id)] = now
        try:
            async with self._db.session() as session:
                await session.execute(update(self._t).where(self._t.c.tenant_id == tenant, self._t.c.id == key_id).values(last_used=self._clock()))
                await session.commit()
        except Exception as e:  # noqa: BLE001 - une indication qu'on n'a pas pu écrire ne refuse pas une clé valable
            self._warn("api key last use not recorded", key_id=key_id, error=repr(e)[:300])

    async def _find(self, tenant: str | None, key_hash: str) -> dict[str, Any] | None:
        t = self._t
        where = t.c.key_hash == key_hash
        if tenant is not None:
            where = where & (t.c.tenant_id == tenant)
        async with self._db.session() as session:
            row = (await session.execute(select(t).where(where))).mappings().first()
        return dict(row) if row else None

    async def _permissions(self, tenant: str, owner: str) -> list[str]:
        """Les grants du propriétaire, redemandés à xauth (cache `grants_ttl`) : une clé vaut les droits du moment, pas ceux de sa création."""
        key = (tenant, owner)
        hit = self._cache.get(key)
        if hit is not None and time.monotonic() < hit[0]:
            return hit[1]
        answered = await self._resolve_grants(tenant, owner)
        perms = answered or []
        # Une réponse vaut `grants_ttl` ; une absence de réponse ne vaut que le temps de ne pas marteler xauth.
        keep = self._ttl if answered is not None else min(self._ttl, GRANTS_RETRY)
        self._cache[key] = (time.monotonic() + keep, perms)
        return perms

    async def _resolve_grants(self, tenant: str, owner: str) -> list[str] | None:
        """Les grants du membre ; `None` quand xauth n'a PAS répondu (injoignable, en erreur, refus de l'appel) : aucun droit, à redemander."""
        if self._grants_fn is not None:
            return list(await self._grants_fn(tenant, owner))
        if self._caller is None:
            return []  # pas d'appel de plugin (hôte minimal) : aucune clé ne donne de droit, et cela ne changera pas
        try:
            answer = await self._caller(
                GRANTS_PLUGIN, GRANTS_ACTION, {"user_id": owner, "tenant_id": tenant},
                caller=self._me, tenant_id=tenant, principal=None,
            )
        except Exception as e:  # noqa: BLE001 - xauth injoignable : la clé n'a aucun droit (échec fermé)
            self._warn("api key rights unavailable", owner=owner, error=repr(e)[:300])
            return None
        perms = answer.get("permissions") if isinstance(answer, dict) and answer.get("status", "ok") == "ok" else None
        if not isinstance(perms, list):
            # Le refus le plus probable : `allowed_callers` d'xauth ne nomme pas ce plugin (le message d'xcore dit quoi ajouter).
            said = answer.get("msg") if isinstance(answer, dict) else None
            self._warn("api key rights answered something unexpected", owner=owner, answer=str(said)[:300] if said else None)
            return None
        return [str(p) for p in perms]

    def _warn(self, message: str, **fields: Any) -> None:
        if self._log is None:
            return
        try:
            self._log.warning(message, **fields)  # pas de champ `plugin` ni `msg` : le logger d'xcore les réserve
        except Exception:  # noqa: BLE001 - une ligne de journal ne doit jamais faire échouer une requête
            pass
