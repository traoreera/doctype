"""Le service de sauvegarde (features/backups/service.py) : produire, relire, restaurer, élaguer, ordonnancer.

On charge les VRAIS DocTypes `Backup` et `Backup Policy` du plugin `system` (leur YAML est donc éprouvé ici) et un petit `Note` pour
avoir quelque chose à restaurer. Le scellé de la phrase est celui du moteur (`Sealer`) ; les archives sont de vraies archives, avec un
scrypt bon marché (fixture) pour ne pas payer 0,8 s par run.
"""

from __future__ import annotations

import io
import zipfile
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

from tests.conftest import make_ctx
from xcore_doctype.core.errors import PermissionDenied
from xcore_doctype.core.registry import DocTypeRegistry
from xcore_doctype.core.schema import parse_definition
from xcore_doctype.document import DocumentService
from xcore_doctype.features.backups import crypto, service as backup, service
from xcore_doctype.features.files.files import LocalBlobStore
from xcore_doctype.security.context import RequestContext
from xcore_doctype.security.sealing import Sealer

SYSTEM_DOCTYPES = Path(__file__).resolve().parents[2] / "src/xcore_doctype/system_plugin_dir/doctypes"
NOTE = {
    "schema_version": 1, "name": "Note", "module": "lab",
    "fields": [{"fieldname": "title", "fieldtype": "Text", "required": True}],
}
ACME, GLOBEX = "acme", "globex"


@pytest.fixture(autouse=True)
def _cheap_kdf(monkeypatch):
    monkeypatch.setattr(crypto, "SCRYPT_N", 2**12)


class _Log:
    def info(self, msg: str, **k) -> None: ...
    error = info


class Clock:
    """Une horloge qu'un test avance à la main (le service date chaque run avec)."""

    def __init__(self, at: datetime) -> None:
        self.at = at

    def __call__(self) -> datetime:
        return self.at


@pytest.fixture
def world(db, tables, tmp_path):
    reg = DocTypeRegistry()
    reg.load_dir(SYSTEM_DOCTYPES, owner="system")
    reg.register(parse_definition(NOTE))
    store = LocalBlobStore(tmp_path / "blobs")
    docs = DocumentService(reg, db, tables, _Log(), sealer=Sealer("k" * 32), timezone=UTC)
    return docs, store


def _service(docs, store, clock) -> backup.BackupService:
    return backup.BackupService(docs, store, version="test", timezone=UTC, logger=_Log(), clock=clock)


async def _policy(docs, *, every=0, daily_at="02:30", keep_last=7, name="Chaque nuit", secret="phrase-de-test"):
    system = RequestContext.system(ACME, "test")
    return await docs.create(system, backup.POLICY, {
        "policy_name": name, "enabled": True, "every_minutes": every, "daily_at": daily_at,
        "keep_last": keep_last, "secret": secret,
    })


async def test_a_manual_run_seals_the_archive_and_records_it(world):
    docs, store = world
    system = RequestContext.system(ACME, "test")
    await docs.create(system, "Note", {"title": "Bonjour"})
    svc = _service(docs, store, Clock(datetime(2026, 12, 10, 8, 0, tzinfo=UTC)))

    created = await svc.run(system, passphrase="phrase-de-test")
    assert created["data"]["status"] == "Succès"
    assert created["data"]["size_bytes"] > 0 and created["data"]["policy"] == ""

    filename, sealed = await svc.download(system, created["name"])
    assert filename.endswith(".xdtbk") and crypto.is_archive(sealed)
    with zipfile.ZipFile(io.BytesIO(crypto.open(sealed, "phrase-de-test"))) as zf:
        assert "documents/Note.jsonl" in zf.namelist()


async def test_a_policy_run_reads_its_sealed_passphrase_and_the_archive_restores(world):
    docs, store = world
    system = RequestContext.system(ACME, "test")
    note = await docs.create(system, "Note", {"title": "À retrouver"})
    policy = await _policy(docs)
    svc = _service(docs, store, Clock(datetime(2026, 12, 10, 3, 0, tzinfo=UTC)))

    created = await svc.run(system, policy=policy["name"])
    _, sealed = await svc.download(system, created["name"])

    # `allow_foreign` : l'archive est celle d'ACME et on la reprend dans GLOBEX — le geste existe (cloner, migrer), il se DEMANDE.
    report = await svc.restore(
        RequestContext.system(GLOBEX, "test"), content=sealed, passphrase="phrase-de-test", allow_foreign=True
    )
    assert report["documents"] == 1 and report["tenant"] == GLOBEX
    restored = await docs.get(RequestContext.system(GLOBEX, "test"), "Note", note["name"])
    assert restored["data"]["title"] == "À retrouver"


async def test_a_wrong_passphrase_does_not_open_the_archive(world):
    docs, store = world
    system = RequestContext.system(ACME, "test")
    svc = _service(docs, store, Clock(datetime(2026, 12, 10, 3, 0, tzinfo=UTC)))
    created = await svc.run(system, passphrase="phrase-de-test")
    _, sealed = await svc.download(system, created["name"])
    with pytest.raises(PermissionDenied):
        # gating d'abord : un contexte sans droit n'atteint même pas le déchiffrement
        await svc.restore(make_ctx(ACME, "bob", permissions=[]), content=sealed, passphrase="mauvaise-phrase")
    from xcore_doctype.core.errors import ValidationFailed
    with pytest.raises(ValidationFailed):
        await svc.restore(system, content=sealed, passphrase="mauvaise-phrase")


async def test_scheduled_runs_a_policy_only_when_it_is_due(world):
    docs, store = world
    system = RequestContext.system(ACME, "test")
    await docs.create(system, "Note", {"title": "x"})
    await _policy(docs, daily_at="02:30")
    clock = Clock(datetime(2026, 12, 10, 1, 0, tzinfo=UTC))
    svc = _service(docs, store, clock)
    job = SimpleNamespace(tenant_id=ACME)

    assert (await svc.scheduled(job))["ran"] == 0  # avant l'heure
    clock.at = datetime(2026, 12, 10, 3, 0, tzinfo=UTC)
    assert (await svc.scheduled(job))["ran"] == 1
    clock.at = datetime(2026, 12, 10, 3, 5, tzinfo=UTC)
    assert (await svc.scheduled(job))["ran"] == 0  # déjà faite pour ce jour
    clock.at = datetime(2026, 12, 11, 3, 0, tzinfo=UTC)
    assert (await svc.scheduled(job))["ran"] == 1  # le lendemain


async def test_a_frequent_policy_waits_between_two_runs(world):
    docs, store = world
    await _policy(docs, every=60)
    clock = Clock(datetime(2026, 12, 10, 10, 0, tzinfo=UTC))
    svc = _service(docs, store, clock)
    job = SimpleNamespace(tenant_id=ACME)
    assert (await svc.scheduled(job))["ran"] == 1  # jamais lancée : due
    clock.at += timedelta(minutes=30)
    assert (await svc.scheduled(job))["ran"] == 0
    clock.at += timedelta(minutes=31)
    assert (await svc.scheduled(job))["ran"] == 1


async def test_retention_keeps_the_newest_archives_and_their_files(world):
    docs, store = world
    system = RequestContext.system(ACME, "test")
    await docs.create(system, "Note", {"title": "x"})
    policy = await _policy(docs, keep_last=2)
    clock = Clock(datetime(2026, 12, 10, 3, 0, tzinfo=UTC))
    svc = _service(docs, store, clock)

    first = await svc.run(system, policy=policy["name"])
    first_data = (await docs.get(system, backup.BACKUP, first["name"]))["data"]
    clock.at += timedelta(days=1)
    await svc.run(system, policy=policy["name"])
    clock.at += timedelta(days=1)
    await svc.run(system, policy=policy["name"])

    rows = await docs.find(system, backup.BACKUP, {"policy": policy["name"]}, order_by="created_at", descending=True)
    assert len(rows) == 2  # `keep_last` respecté
    assert first["name"] not in {r["name"] for r in rows}
    assert await store.read(first_data["blob_id"], first_data["namespace"], first_data["stored_name"]) is None


async def test_a_user_without_the_right_cannot_launch_a_run(world):
    docs, store = world
    svc = _service(docs, store, Clock(datetime(2026, 12, 10, 3, 0, tzinfo=UTC)))
    with pytest.raises(PermissionDenied):
        await svc.run(make_ctx(ACME, "bob", permissions=[]), passphrase="phrase-de-test")


# ── La sauvegarde est déposée en TÂCHE DE FOND ───────────────
# Pourquoi : une archive est un calcul de plusieurs secondes et une organisation chargée dépassait le délai d'un appel
# (`resources.timeout_seconds: 30`). Le point SENSIBLE est la phrase : un payload de tâche est écrit dans `xdt_job`, donc en
# base, et `secrets.py` promet qu'une phrase apportée par une requête n'y va jamais. Elle voyage donc sous un jeton opaque,
# la phrase restant en mémoire du processus.
class _Jobs:
    """Un service de tâches de test : il garde ce qu'on lui dépose, et sait rendre une tâche déjà active (comportement de `key`)."""

    def __init__(self) -> None:
        self.deposited: list[dict] = []
        self.active: set[str] = set()

    async def enqueue(self, tenant_id, name, payload=None, *, key=None, owner="system", delay=0.0):
        fresh = key not in self.active
        if fresh:
            self.active.add(key)
            self.deposited.append({"tenant": tenant_id, "name": name, "payload": dict(payload or {}), "key": key, "owner": owner})
        return {"id": f"job-{len(self.deposited)}", "name": name, "status": "pending", "created": fresh}


def _with_jobs(docs, store, clock) -> tuple[backup.BackupService, _Jobs]:
    svc = _service(docs, store, clock)
    svc.jobs = jobs = _Jobs()
    return svc, jobs


async def test_un_run_depose_une_tache_et_la_phrase_ne_touche_jamais_le_payload(world):
    docs, store = world
    svc, jobs = _with_jobs(docs, store, Clock(datetime(2026, 12, 10, 8, 0, tzinfo=UTC)))
    await docs.create(RequestContext.system(ACME, "test"), "Note", {"title": "Bonjour"})

    job = await svc.run_later(make_ctx(ACME, "alice", permissions=["system:backup:write"]), passphrase="phrase-de-test")
    assert job["status"] == "pending" and job["created"] is True
    (deposited,) = jobs.deposited
    payload = deposited["payload"]
    # LE point : nulle part dans le payload, sous aucune clé, la phrase n'apparaît.
    assert "phrase-de-test" not in repr(payload)
    assert payload["secret"] and payload["secret"] != "phrase-de-test"  # un jeton opaque à sa place
    assert deposited["owner"] == "alice"


async def test_la_tache_retrouve_la_phrase_et_produit_l_archive(world):
    docs, store = world
    svc, jobs = _with_jobs(docs, store, Clock(datetime(2026, 12, 10, 8, 0, tzinfo=UTC)))
    system = RequestContext.system(ACME, "test")
    await docs.create(system, "Note", {"title": "Bonjour"})

    await svc.run_later(make_ctx(ACME, "alice", permissions=["system:backup:write"]), passphrase="phrase-de-test")
    payload = jobs.deposited[0]["payload"]
    done = await svc.queued(SimpleNamespace(tenant_id=ACME, payload=payload))

    created = await docs.get(system, backup.BACKUP, done["backup"])
    assert created["data"]["status"] == "Succès"
    _, sealed = await svc.download(system, done["backup"])
    assert crypto.is_archive(sealed) and crypto.open(sealed, "phrase-de-test")


async def test_un_redemarrage_perd_la_phrase_et_la_tache_le_dit(world):
    """Conséquence ASSUMÉE du choix de ne pas écrire la phrase : la tâche refuse clairement au lieu de sceller avec autre chose."""
    from xcore_doctype.core.errors import ValidationFailed

    docs, store = world
    svc, jobs = _with_jobs(docs, store, Clock(datetime(2026, 12, 10, 8, 0, tzinfo=UTC)))
    await docs.create(RequestContext.system(ACME, "test"), "Note", {"title": "Bonjour"})
    await svc.run_later(make_ctx(ACME, "alice", permissions=["system:backup:write"]), passphrase="phrase-de-test")
    payload = jobs.deposited[0]["payload"]

    autre_processus, _ = _with_jobs(docs, store, Clock(datetime(2026, 12, 10, 8, 0, tzinfo=UTC)))
    with pytest.raises(ValidationFailed) as refused:
        await autre_processus.queued(SimpleNamespace(tenant_id=ACME, payload=payload))
    assert refused.value.code == "backup_secret_lost"


async def test_une_sauvegarde_deja_en_cours_n_en_lance_pas_une_seconde(world):
    """Deux archives simultanées de la même organisation ne font que doubler le travail et le pic mémoire."""
    docs, store = world
    svc, jobs = _with_jobs(docs, store, Clock(datetime(2026, 12, 10, 8, 0, tzinfo=UTC)))
    ctx = make_ctx(ACME, "alice", permissions=["system:backup:write"])

    first = await svc.run_later(ctx, passphrase="phrase-de-test")
    second = await svc.run_later(ctx, passphrase="une-autre-phrase")
    assert first["created"] is True and second["created"] is False
    assert len(jobs.deposited) == 1
    # La phrase inutilisée ne reste pas en mémoire : seule celle de la tâche réellement déposée est gardée.
    assert len(svc._pending) == 1


async def test_deposer_une_sauvegarde_demande_le_droit_d_en_creer_une(world):
    docs, store = world
    svc, jobs = _with_jobs(docs, store, Clock(datetime(2026, 12, 10, 8, 0, tzinfo=UTC)))
    with pytest.raises(PermissionDenied):
        await svc.run_later(make_ctx(ACME, "bob", permissions=[]), passphrase="phrase-de-test")
    assert jobs.deposited == []  # rien n'est déposé, et aucune phrase n'est retenue
    assert svc._pending == {}


class Strict:
    """Le stockage livré, tel qu'une vraie installation le règle : ni `.xdtbk`, ni fichier de plus de 10 Mo (ici, 1 Ko)."""

    def __init__(self, inner, limit=1024):
        self.inner, self.limit, self.kept, self.refuse_after = inner, limit, {}, None

    async def save(self, content, filename, namespace):
        if not filename.endswith((".zip", ".pdf")):
            raise ValueError(f"extension not allowed: {filename}")
        if len(content) > self.limit:
            raise ValueError("file too large")
        if self.refuse_after is not None and len(self.kept) >= self.refuse_after:
            raise OSError("disque plein")
        blob = await self.inner.save(content, filename, namespace)
        self.kept[blob.stored_name] = filename
        return blob

    async def read(self, blob_id, namespace, stored_name=None):
        return await self.inner.read(blob_id, namespace, stored_name)

    async def delete(self, blob_id, namespace, stored_name=None):
        self.kept.pop(stored_name, None)
        return await self.inner.delete(blob_id, namespace, stored_name)


async def test_a_backup_fits_a_storage_that_refuses_its_extension_and_its_size(world, monkeypatch):
    """Vu sur une vraie installation : aucune sauvegarde n'aboutissait, le stockage refusait le fichier."""
    monkeypatch.setattr(service, "PART_BYTES", 700)
    docs, store = world
    strict = Strict(store)
    system = RequestContext.system(ACME, "test")
    names = [(await docs.create(system, "Note", {"title": f"note {i} " + "xyz"[i % 3] * i}))["name"] for i in range(30)]
    svc = _service(docs, strict, Clock(datetime(2026, 12, 10, 8, 0, tzinfo=UTC)))
    created = await svc.run(system, passphrase="phrase-de-test")
    assert len(created["data"]["parts"]) == len(strict.kept) > 2
    assert sorted(strict.kept.values())[0].endswith(".xdtbk.001.zip")
    _, sealed = await svc.download(system, created["name"])
    assert len(sealed) == created["data"]["size_bytes"]
    await svc.restore(RequestContext.system(GLOBEX, "test"), content=sealed, passphrase="phrase-de-test", allow_foreign=True)
    assert {d["name"] for d in await docs.find(RequestContext.system(GLOBEX, "test"), "Note", None)} == set(names)
    await svc.purge(system, created["name"])
    assert not strict.kept  # tous les morceaux partent, pas seulement le premier


async def test_a_backup_cut_short_leaves_nothing_behind(world, monkeypatch):
    monkeypatch.setattr(service, "PART_BYTES", 700)
    docs, store = world
    strict = Strict(store)
    system = RequestContext.system(ACME, "test")
    for i in range(30):
        await docs.create(system, "Note", {"title": f"note {i} " + "xyz"[i % 3] * i})
    strict.refuse_after = 2
    svc = _service(docs, strict, Clock(datetime(2026, 12, 10, 8, 0, tzinfo=UTC)))
    with pytest.raises(OSError):
        await svc.run(system, passphrase="phrase-de-test")
    assert not strict.kept
    (failed,) = await docs.find(system, "Backup", None)
    assert failed["data"]["status"] == "Échec" and "disque plein" in failed["data"]["error"]


async def test_a_backup_made_before_the_parts_still_downloads(world):
    docs, store = world
    system = RequestContext.system(ACME, "test")
    sealed = crypto.seal(b"ancienne", "phrase-de-test")
    blob = await store.save(sealed, "backup.xdtbk", f"backups/{ACME}")
    old = await docs.create(system, "Backup", {"status": "Succès", "blob_id": blob.file_id, "stored_name": blob.stored_name, "namespace": f"backups/{ACME}"})
    assert (await _service(docs, store, Clock(datetime(2026, 12, 10, tzinfo=UTC))).download(system, old["name"]))[1] == sealed
