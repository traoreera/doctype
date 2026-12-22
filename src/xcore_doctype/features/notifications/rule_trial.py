"""Régler une règle de notification sans la deviner : ce que son formulaire propose (`choices`), et ce qu'elle ferait sur un vrai document
(`try_rule`).

L'essai passe par les méthodes de l'évaluation elle-même (`NotificationRules._applies`, `_recipients`, `_render`, `_assignees`) sur un
changement SIMULÉ : une copie finirait par promettre ce que la règle ne fait pas. Il n'écrit rien, et n'apprend rien à l'appelant qu'il ne
lise déjà : la règle passe les contrôles de l'enregistrement (`rule_faults`, donc lire TOUS les documents du type), le document est lu avec SES droits.
"""

from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING, Any, Mapping

from xcore_doctype.core.errors import NotFound, PermissionDenied, ValidationFailed
from xcore_doctype.features.notifications.notification_rules import (
    CHANNELS, EVENTS, RULE_DOCTYPE, DocEvent, NotificationRules, Recipients, _link, may_write_rules, refusal, rule_faults,
)
from xcore_doctype.security.context import RequestContext

if TYPE_CHECKING:
    from xcore_doctype.document import DocumentService


async def choices(rules: NotificationRules, ctx: RequestContext) -> dict[str, Any]:
    """Ce que ce serveur sait envoyer, et si l'appelant a le droit de le régler. Une identité suffit : rien ici n'est un secret."""
    ctx.require_identity()
    reason = rules.email_unavailable and rules._docs.translations.error(ctx.language, rules.email_unavailable)
    return {
        "channels": [{"name": c["name"], "label": c["label"]} for c in (rules._channels.describe() if rules._channels is not None else [])],
        "email": {"available": reason is None, "reason": reason},
        "desk_url": rules._desk_url is not None,
        "can_message": may_write_rules(rules._docs, ctx),
    }


async def try_rule(rules: NotificationRules, ctx: RequestContext, data: Any, *, name: Any = None, send: Any = False) -> dict[str, Any]:
    """Ce que cette règle (enregistrée ou non) ferait sur le document `name`, ou sur le plus récent que l'appelant lit. `send` : le lui
    envoyer à LUI SEUL."""
    ctx.require_identity()
    documents = rules._docs
    if not documents._registry.has(RULE_DOCTYPE):
        raise NotFound("doctype_not_found", f"{RULE_DOCTYPE} : DocType inconnu")
    if not may_write_rules(documents, ctx):
        raise PermissionDenied()
    if name is not None and (not isinstance(name, str) or not name):
        raise ValidationFailed("`name` doit être le nom d'un document")
    if not isinstance(send, bool):
        raise ValidationFailed("`send` doit être un booléen")
    rule = await _checked(rules, ctx, data)
    target = await rules.target(ctx.tenant_id, rule["document_type"])
    assert target is not None  # `rule_faults` vient de le trouver
    bell, mail = CHANNELS.get(rule.get("channel"), (True, False))  # type: ignore[arg-type]
    out: dict[str, Any] = {
        "document": None, "matches": None, "reason": None, "recipients": [], "subject": "", "message": "", "link": None,
        "bell": bell and rules.bell_rings,
        "email": {"asked": mail, "available": rules.email_unavailable is None, "reason": rules.email_unavailable and documents.translations.error(ctx.language, rules.email_unavailable)},
        "channel": rule.get("plugin_channel") or None, "sent": False,
    }
    why = [] if rule.get("enabled") else ["La règle est désactivée : rien ne part tant qu'elle n'est pas active."]
    doc = await _document(documents, ctx, rule["document_type"], name)
    if doc is None:
        why.append(f"Aucun document « {target.label} » pour essayer la règle : créez-en un, puis recommencez.")
        return {**out, "reason": " ".join(documents.translations.error(ctx.language, w) for w in why)}

    event = _simulated(rule, doc, ctx)
    out["document"] = {"doctype": doc["doctype"], "name": doc["name"]}
    out["matches"] = rules._applies(rule, event, target.definition)
    if not out["matches"]:
        why.append(f"La condition n'est pas remplie par {doc['name']}.")
    members = await rules._directory.everyone(ctx.tenant_id)
    creation = event.kind == "create"
    # À la création, personne n'est encore assigné et c'est l'auteur qui fait le changement : l'essai sur un document déjà là l'oublierait.
    assignees = await rules._assignees(event) if rule.get("notify_assignees") and not creation else []
    # Le changement fait par quelqu'un d'AUTRE que l'appelant.
    who = rules._recipients(rule, replace(event, actor=event.owner if creation else None), members, assignees, target)
    mine = rules._recipients(rule, event, members, assignees, target)  # et le même, fait par l'appelant
    known = {p.id: p.as_dict() for p in members or []}
    out["recipients"] = [known.get(u, {"id": u, "name": u, "email": None}) for u in who.ids]
    why += _nobody(who)
    if creation and rule.get("notify_assignees") and who.ids:
        why.append("À la création, personne n'est encore assigné.")
    if who.actor_left_out:
        why.append("À la création, l'auteur est la personne qui fait le changement : cochez « Prévenir aussi la personne qui fait le changement ».")
    elif mine.actor_left_out:
        why.append("Vous ne serez pas prévenu de vos propres changements : la règle écarte la personne qui fait le changement.")

    delivery = rules._render(rule, event, members, who.ids, target)
    out.update(subject=delivery.subject, message=delivery.message, link=None if event.kind == "delete" else _link(event.doctype, event.name))
    if not out["channel"]:
        if bell and not rules.bell_rings and not mail:
            why.append("La cloche est coupée dans la configuration du serveur.")
        if mail and not bell and rules.email_unavailable:
            why.append(f"{rules.email_unavailable}.")
        elif mail and not bell and who.ids and not delivery.emails:
            why.append("Aucun destinataire n'a d'adresse e-mail.")
    if send:
        out["sent"] = await _send_to_me(rules, ctx, rules._render(rule, event, members, [str(ctx.user_id)], target), event, mail=mail)
        if not out["sent"]:
            why.append("L'essai n'a pas pu vous être envoyé.")
    out["reason"] = " ".join(documents.translations.error(ctx.language, w) for w in why) or None
    return out


async def _checked(rules: NotificationRules, ctx: RequestContext, data: Any) -> dict[str, Any]:
    """La règle telle que l'enregistrement la garderait : mêmes types, mêmes défauts, mêmes refus (`invalid_rule`)."""
    documents = rules._docs
    if not isinstance(data, Mapping):
        raise ValidationFailed("`data` doit être un objet")
    service = await documents.for_context(ctx)
    compiled, form = await service._tenant_view(ctx, service._registry.get(RULE_DOCTYPE))
    clean = compiled.validate_data(service._with_today(compiled, service._with_defaults(compiled, dict(data), form)), rules=form)
    if problems := await rule_faults(documents, ctx, clean, rules._channels):
        raise refusal(problems)
    return {**clean, "_name": "essai"}


async def _document(documents: "DocumentService", ctx: RequestContext, doctype: str, name: str | None) -> dict[str, Any] | None:
    if name is not None:
        return await documents.get(ctx, doctype, name)
    items = (await documents.list(ctx, doctype, limit=1))["items"]
    return items[0] if items else None


def _simulated(rule: Mapping[str, Any], doc: Mapping[str, Any], ctx: RequestContext) -> DocEvent:
    """Le changement qu'attend la règle, sur ce document et fait par l'appelant. Un « changement de valeur » compare à une autre valeur."""
    data, wanted = dict(doc["data"]), EVENTS[rule["event"]]
    old: dict[str, Any] | None = None
    if wanted == "value_change":
        watched = rule["value_field"]
        old = {**data, watched: "" if data.get(watched) is None else None}
    kind = "update" if wanted == "value_change" else wanted
    return DocEvent(ctx.tenant_id, doc["doctype"], doc["name"], kind, data, old, doc["owner"], ctx.user_id)


def _nobody(who: Recipients) -> list[str]:
    """Pourquoi la règle ne prévient personne, ou quelqu'un de moins qu'elle ne le dit."""
    lost = [f"{s} n'est pas membre de l'organisation" for s in who.strangers]
    lost += [f"{g} est désactivé dans l'organisation" for g in who.gone]
    if who.ids:
        return [f"{'; '.join(lost)}."] if lost else []
    if who.actor_left_out:
        lost.append("la règle écarte l'auteur du document")
    return [f"Personne ne serait prévenu : {' ; '.join([*who.empty, *lost]) or 'la règle ne désigne personne'}."]


async def _send_to_me(rules: NotificationRules, ctx: RequestContext, delivery: Any, event: DocEvent, *, mail: bool) -> bool:
    """Le rendu, à l'appelant seul, comme il arriverait. Vrai si quelque chose est parti (un notificateur qui ne dit rien est cru)."""
    link = None if event.kind == "delete" else _link(event.doctype, event.name)
    sent = False
    if rules.bell_rings:
        rung = await rules._notifier.notify(ctx.tenant_id, delivery.user_ids, title=delivery.subject, message=delivery.message or None, link=link, kind="RULE")
        sent = rung is None or bool(rung)
    if mail and rules.email_unavailable is None:
        for address in delivery.emails:
            sent = bool(await rules._mailer.send(address, delivery.subject, rules._mail_body(delivery, event))) or sent
    return sent
