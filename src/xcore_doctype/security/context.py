"""Contexte de requête explicite (D17, D20, annexe A).

Le service `Document` ne lit jamais les ContextVar d'xcore : chaque entrée (route HTTP
ou action xcore) construit un `RequestContext` immuable et le passe en premier argument.
"""

from __future__ import annotations

from dataclasses import dataclass, field, fields
from typing import Any, Awaitable, Callable, Literal, Mapping

from fastapi import HTTPException, Request
from xcore.kernel.api import get_current_user
from xcore.kernel.api.auth import get_current_principal
from xcore.kernel.tenancy import _current_tenant_id

# Import privé : à exposer publiquement côté xcore (process/doctype.md §14, point 3).
from xcore.kernel.tenancy.services import _validate_tenant

from xcore_doctype.features.translations import parse_language
from xcore_doctype.core.errors import ConfigurationError, ContextError

Source = Literal["http", "ipc", "system"]

# Clés d'API (apikeys.py) : le préfixe d'un secret `xdtk_…`. Un Bearer qui le porte n'est PAS un jeton d'xauth :
# `http_context` le confie au résolveur posé par le plugin au chargement (registre local, comme `register_auth_backend`).
API_KEY_PREFIX = "xdtk_"
_api_key_resolver: Callable[[Request], Awaitable[Mapping[str, Any]]] | None = None


def register_api_key_resolver(resolver: Callable[[Request], Awaitable[Mapping[str, Any]]]) -> None:
    """Appelé par le plugin au `on_load` : `(request) -> AuthPayload`, ou `ContextError` 401 si la clé est mauvaise."""
    global _api_key_resolver
    _api_key_resolver = resolver


def unregister_api_key_resolver() -> None:
    global _api_key_resolver
    _api_key_resolver = None


class _ApiKeyAuthBackend:
    """Le backend d'auth d'xcore, délégué, qui sait aussi lire un `Bearer xdtk_…`.

    Depuis xcore 2.11 le `TenantMiddleware` résout le principal AVANT les routes (pour lier `X-Tenant-ID` à un claim) :
    sans ce relais, un appel par clé d'API était refusé en 401 `authentication_required` avant même d'atteindre
    `http_context`. Le backend d'xauth (chargé avant nous) fait tout le reste, y compris les jetons ordinaires.
    """

    def __init__(self, delegate: Any, resolve_token: Callable[[str], Awaitable[Mapping[str, Any]]]) -> None:
        self.delegate = delegate
        self._resolve_token = resolve_token

    async def extract_token(self, request: Any) -> str | None:
        return await self.delegate.extract_token(request)

    async def decode_token(self, token: str) -> Mapping[str, Any] | None:
        if token.startswith(API_KEY_PREFIX):
            return await self._resolve_token(token)
        return await self.delegate.decode_token(token)

    async def has_permission(self, payload: Mapping[str, Any], permission: str) -> bool:
        return await self.delegate.has_permission(payload, permission)


def install_api_key_auth_backend(
    resolve_token: Callable[[str], Awaitable[Mapping[str, Any]]],
) -> Any | None:
    """Enveloppe le backend d'auth déjà posé par xauth ; sans backend (hôte minimal), ne fait rien."""
    from xcore.kernel.api import get_auth_backend, register_auth_backend

    delegate = get_auth_backend()
    if delegate is None:
        return None
    backend = _ApiKeyAuthBackend(delegate, resolve_token)
    register_auth_backend(backend)
    return backend


def remove_api_key_auth_backend(backend: Any) -> None:
    """Rend le backend d'origine, et seulement s'il est encore le nôtre (un autre plugin a pu en poser un)."""
    from xcore.kernel.api import get_auth_backend, register_auth_backend

    if backend is not None and get_auth_backend() is backend:
        register_auth_backend(backend.delegate)


def _str_set(raw: Any) -> frozenset[str]:
    """Une collection de chaînes, sinon rien : une chaîne unique n'est pas une liste (« abc » deviendrait {a, b, c})."""
    if isinstance(raw, (list, tuple, set, frozenset)):
        return frozenset(r for r in raw if isinstance(r, str))
    return frozenset()


@dataclass(frozen=True, slots=True)
class ContextSettings:
    """Lu dans le bloc `doctype:` du manifeste.

    xcore n'expose pas `tenancy.enabled` aux plugins : `enforce_tenant_binding` est donc un
    réglage explicite, vrai par défaut (échec fermé). Il ne doit être mis à faux que si la
    tenancy d'xcore est désactivée.
    """

    enforce_tenant_binding: bool = True
    tenant_claim: str = "tenant_id"
    require_tenant_claim: bool = True
    cross_tenant_grant: str = "doctype:cross_tenant"
    # Pas un réglage du manifeste : les périmètres des plugins (#96), posés au chargement, que chaque porte résout.
    scopes: Any = field(default=None, compare=False)

    @classmethod
    def from_plugin_config(cls, config: Mapping[str, Any]) -> "ContextSettings":
        block = dict((config or {}).get("doctype") or {})
        known = {f.name for f in fields(cls)} - {"scopes"}
        # Les autres clés du bloc (ex. doctypes_dirs) ne concernent pas ce réglage.
        wanted = {k: v for k, v in block.items() if k in known}
        for key in ("enforce_tenant_binding", "require_tenant_claim"):
            if key in wanted and not isinstance(wanted[key], bool):
                raise ConfigurationError(f"doctype.{key} doit être un booléen")
        for key in ("tenant_claim", "cross_tenant_grant"):
            if key in wanted and not (isinstance(wanted[key], str) and wanted[key]):
                raise ConfigurationError(f"doctype.{key} doit être une chaîne non vide")
        return cls(**wanted)


@dataclass(frozen=True, slots=True)
class RequestContext:
    tenant_id: str
    principal: Mapping[str, Any] | None
    source: Source
    request_id: str | None = None
    reason: str | None = None  # renseigné uniquement pour source == "system"
    # La langue des libellés renvoyés (`Accept-Language`, deux lettres), ou None : les textes tels que les définitions les écrivent.
    language: str | None = None
    # Les valeurs des périmètres de plugins pour CET utilisateur (`ScopeProviders.resolve`) ; absent = rien.
    scopes: Mapping[str, frozenset[str]] = field(default_factory=dict)

    # ── Accesseurs ────────────────────────────────────────────
    @property
    def is_system(self) -> bool:
        return self.source == "system"

    @property
    def user_id(self) -> str | None:
        return (self.principal or {}).get("sub")

    @property
    def owner_id(self) -> str:
        """Valeur écrite dans la colonne `owner` à la création."""
        return self.user_id or "system"

    @property
    def permissions(self) -> frozenset[str]:
        """Grants du principal (`plugin:ressource:action`). C'est ce que les règles de DocType comparent."""
        return _str_set((self.principal or {}).get("permissions"))

    @property
    def roles(self) -> frozenset[str]:
        """Noms de rôle : informatifs (libres et par tenant chez auth). Aucune règle de DocType ne s'y fie."""
        return _str_set((self.principal or {}).get("roles"))

    def user_attr(self, name: str) -> Any:
        return ((self.principal or {}).get("user") or {}).get(name)

    def require_identity(self) -> None:
        if not self.is_system and self.user_id is None:
            raise ContextError("unauthenticated", 401)

    # ── Constructeurs ─────────────────────────────────────────
    @classmethod
    def system(cls, tenant_id: str, reason: str) -> "RequestContext":
        """Jobs et appels service à service : explicite, journalisé par le service."""
        if not reason or not reason.strip():
            raise ContextError("system_reason_required", 500)
        return cls(_checked_tenant(tenant_id), None, "system", reason=reason)

    @classmethod
    def from_ipc(cls, settings: ContextSettings) -> "RequestContext":
        """Appelé dans une action : lit les ContextVar posées par `Supervisor._dispatch`."""
        principal = get_current_principal()
        if principal is None:
            raise ContextError("unauthenticated", 401)
        tenant = _bind_tenant(_current_tenant_id.get(), principal, settings)
        return cls(tenant, principal, "ipc")

    @classmethod
    def from_http(
        cls, request: Request, principal: Mapping[str, Any], settings: ContextSettings
    ) -> "RequestContext":
        # Posé par TenantMiddleware, que seul `Xcore.setup(app)` installe.
        requested = getattr(request.state, "tenant_id", None)
        if requested is None:
            if settings.enforce_tenant_binding:
                # Échec fermé : sans middleware, retomber sur "default" masquerait le tenant demandé.
                raise ContextError(
                    "tenant_middleware_missing", 500,
                    "TenantMiddleware n'est pas installé : ajoutez `xcore.setup(app)` dans main.py (voir `xcore-doctype doctor`)",
                )
            requested = "default"
        tenant = _bind_tenant(requested, principal, settings)
        return cls(tenant, principal, "http", request.headers.get("x-request-id"), language=parse_language(request.headers.get("accept-language")))


def _checked_tenant(tenant_id: str) -> str:
    try:
        return _validate_tenant(tenant_id)
    except ValueError as e:
        raise ContextError("invalid_tenant", 400) from e


def _bind_tenant(requested: str, principal: Mapping[str, Any], s: ContextSettings) -> str:
    """Le tenant du header n'est qu'une demande : il doit être couvert par l'identité."""
    tenant = _checked_tenant(requested)
    if not s.enforce_tenant_binding:
        return tenant
    claim = principal.get(s.tenant_claim) or (principal.get("user") or {}).get(s.tenant_claim)
    if claim is None:
        if s.require_tenant_claim:
            raise ContextError("tenant_claim_missing")
        return tenant
    if claim != tenant:
        # Un grant vit dans `permissions`, jamais dans `roles` (noms libres) : même règle que les règles de DocType.
        if s.cross_tenant_grant not in _str_set(principal.get("permissions")):
            raise ContextError("tenant_mismatch")
    return tenant


def ipc_operator(settings: ContextSettings) -> bool:
    """Dans une action : le principal de l'appel porte-t-il le grant transverse (`cross_tenant_grant`) ? C'est ce qu'exige une action
    d'opérateur (`ops.*`), qui nomme le tenant dans sa charge. Sans principal (pas de jeton, un plugin qui appelle hors requête) : non."""
    return settings.cross_tenant_grant in _str_set((get_current_principal() or {}).get("permissions"))


async def resolve_scopes(settings: ContextSettings, ctx: RequestContext) -> RequestContext:
    """À la porte de TOUTE requête d'utilisateur : sans cet appel, les droits par périmètre n'accordent rien."""
    return ctx if settings.scopes is None else await settings.scopes.resolve(ctx)


def http_context(settings: ContextSettings) -> Callable[..., Any]:
    """Dépendance FastAPI à placer sur TOUT le routeur du plugin."""

    async def dep(request: Request) -> RequestContext:
        try:
            ctx = RequestContext.from_http(request, await _request_principal(request), settings)
            ctx.require_identity()
            return await resolve_scopes(settings, ctx)
        except ContextError as e:
            raise HTTPException(status_code=e.status, detail=e.as_detail()) from e

    return dep


async def _request_principal(request: Request) -> Mapping[str, Any]:
    """Le principal de l'appel : une clé d'API (`Bearer xdtk_…`) si le plugin en a posé un résolveur, sinon le jeton d'xauth."""
    resolver = _api_key_resolver
    if resolver is not None:
        scheme, _, token = request.headers.get("authorization", "").partition(" ")
        if scheme.lower() == "bearer" and token.strip().startswith(API_KEY_PREFIX):
            return await resolver(request)
    return await get_current_user(request)
