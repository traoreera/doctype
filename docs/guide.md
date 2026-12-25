# Guide xcore-doctype : configurer, créer un plugin, utiliser le moteur

Ce guide explique, dans l'ordre où on en a besoin :

1. [Installer et configurer](#1-installer-et-configurer) une instance xcore avec xcore-doctype ;
2. [Créer un plugin métier](#2-créer-un-plugin-métier) (DocTypes, Python, espace, extension du Desk, gabarits d'impression) ;
3. [Utiliser xcore-doctype](#3-utiliser-xcore-doctype) depuis un plugin (services Python, hooks), par l'API HTTP et par le Desk.

Le plugin complet qui sert d'exemple de bout en bout est [`examples/biblio`](../examples/biblio) : des livres et leurs emprunts, en
YAML + Python + JavaScript. Chaque section y renvoie.

---

## 1. Installer et configurer

### 1.1 Ce qu'il faut

- Python **3.14** et une instance **xcore ≥ 2.11.2** (`xcoreruntime`, la version de la pile : `process/doctype.md` D32) ;
- une base **asynchrone** : `sqlite+aio` (développement) ou `postgresql+aio` (production, avec l'extra `[postgres]`) ;
- un plugin d'authentification nommé **`auth`** (xauth) : c'est lui qui délivre les jetons et reçoit les grants.

```bash
pip install xcore-doctype            # le wheel embarque le Desk
pip install "xcore-doctype[pdf]"     # + l'impression PDF (optionnelle)
pip install "xcore-doctype[postgres]" # + asyncpg pour PostgreSQL
```

### 1.2 Poser le plugin dans l'instance

xcore découvre les plugins **par dossier** : `pip install` seul ne charge rien. La commande `install` dépose le plugin et vérifie
l'instance :

```bash
xcore-doctype install ./app          # ./app = plugins.directory de votre integration.yaml
```

Elle écrit :

| Dossier | Contenu | Réécrit à chaque `install` ? |
|---|---|---|
| `app/xcore-doctype/` | le moteur (`plugin.yaml` + un petit `src/main.py`) | le code oui, **`plugin.yaml` non** (c'est votre copie, gardée sauf `--force`) |
| `app/system/` | les réglages de base (`System Settings`), les règles de notification, les restrictions d'utilisateur | oui (un fichier que vous y ajoutez est gardé, avec un avertissement) |
| `app/xlicense/`, `app/xpulse/`, `app/xprint/`, `app/xflow/` | la plateforme : licences/modules, temps réel, gabarits d'impression des pièces ERP, automatisations | le code oui, `plugin.yaml` non |

Puis elle affiche un diagnostic (`xcore-doctype doctor` le refait à tout moment) : base synchrone, `xcore.setup(app)` manquant,
tenancy incohérente, plugin `auth` absent, manifeste qui ferme encore les extensions…

#### Mettre à jour

```bash
pip install -U xcore-doctype
xcore-doctype upgrade ./app      # serveur arrêté
```

`upgrade` sauvegarde toute l'instance dans `sauvegardes/<date>/`, repose les plugins du paquet, ajoute à vos manifestes ce que la version demande
(vos valeurs et vos commentaires restent), puis vérifie. Si quelque chose ne va pas : `xcore-doctype rollback sauvegardes/<date> --yes`.
`xcore-doctype backup ./app` fait la sauvegarde seule. Le serveur en fait aussi une chaque nuit (`doctype.nightly_backup`) : son état se lit dans
« Sauvegardes ». Elle contient vos comptes et vos secrets. Réglez `copy_to` vers un autre disque, sinon une panne emporte tout, et
`alert_email` pour recevoir un e-mail la nuit où elle échoue, puis un autre la première nuit où elle remarche.
Le détail : `process/mise-a-jour.md`.

### 1.3 `integration.yaml` (l'hôte xcore)

Les points qui comptent pour xcore-doctype :

```yaml
app:
  plugin_prefix: "/app"          # les routes du moteur seront sous /app/xcore-doctype

tenancy:
  enabled: true
  isolate_db: false              # OBLIGATOIRE : l'isolation est la colonne tenant_id (sinon HTTP et IPC divergent)
  tenant_claim: tenant_id        # OBLIGATOIRE (xcore ≥ 2.11.2) : le claim des jetons d'xauth ; sinon 403 tenant_claim_required
  public_paths:                  # OBLIGATOIRE : ce qui se charge SANS jeton (xcore_doctype.public_paths() les donne)
    - /app/xcore-doctype/desk/*  #   le Desk (il mène à la connexion)
    - /app/xcore-doctype/files/* #   le contenu d'un fichier par URL signée
    # + les routes de connexion d'xauth (voir l'integration.yaml du dépôt) ; + public_paths(desk=config) si mount_desk

plugins:
  directory: ./app
  strict_trusted: false          # true en production : signez alors les plugins (xcli plugin security sign …)

services:
  databases:
    default:
      type: sqlite+aio           # ou postgresql+aio ; « sqlite » seul est l'adaptateur SYNCHRONE : refusé
      url: sqlite+aiosqlite:///./xcore.db
      connect_args: { timeout: 60 }   # SQLite seulement : attendre son tour 60 s pour écrire, au lieu d'échouer après 5
```

Un déploiement PostgreSQL qui a déjà tourné avec `isolate_db: true` a ses tables `xdt_*` dans le schéma `default`, pas dans `public`.
Avant de passer à `false` : arrêter le serveur, sauvegarder la base, vérifier que `public` ne contient aucune table `xdt_*`, puis déplacer
chaque table (`ALTER TABLE "default".xdt_document SET SCHEMA public;`, et de même pour toutes les autres `xdt_*`).

### 1.4 `main.py` (le point d'entrée)

```python
from contextlib import asynccontextmanager
from fastapi import FastAPI
from xcore import Xcore

xcore = Xcore(config_path="integration.yaml")

@asynccontextmanager
async def lifespan(app: FastAPI):
    await xcore.boot(app)
    yield
    await xcore.shutdown()

app = FastAPI(lifespan=lifespan)
xcore.setup(app)   # OBLIGATOIRE : installe le TenantMiddleware (sinon 500 tenant_middleware_missing)
```

Lancement : `uvicorn main:app`. Le Desk est alors servi sous `http://hôte/app/xcore-doctype/desk/`.

**Servir le Desk ailleurs** (à la racine d'un domaine, sous `/erp`…) :

```python
from xcore_doctype import Config, mount_desk

mount_desk(app, Config(path="/erp", api_base="/app/xcore-doctype", login_url="/app/auth/login"))
```

Le Desk monté lit la liste des extensions et l'annonce du temps réel chez le plugin : laissez `doctype.desk.enabled` à `true`.
Ses chemins doivent aussi être publics : `public_paths(desk=Config(path="/erp"))` donne la liste à mettre dans `tenancy.public_paths`
(à la racine, la liste EXACTE des fichiers du Desk, jamais `/*`).

### 1.5 Le manifeste du moteur (`app/xcore-doctype/plugin.yaml`, bloc `doctype:`)

C'est **votre** copie : `install` ne la réécrit pas. Les réglages courants :

```yaml
doctype:
  enforce_tenant_binding: true   # false SEULEMENT si tenancy.enabled est false
  tenant_claim: tenant_id
  timezone: Africa/Abidjan       # fuseau des séries de numérotation ({YYYY}…) et de « aujourd'hui »
  language: fr                   # fr | en : l'écran de connexion, et une organisation qui n'a pas choisi sa langue
  # translations_dirs: [./translations]   # les traductions de VOS DocTypes d'opérateur
  rls: false                     # PostgreSQL : Row Level Security en plus (rôle de connexion ordinaire exigé)
  doctypes_dirs: []              # VOS DocTypes d'opérateur (les plugins apportent les leurs autrement, §2)
  directory:   { provider: xauth }           # annuaire des membres (assignations, mentions) ; none pour s'en passer
  notifications: { provider: xauth, email: true, desk_url: https://erp.example.com/app/xcore-doctype/desk/ }
  desk:
    enabled: true
    login_url: auth              # « auth » = <préfixe>/auth/login ; null = jeton collé (développement)
    # extensions: [sales]        # absent = toutes les extensions déclarées par les plugins ; [] = aucune
    # developer_mode: true       # le constructeur de DocTypes à l'écran (développement seulement)
```

Les actions d'**opérateur** (`ops.history.purge`, `ops.trash.purge`) sont fermées : décommentez leur ligne dans `permissions:` pour les
ouvrir. Elles exigent aussi un jeton qui porte le grant `cross_tenant_grant`.

### 1.6 Réglages de l'organisation (dans le Desk)

**Paramètres › Général** (DocType `System Settings` du plugin `system`, réservé aux administrateurs) : nom, logo, couleur, format de
date, langue, et la section **Impression** — le **fond PDF** (votre papier à en-tête : logo, coordonnées, pied de page, mentions),
les pages où il s'applique et les zones réservées en haut et en bas. Toutes les impressions s'impriment par-dessus.

### 1.7 Développement dans ce dépôt

```bash
make install   # poetry install + pnpm install (ui/)
make dev       # backend :8000 + Vite :5173, rechargement à chaud ; identifiants dans .env
make check     # build du Desk + tous les tests : à lancer avant de rendre un travail
```

---

## 2. Créer un plugin métier

Un plugin métier **apporte ses données** (DocTypes) au moteur ; il n'écrit ni SQL, ni route CRUD, ni écran de formulaire. Arborescence
type (celle de `examples/biblio`) :

```
mon_module/
├── plugin.yaml          # le manifeste xcore
├── src/main.py          # charge le tout, déclare les grants, fournit les hooks
├── doctypes/*.yaml      # les types de documents (OBLIGATOIRE)
├── workspaces/*.yaml    # la page d'accueil du module dans le Desk (facultatif)
├── print/*.yaml         # des gabarits d'impression livrés (facultatif)
├── extends/*.yaml       # des champs ajoutés aux DocTypes d'un AUTRE plugin (facultatif)
├── translations/*.yaml  # les libellés traduits (facultatif)
└── desk/index.js        # une extension JavaScript du Desk (facultatif)
```

> **Règle des noms.** Le nom du plugin est `[a-z0-9_]+` (pas de tiret) et chaque DocType déclare `module: <nom du plugin>` : c'est
> l'espace de noms de ses grants (`biblio:livre:read`). Les workspaces et traductions vivent **à côté** de `doctypes/`, jamais dedans
> (tout fichier de `doctypes/` est lu comme un DocType).

### 2.1 Le manifeste (`plugin.yaml`)

```yaml
name: biblio
version: 0.1.0
framework_version: ">=2.11.0,<3.0.0"   # xcore compare à SON __version__ (2.11.0 dans le paquet 2.11.2) ; « <3 » seul est refusé
execution_mode: trusted          # un plugin en bac à sable n'a pas accès aux services du moteur
entry_point: src/main.py
requires: [xcore-doctype, auth]  # le moteur fournit les services ; auth reçoit les grants
permissions:                     # sans ce bloc, xcore refuse toute action du plugin
  - { resource: "biblio.*", actions: ["execute"], effect: allow }
```

Citez entre guillemets toute `description:` qui contient « `: ` » : un manifeste YAML invalide est ignoré avec un simple avertissement,
et ses hooks n'existent alors jamais (chaque sauvegarde répond 503).

### 2.2 Un DocType (`doctypes/livre.yaml`)

```yaml
schema_version: 1
name: Livre
label: Livre
module: biblio                   # = le nom du plugin
icon: book                       # un nom PrimeIcons, sans « pi- »
title_field: titre               # ce qu'un lien affiche à la place de l'identifiant
fields:
  - { fieldname: titre,  label: Titre,  fieldtype: Text,   required: true, in_list_view: true }
  - { fieldname: auteur, label: Auteur, fieldtype: Text,   in_list_view: true }
  - { fieldname: genre,  label: Genre,  fieldtype: Select, options: [Roman, Essai, BD], default: Roman }
  - { fieldname: isbn,   label: ISBN,   fieldtype: Text,   unique: true }
layout:
  - { section: Le livre, columns: [[titre, auteur], [genre, isbn]] }
```

**Types de champ** : `Text`, `LongText`, `TextEditor`, `Code`, `Int`, `Number`, `Percent`, `Decimal`, `Currency`, `Rating`, `Date`,
`Datetime`, `Time`, `Duration`, `Boolean`, `Select`, `Link`, `DynamicLink`, `Table`, `Color`, `Image`, `Attach`, `JSON`, `Password`.
Un montant est un `Decimal`/`Currency` (avec `decimals:`), jamais un `Number` : il est exact.

**Ce qu'un DocType sait déclarer**, sans une ligne de Python :

| Besoin | Clé YAML |
|---|---|
| Numérotation sans trou | `naming: { series: "FA-{YYYY}-{#####}" }` (ou `prompt`, `{field: code}`, `hash`) |
| Champ visible/obligatoire/en lecture seule selon une condition | `depends_on`, `mandatory_depends_on`, `read_only_depends_on` (`"statut == 'Rendu'"`) |
| Lien vers un autre type | `fieldtype: Link, options: Client` (+ `link_filters`, `target_status`) |
| Aider à remplir un champ texte qui attend un nom technique | `picker: doctype` (un type), `field` / `condition` / `template` avec `picker_from: <champ du type>`, `member`, `channel`, `report` : le Desk propose un choix, la valeur reste un texte que vos hooks jugent |
| Lignes (un tableau dans le document) | `fieldtype: Table, options: Ligne Facture` + un DocType `istable: true` |
| Valeur copiée d'un document lié | `fetch_from: client.adresse` |
| Calcul | `compute: "qty * rate"`, `"total + taxes - remise"`, `"sum(items.amount)"` |
| Document validé puis figé | `submittable: true` (brouillon → soumis → annulé, `amend`) |
| Circuit d'approbation | `workflow: { states, transitions }` |
| Onglets dans le formulaire | `tab:` sur les sections du `layout` |
| Vues | `views: { kanban, calendar, gantt, dashboard }` |
| Droits autres que la convention | `permissions: { read: [...], write: [...], create: [...], delete: [...] }` |
| Restaurer de la corbeille sans pouvoir créer | `permissions: { create: [], restore: ["mon_module:mon_type:restore"] }` (sans `restore`, ce sont les règles de `create`) |
| Documents d'un périmètre (boîte, entrepôt, agence) | `match: { field: mailbox, provider: mail.mailboxes }` sur CHAQUE action à borner (`read`, `write`, `create`, `delete`…) ; le plugin fait `self.get_service("doctype_scopes").register(self.ctx.name, "mail.mailboxes", fonction)`, `async def fonction(ctx) -> list[str]`, et `unregister_owner` au déchargement. Liste vide ou fonction en échec : aucun accès |
| Lectures fréquentes d'un type qui grossit (un journal) | `indexes: [[compte, date], [piece]]` : voir 2.9 |
| Champ réservé à certains (un salaire, une marge) | `permissions: { read: [...], write: [...] }` sur le CHAMP : voir 2.8 |

**Droits par convention** (sans bloc `permissions`) : `<module>:<doctype>:read`, `…:write` (créer et modifier), `…:delete`, et pour un
type soumettable `…:submit` / `…:cancel`. Le nom du type est mis en minuscules, les espaces deviennent `_` (`Stock Entry` →
`stock:stock_entry:read`).

### 2.3 Le Python (`src/main.py`)

```python
from pathlib import Path
from xcore.sdk import AutoDispatchMixin, TrustedBase
from xcore_doctype import DocumentValidationError, HookEvent

ROOT = Path(__file__).resolve().parent.parent

class Plugin(AutoDispatchMixin, TrustedBase):
    async def on_load(self) -> None:
        # 1. Les hooks D'ABORD : un type dont un hook manque refuse ses sauvegardes (503).
        hooks = self.get_service("doctype_hooks")
        hooks.register("biblio.verifie_dates", self.verifie_dates, owner=self.ctx.name)

        # 2. Les définitions, dans cet ordre.
        registry = self.get_service("doctype_registry")
        registry.load_dir(self.ctx.name, ROOT / "doctypes")              # tout ou rien
        registry.load_extensions(self.ctx.name, ROOT / "extends")         # si le dossier existe
        registry.load_workspaces(self.ctx.name, ROOT / "workspaces")
        registry.load_print_templates(self.ctx.name, ROOT / "print")
        registry.load_translations(self.ctx.name, ROOT / "translations")
        registry.load_desk(self.ctx.name, ROOT / "desk")

        # 3. UN seul rbac.declare, tiré du YAML : rien n'est retapé à la main.
        grants = self.get_service("doctype_grants").for_plugin(self.ctx.name)
        await self.ctx.events.emit("rbac.declare", {"plugin": self.ctx.name, "grants": grants}, source=self.ctx.name)

    async def on_unload(self) -> None:
        self.get_service("doctype_hooks").unregister_owner(self.ctx.name)
        self.get_service("doctype_registry").unregister_owner(self.ctx.name)

    async def verifie_dates(self, event: HookEvent) -> None:
        if event.data.get("rendu_le") and event.data["rendu_le"] < event.data.get("sortie", ""):
            raise DocumentValidationError("Retour avant la sortie",
                details=[{"field": "rendu_le", "msg": "Ne peut pas précéder la sortie", "type": "hook_rejected"}])
```

Ne chargez que les dossiers qui existent (un plugin YAML seul n'a que `load_dir` + `rbac.declare`). Le DocType cite ses hooks **par
nom** :

```yaml
hooks:
  validate: [biblio.verifie_dates]
  before_save: [biblio.duree]
```

### 2.4 La page du module (`workspaces/biblio.yaml`)

```yaml
schema_version: 1
name: biblio                     # = le plugin
label: Bibliothèque
icon: book
order: 30
blocks:
  - { type: number_card, label: Emprunts en cours, doctype: Emprunt, filters: { statut: En cours } }
  - { type: chart, label: Emprunts par mois, doctype: Emprunt, kind: bar, group_by: sortie, bucket: month, periods: 6 }
  - { type: shortcut, doctype: Emprunt, new: true }
```

Blocs : `header`, `paragraph`, `spacer`, `shortcut`, `number_card`, `chart`, `quick_list`, `card`, `extension`. Chaque utilisateur ne
voit que ce qu'il a le droit de lire. Un fichier avec `contributes_to: <autre module>` à la place de `name` ajoute des blocs à
l'espace d'un autre plugin.

#### Traduire ses textes (`translations/<langue>.yaml`)

Un plugin s'écrit dans UNE langue, la sienne ; un catalogue par autre langue traduit ses libellés. La clé est le texte source, tel que le
YAML l'écrit :

```yaml
# translations/en.yaml, pour un plugin écrit en français
messages:
  Emprunt: Loan
  Rendu le: Returned on
context:
  "Livre|Neuf": New              # « Type|texte » : seulement dans ce type ; il gagne sur la clé simple
```

Les catalogues de tous les plugins se réunissent : un mot court qui a ailleurs un autre sens s'écrit en contexte. Les valeurs stockées ne
changent jamais, seul leur libellé (options, états, actions). Un texte sans traduction s'affiche tel quel ; pour savoir lesquels :

```bash
xcore-doctype i18n ./mon_module --lang en                                   # la liste ; sort 1 s'il en manque (pour la CI)
xcore-doctype i18n ./mon_module --lang en --stub > /tmp/en.yaml             # un catalogue à compléter
xcore-doctype i18n ./app/* --lang fr                                        # tout un hôte
```

Un texte identique dans les deux langues se dit en l'écrivant (`Code: Code`). **La langue affichée** est celle que la personne a choisie
(« Mon profil »), sinon celle de l'organisation (Paramètres › Général), sinon celle de l'installation (`doctype.language`, §1.5). Une
organisation corrige aussi un libellé pour elle seule, à l'écran (Paramètres › Traductions). Les messages d'erreur ont
leur propre catalogue, ci-dessous.

#### Traduire ses messages d'erreur (`translations/errors/<langue>.yaml`)

Un refus s'écrit dans le code, en français, sans fonction de traduction : `raise DocumentValidationError(f"{doctype} « {name} » introuvable")`.
Le serveur traduit la phrase **finie** quand elle sort de l'API, dans la langue de la requête (`Accept-Language`). Le catalogue donne la
phrase du code, chaque valeur insérée remplacée par un trou numéroté dans l'ordre :

```yaml
# translations/errors/en.yaml
Titre obligatoire: Title required
"{1} « {2} » introuvable": "{1:t} “{2}” not found"
```

`{2}` recopie la valeur, c'est une donnée. `{1:t}` la traduit aussi : le libellé d'un type ou d'un champ, un morceau de phrase qui a sa
propre entrée, ou une liste de ceux-ci. Entre deux phrases qui conviennent, celle qui a le plus de texte fixe gagne. Une phrase sans entrée
part en français. Écrivez une phrase entière dans une f-string : un `.format()` à trous nommés ne se reconnaît pas, un mot seul que le code
insère (`"soumis"`) a besoin de sa propre entrée, et une phrase presque sans texte fixe (« Compte {1} ») s'écrit en face d'elle-même, sinon elle
traduirait à moitié d'autres messages. Le `code` de l'erreur ne change jamais : c'est lui qu'un programme lit. Une entrée fautive arrête le chargement.

```bash
xcore-doctype i18n ./mon_module --lang en --errors ./mon_module/src            # les phrases du code sans traduction, avec leur ligne
xcore-doctype i18n ./mon_module --lang en --errors ./mon_module/src --stub     # un catalogue à compléter
```

Les écritures du Desk passent par l'API du moteur : rien d'autre à faire. Pour les **routes à vous**, branchez la même sortie :

```python
registry = self.get_service("doctype_registry")
router = APIRouter(dependencies=[Depends(registry.localized_errors())])   # ce que vos routes refusent
registry.translate_error("Titre obligatoire", "en")                       # une phrase que vous renvoyez vous-même
```

Un appel IPC rend toujours le message d'origine : c'est un autre plugin qui le lit.

### 2.5 Un gabarit d'impression (`print/standard.yaml`)

```yaml
schema_version: 1
doctype: Facture
name: standard
label: Facture
page: { size: A4, orientation: portrait, top: 20, bottom: 20, left: 15, right: 15 }
blocks:
  - { type: title, text: "Facture {{ name }}" }
  - { type: fields, columns: 2, fields: [client, date, echeance] }
  - type: table
    field: lignes
    style: accent                # bordered | ruled | plain | striped | accent | boxed
    columns:
      - { field: article, width: 50 }
      - { field: qte, align: right, width: 15 }
      - { field: montant, align: right, width: 35 }
  - { type: totals, fields: [total_ht, tva, total_ttc] }
```

Exemples complets, en document libre (`content`, libellés en français) : le plugin
[`xprint`](../src/xcore_doctype/platform/xprint) livre devis, commande, facture, bon de livraison, commande fournisseur et reçu de
paiement pour les DocTypes ERP de `doctypes/`.

Blocs : `title`, `fields`, `table`, `totals`, `text`, `spacer`, `page_break`. Aucun code : `{{ name }}`, `{{ doctype }}` et
`{{ doc.<champ> }}` seulement. Sans gabarit, le moteur en fabrique un depuis le `layout` : aucun document n'est inimprimable. Chaque
organisation peut ensuite le refaire à l'écran (« Personnaliser l'impression ») ; le fond PDF vient de ses Paramètres.

#### Imprimer un état : des données qui ne sont pas un document

Une balance, un grand livre ou un livre de paie se **calculent** : ce ne sont pas des documents, mais ils s'impriment par la même
chaîne (gabarits, éditeur du Desk, langue et papier de l'organisation). Le plugin déclare leur **schéma** — pas un DocType : ni
stockage, ni droits, ni route — dans `print-sources/balance.yaml` :

```yaml
schema_version: 1
name: compta.balance            # <plugin>.<état>
label: Balance générale
grant: "compta:report:write"    # qui édite le gabarit de son organisation au Desk (absent : personne)
fields:
  - { fieldname: company, fieldtype: Text, label: Société }
  - { fieldname: total_debit, fieldtype: Currency, decimals: 2, options: XOF }
  - fieldname: lines
    fieldtype: Table
    columns:
      - { fieldname: account, fieldtype: Text, label: Compte }
      - { fieldname: debit, fieldtype: Decimal, decimals: 2, label: Débit }
example: { company: "Exemple SARL", lines: [{ account: "411000", debit: "100.00" }] }   # l'aperçu de l'éditeur
```

```python
registry.load_print_sources(self.ctx.name, dossier / "print-sources")   # AVANT load_print_templates
registry.load_print_templates(self.ctx.name, dossier / "print")         # un gabarit dit `doctype: compta.balance`

@router.get("/balance.pdf")
async def balance(request: Request):
    printer = await self.get_service("doctype_print").as_request(request)   # 401/403 comme l'API
    data = await compute_balance(...)            # VOTRE route juge qui voit l'état : c'est elle qui le calcule
    content, filename = await printer.pdf("compta.balance", data, title="Balance au 30/11/2026")
    return Response(content, media_type="application/pdf")
```

`printer.html(...)` rend l'aperçu (sans le moteur PDF) ; `doctype_print.system(tenant, raison)` sert une tâche planifiée. Types
admis : `Text`, `LongText`, `Int`, `Number`, `Percent`, `Decimal`, `Currency`, `Date`, `Datetime`, `Boolean`, `Select`, et `Table`
(5 000 lignes au plus). Un gabarit qui cite un champ absent est refusé **au chargement** ; des données qui portent une clé
inconnue du schéma sont refusées (`422 print_data_invalid`) plutôt qu'imprimées comme une case vide. L'éditeur s'ouvre sur
`#/print/compta.balance` pour qui porte le `grant`.

### 2.6 Une extension du Desk (`desk/index.js`)

```bash
xcore-doctype new-desk-extension ./app/biblio   # pose desk/index.js + README, prêt à charger
```

```js
import { defineComponent, h } from 'vue'
import { defineExtension, useDesk } from '@xcore-doctype/desk'

export default defineExtension({
  name: 'biblio',              // = le nom du plugin
  apiVersion: 1,
  setup(desk) {
    desk.routes.add({ path: 'retards', title: 'Retards', component: Retards })   // #/x/biblio/retards
    desk.form.panel({ doctype: 'Livre', title: 'Emprunts', component: LivreEmprunts })
    desk.form.action({ doctype: 'Livre', label: 'Prêter', run: ({ record, router }) => router.push(/* … */) })
  },
})
```

Un module ES écrit à la main (aucun build) : `vue` et `@xcore-doctype/desk` sont fournis par le Desk. Tout passe par l'API avec la
session de l'utilisateur : ses droits s'appliquent. L'extension est servie dès que le plugin l'a déclarée par `load_desk` (sauf si
l'opérateur restreint la liste). Une extension qui plante affiche une notification et n'arrête jamais le Desk.

### 2.7 Vérifier avant de livrer

```bash
xcore-doctype check ./mon_module/doctypes --owner mon_module                 # DocTypes + espaces + extensions + desk/
xcore-doctype check ./sales/doctypes --owner sales --with ./stock/doctypes    # avec les types des plugins qu'il `requires`
```

Puis : lien symbolique dans `app/` (`ln -s ../mon_module app/mon_module`), relance, et attribuez les grants `mon_module:*` à un rôle
(Paramètres › Système › Rôles). L'organisation qui crée son espace les reçoit d'office.

### 2.8 Réserver un champ (droits par champ)

Masquer un champ dans le Desk (`hidden`, `depends_on`) n'est pas une protection : la valeur reste dans la réponse de l'API. Pour qu'un
champ ne soit lu ou écrit que par certains, on le dit dans le YAML, et c'est le SERVEUR qui l'applique à chaque porte :

```yaml
fields:
  - fieldname: salaire
    label: Salaire
    fieldtype: Currency
    permissions:
      read:  [mon_module:employe:salaire_lire]        # en plus de pouvoir lire le document
      write: [mon_module:employe:salaire_ecrire]      # en plus de le lire ; absent : qui le lit l'écrit
  - { fieldname: echelon, fieldtype: Text, permissions: { write: [mon_module:employe:echelon_ecrire] } }   # lu par tous
  - { fieldname: primes, fieldtype: Table, options: Prime, permissions: { read: [mon_module:employe:salaire_lire] } }   # la table entière
```

- Les grants sont déclarés avec les autres par `doctype_grants.for_plugin(...)` : rien à ajouter dans `main.py`. Donnez-les ensuite à
  un rôle. `[]` ne l'ouvre à personne (seuls vos hooks y écrivent).
- Qui n'a pas le grant de lecture **ne reçoit pas la valeur** : fiche, liste, historique, corbeille, impression, fichier, connexions.
  Filtrer, trier, sommer ou regrouper sur ce champ répond `403 field_not_readable`. Écrire un champ réservé sans le grant répond
  `403 field_not_writable` (API, lot, import CSV) ; enregistrer la fiche ne vide pas ce qu'on ne voit pas, le serveur le garde.
- `/meta` ne contient pas un champ que l'utilisateur ne lit pas, et marque `access: read | write` ceux qui sont réservés : le Desk
  suit, sans rien décider.
- Au chargement, ce qui révélerait le champ par un détour est refusé : il ne peut pas être le titre, le nom, un champ de vue ni une
  condition de transition ; un calcul, une condition, un `fetch_from` ou un `link_filters` qui le lit doit être au moins aussi réservé.
- Dans une table, on réserve le champ `Table` du parent, pas une colonne (un champ de ligne refuse `permissions`).
- Vos **hooks** voient et écrivent tout (c'est là que vit la règle métier). Une **route** de votre plugin qui rend un document passe
  par `doctype_writer.as_request(request)` pour que ces droits s'appliquent ; `writer.system` et `doctype_documents` voient tout.

Le contrat complet, porte par porte, et ses limites : `process/champs-reserves.md`.

### 2.9 Garder un gros type rapide (`indexes:`)

Tous les documents vivent dans une table commune. Un type qui grossit sans fin (un journal, des écritures, des mouvements) déclare ce
qu'on y cherche le plus ; le moteur pose les index en base, tout seul, peu après le chargement :

```yaml
name: Ecriture
indexes:
  - [compte, date]     # « ce compte », et « ce compte en mars » ; pas « mars » tout seul
  - [piece]            # les écritures d'une pièce
```

- L'ORDRE compte : d'abord les champs qu'on fixe, puis celui qu'on borne. Au plus 6 index de 4 champs : chacun se paie à chaque écriture.
- Champs admis : liens, `Select`, dates et heures, un `Text` avec `format` (sauf `url`), et `docstatus`, `workflow_state`, `creation`,
  `modified`, `owner`. Un texte libre, un nombre ou un montant est refusé au chargement, avec la raison.
- Un index ne change jamais une réponse. S'il manque ou que la base le refuse (`document index not updated` au journal), on lit lentement.
- Pendant qu'un index se construit sur une grosse table, les enregistrements attendent (sous SQLite, 5 s au plus sans le
  réglage `connect_args` de 1.3) : faites la première mise à jour hors des heures de saisie.
- Mettez le moteur à jour AVANT le plugin : une version qui ne connaît pas `indexes:` refuse le YAML.

La mesure, les pièges et les limites : `process/index-declares.md`.

---

## 3. Utiliser xcore-doctype

### 3.1 Depuis un plugin : les services

| Service | À quoi il sert |
|---|---|
| `doctype_registry` | charger ses définitions (`load_dir`, `load_workspaces`, `load_print_sources`, `load_print_templates`, `load_extensions`, `load_translations`, `load_desk`) et les retirer (`unregister_owner`) |
| `doctype_hooks` | enregistrer ses hooks par nom (`register(nom, coroutine, owner=…)`) |
| `doctype_grants` | la liste des grants de ses DocTypes, prête pour `rbac.declare` (`for_plugin(nom)`) |
| `doctype_writer` | **écrire** : `await writer.as_request(request)` dans une route du plugin (droits de l'utilisateur), `writer.system(plugin, tenant, raison)` pour une tâche planifiée (seulement les types du plugin) |
| `doctype_print` | **imprimer un état** (des données calculées, pas un document) : `await printers.as_request(request)` puis `.html(source, data, title=…)` / `.pdf(…)`, voir §2.5 |
| `doctype_jobs` | **tâches de fond avec reprise, et tâches récurrentes** (`daily_at=`, `every=`) : `register(plugin, tâche, coroutine)` puis `await jobs.enqueue(tenant, "<plugin>.<tâche>", payload, key=…)`, voir ci-dessous |
| `doctype_documents` | **lire** en contexte système, nommé par sa raison : `system(tenant, raison).list(…) / .get(…) / .find(…) / .sum(…)` |
| `doctype_sources` | brancher une source externe pour un DocType virtuel (`source: <nom>`) |
| `doctype_notifier` | **prévenir quelqu'un** (sa cloche) : `await notifier.notify(tenant, [id ou e-mail], title=…, message=…, link=…)`, voir §3.6 |
| `doctype_channels` | déclarer un **canal de notification** (WhatsApp, SMS…) : `register(plugin, nom, coroutine, listen_all=…)`, voir §3.6 |

Méthodes du *writer* : `get`, `list`, `create`, `update`, `submit`, `cancel`, `amend`, `transition`, `delete`, et `ensure(doctype,
data, unique=<champ>)` pour une tâche rejouable (crée ou retrouve, sans doublon même en concurrence).

Pour **lire beaucoup** (un état qui relit un mois de grand livre), pas `list` : c'est la page d'un écran, qui recompte tout ce qui
répond et relit ce qui précède — relire un type page après page coûte le carré de sa taille. Le *writer* et le lecteur
(`doctype_documents`) ont deux lectures EN UNE PASSE, avec les droits de leur contexte (périmètre, champs réservés) :

- `await docs.find("GL Entry", {"account": compte, "posting_date": ["in", jours]}, order_by="posting_date")` → TOUS les documents
  qui répondent, en une instruction, sans compte ni décalage. Au plus `limit` (100 000 par défaut, `MAX_SCAN`) : au-delà, un
  REFUS `too_many_documents` (resserrez les filtres), jamais une lecture tronquée en silence ;
- `await docs.sum("GL Entry", "debit", filtres)` → un `Decimal` exact, et `sum(…, by="account")` → `{compte: Decimal}` en une
  seule lecture : les sommes de `tx.sum`, avec les droits de l'utilisateur (un champ qu'il ne lit pas ne se somme pas).

```python
@router.post("/reception-rapide")
async def reception(request: Request, body: dict):
    docs = await self.get_service("doctype_writer").as_request(request)   # 401/403 comme l'API
    entry = await docs.create("Stock Entry", {"purpose": "Réception", "items": body["items"]})
    return await docs.submit("Stock Entry", entry["name"], version=entry["version"])
```

#### Un travail long : les tâches de fond

Un hook a un délai. Ce qui est long (installer un plan comptable, une paie en lot, un import) ou sort du système (un courriel)
se dépose comme **tâche de fond** : exécutée hors de la requête, avec un état lisible, et **reprise après un arrêt du serveur**.

```python
async def on_load(self):
    jobs = self.get_service("doctype_jobs")
    jobs.register(self.ctx.name, "install_chart", self.install_chart, grant="accounts:company:write")

async def install_chart(self, job):            # job.payload, job.tenant_id, job.attempt, job.writer
    for i, account in enumerate(accounts_of(job.payload["company"])):
        await job.writer.ensure("Account", account, unique="code")     # REJOUABLE : pas de doublon à la reprise
        await job.progress(f"{i + 1}/{len(accounts)} comptes")

# depuis un hook d'après-commit ou une route :
job = await jobs.enqueue(tenant, "accounts.install_chart", {"company": name}, key=f"chart:{name}", owner=user)
# depuis un hook transactionnel (on_submit…) : la tâche part ou tombe AVEC le document
await event.tx.enqueue("accounts.send_invoice", {"invoice": event.name}, key=f"mail:{event.name}")
```

- `key` : tant qu'une tâche de cette clé est en attente ou en cours, `enqueue` la **rend** au lieu d'en créer une autre.
- États `pending` → `running` → `done` | `failed`. Un essai qui échoue est retenté plus tard (recul doublé à chaque fois), `max_attempts`
  fois au plus (5 par défaut), reprises après arrêt comprises.
- `job.writer` est `doctype_writer.system(<plugin>, tenant, "job:<nom>")` : il n'écrit que les types du plugin.
- Une tâche s'exécute **au moins une fois** : écrivez-la rejouable (`ensure`, un champ `unique`). `job.attempt > 1` signale une reprise.
- Le payload porte des identifiants (64 Ko au plus) et n'est jamais rendu par l'API.
- Au Desk : `#/jobs` montre les tâches que l'utilisateur peut voir (les siennes, et celles dont il porte le `grant`) ; `useJob(api, () => id)`
  du SDK suit une tâche jusqu'à sa fin dans une extension. API : `GET /jobs`, `GET /jobs/{id}`, `POST /jobs/{id}/retry`.

#### Une tâche qui revient : chaque nuit, toutes les quinze minutes

Ce qui dépend d'une DATE ne doit pas attendre que quelqu'un touche la pièce : une facture échue hier est en retard ce matin. Une
tâche se déclare avec son rythme, et c'est le moteur qui la dépose — une fois par organisation et par période :

```python
async def on_load(self):
    jobs = self.get_service("doctype_jobs")
    jobs.register(self.ctx.name, "daily", self.daily, daily_at="02:30")     # chaque jour, à l'heure de `doctype.timezone`
    jobs.register(self.ctx.name, "fetch", self.fetch, every=900)            # toutes les 15 minutes (60 secondes au moins)

async def daily(self, job):                    # job.tenant_id : l'organisation ; job.period : « 2026-11-26 » ; job.writer
    ...
```

- **Pour qui** : les organisations qui ont au moins un document d'un type de VOTRE plugin. Rien à déclarer, rien à tenir à jour :
  le moteur le note à chaque écriture (table `xdt_presence`), et reprend d'une instruction les documents écrits avant cette version.
  Une organisation qui apparaît en cours de période attend la suivante.
- **Une fois par période, quel que soit le nombre de processus** : c'est la base qui tranche (`xdt_job_schedule`). Il n'y a ni
  Redis ni verrou à installer, et l'ordonnanceur d'xcore n'est pas employé.
- **Écrivez la tâche sur l'ÉTAT, jamais sur l'événement** : « tout ce qui est échu », pas « ce qui échoit aujourd'hui ». Un serveur
  arrêté trois nuits dépose UNE tâche à son retour, pas trois ; et une tâche encore en cours quand la période suivante arrive n'est
  pas doublée. `job.period` dit ce qui l'a déclenchée, il ne dit pas quoi traiter.
- **Pour changer l'état d'une pièce SOUMISE**, la tâche soumet SA pièce (un « arrêté du jour » de votre module, nommé par sa
  date : le rejouer ne crée rien), dont le hook `on_submit` écrit le reste par `event.tx`. `job.writer` seul ne le peut pas : il a
  les droits d'un client, et un champ d'état est en lecture seule.
- **Son journal est borné** : ses tâches finies sont gardées `keep_days` jours (30 par défaut), puis retirées. Les tâches
  ORDINAIRES (celles que vous déposez vous-même par `enqueue` ou `tx.enqueue`) le sont aussi : une tâche finie reste lisible
  `doctype.jobs.keep_days` jours (90 par défaut ; `false` : jamais retirée), puis sort du journal. Une tâche en attente ou en
  cours n'est jamais retirée. Ce que la tâche a ÉCRIT (ses documents) n'est pas touché : n'y rangez pas ce que vous voulez garder.
- **Un bouton « lancer maintenant »** dépose la même tâche avec la clé de l'ordonnanceur — elle ne doublera pas celle qui tourne :
  `await jobs.enqueue(tenant, "<plugin>.daily", key=RECURRING_KEY, owner=user)` (`from xcore_doctype.jobs import RECURRING_KEY`).
- `doctype.jobs.recurring: false` les suspend toutes (une maintenance) ; les autres tâches continuent.

### 3.2 Les hooks

| Moment | Ce que le hook peut faire |
|---|---|
| `validate` | refuser (`raise DocumentValidationError`, 422) ; `data` en lecture seule |
| `before_save` / `before_insert` | modifier `event.data` en place (revalidé ensuite) |
| `after_save` / `after_insert` / `after_delete` | réagir après le commit (une erreur est journalisée, rien n'est défait) |
| `on_submit` / `before_cancel` / `on_cancel` / `on_update_after_submit` / `on_trash` | écrire **d'autres** documents dans la MÊME transaction par `event.tx` |

`event.tx` : `get(doctype, nom, lock=True)`, `create`, `ensure`, `update`, `find(doctype, filtres, …)`, `sum(doctype, champ,
filtres)` (exact), `today`. Un refus annule tout, état du document compris. Un hook qui lit puis écrit **verrouille** (`lock=True`).
`sum(…, by="account")` rend `{valeur: somme}` — le solde de CHAQUE compte — en une seule lecture (un champ texte, choix, lien ou
date ; `None` pour les documents sans valeur) : une somme par clé relirait tout le type autant de fois, le JSON n'étant pas indexé.
Un lien DYNAMIQUE est refusé comme clé (`not_groupable`) : son nom seul ne dit pas quel document il vise.

`HookEvent` porte `event`, `ctx`, `doctype`, `name` (`None` pendant la création d'un type numéroté), `data`, `old`.

### 3.3 Par l'API HTTP

Toutes les routes sont sous `<plugin_prefix>/xcore-doctype` et exigent `Authorization: Bearer <jeton>` et `X-Tenant-ID: <organisation>`.

| Route | Rôle |
|---|---|
| `GET /meta`, `GET /meta/{doctype}` | les types visibles, et la définition d'un type (champs, droits effectifs, vues) |
| `GET /list/{doctype}?filters=…&order_by=…&order=asc&limit=…&offset=…` | une page de documents |
| `GET /doc/{doctype}/{nom}` | un document |
| `POST /doc/{doctype}` `{data}` | créer |
| `PUT /doc/{doctype}/{nom}` `{data, version}` | modifier (verrou optimiste : `version` obligatoire) |
| `DELETE /doc/{doctype}/{nom}` | supprimer (vers la corbeille) |
| `POST /doc/{doctype}/{nom}/submit\|cancel` `{version}`, `…/amend`, `…/transition` `{action, version}` | cycle de vie |
| `GET /search/{doctype}?q=…` | autocomplétion |
| `GET /aggregate/{doctype}` | compter, sommer, regrouper |
| `GET /history/{doctype}/{nom}` | historique des modifications |
| `POST /bulk/{doctype}`, `POST /import/{doctype}` | actions en lot, import CSV |
| `GET /print/{doctype}/{nom}`, `…/pdf` | aperçu HTML, PDF |

Filtres : un objet JSON, `{"statut": "En cours"}` pour l'égalité, `{"date": [">=", "2026-01-01"]}` sinon (`=`, `!=`, `<`, `>`, `<=`,
`>=`, `["between", [de, à]]` bornes comprises, `like`, `in` selon le type du champ : pas d'ordre sur un texte, `like` insensible à la casse, `in` jusqu'à 100 valeurs). Les erreurs ont la forme `{"detail": {"code": "…", "msg": "…", "details": [...]}}` ;
un document hors de vos droits répond 404, comme s'il n'existait pas. Un champ réservé (2.8) que vous ne lisez pas est absent de `data` ;
le citer dans un filtre, un tri ou un agrégat répond `403 field_not_readable`, l'écrire `403 field_not_writable`. Chaque route a sa
jumelle en action IPC (`doc.save`, `doc.list`, `doc.print`…).

### 3.4 Par le Desk

L'interface est générée depuis les définitions : listes (et vues kanban, calendrier, gantt, rapport, tableau de bord), formulaires
avec onglets et tables de lignes, recherche `Ctrl+K`, commentaires, assignations, pièces jointes, étiquettes, partages, corbeille,
historique, import CSV, impression. Pour chaque type, le menu « ⋯ » donne aussi accès à la personnalisation de l'organisation :

- **Personnaliser le formulaire** : disposition, libellés, champs ajoutés (`custom_…`), règles (obligatoire, lecture seule, défaut) ;
- **Personnaliser l'impression** : un éditeur façon traitement de texte, avec les styles de tableau et un fond PDF propre au gabarit ;
- **Circuit** : resserrer les transitions d'un workflow ;
- et sur chaque espace, **Personnaliser** ses blocs, pour l'organisation ou pour soi.

Rien de tout cela n'écrit de fichier : une personnalisation vit en base, par organisation ; une définition vit dans un plugin.

### 3.5 Appeler son plugin depuis le Desk

**Le navigateur n'appelle jamais une action IPC.** Le routeur IPC d'xcore exige la clé serveur `X-Plugin-Key` (`app.secret_key`), qui
ne doit pas quitter le serveur. Le chemin est toujours le même : le plugin expose une **route HTTP**, l'extension du Desk l'appelle, et
c'est la route (côté serveur) qui écrit des documents ou appelle des actions IPC d'autres plugins.

Côté plugin, la route (montée par xcore sous `<plugin_prefix>/<plugin>/…`) :

```python
from fastapi import APIRouter, HTTPException, Request

class Plugin(AutoDispatchMixin, TrustedBase):
    async def on_load(self) -> None:
        ...
        self._router = self._routes()

    def get_router(self) -> APIRouter | None:
        return self._router

    def _routes(self) -> APIRouter:
        router, writers = APIRouter(), self.get_service("doctype_writer")

        @router.post("/envoyer/{name}")
        async def envoyer(name: str, request: Request) -> dict:
            docs = await writers.as_request(request)        # l'utilisateur de la requête : 401 sans jeton, ses grants s'appliquent
            facture = await docs.get("Sales Invoice", name) # 404 s'il ne peut pas la lire, comme l'API
            ctx = docs.context                              # ctx.user_id, ctx.tenant_id : jamais lus dans le corps de la requête
            result = await self.call_plugin("xpulse", "xpulse.publish", {   # l'IPC, CÔTÉ SERVEUR
                "user_id": ctx.user_id, "text": f"Facture {name} envoyée", "event_type": "whatsapp.sent", "data": {"name": name},
            })
            if result.get("status") == "error":
                raise HTTPException(502, {"code": "send_failed", "msg": "Envoi refusé"})
            return {"ok": True, "total": facture["data"].get("grand_total")}

        return router
```

Côté Desk, l'extension (`desk/index.js`) :

```js
setup(desk) {
  desk.form.action({
    doctype: 'Sales Invoice', label: 'Envoyer par WhatsApp', icon: 'send',
    when: ({ record }) => record?.docstatus === 1,          // ne protège rien : la route juge chaque appel
    run: async ({ name, plugin, notify }) => {
      await plugin.post(`/envoyer/${encodeURIComponent(name)}`)   // -> <prefix>/<votre plugin>/envoyer/…
      notify.success('Envoyée')
    },
  })
}
```

`plugin.get/post/put/patch/delete` (dans une action, une commande, ou `useDesk().plugin` dans un composant) n'atteint QUE les routes de
**son** plugin, avec la session du Desk : jeton, organisation (`X-Tenant-ID`), renouvellement sur un 401. Un chemin qui tenterait d'en
sortir (`..`, `//`, une URL complète) est refusé avant tout envoi. Pour lire ou écrire des documents depuis l'extension, `api` (le
client du moteur) suffit ; une route n'est utile que pour ce que l'API ne fait pas (un service externe, une action IPC, un calcul).

### 3.6 Prévenir quelqu'un, et les canaux de notification (WhatsApp, SMS, Slack…)

Deux façons de prévenir un membre depuis un plugin, selon ce qui doit rester :

| | Ce que voit le destinataire | Quand |
|---|---|---|
| `doctype_notifier` | une notification **durable** : dans sa cloche jusqu'à ce qu'il la lise, même s'il était absent ; elle passe aussi aux canaux `listen_all` | « votre export est prêt », « la paie est à valider » |
| `xpulse.publish` (§3.7) | un message **éphémère**, en direct dans un Desk ouvert ; rien dans la cloche | une progression, « Koné vous écrit », un signal à une extension |

```python
notifier = self.get_service("doctype_notifier")
prevenus = await notifier.notify(tenant, ["rita@acme.test", user_id], title="Votre export est prêt", link="#/app/Export/EXP-1")
```

`tenant` vient du contexte (`docs.context.tenant_id`), jamais du corps d'une requête : seuls SES membres reçoivent, un inconnu est ignoré.
Rien ne lève ; le nombre rendu dit combien de personnes ont été prévenues (0 : la cloche n'a pas sonné). Aucun droit n'est vérifié : c'est
le code du plugin qui parle. Quand c'est un UTILISATEUR qui écrit, passez par `POST <prefix>/xcore-doctype/notify` (ou l'action
`doc.notify`) : `{users, message, title?, doctype?, name?}`. Il faut lire le document cité (ou, sans document, pouvoir écrire une règle de
notification), le serveur signe du nom de l'expéditeur, et une cloche qui n'a pas sonné répond 502 `notification_not_sent`.

Le moteur prévient les gens par la cloche (xauth) et l'e-mail. Un plugin y ajoute **son** canal par le service `doctype_channels` :

```python
class Plugin(AutoDispatchMixin, TrustedBase):
    async def on_load(self) -> None:
        self.get_service("doctype_channels").register(self.ctx.name, "whatsapp", self.envoyer, label="WhatsApp", listen_all=True)

    async def on_unload(self) -> None:
        self.get_service("doctype_channels").unregister_owner(self.ctx.name)

    async def envoyer(self, n) -> None:                    # n : xcore_doctype.channels.Notification
        if n.kind not in ("ASSIGNMENT", "RULE"):           # VOTRE filtre : le moteur passe tout, le plugin choisit
            return
        for user_id in n.user_ids:
            numero = await self.numero_de(n.tenant_id, user_id)   # à vous : un DocType « Contact WhatsApp », un champ du profil…
            if numero:
                await self.api_whatsapp.send(numero, f"{n.title}\n{n.message or ''}")
```

Ce que reçoit `envoyer` (une `Notification`, gelée) : `tenant_id`, `user_ids`, `title`, `message`, `link` (`#/app/<type>/<nom>`),
`kind` (`RULE`, `ASSIGNMENT`, `MENTION`, `SHARE`, `MESSAGE`), `emails` (les adresses que l'annuaire connaît), `doctype` et `name` (le document
concerné, s'il y en a un), `rule` (le nom de la règle). **Jamais le contenu du document** : s'il vous le faut, relisez-le par
`doctype_documents.system(n.tenant_id, "whatsapp").get(n.doctype, n.name)`.

Deux façons de recevoir :

- **`listen_all=True`** : tout ce qui fait sonner la cloche (assignations, @mentions, partages, messages, règles au canal « Cloche »), juste après elle ;
- **une règle qui nomme le canal** : dans Paramètres › Général › Règles de notification, le champ « Autre canal » (`whatsapp`), dans « Options » ;
  le canal « Canal du plugin seul » n'envoie QUE là (ni cloche, ni e-mail). Un nom qu'aucun plugin chargé ne fournit est refusé à
  l'enregistrement de la règle, avec la liste de ceux qui existent ; un plugin déchargé depuis est journalisé, la cloche part quand même.
  Un canal qui écoute tout ET que la règle nomme la reçoit une seule fois.

Un envoi part en tâche de fond, borné à 15 s : une API WhatsApp lente, en panne ou une exception de votre code sont **journalisées**,
jamais remontées, et n'annulent jamais l'écriture qui a causé la notification. Le nom d'un canal : `[a-z][a-z0-9_]`, 32 caractères au
plus, propriété du plugin qui l'a déclaré.

### 3.7 Le temps réel : publier, écouter

Le Desk ouvre un seul flux SSE vers xpulse (`<prefix>/xpulse/stream`) sur deux canaux : `notification` (à l'utilisateur seul) et
`tenant-<organisation>` (tous ses membres). Le moteur y publie déjà `doc.changed` (les listes et fiches se relisent seules) et
`bell.changed` (la cloche). Un plugin y publie **ses** messages par IPC, avec un type et des données :

```python
await self.call_plugin("xpulse", "xpulse.publish", {         # à UN membre (canal personnel)
    "user_id": user_id, "text": "Nouveau message de Koné", "event_type": "whatsapp.received", "data": {"from": "+225…"},
})
await self.call_plugin("xpulse", "xpulse.broadcast", {       # à toute l'organisation
    "channels": [f"tenant-{tenant_id}"], "text": "Inventaire ce soir", "event_type": "stock.notice",
})
```

L'appel exige que le manifeste d'xpulse autorise le module (`allowed_callers: ["*"]`, livré depuis le 5 nov.) ; un xpulse installé
avant garde son manifeste et répond `ipc_denied` : `xcore-doctype upgrade` l'ajoute à votre copie.

`event_type` : `[a-z0-9_.:-]`, 64 caractères, préfixé du nom du plugin par convention (`doc.changed` et `bell.changed` sont refusés :
ils appartiennent au moteur). `data` : un objet JSON de 8 Ko au plus, sans les clés d'enveloppe (`user_id`, `tenant_id`, `event_type`,
`text`, `channel`). Le texte est échappé par xpulse ; `data` ne l'est pas : affichez-le comme du TEXTE (Vue le fait), jamais en HTML.
Un message à l'organisation est vu par TOUS ses membres : n'y mettez rien qu'un membre sans droit ne doive voir.
Un appel fait pour une organisation (depuis une requête, un hook, une tâche) ne diffuse que chez elle : `tenant-<une autre>`, `system` et
`broadcast` répondent `invalid_channel`.

Par HTTP, qui administre une organisation (grants `xpulse:tenant:publish|broadcast`) écrit en direct à un de ses membres
(`POST <prefix>/xpulse/tenant/publish` `{user_id, text}`, jamais sur un canal de diffusion) ou à tous (`/tenant/broadcast`). Le premier lit
l'annuaire d'xauth : `xpulse` doit figurer dans les `allowed_callers` d'`auth`, sinon 503. Un xpulse déjà installé garde son `plugin.yaml` :
ajoutez-y `default_roles: [tenant_admin]` sous ces deux grants pour que les propriétaires d'organisation les reçoivent
(`xcore-doctype upgrade` les ajoute ; `install` et `doctor` les signalent).

**Sans `event_type`, le Desk affiche le texte lui-même** : une alerte à l'écran (« Message pour vous », « Message à toute
l'organisation »), sans extension à écrire. Elle n'est gardée nulle part : pour ce qui doit rester, faites sonner la cloche. Avec un
`event_type`, rien ne s'affiche tout seul : c'est l'extension qui décide.

L'extension écoute par `desk.realtime` :

```js
setup(desk) {
  desk.realtime.on('whatsapp.received', (m) => desk.notify.info(m.text))   // m : { scope, type, text, data }
}
```

Ce que `setup` écoute est retiré avec l'extension. Dans un composant, `useDesk().realtime.on(...)` renvoie de quoi se désabonner, à
appeler dans `onUnmounted`. `'*'` reçoit tous les types. Sans xpulse (`desk.realtime.available === false`), rien n'arrive et rien
n'échoue. Le canal `ext.websocket` existe aussi côté serveur, mais le Desk ne l'utilise pas : SSE suffit pour pousser vers le navigateur.

### 3.8 Le workflow et ses automatisations (xflow)

Deux moteurs, chacun son métier :

- **le workflow du moteur** garde l'ÉTAT du document : états, qui a le droit de transiter (un grant par transition), `not_owner`,
  conditions, gel au `docstatus`, boutons de la fiche. Il vit dans le YAML du DocType et dans la même transaction que le document ;
- **xflow** (plugin de plateforme, posé par `install`) orchestre ce qui SUIT : appeler des actions d'autres plugins, conditions,
  boucles, réessais, cron, webhooks, journal de chaque exécution.

Une transition nomme le flux qui la suit :

```yaml
workflow:
  states: [{name: Brouillon}, {name: Approuvée, docstatus: submitted}]
  transitions:
    - {action: Approuver, from: Brouillon, to: Approuvée, not_owner: true, flow: commande_fournisseur}
```

Après le COMMIT de l'approbation, le moteur demande à xflow `trigger` (action IPC) de lancer `commande_fournisseur` dans
l'organisation, **au nom de qui a approuvé** : xflow ne garde que son identifiant et redemande ses droits à xauth
(`xauth.user.permissions`) quand le flux tourne. Le flux reçoit `trigger.doctype`, `trigger.name`, `trigger.version`,
`trigger.action`, `trigger.from`, `trigger.to`, `trigger.user` — jamais le contenu : une étape qui en a besoin le relit par `doc.get`.
Un flux absent, en panne ou refusé est journalisé (`flow not started`, `flow refused`) ; **l'approbation reste faite**. Seul le NOM du
flux se vérifie au chargement : un flux se déploie par organisation chez xflow.

**Le plus simple : « Automatisations » dans la barre latérale, puis « Nouvelle automatisation »** (droit
`xflow:workflows:write`). L'éditeur prend toute la page : la **palette** des étapes à gauche, le **flux en graphe** au milieu, les
**propriétés** de ce qu'on a choisi à droite. On glisse une étape de la palette sur le canevas (ou on clique pour la poser au bout du
flux) et on tire une **poignée** d'un nœud vers un autre pour les enchaîner ; au clavier, les listes « Va vers » du panneau font la
même chose.

**Rien ne se tape : tout se choisit.** Une étape « Action » demande d'abord *que faire* — créer un document, le modifier, le
soumettre, l'annuler, faire avancer son circuit, le supprimer, assigner une tâche, ajouter un commentaire, relire un document — puis
seulement ce que ce geste demande : quel type de document, lequel, et les valeurs à écrire, champ par champ, prises dans la
définition du type. Chaque valeur est **une liste, pas une formule** : une valeur fixe, une information du document déclencheur
(« Son numéro », « Qui a agi », « Nouvel état »…) ou le document d'une étape précédente — et l'un de ses champs. Le déclencheur se
dit de la même façon : « quand une *Facture* est *soumise* », ou « tous les *lundis* à *9 h* ». Il n'y a ni JSON, ni `{{ … }}`, ni
expression cron à écrire.

Le flux garde tout ce que l'éditeur ne montre pas (un `retry`, des webhooks sortants, une étape venue d'un autre plugin) et le place
du graphe voyage avec lui : un collègue qui le rouvre voit le même dessin. Un nœud dit ce qui lui manque encore (« Incomplète ») et
s'il n'est jamais atteint, avant même de déployer. « Déployer » redéploie sous le même nom (le nom ne change plus après le premier
déploiement), « Supprimer » retire le flux et arrête son cron. Le refus d'xflow reste affiché dans la page, sans rien perdre du tracé.

Pas à pas (captures du scénario Chromium `ui/e2e/automations.e2e.mjs`, face au vrai xflow) :

1. **Automatisations** (barre latérale), « Nouvelle automatisation ».
   ![La page, vide](captures/automations/auto-01-vide.png)
2. L'éditeur : palette, canevas et propriétés. Seul le déclencheur est là.
   ![L'éditeur](captures/automations/auto-02-editeur.png)
3. Une étape glissée de la palette se pose sous le curseur et se relie au déclencheur. Le panneau demande *que faire* (« Créer un
   document »), sur quel type (« Client ») et quelles valeurs écrire : les champs du type se proposent, leurs valeurs se choisissent.
   ![L'étape posée](captures/automations/auto-03-etape-posee.png)
4. Une deuxième étape, reliée à la première en tirant sa poignée « Réussi » ; sa cible est « le document de l'étape action_1 ».
   ![Reliée](captures/automations/auto-04-reliee.png)
5. « Déployer » : le flux est listé, avec Modifier, Supprimer et — pour un flux à la demande — « Lancer ».
   ![Déployé](captures/automations/auto-05-deploye.png)
6. « Lancer » : l'exécution apparaît, « Réussi » ou « Échoué » avec son erreur.
   ![L'exécution](captures/automations/auto-06-execution.png)
7. Le document que l'étape a écrit existe, au nom de qui a lancé le flux.
   ![Le client créé](captures/automations/auto-07-client-cree.png)
8. Rouvrir le flux : le graphe revient tel qu'il a été tracé, et le panneau s'ouvre sur le déclencheur.
   ![Rouvert](captures/automations/auto-08-rouvert.png)

**Lier une automatisation à une transition, sans YAML.** Dans « ⋯ › Circuit d'approbation », choisissez la transition, puis
« Automatisation à lancer ensuite » : la liste montre les automatisations de l'organisation (« Créer une automatisation » ouvre l'éditeur
si elle n'existe pas encore). Enregistrez : l'éclair apparaît sur la flèche, et l'automatisation part après chaque transition, au nom
de la personne qui l'a faite et avec ses droits. Cela vaut pour une transition ajoutée par l'organisation comme pour une transition de
l'application qui n'en lance pas déjà une — celle que l'application a prévue ne se remplace pas.

Le même flux se déploie aussi par l'API d'xflow :

```bash
curl -X POST "$BASE/app/xflow/flows" -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" -d '{
  "name": "commande_fournisseur",
  "trigger": {"type": "manual"},
  "steps": [{
    "id": "creer", "type": "action", "plugin": "xcore-doctype", "action": "doc.save",
    "payload": {"doctype": "Purchase Order", "data": {"demande": "{{ trigger.name }}"}}
  }]
}'
```

Une étape n'agit que dans l'organisation du flux : elle ne peut appeler ni `auth`, ni `xpulse`, ni `xlicense`, ni `xflow` (ils servent
toutes les organisations), ni passer un `tenant_id` étranger. xflow le refuse au déploiement, et à l'exécution pour un flux déjà déployé.
Pour prévenir quelqu'un, l'étape appelle `doc.notify`.

L'étape `doc.save` écrit avec les droits de l'approbateur : sans `achats:purchase_order:write`, elle échoue (et l'exécution le dit),
elle ne contourne rien. Les autres déclencheurs d'xflow restent disponibles : un **événement** du bus
(`{"type": "event", "event_name": "doctype.Sales Invoice.after_submit"}`) ou une **planification**
(`{"type": "schedule", "cron": "0 9 * * 1-5"}`), qui s'exécutent au nom de qui a DÉPLOYÉ le flux.

Dans le Desk : l'éditeur de circuit (« ⋯ › Circuit d'approbation ») marque d'un éclair une transition qui lance un flux, et
**Automatisations** (barre latérale) liste les flux de l'organisation avec leurs dernières exécutions (état, origine, erreur), lance un
flux « à la demande », en supprime un, et ouvre l'éditeur pleine page pour en tracer un. Réglage : `doctype.flows: false` dans le manifeste du moteur coupe les lancements ; `{plugin, action}` les envoie
ailleurs.

**Ce qu'il faut côté xauth** : l'action IPC `xauth.user.permissions` (les grants d'un membre), avec `xflow` dans ses
`allowed_callers`. **Limites connues** : `wait_for_event` n'est pas implémenté (l'étape `wait`, elle, survit à un redémarrage : `process/automatisations.md`).

**Qui voit quoi d'une exécution.** `xflow:runs:read` donne l'ÉTAT des exécutions : quel flux, quand, où il en est, l'erreur, et le
document de la transition qui l'a lancé. Il ne donne ni le résultat des étapes ni la charge du déclenchement : un flux lit avec les
droits de son auteur, et qui suit les exécutions lirait sinon des documents que ses propres droits lui cachent. Le détail d'une
exécution (`GET …/xflow/executions/<id>`) est rendu à qui écrit les flux (`xflow:workflows:write`), pour les mettre au point ; un
plugin, par IPC (`get_run`, `executions`), voit tout.


**Adapter le circuit à son organisation (« ⋯ › Circuit d'approbation »).** Le circuit vient de l'application, et une organisation peut
l'adapter sans toucher au YAML. Il faut pouvoir modifier tous les documents du type.

1. **Ajouter un état.** Choisissez l'état d'où partir, puis cliquez « Ajouter un état ». Donnez son nom et l'état de document qu'il
   impose (brouillon, ou soumis / annulé sur un type soumettable).
2. **Ajouter la transition qui y mène.** Le panneau l'enchaîne aussitôt : un nom d'action (le bouton de la fiche), l'état où elle mène,
   et **qui peut la faire**. Ce droit se choisit parmi ceux que le type déclare déjà : un droit inventé ici, personne ne l'aurait.
3. **Enregistrer.** Le serveur vérifie le circuit complet avec les mêmes règles que le YAML. Il refuse notamment un nom pris, un état
   que rien n'atteint ou un cul-de-sac.

Ce qui est ajouté vaut pour cette organisation seulement. Les transitions de l'application, elles, se resserrent sans se supprimer : on
peut les fermer, y mettre une condition, ou interdire à l'auteur du document de les faire. « Rétablir le circuit de l'application »
retire tout, mais un état ajouté où se trouvent encore des documents ne se retire pas.

### 3.9 Ajouter ses propres nœuds et déclencheurs à l'éditeur d'automatisations

Un plugin peut offrir à l'éditeur **ses** actions IPC (« Envoyer un e-mail ») et **ses** événements (« E-mail reçu »). Dans l'éditeur,
ce sont des nœuds comme ceux de base : ils sont rangés dans la palette, sous « Des applications », et ils se règlent par un formulaire. Ils
s'enchaînent avec les autres. Chaque plugin le déclare dans une section `xflow:` de son `plugin.yaml` :

```yaml
name: mailer
allowed_callers: [xflow]          # OBLIGATOIRE : c'est xflow qui appellera l'action, au nom de l'utilisateur du flux
permissions:
  - {resource: "mail.send", actions: ["execute"], effect: allow}
xflow:
  nodes:
    - action: mail.send           # une action @action("mail.send") de CE plugin
      label: Envoyer un e-mail
      icon: envelope              # nom PrimeIcons nu
      fields:                     # la charge utile, champ par champ (text, longtext, email, number, boolean, select, date)
        - {name: to, label: Destinataire, type: email, required: true}
        - {name: subject, label: Objet, type: text, required: true}
        - {name: body, label: Message, type: longtext}
      outputs:                    # ce que son résultat contient, qu'une étape SUIVANTE peut reprendre
        - {path: message_id, label: Identifiant du message}
  events:
    - name: mailer.received       # préfixé du nom du plugin
      label: E-mail reçu
      fields:                     # les clés de sa charge, que les étapes reprennent
        - {name: sender, label: Expéditeur}
        - {name: subject, label: Objet}
```

Le moteur ne lit pas les manifestes des autres plugins. Le plugin passe donc sa section dans son `on_load` et la retire dans son
`on_unload` :

```python
async def on_load(self) -> None:
    self.get_service("doctype_registry").declare_xflow(self.ctx.name, self.ctx.config.get("xflow"))

async def on_unload(self) -> None:
    self.get_service("doctype_registry").unregister_owner(self.ctx.name)   # retire aussi ses nœuds
```

Une section fautive fait échouer le chargement du plugin, comme un DocType fautif : un champ inconnu, un `select` sans options, ou
un événement qui ne commence pas par `<plugin>.`. Le Desk la lit sur `GET /flow-catalog` (action IPC `meta.flow_catalog`).

**Enchaîner, et déclencher depuis un autre plugin.** Les deux sources se combinent dans un même flux. Par exemple :

1. le déclencheur est l'événement `mailer.received` du plugin *mailer* ;
2. une étape « Créer un document » crée la fiche *Client*, avec comme nom « Du déclencheur › Objet » ;
3. une étape « Envoyer un e-mail » répond à « Du déclencheur › Expéditeur ». Son message cite le document de l'étape 2, et une étape
   suivante pourrait reprendre « Résultat d'une étape › Identifiant du message » de celle-ci.

Rien ne se tape, tout se choisit dans des listes. L'éditeur écrit lui-même `{{ trigger.sender }}`,
`{{ steps.creer.result.doc.name }}` ou `{{ steps.envoyer.result.message_id }}`, et xflow résout ces jetons à l'exécution.

Ce qu'il faut savoir :

- **L'événement doit porter `tenant_id` dans sa charge.** Le plugin l'émet après une action d'un utilisateur, avec le tenant de la
  requête :

  ```python
  await self.ctx.events.emit("mailer.received", {"tenant_id": ctx.tenant_id, "sender": ..., "subject": ...})
  ```

  Sans `tenant_id`, xflow lance le flux de **toutes** les organisations qui écoutent cet événement.
- **Qui agit.** Un flux déclenché par un événement agit au nom de qui l'a déployé. Un flux lancé par une transition agit au nom de
  l'approbateur.
- **Les droits.** La section ne fait que décrire le nœud à l'écran : elle n'accorde aucun droit. L'action garde ses propres contrôles.
- **Un appel non déclaré.** Un nœud qu'aucun plugin chargé ne déclare reste visible et s'exécute toujours, mais il ne se règle pas dans
  l'éditeur.
- **Les champs obligatoires.** Un champ `required` laissé vide marque la carte « Incomplète », et le déploiement est refusé.

**Sans toucher au plugin : « Nœuds personnalisés ».** Une action IPC qu'aucun plugin ne décrit peut aussi être décrite DANS LE
DESK : Automatisations › « Nœuds personnalisés » (ou « Décrire une autre action… » sous la palette). On y donne :

- le nom affiché et une icône ;
- l'application (le plugin) et le nom de son action ;
- les champs, dont la clé se déduit du libellé ;
- les valeurs que l'action rend.

Le nœud est rangé en base, pour **cette organisation seulement**, jamais dans un fichier (même règle que les champs personnalisés). Il
apparaît dans la palette sous « Des applications » et se règle comme un nœud de plugin.

- **Qui peut le décrire.** Il faut le droit de déployer des automatisations (`xflow:workflows:write`). Les autres membres le consultent
  sans pouvoir le modifier.
- **Décrire n'accorde rien.** Le plugin doit toujours nommer `xflow` dans ses `allowed_callers` et ouvrir l'action dans ses `permissions`.
- **Si le plugin décrit aussi l'action**, sa description l'emporte dans la palette. Celle de l'organisation reste listée, marquée comme
  doublée, pour qu'on puisse la retirer.

API : `GET /flow-nodes` (la liste et `can_edit`), `PUT /flow-nodes` (`{node, replacing?}`), `DELETE /flow-nodes/{plugin}/{action}`. Les
actions IPC jumelles sont `doc.flow_nodes.list|save|delete`, et `GET /flow-catalog` sert les deux sources, chaque nœud portant son
`source`.

Preuve sur un vrai hôte : `tests/integration/test_xflow_plugin_nodes.py`, avec le plugin de test `tests/support/plugins/mailer`. Un
e-mail reçu crée un client, puis le plugin répond avec le numéro de ce client, au nom de qui a déployé le flux.

---

## Pour aller plus loin

| Sujet | Document |
|---|---|
| Le contrat de conception (décisions D1-D29) | [`process/doctype.md`](../process/doctype.md) |
| Extensions entre plugins et du Desk | [`process/extensions.md`](../process/extensions.md) |
| Impression et PDF | [`process/impression.md`](../process/impression.md) |
| L'authentification (xauth) | [`process/xauth.md`](../process/xauth.md) |
| Le plugin d'exemple, pas à pas | [`examples/biblio/README.md`](../examples/biblio/README.md) |
