"""Permissions par rôle et par ligne (process/doctype.md D6).

Un `Scope` est le prédicat « quels documents cet utilisateur peut-il viser pour cette action », compilé
UNE fois depuis les règles du DocType et le contexte. Il a deux interprètes :

- `Query` le traduit en SQL (lecture, mise à jour, suppression) : jamais de filtrage après coup ;
- `Scope.allows` l'évalue en Python, pour la valeur ÉCRITE (création, déplacement) qui n'est pas encore en base.

Les deux doivent rester équivalents : `tests/unit/test_permissions_matrix.py` les compare à un oracle
écrit indépendamment, sur SQLite et PostgreSQL.

Sémantique : les lignes dont l'utilisateur détient le `grant` (dans `principal["permissions"]`) et qui accordent
l'action s'additionnent (OU) ; dans une ligne, `if_owner` et `match` se cumulent (ET). Une ligne dont une condition ne
peut pas être évaluée (utilisateur sans l'attribut de `match`, `if_owner` sans identité) n'accorde rien : elle ne
devient jamais « tout ». Les noms de RÔLE ne comptent pas : chez auth ils sont libres et propres à chaque tenant ;
la composition rôle -> grants est faite par auth, c'est le grant qui est le contrat stable.

Deux clauses de plus (groupe 2 du programme, `process/programme.md` §2.1), pour un document STOCKÉ (ni unique, ni virtuel, ni table enfant) :

- les **permissions utilisateur** RESSERRENT ce que les rôles donnent (ET) : une restriction « Awa → Entrepôt = Abidjan » (un document
  `User Permission`) limite les Entrepôts qu'Awa voit à Abidjan, et les documents de TOUT type dont un champ Lien vers Entrepôt vaut autre
  chose (un lien vide passe). `applies_to` la borne à un type. `if_owner` compris : la restriction s'ajoute à la ligne qui accorde ;
- le **partage** ÉLARGIT (OU) : un document partagé avec l'utilisateur (`xdt_share`) lui est ouvert en lecture, et en écriture si le
  partage le dit, même sans rôle sur le type et malgré ses restrictions. Ni suppression, ni soumission, ni annulation par un partage.

Les droits PAR CHAMP (`FieldAccess`, plus bas ; traoreera/doctype#74, `process/champs-reserves.md`) sont une autre question, posée
APRÈS celle-ci : parmi les champs d'un document qu'il peut viser, lesquels cet appelant lit-il et écrit-il ? La réponse ne dépend
que de ses grants, jamais du document : elle n'a donc qu'un interprète, et aucun SQL.

Le SQL lit restrictions et partages en sous-requêtes. Seules les CIBLES des permissions de l'utilisateur (quel type, borné à quel type)
sont lues d'avance, une fois par transaction (`Query._know_restrictions`) : la clause n'est bâtie que pour elles, puisqu'elle vaut toujours
« vrai » ailleurs. Les valeurs permises restent lues par la sous-requête. Une restriction ajoutée vaut donc à la transaction suivante (pour
celle en cours, tout se passe comme si elle avait commencé juste avant) ; une permission écrite DANS la transaction vaut tout de suite. Le
Python, qui juge une valeur pas encore en base, reçoit ces faits chargés par l'appelant (`Facts`) et refuse de répondre sans eux.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal, Mapping

from .context import RequestContext
from xcore_doctype.core.errors import PermissionDenied
from xcore_doctype.core.schema import AUTHENTICATED, DocTypeDef

Action = Literal["read", "write", "create", "delete", "submit", "cancel", "import", "export", "print", "email", "restore"]
ACTIONS: tuple[Action, ...] = ("read", "write", "create", "delete", "submit", "cancel", "import", "export", "print", "email", "restore")
DISCOVERY_ACTIONS: tuple[Action, ...] = ("read", "write", "create", "delete", "submit", "cancel")
# Le DocType des restrictions (plugin `system`) et les actions qu'un partage ouvre.
USER_PERMISSION = "User Permission"
SHARED_ACTIONS: frozenset[str] = frozenset({"read", "write"})


@dataclass(frozen=True, slots=True)
class Facts:
    """Ce que la base sait de CET utilisateur pour UN document, chargé par l'appelant pour l'interprète Python : ses restrictions qui
    valent pour ce type (DocType ciblé -> valeurs permises), et si le document lui est partagé au niveau de l'action."""

    restrictions: Mapping[str, frozenset[str]] = field(default_factory=dict)
    shared: bool = False


@dataclass(frozen=True, slots=True)
class Clause:
    """ET de conditions sur un document. Au moins une condition (sinon c'est `Scope.unrestricted`)."""

    owner: str | None  # `owner` du document doit valoir ceci
    match: tuple[str, frozenset[str]] | None  # (champ, valeurs) : data[champ] doit être l'une d'elles (jamais vide)


@dataclass(frozen=True, slots=True)
class Scope:
    action: Action
    clauses: tuple[Clause, ...] = ()  # OU des clauses
    unrestricted: bool = False  # une règle sans condition : tous les documents du tenant (avant les restrictions)
    doctype: str | None = None
    user: str | None = None
    # Les permissions utilisateur qui PEUVENT s'appliquer : (DocType ciblé, champ Lien) ; champ `None` = le nom du document lui-même.
    restrict: tuple[tuple[str, str | None], ...] = ()
    share: bool = False  # les documents partagés avec `user` s'ajoutent (en écriture : les partages qui l'autorisent)

    @classmethod
    def everything(cls, action: Action) -> "Scope":
        """Contexte système, ou lecture interne d'un hook de confiance. Jamais issu d'un utilisateur."""
        return cls(action, unrestricted=True)

    @property
    def granted(self) -> bool:
        """Un RÔLE accorde l'action (sur une partie au moins des documents). Un partage seul ne compte pas : voir `require(single=True)`."""
        return self.unrestricted or bool(self.clauses)

    @property
    def level(self) -> Literal["all", "restricted", "none"]:
        return "all" if self.unrestricted else "restricted" if self.clauses else "none"

    def allows(self, owner: str, data: Mapping[str, object], *, name: str | None = None, facts: Facts | None = None) -> bool:
        """Le même prédicat que le SQL de `Query`, en Python. `facts` est OBLIGATOIRE dès que restrictions ou partage peuvent jouer : sans
        eux la réponse serait fausse, on refuse de la donner (une erreur de programmation, pas un refus d'accès)."""
        if (self.restrict or self.share) and facts is None:
            raise RuntimeError("Scope.allows : restrictions et partages non chargés (Facts)")
        role = self.unrestricted or any(
            (c.owner is None or c.owner == owner)
            and (c.match is None or data.get(c.match[0]) in c.match[1])
            for c in self.clauses
        )
        if role and self.restrict:
            role = within_restrictions(self.restrict, facts.restrictions if facts else {}, data, name)
        return role or (self.share and facts is not None and facts.shared)


def within_restrictions(restrict: tuple[tuple[str, str | None], ...], allowed: Mapping[str, frozenset[str]], data: Mapping[str, object], name: str | None) -> bool:
    """Chaque champ concerné par une restriction de l'utilisateur vaut une valeur permise, ou rien (un lien vide passe ; un nom pas encore
    attribué, à la création, aussi)."""
    for target, fieldname in restrict:
        values = allowed.get(target)
        if values is None:
            continue
        value = name if fieldname is None else data.get(fieldname)
        if value is None or value == "":
            continue
        if value not in values:
            return False
    return True


@dataclass(frozen=True, slots=True)
class FieldAccess:
    """Ce que les droits PAR CHAMP retirent à UN appelant sur UN DocType (traoreera/doctype#74, process/champs-reserves.md).

    `hidden` : les champs qu'il ne lit pas — donc qu'il n'écrit pas non plus ; `read_only` : ceux qu'il lit sans pouvoir les changer.
    Contrairement à `Scope`, ce droit ne dépend QUE de l'appelant (ses grants), jamais du document : il n'a donc qu'un interprète, en
    Python, appliqué AVANT la requête (un filtre, un tri ou un agrégat sur un champ caché est refusé, il n'atteint jamais le SQL ni
    son jumeau en mémoire) et APRÈS elle (la valeur est retirée de ce qui sort). Rien à garder équivalent entre deux langages.
    """

    hidden: frozenset[str] = frozenset()
    read_only: frozenset[str] = frozenset()

    @property
    def locked(self) -> frozenset[str]:
        """Tout ce qu'il ne peut pas écrire."""
        return self.hidden | self.read_only

    def __bool__(self) -> bool:
        return bool(self.hidden or self.read_only)

    def readable(self, data: Mapping[str, object]) -> dict[str, object]:
        """`data` sans les champs cachés : la clé DISPARAÎT (jamais `null`, jamais un masque — une clé absente ne dit rien de la valeur,
        pas même qu'il y en a une)."""
        if not self.hidden:
            return dict(data)
        return {k: v for k, v in data.items() if k not in self.hidden}


EVERY_FIELD = FieldAccess()


def field_access(defn: DocTypeDef, ctx: RequestContext) -> FieldAccess:
    """Les champs de `defn` fermés à cet appelant. Le contexte SYSTÈME (hooks de confiance, `tx`, tâches, lecteurs internes) voit et
    écrit tout : c'est du code du serveur, pas une réponse faite à quelqu'un. Écrire exige de lire ; `[]` ne l'ouvre à personne."""
    guarded = defn.guarded_fields
    if ctx.is_system or not guarded:
        return EVERY_FIELD
    held = ctx.permissions
    hidden: set[str] = set()
    read_only: set[str] = set()
    for f in guarded:
        read, write = f.read_grants, f.write_grants
        if read is not None and not (read & held):
            hidden.add(f.fieldname)
        elif write is not None and not (write & held):
            read_only.add(f.fieldname)
    return FieldAccess(frozenset(hidden), frozenset(read_only))


def stored_kind(defn: DocTypeDef) -> bool:
    """Restrictions et partages ne concernent que les documents STOCKÉS ici, adressables un par un."""
    return defn.source is None and not defn.single and not defn.istable


def scope_for(defn: DocTypeDef, ctx: RequestContext, action: Action) -> Scope:
    if ctx.is_system:
        return Scope.everything(action)
    held, user = ctx.permissions, ctx.user_id
    extra: dict[str, object] = {"doctype": defn.name}
    if user is not None and stored_kind(defn):
        links = tuple((str(f.options), f.fieldname) for f in defn.fields if f.fieldtype == "Link")
        extra.update(user=user, restrict=((defn.name, None), *links), share=action in SHARED_ACTIONS)
    clauses: list[Clause] = []
    for rule in defn.rules_for(action):
        if rule.grant != AUTHENTICATED and rule.grant not in held:
            continue
        if rule.grant == AUTHENTICATED and user is None:
            continue
        owner = None
        if rule.if_owner:
            if user is None:
                continue
            owner = user
        match = None
        if rule.match is not None:
            if rule.match.provider is not None:
                values = ctx.scopes.get(rule.match.provider, frozenset())
            else:
                value = ctx.user_attr(rule.match.principal_attr)
                values = frozenset((value,)) if isinstance(value, str) and value else frozenset()
            if not values:
                continue  # rien à comparer : la ligne n'accorde rien
            match = (rule.match.field, values)
        if owner is None and match is None:
            return Scope(action, unrestricted=True, **extra)  # type: ignore[arg-type]
        clause = Clause(owner, match)
        if clause not in clauses:
            clauses.append(clause)
    return Scope(action, tuple(clauses), **extra)  # type: ignore[arg-type]


def require(scope: Scope, *, single: bool = False) -> Scope:
    """Aucune règle n'accorde l'action à ses rôles : refus global (403), indépendant du document. `single` : on vise UN document nommé
    (lire, modifier) ; un partage peut alors l'ouvrir sans rôle sur le type, et un document non partagé répond « introuvable » comme ailleurs."""
    if not scope.granted and not (single and scope.share):
        raise PermissionDenied()
    return scope
