"""Définition d'un DocType (process/doctype.md §9) : le contrat dont tout le reste dérive.

On ne rejette pas en silence ce qu'on n'applique pas : une clé inconnue est refusée (`extra="forbid"`) plutôt
qu'ignorée, sinon la définition donnerait l'impression d'être validée alors qu'elle ne l'est pas. Les blocs
`permissions` et `hooks` sont appliqués depuis la phase 1, `layout` et les conditions depuis la phase 2, la
numérotation par série depuis la phase 3.

Permissions : par défaut AUCUN bloc. Les grants se déduisent de `module` et du nom du DocType (voir `conventional_grant`),
et xauth, qui résout déjà rôles et grants à chaque requête, reste la seule source de l'autorisation.

Découpé en fields / field_rules / permissions_def / workflow_def / blocks / automations / doctype_def (process/architecture.md) ; tout est
ré-exporté ici pour que `xcore_doctype.core.schema` reste l'unique point d'entrée.
"""

from .fields import *  # noqa: F401,F403
from .permissions_def import *  # noqa: F401,F403
from .workflow_def import *  # noqa: F401,F403
from .blocks import *  # noqa: F401,F403
from .doctype_def import *  # noqa: F401,F403
