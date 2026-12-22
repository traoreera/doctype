"""Le cycle de vie des documents : service, hooks, writer (process/architecture.md)."""

from .service import *  # noqa: F401,F403
from .proxies import *  # noqa: F401,F403

# Ré-exports : demandés à ce module par d'autres (moteur, tests ou plugins).
from xcore_doctype.document.common import MAX_FIND, MAX_TREE_DEPTH, MAX_TX_DEPTH  # noqa: F401
