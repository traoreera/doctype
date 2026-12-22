"""Collaboration (palier 70 %, phase D) : ce que les gens ajoutent AUTOUR d'un document sans le modifier.

- des **commentaires** (un fil de discussion par document) ;
- des **assignations** (« À faire » : ce document est confié à quelqu'un, avec une échéance, jusqu'à ce qu'il soit fait) ;
- des **pièces jointes** (des fichiers rattachés au document, pas à un de ses champs) ;
- des **étiquettes** (des mots pour classer : « Urgent », « Salon 2026 » ; le filtre `_tag` de la liste les cherche, voir `tags.py`).

Une règle domine : **tout se juge sur le document**. On ne lit les commentaires, assignations et pièces jointes d'un document que si on peut LE
lire (le périmètre `if_owner` s'applique, un document hors périmètre est « introuvable »). Commenter ne demande que de le lire (un relecteur
doit pouvoir répondre) ; assigner et joindre demandent de pouvoir l'ÉCRIRE ; un document soumis ou annulé reste commentable (ce n'est pas le
modifier). Un commentaire ne se modifie que par son auteur. Poser ou retirer une étiquette demande aussi d'ÉCRIRE le document (elle change ce
que d'autres trouvent en filtrant), un document soumis compris. Tout disparaît avec le document et le suit quand il est renommé.

L'assigné est une identité (celle que l'authentification donne : `sub`). Avec xauth, c'est un membre de l'organisation (annuaire : `directory.py`),
proposé par son e-mail et vérifié à l'assignation ; sans annuaire, une identité déjà vue dans l'organisation, ou n'importe laquelle.
"""

from __future__ import annotations

import re
from datetime import date
from typing import Any
from urllib.parse import quote

from xcore_doctype.features.error_texts import localize_detail
from xcore_doctype.features import aggregation
from xcore_doctype.security.context import RequestContext
from xcore_doctype.security.directory import Directory, NoDirectory, Person, member_id
from xcore_doctype.document import DocumentService
from xcore_doctype.core.errors import DoctypeError, NotFound, PermissionDenied, ValidationFailed
from xcore_doctype.features.files.file_service import FileService
from xcore_doctype.features.files.files import ATTACHMENT_FIELD
from xcore_doctype.features.notifications.notification_rules import may_write_rules
from xcore_doctype.features.notifications.notifier import MESSAGE, NoNotifier, Notifier
from xcore_doctype.security.permissions import Scope, scope_for, stored_kind
from xcore_doctype.store.query import StoredDoc
from xcore_doctype.features.tags import MAX_TAG, MAX_TAGS_PER_DOC, normalize_tag, supports_tags

MAX_COMMENT = 4000
MAX_COMMENTS_PER_DOC = 1000
MAX_ASSIGNMENTS_PER_DOC = 50
MAX_ATTACHMENTS_PER_DOC = 100
MAX_MINE = 200
MAX_PEOPLE = 20
STATUSES = ("open", "done", "cancelled")
_ID = re.compile(r"^[0-9a-f]{32}$")
_BIDI = re.compile("[\u202a-\u202e\u2066-\u2069]")  # l'ordre d'affichage forcé : il retournerait la signature d'un message
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")  # tout sauf la tabulation et les sauts de ligne


def _text(value: Any, what: str, *, limit: int, required: bool = True) -> str | None:
    if value is None or (isinstance(value, str) and not value.strip()):
        if required:
            raise ValidationFailed(f"{what} est obligatoire")
        return None
    if not isinstance(value, str):
        raise ValidationFailed(f"{what} doit être un texte")
    value = value.strip()
    if len(value) > limit:
        raise ValidationFailed(f"{what} : {limit} caractères au plus")
    if _CONTROL.search(value):
        raise ValidationFailed(f"{what} contient un caractère de contrôle")
    return value


def _due(value: Any) -> str | None:
    if value is None or value == "":
        return None
    if not isinstance(value, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        raise ValidationFailed("due_date doit être une date AAAA-MM-JJ")
    try:
        date.fromisoformat(value)
    except ValueError as e:
        raise ValidationFailed("due_date n'est pas une date valide") from e
    return value


def _tag_list(value: Any, what: str) -> list[str]:
    """Les étiquettes d'une demande : une liste (au plus `MAX_TAGS_PER_DOC`) de noms valides (`tags.normalize_tag`), sans doublon de casse."""
    if value is None:
        return []
    if not isinstance(value, list) or len(value) > MAX_TAGS_PER_DOC:
        raise ValidationFailed(f"{what} : une liste d'au plus {MAX_TAGS_PER_DOC} étiquettes", code="invalid_tag")
    try:
        tags = [normalize_tag(v) for v in value]
    except ValueError as e:
        raise ValidationFailed(f"{what} : {e}", code="invalid_tag") from None
    seen: dict[str, str] = {}
    for tag in tags:
        seen.setdefault(tag.casefold(), tag)
    return list(seen.values())


def _check_id(value: Any, what: str) -> str:
    if not isinstance(value, str) or not _ID.match(value):
        raise NotFound("not_found", f"{what} introuvable")
    return value


MAX_RESOLVE = 100
MAX_MENTIONS = 10
MAX_MENTION_SUGGESTIONS = 8
MAX_BULK_ASSIGN = 100
MAX_BULK_TAG = 100
MAX_SHARES_PER_DOC = 100
MAX_SHARED_WITH_ME = 200
MAX_TAG_NAMES = 200  # documents d'une page de liste
MAX_TAG_SUGGESTIONS = 100
MAX_ADDRESSEES = 50
MAX_MESSAGE = 2000
MAX_MESSAGE_TITLE = 200
# Une mention s'écrit @adresse@exemple.fr : seul un membre de l'organisation, désigné par son e-mail, est prévenu.
_MENTION = re.compile(r"(?<![\w.+-])@([A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,})")


class CollaborationService:
    def __init__(self, documents: DocumentService, files: FileService, directory: Directory | None = None, notifier: Notifier | None = None) -> None:
        self._docs, self._files = documents, files
        self._directory: Directory = directory or NoDirectory()
        self._notifier: Notifier = notifier or NoNotifier()

    # ── Le document d'abord ───────────────────────────────────
    async def _document(self, ctx: RequestContext, q: Any, doctype: str, name: str) -> tuple[Any, StoredDoc]:
        """Le type et le document, APRÈS avoir vérifié que le document existe dans le périmètre de lecture de l'appelant."""
        compiled = self._docs._doctype(doctype)
        if compiled.definition.single:
            raise ValidationFailed(f"{doctype} est un document unique : il n'a ni commentaires, ni assignations, ni pièces jointes", code="single_document")
        read = self._docs._scope(ctx, compiled, "read", single=True)  # un document partagé avec lui s'ouvre sans rôle sur le type
        doc = await self._docs.read_document(ctx, q, doctype, name, read) if isinstance(name, str) else None
        if doc is None:
            raise NotFound("document_not_found", f"{doctype} {name!r} introuvable")
        return compiled, doc

    async def _can_write(self, ctx: RequestContext, q: Any, compiled: Any, doc: StoredDoc) -> bool:
        """Peut-il écrire CE document ? Le périmètre d'écriture jugé sur le document (`if_owner`, restrictions et partage compris) par le même SQL
        que `DocumentService.update` : avoir le droit d'écrire le type ne suffit pas pour joindre, retirer, assigner ou modérer sur le document
        d'un autre. Un DocType virtuel (sans restriction ni partage) se juge en Python."""
        scope = scope_for(compiled.definition, ctx, "write")
        if not (scope.granted or scope.share):
            return False
        if compiled.definition.source is not None:
            return scope.allows(doc.owner, doc.data)
        return await q.get(compiled.definition.name, doc.name, scope=scope) is not None

    # ── Tout ce qui entoure un document ───────────────────────
    async def get(self, ctx: RequestContext, doctype: str, name: str) -> dict[str, Any]:
        """Commentaires, assignations et pièces jointes du document, du plus ancien au plus récent. Il faut pouvoir LIRE le document."""
        self._docs._enter(ctx, "collab.get", doctype, name)
        async with self._docs._query(ctx) as q:
            compiled, doc = await self._document(ctx, q, doctype, name)
            comments = await q.comments(doctype, name, limit=MAX_COMMENTS_PER_DOC)
            assignments = await q.assignments(doctype, name)
            attached = await q.attachments(doctype, name)
            meta = await q.get_files({a["file_id"] for a in attached})
            writable = await self._can_write(ctx, q, compiled, doc)
        files = [
            {"id": a["id"], "file_id": a["file_id"], "owner": a["owner"], "creation": a["creation"], **{k: meta[a["file_id"]][k] for k in ("filename", "content_type", "size")}}
            for a in attached if a["file_id"] in meta
        ]
        return {"comments": comments, "assignments": assignments, "attachments": files, "can_assign": writable, "can_attach": writable, "me": ctx.owner_id}

    # ── Commentaires ──────────────────────────────────────────
    async def add_comment(self, ctx: RequestContext, doctype: str, name: str, content: Any) -> dict[str, Any]:
        self._docs._enter(ctx, "collab.comment.add", doctype, name)
        text = _text(content, "content", limit=MAX_COMMENT)
        async with self._docs._query(ctx) as q:
            await self._document(ctx, q, doctype, name)
            if await q.count_comments(doctype, name) >= MAX_COMMENTS_PER_DOC:
                raise ValidationFailed(f"{MAX_COMMENTS_PER_DOC} commentaires au plus par document", code="too_many_comments")
            comment = await q.add_comment(doctype, name, text or "")
        await self._mentioned(ctx, doctype, name, text or "")
        return comment

    async def edit_comment(self, ctx: RequestContext, comment_id: Any, content: Any) -> dict[str, Any]:
        """Seul l'auteur modifie son commentaire."""
        self._docs._enter(ctx, "collab.comment.edit")
        cid, text = _check_id(comment_id, "commentaire"), _text(content, "content", limit=MAX_COMMENT)
        async with self._docs._query(ctx) as q:
            found = await q.get_comment(cid)
            if found is None:
                raise NotFound("comment_not_found", "commentaire introuvable")
            await self._document(ctx, q, found["doctype"], found["docname"])  # un commentaire d'un document qu'on ne lit pas n'existe pas
            if found["owner"] != ctx.owner_id:
                raise PermissionDenied()
            await q.update_comment(cid, text or "")
            return {**found, "content": text, "edited": True}

    async def delete_comment(self, ctx: RequestContext, comment_id: Any) -> None:
        """L'auteur retire son commentaire ; qui peut ÉCRIRE le document aussi (modérer)."""
        self._docs._enter(ctx, "collab.comment.delete")
        cid = _check_id(comment_id, "commentaire")
        async with self._docs._query(ctx) as q:
            found = await q.get_comment(cid)
            if found is None:
                raise NotFound("comment_not_found", "commentaire introuvable")
            compiled, doc = await self._document(ctx, q, found["doctype"], found["docname"])
            if found["owner"] != ctx.owner_id and not await self._can_write(ctx, q, compiled, doc):
                raise PermissionDenied()
            await q.delete_comment(cid)

    # ── Assignations ──────────────────────────────────────────
    async def assign(self, ctx: RequestContext, doctype: str, name: str, *, assignee: Any, description: Any = None, due_date: Any = None, notify: bool = True) -> dict[str, Any]:
        """Confie le document à quelqu'un. Il faut pouvoir l'ÉCRIRE. Une même personne n'a qu'une assignation ouverte par document."""
        self._docs._enter(ctx, "collab.assign", doctype, name)
        note, due = _text(description, "description", limit=500, required=False), _due(due_date)
        async with self._docs._query(ctx) as q:  # les droits d'abord : on ne sonde pas l'annuaire pour qui n'a pas le droit d'assigner
            compiled, doc = await self._document(ctx, q, doctype, name)
            if not await self._can_write(ctx, q, compiled, doc):
                raise PermissionDenied()
        who = await self._assignee(ctx, assignee)
        async with self._docs._query(ctx) as q:
            compiled, doc = await self._document(ctx, q, doctype, name)  # relu : le document a pu disparaître (ou changer) pendant l'appel à l'annuaire
            if not await self._can_write(ctx, q, compiled, doc):
                raise PermissionDenied()
            current = [a for a in await q.assignments(doctype, name) if a["status"] == "open"]
            if any(a["assignee"] == who for a in current):
                raise DoctypeError("already_assigned", f"{who} a déjà une assignation ouverte sur ce document", status=409)
            if len(current) >= MAX_ASSIGNMENTS_PER_DOC:
                raise ValidationFailed(f"{MAX_ASSIGNMENTS_PER_DOC} assignations ouvertes au plus par document", code="too_many_assignments")
            assignment = await q.add_assignment(doctype, name, assignee=who, description=note, due_date=due)
        if notify and who != ctx.owner_id:
            await self._notifier.notify(
                ctx.tenant_id, [who], title=f"{await self._author(ctx)} vous a assigné {self._label(doctype)} {name}", message=note, link=self._link(doctype, name), kind="ASSIGNMENT"
            )
        return assignment

    async def assign_many(self, ctx: RequestContext, doctype: str, names: Any, *, assignee: Any, description: Any = None, due_date: Any = None) -> dict[str, Any]:
        """Assigne plusieurs documents à la même personne (liste « Actions »). Chacun est jugé SEUL, comme `assign` : un refus (droit, déjà assigné) n'arrête pas les autres."""
        self._docs._enter(ctx, "collab.assign_many", doctype)
        if not isinstance(names, list) or not names or len(names) > MAX_BULK_ASSIGN or not all(isinstance(n, str) and n for n in names):
            raise ValidationFailed(f"names : une liste de 1 à {MAX_BULK_ASSIGN} noms", code="bulk_names")
        results = []
        for name in dict.fromkeys(names):
            try:
                await self.assign(ctx, doctype, name, assignee=assignee, description=description, due_date=due_date, notify=False)
                results.append({"name": name, "ok": True})
            except DoctypeError as e:
                if e.code == "unknown_user" or e.status in (401, 403) and not results:
                    raise  # la personne n'existe pas / aucun droit : inutile de le répéter pour chaque document
                results.append({"name": name, "ok": False, "code": e.code, "message": e.message})
        done = sum(1 for r in results if r["ok"])
        if done:
            who = (await self._assignee(ctx, assignee)) if done else ""
            if who != ctx.owner_id:  # UNE notification pour le lot, pas une par document
                n = f"{done} documents" if done > 1 else "1 document"
                await self._notifier.notify(ctx.tenant_id, [who], title=f"{await self._author(ctx)} vous a assigné {n} ({self._label(doctype)})", message=_text(description, "description", limit=500, required=False), link="#/tasks", kind="ASSIGNMENT")
        return {"results": localize_detail(self._docs.translations, ctx.language, results), "done": done, "failed": len(results) - done}

    # ── Étiquettes ────────────────────────────────────────────
    def _taggable(self, ctx: RequestContext, doctype: str, *, single: bool = False) -> Any:
        """Le type, si l'appelant peut en lire et s'il porte des étiquettes (ni document unique, ni type virtuel : `tags.supports_tags`).
        Les droits d'abord : sans eux, on n'apprend rien du type. `single` : UN document nommé, qu'un partage peut ouvrir sans rôle."""
        compiled = self._docs._doctype(doctype)
        self._docs._scope(ctx, compiled, "read", single=single)
        if not supports_tags(compiled.definition):
            raise ValidationFailed(f"{doctype} ne porte pas d'étiquettes (document unique ou type virtuel)", code="tags_not_supported")
        return compiled

    async def tags(self, ctx: RequestContext, doctype: str, name: str) -> dict[str, Any]:
        """Les étiquettes du document, dans l'ordre où elles ont été posées. Il faut pouvoir LE LIRE ; `can_tag` : peut-il en poser ou en retirer."""
        self._docs._enter(ctx, "tags.get", doctype, name)
        self._taggable(ctx, doctype, single=True)
        async with self._docs._query(ctx) as q:
            compiled, doc = await self._document(ctx, q, doctype, name)
            found = await q.tags_of(doctype, [name])
            can_tag = await self._can_write(ctx, q, compiled, doc)
        return {"tags": found[name], "can_tag": can_tag}

    async def tag(self, ctx: RequestContext, doctype: str, name: str, *, add: Any = None, remove: Any = None) -> dict[str, Any]:
        """Pose et/ou retire des étiquettes, en une transaction. Il faut pouvoir ÉCRIRE le document (un document soumis s'étiquette encore : ce
        n'est pas le modifier). Une étiquette déjà en usage dans ce type garde son écriture (« urgent » devient « Urgent ») ; poser une étiquette
        présente ou retirer une absente ne fait rien."""
        self._docs._enter(ctx, "tags.change", doctype, name)
        compiled = self._taggable(ctx, doctype, single=True)
        adds, removes = _tag_list(add, "add"), _tag_list(remove, "remove")
        if not adds and not removes:
            raise ValidationFailed("rien à changer : add ou remove doit nommer une étiquette", code="invalid_tag")
        return {"tags": await self._change_tags(ctx, compiled, name, adds, removes)}

    async def _change_tags(self, ctx: RequestContext, compiled: Any, name: str, adds: list[str], removes: list[str]) -> list[str]:
        doctype = compiled.definition.name
        read = self._docs._scope(ctx, compiled, "read", single=True)
        gone = NotFound("document_not_found", f"{doctype} {name!r} introuvable")
        async with self._docs._query(ctx) as q:
            compiled, _ = await self._document(ctx, q, doctype, name)
            # Le document VERROUILLÉ fait foi (`FOR UPDATE`, PostgreSQL) : une suppression ou un renommage concurrent attend notre commit, puis
            # emporte ou déplace nos étiquettes ; validé avant nous, il ne laisse rien à verrouiller (introuvable). Le verrou sérialise aussi
            # ceux qui étiquettent ensemble : le plafond se compte APRÈS les poses.
            doc = await q.get(doctype, name, scope=read, lock=True)
            if doc is None:
                raise gone
            if not await self._can_write(ctx, q, compiled, doc):
                raise PermissionDenied()
            for tag in removes:
                await q.remove_tag(doctype, name, tag)
            added = False
            for tag in adds:
                added |= await q.add_tag(doctype, name, await q.tag_spelling(compiled.definition, tag, scope=read) or tag)
            # SQLite n'a pas de verrou de ligne : c'est la première écriture ci-dessus qui prend celui de la base. Relu APRÈS elle, le document
            # existe encore (plus personne ne peut le supprimer ni le renommer avant notre commit) ; sinon rien n'est gardé, aucune étiquette
            # orpheline n'attend le prochain document de ce nom.
            if await q.get(doctype, name, scope=read) is None:
                raise gone
            tags = (await q.tags_of(doctype, [name]))[name]
            if added and len(tags) > MAX_TAGS_PER_DOC:
                raise ValidationFailed(f"{MAX_TAGS_PER_DOC} étiquettes au plus par document", code="too_many_tags")  # tout est défait
        return tags

    async def tags_of(self, ctx: RequestContext, doctype: str, names: Any) -> dict[str, Any]:
        """Les étiquettes de plusieurs documents (une page de liste). Un document que l'appelant ne lit pas est absent de la réponse, comme un
        document qui n'existe pas."""
        self._docs._enter(ctx, "tags.of", doctype)
        compiled = self._taggable(ctx, doctype)
        if not isinstance(names, list) or len(names) > MAX_TAG_NAMES or not all(isinstance(n, str) and n for n in names):
            raise ValidationFailed(f"names : une liste d'au plus {MAX_TAG_NAMES} noms", code="bulk_names")
        read = self._docs._scope(ctx, compiled, "read")
        async with self._docs._query(ctx) as q:
            readable = await self._docs.existing_documents(ctx, q, doctype, names, read)
            found = await q.tags_of(doctype, sorted(readable))
        return {"items": found}

    async def tag_counts(self, ctx: RequestContext, doctype: str, *, q: Any = "", filters: Any = None, limit: Any = 20) -> dict[str, Any]:
        """Les étiquettes en usage dans ce type, chacune avec son nombre de documents, comptées sur ceux que l'appelant LIT et que `filters`
        retient (les filtres de la liste, `_tag` compris) : la barre latérale d'une liste, et les propositions de la saisie (`q`)."""
        self._docs._enter(ctx, "tags.counts", doctype)
        compiled = self._taggable(ctx, doctype)
        text = (_text(q, "q", limit=MAX_TAG, required=False) or "").strip()
        if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= MAX_TAG_SUGGESTIONS:
            raise ValidationFailed(f"limit doit être entre 1 et {MAX_TAG_SUGGESTIONS}")
        read = self._docs._scope(ctx, compiled, "read")
        coerced = aggregation.validate_filters(compiled, filters, hidden=self._docs._access(ctx, compiled).hidden)
        async with self._docs._query(ctx) as query:
            items = await query.tag_counts(compiled.definition, filters=coerced, scope=read, q=text, limit=limit)
        return {"items": items}

    async def tags_used(self, ctx: RequestContext, doctype: str) -> dict[str, Any]:
        """Le type a-t-il une étiquette sur un document que l'appelant lit ? (La liste n'affiche le groupe « Étiquettes » que dans ce cas.)"""
        self._docs._enter(ctx, "tags.used", doctype)
        compiled = self._taggable(ctx, doctype)
        read = self._docs._scope(ctx, compiled, "read")
        async with self._docs._query(ctx) as query:
            return {"used": await query.has_tags(compiled.definition, scope=read)}

    async def tag_many(self, ctx: RequestContext, doctype: str, names: Any, *, add: Any = None, remove: Any = None) -> dict[str, Any]:
        """Étiquette plusieurs documents (liste « Actions ») : chacun est jugé SEUL, comme `tag` (une transaction par document) ; un refus
        (droit, plafond) n'arrête pas les autres. Le droit d'écrire le type est exigé une fois, d'abord."""
        self._docs._enter(ctx, "tags.many", doctype)
        compiled = self._taggable(ctx, doctype)
        self._docs._scope(ctx, compiled, "write")
        if not isinstance(names, list) or not names or len(names) > MAX_BULK_TAG or not all(isinstance(n, str) and n for n in names):
            raise ValidationFailed(f"names : une liste de 1 à {MAX_BULK_TAG} noms", code="bulk_names")
        adds, removes = _tag_list(add, "add"), _tag_list(remove, "remove")
        if not adds and not removes:
            raise ValidationFailed("rien à changer : add ou remove doit nommer une étiquette", code="invalid_tag")
        results = []
        for name in dict.fromkeys(names):
            try:
                await self._change_tags(ctx, compiled, name, adds, removes)
                results.append({"name": name, "ok": True})
            except DoctypeError as e:
                results.append({"name": name, "ok": False, "code": e.code, "message": e.message})
        done = sum(1 for r in results if r["ok"])
        return {"results": localize_detail(self._docs.translations, ctx.language, results), "done": done, "failed": len(results) - done}

    # ── Partage (permissions.py) ──────────────────────────────
    def _shareable(self, ctx: RequestContext, doctype: str) -> Any:
        compiled = self._docs._doctype(doctype)
        self._docs._scope(ctx, compiled, "read", single=True)
        if not stored_kind(compiled.definition):
            raise ValidationFailed(f"{doctype} ne se partage pas (document unique ou type virtuel)", code="share_not_supported")
        return compiled

    async def shares(self, ctx: RequestContext, doctype: str, name: str) -> dict[str, Any]:
        """Avec qui ce document est partagé. Il faut pouvoir LE LIRE ; la liste complète n'est montrée qu'à qui peut l'ÉCRIRE (il gère les
        partages) : un autre ne voit que le sien. `can_share` : peut-il partager ou retirer un partage."""
        self._docs._enter(ctx, "share.get", doctype, name)
        self._shareable(ctx, doctype)
        async with self._docs._query(ctx) as q:
            compiled, doc = await self._document(ctx, q, doctype, name)
            writer = await self._may_share(ctx, q, compiled, doc)
            items = await q.shares(doctype, name)
        if not writer:
            items = [i for i in items if i["member"] == ctx.owner_id]
        return {"items": [{k: i[k] for k in ("member", "write", "owner", "creation")} for i in items], "can_share": writer, "me": ctx.owner_id}

    async def _may_share(self, ctx: RequestContext, q: Any, compiled: Any, doc: StoredDoc) -> bool:
        """Partager (ou retirer le partage d'un autre) : pouvoir ÉCRIRE ce document PAR UN RÔLE. Un partage en écriture laisse modifier le
        document, pas l'ouvrir à d'autres : sans cela, un document partagé une fois le serait de proche en proche, hors de toute règle."""
        return scope_for(compiled.definition, ctx, "write").granted and await self._can_write(ctx, q, compiled, doc)

    async def share(self, ctx: RequestContext, doctype: str, name: str, *, member: Any, write: Any = False) -> dict[str, Any]:
        """Partage le document avec un membre, en lecture ou en lecture + écriture (`write`). Il faut pouvoir L'ÉCRIRE par un rôle (`_may_share`).
        Partager à nouveau avec la même personne change le niveau. Le membre est prévenu (cloche) ; on ne se partage rien à soi-même."""
        self._docs._enter(ctx, "share.add", doctype, name)
        if not isinstance(write, bool):
            raise ValidationFailed("write : vrai ou faux", code="invalid_share")
        self._shareable(ctx, doctype)
        async with self._docs._query(ctx) as q:  # les droits d'abord : on ne sonde pas l'annuaire pour qui ne peut pas partager
            compiled, doc = await self._document(ctx, q, doctype, name)
            if not await self._may_share(ctx, q, compiled, doc):
                raise PermissionDenied()
        who = await self._assignee(ctx, member)
        if who == ctx.owner_id:
            raise ValidationFailed("Inutile de partager un document avec soi-même", code="share_self")
        gone = NotFound("document_not_found", f"{doctype} {name!r} introuvable")
        async with self._docs._query(ctx) as q:
            compiled, doc = await self._document(ctx, q, doctype, name)  # relu : il a pu disparaître pendant l'appel à l'annuaire
            # Verrouillé (`FOR UPDATE`, PostgreSQL) : une suppression ou un renommage concurrent attend notre commit, puis emporte ou déplace
            # le partage ; validé avant nous, il ne laisse rien à verrouiller.
            if await q.get(doctype, name, scope=Scope.everything("read"), lock=True) is None:
                raise gone
            if not await self._may_share(ctx, q, compiled, doc):
                raise PermissionDenied()
            current = await q.shares(doctype, name)
            if len(current) >= MAX_SHARES_PER_DOC and all(c["member"] != who for c in current):
                raise ValidationFailed(f"{MAX_SHARES_PER_DOC} partages au plus par document", code="too_many_shares")
            await q.put_share(doctype, name, who, write=write)
            # SQLite n'a pas de verrou de ligne : relu APRÈS l'écriture (qui a pris le verrou de la base), le document existe encore, sinon
            # rien n'est gardé. Un partage orphelin ouvrirait le PROCHAIN document de ce nom à ce membre.
            if await q.get(doctype, name, scope=Scope.everything("read")) is None:
                raise gone
        level = "en écriture" if write else "en lecture"
        await self._notifier.notify(
            ctx.tenant_id, [who], title=f"{await self._author(ctx)} a partagé avec vous {self._label(doctype)} {name} ({level})", message=None,
            link=self._link(doctype, name), kind="SHARE",
        )
        return {"member": who, "write": write}

    async def unshare(self, ctx: RequestContext, doctype: str, name: str, *, member: Any) -> None:
        """Retire un partage. Qui peut ÉCRIRE le document retire n'importe lequel ; le membre peut toujours renoncer au sien."""
        self._docs._enter(ctx, "share.remove", doctype, name)
        who = _text(member, "member", limit=255) or ""
        self._shareable(ctx, doctype)
        async with self._docs._query(ctx) as q:
            compiled, doc = await self._document(ctx, q, doctype, name)
            if who != ctx.owner_id and not await self._may_share(ctx, q, compiled, doc):
                raise PermissionDenied()
            await q.remove_share(doctype, name, who)

    async def shared_with_me(self, ctx: RequestContext, *, limit: Any = 100) -> dict[str, Any]:
        """« Partagés avec moi » : les documents qu'on a partagés avec l'appelant, les plus récents d'abord, avec leur titre. Un type qui n'est
        plus chargé est omis (ses documents ne s'ouvriraient pas)."""
        self._docs._enter(ctx, "share.mine")
        if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= MAX_SHARED_WITH_ME:
            raise ValidationFailed(f"limit doit être entre 1 et {MAX_SHARED_WITH_ME}")
        async with self._docs._query(ctx) as q:
            found = await q.shared_with(ctx.owner_id, limit=limit)
        items = []
        for row in found:
            if not self._docs._registry.has(row["doctype"]):
                continue
            definition = self._docs._registry.get(row["doctype"]).definition
            title = row["data"].get(definition.title_field) if definition.title_field else None
            items.append({"doctype": row["doctype"], "label": definition.label or row["doctype"], "name": row["name"], "title": title if isinstance(title, str) else None,
                          "write": row["write"], "owner": row["owner"], "creation": row["creation"]})
        return {"items": items}

    # ── Prévenir ──────────────────────────────────────────────
    def _label(self, doctype: str) -> str:
        return self._docs._doctype(doctype).definition.label or doctype

    @staticmethod
    def _link(doctype: str, name: str) -> str:
        return f"#/app/{quote(doctype, safe='')}/{quote(name, safe='')}"

    async def _author(self, ctx: RequestContext) -> str:
        people = await self._directory.everyone(ctx.tenant_id)
        found = next((p for p in people or [] if p.id == ctx.owner_id), None)
        return found.label if found else ctx.owner_id

    async def _mentioned(self, ctx: RequestContext, doctype: str, name: str, text: str) -> None:
        """Les membres cités par `@adresse` dans un commentaire sont prévenus (sauf l'auteur). Sans annuaire, personne : une adresse ne désigne alors aucun compte."""
        emails = {m.lower() for m in _MENTION.findall(text)}
        if not emails:
            return
        members = await self._members(ctx)
        if members is None:
            return
        ids = [p.id for p in members if p.email and p.email.lower() in emails and p.id != ctx.owner_id][:MAX_MENTIONS]
        if ids:
            await self._notifier.notify(
                ctx.tenant_id, ids, title=f"{await self._author(ctx)} vous a mentionné dans {self._label(doctype)} {name}", link=self._link(doctype, name), kind="MENTION"
            )

    def can_message(self, ctx: RequestContext) -> bool:
        """Peut-il écrire à un membre SANS document ? (`/notification-choices` répond par la même règle.)"""
        return may_write_rules(self._docs, ctx)

    async def notify(self, ctx: RequestContext, *, users: Any, message: Any, title: Any = None, doctype: Any = None, name: Any = None) -> dict[str, Any]:
        """Écrire à des membres (`users` : identifiants ou e-mails) : la cloche, le temps réel et les canaux qui écoutent tout, comme une mention.

        Avec un document, il suffit de LE LIRE et le lien y mène ; sans document, il faut `can_message` (on n'offre pas à chacun de quoi
        faire sonner toute l'organisation). L'EXPÉDITEUR est écrit par le serveur, jamais par le client : dans le titre, ou en dernière
        ligne quand le titre est choisi. À la différence des autres notifications, un échec remonte (502) : dire « envoyé » serait faux."""
        about, doc = _text(doctype, "doctype", limit=255, required=False), _text(name, "name", limit=255, required=False)
        self._docs._enter(ctx, "notify", about, doc)
        if (about is None) != (doc is None):
            raise ValidationFailed("doctype et name vont ensemble : le type ET le nom du document")
        if about is not None and doc is not None:
            await self._docs.get(ctx, about, doc)  # « introuvable » hors de son périmètre ; un réglage ou un type virtuel se cite aussi
        elif not self.can_message(ctx):
            raise DoctypeError("notify_reserved", "Écrire à quelqu'un sans partir d'un document est réservé aux administrateurs", status=403)
        if not isinstance(users, list) or not 1 <= len(users) <= MAX_ADDRESSEES:
            raise ValidationFailed(f"users : une liste de 1 à {MAX_ADDRESSEES} membres")
        text, subject = _text(message, "message", limit=MAX_MESSAGE) or "", _text(title, "title", limit=MAX_MESSAGE_TITLE, required=False)
        if _BIDI.search(text) or _BIDI.search(subject or ""):
            raise ValidationFailed("Le message contient un caractère qui retourne le sens du texte")
        sender = await self._author(ctx)
        if subject:
            signature = f"\n— {sender}"
            if len(text) + len(signature) > MAX_MESSAGE:  # la cloche couperait la fin, donc la signature
                raise ValidationFailed(f"message : {MAX_MESSAGE - len(signature)} caractères au plus avec un titre (la signature est ajoutée)")
            text += signature
        ids = list(dict.fromkeys([await self._assignee(ctx, u) for u in users]))
        sent = await self._notifier.notify(
            ctx.tenant_id, ids, title=" ".join(subject.split()) if subject else f"Message de {sender}", message=text,
            link=self._link(about, doc) if about and doc else None, kind=MESSAGE,
        )
        if not sent:
            raise DoctypeError("notification_not_sent", "La notification n'a pas pu être envoyée : personne n'a été prévenu. Réessayez dans un instant", status=502)
        return {"sent": sent}

    async def update_assignment(self, ctx: RequestContext, assignment_id: Any, *, status: Any = None, description: Any = None, due_date: Any = None, **extra: Any) -> dict[str, Any]:
        """Termine, annule ou rouvre une assignation (l'assigné, ou qui peut écrire le document), ou en change la description / l'échéance (qui
        l'a faite, ou qui peut écrire le document). L'assigné peut clore la sienne même s'il ne peut plus lire le document."""
        self._docs._enter(ctx, "collab.assignment.update")
        if extra:
            raise ValidationFailed(f"champs inconnus : {sorted(extra)}")
        aid = _check_id(assignment_id, "assignation")
        if status is not None and status not in STATUSES:
            raise ValidationFailed(f"status : {', '.join(STATUSES)}")
        values: dict[str, Any] = {}
        if status is not None:
            values["status"] = status
        if description is not None:
            values["description"] = _text(description, "description", limit=500, required=False)
        if due_date is not None:
            values["due_date"] = _due(due_date)
        if not values:
            raise ValidationFailed("rien à modifier")
        async with self._docs._query(ctx) as q:
            found = await q.get_assignment(aid)
            if found is None:
                raise NotFound("assignment_not_found", "assignation introuvable")
            writer = False
            try:
                compiled, doc = await self._document(ctx, q, found["doctype"], found["docname"])
                writer = await self._can_write(ctx, q, compiled, doc)
            except NotFound:
                pass  # le document n'est pas lisible par l'appelant : il ne reste que ses droits d'assigné
            me = ctx.owner_id
            if "status" in values and not (writer or found["assignee"] == me):
                raise PermissionDenied()
            if ("description" in values or "due_date" in values) and not (writer or found["assigned_by"] == me):
                raise PermissionDenied()
            await q.update_assignment(aid, **values)
            return {**found, **values}

    async def mine(self, ctx: RequestContext, *, status: Any = "open", limit: Any = 100) -> dict[str, Any]:
        """Ce qui m'est confié, l'échéance la plus proche d'abord. Une assignation sur un document que je ne peux plus lire n'apparaît pas."""
        self._docs._enter(ctx, "collab.assignments.mine")
        if status not in (None, *STATUSES):
            raise ValidationFailed(f"status : {', '.join(STATUSES)}")
        if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= MAX_MINE:
            raise ValidationFailed(f"limit doit être entre 1 et {MAX_MINE}")
        async with self._docs._query(ctx) as q:
            rows = await q.assignments_of(ctx.owner_id, status=status, limit=limit)
            by_type: dict[str, list[str]] = {}
            for r in rows:
                by_type.setdefault(r["doctype"], []).append(r["docname"])
            readable: dict[str, set[str]] = {}
            for doctype, names in by_type.items():
                try:
                    compiled = self._docs._doctype(doctype)
                    read = self._docs._scope(ctx, compiled, "read")
                except Exception:  # noqa: BLE001 - un type disparu ou refusé : ses assignations ne s'affichent pas
                    continue
                readable[doctype] = await self._docs.existing_documents(ctx, q, doctype, names, read)
        items = []
        for r in rows:
            if r["docname"] in readable.get(r["doctype"], ()):
                items.append({**r, "doctype_label": self._docs._doctype(r["doctype"]).definition.label or r["doctype"]})
        return {"items": items}

    async def _members(self, ctx: RequestContext) -> list[Person] | None:
        return await self._directory.members(ctx.tenant_id)

    async def people(self, ctx: RequestContext, doctype: str, *, q: Any = "") -> dict[str, Any]:
        """Des personnes à qui assigner : les membres de l'organisation (annuaire), sinon des identités que l'organisation a déjà fait apparaître. Il
        faut pouvoir ÉCRIRE le type (c'est pour assigner)."""
        self._docs._enter(ctx, "collab.people", doctype)
        compiled = self._docs._doctype(doctype)
        self._docs._scope(ctx, compiled, "write")
        prefix = _text(q, "q", limit=100, required=False) or ""
        members = await self._members(ctx)
        if members is not None:
            found = [p for p in members if p.matches(prefix)][:MAX_PEOPLE]
            return {"items": [p.as_dict() for p in found], "directory": True}
        async with self._docs._query(ctx) as query:
            seen = await query.people(prefix=prefix, limit=MAX_PEOPLE)
        if ctx.owner_id.lower().startswith(prefix.lower()) and ctx.owner_id not in seen:
            seen = [ctx.owner_id, *seen][:MAX_PEOPLE]
        return {"items": [Person(i).as_dict() for i in seen], "directory": False}

    async def mentionable(self, ctx: RequestContext, doctype: str, name: str, *, q: Any = "") -> dict[str, Any]:
        """Des membres à citer (`@adresse`) dans un commentaire de CE document : il suffit de pouvoir LE LIRE (un relecteur doit pouvoir mentionner, contrairement à
        l'assignation qui demande d'écrire). Seuls des membres avec une adresse, jamais l'auteur ; sans annuaire (pas d'adresses), personne. L'adresse d'un membre
        n'est donc montrée qu'à qui peut déjà lire un document de l'organisation (comme `resolve`, qui l'affiche à tout membre identifié)."""
        self._docs._enter(ctx, "collab.mentionable", doctype, name)
        prefix = (_text(q, "q", limit=100, required=False) or "").lower()
        async with self._docs._query(ctx) as query:
            await self._document(ctx, query, doctype, name)
        members = await self._members(ctx)
        if members is None:
            return {"items": [], "directory": False}
        found = [p for p in members if p.email and p.id != ctx.owner_id and prefix in p.email.lower()]
        found.sort(key=lambda p: (not (p.email or "").lower().startswith(prefix), (p.email or "").lower()))
        return {"items": [p.as_dict() for p in found[:MAX_MENTION_SUGGESTIONS]], "directory": True}

    async def resolve(self, ctx: RequestContext, ids: Any) -> dict[str, Any]:
        """De quoi AFFICHER des identifiants : `{id: {id, email, name}}`. Avec un annuaire, seuls les membres de l'organisation de l'appelant sont
        connus, ceux désactivés aussi (un identifiant d'une autre organisation est absent) ; sans annuaire, l'identifiant lui-même sert de nom."""
        self._docs._enter(ctx, "collab.users")
        if not isinstance(ids, (list, tuple)) or len(ids) > MAX_RESOLVE or not all(isinstance(i, str) and 0 < len(i) <= 255 for i in ids):
            raise ValidationFailed(f"ids : une liste d'au plus {MAX_RESOLVE} identifiants")
        people = await self._directory.everyone(ctx.tenant_id)
        if people is None:
            return {"items": {i: Person(i).as_dict() for i in ids}, "directory": False}
        known = {p.id: p for p in people}
        return {"items": {i: known[i].as_dict() for i in ids if i in known}, "directory": True}

    async def _assignee(self, ctx: RequestContext, value: Any) -> str:
        """L'identifiant de la personne à assigner. Avec un annuaire : un membre de l'organisation, désigné par son identifiant ou par son e-mail ;
        sans annuaire : le texte tel quel."""
        who = _text(value, "assignee", limit=255) or ""
        members = await self._members(ctx)
        if members is None:
            return who
        found = member_id(members, who)
        if found is None:
            left = member_id(await self._directory.everyone(ctx.tenant_id) or [], who) is not None
            why = "est désactivé dans cette organisation" if left else "n'est pas membre de cette organisation"
            raise ValidationFailed(f"{who!r} {why}", code="unknown_user")
        return found

    # ── Pièces jointes ────────────────────────────────────────
    async def attach(self, ctx: RequestContext, doctype: str, name: str, *, content: bytes, filename: str | None, content_type: str | None) -> dict[str, Any]:
        """Joint un fichier au document. Il faut pouvoir l'ÉCRIRE. Un fichier est SERVI en téléchargement, jamais affiché dans la page."""
        self._docs._enter(ctx, "collab.attach", doctype, name)
        async with self._docs._query(ctx) as q:
            compiled, doc = await self._document(ctx, q, doctype, name)
            if not await self._can_write(ctx, q, compiled, doc):
                raise PermissionDenied()
            if len(await q.attachments(doctype, name)) >= MAX_ATTACHMENTS_PER_DOC:
                raise ValidationFailed(f"{MAX_ATTACHMENTS_PER_DOC} pièces jointes au plus par document", code="too_many_attachments")
        return await self._files.save_attachment(ctx, doctype, name, content=content, filename=filename, content_type=content_type)

    async def detach(self, ctx: RequestContext, attachment_id: Any) -> None:
        """Qui l'a jointe la retire ; qui peut ÉCRIRE le document aussi."""
        self._docs._enter(ctx, "collab.detach")
        aid = _check_id(attachment_id, "pièce jointe")
        async with self._docs._query(ctx) as q:
            found = await q.get_attachment(aid)
            if found is None:
                raise NotFound("attachment_not_found", "pièce jointe introuvable")
            compiled, doc = await self._document(ctx, q, found["doctype"], found["docname"])
            if found["owner"] != ctx.owner_id and not await self._can_write(ctx, q, compiled, doc):
                raise PermissionDenied()
            await q.delete_attachment(aid)
        await self._files.release(ctx, {found["file_id"]: (found["doctype"], ATTACHMENT_FIELD)})  # le fichier ne sert plus : on le libère
