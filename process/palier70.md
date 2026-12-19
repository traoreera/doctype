# xcore-doctype : palier 70 % de Frappe

Décision de l'utilisateur, 17 octobre 2026 : « on élève tout le système à 70 % de Frappe, et le Desk doit ressembler à celui de Frappe ». Ce document rend ce « 70 % » **mesurable** et ordonne le travail. Il prolonge `process/palier40.md` (phases A à F), qui reste le contrat des 40 %.

## 1. Ce que veut dire « 70 % »

« 70 % de Frappe » n'est pas une unité. Le contrat de 40 % prévenait déjà : *« 40 % peut devenir 70 % sans que cela se voie »*. Ici la dérive est voulue, donc on la **mesure** : un inventaire de fonctionnalités du **framework** Frappe (pas d'ERPNext : comptabilité, vente, RH ne sont pas dans le périmètre), chacune avec un état. Le pourcentage est le rapport du nombre d'éléments faits ou planifiés au nombre d'éléments de l'inventaire.

Limites de la mesure, à lire avant de s'y fier :

- l'inventaire est **le mien**, établi de mémoire sur le framework Frappe (pas sur un décompte officiel) ; deux personnes en dresseraient deux listes différentes ;
- chaque ligne compte pour 1, qu'elle vaille deux jours ou trois mois ;
- « fait » veut dire « fait dans ce dépôt et prouvé par des tests », pas « équivalent à Frappe en détail ».

## 2. Inventaire et état

Légende : **✔** fait (palier 20 % ou phase A) · **A-F** planifié au palier 40 % (`palier40.md`) · **G-M** planifié ici · **✖** hors périmètre, même à 70 %.

### DocType : champs et propriétés

| Fonctionnalité | État |
|---|---|
| Texte, nombre, date, case à cocher, liste, lien, table (8 types) | ✔ |
| Décimal exact | ✔ (A) |
| Valeur par défaut, obligatoire, masqué, lecture seule, description | ✔ |
| Conditions `depends_on` / `mandatory_depends_on` / `read_only_depends_on`, dans les lignes | ✔ (9 déc., palier 90 N1 : `read_only_depends_on` accepté dans les lignes, `schema.py` + `test_row_conditions.py`) |
| Sections, colonnes, sections repliables | ✔ (9 déc., palier 90 N1 : le repli de la fiche est testé — clic, `aria-expanded`, état initial — `formview.spec.ts`) |
| Numérotation par série, `hash` | ✔ |
| Documents enfants (tables) | ✔ |
| Soumission, annulation, amendement | ✔ (A) |
| Historique des modifications | ✔ |
| Unité affichée, défaut « aujourd'hui » | ✔ |
| Date-heure, heure, durée | ✔ (H) |
| Entier, monétaire, pourcentage | ✔ (H) |
| Texte long, texte enrichi (éditeur), code, JSON | ✔ (H) |
| Pièce jointe, image | ✔ (H, M) |
| Lien dynamique (la cible dépend d'un champ) | ✔ (H2) |
| Sélection multiple (table de liens) | ✔ (H) |
| Mot de passe, couleur, note (étoiles), téléphone | ✔ (H : mot de passe chiffré au repos, jamais renvoyé) |
| Unicité (`unique`), `set_only_once`, `no_copy` | ✔ (H2) |
| `fetch_from` (recopie d'un champ du document lié) | ✔ (H2) |
| Champs modifiables après soumission (`allow_on_submit`) | ✔ (H2) |
| Règles de nommage : par champ, par saisie, par format | ✔ (H2 : `field`, `prompt`, `series`, `owner`) |
| DocType unique (Single : réglages) | ✔ (H) |
| DocType arborescent (Tree) | ✔ (9 déc., palier 90 N1 : boucle et profondeur > 200 refusées à l'écriture — `tree_cycle`/`tree_too_deep`, `document.py` ; les cycles restants, données anciennes, sont rendus en racines) |
| Renommer un document (et suivre ses liens) | ✔ (H2) |
| Dupliquer un document | ✔ (H2) |
| Niveaux de permission par champ (permlevel), masquage de champs | ✔ (F, 24 nov. : par GRANT et non par niveau, `process/champs-reserves.md` ; le décompte de ce fichier n'a pas été refait) |
| Hooks : `before_insert`, `after_insert`, `on_trash`, `after_delete`, `before_cancel`, `on_update_after_submit` | ✔ (H2, avec validate, before_save, after_save, on_submit, on_cancel) |
| DocType virtuel (données hors base) | ✔ **hors décompte** (c'était ✖ ; fait pour xauth, `process/iam.md`) |

### Permissions et partage

| Fonctionnalité | État |
|---|---|
| Droits par grant, `if_owner`, refus par défaut | ✔ |
| Soumettre / annuler distincts de écrire | ✔ (A) |
| Permissions utilisateur (restreindre à certaines valeurs d'un lien) | ✔ (26 oct., `process/programme.md` §2.1 : documents `User Permission`, SQL et Python contre l'oracle de la matrice ; pas les liens des lignes de table ni les DynamicLink) |
| Partage d'un document avec un utilisateur | ✔ (26 oct., §2.1 : lecture ou écriture, même sans rôle, « Partagés avec moi », relecture adversariale corrigée) |
| Écran du gestionnaire de permissions | ✔ (plugin `iam` : rôles, permissions, membres) |
| Droits d'export, d'import, d'impression, d'e-mail par DocType | K |

### Vues et formulaires

| Fonctionnalité | État |
|---|---|
| Liste : recherche rapide, filtres typés, tri, pagination | ✔ |
| Formulaire dynamique, historique, garde des modifications, conflit de version | ✔ |
| Filtres enregistrés, colonnes configurables, export CSV | ✔ (C) |
| Vue Rapport (grille configurable, regroupements, totaux) | ✔ (C / I) |
| Barre latérale de la liste : regroupement par valeur, compteurs | ✔ (I) |
| Actions groupées (modifier un champ, assigner, soumettre, annuler, supprimer) | ✔ (I ; « étiqueter » n'est plus dans cette ligne : les étiquettes ont la leur, K) |
| Vue Kanban | ✔ (I) |
| Vue Calendrier | ✔ (I) |
| Vue Gantt | ✔ (I) |
| Vue Arbre | ✔ (E) |
| Vue Image / Galerie | I |
| Vue Carte | ✖ |
| Saisie rapide (fenêtre de création depuis un lien) | ✔ (I) |
| Aperçu d'un lien au survol, « créer » depuis un champ lien | ✔ (I) |
| Liens du document (« connexions » : documents qui le citent) | ✔ (I) |
| Chronologie du document (commentaires, modifications, pièces) | ✔ (D) |
| Visite guidée du formulaire (« tour ») | ✖ |

### Espace de travail et tableaux de bord

| Fonctionnalité | État |
|---|---|
| Espaces de travail déclaratifs (raccourcis, sections, compteurs) | ✔ (G) |
| Barre de commande / recherche (Ctrl+G) | ✔ (G) |
| Barre latérale par espaces, repliable, icônes | ✔ (G) |
| Notifications dans l'en-tête | ✔ (la cloche d'xauth, alimentée par les assignations et les mentions) |
| Cartes de nombres (comptage, somme, moyenne filtrés) | ✔ (J) |
| Graphiques (par période, par valeur ; barre, ligne, camembert) | ✔ (J) |
| Tableau de bord (ensemble de cartes et de graphiques) | ✔ (J) |
| Rapports requête fournis par un plugin | J |
| Constructeur de rapports (par l'utilisateur) | ◐ vue Rapport et tableau de bord éditable par l'utilisateur ; pas de requête saisie |
| Intégration (assistant de démarrage) | ✖ |

### Collaboration

| Fonctionnalité | État |
|---|---|
| Commentaires | ✔ (D) |
| Assignation (À faire) | ✔ (D) |
| Pièces jointes | ✔ (D) |
| Étiquettes (tags) | ✔ (26 oct., `process/programme.md` §1.2 : table `xdt_tag` jugée sur le document — lire pour voir, écrire pour poser —, filtre `_tag` en SQL dans la liste, les agrégats et la recherche, barre latérale, fiche, lot ; 20 par document) |
| « J'aime » | ✖ |
| Mentions (@utilisateur) | ✔ (H2 : `@` propose les membres dans la zone de commentaire, la mention prévient le membre par la cloche) |
| Recherche globale | ✔ (E) |
| Journal d'activité | ◐ (chronologie du document ; le journal d'audit est celui d'xauth, hors dépôt) |

### Automatisation et intégration

| Fonctionnalité | État |
|---|---|
| Workflow (états, transitions, droits par transition) | D |
| Tâches planifiées | E |
| Webhooks sortants | E |
| Règles d'assignation automatique | K |
| Documents récurrents (auto-répétition) | K |
| Notifications (système, e-mail) sur événement | ✔ (C4 : règles par DocType, cloche et e-mail, conditions, modèles fermés ; ni destinataires par rôle, ni règles par date, qui attendent les rôles dans l'annuaire et les tâches planifiées) |
| Rapports envoyés par e-mail | K |
| Import CSV avec rapport d'erreurs | ✔ (programme groupe 2, élément 5 : créer ou mettre à jour, une ligne = un document par la porte ordinaire, rapport ligne à ligne ; pas en tâche de fond, 1000 lignes au plus) |
| Export de données | ✔ (C : CSV) |
| Clés d'API (clé + secret par utilisateur) | ✔ (9 déc., palier 90 N2 : `apikeys.py` + table `xdt_api_key` — empreinte SHA-256 seule, secret rendu une fois ; `Bearer xdtk_…` sur les routes HTTP via `http_context`, droits = grants du propriétaire redemandés à `xauth.user.permissions` ; gestion `/api-keys`. Preuves : `test_apikeys.py`, `test_apikeys_api.py`) |
| API REST documentée | ✔ (I : page « Documentation de l'API », générée de la définition de chaque type) |

### Personnalisation

| Fonctionnalité | État |
|---|---|
| Champs personnalisés (ajout par site sur un DocType existant) | ◐ (D26 : ajoutés par un PLUGIN, `process/extensions.md` ; pas encore par un administrateur, sans code) |
| Propriétés modifiées par site (« property setter ») | ✔ (C4 : libellé, description, masqué, disposition ; obligatoire, lecture seule et défaut APPLIQUÉS par le serveur, réservés à qui écrit tout le type ; pas les options d'un Select ni les propriétés de liste) |
| Formulaire personnalisable (écran) | ✔ (9 déc., palier 90 N1 : le chemin de la fiche habillée est testé — champ ajouté et disposition appliqués via `/meta` ; `formview.spec.ts`) |
| Éditeur de DocType dans le Desk | L |
| Formats d'impression et papier à en-tête | ◐ (`process/impression.md` : vocabulaire de blocs fermé, gabarit livré par un plugin, celui de l'organisation, le fabriqué à défaut ; papier à en-tête image ou fond PDF. Pas encore : l'éditeur à l'écran, le DocType `Letter Head` livré) |
| Impression PDF | ✔ (routes `/print/…` et `/print/…/pdf`, actions IPC, moteur PlutoPrint par l'extra `[pdf]` ; Desk : « Imprimer… » du menu « ⋯ » de la fiche, aperçu, choix du gabarit, téléchargement du PDF du serveur. Preuve en Chromium : `ui/e2e/print.e2e.mjs`) |
| Traductions (écran, import/export) | M |
| Scripts serveur ou client saisis dans le Desk | ✖ (sécurité : le code vit dans les plugins) |

### Plateforme

| Fonctionnalité | État |
|---|---|
| Multi-tenant, isolation, RLS optionnelle | ✔ |
| Plugins métier qui apportent leurs DocTypes | ✔ |
| Corbeille (documents supprimés, restaurables) | ✔ (2 nov. : table `xdt_trash` écrite dans la transaction de la suppression, restauration par la création ordinaire, purge par document ou par âge ; `process/programme.md` §2.3) |
| Journal d'accès et d'audit | ◐ (historique par document ; journal d'audit d'xauth, hors dépôt ; pas de journal des lectures) |
| Gestionnaire de fichiers | ✔ (C4 : écran « Fichiers », ce que l'appelant peut lire, filtre, tri, téléchargement signé, « Détacher » par l'écriture ordinaire ; pas de dossiers, un fichier vit par un document) |
| E-mail entrant (IMAP) et file d'envoi | ✖ |
| Site web, blog, portail, formulaires web | ✖ |
| Connexions sociales, LDAP, SAML | ✖ (c'est le rôle d'xauth) |
| Application mobile, hors ligne | ✖ |
| Système d'applications (bench, patches) | ✖ |


### Décompte (recompté et VÉRIFIÉ le 22 octobre 2026)

Chaque ligne a été vérifiée contre le code et les tests par un auditeur, puis par un contradicteur chargé de réfuter le verdict (règle du
§1 appliquée strictement : « fait » = fait DANS CE DÉPÔT et prouvé par un test). Les lignes « ✖ » (10) sortent du dénominateur, ainsi
que « DocType virtuel » (bonus). Dénominateur : **87**.

| État | éléments | part de 87 |
|---|---:|---:|
| ✔ fait en entier | 64 | 74 % |
| ◐ fait en partie | 9 | 10 % |
| non fait | 14 | 16 % |
| **Avancement, en comptant une ligne partielle pour une demi-ligne** | **68,5** | **79 %** |

**9 décembre 2026 — recompte adversarial (N0 du palier 90, `palier90.md`)** : chaque ligne ◐, non faite et touchée depuis le 22 octobre a été
revérifiée contre le code ET les tests. Nouveau décompte : **70 ✔, 9 ◐, 8 non faits → 74,5 / 87 = 85,6 %** (environ 86 %).

Passées à ✔ : corbeille (2 nov.), étiquettes, permissions utilisateur, partage, import CSV (26 oct.), impression PDF (28 oct.), et trois
lignes restées « D/E » : **workflow** (62 tests dans `test_workflow.py`, exécution des transitions dans `document.py`, constructeur dans le
Desk), **tâches planifiées** (`jobs.py`, jobs récurrents, `JobsView`), **webhooks sortants** (xflow : `services/webhooks.py`, signatures
vérifiées par `test_xflow_webhook_signature.py`).

Nouvelles ◐ : **éditeur de DocType** — le mode développeur existe (`devtools.py`, `DoctypeBuilderView`, `check` qui juge une définition
comme au chargement) mais il PRODUIT du YAML à poser dans un plugin, il n'enregistre rien (décision §3.5 de `programme.md` : une définition
vit dans un plugin, avec ses grants). Fonction présente, persistance absente par dessein.

Confirmées ◐ : conditions dans les lignes (`read_only_depends_on` toujours refusé, `schema.py`), sections repliables (repli testé dans le
Form Builder, toujours pas sur la fiche), DocType Tree (les cycles sont rendus en racines sans boucler — `test_tree.py`, mais rien ne refuse
une boucle à l'écriture et aucune borne de profondeur), constructeur de rapports (pas de requête saisie), journal d'activité (pas de
journal des lectures), champs personnalisés (par plugin D26, pas par un administrateur), « Habiller » (éditeur et logique testés dans
`overrideprops.spec.ts` / `formbuilderview.spec.ts`, le chemin fiche complet reste à prouver), formats d'impression (**`Letter Head`
toujours absent** des DocTypes de `system_plugin_dir` — mécanisme écrit, DocType non livré), journal d'accès et d'audit (pas de journal
des lectures).

Restées non faites (8) : droits d'export/import/impression/e-mail par DocType, vue Image/Galerie, rapports requête fournis par un plugin,
règles d'assignation automatique, documents récurrents, rapports envoyés par e-mail, clés d'API, traductions (écran).

**28 octobre** : les deux lignes d'impression quittent « non fait » (`process/impression.md`, étapes 1 à 5 de
son §11). « Impression PDF » passe à ✔ : les routes, les actions, l'extra `[pdf]` avec son test fumigène en CI,
et le Desk — « Imprimer… » dans le menu « ⋯ » de la fiche, l'aperçu, le choix du gabarit, le téléchargement du
PDF du serveur, prouvés dans Chromium (`ui/e2e/print.e2e.mjs`). « Formats d'impression et papier à en-tête »
reste ◐, et pour une raison que je préfère écrire que faire oublier : **une organisation ne peut pas encore
faire SA facture sans écrire du YAML** — l'éditeur de gabarits à l'écran (§10) n'existe pas, et le DocType
`Letter Head` n'est pas encore livré dans le plugin `system` (son mécanisme, lui, est écrit et testé). Le 26 octobre : 63 ✔, 8 ◐, 67 lignes, 77 %.

**26 octobre** : les étiquettes passent à ✔ (programme groupe 1, élément 3), puis les permissions utilisateur et le partage (groupe 2, élément 4), puis l'import CSV (élément 5), chacun après relecture adversariale. Le 23 : 59 ✔, 8 ◐, 63 lignes, 72 %.

**23 octobre (consolidation, phase C4 de `.plan/plan.md`)** : trois lignes ◐ passent à ✔ (notifications par DocType et e-mail, propriétés
modifiées par organisation appliquées par le serveur, gestionnaire de fichiers), chacune après une relecture adversariale dont les constats
ont été corrigés avec leur test (`process/consolidation.md`). Le 22 octobre : 56 ✔, 11 ◐, 61,5 lignes, 71 %.

Le 20 octobre le décompte (non vérifié) disait 62 lignes en entier (71 %, 74 % avec les demi-lignes). Six lignes comptées faites ne sont
prouvées qu'en partie (conditions dans les lignes, sections repliables, DocType arborescent, journal d'activité, écran « Habiller »,
journal d'accès et d'audit) ; une monte (champs personnalisés, par les extensions de DocType D26). Les 20 lignes non faites : permlevel,
permissions utilisateur, partage, droits d'export/impression/e-mail, vue Galerie, rapports requête de plugin, étiquettes (faites le 26), Workflow, tâches
planifiées, webhooks, assignation automatique, documents récurrents, rapports par e-mail, import CSV (fait le 26), clés d'API, éditeur de DocType,
formats d'impression, PDF, traductions, corbeille.

### Angles morts de l'inventaire (22 octobre 2026)

L'inventaire du §2 est le mien (§1) : deux agents ont cherché les fonctionnalités du FRAMEWORK Frappe (pas ERPNext, ni ce que les lignes
✖ excluent) qu'aucune ligne ne couvre, l'un depuis Frappe, l'autre depuis ce que fait le dépôt ; chaque trouvaille a été contre-vérifiée.
32 restent :

| Fonctionnalité | État ici |
|---|---|
| Étendre le DocType d'une autre app (doc_events, champs, blocs d'espace) | ✔ (D26, D27) |
| Pages Desk fournies par une app (Page, lien, commande) | ✔ (D28) |
| Thème clair / sombre / automatique | ✔ |
| Deux moteurs de base (SQLite, PostgreSQL) avec tests de parité | ✔ |
| Scripts de formulaire et de liste fournis par une app (doctype_js, listview_settings) | ◐ actions, panneaux, actions de liste ; ni événements de champ, ni écriture dans la fiche, ni formateurs de cellule |
| Personnaliser un espace / tableau de bord dans le Desk (organisation + personnel) | ◐ on ne crée pas d'espace nouveau |
| Comptes et sécurité de connexion (MFA, sessions, invitations, politique de mot de passe) | ◐ Desk prouvé, serveur = xauth hors dépôt, politique figée |
| API serveur des documents pour le code d'une app (get_doc, insert, get_list) | ◐ `event.tx` et `doctype_documents` (lecture) |
| Rétention et purge des journaux | ✔ (C2 : `max_versions` par génération d'un nom, purge par âge par l'action d'opérateur `ops.history.purge`, prouvées sur les deux bases) |
| Réglages régionaux et de marque | ◐ fuseau, format de date, nom, logo, couleur |
| Sources de graphiques / cartes de nombres fournies par une app | ◐ blocs `extension` (D28), pas de source de données déclarée |
| Profil utilisateur | ◐ |
| Champ titre et champ image | ◐ |
| Raccourcis clavier du Desk | ◐ |
| Filtres sur les choix d'un Lien (link_filters / set_query) | ✔ (D29 : littéraux et `$champ`, vérifiés à l'écriture, autocomplétion filtrée ; pas de requête de plugin, `set_query`) |
| Onglets de formulaire (Tab Break) | ✔ (24 oct. : `tab` par section, YAML et habillage d'organisation, erreurs par onglet ; pas d'onglets dans les lignes de table) |
| Types de champ restants (code-barres, signature, autocomplétion, HTML, bouton) | non fait |
| Intégrité liens/états (lien vers un annulé, annulation d'un document cité) | ✔ (C2 + M2 : `target_status` refusé à l'écriture/soumission/`tx`, autocomplétion filtrée ; l'annulation d'un document CITÉ est refusée — `test_cancel_cited.py`, M2 du plan ERP) |
| Tables dédiées, index par champ, synchronisation du schéma | non fait (phase B) |
| Fixtures livrées par une app | non fait |
| Règles de permission écrites par une app (has_permission, permission_query_conditions) | non fait |
| Temps réel (rafraîchissement, notifications poussées) | ✔ (9 déc. : `realtime.py` publie `doc.changed` par type — sans contenu, les droits tranchent à la relecture — et `bell.changed` personnel, relayés par `ext.pubsub`/xpulse en SSE ; `test_realtime.py`) |
| Journal des erreurs et santé du système | non fait |
| Limitation de débit de l'API | non fait |
| Valeurs par défaut de session et d'utilisateur | non fait |
| Écran des séries de numérotation | non fait |
| Suivre un document | non fait |
| Rappels sur un document | non fait |
| Jalons (Milestone Tracker) | non fait |
| E-mail depuis un document (Communication, modèles) | non fait |
| Fournisseur OAuth 2 | non fait |
| Outils de diagnostic (Recorder, inspecteur de permissions) | non fait |

**Sur l'inventaire élargi (87 + 32 = 119 lignes)** : **9 décembre, recompte partiel** — les angles morts revérifiés passent à ✔ (intégrité
liens/états : annulation citée refusée ; temps réel : SSE `doc.changed`/`bell.changed`) et l'éditeur de DocType entre dans les partiels
(mode développeur, YAML seul). Estimation : **~72 faites, ~17 partielles, ~30 non faites → ~62 % en entier, ~68 % avec les
demi-lignes** (le recompte du 9 déc. n'a rejoué que les lignes que les phases récentes ont touchées, pas les 32 une à une).
Historique : 26 octobre : 70 faites, 18 partielles, 31 non faites → 59 % / 66 % ; 22 octobre : 60, 21, 38 → 50 % / 59 %.
Mêmes réserves qu'au §1 : la liste reste subjective et chaque ligne compte pour 1.

## 3. Ce qu'on retient pour 70 %

*Écrit le 17 octobre : H, I et J sont en grande partie faits depuis (voir le décompte ci-dessus) ; le reste de ce paragraphe est conservé tel quel pour mémoire.*

Avec G fait, il reste **24 éléments** à choisir dans H-M. Proposition, par ordre de valeur pour quelqu'un qui construit un ERP interne :

| Phase | Retenu | éléments |
|---|---|---:|
| G | **fait** (espaces de travail, barre de commande, barre latérale à icônes) | 3 (faits) |
| H | tout : types de champs, propriétés, nommage, renommage, duplication, hooks | 14 |
| I | barre latérale de liste, actions groupées, Kanban, Calendrier, Image / Galerie, connexions ; **sans Gantt** | 6 |
| J | cartes de nombres, graphiques, tableaux de bord, rapports fournis par un plugin ; **sans le constructeur de rapports par l'utilisateur** | 4 |
| | **Total restant** | **24** |

Cela donne 61 sur 87, soit 70 %. **K, L et M tombent donc après les 70 %** : permissions utilisateur et partage, notifications, champs personnalisés par site, éditeur de DocType, corbeille, clés d'API. C'est un vrai choix : ce sont précisément ces éléments qui rendent un produit utilisable par quelqu'un qui n'est pas développeur. Si le produit vise des utilisateurs qui configurent eux-mêmes, il faut échanger une partie de H ou de I contre K et L (voir §6).

## 4. Phases

Les durées sont des ordres de grandeur pour un développeur, **à revoir à la fin de chaque phase**. Chaque phase a un critère de sortie observable et un cas d'usage qui la tire (règle du contrat de 40 %).

| Phase | Contenu | Cas d'usage | Critère de sortie | Estimation |
|---|---|---|---|---|
| **G. Desk « espace de travail »** — **FAIT** (`process/phase-g.md`) | espaces déclaratifs (YAML par plugin), barre latérale par espaces avec icônes et sections repliables, barre de commande (Ctrl+G), page d'espace avec raccourcis et compteurs, avatar | le Desk de Frappe : une page par module | le module Stock et le module Ventes s'ouvrent chacun sur leur espace ; un utilisateur sans droit sur un type n'en voit ni raccourci ni compteur ; la barre de commande trouve un type, un nouveau document, un récent | 2 à 3 sem. |
| **H. Champs et propriétés** | les types et propriétés du §2 « DocType », renommage, duplication, hooks restants | un référentiel article complet (photo, description enrichie, code-barres, prix monétaire) | un DocType qui utilise chaque nouveau type se crée, se valide, se filtre et s'affiche sur les deux bases | 6 à 9 sem. |
| **I. Vues** | vue Rapport, Kanban, Calendrier, Gantt, Image ; barre latérale de liste ; actions groupées ; connexions | suivi des mouvements en Kanban par statut ; calendrier des échéances | chaque vue se déclare en YAML et respecte permissions et tenant | 6 à 9 sem. |
| **J. Analytique** | cartes de nombres, graphiques, tableaux de bord, rapports requête fournis par un plugin | tableau de bord Stock (valeur, ruptures, mouvements par semaine) | un tableau de bord se définit en YAML ; ses requêtes passent par `query.py` (parité des deux bases) | 5 à 8 sem. |
| **K. Collaboration et automatisation** | permissions utilisateur, partage, notifications, étiquettes, mentions, journal d'activité | alerte de seuil de réapprovisionnement ; partage d'un mouvement avec un collègue | un utilisateur ne voit que les entrepôts qui lui sont attribués ; une notification arrive dans l'en-tête | 6 à 10 sem. |
| **L. Personnalisation** | champs personnalisés, formulaire personnalisable, gestionnaire de permissions, saisie rapide | un client ajoute « n° de série fournisseur » à un article sans toucher au plugin | un champ ajouté par site apparaît partout (formulaire, liste, filtre, API) et survit à une mise à jour du plugin | 6 à 10 sem. |
| **M. Plateforme** | corbeille, journal d'accès, stockage de fichiers, clés d'API, documentation d'API | restaurer un article supprimé par erreur | un document supprimé se restaure avec son historique | 4 à 6 sem. |

Ordre de grandeur : **H + I + J (le retenu à 70 %, G étant fait) : 17 à 26 semaines** ; **l'ensemble G-M : 35 à 55 semaines** ; dans les deux cas EN PLUS des 21 à 32 semaines du palier 40 %. Ce n'est pas un engagement : c'est ce qui rend visible que « 70 % » est un programme de plus d'un an.

## 5. Risques

| Risque | Parade |
|---|---|
| La mesure du §1 est subjective | l'inventaire est dans ce fichier, versionné : on le corrige à la vue, pas à l'intuition |
| Dérive à 100 % | rien n'entre sans phase, critère et cas d'usage ; la liste « ✖ » est un engagement |
| Personnalisation par site (L) fragilise les mises à jour des plugins | champs personnalisés dans une table à part, jamais dans la définition du plugin ; test de mise à jour |
| Types de champs (H) × deux bases × le Desk : coût multiplicatif | un type = définition, validation, stockage, filtre, tri, affichage, tests de parité, dans la même phase ; pas de type à moitié |
| Vues et graphiques (I, J) alourdissent `query.py` | agrégats par dialecte cantonnés à cette couche, tests de parité, benchmarks avant promotion en tables dédiées (B) |
| Le Desk grossit | un seul thème, des jetons sémantiques, un test d'écran étroit et un test de thème sombre par page (acquis de `process/desk-revue.md`) |
| Sécurité : ce que l'utilisateur configure ne doit jamais devenir du code | aucun script saisi dans le Desk (✖) ; expressions du langage D22 seulement |

## 6. Décisions à valider

1. **Le chiffre.** Garde-t-on « 70 % » (les 27 éléments du §3), ou « tout G-M » (100 % de l'inventaire) ? Et si la cible reste 70 %, K et L (permissions utilisateur, partage, champs personnalisés) passent-ils avant une partie de H et I ?
2. **L'ordre.** G d'abord (le Desk comme Frappe) est le choix de l'utilisateur ; H avant I avant J est ma proposition (chaque vue et chaque graphique supposent les types).
3. **Personnalisation par site (L).** Permise (c'est ce qui rend le produit « configurable sans développeur ») ou interdite (tout passe par le plugin propriétaire) ? C'est la décision 3 du contrat de 40 % (extensibilité), toujours ouverte.
4. **Éditeur de DocType dans le Desk.** Dans les 70 % ou après ?
5. **Premier utilisateur réel.** Les phases D à F du contrat de 40 % s'ajustaient « selon le premier utilisateur réel du module Stock » : la question reste posée.
