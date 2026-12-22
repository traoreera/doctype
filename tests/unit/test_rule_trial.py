"""L'essai d'une règle de notification et ce que son formulaire propose (features/notifications/rule_trial.py).

L'essai ne vaut que s'il dit VRAI : chaque cas compare ce qu'il annonce à ce que l'évaluation réelle envoie, ou à un refus de l'enregistrement.
"""

from __future__ import annotations

import pytest

from tests.conftest import make_ctx
from tests.unit.test_notification_rules import ADA, ADMIN, AGENT, EMAIL_ADMIN, LEO, RITA, RULES, TICKET, Bell, Env, Log
from xcore_doctype.security.context import RequestContext
from xcore_doctype.security.directory import Person
from xcore_doctype.core.errors import NotFound, PermissionDenied, ValidationFailed
from xcore_doctype.core.registry import DocTypeRegistry
from xcore_doctype.document import DocumentService
from xcore_doctype.features.notifications.channels import ChannelRegistry
from xcore_doctype.features.notifications.notification_rules import EMAIL_SWITCHED_OFF, NO_SMTP, RULE_DOCTYPE, ExtensionMailer, NoMailer, NotificationRules
from xcore_doctype.features.notifications.notifier import NoNotifier
from xcore_doctype.features.notifications.rule_trial import choices, try_rule


@pytest.fixture
def env(db, tables):
    return lambda **kw: Env(db, tables, **kw)


RULE = {"document_type": "Ticket", "event": "Création", "recipients": [{"email": "rita@acme.test"}]}


class Smtp:
    """L'extension d'e-mail : `state` est ce que rend son `status()`."""

    def __init__(self, **state):
        self.state, self.sent = state, []

    def status(self):
        return self.state

    async def send(self, **kw):
        self.sent.append(kw)
        return True


@pytest.mark.parametrize("rule", [
    RULE,
    {**RULE, "notify_owner": True, "notify_actor": True},
    {**RULE, "notify_owner": True, "notify_actor": False},
    {**RULE, "condition": "priority == 'Haute'"},
    {**RULE, "condition": "priority == 'Basse'", "subject": "{{ doc.title }} : {{ event }} par {{ actor }}", "message": "voir {{ link }}"},
    {**RULE, "recipients": [], "recipient_field": "approver"},
    {**RULE, "event": "Modification"},
    {**RULE, "event": "Changement de valeur", "value_field": "status", "subject": "{{ doc.status }}"},
])
async def test_the_trial_announces_exactly_what_the_rule_then_sends(env, rule):
    """Le même changement, fait pour de vrai par l'appelant : ce qui part est ce que l'essai a dit (destinataires, objet, message, lien)."""
    e = env()
    doc = await e.svc.create(ADMIN, "Ticket", {"title": "Imprimante", "approver": "rita@acme.test"})
    said = await try_rule(e.rules, ADMIN, rule)
    assert e.bell.sent == [] and (await e.svc.list(ADMIN, RULE_DOCTYPE))["total"] == 0  # il n'écrit et n'envoie rien
    assert said["document"] == {"doctype": "Ticket", "name": doc["name"]}

    await e.svc.create(ADMIN, RULE_DOCTYPE, rule)
    if rule["event"] == "Création":
        doc = await e.svc.create(ADMIN, "Ticket", {"title": "Imprimante", "approver": "rita@acme.test"})
        said = await try_rule(e.rules, ADMIN, rule, name=doc["name"])
    else:
        doc = await e.svc.update(ADMIN, "Ticket", doc["name"], {**doc["data"], "status": "Fermé"}, doc["version"])
        said = await try_rule(e.rules, ADMIN, rule, name=doc["name"])
    await e.rules.settled()
    mine = {ADA} if rule.get("notify_actor") is False else set()  # `recipients` : pour un changement fait par quelqu'un d'AUTRE
    if not said["matches"]:
        assert e.bell.sent == []
        return
    [sent] = e.bell.sent
    assert set(sent["users"]) == {r["id"] for r in said["recipients"]} - mine
    assert (sent["title"], sent["message"] or "", sent["link"]) == (said["subject"], said["message"], said["link"])


async def test_the_reason_says_why_nothing_would_go(env):
    e = env()
    empty = await try_rule(e.rules, ADMIN, RULE)
    assert (empty["document"], empty["matches"], empty["recipients"], empty["sent"]) == (None, None, [], False) and "Aucun document" in empty["reason"]
    await e.svc.create(ADMIN, "Ticket", {"title": "x"})
    why = lambda **kw: try_rule(e.rules, ADMIN, {**RULE, **kw})  # noqa: E731
    assert (await why())["reason"] is None
    assert "désactivée" in (await why(enabled=False))["reason"]
    missed = await why(condition="priority == 'Haute'")
    assert missed["matches"] is False and "condition n'est pas remplie" in missed["reason"]
    nobody = await why(recipients=[], recipient_field="approver")
    assert nobody["recipients"] == [] and "« approver » est vide" in nobody["reason"]
    assert "personne n'est assigné" in (await why(event="Modification", recipients=[], notify_assignees=True))["reason"]
    assert "ailleurs@x.test n'est pas membre" in (await why(recipients=[{"email": "ailleurs@x.test"}]))["reason"]
    left = await why(event="Modification", notify_owner=True, notify_actor=False)
    assert ADA in {r["id"] for r in left["recipients"]} and "vos propres changements" in left["reason"]


async def test_the_recipients_carry_a_name_and_an_address(env):
    e = env()
    await e.ticket()
    out = await try_rule(e.rules, ADMIN, {**RULE, "notify_owner": True})
    assert out["recipients"] == [{"id": LEO, "name": "leo@acme.test", "email": "leo@acme.test"}, {"id": RITA, "name": "rita@acme.test", "email": "rita@acme.test"}]
    assert out["bell"] is True and out["email"] == {"asked": False, "available": True, "reason": None} and out["channel"] is None


async def test_send_reaches_the_caller_and_nobody_else(env):
    e = env()
    await e.ticket()
    out = await try_rule(e.rules, EMAIL_ADMIN, {**RULE, "channel": "Cloche et e-mail", "subject": "{{ doc.title }}"}, send=True)
    assert out["sent"] is True and [s["users"] for s in e.bell.sent] == [[ADA]] and e.bell.sent[0]["title"] == "Imprimante"
    assert [to for to, *_ in e.mail.sent] == ["ada@acme.test"]


async def test_sent_is_false_when_nothing_could_go(env):
    e = env(bell=NoNotifier())
    await e.ticket()
    out = await try_rule(e.rules, ADMIN, RULE, send=True)
    assert out["bell"] is False and out["sent"] is False and "n'a pas pu vous être envoyé" in out["reason"]


async def test_sent_believes_a_bell_that_says_it_reached_nobody(env):
    """Le notificateur ne lève jamais : `0`, c'est xauth arrêté ou un compte qui n'est plus membre."""

    class Deaf(Bell):
        async def notify(self, tenant_id, user_ids, **kw):
            return 0

    e = env(bell=Deaf())
    await e.ticket()
    assert (await try_rule(e.rules, ADMIN, RULE, send=True))["sent"] is False


async def test_the_trial_refuses_what_saving_refuses_with_the_same_details(env):
    e = env()
    bad = {**RULE, "event": "Changement de valeur", "subject": "{{ doc.nope }}", "plugin_channel": "Whats App"}
    with pytest.raises(ValidationFailed) as tried:
        await try_rule(e.rules, ADMIN, bad)
    with pytest.raises(ValidationFailed) as saved:
        await e.svc.create(ADMIN, RULE_DOCTYPE, bad)
    assert (tried.value.code, tried.value.details) == (saved.value.code, saved.value.details)
    for broken in ({**RULE, "document_type": "Nope"}, {**RULE, "document_type": "Memo"}):  # inconnu, puis lu seulement pour SES documents
        with pytest.raises(ValidationFailed) as err:
            await try_rule(e.rules, make_ctx("acme", ADA, permissions=TICKET + RULES + ["helpdesk:memo:own"]), broken)
        assert err.value.code == "invalid_rule" and err.value.details[0]["field"] == "document_type"
    with pytest.raises(ValidationFailed):
        await try_rule(e.rules, ADMIN, {**RULE, "invente": 1})  # une clé inconnue, comme à l'enregistrement
    for wrong in ({"data": None}, {"data": RULE, "name": 3}, {"data": RULE, "send": "oui"}):
        with pytest.raises(ValidationFailed):
            await try_rule(e.rules, ADMIN, wrong["data"], name=wrong.get("name"), send=wrong.get("send", False))


async def test_the_trial_reads_nothing_the_caller_could_not(env):
    e = env()
    doc = await e.ticket()
    with pytest.raises(PermissionDenied):  # lire les tickets ne donne pas le droit d'essayer une règle
        await try_rule(e.rules, AGENT, RULE)
    with pytest.raises(PermissionDenied):  # lire les règles non plus
        await try_rule(e.rules, make_ctx("acme", LEO, permissions=TICKET + ["system:notification_rule:read"]), RULE)
    with pytest.raises(ValidationFailed) as err:  # écrire des règles ne donne pas le droit de lire les tickets
        await try_rule(e.rules, make_ctx("acme", LEO, permissions=RULES), RULE, name=doc["name"])
    assert err.value.code == "invalid_rule"
    with pytest.raises(NotFound):  # le document d'une autre organisation n'existe pas
        await try_rule(e.rules, make_ctx("globex", "u-gus", permissions=TICKET + RULES), RULE, name=doc["name"])


async def test_the_choices_name_the_channels_and_say_whether_mail_really_leaves(env):
    channels = ChannelRegistry()

    async def send(note): ...

    channels.register("whatsapp", "whatsapp", send, label="WhatsApp")
    e = env(channels=channels)
    assert await choices(e.rules, ADMIN) == {
        "channels": [{"name": "whatsapp", "label": "WhatsApp"}], "email": {"available": True, "reason": None}, "desk_url": True, "can_message": True,
    }
    assert (await choices(e.rules, AGENT))["can_message"] is False
    assert (await choices(env(desk_url=None).rules, ADMIN))["desk_url"] is False


@pytest.mark.parametrize("mailer, available, reason", [
    (NoMailer(), False, None),
    (NoMailer(EMAIL_SWITCHED_OFF), False, EMAIL_SWITCHED_OFF),
    (ExtensionMailer(Smtp(smtp_host="", smtp_available=True)), False, NO_SMTP),  # l'extension SIMULE l'envoi et dit « envoyé »
    (ExtensionMailer(Smtp(smtp_host="smtp.secret.test", smtp_available=False, degraded_reason="smtp.secret.test:587")), False, None),
    (ExtensionMailer(Smtp(smtp_host="smtp.secret.test", smtp_available=True)), True, None),
])
async def test_an_email_that_would_not_leave_is_said_without_leaking_the_server(db, tables, mailer, available, reason):
    e = Env(db, tables)
    e.rules._mailer = mailer
    said = (await choices(e.rules, ADMIN))["email"]
    assert said["available"] is available and "secret" not in str(said) and (said["reason"] is None) is available
    if reason:
        assert said["reason"] == reason
    await e.ticket()
    out = await try_rule(e.rules, EMAIL_ADMIN, {**RULE, "channel": "E-mail"})
    assert out["email"] == {"asked": True, **said} and (out["reason"] is None) is available


async def test_without_the_system_plugin_there_is_nothing_to_try(db, tables):
    rules = NotificationRules(DocumentService(DocTypeRegistry(), db, tables, Log()), notifier=Bell())
    assert (await choices(rules, ADMIN))["can_message"] is False
    with pytest.raises(NotFound):
        await try_rule(rules, ADMIN, RULE)




async def test_the_trial_says_a_named_member_is_deactivated(env):
    e = env(members={"acme": [Person(ADA, "ada@acme.test"), Person(RITA, "rita@acme.test", active=False), Person(LEO, "leo@acme.test")]})
    await e.ticket(approver="rita@acme.test")
    for rule in (RULE, {**RULE, "recipients": [], "recipient_field": "approver"}):
        out = await try_rule(e.rules, ADMIN, rule)
        assert out["recipients"] == [] and "rita@acme.test est désactivé" in out["reason"], out
    out = await try_rule(e.rules, ADMIN, {**RULE, "recipients": [{"email": "rita@acme.test"}, {"email": "leo@acme.test"}]})
    assert [r["id"] for r in out["recipients"]] == [LEO] and "rita@acme.test est désactivé" in out["reason"]


@pytest.mark.parametrize("rule, said_why", [
    ({"notify_owner": True, "notify_actor": False}, "l'auteur est la personne qui fait le changement"),
    ({"notify_assignees": True}, "personne n'est encore assigné"),
])
async def test_a_creation_rule_that_can_reach_nobody_is_denounced_by_the_trial(env, rule, said_why):
    """À la création l'auteur fait le changement et personne n'est assigné : essayée sur un document DÉJÀ là, la règle semblait bonne."""
    e = env()
    rule = {**RULE, "recipients": [], **rule}
    doc = await e.ticket()  # créé par Léo, puis confié à Rita
    system = RequestContext.system("acme", "test")
    async with e.svc._query(system) as q:
        await q.add_assignment("Ticket", doc["name"], assignee=RITA, description=None, due_date=None)
    out = await try_rule(e.rules, ADMIN, rule, name=doc["name"])
    assert out["recipients"] == [] and said_why in out["reason"] and "ne désigne personne" not in out["reason"], out
    await e.svc.create(ADMIN, RULE_DOCTYPE, rule)
    for ctx in (AGENT, ADMIN):
        await e.ticket(ctx=ctx)
    assert e.bell.sent == []  # l'essai disait vrai
    # Avec un membre nommé en plus, l'essai annonce celui-là seul et dit encore ce qui manque.
    out = await try_rule(e.rules, ADMIN, {**rule, "recipients": RULE["recipients"]}, name=doc["name"])
    assert [r["id"] for r in out["recipients"]] == [RITA] and said_why in out["reason"]
