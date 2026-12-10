"""Ré-export : le module a été découpé en `template.py` (vocabulaire) et `render.py` (rendu HTML).

Le chemin `features.printing.printing` est conservé pour les imports existants
(process/architecture.md §4)."""

from .template import *  # noqa: F401,F403
from .render import *  # noqa: F401,F403
from .render import _cell  # noqa: F401  (utilisé par les tests)
