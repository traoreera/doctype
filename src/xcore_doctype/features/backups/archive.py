"""Le contenu d'une archive de sauvegarde : un zip de JSONL et de blobs (process/sauvegarde.md §1-§2).

Ce module ne chiffre rien (c'est `crypto.py`) et ne connaît ni les droits ni les utilisateurs : il prend les lignes BRUTES d'un
tenant (via `Query`, donc SQL parameterisé, jamais un objet `Table`) et les range dans un zip :

    manifest.json            format, date, tenant, version du moteur, nombre de lignes par table et par DocType
    documents/<Type>.jsonl   une ligne = une ligne de `xdt_document`
    system/<table>.jsonl     une ligne = une ligne d'une table système (historique, fichiers, tâches…)
    blobs/<namespace>/<nom>  le contenu de chaque fichier cité par `xdt_file`

La restauration est une INSERTION DIRECTE (spec §6) : on remplit une organisation VIERGE avec ce que l'archive contient, sans
repaser par `DocumentService` (un document ancien qui ne valide plus ne doit pas bloquer une reprise après sinistre). Les blobs
sont écrits AVANT les lignes `xdt_file`, et l'identifiant du fichier (`xdt_file.id`, celui que les documents citent) est conservé
tandis que l'objet de stockage, lui, est ré-enregistré sous l'espace de noms du tenant d'arrivée.

Deux DocTypes sont EXCLUS du dump : `Backup` et `Backup Policy`. Une sauvegarde de leurs propres lignes pointerait vers des
archives qui ne sont pas embarquées : restaurées, ces lignes seraient cassées. L'écran les recrée.
"""

from __future__ import annotations

import io
import json
import re
import zipfile
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from xcore_doctype.store.q_backup import BACKUP_TABLES

from . import offload

FORMAT = "xdtbk/2"  # /2 : les clés d'API. Un moteur plus ancien les ignorerait en silence, il refuse donc l'archive
READABLE = frozenset({"xdtbk/1", FORMAT})
MANIFEST = "manifest.json"
DOCUMENTS_DIR = "documents"
SYSTEM_DIR = "system"
BLOBS_DIR = "blobs"

# Les types de la sauvegarde elle-même : leurs archives ne sont pas dans l'archive (voir le docstring).
EXCLUDED_DOCTYPES = frozenset({"Backup", "Backup Policy"})

# Leurs tâches non plus : reprise, la sauvegarde « en cours » au moment de la copie se relancerait, sans la phrase qu'elle n'a plus.
EXCLUDED_JOBS = frozenset({"system.backup", "system.backup_now"})
_ACTIVE_JOBS = frozenset({"pending", "running"})

# Un nom de fichier de zip n'a pas besoin d'être le DocType : chaque ligne porte déjà son `doctype`. On le rend lisible et sûr.
_SAFE_NAME = re.compile(r"[^A-Za-z0-9._-]+")

# L'espace de noms d'un fichier de champ, tel que `FileService` le construit. Un blob restauré dans une AUTRE organisation doit
# vivre sous SON espace, sinon `FileService.read` ne le trouverait pas (l'ancien espace cite le tenant d'origine).
FILE_NAMESPACE = "xcore-doctype/{tenant}/{doctype}"


class ArchiveError(Exception):
    """Une archive n'a pas pu être construite, ou ne peut pas être restaurée (manifest inconnu, blob manquant, cible occupée)."""


class ForeignArchive(ArchiveError):
    """L'archive est celle d'une AUTRE organisation. Distincte parce que ce n'est pas une archive abîmée : c'est un geste à confirmer."""


def _safe_name(name: str) -> str:
    return _SAFE_NAME.sub("_", name.strip()) or "_"


def _blob_path(namespace: str, stored_name: str) -> str:
    # Les deux valeurs viennent de la base (construites par le moteur), jamais d'un client : on ne les nettoie pas, sinon la
    # restauration ne retrouverait plus l'entrée qu'elle a écrite. On n'extrait jamais sur disque : un nom de zip n'est qu'une clé.
    return f"{BLOBS_DIR}/{namespace}/{stored_name}"


def _jsonl(rows: list[dict[str, Any]]) -> str:
    # Les clés gardent l'ordre de la base : une reprise rend ce qui était écrit, pas un équivalent.
    return "".join(json.dumps(row, ensure_ascii=False, separators=(",", ":")) + "\n" for row in rows)


def _read_jsonl(raw: bytes) -> list[dict[str, Any]]:
    rows = []
    for line in raw.decode("utf-8").splitlines():
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except ValueError:
            raise ArchiveError("une ligne de l'archive n'est pas du JSON") from None
        if not isinstance(row, dict):
            raise ArchiveError("une ligne de l'archive n'est pas un objet")
        rows.append(row)
    return rows


@dataclass(frozen=True, slots=True)
class Manifest:
    """Ce que l'archive annonce d'elle-même, lu et vérifié AVANT toute écriture."""

    created: str
    tenant: str
    engine_version: str
    documents: dict[str, int] = field(default_factory=dict)  # DocType → nombre de lignes
    tables: dict[str, int] = field(default_factory=dict)  # table logique → nombre de lignes
    blobs: int = 0
    format: str = FORMAT

    def to_json(self) -> str:
        return json.dumps(
            {
                "format": self.format,
                "created": self.created,
                "tenant": self.tenant,
                "engine_version": self.engine_version,
                "documents": self.documents,
                "tables": self.tables,
                "blobs": self.blobs,
            },
            ensure_ascii=False,
            sort_keys=True,
            indent=2,
        )

    @classmethod
    def from_json(cls, raw: str) -> Manifest:
        try:
            data = json.loads(raw)
        except ValueError:
            raise ArchiveError("manifest.json illisible") from None
        if not isinstance(data, dict):
            raise ArchiveError("manifest.json invalide")
        known = data.get("format")
        if known not in READABLE:
            raise ArchiveError(f"format d'archive inconnu : {known!r} (attendu {FORMAT!r})")
        return cls(
            created=_text(data, "created"),
            tenant=_text(data, "tenant"),
            engine_version=_text(data, "engine_version", default=""),
            documents=_counts(data, "documents"),
            tables=_counts(data, "tables"),
            blobs=_int(data, "blobs"),
            format=known,
        )


def _text(data: dict[str, Any], key: str, *, default: str | None = None) -> str:
    value = data.get(key, default)
    if not isinstance(value, str):
        raise ArchiveError(f"manifest.json : {key!r} manquant ou invalide")
    return value


def _int(data: dict[str, Any], key: str) -> int:
    value = data.get(key, 0)
    if not isinstance(value, int) or isinstance(value, bool) or value < 0:
        raise ArchiveError(f"manifest.json : {key!r} doit être un entier positif")
    return value


def _counts(data: dict[str, Any], key: str) -> dict[str, int]:
    value = data.get(key, {})
    if not isinstance(value, dict):
        raise ArchiveError(f"manifest.json : {key!r} doit être un objet")
    out: dict[str, int] = {}
    for name, count in value.items():
        if not isinstance(name, str) or not isinstance(count, int) or isinstance(count, bool) or count < 0:
            raise ArchiveError(f"manifest.json : {key!r} contient une entrée invalide")
        out[name] = count
    return out


@dataclass(frozen=True, slots=True)
class RestoreReport:
    tenant: str
    documents: int
    files: int
    tables: dict[str, int]
    left_out: dict[str, int] = field(default_factory=dict)  # ce qu'on n'a PAS repris d'une autre organisation, et combien

    def as_dict(self) -> dict[str, Any]:
        return {
            "tenant": self.tenant, "documents": self.documents, "files": self.files, "tables": dict(self.tables), "left_out": dict(self.left_out),
        }


# ── Construction ─────────────────────────────────────────────
async def build_archive(q: Any, store: Any, tenant: str, *, engine_version: str, now: datetime | None = None) -> bytes:
    """Le zip EN CLAIR de l'organisation du `Query` : documents, tables système et blobs référencés. À sceller ensuite."""
    created = (now or datetime.now(UTC)).isoformat()
    grouped = await q.dump_documents_by_doctype()
    documents = {doctype: rows for doctype, rows in grouped.items() if doctype not in EXCLUDED_DOCTYPES}
    system: dict[str, list[dict[str, Any]]] = {name: await q.dump_table(name) for name in BACKUP_TABLES}
    # Une archive élaguée passe par une suppression directe, sans corbeille ni historique ; une ligne `Backup` supprimée par l'API,
    # elle, en laisserait. Les tables sont filtrées par TYPE, sinon l'archive d'une organisation porterait des lignes qui
    # parlent de documents qu'elle ne contient pas.
    for name, rows in system.items():
        system[name] = [row for row in rows if row.get("doctype") not in EXCLUDED_DOCTYPES]
    system["jobs"] = [row for row in system["jobs"] if row["name"] not in EXCLUDED_JOBS]
    files_rows = system.get("files", [])
    blobs: dict[tuple[str, str], bytes] = {}
    for row in files_rows:
        content = await store.read(row["blob_id"], row["namespace"], row["stored_name"])
        if content is None:
            raise ArchiveError(
                f"fichier absent du stockage : {row.get('filename')!r} ({row.get('id')}) — la sauvegarde serait incomplète"
            )
        blobs[(row["namespace"], row["stored_name"])] = content

    manifest = Manifest(
        created=created,
        tenant=tenant,
        engine_version=engine_version,
        documents={doctype: len(rows) for doctype, rows in documents.items()},
        tables={name: len(rows) for name, rows in system.items()},
        blobs=len(blobs),
    )
    # Le zip est un calcul PUR et LONG (zlib sur tout ce que l'organisation a écrit) : il quitte la boucle d'événements.
    return await offload.in_thread(_zip, manifest, documents, system, blobs)


def _document_entries(doctypes: Iterable[str]) -> dict[str, str]:
    """Un nom d'entrée de zip par DocType, SANS collision possible.

    `_safe_name` remplace l'espace par un souligné, et un nom de DocType admet les DEUX (`^[A-Za-z][A-Za-z0-9 _-]{0,62}$`) :
    « Sales Invoice » et « Sales_Invoice » tombaient donc sur la même entrée. `zipfile` écrit alors les deux sans broncher (un
    simple `UserWarning`), mais la lecture n'en rend qu'UNE — l'archive se construisait « avec succès » et ne se restaurait
    plus, ce qu'on ne découvrait que le jour du sinistre. Le nom n'est que de la lisibilité (chaque ligne porte son `doctype`,
    et `_read_documents` regroupe là-dessus), donc on DÉSAMBIGUÏSE par un suffixe plutôt que de refuser la sauvegarde : une
    organisation ne doit pas devenir insauvegardable à cause d'un nom de type. L'ordre trié rend le résultat déterministe.
    """
    taken: set[str] = set()
    entries: dict[str, str] = {}
    for doctype in sorted(doctypes):
        base = _safe_name(doctype)
        entry, nth = base, 1
        while entry in taken:
            nth += 1
            entry = f"{base}-{nth}"
        taken.add(entry)
        entries[doctype] = entry
    return entries


def _zip(
    manifest: Manifest,
    documents: dict[str, list[dict[str, Any]]],
    system: dict[str, list[dict[str, Any]]],
    blobs: dict[tuple[str, str], bytes],
) -> bytes:
    """Le zip en clair. PUR (aucune entrée-sortie) : c'est ce qui permet de le calculer dans un fil."""
    buffer = io.BytesIO()
    written: set[str] = set()

    def write(path: str, data: str | bytes) -> None:
        # Une entrée en double est écrite par `zipfile` et perdue à la lecture (`namelist` en garde deux, `read` n'en rend
        # qu'une) : on refuse ici, pour TOUTES les entrées, plutôt que de produire une archive irrestaurable.
        if path in written:
            raise ArchiveError(f"deux entrées de l'archive portent le même nom : {path}")
        written.add(path)
        zf.writestr(path, data)

    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as zf:
        write(MANIFEST, manifest.to_json())
        entries = _document_entries(documents)
        for doctype, rows in sorted(documents.items()):
            if rows:
                write(f"{DOCUMENTS_DIR}/{entries[doctype]}.jsonl", _jsonl(rows))
        for name, rows in system.items():
            if rows:
                write(f"{SYSTEM_DIR}/{name}.jsonl", _jsonl(rows))
        for (namespace, stored_name), content in blobs.items():
            write(_blob_path(namespace, stored_name), content)
    return buffer.getvalue()


# ── Restauration ─────────────────────────────────────────────
@dataclass(frozen=True, slots=True)
class _Bundle:
    """Ce qu'une archive contient, LU et VÉRIFIÉ, avant la moindre écriture."""

    manifest: Manifest
    documents: dict[str, list[dict[str, Any]]]
    system: dict[str, list[dict[str, Any]]]
    blob_bytes: dict[tuple[str, str], bytes]


def _read_archive(archive: bytes) -> _Bundle:
    """Décode et vérifie le zip. PUR (aucune entrée-sortie) : décompresser est aussi long que compresser, donc dans un fil."""
    try:
        zf = zipfile.ZipFile(io.BytesIO(archive))
    except zipfile.BadZipFile:
        raise ArchiveError("archive illisible (zip invalide)") from None
    with zf:
        names = set(zf.namelist())
        if MANIFEST not in names:
            raise ArchiveError("manifest.json absent de l'archive")
        manifest = Manifest.from_json(zf.read(MANIFEST).decode("utf-8"))
        documents = _read_documents(zf, names)
        _check_counts(manifest, documents)
        system = {
            name: _read_jsonl(zf.read(f"{SYSTEM_DIR}/{name}.jsonl"))
            for name in BACKUP_TABLES
            if f"{SYSTEM_DIR}/{name}.jsonl" in names
        }
        # Une table annoncée et absente, ou plus courte : l'archive est tronquée, on le dit avant d'écrire quoi que ce soit.
        for name, count in manifest.tables.items():
            if name in BACKUP_TABLES and len(system.get(name, [])) != count:
                raise ArchiveError(f"manifest.json : la table {name} ne correspond pas au contenu")
        files_rows = system.get("files", [])
        blob_bytes: dict[tuple[str, str], bytes] = {}
        for row in files_rows:
            path = _blob_path(row["namespace"], row["stored_name"])
            if path not in names:
                raise ArchiveError(f"blob manquant dans l'archive : {row['namespace']}/{row['stored_name']}")
            blob_bytes[(row["namespace"], row["stored_name"])] = zf.read(path)
        # Comparé au nombre de blobs DISTINCTS, pas au nombre de lignes : `build_archive` indexe par (espace, nom de stockage),
        # si bien que deux lignes `xdt_file` qui désignent le même objet n'en font qu'un dans l'archive (et le manifeste).
        if len(blob_bytes) != manifest.blobs:
            raise ArchiveError("manifest.json : le nombre de fichiers ne correspond pas au contenu")
    return _Bundle(manifest=manifest, documents=documents, system=system, blob_bytes=blob_bytes)


async def restore_archive(
    q: Any, store: Any, tenant: str, archive: bytes, *, allow_foreign: bool = False, saved: list[tuple[str, str, str]] | None = None
) -> RestoreReport:
    """Réinsère une organisation VIERGE depuis un zip en clair, blobs compris. Refuse une cible qui a déjà des documents.

    `allow_foreign` : reprendre l'archive d'une AUTRE organisation. Refusé par défaut, et c'est le point — une archive porte
    le nom de l'organisation qui l'a produite (`manifest.tenant`), mais la restauration réécrit `tenant_id` avec celui de
    l'appelant (`q`, voir `store/q_backup.restore_table`). Sans ce garde-fou, se tromper d'archive au moment d'une reprise
    après sinistre peuplait l'organisation en silence avec les documents d'une autre, et rien ne le disait.

    La reprise dans une autre organisation reste POSSIBLE (cloner, migrer) : elle se demande, elle ne s'obtient pas par
    défaut. Nommer l'organisation d'origine dans le refus ne divulgue rien : qui tient l'archive ET sa phrase lit déjà son
    manifeste.

    D'une autre organisation, on ne reprend ni les clés d'API (celles de l'une ouvriraient l'autre) ni les tâches encore à faire (elles
    partiraient deux fois : un e-mail, un paiement). `saved` reçoit chaque fichier écrit : à défaire si la suite échoue.
    """
    bundle = await offload.in_thread(_read_archive, archive)
    if bundle.manifest.tenant != tenant and not allow_foreign:
        raise ForeignArchive(
            f"cette archive est celle de l'organisation {bundle.manifest.tenant!r}, pas de {tenant!r} : "
            "confirmez la reprise d'une archive d'une autre organisation pour la restaurer ici"
        )
    documents, system, blob_bytes = bundle.documents, dict(bundle.system), bundle.blob_bytes
    files_rows = system.get("files", [])

    left_out: dict[str, int] = {}
    if bundle.manifest.tenant != tenant:
        kept = [row for row in system.get("jobs", []) if row.get("status") not in _ACTIVE_JOBS]
        left_out = {"api_keys": len(system.pop("api_keys", [])), "jobs": len(system.get("jobs", [])) - len(kept)}
        system["jobs"] = kept

    if await q.documents_besides(EXCLUDED_DOCTYPES) > 0:
        raise ArchiveError("l'organisation contient déjà des documents : la restauration remplit une organisation vierge")

    # 1. Les blobs, puis les lignes `files` qui les citent (aucune ligne ne pointe dans le vide).
    files_written = 0
    if files_rows:
        patched = []
        for row in files_rows:
            content = blob_bytes[(row["namespace"], row["stored_name"])]
            namespace = FILE_NAMESPACE.format(tenant=tenant, doctype=row["doctype"])
            try:
                blob = await store.save(content, row.get("filename") or "fichier", namespace)
            except Exception as error:
                raise ArchiveError(f"le stockage de cette installation refuse le fichier {row.get('filename')!r} : {error}") from error
            if saved is not None:
                saved.append((str(blob.file_id), namespace, str(blob.stored_name)))
            row = dict(row)
            row["namespace"] = namespace
            row["blob_id"] = str(blob.file_id)
            row["stored_name"] = str(blob.stored_name)
            row["size"] = int(getattr(blob, "size_bytes", len(content)))
            patched.append(row)
        files_written = await q.restore_table("files", patched)
        system.pop("files", None)

    # 2. Les documents (groupés, toutes lignes d'un coup).
    rows = [row for doctype_rows in documents.values() for row in doctype_rows]
    document_count = await q.restore_table("documents", rows)

    # 3. Le reste des tables système.
    tables: dict[str, int] = {}
    for name in BACKUP_TABLES:
        if name in ("documents", "files"):
            continue
        table_rows = system.get(name, [])
        if table_rows:
            tables[name] = await q.restore_table(name, table_rows)
    return RestoreReport(tenant=tenant, documents=document_count, files=files_written, tables=tables, left_out={k: n for k, n in left_out.items() if n})


def _read_documents(zf: zipfile.ZipFile, names: set[str]) -> dict[str, list[dict[str, Any]]]:
    prefix = f"{DOCUMENTS_DIR}/"
    grouped: dict[str, list[dict[str, Any]]] = {}
    for path in sorted(name for name in names if name.startswith(prefix) and name.endswith(".jsonl")):
        for row in _read_jsonl(zf.read(path)):
            doctype = row.get("doctype")
            if not isinstance(doctype, str) or not doctype:
                raise ArchiveError("une ligne de document de l'archive n'a pas de `doctype`")
            grouped.setdefault(doctype, []).append(row)
    return grouped


def _check_counts(manifest: Manifest, documents: dict[str, list[dict[str, Any]]]) -> None:
    """Le manifeste doit correspondre AU CONTENU : une archive tronquée se refuse ici, pas au milieu d'une insertion."""
    found = {doctype: len(rows) for doctype, rows in documents.items()}
    if found != manifest.documents:
        raise ArchiveError("manifest.json : le décompte des documents ne correspond pas au contenu")
