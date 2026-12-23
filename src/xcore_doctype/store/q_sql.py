"""Les constructeurs d'expressions SQL : scopes, filtres, tris, convertisseurs de lignes."""

from __future__ import annotations

from typing import Any, Mapping

from sqlalchemy import JSON, BigInteger, and_, cast, column, exists, false, func, literal, literal_column, or_, select, true
from sqlalchemy.dialects.postgresql import JSONB

from xcore_doctype.features.aggregation import BUCKET_WIDTH, SYSTEM_CATEGORIES, SYSTEM_TIMES, Group, Metric
from xcore_doctype.core.builder import FILTER_OPS, SYSTEM_FILTERS, Filter, RowFilter
from xcore_doctype.core.decimals import MAX_DIGITS
from xcore_doctype.core.errors import ValidationFailed
from xcore_doctype.security.permissions import USER_PERMISSION, Scope
from xcore_doctype.core.schema import DocTypeDef
from xcore_doctype.features.tags import TAG_FILTER

from xcore_doctype.store.indexes import field_node, is_doctype
from xcore_doctype.store.qbase import SYSTEM_SORTABLE, StoredDoc
from .qbase import _typed, _utc, UNION_CHUNK  # noqa: F401


class _Sql:

    # ── Interne ───────────────────────────────────────────────
    def _scope(self, *conds: Any, scope: Scope | None = None) -> Any:
        """Point de passage obligé : impose le tenant (et, si fourni, le périmètre de permission)."""
        parts = [self._t.c.tenant_id == self._tenant, *conds]
        if scope is not None:
            parts.append(self._permission_clause(scope))
        return and_(*parts)

    def _trscope(self, *conds: Any, scope: Scope | None = None) -> Any:
        """Le point de passage de la corbeille : le tenant est imposé, et le périmètre de lecture si fourni (sur le document tel qu'il était)."""
        parts = [self._trash.c.tenant_id == self._tenant, *conds]
        if scope is not None:
            parts.append(self._permission_clause(scope, self._trash))
        return and_(*parts)

    def _vscope(self, *conds: Any) -> Any:
        """Le point de passage de l'historique : le tenant est imposé, comme `_scope` le fait pour les documents."""
        return and_(self._versions.c.tenant_id == self._tenant, *conds)

    def _svscope(self, *conds: Any) -> Any:
        """Le point de passage des vues sauvegardées : le tenant est imposé, jamais ceux d'un autre tenant."""
        return and_(self._views.c.tenant_id == self._tenant, *conds)

    def _ovscope(self, *conds: Any) -> Any:
        """Le point de passage des habillages : le tenant est imposé, jamais ceux d'un autre tenant."""
        return and_(self._overrides.c.tenant_id == self._tenant, *conds)

    @staticmethod
    def _override(row: Mapping[str, Any]) -> dict[str, Any]:
        return {
            "kind": row["kind"],
            "target": row["target"],
            "owner": row["owner"],
            "config": dict(row["config"]),
            "creation": _utc(row["creation"]).isoformat(),
            "modified": _utc(row["modified"]).isoformat(),
        }

    @staticmethod
    def _saved_view(row: Mapping[str, Any]) -> dict[str, Any]:
        return {
            "name": row["name"],
            "label": row["label"],
            "kind": row["kind"],
            "config": dict(row["config"]),
            "is_default": bool(row["is_default"]),
            "owner": row["owner"],
            "creation": _utc(row["creation"]).isoformat(),
            "modified": _utc(row["modified"]).isoformat(),
        }

    @staticmethod
    def _version(row: Mapping[str, Any]) -> dict[str, Any]:
        return {
            "id": row["id"],
            "version": row["version"],
            "action": row["action"],
            "user": row["changed_by"],
            "owner": row["doc_owner"],
            "creation": _utc(row["creation"]).isoformat(),
            "changes": dict(row["changes"]),
        }

    def _permission_clause(self, scope: Scope, table: Any = None) -> Any:
        """Le périmètre en SQL : (rôles ET restrictions de l'utilisateur) OU documents partagés avec lui. L'équivalent Python est
        `Scope.allows` ; `test_permissions_matrix.py` compare les deux à un oracle.

        `table` : une autre table qui porte les mêmes colonnes `owner`, `name` et `data` (la corbeille). Les partages n'y jouent
        pas : ils disparaissent avec le document."""
        t = self._t if table is None else table
        if scope.unrestricted:
            role: Any = true()
        elif scope.clauses:
            ors = []
            for clause in scope.clauses:
                parts = []
                if clause.owner is not None:
                    parts.append(t.c.owner == clause.owner)
                if clause.match is not None:
                    # Les champs de `match` sont validés (schema.MATCHABLE_TYPES) : tous textuels.
                    parts.append(t.c.data[clause.match[0]].as_string().in_(sorted(clause.match[1])))
                ors.append(and_(*parts))
            role = or_(*ors)
        else:
            role = false()
        if scope.restrict and scope.granted:
            role = and_(role, *self._restriction_conds(scope, t))
        if scope.share and scope.user is not None and table is None:
            return or_(role, self._shared_cond(scope))
        return role

    def _user_permission_rows(self, scope: Scope, target: str) -> Any:
        """Les valeurs permises de `target` pour l'utilisateur, sur ce type : les documents `User Permission` qui le visent (sans `applies_to`,
        ou avec celui de ce type). Lus en sous-requête, sous le tenant, jamais dans le périmètre de l'appelant (c'est la règle, pas une donnée)."""
        up = self._t.alias("user_permission")
        applies = up.c.data["applies_to"].as_string()
        return select(up.c.data["for_value"].as_string()).where(
            up.c.tenant_id == self._tenant,
            up.c.doctype == USER_PERMISSION,
            up.c.data["user"].as_string() == scope.user,
            up.c.data["allow"].as_string() == target,
            or_(applies.is_(None), applies == "", applies == scope.doctype),
        )

    async def _know_restrictions(self, *scopes: Scope | None) -> None:
        """Lit, UNE fois par transaction et par utilisateur, les cibles de ses permissions utilisateur : `_restriction_conds` ne bâtit la clause
        que pour elles. Une lecture sous le tenant (la clé primaire borne au type `User Permission`), jamais dans le périmètre de l'appelant —
        c'est la règle, pas une donnée. Écrire une permission utilisateur dans la transaction oublie ce savoir (`_restrictions_changed`) : la
        lecture suivante le relit. Sans lui, toutes les cibles possibles sont bâties, comme avant : jamais moins sûr, seulement plus lent."""
        for scope in scopes:
            if scope is None or scope.user is None or not scope.restrict or not scope.granted or scope.user in self._restrictions:
                continue
            up = self._t
            stmt = select(up.c.data["allow"].as_string(), up.c.data["applies_to"].as_string()).where(
                self._scope(up.c.doctype == USER_PERMISSION, up.c.data["user"].as_string() == scope.user)
            )
            rows = (await self._session.execute(stmt)).all()
            self._restrictions[scope.user] = frozenset((allow, applies or "") for allow, applies in rows if allow is not None)

    def _restrictions_changed(self, doctype: str) -> None:
        """Une permission utilisateur vient d'être écrite dans cette transaction : ce qu'on savait des cibles est périmé."""
        if doctype == USER_PERMISSION:
            self._restrictions.clear()

    def _restriction_conds(self, scope: Scope, table: Any = None) -> list[Any]:
        """Pour chaque champ qu'une restriction peut viser : aucune restriction sur sa cible, ou une valeur vide, ou une valeur permise.

        Une cible sur laquelle l'utilisateur n'a AUCUNE permission pour ce type (`_know_restrictions`) donnerait une condition toujours vraie
        (« aucune restriction sur sa cible ») : elle n'est pas bâtie. Le prédicat est le même, l'instruction n'a plus deux sous-requêtes par
        champ Lien du type — créer une pièce de stock de 300 lignes, qui lit chaque article, passe de 8,4 s à 1,3 s sous SQLite
        (traoreera/erp, 1.7)."""
        t = self._t if table is None else table
        known = self._restrictions.get(scope.user) if scope.user is not None else None
        conds = []
        for target, fieldname in scope.restrict:
            if known is not None and not any(allow == target and applies in ("", scope.doctype) for allow, applies in known):
                continue
            rows = self._user_permission_rows(scope, target)
            value = t.c.name if fieldname is None else t.c.data[fieldname].as_string()
            conds.append(or_(~exists(rows), value.is_(None), value == "", value.in_(rows)))
        return conds

    def _shared_cond(self, scope: Scope) -> Any:
        sh = self._shares
        wanted = [sh.c.write == true()] if scope.action == "write" else []
        return exists().where(
            sh.c.tenant_id == self._tenant, sh.c.doctype == self._t.c.doctype, sh.c.docname == self._t.c.name, sh.c.member == scope.user, *wanted
        )

    def _filter_conds(self, defn: DocTypeDef, filters: Mapping[str, Any]) -> list[Any]:
        """Les conditions du DocType et de ses filtres (déjà validés par type). Partagées par la liste et les agrégats."""
        conds = [is_doctype(self._t, defn)]
        fields = defn.field_map
        for fieldname, value in filters.items():
            if fieldname == TAG_FILTER:
                conds.append(self._tag_cond(value))
                continue
            # Un filtre de LIGNE porte tout ce qu'il faut pour être bâti (`RowFilter`) : la clé `items.article` ne
            # désigne aucun champ du document, et c'est la valeur validée qui dit sur quoi il porte.
            if isinstance(value, RowFilter):
                conds.append(self._row_cond(value))
                continue
            if fieldname not in SYSTEM_FILTERS and fieldname not in fields:
                raise ValidationFailed(f"filtre sur un champ inconnu : {fieldname!r}")
            # Les colonnes système (`name`, `docstatus`) se filtrent comme un champ du type indiqué (SYSTEM_FILTERS).
            expr = self._t.c[fieldname] if fieldname in SYSTEM_FILTERS else self._json_expr(defn, fieldname)
            ftype = SYSTEM_FILTERS[fieldname] if fieldname in SYSTEM_FILTERS else fields[fieldname].fieldtype
            value = _typed(ftype, value)
            if isinstance(value, Filter):
                conds.append(self._filter(expr, value, ftype, fieldname))
            else:
                conds.append(expr.is_(None) if value is None else expr == value)
        return conds

    def _group_expr(self, defn: DocTypeDef, group: Group) -> Any:
        """La clé de regroupement. Un instant système se découpe en UTC (`creation`, `modified`), une date en texte ISO."""
        if group.field in SYSTEM_CATEGORIES:
            return self._t.c[group.field]
        bucket = group.bucket
        if group.field in SYSTEM_TIMES:
            column = self._t.c[group.field]
            if self._session.get_bind().dialect.name == "postgresql":
                # Les formats viennent d'une liste fermée (aucune valeur du client) : inscrits dans le SQL, pas liés.
                fmt = literal_column({"year": "'YYYY'", "month": "'YYYY-MM'", "day": "'YYYY-MM-DD'"}[bucket or "month"])
                return func.to_char(func.timezone(literal_column("'UTC'"), column), fmt)
            return func.strftime(literal_column({"year": "'%Y'", "month": "'%Y-%m'", "day": "'%Y-%m-%d'"}[bucket or "month"]), column)
        node = field_node(self._t, defn, group.field)
        match defn.field_map[group.field].fieldtype:
            case "Date" | "Datetime":
                # Les dates (et les instants UTC, `AAAA-MM-JJThh…`) sont stockées en `AAAA-MM-JJ` (forme canonique imposée à l'écriture) : le début de la chaîne EST le découpage.
                return func.substr(node.as_string(), 1, BUCKET_WIDTH[bucket or "month"])
            case "Boolean":
                return node.as_boolean()
            case _:
                return node.as_string()

    def _metric_expr(self, defn: DocTypeDef, metric: Metric) -> Any:
        if metric.function == "count":
            return func.count()
        # Number en flottant ; Decimal en NUMERIC (exact sur PostgreSQL, en double sur SQLite : voir `_json_expr`).
        return getattr(func, metric.function)(self._json_expr(defn, str(metric.field)))

    def _json_expr(self, defn: DocTypeDef, fieldname: str) -> Any:
        # Le nom de champ a été validé contre la définition avant d'arriver ici.
        return self._typed_node(field_node(self._t, defn, fieldname), defn.field_map[fieldname])

    @staticmethod
    def _typed_node(node: Any, field: Any) -> Any:
        """Un nœud JSON lu selon le TYPE de son champ. `as_*` : opérateurs JSON portables (JSON_EXTRACT sur SQLite,
        ->> sur PostgreSQL). Le nœud vient du document (`data[champ]`) ou d'une LIGNE de table (`_row_cond`) : les
        conversions sont les mêmes, et n'ont donc qu'un seul endroit."""
        match field.fieldtype:
            case "Number" | "Rating" | "Percent":
                return node.as_float()
            case "Int" | "Duration":
                # Le moteur accepte un entier jusqu'à 2^53 : en INTEGER (32 bits sous PostgreSQL), un seul au-delà de 2^31 faisait échouer
                # tout filtre, tout tri et tout total de ce champ.
                return cast(node.as_string(), BigInteger)
            case "Decimal" | "Currency":
                # Exact sur PostgreSQL (NUMERIC). SQLite n'a pas de décimal : il compare en double, exact jusqu'à 15 chiffres.
                return node.as_numeric(MAX_DIGITS, field.decimals)
            case "Boolean":
                return node.as_boolean()
            case _:
                return node.as_string()

    def _row_cond(self, rf: RowFilter) -> Any:
        """« AU MOINS UNE ligne vérifie » : un EXISTS sur les lignes de la table JSON (traoreera/doctype#58).

        Un EXISTS, et non une jointure : un document dont DEUX lignes répondent ne doit paraître qu'une fois dans la
        liste (et ne compter qu'une fois dans un agrégat). Les deux bases déroulent un tableau JSON avec deux fonctions
        différentes — c'est le seul écart —, tandis que la CONVERSION de la valeur (`_typed_node`) et l'OPÉRATEUR
        (`_filter`) sont ceux d'un champ de premier niveau : un filtre de ligne n'a pas de sémantique à lui, sauf
        l'existentiel. Une table absente ou vide ne donne aucune ligne, donc aucun document : les deux fonctions
        rendent zéro ligne sur NULL.
        """
        if self._session.get_bind().dialect.name == "postgresql":
            source = func.jsonb_array_elements(cast(self._t.c.data[rf.table].as_json(), JSONB))
        else:
            source = func.json_each(self._t.c.data, f"$.{rf.table}")
        rows = source.table_valued(column("value", JSON), joins_implicitly=True)
        expr = self._typed_node(rows.c.value[rf.field.fieldname], rf.field)
        test = _typed(rf.field.fieldtype, rf.test)
        if isinstance(test, Filter):
            cond = self._filter(expr, test, rf.field.fieldtype, f"{rf.table}.{rf.field.fieldname}")
        else:
            cond = expr.is_(None) if test is None else expr == test
        return exists(select(literal(1)).select_from(rows).where(cond))

    @staticmethod
    def _like_escape(text: str) -> str:
        return text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")

    def _filter(self, expr: Any, f: Filter, ftype: str, fieldname: str) -> Any:
        if f.op not in FILTER_OPS[ftype] or f.op == "=":
            raise ValidationFailed(f"opérateur {f.op!r} impossible sur {fieldname!r} ({ftype})")
        v = f.value
        match f.op:
            case "!=":
                # Un document sans valeur est « différent » (comme `!=` dans une condition) : SQL l'exclurait sinon.
                return or_(expr != v, expr.is_(None))
            case "like":
                return expr.ilike("%" + self._like_escape(v) + "%", escape="\\")
            case ">":
                return expr > v
            case ">=":
                return expr >= v
            case "<":
                return expr < v
            case "<=":
                return expr <= v
            case "between":
                return expr.between(*v)  # bornes comprises
            case "in":
                return expr.in_(v) if v else false()
        raise ValidationFailed(f"opérateur inconnu {f.op!r}")  # pragma: no cover

    def _sort_expr(self, defn: DocTypeDef, order_by: str, *, descending: bool) -> Any:
        """Un document sans valeur vient en dernier dans les deux sens. Une colonne toujours remplie ne le dit pas : la clause ne changerait
        rien à l'ordre, et empêcherait PostgreSQL de lire la liste dans celui de son index."""
        if order_by in SYSTEM_SORTABLE:
            expr = self._t.c[order_by]
            if not expr.nullable:
                return expr.desc() if descending else expr.asc()
        elif order_by in defn.field_map:
            expr = self._json_expr(defn, order_by)
        else:
            raise ValidationFailed(f"tri impossible sur {order_by!r}")
        return expr.desc().nulls_last() if descending else expr.asc().nulls_last()

    @staticmethod
    def _doc(row: Mapping[str, Any]) -> StoredDoc:
        return StoredDoc(
            doctype=row["doctype"],
            name=row["name"],
            data=dict(row["data"]),
            owner=row["owner"],
            creation=_utc(row["creation"]),
            modified=_utc(row["modified"]),
            version=row["version"],
            docstatus=row["docstatus"],
            amended_from=row["amended_from"],
            workflow_state=row.get("workflow_state"),
        )
