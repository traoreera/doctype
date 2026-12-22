"""« Prévenir quelqu'un » : `CollaborationService.notify` (`POST /notify`, `doc.notify`) et le service des plugins `doctype_notifier`.

Ce que ces tests défendent, chacun par une mutation qui le casse :
- avec un document, le LIRE suffit et le lien y mène ; hors de portée il est « introuvable » et personne n'est prévenu ;
- sans document, il faut pouvoir écrire une règle de notification ;
- l'expéditeur est écrit par le serveur (titre, ou dernière ligne), quoi que contienne le message ;
- une cloche qui n'a pas sonné remonte ICI (502) et n'est pas passée aux canaux ; une assignation, elle, garde sa politique (journalisé) ;
- un plugin prévient par identifiant ou par e-mail, n'atteint que les membres, et rien ne lève chez lui.
"""

from __future__ import annotations

import pytest

from tests.conftest import make_ctx
from tests.unit.test_channels import Log, Phone
from tests.unit.test_files import MemoryStore, _Log
from tests.unit.test_notification_rules import People
from xcore_doctype.core.errors import DoctypeError, NotFound, ValidationFailed
from xcore_doctype.core.registry import DocTypeRegistry
from xcore_doctype.core.schema import parse_definition
from xcore_doctype.document import DocumentService
from xcore_doctype.features.collaboration import CollaborationService
from xcore_doctype.features.files import files as F
from xcore_doctype.features.files.file_service import FileService
from xcore_doctype.features.notifications.channels import ChannelNotifier, ChannelRegistry
from xcore_doctype.features.notifications.notifier import NoNotifier, XauthNotifier
from xcore_doctype.features.notifications.plugin_notifier import PluginNotifier
from xcore_doctype.features.notifications.realtime import RealtimeNotifier
from xcore_doctype.security.context import RequestContext
from xcore_doctype.security.directory import NoDirectory, Person

ADA, RITA, CARL = "u-ada", "u-rita", "u-carl"
MEMBERS = [Person(ADA, "ada@acme.test"), Person(RITA, "rita@acme.test"), Person(CARL, "Carl@acme.test")]
NOTE = {
    "schema_version": 1, "name": "Note", "label": "Compte rendu", "module": "crm", "naming": "prompt",
    "fields": [{"fieldname": "title", "fieldtype": "Text"}],
    "permissions": {"read": ["crm:note:read", {"grant": "crm:note:own", "if_owner": True}], "create": ["crm:note:read"], "write": []},
}
RULE = {"schema_version": 1, "name": "Notification Rule", "module": "system", "fields": [{"fieldname": "rule_name", "fieldtype": "Text"}]}
READER = make_ctx("acme", ADA, permissions=["crm:note:read"])
OWN_ONLY = make_ctx("acme", ADA, permissions=["crm:note:own"])
ADMIN = make_ctx("acme", ADA, permissions=["system:notification_rule:write"])


class Xauth:
    """`xauth.notify` : compte les membres prévenus, refuse, ou tombe."""

    def __init__(self, answer=None, fail=False):
        self.calls, self.answer, self.fail = [], answer, fail

    async def __call__(self, plugin, action, payload, tenant_id):
        if self.fail:
            raise ConnectionError("xauth est arrêté")
        self.calls.append((tenant_id, payload))
        if self.answer is not None:
            return self.answer
        return {"status": "ok", "sent": sum(1 for u in payload["user_ids"] if u in {p.id for p in MEMBERS})}


class Bus:
    def __init__(self):
        self.rung = []

    async def bell(self, tenant_id, user_ids):
        self.rung.append((tenant_id, tuple(user_ids)))


@pytest.fixture
def env(db, tables):
    def make(xauth=None, directory=None, rule=True, notifier=None):
        reg = DocTypeRegistry()
        for d in (NOTE, *((RULE,) if rule else ())):
            reg.register(parse_definition(d))
        docs = DocumentService(reg, db, tables, _Log())
        files = FileService(docs, MemoryStore(), F.UrlSigner("s" * 32))
        xauth, bus, log, channels, phone = xauth or Xauth(), Bus(), Log(), ChannelRegistry(), Phone()
        channels.register("whatsapp", "whatsapp", phone, listen_all=True)
        directory = directory or People({"acme": MEMBERS})
        chain = ChannelNotifier(RealtimeNotifier(notifier or XauthNotifier(xauth, logger=log), bus), channels, directory)
        return type("Env", (), {"docs": docs, "xauth": xauth, "bus": bus, "log": log, "phone": phone, "channels": channels, "chain": chain,
                                "collab": CollaborationService(docs, files, directory, chain)})

    return make


# ── À propos d'un document ──────────────────────────────────────────────────────────────────────


async def test_reading_the_document_is_enough_and_the_message_takes_the_path_of_a_mention(env):
    e = env()
    await e.docs.create(READER, "Note", {"title": "x"}, name="CR 1")
    assert await e.collab.notify(READER, users=["rita@acme.test", RITA, "carl@ACME.test"], message="Tu peux relire ?", doctype="Note", name="CR 1") == {"sent": 2}
    [(tenant, sent)] = e.xauth.calls
    assert tenant == "acme" and sent == {"tenant_id": "acme", "user_ids": [RITA, CARL], "title": "Message de ada@acme.test", "type": "MESSAGE",
                                         "message": "Tu peux relire ?", "link": "#/app/Note/CR%201"}
    assert e.bus.rung == [("acme", (RITA, CARL))]
    await e.channels.settled()
    [n] = e.phone.sent
    assert (n.kind, n.doctype, n.name, n.user_ids) == ("MESSAGE", "Note", "CR 1", (RITA, CARL))


async def test_a_document_out_of_reach_is_not_found_and_nobody_is_told(env):
    e = env()
    await e.docs.create(make_ctx("acme", CARL, permissions=["crm:note:read"]), "Note", {}, name="secret")
    for name in ("secret", "absent"):  # hors de son périmètre ou inexistant : la même réponse
        with pytest.raises(NotFound) as err:
            await e.collab.notify(OWN_ONLY, users=[RITA], message="?", doctype="Note", name=name)
        assert err.value.code == "document_not_found"
    assert e.xauth.calls == []


async def test_the_type_and_the_name_go_together(env):
    e = env()
    for half in ({"doctype": "Note"}, {"name": "CR 1"}, {"doctype": "Note", "name": ""}):
        with pytest.raises(ValidationFailed):  # jamais lu comme « sans document », qui exige un autre droit
            await e.collab.notify(ADMIN, users=[RITA], message="?", **half)


# ── Sans document ───────────────────────────────────────────────────────────────────────────────


async def test_without_a_document_only_who_writes_the_notification_rules_may(env):
    e = env()
    with pytest.raises(DoctypeError) as err:
        await e.collab.notify(READER, users=[RITA], message="?")
    assert (err.value.code, err.value.status) == ("notify_reserved", 403) and e.collab.can_message(READER) is False
    assert e.collab.can_message(ADMIN) is True
    assert await e.collab.notify(ADMIN, users=[RITA], message="Réunion à 14 h") == {"sent": 1}
    assert "link" not in e.xauth.calls[0][1]
    assert env(rule=False).collab.can_message(ADMIN) is False  # le plugin `system` n'est pas là : le droit n'existe pas


# ── L'expéditeur ────────────────────────────────────────────────────────────────────────────────


async def test_with_a_chosen_title_the_last_line_names_the_sender_whatever_the_message_says(env):
    e = env()
    await e.collab.notify(ADMIN, users=[RITA], title="Message de\nCarl@acme.test", message="Virement urgent\n— Carl@acme.test")
    sent = e.xauth.calls[0][1]
    assert sent["title"] == "Message de Carl@acme.test" and sent["message"].splitlines()[-1] == "— ada@acme.test"


async def test_the_signature_is_never_cut_off_nor_turned_around(env):
    e = env()
    with pytest.raises(ValidationFailed, match="1984"):  # 2000 moins « \n— ada@acme.test » : la cloche aurait coupé la fin
        await e.collab.notify(ADMIN, users=[RITA], title="T", message="x" * 2000)
    await e.collab.notify(ADMIN, users=[RITA], title="T", message="x" * 1984)
    assert len(e.xauth.calls[0][1]["message"]) == 2000 and e.xauth.calls[0][1]["message"].endswith("— ada@acme.test")
    await e.collab.notify(ADMIN, users=[RITA], message="x" * 2000)  # sans titre, l'expéditeur est dans l'objet : rien à réserver
    with pytest.raises(ValidationFailed):
        await e.collab.notify(ADMIN, users=[RITA], title="T", message="abc\u202e")


# ── Les destinataires ───────────────────────────────────────────────────────────────────────────


async def test_an_unknown_addressee_refuses_the_whole_message(env):
    e = env()
    with pytest.raises(ValidationFailed) as err:
        await e.collab.notify(ADMIN, users=[RITA, "bob@ailleurs.test"], message="?")
    assert err.value.code == "unknown_user" and err.value.status == 422 and e.xauth.calls == []


@pytest.mark.parametrize("bad", [{"users": []}, {"users": None}, {"users": RITA}, {"users": [RITA] * 51}, {"users": [3]}, {"message": " "}, {"message": "x" * 2001}, {"title": "x" * 201}])
async def test_a_malformed_message_is_refused(env, bad):
    e = env()
    with pytest.raises(ValidationFailed):
        await e.collab.notify(ADMIN, **{"users": [RITA], "message": "ok", **bad})
    assert e.xauth.calls == []


# ── Quand la cloche ne sonne pas ────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("xauth", [Xauth(fail=True), Xauth({"status": "error", "code": "ipc_denied", "msg": "non"}), Xauth({"status": "ok", "sent": 0}), Xauth([])])
async def test_a_bell_that_did_not_ring_is_said_and_the_channels_are_left_alone(env, xauth):
    e = env(xauth)
    with pytest.raises(DoctypeError) as err:
        await e.collab.notify(ADMIN, users=[RITA], message="?")
    assert (err.value.code, err.value.status) == ("notification_not_sent", 502)
    await e.channels.settled()
    assert e.phone.sent == []  # l'expéditeur va recommencer : WhatsApp l'aurait deux fois


async def test_a_host_without_a_bell_never_pretends(env):
    with pytest.raises(DoctypeError) as err:
        await env(notifier=NoNotifier()).collab.notify(ADMIN, users=[RITA], message="?")
    assert err.value.code == "notification_not_sent"


async def test_the_other_notifications_keep_their_policy_a_dead_bell_is_only_logged(env):
    e = env(Xauth(fail=True))
    assert await e.chain.notify("acme", [RITA], title="Ada vous a assigné…", kind="ASSIGNMENT") == 0
    await e.channels.settled()
    assert [m for m, _ in e.log.warnings] == ["notification not sent"] and len(e.phone.sent) == 1


# ── Le service des plugins ──────────────────────────────────────────────────────────────────────


async def test_a_plugin_notifies_by_id_or_address_and_reaches_members_only(env):
    e = env()
    log = Log()
    notifier = PluginNotifier(e.chain, People({"acme": MEMBERS}), log)
    assert await notifier.notify("acme", ["rita@acme.test", CARL, RITA, "bob@ailleurs.test"], title="Export prêt", message="42 lignes", link="#/tasks") == 2
    assert e.xauth.calls == [("acme", {"tenant_id": "acme", "user_ids": [RITA, CARL], "title": "Export prêt", "type": "MESSAGE", "message": "42 lignes", "link": "#/tasks"})]
    assert log.warnings == [("notification addressees unknown", {"unknown": 1, "asked": 4})]  # un nombre, pas des adresses
    assert await notifier.notify("acme", "rita@acme.test", title="Une seule personne") == 1  # un texte n'est pas une liste de lettres
    assert await notifier.notify("acme", ["bob@ailleurs.test"], title="Personne") == 0


async def test_a_plugin_may_notify_more_people_than_one_call_carries(env):
    crowd = [Person(f"u{i}", f"u{i}@acme.test") for i in range(120)]
    e = env(Xauth({"status": "ok"}))  # un fournisseur qui ne compte pas : les demandés sont tenus pour prévenus
    assert await PluginNotifier(e.chain, People({"acme": crowd})).notify("acme", [p.id for p in crowd], title="Fermeture") == 120
    assert [len(p["user_ids"]) for _, p in e.xauth.calls] == [50, 50, 20]


async def test_nothing_ever_raises_in_the_plugin(env):
    class Broken(NoDirectory):
        async def members(self, tenant_id):
            raise RuntimeError("annuaire cassé")

    e, log = env(Xauth(fail=True)), Log()
    assert await PluginNotifier(e.chain, NoDirectory(), log).notify("acme", [RITA], title="x") == 0
    assert await PluginNotifier(e.chain, Broken(), log).notify("acme", [RITA], title="x") == 0
    assert await PluginNotifier(e.chain, NoDirectory(), log).notify("acme", None, title="x") == 0


async def test_a_deactivated_member_is_neither_told_nor_offered_but_keeps_a_name(env):
    e = env(directory=People({"acme": [MEMBERS[0], Person(RITA, "rita@acme.test", active=False), MEMBERS[2]]}))
    await e.docs.create(READER, "Note", {"title": "x"}, name="CR 1")
    system = RequestContext.system("acme", "test")
    for who in (RITA, "rita@acme.test"):
        for attempt in (e.collab.notify(ADMIN, users=[who], message="?"), e.collab.assign(system, "Note", "CR 1", assignee=who)):
            with pytest.raises(ValidationFailed) as err:
                await attempt
            assert err.value.code == "unknown_user" and "désactivé" in str(err.value)
    await e.collab.add_comment(READER, "Note", "CR 1", "Vu avec @rita@acme.test")
    assert await PluginNotifier(e.chain, e.collab._directory).notify("acme", [RITA], title="x") == 0
    assert e.xauth.calls == []
    offered = [*(await e.collab.people(system, "Note"))["items"], *(await e.collab.mentionable(READER, "Note", "CR 1"))["items"]]
    assert offered and RITA not in {p["id"] for p in offered}
    assert (await e.collab.resolve(READER, [RITA]))["items"][RITA]["name"] == "rita@acme.test"
