# Automatisations : attendre pour de vrai (23 décembre 2026)

## 1. Ce qui n'allait pas

xflow n'a qu'UN travailleur, qui exécute les runs l'un après l'autre pour toutes les organisations. Lu dans son code, puis prouvé par des tests :

- **une attente bloquait tout** : « attendre 2 jours » dormait dans le travailleur, donc plus aucune automatisation de personne pendant 2 jours ;
- **un arrêt normal du serveur ANNULAIT** le run en cours, et perdait ceux qui attendaient leur tour (la file sans Redis est en mémoire) ;
- **après une coupure**, un run repris recommençait son attente entière, et rejugeait ses choix ;
- **annuler un run en cours ne l'arrêtait pas** : il écrasait l'annulation à l'étape suivante ;
- dans une boucle en parallèle, tous les tours voyaient le MÊME élément ;
- un run dont l'automatisation a été supprimée faisait échouer la lecture de toute la liste.

## 2. Comment c'est fait

Une étape « attendre » de plus de 2 s SUSPEND le run : statut `waiting`, heure de reprise dans `xflow_runs.resume_at`, et le travailleur passe au
suivant. Toutes les 5 s il remet en file ce qui est dû. Rien ne dort, donc rien ne se perd à l'arrêt.

Pour reprendre au bon endroit, chaque étape finie se note dans `context._progress`, sous son CHEMIN d'exécution : `rappel`, `boucle[3]/rappel` pour
le quatrième élément d'une boucle, `ensemble#1/rappel` pour la deuxième branche. La reprise repart du début et saute ce qui est noté. Le détail d'un
tour fini s'efface : une boucle de mille éléments ne grossit pas sans fin.

- **L'échéance se fixe une fois.** Un redémarrage ne la repousse pas.
- **Un choix fait avant l'attente reste fait**, même si les données ont changé depuis. Une étape d'après, elle, relit ce qu'elle demande au moment où
  elle tourne : c'est là qu'on vérifie qu'une facture est toujours impayée avant de relancer.
- **Le run garde la définition avec laquelle il a commencé.** Modifier une automatisation ne change que les exécutions suivantes ; la supprimer
  supprime aussi celles qui attendent.
- **Les droits se redemandent à la reprise.** Le compte de l'auteur a pu être fermé pendant l'attente : l'étape est alors refusée.
- **Un arrêt propre laisse finir l'étape en cours** (5 s), le reste suit au démarrage. Une étape coupée, elle, se REFAIT : elle a pu aboutir. C'est le
  « au moins une fois » d'une coupure, qu'aucun moteur n'évite sans l'accord de l'autre côté.
- **Plusieurs processus** : chaque run se prend par une écriture conditionnelle, un seul l'obtient. Avec Redis, un run « en cours » n'est repris que s'il
  n'écrit plus depuis 10 minutes : son processus est mort.

Le Desk règle l'attente en minutes, heures ou jours, montre quand elle reprend, et permet d'arrêter une exécution.

## 3. Limites

- Une branche que l'étape « en parallèle » n'attend pas (`wait_all: false`) vit hors du run : son attente dort encore en mémoire.
- « Attendre un événement » (`wait_for_event`) n'est toujours pas fait ; l'éditeur ne le propose pas.
- Le travailleur reste unique : une étape lente retarde les suivantes, sans plus les bloquer pendant des jours.

## 4. Où est le code

xflow est un module amont (`vendor/xflow`). `engine.py`, `main.py` et `repositories/workflow.py` sont des copies ADAPTÉES dans
`vendor/adaptations/xflow`, posées par `scripts/sync_vendor.py`. `tests/unit/xflow/test_xflow_waits.py` fixe l'empreinte des originaux : si l'amont
bouge, reporter son changement, puis l'empreinte. Le mieux serait de proposer ces trois fichiers en amont.
