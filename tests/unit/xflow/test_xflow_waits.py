"""Les attentes durables d'xflow (vendor/adaptations/xflow, process/automatisations.md).

Ce que ces tests défendent, avec un vrai dépôt SQLite et le vrai travailleur : une attente n'occupe personne ; un arrêt du serveur, propre ou brutal,
ne perd ni n'annule rien ; la reprise ne refait pas ce qui est fait, même au milieu d'une boucle ou d'une branche ; et une annulation arrête.
"""

from __future__ import annotations

import asyncio
import copy
import hashlib
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import select, text, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from tests.conftest import PG_URL
from xcore_doctype.platform.xflow.src import main as xflow
from xcore_doctype.platform.xflow.src.repositories import WorkflowStore
from xcore_doctype.platform.xflow.src.repositories.models import Base, FlowRunRecord
from xcore_doctype.platform.xflow.src.runtime.engine import WorkflowEngine
from xcore_doctype.platform.xflow.src.schemas import WorkflowDefinition, WorkflowStatus
from xcore_doctype.platform.xflow.src.workers import LocalQueue

DAY = 86400


class Db:
    def __init__(self, where):
        url, more = (where, {}) if str(where).startswith("postgresql") else (f"sqlite+aiosqlite:///{where}", {"timeout": 30})
        self.engine = create_async_engine(url, connect_args=more)
        self.session = async_sessionmaker(self.engine, class_=AsyncSession, expire_on_commit=False)


class Server(xflow.Plugin):
    """Le plugin, sans son hôte : la base, la file, le moteur et le travailleur. `calls` : ce que les étapes ont vraiment fait."""

    def __init__(self, db):  # noqa: D107 - pas de super() : TrustedBase demande un hôte
        async def caller(plugin, action, payload, **kw):
            if plugin == "auth":
                return {"status": "ok", "permissions": []}
            self.inside.set()
            await asyncio.sleep(self.slow)
            self.calls.append(payload.get("what"))
            return {"status": "ok", "echo": payload.get("what")}

        async def emit(name, data):
            self.events.append((name, data["run_id"]))

        self.db, self.calls, self.events, self.slow = db, [], [], 0.0
        self.inside = asyncio.Event()  # une étape est en train de se faire : plus rien ne s'écrit avant qu'elle finisse
        self._ctx = SimpleNamespace(caller=caller, events=SimpleNamespace(emit=emit), name="xflow")
        self._has_redis, self._queue_client, self._scheduler = False, LocalQueue(), None
        self._store = WorkflowStore(db, None)
        self._engine = WorkflowEngine(self)
        self._engine._store = self._store
        self._registry = SimpleNamespace(get=lambda tenant, name: self._store.get_definition(tenant, name))

    ctx = property(lambda self: self._ctx)

    async def start(self):
        await self._resume_crashed_runs()
        self._worker_task = asyncio.create_task(self._worker_loop())
        return self

    async def kill(self):
        """Une coupure de courant : rien ne s'enregistre."""
        self._store.save_run = lambda run: asyncio.sleep(0, run)
        self._worker_task.cancel()
        await asyncio.wait([self._worker_task])

    async def trigger(self, name, tenant="acme", payload=None):
        return (await self._trigger(tenant, name, payload or {}, {"sub": "alice"}, "manual"))["run_id"]

    async def until(self, run_id, *status, within=5.0):
        end = asyncio.get_running_loop().time() + within
        while asyncio.get_running_loop().time() < end:
            run = await self._store.get_run(run_id)
            if run.status.value in status:
                return run
            await asyncio.sleep(0.02)
        pytest.fail(f"{run.status.value} au lieu de {status} ; fait : {self.calls}, erreur : {run.error}")


@pytest.fixture(autouse=True)
def quick(monkeypatch):
    monkeypatch.setattr(xflow, "WAKE_EVERY", 0.02)
    real = asyncio.sleep
    monkeypatch.setattr(xflow.asyncio, "sleep", lambda s, *a: real(min(s, 0.02), *a) if s == 0.5 else real(s, *a))


@pytest.fixture(params=["sqlite", pytest.param("postgres", marks=pytest.mark.skipif(not PG_URL, reason="PostgreSQL absent"))])
async def db(request, tmp_path):
    db = Db(PG_URL if request.param == "postgres" else tmp_path / "xflow.db")
    async with db.engine.begin() as c:
        await c.run_sync(Base.metadata.drop_all)
        await c.run_sync(Base.metadata.create_all)
    yield db
    async with db.engine.begin() as c:
        await c.run_sync(Base.metadata.drop_all)
    await db.engine.dispose()


@pytest.fixture
async def servers(db):
    made = []

    async def make():
        made.append(await Server(db).start())
        return made[-1]

    yield make
    for s in made:
        s._worker_task.cancel()
        await asyncio.wait([s._worker_task])


def do(name, then=None, what=None):
    return {"id": name, "type": "action", "plugin": "p", "action": "faire", "payload": {"what": what or name}, "on_success": then}


def wait(name, then, seconds=2 * DAY):
    return {"id": name, "type": "wait", "delay_seconds": seconds, "on_success": then}


async def deploy(server, *steps, name="relance", tenant="acme", start=None, **more):
    d = WorkflowDefinition.model_validate({"name": name, "trigger": {"type": "manual"}, "steps": list(steps), **more})
    await server._store.save_definition(tenant, d)


async def later(db, **by):
    """Le temps passe : les reprises prévues se rapprochent d'autant, l'échéance notée dans le run aussi."""
    async with db.session() as s:
        for record in (await s.execute(select(FlowRunRecord).where(FlowRunRecord.status == "waiting"))).scalars().all():
            context = copy.deepcopy(record.context)
            for state in context["_progress"].values():
                if "until" in state:
                    state["until"] = (datetime.fromisoformat(state["until"]) - timedelta(**by)).isoformat()
            await s.execute(update(FlowRunRecord).where(FlowRunRecord.run_id == record.run_id).values(context=context, resume_at=record.resume_at - timedelta(**by)))
        await s.commit()


# ── Attendre n'occupe personne ────────────────────────────────
async def test_a_two_day_wait_does_not_stop_the_other_automations(db, servers):
    """Un seul travailleur sert toutes les organisations : une attente y dormait, et tout s'arrêtait avec elle."""
    s = await servers()
    await deploy(s, do("avant", "attendre"), wait("attendre", "apres"), do("apres"))
    await deploy(s, do("vite"), name="autre", tenant="globex")
    first = await s.trigger("relance")
    run = await s.until(first, "waiting")
    assert timedelta(days=1.9) < run.resume_at.replace(tzinfo=UTC) - datetime.now(UTC) < timedelta(days=2.1)
    # L'autre automatisation n'attend pas les deux jours : c'est ce qu'on prouve. La borne est large exprès — 2 s échouaient sur une
    # machine chargée sans que rien ne soit cassé, et trente secondes distinguent toujours « tout de suite » de « après-demain ».
    await s.until(await s.trigger("autre", tenant="globex"), "success", within=30)
    assert s.calls == ["avant", "vite"]


async def test_it_resumes_when_the_time_comes_and_does_nothing_twice(db, servers):
    s = await servers()
    await deploy(s, do("avant", "attendre"), wait("attendre", "apres"), do("apres", what="{{ steps.avant.result.echo }} puis"))
    run = await s.trigger("relance")
    await s.until(run, "waiting")
    await later(db, days=1)
    await asyncio.sleep(0.2)
    assert s.calls == ["avant"]
    await later(db, days=1)
    done = await s.until(run, "success")
    assert s.calls == ["avant", "avant puis"]  # l'étape d'après lit toujours le résultat de celle d'avant
    assert done.resume_at is None and "_progress" not in done.context
    assert [e for e, _ in s.events if e in ("workflow.started", "workflow.resumed")] == ["workflow.started", "workflow.resumed"]


async def test_a_very_short_wait_stays_where_it_is(db, servers):
    s = await servers()
    await deploy(s, do("a", "w"), wait("w", "b", 0.1), do("b"))
    await s.until(await s.trigger("relance"), "success")
    assert s.calls == ["a", "b"] and not any(e == "workflow.waiting" for e, _ in s.events)


# ── Un redémarrage ────────────────────────────────────────────
@pytest.mark.parametrize("brutal", [False, True], ids=["propre", "coupure"])
async def test_a_wait_survives_a_restart_and_ends_at_the_time_planned(db, servers, brutal):
    s = await servers()
    await deploy(s, do("avant", "attendre"), wait("attendre", "apres"), do("apres"))
    run = await s.trigger("relance")
    planned = (await s.until(run, "waiting")).resume_at
    await (s.kill() if brutal else s.on_unload())
    t = await servers()
    await asyncio.sleep(0.2)
    assert (await t._store.get_run(run)).resume_at == planned and t.calls == []  # elle ne recommence pas
    await later(db, days=2)
    await t.until(run, "success")
    assert t.calls == ["apres"]


async def test_a_clean_stop_lets_the_step_finish_and_the_rest_follows_at_the_next_start(db, servers):
    s = await servers()
    s.slow = 0.3
    await deploy(s, do("un", "deux"), do("deux", "trois"), do("trois"))
    run, queued = await s.trigger("relance"), await s.trigger("relance")
    await s.until(run, "running")
    await asyncio.sleep(0.1)
    await s.on_unload()
    assert s.calls == ["un"]  # finie, pas coupée
    t = await servers()
    await t.until(run, "success")
    await t.until(queued, "success")  # celui qui attendait son tour n'est pas perdu non plus
    assert sorted(t.calls) == sorted(["deux", "trois", "un", "deux", "trois"])


async def test_a_step_too_long_for_the_stop_is_cut_and_done_again_at_the_next_start(db, servers, monkeypatch):
    """Coupée, l'étape a pu aboutir : elle se refait quand même. Perdue ou « annulée », personne n'aurait su qu'elle manquait."""
    monkeypatch.setattr(xflow, "STOP_WAIT", 0.05)
    s = await servers()
    s.slow = 30
    await deploy(s, do("longue", "suite"), do("suite"))
    run = await s.trigger("relance")
    await s.until(run, "running")
    await asyncio.sleep(0.1)
    await s.on_unload()
    assert (await s._store.get_run(run)).status == WorkflowStatus.PENDING
    t = await servers()
    await t.until(run, "success")
    assert t.calls == ["longue", "suite"]


async def test_after_a_power_cut_only_the_step_that_was_cut_is_done_again(db, servers):
    s = await servers()
    await deploy(s, do("un", "deux"), do("deux", "trois"), do("trois"))
    run = await s.trigger("relance")
    while "un" not in s.calls:
        await asyncio.sleep(0.005)
    s.slow = 5
    await asyncio.sleep(0.3)
    await s.kill()
    t = await servers()
    await t.until(run, "success")
    assert t.calls == ["deux", "trois"]


# ── Au milieu d'une boucle, d'une branche ─────────────────────
@pytest.mark.parametrize("parallel", [False, True], ids=["un par un", "ensemble"])
async def test_a_wait_inside_a_loop_resumes_at_its_item(db, servers, parallel):
    s = await servers()
    await deploy(s, {"id": "boucle", "type": "foreach", "items": "{{ trigger.clients }}", "steps": ["ecrire"], "parallel": parallel, "on_success": "fin"},
                 do("ecrire", "attendre", "écrire à {{ loop_item }}"), wait("attendre", "rappeler"), do("rappeler", None, "rappeler {{ loop_item }}"), do("fin"))
    run = await s.trigger("relance", payload={"clients": ["Awa", "Bob"]})
    await s.until(run, "waiting")
    assert sorted(s.calls) == (["écrire à Awa", "écrire à Bob"] if parallel else ["écrire à Awa"])
    await s.on_unload()
    await later(db, days=2)
    t = await servers()
    if not parallel:  # Bob ne commence qu'après Awa, et attend à son tour
        while "écrire à Bob" not in t.calls:
            await asyncio.sleep(0.02)
        await t.until(run, "waiting")
        assert t.calls == ["rappeler Awa", "écrire à Bob"]
        await later(db, days=2)
    await t.until(run, "success")
    assert sorted(s.calls + t.calls) == sorted(["écrire à Awa", "écrire à Bob", "rappeler Awa", "rappeler Bob", "fin"])


async def test_a_branch_that_waits_does_not_make_the_other_run_again(db, servers):
    s = await servers()
    await deploy(s, {"id": "ensemble", "type": "parallel", "branches": [["a"], ["w"]], "on_success": "fin"}, do("a"), wait("w", "b"), do("b"), do("fin"))
    run = await s.trigger("relance")
    await s.until(run, "waiting")
    await later(db, days=2)
    await s.until(run, "success")
    assert s.calls == ["a", "b", "fin"]


async def test_a_choice_made_before_the_wait_is_not_made_again(db, servers):
    """L'expression se rejugerait sur des données qui ont changé pendant l'attente, et le run changerait de chemin en route."""
    s = await servers()
    await deploy(s, {"id": "choix", "type": "switch", "expression": "{{ trigger.ville }}", "cases": {"Ouaga": "w"}, "default": "non"},
                 wait("w", "oui"), do("oui"), do("non"))
    run = await s.trigger("relance", payload={"ville": "Ouaga"})
    await s.until(run, "waiting")
    async with db.session() as session:
        await session.execute(text("UPDATE xflow_runs SET trigger_data = '{\"ville\": \"Bobo\"}'"))
        await session.commit()
    await later(db, days=2)
    await s.until(run, "success")
    assert s.calls == ["oui"]


# ── Ce qui change pendant l'attente ───────────────────────────
async def test_a_run_keeps_the_definition_it_started_with(db, servers):
    s = await servers()
    await deploy(s, wait("w", "ancienne"), do("ancienne"))
    run = await s.trigger("relance")
    await s.until(run, "waiting")
    await deploy(s, wait("w", "nouvelle"), do("nouvelle"))  # même numéro de version, comme le Desk
    await later(db, days=2)
    await s.until(run, "success")
    again = await s.trigger("relance")
    await s.until(again, "waiting")
    await later(db, days=2)
    await s.until(again, "success")
    assert s.calls == ["ancienne", "nouvelle"]


async def test_a_cancelled_wait_never_resumes_and_a_running_one_stops(db, servers):
    s = await servers()
    await deploy(s, wait("w", "apres"), do("apres"))
    run = await s.trigger("relance")
    await s.until(run, "waiting")
    assert await s._engine.cancel_run(run)
    await asyncio.sleep(0.2)
    assert (await s._store.get_run(run)).status == WorkflowStatus.CANCELLED and s.calls == []

    s.slow = 0.2
    await deploy(s, do("un", "deux"), do("deux"), name="longue")
    long = await s.trigger("longue")
    await s.until(long, "running")
    await asyncio.sleep(0.05)
    assert await s._engine.cancel_run(long)
    await asyncio.sleep(0.6)
    assert (await s._store.get_run(long)).status == WorkflowStatus.CANCELLED and s.calls == ["un"]
    assert not await s._engine.cancel_run(await _finished(s))


async def _finished(s):
    await deploy(s, do("z"), name="finie")
    run = await s.trigger("finie")
    await s.until(run, "success")
    return run


async def test_two_servers_resume_a_run_once(db, servers):
    s = await servers()
    await deploy(s, wait("w", "apres"), do("apres"))
    runs = [await s.trigger("relance") for _ in range(8)]
    for run in runs:
        await s.until(run, "waiting")
    t = await servers()
    await later(db, days=2)
    for run in runs:
        await s.until(run, "success")
    assert len(s.calls + t.calls) == 8


async def test_with_redis_a_run_another_server_is_doing_is_left_to_it(db, servers):
    s = await servers()
    await deploy(s, do("un"))
    s.slow = 30
    run = await s.trigger("relance")
    await asyncio.wait_for(s.inside.wait(), 5)
    other = Server(db)
    other._has_redis = True
    await other._resume_crashed_runs()
    assert await other._queue_client.rpop(xflow.XFLOW_QUEUE) is None  # il vient d'écrire : il est vivant
    async with db.session() as session:
        await session.execute(update(FlowRunRecord).values(touched_at=datetime.now(UTC) - timedelta(hours=1)))
        await session.commit()
    await other._resume_crashed_runs()
    assert run in await other._queue_client.rpop(xflow.XFLOW_QUEUE)


async def test_what_the_screen_reads_has_no_engine_memory(db, servers):
    s = await servers()
    await deploy(s, wait("w", "apres"), do("apres"))
    run = await s.trigger("relance")
    await s.until(run, "waiting")
    [shown] = (await s.ipc_list_runs({"tenant_id": "acme"}))["runs"]
    assert shown["status"] == "waiting" and shown["resume_at"] and "_progress" not in shown["context"]


async def test_a_database_from_before_gains_its_columns_and_its_runs_go_on(tmp_path, monkeypatch):
    """Une installation existante : ses exécutions n'ont ni heure de reprise, ni dernière écriture."""
    monkeypatch.setenv("MODE", "production")  # une migration en échec y refuse le démarrage
    old = Db(tmp_path / "ancienne.db")
    try:
        async with old.engine.begin() as c:
            await c.run_sync(Base.metadata.create_all)
            await c.execute(text("DROP INDEX ix_xflow_runs_resume_at"))
            for column in ("resume_at", "touched_at"):
                await c.execute(text(f"ALTER TABLE xflow_runs DROP COLUMN {column}"))
            await c.execute(text("CREATE TABLE alembic_version_xflows (version_num VARCHAR(32) NOT NULL PRIMARY KEY)"))
            await c.execute(text("INSERT INTO alembic_version_xflows VALUES ('c7a1e5d2f904')"))
            await c.execute(text("INSERT INTO xflow_runs (run_id, tenant_id, status, trigger_type, trigger_data, context, created_at) "
                                 "VALUES ('vieux', 'acme', 'running', 'manual', '{}', '{}', '2026-12-01 00:00:00')"))
        for _ in range(2):  # et rejouée sans dommage
            await xflow.Plugin._initialize_tables(SimpleNamespace(), old)
        s = await Server(old).start()
        run = await s.until("vieux", "failed")
        assert "n'existe plus" in run.error  # son automatisation a disparu : elle le dit, au lieu de rester « en cours » pour toujours
        await s.on_unload()
    finally:
        await old.engine.dispose()


# ── L'amont ───────────────────────────────────────────────────
PINNED = {
    "src/runtime/engine.py": "9bc5f99f60309684",
    "src/main.py": "ecd183b304a31cdb",
    "src/repositories/workflow.py": "9ad2d2201ed4b99f",
}


@pytest.mark.parametrize("name", PINNED)
def test_the_upstream_file_under_an_adapted_copy_has_not_moved(name):
    """Une copie entière cache ce que l'amont corrige. S'il change, reporter le changement dans `vendor/adaptations/xflow`, puis cette empreinte."""
    upstream = Path(__file__).resolve().parents[3] / "vendor" / "xflow" / name
    if not upstream.is_file():
        pytest.skip("sous-module vendor/xflow absent")
    assert hashlib.sha256(upstream.read_bytes()).hexdigest()[:16] == PINNED[name]
