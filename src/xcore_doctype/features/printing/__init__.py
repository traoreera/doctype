"""Impression : vocabulaire des gabarits (`template`) et rendu HTML (`render`).

`printing.py` a été dissous dans la migration d'architecture (process/architecture.md) :
ce `__init__` est la façade — `from xcore_doctype.features.printing import parse_template,
render_html, …` fonctionne comme avant."""

from .template import *  # noqa: F401,F403
from .render import *  # noqa: F401,F403
