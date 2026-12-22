"""Tables système (process/doctype.md §7.2, §7.3).

La table générique `Document` (colonne JSON) et, depuis la phase 3, le compteur des séries de numérotation. Les
`MetaData` sont construites au `on_load` et jetées au `on_unload` (D8) : jamais de table au niveau du module.
Toute table porte `tenant_id` dans sa clé : `Query` est la seule à les lire ou les écrire, avec le tenant du contexte.
"""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import (
    JSON,
    Boolean,
    Column,
    DateTime,
    Index,
    Integer,
    MetaData,
    PrimaryKeyConstraint,
    SmallInteger,
    String,
    Table,
    Text,
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import JSONB

JsonType = JSON().with_variant(JSONB, "postgresql")

DOCUMENT_TABLE = "xdt_document"
LIST_INDEX = "ix_xdt_document_recent"
NAMING_TABLE = "xdt_naming_series"
VERSION_TABLE = "xdt_version"
SAVED_VIEW_TABLE = "xdt_saved_view"
OVERRIDE_TABLE = "xdt_layout_override"
TENANT_DOCTYPE = "doctype_definition"  # le `kind` d'un type de document qu'une organisation a créé à l'écran
FILE_TABLE = "xdt_file"
COMMENT_TABLE = "xdt_comment"
ASSIGNMENT_TABLE = "xdt_assignment"
ATTACHMENT_TABLE = "xdt_attachment"
UNIQUE_TABLE = "xdt_unique"
TAG_TABLE = "xdt_tag"
SHARE_TABLE = "xdt_share"
TRASH_TABLE = "xdt_trash"
JOB_TABLE = "xdt_job"
PRESENCE_TABLE = "xdt_presence"
SCHEDULE_TABLE = "xdt_job_schedule"
API_KEY_TABLE = "xdt_api_key"


@dataclass(frozen=True, slots=True)
class SystemTables:
    metadata: MetaData
    documents: Table
    naming: Table
    versions: Table
    saved_views: Table
    overrides: Table
    files: Table
    comments: Table
    assignments: Table
    attachments: Table
    uniques: Table
    tags: Table
    shares: Table
    trash: Table
    jobs: Table
    presence: Table
    schedules: Table
    api_keys: Table


def build_system_tables() -> SystemTables:
    md = MetaData()
    documents = Table(
        DOCUMENT_TABLE,
        md,
        Column("tenant_id", String(63), nullable=False),
        Column("doctype", String(140), nullable=False),
        Column("name", String(140), nullable=False),
        Column("data", JsonType, nullable=False),
        Column("owner", String(255), nullable=False),
        Column("creation", DateTime(timezone=True), nullable=False),
        Column("modified", DateTime(timezone=True), nullable=False),
        Column("version", Integer, nullable=False),
        # Documents soumettables : 0 brouillon, 1 soumis, 2 annulé. Une vraie colonne (pas une clé de `data`) : l'UPDATE d'une
        # modification porte `docstatus = 0` dans son WHERE, un document figé ne peut donc pas être écrit par une course.
        # `server_default` : les lignes d'une base antérieure à cette colonne sont des brouillons (db/access.py l'ajoute).
        Column("docstatus", SmallInteger, nullable=False, server_default="0"),
        Column("amended_from", String(140), nullable=True),  # le document annulé dont celui-ci est l'amendement
        # L'état du workflow (process/programme.md §3.2), quand le DocType en a un. Une COLONNE, et pas un champ de `data` :
        # la transition est un UPDATE conditionnel sur cet état, ce qui fait que deux approbations simultanées n'en passent
        # qu'une. Nullable : les types sans workflow n'en ont pas, et les bases antérieures s'en accommodent.
        Column("workflow_state", String(60), nullable=True),
        # D13 : unicité composite, un `name` identique chez deux tenants n'est pas un conflit.
        PrimaryKeyConstraint("tenant_id", "doctype", "name", name="pk_xdt_document"),
    )
    # L'ordre EXACT de la liste du Desk (le plus récent d'abord, le nom départage) : la première page se lit sans rien trier.
    Index(LIST_INDEX, documents.c.tenant_id, documents.c.doctype, documents.c.modified.desc(), documents.c.name)
    # D7, D13 : un compteur par (tenant, DocType, série résolue). Jamais partagé entre tenants (fuite d'information et bug).
    naming = Table(
        NAMING_TABLE,
        md,
        Column("tenant_id", String(63), nullable=False),
        Column("doctype", String(140), nullable=False),
        Column("series_key", String(200), nullable=False),
        Column("last_number", Integer, nullable=False),
        PrimaryKeyConstraint("tenant_id", "doctype", "series_key", name="pk_xdt_naming_series"),
    )
    # Historique : une ligne par création, modification utile ou suppression (versions.py). `id` ordonne (plus récent = plus grand).
    versions = Table(
        VERSION_TABLE,
        md,
        Column("id", Integer, primary_key=True, autoincrement=True),
        Column("tenant_id", String(63), nullable=False),
        Column("doctype", String(140), nullable=False),
        Column("docname", String(140), nullable=False),
        Column("version", Integer, nullable=False),  # la `version` du document après l'opération
        Column("action", String(10), nullable=False),
        Column("changed_by", String(255), nullable=False),  # `user` est un mot réservé de PostgreSQL
        Column("doc_owner", String(255), nullable=False),  # propriétaire du document : le périmètre `if_owner` se juge dessus
        Column("creation", DateTime(timezone=True), nullable=False),
        Column("changes", JsonType, nullable=False),
        Index("ix_xdt_version_doc", "tenant_id", "doctype", "docname", "id"),
    )
    # Vues sauvegardées (phase C) : une configuration de liste (colonnes, filtres, tri) rejouable, privée à son propriétaire.
    # Ce n'est pas un document du DocType : c'est un réglage, d'où une table système plutôt que la table générique.
    saved_views = Table(
        SAVED_VIEW_TABLE,
        md,
        Column("tenant_id", String(63), nullable=False),
        Column("doctype", String(140), nullable=False),
        Column("name", String(140), nullable=False),
        Column("owner", String(255), nullable=False),
        Column("label", String(140), nullable=False),
        Column("kind", String(20), nullable=False),  # list / report / kanban / calendar / gantt
        Column("config", JsonType, nullable=False),  # {columns, filters, order_by, descending}
        Column("is_default", Boolean, nullable=False),
        Column("creation", DateTime(timezone=True), nullable=False),
        Column("modified", DateTime(timezone=True), nullable=False),
        PrimaryKeyConstraint("tenant_id", "doctype", "name", name="pk_xdt_saved_view"),
        Index("ix_xdt_saved_view_owner", "tenant_id", "doctype", "owner"),
    )
    # Habillages (phase C+) : l'override d'un espace de travail ou du layout d'un formulaire, saisi au Desk et stocké PAR TENANT.
    # Le YAML du plugin reste la source de vérité ; l'override, lui, est additif et versionné ici (jamais réécrit dans le dépôt).
    overrides = Table(
        OVERRIDE_TABLE,
        md,
        Column("tenant_id", String(63), nullable=False),
        Column("kind", String(20), nullable=False),  # workspace / form
        Column("target", String(140), nullable=False),  # nom de l'espace (workspace) ou du DocType (form)
        Column("owner", String(255), nullable=False),
        Column("config", JsonType, nullable=False),
        Column("creation", DateTime(timezone=True), nullable=False),
        Column("modified", DateTime(timezone=True), nullable=False),
        PrimaryKeyConstraint("tenant_id", "kind", "target", name="pk_xdt_layout_override"),
    )
    # Fichiers des champs Image et Attach : une ligne par fichier et par tenant. Le contenu est dans le magasin de blobs (files.py) ; ici, ce qu'il
    # faut pour le retrouver, le servir (nom, type, taille) et juger qui peut le lire (le DocType et le champ qui le citent).
    files = Table(
        FILE_TABLE,
        md,
        Column("tenant_id", String(63), nullable=False),
        Column("id", String(32), nullable=False),
        Column("doctype", String(140), nullable=False),
        Column("fieldname", String(63), nullable=False),
        Column("filename", String(255), nullable=False),
        Column("content_type", String(127), nullable=False),
        Column("size", Integer, nullable=False),
        Column("namespace", String(255), nullable=False),
        Column("blob_id", String(64), nullable=False),
        Column("stored_name", String(255), nullable=False),
        Column("owner", String(255), nullable=False),
        Column("creation", DateTime(timezone=True), nullable=False),
        PrimaryKeyConstraint("tenant_id", "id", name="pk_xdt_file"),
        Index("ix_xdt_file_field", "tenant_id", "doctype", "fieldname"),
    )
    # Collaboration (phase D) : ce que les gens ajoutent AUTOUR d'un document sans le modifier. Chaque ligne désigne un document (doctype, docname) ;
    # le droit de la lire est celui de lire ce document (jugé par le service, jamais ici). Supprimées avec lui.
    comments = Table(
        COMMENT_TABLE,
        md,
        Column("tenant_id", String(63), nullable=False),
        Column("id", String(32), nullable=False),
        Column("doctype", String(140), nullable=False),
        Column("docname", String(140), nullable=False),
        Column("owner", String(255), nullable=False),
        Column("content", String(4000), nullable=False),
        Column("edited", Boolean, nullable=False),
        Column("creation", DateTime(timezone=True), nullable=False),
        Column("modified", DateTime(timezone=True), nullable=False),
        PrimaryKeyConstraint("tenant_id", "id", name="pk_xdt_comment"),
        Index("ix_xdt_comment_doc", "tenant_id", "doctype", "docname", "creation"),
    )
    # Assignations (« À faire ») : un document confié à quelqu'un, avec une échéance et un état (open / done / cancelled).
    assignments = Table(
        ASSIGNMENT_TABLE,
        md,
        Column("tenant_id", String(63), nullable=False),
        Column("id", String(32), nullable=False),
        Column("doctype", String(140), nullable=False),
        Column("docname", String(140), nullable=False),
        Column("assignee", String(255), nullable=False),
        Column("assigned_by", String(255), nullable=False),
        Column("description", String(500), nullable=True),
        Column("due_date", String(10), nullable=True),  # AAAA-MM-JJ
        Column("status", String(10), nullable=False),
        Column("creation", DateTime(timezone=True), nullable=False),
        Column("modified", DateTime(timezone=True), nullable=False),
        PrimaryKeyConstraint("tenant_id", "id", name="pk_xdt_assignment"),
        Index("ix_xdt_assignment_doc", "tenant_id", "doctype", "docname"),
        Index("ix_xdt_assignment_user", "tenant_id", "assignee", "status"),
    )
    # Pièces jointes d'un document : le fichier est dans `xdt_file` (champ réservé `_attachment`), ici seulement son rattachement.
    attachments = Table(
        ATTACHMENT_TABLE,
        md,
        Column("tenant_id", String(63), nullable=False),
        Column("id", String(32), nullable=False),
        Column("doctype", String(140), nullable=False),
        Column("docname", String(140), nullable=False),
        Column("file_id", String(32), nullable=False),
        Column("owner", String(255), nullable=False),
        Column("creation", DateTime(timezone=True), nullable=False),
        PrimaryKeyConstraint("tenant_id", "id", name="pk_xdt_attachment"),
        Index("ix_xdt_attachment_doc", "tenant_id", "doctype", "docname"),
        Index("ix_xdt_attachment_file", "tenant_id", "file_id"),
    )
    # Unicité (`unique: true`) : une ligne par (organisation, DocType, champ, valeur) qui désigne LE document porteur. La clé primaire EST la garantie : deux écritures
    # simultanées de la même valeur ne passent pas toutes les deux, quelle que soit la base (pas de contrôle « lire puis écrire »).
    uniques = Table(
        UNIQUE_TABLE,
        md,
        Column("tenant_id", String(63), nullable=False),
        Column("doctype", String(140), nullable=False),
        Column("fieldname", String(63), nullable=False),
        Column("value", String(500), nullable=False),
        Column("docname", String(140), nullable=False),
        PrimaryKeyConstraint("tenant_id", "doctype", "fieldname", "value", name="pk_xdt_unique"),
        Index("ix_xdt_unique_doc", "tenant_id", "doctype", "docname"),
    )
    # Étiquettes : comme la collaboration, autour du document (lire le document = voir ses étiquettes, l'écrire = en poser), supprimées avec lui.
    # `tag` est l'écriture affichée, `folded` sa forme repliée (`str.casefold`, calculée en Python : le `lower()` de SQLite ne connaît que
    # l'ASCII) : la clé primaire interdit « Urgent » et « urgent » sur un même document, l'index sert le filtre `_tag` de la liste. Un repli
    # peut allonger le texte (« ß » → « ss », 3 caractères au plus pour un) : 150 pour une étiquette de 50.
    tags = Table(
        TAG_TABLE,
        md,
        Column("tenant_id", String(63), nullable=False),
        Column("doctype", String(140), nullable=False),
        Column("docname", String(140), nullable=False),
        Column("folded", String(200), nullable=False),
        Column("tag", String(50), nullable=False),
        Column("owner", String(255), nullable=False),
        Column("creation", DateTime(timezone=True), nullable=False),
        PrimaryKeyConstraint("tenant_id", "doctype", "docname", "folded", name="pk_xdt_tag"),
        Index("ix_xdt_tag_folded", "tenant_id", "doctype", "folded"),
    )
    # Partages (permissions.py) : un document ouvert à UN membre, en lecture ou en écriture, même sans rôle sur le type. La clé primaire en
    # fait un seul par (document, membre) ; l'index sert « Partagés avec moi ». Supprimés avec le document, déplacés quand il est renommé.
    shares = Table(
        SHARE_TABLE,
        md,
        Column("tenant_id", String(63), nullable=False),
        Column("doctype", String(140), nullable=False),
        Column("docname", String(140), nullable=False),
        Column("member", String(255), nullable=False),  # pas `user` : mot réservé de PostgreSQL
        Column("write", Boolean, nullable=False, default=False),
        Column("owner", String(255), nullable=False),
        Column("creation", DateTime(timezone=True), nullable=False),
        PrimaryKeyConstraint("tenant_id", "doctype", "docname", "member", name="pk_xdt_share"),
        Index("ix_xdt_share_member", "tenant_id", "member"),
    )
    # La corbeille (process/programme.md groupe 2, élément 7) : un document SUPPRIMÉ, tel qu'il était, écrit dans la transaction de
    # la suppression. Une table à part plutôt qu'une colonne « supprimé » sur xdt_document : aucune lecture, aucun lien, aucune
    # valeur unique du moteur n'a à le savoir. `owner`, `name` et `data` portent les mêmes noms que dans xdt_document : le même
    # périmètre SQL (`Query._permission_clause`) s'y applique. `files` : les fichiers de ses champs Image/Attach, gardés jusqu'à
    # la purge (une restauration les retrouve).
    trash = Table(
        TRASH_TABLE,
        md,
        Column("tenant_id", String(63), nullable=False),
        Column("id", String(32), nullable=False),
        Column("doctype", String(140), nullable=False),
        Column("name", String(140), nullable=False),
        Column("data", JsonType, nullable=False),
        Column("owner", String(255), nullable=False),
        Column("workflow_state", String(60), nullable=True),
        Column("creation", DateTime(timezone=True), nullable=False),  # celle du document, pas celle de sa mise à la corbeille
        Column("deleted_by", String(255), nullable=False),
        Column("deleted_at", DateTime(timezone=True), nullable=False),
        Column("files", JsonType, nullable=False),
        PrimaryKeyConstraint("tenant_id", "id", name="pk_xdt_trash"),
        Index("ix_xdt_trash_list", "tenant_id", "doctype", "deleted_at"),
    )
    # Tâches de fond (jobs.py, traoreera/doctype#71) : un travail trop long pour un hook, avec son état et sa reprise. `active_key` porte la
    # clé d'unicité TANT QUE la tâche est en attente ou en cours, puis NULL : la contrainte unique interdit deux installations simultanées
    # du même plan comptable (deux NULL ne se heurtent pas), sans index partiel — portable SQLite/PostgreSQL. `locked_until` est le bail du
    # processus qui l'exécute : passé ce délai sans renouvellement (le serveur s'est arrêté), un autre la reprend.
    jobs = Table(
        JOB_TABLE,
        md,
        Column("tenant_id", String(63), nullable=False),
        Column("id", String(32), nullable=False),
        Column("name", String(140), nullable=False),  # `<plugin>.<tâche>`
        Column("key", String(255), nullable=True),
        Column("active_key", String(255), nullable=True),
        Column("payload", JsonType, nullable=False),
        Column("status", String(16), nullable=False),
        Column("attempts", Integer, nullable=False, default=0),
        Column("max_attempts", Integer, nullable=False),
        Column("message", Text, nullable=True),
        Column("owner", String(255), nullable=False),
        Column("creation", DateTime(timezone=True), nullable=False),
        Column("next_attempt_at", DateTime(timezone=True), nullable=False),
        Column("started_at", DateTime(timezone=True), nullable=True),
        Column("finished_at", DateTime(timezone=True), nullable=True),
        Column("locked_until", DateTime(timezone=True), nullable=True),
        Column("locked_by", String(32), nullable=True),
        PrimaryKeyConstraint("tenant_id", "id", name="pk_xdt_job"),
        UniqueConstraint("tenant_id", "name", "active_key", name="uq_xdt_job_active"),
        Index("ix_xdt_job_ready", "status", "next_attempt_at"),
        Index("ix_xdt_job_list", "tenant_id", "name", "creation"),
    )
    # Présence (presence.py) : quelles organisations ont des documents de quels types. C'est ce qui permet à une tâche RÉCURRENTE de
    # savoir pour qui tourner — le moteur ne connaissait aucune liste d'organisations —, sans parcourir `xdt_document` à chaque
    # période. Une ligne par (organisation, type), posée à la première écriture ; jamais retirée (un type vidé ne coûte qu'une tâche
    # qui ne trouve rien). La ligne (`*`, `*`) marque que les documents d'AVANT cette table ont été repris.
    presence = Table(
        PRESENCE_TABLE,
        md,
        Column("tenant_id", String(63), nullable=False),
        Column("doctype", String(140), nullable=False),
        Column("first_seen", DateTime(timezone=True), nullable=False),
        PrimaryKeyConstraint("tenant_id", "doctype", name="pk_xdt_presence"),
        Index("ix_xdt_presence_doctype", "doctype", "tenant_id"),
    )
    # La dernière PÉRIODE déposée d'une tâche récurrente, par organisation (jobs.py) : la clé d'unicité de `xdt_job` ne tient que tant
    # que la tâche est active, donc sans cette ligne un second processus redéposerait la tâche du jour une fois la première finie.
    # Une écriture CONDITIONNELLE (`period` plus récente) : un seul processus prend la période, la base tranche.
    schedules = Table(
        SCHEDULE_TABLE,
        md,
        Column("tenant_id", String(63), nullable=False),
        Column("name", String(140), nullable=False),  # `<plugin>.<tâche>`
        Column("period", String(32), nullable=False),  # `2026-11-26` (chaque jour) ou `2026-11-26T02:30:00Z` (toutes les n secondes)
        Column("claimed_at", DateTime(timezone=True), nullable=False),
        PrimaryKeyConstraint("tenant_id", "name", name="pk_xdt_job_schedule"),
    )
    # Clés d'API (`features/apikeys.py`) : un secret `xdtk_…` par utilisateur, pour les intégrations HTTP. Le secret n'est
    # JAMAIS stocké — la ligne garde son empreinte SHA-256 et le préfixe qu'on affiche (`xdtk_ab12cd`), si bien qu'une fuite
    # de la base ne rend aucune clé utilisable. `owner` est le `sub` du jeton qui l'a créée : les droits de la clé sont ceux
    # de ce membre, redemandés à xauth à chaque usage, jamais figés dans la ligne.
    api_keys = Table(
        API_KEY_TABLE,
        md,
        Column("tenant_id", String(63), nullable=False),
        Column("id", String(32), nullable=False),
        Column("key_hash", String(64), nullable=False),
        Column("prefix", String(16), nullable=False),
        Column("owner", String(255), nullable=False),
        Column("label", String(140), nullable=False),
        Column("creation", DateTime(timezone=True), nullable=False),
        Column("last_used", DateTime(timezone=True), nullable=True),
        Column("revoked_at", DateTime(timezone=True), nullable=True),
        PrimaryKeyConstraint("tenant_id", "id", name="pk_xdt_api_key"),
        # L'empreinte est unique PAR ORGANISATION : c'est elle qu'on cherche à chaque appel, et la base refuse le doublon.
        UniqueConstraint("tenant_id", "key_hash", name="uq_xdt_api_key_hash"),
        Index("ix_xdt_api_key_owner", "tenant_id", "owner"),
    )
    return SystemTables(
        md, documents, naming, versions, saved_views, overrides, files, comments, assignments, attachments, uniques, tags, shares, trash, jobs,
        presence, schedules, api_keys,
    )
