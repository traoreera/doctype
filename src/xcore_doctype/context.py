"""Ré-export temporaire : le module a déménagé dans `security/` (process/architecture.md). À supprimer quand les imports seront migrés."""

from xcore_doctype.security.context import *  # noqa: F401,F403
from xcore_doctype.security.context import _bind_tenant  # noqa: F401 — importé par les tests
