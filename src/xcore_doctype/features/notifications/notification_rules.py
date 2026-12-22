"""Règles de notification par DocType (phase C4 de `.plan/plan.md`) : « quand une facture est soumise, prévenir le comptable ».

Une règle est un document `Notification Rule` du plugin `system` (embarqué avec xcore-doctype), écrit par l'organisation. Le moteur les évalue
APRÈS le commit de chaque création, modification, soumission, annulation ou suppression : une règle n'annule ni ne retarde jamais une écriture.
L'évaluation part en tâche de fond (`dispatch`), suivie par l'instance (`settled()` pour les tests, `close()` au déchargement), et tout échec
(règle devenue invalide, annuaire absent, xauth arrêté, serveur SMTP en panne) est JOURNALISÉ, jamais levé : la politique de `notifier.py`.

Ce qui part, et vers qui :
- la cloche (`Notifier`, l'action `xauth.notify`) et/ou un e-mail (`Mailer`, l'extension `ext.email` de l'hôte ; absente, pas d'e-mail) ;
- seulement à des MEMBRES ACTIFS de l'organisation (l'annuaire, `directory.py`) : l'auteur du document, les personnes assignées (« À faire » ouverts),
  un champ du document qui contient l'e-mail ou l'identifiant d'un membre, des membres nommés par la règle. La personne qui fait le changement
  n'est prévenue que si la règle le dit (`notify_actor`, coché sur une règle neuve ; une règle d'avant n'a pas la clé et ne la prévient pas) ;
- un objet et un message en TEXTE BRUT, rendus par une substitution fermée (`{{ name }}`, `{{ doc.champ }}`… : aucun code, aucune expression).
  Un modèle ne cite que des champs « lisibles » (ni secret, ni table, ni fichier, ni HTML) et la règle n'est acceptée que si son auteur peut lire
  TOUS les documents du type (`rule_faults`) : on ne diffuse pas ce qu'on ne lit pas soi-même. Sans objet, le message
  se dit tout seul : « Commande CMD-1 créé par ada@… ».

Un type se juge TEL QUE L'ORGANISATION LE VOIT (`target_of`) : ses propres DocTypes et les champs qu'elle a ajoutés comptent, puisque ce sont
ceux que le formulaire de la règle propose. L'essai d'une règle (`rule_trial.py`) passe par les mêmes méthodes que l'évaluation.
"""

from __future__ import annotations

import asyncio
import re
import time
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any, Awaitable, Callable, Iterable, Mapping, Protocol, Sequence
from urllib.parse import quote

from xcore_doctype.security.context import RequestContext
from xcore_doctype.security.directory import Directory, NoDirectory, Person
from xcore_doctype.core.errors import DocumentValidationError, DoctypeError
from xcore_doctype.core.expr import ExprError, compile_expr, evaluate, referenced_fields
from xcore_doctype.features.notifications.channels import NAME_RE as CHANNEL_NAME_RE, ChannelRegistry, Notification
from xcore_doctype.features.notifications.notifier import MAX_RECIPIENTS, NoNotifier, Notifier
from xcore_doctype.security.permissions import scope_for
from xcore_doctype.core.schema import DECIMAL_TYPES, FILE_TYPES, DocTypeDef, FieldDef

if TYPE_CHECKING:
    from xcore_doctype.document import DocumentService
    from xcore_doctype.document.hooks import HookEvent

RULE_DOCTYPE = "Notification Rule"
RULE_HOOK = "doctype.notification_rule"
RULE_NAME_HOOK = "doctype.notification_rule_name"  # `before_save` : une règle sans nom prend celui de ce qu'elle surveille
SETTINGS_DOCTYPE = "System Settings"  # les réglages de l'organisation : sa langue
MAX_RULES = 100  # par type et par tenant : au-delà, les suivantes sont ignorées (et on le journalise)
MAX_TENANT_RULES = 1000  # toutes les règles actives d'une organisation, lues d'un coup (au-delà : ignorées, journalisé)
RULES_TTL = 30.0  # secondes : les règles d'une organisation sont relues au plus une fois par période (et aussitôt après qu'une règle change ici)
MAX_VALUE = 200  # caractères d'une valeur de champ dans un modèle
MAX_SUBJECT = 255  # le titre d'une notification d'xauth
MAX_MESSAGE = 2000
EMAIL_TIMEOUT = 15.0

# Ce que l'utilisateur choisit (en français dans le formulaire) -> l'événement du moteur.
EVENTS = {
    "Création": "create",
    "Modification": "update",
    "Changement de valeur": "value_change",
    "Soumission": "submit",
    "Annulation": "cancel",
    "Suppression": "delete",
}
# La langue des phrases que le moteur compose (`EVENT_WORDS`, l'objet par défaut) : le libellé du type s'y lit dans la même. Un modèle ÉCRIT
# par l'auteur de la règle, lui, cite le type dans la langue de l'organisation.
MESSAGE_LANGUAGE = "fr"
EVENT_WORDS = {"create": "créé", "update": "modifié", "submit": "soumis", "cancel": "annulé", "delete": "supprimé"}
PLUGIN_ONLY = "Canal du plugin seul"
CHANNELS = {"Cloche": (True, False), "E-mail": (False, True), "Cloche et e-mail": (True, True), PLUGIN_ONLY: (False, False)}
# Un modèle ne cite pas ce qui n'a pas de sens en texte brut, ni ce qui ne doit pas sortir : un secret, une table, un fichier, du HTML.
UNQUOTABLE_TYPES = ("Password", "Table", "JSON", "TextEditor", *FILE_TYPES)
# Un champ qui désigne un destinataire contient un texte : une adresse ou un identifiant.
RECIPIENT_FIELD_TYPES = ("Text", "Link", "Select")
SPECIALS = ("doctype", "name", "event", "actor", "link")
# Linéaire : aucun quantificateur qui se chevauche (un `\s*` de part et d'autre d'un groupe qui accepte aussi les blancs revenait en arrière en
# O(n³) sur « {{ » suivi de blancs : une seule règle figeait la boucle d'événements de tout le processus). Le nom se nettoie ensuite (`strip`).
# Droits par champ (traoreera/doctype#74) : une règle diffuse à des DESTINATAIRES dont le moteur ne connaît pas les grants. Un champ
# réservé en lecture n'y entre donc par aucun bout (ni surveillé, ni dans la condition, ni cité dans le message, ni comme destinataire) :
# refusé à l'enregistrement de la règle, et une règle que la définition a rendue fautive depuis est écartée à l'évaluation, comme les autres.
RESERVED_FIELD = "Ce champ est réservé en lecture (droits par champ) : une règle de notification le diffuserait à qui ne le lit pas"
_PLACEHOLDER = re.compile(r"\{\{([^{}]*)\}\}")
_DOC_FIELD = re.compile(r"doc\.([a-z][a-z0-9_]*)")
_CONTROL = re.compile(r"[\x00-\x1f\x7f]+")


# ── E-mail ──────────────────────────────────────────────────────────────────────────────────────


class Mailer(Protocol):
    async def send(self, to: str, subject: str, body: str) -> bool:
        """Envoie un e-mail en texte brut. Ne lève jamais : `False` si rien n'est parti."""


NO_EMAIL_EXTENSION = "Ce serveur n'a pas d'extension d'e-mail"
EMAIL_SWITCHED_OFF = "Les e-mails des règles sont coupés dans la configuration du serveur"
NO_SMTP = "Aucun serveur d'e-mail (SMTP) n'est configuré : les messages ne partent pas"
NO_SMTP_LIBRARY = "La bibliothèque d'envoi d'e-mails n'est pas installée sur ce serveur"


class NoMailer:
    """Pas d'extension `ext.email` (ou `doctype.notifications.email: false`) : aucun e-mail. `reason` : pourquoi, en clair."""

    def __init__(self, reason: str = NO_EMAIL_EXTENSION) -> None:
        self.unavailable: str | None = reason

    async def send(self, to: str, subject: str, body: str) -> bool:
        return False


class ExtensionMailer:
    """L'extension `ext.email` de l'hôte (`extensions/xmailler` : SMTP, ou mode SIMULÉ sans serveur configuré)."""

    def __init__(self, service: Any, *, logger: Any = None, timeout: float = EMAIL_TIMEOUT) -> None:
        self._svc, self._log, self._timeout = service, logger, timeout

    @property
    def unavailable(self) -> str | None:
        """Pourquoi aucun e-mail ne partirait (`None` : il part). Sans serveur SMTP l'extension SIMULE l'envoi et répond « envoyé » : c'est à
        son état qu'on le voit. Rien de cet état ne sort d'ici (ni hôte, ni compte). Une extension qui n'en a pas est crue sur parole."""
        try:
            state = self._svc.status()
        except Exception:  # noqa: BLE001 - une autre extension, sans état lisible
            return None
        if not isinstance(state, Mapping):
            return None
        if not state.get("smtp_host", True):
            return NO_SMTP
        return NO_SMTP_LIBRARY if state.get("smtp_available") is False else None

    async def send(self, to: str, subject: str, body: str) -> bool:
        try:
            sent = await asyncio.wait_for(self._svc.send(to=to, subject=subject, body=body, is_html=False), timeout=self._timeout)
        except Exception as e:  # noqa: BLE001 - y compris TimeoutError : un e-mail ne défait rien
            _warn(self._log, "notification e-mail not sent", error=repr(e))
            return False
        if not sent:
            _warn(self._log, "notification e-mail refused by the mail extension")
        return bool(sent)


# ── Ce que le moteur signale ────────────────────────────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class DocEvent:
    """Un changement COMMITÉ. `data` : le document (secrets masqués) ; pour une suppression, ce qu'il contenait. `old` : avant une modification."""

    tenant_id: str
    doctype: str
    name: str
    kind: str  # create | update | submit | cancel | delete
    data: Mapping[str, Any]
    old: Mapping[str, Any] | None
    owner: str | None
    actor: str | None
    # Les assignés OUVERTS au moment de l'écriture, quand la base ne les aura plus après le commit (une suppression les retire avec le
    # document) ; `None` : on les lit après le commit.
    assignees: tuple[str, ...] | None = None
    # Provenance interne du contexte système : évite aux dispatchers de rejouer une automation sur sa propre mise à jour.
    source: str | None = None


@dataclass(frozen=True, slots=True)
class Delivery:
    """Ce qu'une règle envoie (rendu, destinataires résolus) : ce que les tests regardent."""

    rule: str
    user_ids: tuple[str, ...]
    emails: tuple[str, ...]
    subject: str
    message: str


@dataclass(frozen=True, slots=True)
class Recipients:
    """Qui une règle désigne pour UN document. `ids` : ceux qui reçoivent. `actor_left_out` : la personne qui fait le changement était désignée,
    la règle l'écarte. `strangers` : ce que la règle nomme et qui n'est membre de rien ici. `gone` : des membres désactivés. `empty` : les
    sources qui ne désignent personne. Les quatre derniers n'envoient rien : ils disent pourquoi (l'essai d'une règle)."""

    ids: tuple[str, ...]
    actor_left_out: bool = False
    strangers: tuple[str, ...] = ()
    gone: tuple[str, ...] = ()
    empty: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class Target:
    """Le type d'une règle tel que SON organisation le voit : ses champs ajoutés compris, et les mots qu'elle lit à l'écran."""

    definition: DocTypeDef
    translate: Callable[[str], str]
    sentence_label: str = ""  # le libellé du type pour une phrase du moteur (`MESSAGE_LANGUAGE`) ; vide : `label`

    @property
    def label(self) -> str:
        return self.translate(self.definition.label or self.definition.name)

    def field_label(self, fieldname: str) -> str:
        field = self.definition.field_map.get(fieldname)
        return self.translate(field.label) if field is not None and field.label else fieldname


async def target_of(documents: "DocumentService", ctx: RequestContext, doctype: Any, *, language: str | None = None) -> Target | None:
    """Le type `doctype` vu par l'organisation de `ctx` (DocTypes d'organisation, champs ajoutés, traductions), ou `None` : inconnu."""
    service = await documents.for_context(ctx)
    if not isinstance(doctype, str) or not service._registry.has(doctype):
        return None
    compiled = service._registry.get(doctype)
    if not compiled.definition.istable:
        compiled, _ = await service._tenant_view(ctx, compiled)
    lang = language or ctx.language
    async with service._query(ctx) as q:
        own_words = await service._translation_override(q, replace(ctx, language=lang))
    return Target(compiled.definition, lambda text: str(service.translations.text(lang, text, doctype, own_words)))


# ── Vérification d'une règle (hook `validate` de `Notification Rule`) ───────────────────────────


def rule_problems(
    registry: Any, data: Mapping[str, Any], channels: ChannelRegistry | None = None, *, definition: DocTypeDef | None = None,
    label: Callable[[str], str] = str,
) -> list[dict[str, str]]:
    """Les défauts d'une règle, champ par champ (vide = la règle est bonne). Pure : sert au hook et, à l'évaluation, à écarter une règle
    que la définition de son type a rendue invalide depuis (un champ retiré). `channels` : les canaux des plugins, jugés à
    l'ENREGISTREMENT seulement (à l'évaluation, un canal dont le plugin est déchargé est journalisé, la cloche part quand même).
    `definition` : le type vu par l'organisation (`target_of`) ; sinon celui du registre. `label` : le nom d'un champ à l'écran."""
    target = data.get("document_type")
    if definition is None:
        if not isinstance(target, str) or not registry.has(target):
            return [_fault("document_type", "Type de document inconnu")]
        definition = registry.get(target).definition
    if target == RULE_DOCTYPE or definition.istable or definition.source is not None:
        return [_fault("document_type", "Ce type ne déclenche pas de notification (table enfant, type virtuel ou règle de notification)")]
    fields = {f.fieldname: f for f in definition.fields}
    return [  # toutes les familles, même quand la première est fautive : l'auteur corrige sa règle en une fois
        *_event_faults(data, definition, fields),
        *_condition_faults(data, fields, label),
        *_channel_faults(data, channels),
        *_recipient_faults(data, fields),
        *_text_faults(data, fields),
    ]


def _fault(field: str, message: str) -> dict[str, str]:
    return {"field": field, "msg": message, "type": "invalid_rule"}


def _event_faults(data: Mapping[str, Any], definition: DocTypeDef, fields: Mapping[str, FieldDef]) -> list[dict[str, str]]:
    """QUAND : l'événement, et le champ surveillé quand c'est un changement de valeur."""
    event = EVENTS.get(data.get("event"))  # type: ignore[arg-type]
    if event is None:
        return [_fault("event", "Événement inconnu")]
    if event in ("submit", "cancel") and not definition.submittable:
        return [_fault("event", f"{definition.name} ne se soumet pas : choisissez un autre événement")]
    if event == "value_change":
        watched = data.get("value_field")
        if not isinstance(watched, str) or watched not in fields:
            return [_fault("value_field", "Champ inconnu dans ce type")]
        if fields[watched].fieldtype in ("Password", "Table"):
            return [_fault("value_field", "Ce champ ne se surveille pas")]
        if fields[watched].read_grants is not None:
            return [_fault("value_field", RESERVED_FIELD)]
    return []


def incomparable(used: Iterable[str], fields: Mapping[str, FieldDef], label: Callable[[str], str]) -> str | None:
    """Le refus d'une condition qui lit un champ que le langage ne sait pas comparer, avec le nom que l'auteur voit à l'écran."""
    names = [f"« {label(n)} »" for n in sorted(used) if fields[n].fieldtype in ("Table", "Password", "JSON", *DECIMAL_TYPES)]
    if not names:
        return None
    return f"{', '.join(names)} : un montant, un nombre à décimales, un tableau ou un champ secret ne peut pas servir de condition"


def _condition_faults(data: Mapping[str, Any], fields: Mapping[str, FieldDef], label: Callable[[str], str]) -> list[dict[str, str]]:
    """SI : l'expression se compile, et ne lit que des champs qu'une condition sait comparer et que tout destinataire peut connaître."""
    condition = data.get("condition")
    if not isinstance(condition, str) or not condition.strip():
        return []
    try:
        used = referenced_fields(compile_expr(condition, fields))
    except ExprError as e:
        return [_fault("condition", str(e))]
    if opaque := incomparable(used, fields, label):
        return [_fault("condition", opaque)]
    if any(fields[n].read_grants is not None for n in used):
        return [_fault("condition", RESERVED_FIELD)]
    return []


def _channel_faults(data: Mapping[str, Any], channels: ChannelRegistry | None) -> list[dict[str, str]]:
    """PAR OÙ : le canal d'un plugin, s'il est nommé (il DOIT l'être quand la règle ne passe que par lui)."""
    plugin_channel = data.get("plugin_channel")
    if plugin_channel is None or plugin_channel == "":
        if data.get("channel") == PLUGIN_ONLY:
            return [_fault("plugin_channel", "Nommez le canal du plugin qui doit envoyer la notification")]
    elif not isinstance(plugin_channel, str) or not CHANNEL_NAME_RE.fullmatch(plugin_channel):
        return [_fault("plugin_channel", "Nom de canal invalide (minuscules, chiffres, _)")]
    elif channels is not None and not channels.has(plugin_channel):
        known = ", ".join(channels.names()) or "aucun : aucun plugin chargé n'en déclare"
        return [_fault("plugin_channel", f"Aucun plugin ne fournit le canal « {plugin_channel} » (disponibles : {known})")]
    return []


def _recipient_faults(data: Mapping[str, Any], fields: Mapping[str, FieldDef]) -> list[dict[str, str]]:
    """À QUI : le champ qui désigne un membre peut en désigner un, et la règle prévient au moins quelqu'un."""
    errors: list[dict[str, str]] = []
    recipient = data.get("recipient_field")
    if isinstance(recipient, str) and recipient:
        if recipient not in fields or fields[recipient].fieldtype not in RECIPIENT_FIELD_TYPES:
            errors.append(_fault("recipient_field", "Il faut un champ texte ou lien de ce type (qui contient l'e-mail ou l'identifiant d'un membre)"))
        elif fields[recipient].read_grants is not None:
            errors.append(_fault("recipient_field", RESERVED_FIELD))
    if not (data.get("notify_owner") or data.get("notify_assignees") or recipient or data.get("recipients")):
        errors.append(_fault("recipients", "Personne n'est prévenu : cochez l'auteur ou les personnes assignées, nommez un champ ou des membres"))
    return errors


def _text_faults(data: Mapping[str, Any], fields: Mapping[str, FieldDef]) -> list[dict[str, str]]:
    """QUOI : l'objet et le message, bornés, qui ne citent que ce qui peut partir."""
    errors: list[dict[str, str]] = []
    for key, limit in (("subject", MAX_SUBJECT), ("message", MAX_MESSAGE)):
        text = data.get(key)
        if isinstance(text, str) and len(text) > limit:
            errors.append(_fault(key, f"{limit} caractères au plus"))  # avant toute expression régulière : un modèle se juge sur un texte borné
        elif isinstance(text, str):
            errors += [_fault(key, problem) for problem in template_problems(text, fields)]
            # Ici et pas dans `template_problems`, que l'impression partage : un gabarit, lui, est rendu pour UN lecteur, avec ses droits.
            if any(n in fields and fields[n].read_grants is not None for n in _DOC_FIELD.findall(text)):
                errors.append(_fault(key, RESERVED_FIELD))
    return errors


def template_problems(text: str, fields: Mapping[str, Any]) -> list[str]:
    problems: list[str] = []
    for m in _PLACEHOLDER.finditer(text):
        token = m.group(1).strip()
        if token in SPECIALS:
            continue
        cited = _DOC_FIELD.fullmatch(token)
        if cited is None:
            problems.append(f"{{{{ {token} }}}} : variable inconnue ({', '.join(SPECIALS)} ou doc.<champ>)")
        elif cited.group(1) not in fields:
            problems.append(f"{{{{ {token} }}}} : champ inconnu dans ce type")
        elif fields[cited.group(1)].fieldtype in UNQUOTABLE_TYPES:
            problems.append(f"{{{{ {token} }}}} : un champ {fields[cited.group(1)].fieldtype} ne se cite pas dans un message")
    return problems


def render(text: str, values: Mapping[str, str], data: Mapping[str, Any]) -> str:
    """Substitution FERMÉE : `{{ name }}` & co, `{{ doc.champ }}` ; tout le reste reste tel quel. Aucune évaluation."""

    def one(m: re.Match[str]) -> str:
        token = m.group(1).strip()
        if token in values:
            return values[token]
        cited = _DOC_FIELD.fullmatch(token)
        return _text(data.get(cited.group(1))) if cited else m.group(0)

    return _PLACEHOLDER.sub(one, text)


def _text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "Oui" if value else "Non"
    if isinstance(value, (list, dict)):
        return ""
    return _CONTROL.sub(" ", str(value))[:MAX_VALUE]


async def rule_faults(
    documents: "DocumentService", ctx: RequestContext, data: Mapping[str, Any], channels: ChannelRegistry | None = None,
) -> list[dict[str, str]]:
    """Ce qui empêche `ctx` d'enregistrer cette règle : elle est incohérente, ou il ne lit pas TOUS les documents du type qu'elle diffuse."""
    target = await target_of(documents, ctx, data.get("document_type"))
    seen = {} if target is None else {"definition": target.definition, "label": target.field_label}
    problems = rule_problems(documents._registry, data, channels, **seen)
    if problems or ctx.is_system or target is None:
        return problems
    read = scope_for(target.definition, ctx, "read")
    async with documents._query(ctx) as q:  # une permission utilisateur le borne : il ne lit pas TOUT (`Query.restricted`)
        restricted = await q.restricted(read)
    if read.level != "all" or restricted:
        problems.append(_fault("document_type", "Il faut pouvoir lire TOUS les documents de ce type pour en diffuser le contenu"))
    if CHANNELS.get(data.get("channel"), (True, False))[1]:  # type: ignore[arg-type]
        email = scope_for(target.definition, ctx, "email")
        async with documents._query(ctx) as q:
            email_restricted = await q.restricted(email)
        if email.level != "all" or email_restricted:
            problems.append(_fault("channel", "Il faut le grant email sur tous les documents de ce type pour envoyer des notifications par e-mail"))
    return problems


def refusal(problems: list[dict[str, str]]) -> DocumentValidationError:
    return DocumentValidationError("La règle de notification est incomplète ou incohérente", code="invalid_rule", details=problems)


def make_rule_hook(documents: "DocumentService", channels: ChannelRegistry | None = None) -> Callable[["HookEvent"], Awaitable[None]]:
    """Le hook `validate` de `Notification Rule` : ce que `rule_faults` trouve refuse l'enregistrement."""

    async def check(event: "HookEvent") -> None:
        if problems := await rule_faults(documents, event.ctx, event.data, channels):
            raise refusal(problems)

    return check


def make_rule_name_hook(documents: "DocumentService") -> Callable[["HookEvent"], Awaitable[None]]:
    """Le hook `before_save` de `Notification Rule` : une règle sans nom s'appelle « <libellé du type> — <événement> », dans la langue de qui
    l'écrit. Un nom posé ainsi suit la règle quand son type ou son événement change ; un nom choisi ne bouge jamais."""

    async def made(ctx: RequestContext, data: Mapping[str, Any]) -> str:
        target = await target_of(documents, ctx, data.get("document_type"))
        spoken = documents.translations.text(ctx.language, str(data.get("event") or ""), RULE_DOCTYPE)
        return f"{target.label if target is not None else data.get('document_type')} — {spoken}"

    async def was_made(ctx: RequestContext, given: str, old: Mapping[str, Any]) -> bool:
        spoken = {ctx.language, None, *documents.translations.languages()}  # posé par quelqu'un qui lit peut-être une autre langue
        return any([given == await made(replace(ctx, language=lang), old) for lang in spoken])

    async def name(event: "HookEvent") -> None:
        given = str(event.data.get("rule_name") or "").strip()
        moved = event.old is not None and any(event.old.get(k) != event.data.get(k) for k in ("document_type", "event"))
        if not given or (moved and await was_made(event.ctx, given, event.old or {})):
            event.data["rule_name"] = await made(event.ctx, event.data)

    return name


# ── Évaluation ──────────────────────────────────────────────────────────────────────────────────


def may_write_rules(documents: "DocumentService", ctx: RequestContext) -> bool:
    """Peut-il écrire une règle ? C'est aussi le droit d'écrire à un membre sans citer de document : une règle fait déjà sonner n'importe qui."""
    if not documents._registry.has(RULE_DOCTYPE):
        return False  # le plugin `system` n'est pas chargé : personne ne tient ce droit
    definition = documents._registry.get(RULE_DOCTYPE).definition
    return any(scope_for(definition, ctx, action).granted for action in ("create", "write"))


class NotificationRules:
    """L'évaluateur : posé sur `DocumentService.notifications` par le plugin. Sans le plugin `system` (pas de DocType de règle), il ne fait rien."""

    def __init__(
        self,
        documents: "DocumentService",
        *,
        directory: Directory | None = None,
        notifier: Notifier | None = None,
        mailer: Mailer | None = None,
        desk_url: str | None = None,
        channels: ChannelRegistry | None = None,
        logger: Any = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._docs = documents
        self._directory: Directory = directory or NoDirectory()
        self._notifier: Notifier = notifier or NoNotifier()
        self._mailer: Mailer = mailer or NoMailer()
        self._channels = channels  # les canaux des plugins (channels.py) ; `notifier` est le notificateur NU : la diffusion se fait ici
        self._desk_url = desk_url.rstrip("/") if desk_url else None
        self._log, self._clock = logger, clock
        self._pending: set[asyncio.Task[None]] = set()
        self._closed = False
        # tenant -> (échéance, type -> règles actives) : une organisation sans règle ne coûte qu'une lecture par période, pas une par écriture.
        self._cache: dict[str, tuple[float, dict[str, list[dict[str, Any]]]]] = {}
        self._languages: dict[str, tuple[float, str]] = {}  # tenant -> (échéance, langue), relue au même rythme
        self._generation: dict[str, int] = {}  # +1 à chaque règle changée : une lecture partie avant ne remplace pas le cache vidé après

    def dispatch(self, event: DocEvent) -> None:
        """Appelé après le commit. Ne bloque pas la requête : l'évaluation part en tâche de fond."""
        self.dispatch_many([event])

    def dispatch_many(self, events: Sequence[DocEvent]) -> None:
        """Plusieurs changements d'un même commit (ce que les hooks ont écrit dans la transaction) : UNE tâche de fond, dans l'ordre."""
        if self._closed or not self._docs._registry.has(RULE_DOCTYPE):
            return
        for e in events:
            if e.doctype == RULE_DOCTYPE:
                self._cache.pop(e.tenant_id, None)  # une règle a changé ici : relue à la prochaine écriture
                self._generation[e.tenant_id] = self._generation.get(e.tenant_id, 0) + 1
            elif e.doctype == SETTINGS_DOCTYPE:
                self._languages.pop(e.tenant_id, None)
        wanted = [e for e in events if e.doctype != RULE_DOCTYPE]
        if not wanted:
            return
        task = asyncio.get_running_loop().create_task(self._guarded(wanted))
        self._pending.add(task)
        task.add_done_callback(self._pending.discard)

    async def settled(self) -> None:
        """Attend les évaluations en cours (tests, arrêt propre)."""
        while self._pending:
            await asyncio.gather(*list(self._pending), return_exceptions=True)

    async def close(self) -> None:
        """Au déchargement : plus rien ne part, ce qui était en cours est abandonné."""
        self._closed = True
        for task in list(self._pending):
            task.cancel()
        await asyncio.gather(*list(self._pending), return_exceptions=True)

    async def _guarded(self, events: Sequence[DocEvent]) -> None:
        for event in events:
            try:
                await self.evaluate(event)
            except asyncio.CancelledError:
                raise
            except Exception as e:  # noqa: BLE001 - une notification ne défait rien
                _warn(self._log, "notification rules failed", doctype=event.doctype, name=event.name, error=repr(e))

    async def evaluate(self, event: DocEvent) -> list[Delivery]:
        """Les règles du type qui s'appliquent à cet événement, rendues et envoyées. Rend ce qui est parti (vide si rien)."""
        rules = await self._rules(event)
        if not rules:
            return []
        target = await self.target(event.tenant_id, event.doctype)
        if target is None:
            return []
        members = await self._directory.everyone(event.tenant_id)  # les désactivés aussi : l'un d'eux a pu faire le changement
        assignees: list[str] | None = None
        sent: list[Delivery] = []
        for rule in rules:
            try:  # une règle qui échoue (assignés illisibles, cloche en panne) n'empêche pas les suivantes
                if not self._applies(rule, event, target.definition):
                    continue
                if rule.get("notify_assignees") and assignees is None:
                    assignees = await self._assignees(event)
                delivery = self._prepare(rule, event, members, assignees or [], target)
                if delivery is None:
                    continue
                bell, mail = CHANNELS.get(rule.get("channel"), (True, False))  # type: ignore[arg-type]
                link = None if event.kind == "delete" else _link(event.doctype, event.name)
                if bell and delivery.user_ids:
                    await self._notifier.notify(
                        event.tenant_id, delivery.user_ids, title=delivery.subject, message=delivery.message or None, link=link, kind="RULE",
                    )
                named = rule.get("plugin_channel") or None
                if self._channels is not None and (bell or named):
                    note = Notification(event.tenant_id, delivery.user_ids, delivery.subject, delivery.message or None, link, "RULE",
                                        delivery.emails, event.doctype, event.name, delivery.rule)
                    if named:
                        self._channels.deliver(named, note)
                    if bell:  # ce qui sonne la cloche va aussi aux canaux qui écoutent tout (une seule fois au canal nommé)
                        self._channels.broadcast(note, skip=[named] if named else ())
                if mail:
                    for address in delivery.emails:
                        await self._mailer.send(address, delivery.subject, self._mail_body(delivery, event))
                sent.append(delivery)
            except asyncio.CancelledError:
                raise
            except Exception as e:  # noqa: BLE001 - une notification ne défait rien
                _warn(self._log, "notification rule failed", rule=rule.get("_name"), doctype=event.doctype, name=event.name, error=repr(e))
        return sent

    @property
    def bell_rings(self) -> bool:
        """Une cloche sonne-t-elle ici ? (`doctype.notifications.provider: none` : jamais.)"""
        return not isinstance(getattr(self._notifier, "_inner", self._notifier), NoNotifier)  # `RealtimeNotifier` enveloppe celui de l'hôte

    @property
    def email_unavailable(self) -> str | None:
        """Pourquoi aucun e-mail ne partirait, en clair et sans secret (`None` : il part)."""
        return getattr(self._mailer, "unavailable", None)

    async def target(self, tenant_id: str, doctype: str) -> Target | None:
        """Le type dit dans la langue de l'ORGANISATION : le message part vers plusieurs lecteurs, aucune requête n'en décide."""
        ctx = RequestContext.system(tenant_id, "notification rules")
        language = await self._language(tenant_id)
        target = await target_of(self._docs, ctx, doctype, language=language)
        if target is None or language == MESSAGE_LANGUAGE:
            return target
        spoken = await target_of(self._docs, ctx, doctype, language=MESSAGE_LANGUAGE)
        return replace(target, sentence_label=spoken.label if spoken is not None else "")

    async def _language(self, tenant_id: str) -> str:
        """La langue choisie dans les réglages de l'organisation ; sans plugin `system` ou sans réglage, celle des phrases du moteur."""
        if SETTINGS_DOCTYPE not in self._docs._registry.names():
            return MESSAGE_LANGUAGE
        now = self._clock()
        hit = self._languages.get(tenant_id)
        if hit is None or hit[0] <= now:
            try:
                ctx = RequestContext.system(tenant_id, "notification language")
                chosen = (await self._docs.get(ctx, SETTINGS_DOCTYPE, SETTINGS_DOCTYPE))["data"].get("language")
            except DoctypeError:
                chosen = None
            hit = (now + RULES_TTL, chosen if isinstance(chosen, str) and chosen else MESSAGE_LANGUAGE)
            self._languages[tenant_id] = hit
        return hit[1]

    async def _rules(self, event: DocEvent) -> list[dict[str, Any]]:
        now = self._clock()
        hit = self._cache.get(event.tenant_id)
        if hit is None or hit[0] <= now:
            generation = self._generation.get(event.tenant_id, 0)
            by_type = await self._load(event.tenant_id)
            if by_type is None:
                return []
            hit = (now + RULES_TTL, by_type)
            if self._generation.get(event.tenant_id, 0) == generation:
                self._cache[event.tenant_id] = hit
        rules = hit[1].get(event.doctype, [])
        if len(rules) > MAX_RULES:
            _warn(self._log, "too many notification rules, the oldest ones only are evaluated", doctype=event.doctype, limit=MAX_RULES)
        return rules[:MAX_RULES]

    async def _load(self, tenant_id: str) -> dict[str, list[dict[str, Any]]] | None:
        """Toutes les règles ACTIVES de l'organisation, par type, les plus anciennes d'abord. Une seule lecture en contexte système (D20,
        journalisée) par période, quel que soit le nombre d'écritures. `None` : illisibles (on réessaiera à la prochaine écriture)."""
        ctx = RequestContext.system(tenant_id, "notification rules")
        by_type: dict[str, list[dict[str, Any]]] = {}
        offset = 0
        try:
            while offset < MAX_TENANT_RULES:
                page = await self._docs.list(ctx, RULE_DOCTYPE, filters={"enabled": True}, order_by="creation", descending=False, limit=200, offset=offset)
                items = page.get("items", [])
                for item in items:
                    target = item["data"].get("document_type")
                    if isinstance(target, str):
                        by_type.setdefault(target, []).append(dict(item["data"], _name=item["name"]))
                offset += len(items)
                if not items or offset >= page.get("total", 0):
                    break
            else:
                _warn(self._log, "too many notification rules in one organisation, the oldest ones only are evaluated", limit=MAX_TENANT_RULES)
        except DoctypeError as e:
            _warn(self._log, "notification rules unreadable", code=e.code)
            return None
        return by_type

    def _applies(self, rule: Mapping[str, Any], event: DocEvent, definition: DocTypeDef | None = None) -> bool:
        definition = definition or self._docs._registry.get(event.doctype).definition
        if rule_problems(self._docs._registry, rule, definition=definition):
            # La définition du type a changé depuis (un champ retiré) : la règle n'est plus cohérente, on ne devine pas.
            _warn(self._log, "notification rule skipped: no longer valid", rule=rule.get("_name"), doctype=event.doctype)
            return False
        wanted = EVENTS[rule["event"]]
        if wanted == "value_change":
            field = rule["value_field"]
            if event.kind != "update" or event.old is None or event.old.get(field) == event.data.get(field):
                return False
        elif wanted != event.kind:
            return False
        condition = rule.get("condition")
        if isinstance(condition, str) and condition.strip():
            return evaluate(compile_expr(condition, [f.fieldname for f in definition.fields]), event.data)
        return True

    def _prepare(
        self, rule: Mapping[str, Any], event: DocEvent, members: list[Person] | None, assignees: Sequence[str], target: Target,
    ) -> Delivery | None:
        who = self._recipients(rule, event, members, assignees, target)
        return self._render(rule, event, members, who.ids, target) if who.ids else None

    def _recipients(
        self, rule: Mapping[str, Any], event: DocEvent, members: list[Person] | None, assignees: Sequence[str], target: Target,
    ) -> Recipients:
        active = [p for p in members or [] if p.active]
        by_id = {p.id: p for p in active}
        by_email = {p.email.lower(): p for p in active if p.email}
        left = {key: p.label for p in members or [] if not p.active for key in (p.id, (p.email or p.id).lower())}
        wanted: list[str] = []
        gone: list[str] = []
        strangers: list[str] = []
        empty: list[str] = []
        if rule.get("notify_owner"):
            wanted.extend([event.owner] if event.owner else [])
            if not event.owner or (members is not None and event.owner not in by_id and event.owner not in left):
                empty.append("l'auteur du document n'est pas membre de l'organisation")
        if rule.get("notify_assignees"):
            wanted.extend(assignees)
            if not assignees:
                empty.append("à la création, personne n'est encore assigné" if event.kind == "create" else "personne n'est assigné à ce document")
        field = rule.get("recipient_field")
        if isinstance(field, str) and field:
            value = event.data.get(field)
            if isinstance(value, str) and value:
                found = by_id.get(value) or by_email.get(value.lower())
                if found is not None:
                    wanted.append(found.id)
                elif value in left or value.lower() in left:
                    gone.append(left.get(value) or left[value.lower()])
                elif members is None:
                    wanted.append(value)  # sans annuaire, un identifiant passe tel quel à la cloche (xauth ne prévient que ses membres)
                else:
                    strangers.append(value[:MAX_VALUE])
            else:
                empty.append(f"le champ « {target.field_label(field)} » est vide")
        for row in rule.get("recipients") or []:
            email = row.get("email") if isinstance(row, Mapping) else None
            found = by_email.get(email.lower()) if isinstance(email, str) else None
            if found is not None:
                wanted.append(found.id)
            elif members is None:
                empty.append("l'annuaire des membres ne répond pas")
            elif isinstance(email, str):
                (gone if email.lower() in left else strangers).append(email)
        gone.extend(left[u] for u in wanted if u in left)
        ids = [u for u in dict.fromkeys(wanted) if u and u != "system" and (members is None or u in by_id)]  # l'annuaire répond : ses membres actifs seulement
        left_out = event.actor in ids and rule.get("notify_actor") is not True  # une règle d'avant n'a pas la clé : l'acteur n'est pas prévenu
        if left_out:
            ids.remove(str(event.actor))
        return Recipients(tuple(ids[:MAX_RECIPIENTS]), left_out, *(tuple(dict.fromkeys(said)) for said in (strangers, gone, empty)))

    def _render(self, rule: Mapping[str, Any], event: DocEvent, members: list[Person] | None, ids: Sequence[str], target: Target) -> Delivery:
        """Ce qui part, pour ces destinataires : les adresses que l'annuaire leur connaît, l'objet et le message rendus."""
        by_id = {p.id: p for p in members or []}
        emails = tuple(by_id[u].email for u in ids if u in by_id and by_id[u].email)  # type: ignore[misc]
        values = self._values(event, members, target)
        subject = render(str(rule.get("subject") or ""), values, event.data)
        if not str(rule.get("subject") or "").strip():
            subject = f"{target.sentence_label or target.label} {event.name} {values['event']} par {values['actor']}"
        subject = _CONTROL.sub(" ", subject).strip()[:MAX_SUBJECT]
        message = render(str(rule.get("message") or ""), values, event.data).strip()[:MAX_MESSAGE]
        return Delivery(str(rule.get("_name")), tuple(ids), emails, subject or values["doctype"], message)

    def _values(self, event: DocEvent, members: list[Person] | None, target: Target) -> dict[str, str]:
        actor = next((p.label for p in members or [] if p.id == event.actor), event.actor or "le système")
        link = "" if event.kind == "delete" else (self._desk_url + "/" if self._desk_url else "") + _link(event.doctype, event.name)
        return {"doctype": target.label, "name": event.name, "event": EVENT_WORDS[event.kind], "actor": actor, "link": link}

    def _mail_body(self, delivery: Delivery, event: DocEvent) -> str:
        parts = [delivery.message or delivery.subject]
        if self._desk_url and event.kind != "delete":
            parts.append(f"{self._desk_url}/{_link(event.doctype, event.name)}")
        parts.append("Vous recevez ce message parce qu'une règle de notification de votre organisation vous désigne.")
        return "\n\n".join(parts)

    async def _assignees(self, event: DocEvent) -> list[str]:
        if event.assignees is not None:
            return list(event.assignees)
        ctx = RequestContext.system(event.tenant_id, "notification rules")
        async with self._docs._query(ctx) as q:
            rows = await q.assignments(event.doctype, event.name)
        return [r["assignee"] for r in rows if r.get("status") == "open"]


def _link(doctype: str, name: str) -> str:
    return f"#/app/{quote(doctype, safe='')}/{quote(name, safe='')}"


def _warn(log: Any, message: str, **fields: Any) -> None:
    if log is None:
        return
    try:
        log.warning(message, **fields)  # pas de champ `plugin` ni `msg` : le logger d'xcore les réserve
    except Exception:  # noqa: BLE001
        pass
