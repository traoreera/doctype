"""Le zip d'une sauvegarde (features/backups/archive.py) : contenu, exclusion de la sauvegarde d'elle-même, blobs, restauration.

On construit une archive EN CLAIR (le chiffrement a son propre test) et on la restaure dans une SECONDE organisation : documents,
lignes `files`/`attachments`, et le contenu du blob, qui change d'identifiant de stockage mais garde l'identifiant de fichier cité
par les documents. Les deux magasins de blobs sont de vrais `LocalBlobStore` sur `tmp_path`.
"""

from __future__ import annotations

import io
import json
import zipfile
from datetime import UTC, datetime

import pytest

from tests.conftest import make_ctx
from xcore_doctype.features.backups import archive
from xcore_doctype.features.files.files import LocalBlobStore
from xcore_doctype.store.query import Query

SOURCE, DEST = "acme", "globex"
PDF = b"%PDF-1.4 un vrai contenu"


def _manifest(plain: bytes) -> dict:
    with zipfile.ZipFile(io.BytesIO(plain)) as zf:
        return json.loads(zf.read(archive.MANIFEST))


@pytest.fixture
async def source(db, tables, tmp_path):
    store = LocalBlobStore(tmp_path / "source-blobs")
    blob = await store.save(PDF, "facture.pdf", f"xcore-doctype/{SOURCE}/Customer")
    async with db.session() as session:
        q = Query(session, make_ctx(SOURCE, user="alice"), tables)
        await q.insert("Customer", "alice", {"customer_name": "Alice"})
        await q.insert("Backup", "bk-1", {"status": "ok"})  # la sauvegarde d'elle-même ne part pas dans l'archive
        await q.add_file(
            blob.file_id, doctype="Customer", fieldname="_attachment", filename="facture.pdf",
            content_type="application/pdf", size=len(PDF), namespace=f"xcore-doctype/{SOURCE}/Customer",
            blob_id=blob.file_id, stored_name=blob.stored_name,
        )
        await q.add_attachment("Customer", "alice", blob.file_id)
        await session.commit()
    return db, tables, store, blob.file_id


async def _build(db, tables, store) -> bytes:
    async with db.session() as session:
        q = Query(session, make_ctx(SOURCE, user="alice"), tables)
        return await archive.build_archive(q, store, SOURCE, engine_version="0.6.2-test")


async def test_the_archive_holds_documents_system_tables_and_blobs(source):
    db, tables, store, file_id = source
    plain = await _build(db, tables, store)
    manifest = _manifest(plain)
    assert manifest["format"] == archive.FORMAT
    assert manifest["tenant"] == SOURCE
    # `Backup` est exclu : la sauvegarde ne se sauvegarde pas elle-même.
    assert "Backup" not in manifest["documents"]
    assert manifest["documents"] == {"Customer": 1}
    assert manifest["blobs"] == 1
    with zipfile.ZipFile(io.BytesIO(plain)) as zf:
        assert "documents/Customer.jsonl" in zf.namelist()
        blob_entries = [n for n in zf.namelist() if n.startswith(archive.BLOBS_DIR + "/")]
        assert len(blob_entries) == 1
        assert zf.read(blob_entries[0]) == PDF


async def test_a_missing_blob_refuses_to_build(source):
    db, tables, store, _ = source
    async with db.session() as session:
        q = Query(session, make_ctx(SOURCE, user="alice"), tables)
        await q.add_file(
            "a" * 32, doctype="Customer", fieldname="_attachment", filename="absent.pdf",
            content_type="application/pdf", size=1, namespace=f"xcore-doctype/{SOURCE}/Customer",
            blob_id="dead", stored_name="absent.pdf",
        )
        await session.commit()
    with pytest.raises(archive.ArchiveError):
        await _build(db, tables, store)


async def test_restore_fills_a_fresh_organisation_and_rehosts_the_blob(source, db, tables, tmp_path):
    _, _, store, file_id = source
    plain = await _build(db, tables, store)
    dest_store = LocalBlobStore(tmp_path / "dest-blobs")

    async with db.session() as session:
        q = Query(session, make_ctx(DEST, user="bob"), tables)
        # L'archive vient d'ACME : la reprendre dans GLOBEX est le geste que ce test exerce, il se demande.
        report = await archive.restore_archive(q, dest_store, DEST, plain, allow_foreign=True)
        await session.commit()

    assert report.tenant == DEST
    assert report.documents == 1
    assert report.files == 1
    assert "Backup" not in await _doctypes(db, tables)  # toujours exclu, jamais restauré

    async with db.session() as session:
        q = Query(session, make_ctx(DEST, user="bob"), tables)
        files = await q.dump_table("files")
        attachments = await q.dump_table("attachments")
        documents = await q.dump_documents_by_doctype()
    (file,) = files
    assert file["tenant_id"] == DEST
    assert file["id"] == file_id  # l'identifiant CITE par les documents est conservé
    assert file["namespace"] == f"xcore-doctype/{DEST}/Customer"  # réhébergé sous le tenant d'arrivée
    assert (await dest_store.read(file["blob_id"], file["namespace"], file["stored_name"])) == PDF
    assert attachments[0]["file_id"] == file_id
    assert documents["Customer"][0]["name"] == "alice"


async def test_restore_refuses_a_used_organisation(source, db, tables, tmp_path):
    _, _, store, _ = source
    plain = await _build(db, tables, store)
    async with db.session() as session:
        q = Query(session, make_ctx(SOURCE, user="alice"), tables)
        with pytest.raises(archive.ArchiveError):
            await archive.restore_archive(q, LocalBlobStore(tmp_path / "x"), SOURCE, plain)


async def test_an_unknown_format_is_refused(source, db, tables, tmp_path):
    _, _, store, _ = source
    plain = await _build(db, tables, store)
    with zipfile.ZipFile(io.BytesIO(plain)) as zf:
        entries = {name: zf.read(name) for name in zf.namelist()}
    manifest = json.loads(entries[archive.MANIFEST])
    manifest["format"] = "xdtbk/999"
    entries[archive.MANIFEST] = json.dumps(manifest).encode()
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as zf:
        for name, content in entries.items():
            zf.writestr(name, content)
    async with db.session() as session:
        q = Query(session, make_ctx(DEST, user="bob"), tables)
        with pytest.raises(archive.ArchiveError):
            await archive.restore_archive(q, LocalBlobStore(tmp_path / "y"), DEST, out.getvalue(), allow_foreign=True)


async def test_l_archive_d_une_autre_organisation_est_refusee_par_defaut(source, db, tables, tmp_path):
    """La restauration réécrit `tenant_id` avec celui de l'appelant : sans ce garde-fou, se tromper d'archive pendant une
    reprise après sinistre peuplait l'organisation en SILENCE avec les documents d'une autre.

    Le refus NOMME l'organisation d'origine — qui tient l'archive et sa phrase lit déjà son manifeste, donc rien n'est divulgué.
    """
    _, _, store, _ = source
    plain = await _build(db, tables, store)
    async with db.session() as session:
        q = Query(session, make_ctx(DEST, user="bob"), tables)
        with pytest.raises(archive.ForeignArchive) as refused:
            await archive.restore_archive(q, LocalBlobStore(tmp_path / "f"), DEST, plain)
    assert SOURCE in str(refused.value) and DEST in str(refused.value)
    # Rien n'a été écrit : le refus intervient avant la première insertion, blobs compris.
    assert await _doctypes(db, tables) == set()


async def _doctypes(db, tables) -> set[str]:
    async with db.session() as session:
        q = Query(session, make_ctx(DEST, user="bob"), tables)
        return set(await q.dump_documents_by_doctype())


# ── Deux DocTypes qui tombaient sur la même entrée de zip ────
# `_safe_name` remplace l'espace par un souligné, et un nom de DocType admet les DEUX (`^[A-Za-z][A-Za-z0-9 _-]{0,62}$`).
# « Sales Invoice » et « Sales_Invoice » donnaient donc `documents/Sales_Invoice.jsonl` deux fois : `zipfile` écrit les deux
# entrées (un simple `UserWarning`), `namelist` en garde deux mais `read` n'en rend QU'UNE. L'archive se construisait « avec
# succès » et ne se restaurait plus — un défaut qu'on ne découvrait que le jour du sinistre.
COLLIDING = ("Sales Invoice", "Sales_Invoice")


@pytest.fixture
async def colliding(db, tables, tmp_path):
    store = LocalBlobStore(tmp_path / "collide-blobs")
    async with db.session() as session:
        q = Query(session, make_ctx(SOURCE, user="alice"), tables)
        await q.insert(COLLIDING[0], "SINV-1", {"total": "10.00"})
        await q.insert(COLLIDING[1], "OTHER-1", {"total": "20.00"})
        await session.commit()
    return store


async def test_deux_doctypes_de_meme_nom_sur_disque_restent_deux_entrees(colliding, db, tables):
    """Chaque DocType a SON entrée : le nom est désambiguïsé, jamais écrasé."""
    plain = await _build(db, tables, colliding)
    with zipfile.ZipFile(io.BytesIO(plain)) as zf:
        entries = sorted(n for n in zf.namelist() if n.startswith(archive.DOCUMENTS_DIR + "/"))
    assert len(entries) == 2, f"une entrée a été écrasée : {entries}"
    assert len(set(entries)) == 2
    assert _manifest(plain)["documents"] == {COLLIDING[0]: 1, COLLIDING[1]: 1}


async def test_deux_doctypes_de_meme_nom_sur_disque_se_restaurent_tous_les_deux(colliding, db, tables, tmp_path):
    """Le vrai critère : l'aller-retour ne perd AUCUNE ligne. C'est ce qui échouait, et au pire moment."""
    plain = await _build(db, tables, colliding)
    async with db.session() as session:
        q = Query(session, make_ctx(DEST, user="bob"), tables)
        report = await archive.restore_archive(q, LocalBlobStore(tmp_path / "d"), DEST, plain, allow_foreign=True)
        await session.commit()
    assert report.documents == 2
    async with db.session() as session:
        q = Query(session, make_ctx(DEST, user="bob"), tables)
        restored = await q.dump_documents_by_doctype()
    assert set(restored) == set(COLLIDING)
    assert restored[COLLIDING[0]][0]["name"] == "SINV-1"
    assert restored[COLLIDING[1]][0]["name"] == "OTHER-1"


async def test_une_entree_en_double_est_refusee_a_la_construction(source, db, tables, monkeypatch):
    """Le garde-fou de dernier recours : si la nomination venait à collisionner, on REFUSE au lieu d'écrire une archive perdue.

    On force `_safe_name` à rendre une constante — le défaut d'origine, poussé à l'extrême.
    """
    _, _, store, _ = source
    async with db.session() as session:
        q = Query(session, make_ctx(SOURCE, user="alice"), tables)
        await q.insert("Autre Type", "x-1", {})
        await session.commit()
    monkeypatch.setattr(archive, "_document_entries", lambda doctypes: {d: "pareil" for d in doctypes})
    with pytest.raises(archive.ArchiveError, match="même nom"):
        await _build(db, tables, store)


# ── Le zip quitte la boucle d'événements ─────────────────────
async def test_la_construction_et_la_restauration_passent_par_la_porte_hors_boucle(source, db, tables, tmp_path, monkeypatch):
    """Le zip (et son décodage) sont du calcul PUR et LONG : ils doivent passer par `offload.in_thread`, pas par la boucle.

    On espionne la porte plutôt que de mesurer un temps : le chemin d'appel est ce qui doit être tenu.
    """
    _, _, store, _ = source
    seen: list[str] = []
    through = archive.offload.in_thread

    async def spy(work, *args, **kwargs):
        seen.append(work.__name__)
        return await through(work, *args, **kwargs)

    monkeypatch.setattr(archive.offload, "in_thread", spy)
    plain = await _build(db, tables, store)
    assert "_zip" in seen

    async with db.session() as session:
        q = Query(session, make_ctx(DEST, user="bob"), tables)
        await archive.restore_archive(q, LocalBlobStore(tmp_path / "z"), DEST, plain, allow_foreign=True)
        await session.commit()
    assert "_read_archive" in seen


async def test_from_another_organisation_neither_keys_nor_pending_jobs_come_along(source):
    """Les clés d'ACME ouvriraient GLOBEX, et ses e-mails en attente partiraient deux fois. Chez elle, tout revient."""
    db, tables, store, _ = source
    now = datetime(2026, 1, 1, tzinfo=UTC)
    job = {"tenant_id": SOURCE, "key": None, "active_key": None, "payload": {}, "attempts": 0, "max_attempts": 5, "message": None, "owner": "alice",
           "creation": now, "next_attempt_at": now, "started_at": None, "finished_at": None, "locked_until": None, "locked_by": None}
    async with db.session() as session:
        await session.execute(tables.jobs.insert(), [
            {**job, "id": f"{i}" * 32, "name": name, "status": status} for i, (name, status) in enumerate(
                [("mail.send", "pending"), ("mail.send", "running"), ("mail.send", "done"), ("system.backup_now", "running")])])
        await session.execute(tables.api_keys.insert(), [{
            "tenant_id": SOURCE, "id": "k" * 32, "key_hash": "e" * 64, "prefix": "xdtk_ab", "owner": "alice", "label": "Site", "creation": now,
            "last_used": None, "revoked_at": None}])
        await Query(session, make_ctx(SOURCE, user="alice"), tables).insert("Backup Policy", "nuit", {"secret": "x"})
        await Query(session, make_ctx(SOURCE, user="alice"), tables).next_number("Backup", "BK-{####}")
    plain = await _build(db, tables, store)
    async with db.session() as session:
        q = Query(session, make_ctx(DEST), tables)
        await q.insert("Backup", "bk-essai", {"status": "Échec"})  # un essai de sauvegarde n'empêche pas de restaurer
        report = await archive.restore_archive(q, store, DEST, plain, allow_foreign=True)
        assert report.left_out == {"api_keys": 1, "jobs": 2}
        assert [(r["name"], r["status"]) for r in await q.dump_table("jobs")] == [("mail.send", "done")]
        assert not await q.dump_table("api_keys") and not await q.dump_table("naming")
    async with db.session() as session:  # la même organisation, sur une base neuve
        for table in reversed(tables.metadata.sorted_tables):
            await session.execute(table.delete())
        q = Query(session, make_ctx(SOURCE), tables)
        report = await archive.restore_archive(q, store, SOURCE, plain)
        assert not report.left_out and len(await q.dump_table("api_keys")) == 1
        assert sorted(r["status"] for r in await q.dump_table("jobs")) == ["done", "pending", "running"]


async def test_an_archive_keeps_the_order_of_the_keys_and_an_older_one_still_opens(source):
    db, tables, store, _ = source
    async with db.session() as session:
        await Query(session, make_ctx(SOURCE, user="alice"), tables).insert("Note", "n", {"zoé": 1, "alpha": {"b": 1, "a": 2}})
    plain = await _build(db, tables, store)
    with zipfile.ZipFile(io.BytesIO(plain)) as zf:
        assert '"data":{"zoé":1,"alpha":{"b":1,"a":2}}' in zf.read("documents/Note.jsonl").decode() or db.engine.dialect.name == "postgresql"
        entries = {n: zf.read(n) for n in zf.namelist()}
    old = json.loads(entries["manifest.json"]) | {"format": "xdtbk/1"}
    del old["tables"]["api_keys"]
    entries["manifest.json"] = json.dumps(old).encode()
    assert archive._read_archive(_rezip(entries)).manifest.format == "xdtbk/1"
    entries["manifest.json"] = json.dumps(old | {"tables": {**old["tables"], "files": 7}}).encode()
    with pytest.raises(archive.ArchiveError, match="files"):  # tronquée : dit avant d'écrire
        archive._read_archive(_rezip(entries))


def _rezip(entries: dict[str, bytes]) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as zf:
        for name, content in entries.items():
            zf.writestr(name, content)
    return out.getvalue()
