"""Agrégats : compter, additionner, regrouper (palier 70 %, phases I et J, `process/palier70.md`).

C'est ce qui alimente les cartes de nombres, les graphiques, la vue Rapport (regroupements, totaux) et le tableau de bord d'un type
de document. Une requête d'agrégat se décrit par :

- un REGROUPEMENT (`Group`), ou DEUX (`group_by` + `group_by2`, palier 90 % N3 : la matrice d'une balance compte × période) :
  un champ Select, Link, Boolean ou Date (avec un `bucket` : `day`, `month`, `year`), ou une colonne système
  (`docstatus`, `owner`, et `creation` / `modified` avec un `bucket`, lus en UTC) ; ou aucun, et le résultat est une ligne unique.
  Deux axes n'en comptent qu'UN de temps (`bucket`/`periods` s'appliquent à lui) et leur produit de cardinalités reste borné
  (`MAX_MATRIX_GROUPS`) ;
- des MESURES (`Metric`) : `count`, ou `sum` / `avg` / `min` / `max` d'un champ Number ou Decimal ;
- des filtres typés, EXACTEMENT ceux de la liste (`CompiledDocType.coerce_filter`) ;
- une fenêtre de temps (`periods`) pour un regroupement par date : les N derniers jours, mois ou années, l'actuel compris.

Rien ici ne construit de SQL (`query.py` est le seul à le faire) : ce module valide, calcule la fenêtre, comble les périodes vides et
remet les valeurs sous leur forme canonique (un Decimal reste une chaîne exacte, jamais un flottant). La même validation sert au
chargement d'un tableau de bord (`resolve` sur la définition, une faute est une erreur de chargement) et à chaque requête.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta, tzinfo
from decimal import ROUND_HALF_EVEN, Decimal
from typing import TYPE_CHECKING, Any, Collection, Mapping, Sequence

from xcore_doctype.core.decimals import canonical
from xcore_doctype.core.errors import FieldNotReadable, ValidationFailed
from xcore_doctype.features.tags import TAG_FILTER, supports_tags

if TYPE_CHECKING:  # pragma: no cover - schema importe dashboards, qui importe ce module
    from xcore_doctype.core.schema import DocTypeDef

FUNCTIONS = ("count", "sum", "avg", "min", "max")
BUCKETS = ("day", "month", "year")
# Types de champ sur lesquels on regroupe : des valeurs en nombre limité (un texte libre donnerait un groupe par document).
GROUP_TYPES = ("Select", "Link", "Boolean", "Date", "Datetime")
METRIC_TYPES = ("Number", "Decimal", "Currency", "Rating", "Int", "Percent", "Duration")
# Colonnes système : `docstatus` et `owner` sont des catégories ; `creation` et `modified` sont des instants (UTC), donc à découper.
SYSTEM_CATEGORIES = ("docstatus", "owner")
SYSTEM_TIMES = ("creation", "modified")

MAX_GROUPS = 400
# Deux axes : la borne porte sur le PRODUIT des cardinalités (chaque case de la matrice est une ligne).
MAX_MATRIX_GROUPS = 5000
DEFAULT_GROUPS = 50
# Combien de périodes au plus, selon le découpage : un an de jours, dix ans de mois, cinquante ans d'années.
MAX_PERIODS = {"day": 366, "month": 120, "year": 50}
BUCKET_WIDTH = {"year": 4, "month": 7, "day": 10}  # « 2026 », « 2026-10 », « 2026-10-17 » : l'ordre des chaînes est l'ordre du temps


@dataclass(frozen=True, slots=True)
class Metric:
    function: str
    field: str | None = None  # `count` n'en a pas ; les autres exigent un champ Number ou Decimal

    @classmethod
    def parse(cls, text: Any) -> "Metric":
        """`count`, `sum:qty`. Une autre forme est refusée telle quelle (jamais devinée)."""
        if not isinstance(text, str):
            raise ValidationFailed("une mesure s'écrit « count » ou « fonction:champ » (ex. sum:qty)")
        function, sep, field = text.partition(":")
        if function not in FUNCTIONS or bool(sep) != (function != "count") or (sep and not field):
            raise ValidationFailed(f"mesure invalide {text!r} : « count » ou « sum|avg|min|max:champ »")
        return cls(function, field or None)

    def __str__(self) -> str:
        return self.function if self.field is None else f"{self.function}:{self.field}"


@dataclass(frozen=True, slots=True)
class Group:
    field: str
    bucket: str | None = None  # seulement pour une date ou un instant

    @property
    def is_time(self) -> bool:
        return self.bucket is not None


@dataclass(frozen=True, slots=True)
class AggSpec:
    group: Group | None
    metrics: tuple[Metric, ...]
    periods: int | None
    limit: int
    group2: Group | None = None  # le second axe (matrice) : `group` est alors l'axe des lignes, `group2` celui des colonnes

    @property
    def groups(self) -> tuple[Group, ...]:
        return tuple(g for g in (self.group, self.group2) if g is not None)

    @property
    def time_group(self) -> Group | None:
        """L'axe temporel s'il y en a un (il n'y en a jamais deux : `resolve` le refuse)."""
        return next((g for g in self.groups if g.is_time), None)


def _group_kind(defn: DocTypeDef, name: str) -> str:
    """`category` ou `time` pour un nom de regroupement, ou `ValidationFailed` : inconnu, ou d'une forme qui ne se regroupe pas."""
    if name in SYSTEM_CATEGORIES:
        return "category"
    if name in SYSTEM_TIMES:
        return "time"
    target = defn.field_map.get(name)
    if target is None:
        raise ValidationFailed(f"regroupement sur un champ inconnu : {name!r}")
    if target.fieldtype not in GROUP_TYPES:
        raise ValidationFailed(
            f"regroupement impossible sur {name!r} ({target.fieldtype}) : "
            f"seulement {', '.join(GROUP_TYPES)}, des valeurs en nombre limité"
        )
    return "time" if target.fieldtype in ("Date", "Datetime") else "category"


def resolve(
    defn: DocTypeDef,
    *,
    group_by: str | None = None,
    group_by2: str | None = None,
    bucket: str | None = None,
    metrics: Sequence[Metric | str] | None = None,
    periods: int | None = None,
    limit: int = DEFAULT_GROUPS,
    hidden: Collection[str] = (),
) -> AggSpec:
    """Valide une demande d'agrégat contre la définition du DocType, ou lève `ValidationFailed` (message pour un humain).

    `hidden` : les champs que l'appelant ne lit pas (`permissions.FieldAccess.hidden`). Une somme, une moyenne, un minimum ou un
    regroupement sur l'un d'eux est REFUSÉ (`field_not_readable`) : une moyenne des salaires filtrée sur un seul employé est son salaire."""
    fields = defn.field_map
    parsed = tuple(m if isinstance(m, Metric) else Metric.parse(m) for m in (metrics or ["count"]))
    axes = [g for g in (group_by, group_by2) if g is not None]
    if secret := sorted({m.field for m in parsed if m.field in hidden} | {g for g in axes if g in hidden}):
        raise FieldNotReadable(secret, "Agrégat")
    if not 1 <= len(parsed) <= 8:
        raise ValidationFailed("de 1 à 8 mesures")
    if len(set(parsed)) != len(parsed):
        raise ValidationFailed("une mesure est demandée deux fois")
    for m in parsed:
        if m.function == "count":
            continue
        target = fields.get(m.field or "")
        if target is None:
            raise ValidationFailed(f"{m}: champ inconnu {m.field!r}")
        if target.fieldtype not in METRIC_TYPES:
            raise ValidationFailed(f"{m}: {m.field!r} est un {target.fieldtype}, seul un Number, un Decimal, une Currency, un Int, un Percent, une Duration ou un Rating s'additionne ou se moyenne")

    if group_by2 is not None:
        if group_by is None:
            raise ValidationFailed("`group_by2` (le second axe) exige `group_by` (le premier)")
        if group_by2 == group_by:
            raise ValidationFailed("les deux axes doivent être deux champs différents")
    cap = MAX_MATRIX_GROUPS if group_by2 is not None else MAX_GROUPS
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= cap:
        raise ValidationFailed(f"limit doit être entre 1 et {cap}")

    # Les axes d'abord, le temps ensuite : `bucket` et `periods` ne parlent qu'à l'axe temporel, et il n'y en a qu'un.
    kinds = [_group_kind(defn, name) for name in axes] if axes else []
    if group_by is None:
        if bucket is not None or periods is not None:
            raise ValidationFailed("`bucket` et `periods` exigent un regroupement (`group_by`)")
    elif sum(k == "time" for k in kinds) > 1:
        raise ValidationFailed("un seul axe temporel : `bucket` et `periods` ne savent pas s'adresser à deux dates")
    groups: list[Group] = []
    for name, kind in zip(axes, kinds, strict=True):
        if kind == "time":
            b = bucket or "month"
            if b not in BUCKETS:
                raise ValidationFailed(f"bucket inconnu {b!r} (permis : {', '.join(BUCKETS)})")
            groups.append(Group(name, b))
        else:
            if bucket is not None and not any(k == "time" for k in kinds):
                raise ValidationFailed(f"`bucket` n'a de sens que pour une date : {name!r} se regroupe par valeur")
            groups.append(Group(name, None))
    if periods is not None:
        time = next((g for g in groups if g.is_time), None)
        if time is None:
            raise ValidationFailed("`periods` n'a de sens que pour un regroupement par date")
        cap_p = MAX_PERIODS[time.bucket or "month"]
        if isinstance(periods, bool) or not isinstance(periods, int) or not 1 <= periods <= cap_p:
            raise ValidationFailed(f"periods doit être entre 1 et {cap_p} (découpage {time.bucket})")
    # Une fenêtre de N périodes rend N lignes par valeur de l'autre axe : un `limit` plus petit en retrancherait les plus anciennes sans le dire.
    return AggSpec(groups[0] if groups else None, parsed, periods, max(limit, periods or 0), groups[1] if len(groups) > 1 else None)


# ── Fenêtre de temps ──────────────────────────────────────────────────────────────────────────


def _shift_months(year: int, month: int, delta: int) -> tuple[int, int]:
    index = year * 12 + (month - 1) + delta
    return index // 12, index % 12 + 1


def bucket_keys(bucket: str, today: date, periods: int) -> list[str]:
    """Les `periods` découpages qui se terminent par celui d'aujourd'hui, du plus ancien au plus récent."""
    if bucket == "day":
        return [(today - timedelta(days=n)).isoformat() for n in range(periods - 1, -1, -1)]
    if bucket == "month":
        return ["%04d-%02d" % _shift_months(today.year, today.month, -n) for n in range(periods - 1, -1, -1)]
    return [f"{today.year - n:04d}" for n in range(periods - 1, -1, -1)]


def window(spec: AggSpec, *, now: datetime, tz: tzinfo) -> list[str] | None:
    """Les clés de la fenêtre demandée (`None` : pas de fenêtre). Une colonne système se découpe en UTC, une date dans le fuseau de
    l'organisation : « ce mois » est celui du bureau, pas celui d'un serveur à l'autre bout du monde."""
    time = spec.time_group
    if time is None or spec.periods is None:
        return None
    zone = UTC if time.field in SYSTEM_TIMES else tz
    return bucket_keys(time.bucket or "month", now.astimezone(zone).date(), spec.periods)


# ── Résultat ──────────────────────────────────────────────────────────────────────────────────


def _metric_decimals(defn: DocTypeDef, m: Metric) -> int | None:
    field = defn.field_map.get(m.field or "")
    return field.decimals if field is not None and field.fieldtype in ("Decimal", "Currency") else None


def _finish(value: Any, m: Metric, decimals: int | None) -> Any:
    """La valeur d'une mesure sous sa forme d'API : un entier pour `count`, une chaîne exacte pour un Decimal, un nombre sinon."""
    if m.function == "count":
        return int(value or 0)
    if value is None:
        return None if m.function != "sum" else (canonical(0, decimals) if decimals is not None else 0)
    if decimals is not None:
        exact = value if isinstance(value, Decimal) else Decimal(str(value))  # SQLite additionne en double : on rend la valeur lisible
        return canonical(exact.quantize(Decimal(1).scaleb(-decimals), rounding=ROUND_HALF_EVEN), decimals)
    number = float(value)
    return int(number) if number.is_integer() and abs(number) < 2**53 else number


def _zero_row(spec: AggSpec, defn: DocTypeDef) -> list[Any]:
    return [_finish(0 if m.function in ("count", "sum") else None, m, _metric_decimals(defn, m)) for m in spec.metrics]


def _describe_group(defn: DocTypeDef, group: Group) -> dict[str, Any]:
    field = defn.field_map.get(group.field)
    out: dict[str, Any] = {"field": group.field, "bucket": group.bucket, "fieldtype": field.fieldtype if field else None}
    if field is not None and field.fieldtype in ("Select", "Link"):
        out["options"] = field.options
    if field is not None:
        out["label"] = field.label or field.fieldname
    return out


def describe(defn: DocTypeDef, spec: AggSpec) -> dict[str, Any]:
    """Ce dont un client a besoin pour lire les lignes sans connaître le DocType : le type de chaque axe et les décimales des mesures."""
    metrics = []
    for m in spec.metrics:
        field = defn.field_map.get(m.field or "")
        metrics.append(
            {"function": m.function, "field": m.field, "label": (field.label or field.fieldname) if field else None,
             "decimals": _metric_decimals(defn, m)}
        )
    return {
        "group": _describe_group(defn, spec.group) if spec.group is not None else None,
        "group2": _describe_group(defn, spec.group2) if spec.group2 is not None else None,
        "metrics": metrics,
    }


def result(defn: DocTypeDef, spec: AggSpec, rows: Sequence[Sequence[Any]], keys: list[str] | None, *, truncated: bool) -> dict[str, Any]:
    """Assemble la réponse. `rows` : `(clé, *valeurs)` par groupe — `(clé1, clé2, *valeurs)` à deux axes — ou `(*valeurs)` sans
    regroupement.

    Un regroupement par date comble ses périodes vides (un graphique doit montrer le mois sans mouvement, à zéro) ; il se lit du plus
    ancien au plus récent. Un autre regroupement garde l'ordre de la requête (la plus grosse valeur d'abord). À deux axes, la
    période vide est comblée POUR CHAQUE valeur de l'autre axe : la matrice reste rectangulaire.
    """
    decimals = [_metric_decimals(defn, m) for m in spec.metrics]

    def values(raw: Sequence[Any]) -> list[Any]:
        return [_finish(v, m, d) for v, m, d in zip(raw, spec.metrics, decimals, strict=True)]

    out: list[dict[str, Any]]
    if spec.group is None:
        out = [{"key": None, "values": values(rows[0] if rows else [None] * len(spec.metrics))}]
    elif spec.group2 is None:
        out = [{"key": _key(r[0]), "values": values(r[1:])} for r in rows]
        if spec.group.is_time:
            out.sort(key=lambda r: str(r["key"]))
            if keys is not None:
                have = {r["key"]: r for r in out}
                out = [have.get(k) or {"key": k, "values": _zero_row(spec, defn)} for k in keys]
    else:
        out = [{"key": [_key(r[0]), _key(r[1])], "values": values(r[2:])} for r in rows]
        out, more = _fill_matrix(out, spec, keys, defn)
        truncated = truncated or more
    return {**describe(defn, spec), "rows": out, "truncated": truncated}


def _fill_matrix(out: list[dict[str, Any]], spec: AggSpec, keys: list[str] | None, defn: DocTypeDef) -> tuple[list[dict[str, Any]], bool]:
    """Combler les cases vides d'une matrice dont un axe est temporel : chaque valeur de l'autre axe reçoit TOUTES les périodes de la
    fenêtre, à zéro quand rien ne s'est passé. L'ordre suit celui des lignes reçues (mesure la plus forte d'abord)."""
    time_pos = 0 if spec.group is not None and spec.group.is_time else (1 if spec.group2 is not None and spec.group2.is_time else None)
    if time_pos is None or keys is None:
        return out, False
    other = 1 - time_pos
    present: dict[Any, dict[str, dict[str, Any]]] = {}
    order: list[Any] = []
    for r in out:
        k1, k2 = r["key"]
        other_key, time_key = (k1, k2) if time_pos == 1 else (k2, k1)
        if other_key not in present:
            present[other_key] = {}
            order.append(other_key)
        present[other_key][time_key] = r
    filled: list[dict[str, Any]] = []
    cut = False
    for other_key in order:
        for k in keys:
            if len(filled) >= spec.limit:
                cut = True
                break
            r = present[other_key].get(k)
            if r is None:
                key: list[Any] = [None, None]
                key[other] = other_key
                key[time_pos] = k
                r = {"key": key, "values": _zero_row(spec, defn)}
            filled.append(r)
        if cut:
            break
    return filled, cut


def _key(raw: Any) -> Any:
    return raw if raw is None or isinstance(raw, (bool, int)) else str(raw)


def validate_filters(compiled: Any, filters: Mapping[str, Any] | None, *, hidden: Collection[str] = ()) -> dict[str, Any]:
    """Les filtres de la liste, validés par type. `compiled` : le `CompiledDocType` du DocType interrogé.

    `hidden` : les champs que l'appelant ne lit pas (droits par champ). Un filtre sur l'un d'eux — ou sur une ligne d'une table
    cachée (`items.qty`) — est REFUSÉ (`field_not_readable`), pour la liste, les agrégats, la recherche, les vues enregistrées et
    les compteurs d'étiquettes à la fois (c'est leur seule porte) : « salaire > 5000 » répond à la question sans montrer la colonne.
    Un hook de confiance (`tx.find`) ne passe rien : il lit tout."""
    from xcore_doctype.core.builder import ROW_SEP, SYSTEM_FILTERS  # import tardif : builder importe schema, comme ce module

    defn = compiled.definition
    if filters is None:
        return {}
    if not isinstance(filters, Mapping):
        raise ValidationFailed("filters doit être un objet")
    if hidden and (secret := sorted(k for k in filters if isinstance(k, str) and (k in hidden or k.split(ROW_SEP, 1)[0] in hidden))):
        raise FieldNotReadable(secret, "Filtre")
    tables = {f.fieldname for f in defn.fields if f.fieldtype == "Table"}
    if tables & set(filters):
        raise ValidationFailed(f"filtre impossible sur un champ Table : {sorted(tables & set(filters))}")
    # `_tag` : les étiquettes du document (`tags.py`), là seulement où un document peut en porter.
    tagged = {TAG_FILTER} if supports_tags(defn) else set()
    # Filtrer par état sur un type sans workflow ne rendrait jamais rien : mieux vaut le dire que de servir une liste vide.
    if "workflow_state" in filters and defn.workflow is None:
        raise ValidationFailed(f"{defn.name} n'a pas de workflow : filtrer par état n'a pas de sens", code="no_workflow")
    # `items.article` : les LIGNES d'une table enfant, « au moins une vérifie » (traoreera/doctype#58). Elles ne se
    # regroupent ni ne se trient (`_group_expr`, `_sort_expr` ne connaissent que les champs du document) : on ne filtre.
    rows = set(compiled.row_targets)
    unknown = sorted(set(filters) - set(compiled.adapters) - set(SYSTEM_FILTERS) - tagged - rows)
    if unknown:
        raise ValidationFailed(f"filtre sur des champs inconnus : {unknown}")
    return {k: compiled.coerce_filter(k, v) for k, v in filters.items()}
