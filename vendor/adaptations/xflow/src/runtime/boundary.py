"""Ce qu'une étape `action` n'a pas le droit d'appeler.

Un flux est écrit par une ORGANISATION, mais l'appel part d'xflow, un plugin de confiance. Les plugins d'infrastructure croient la charge
utile de leurs appelants (le `tenant_id`, l'`actor_id`, un canal) : une étape vers eux lisait les membres d'une autre organisation, sonnait
leur cloche, y créait un compte. On les ferme donc en entier : juger leurs charges une à une en oublierait toujours une.
Prévenir quelqu'un depuis un flux : l'action `doc.notify` du moteur, jugée avec les droits de qui a lancé le flux.
"""
from __future__ import annotations

from typing import Any, List, Optional

INFRASTRUCTURE = frozenset({"auth", "xpulse", "xlicense", "xflow"})


def refusal(plugin: str, payload: Any, tenant_id: str) -> Optional[str]:
    """Pourquoi un run de `tenant_id` ne peut pas faire cet appel ; `None` : il peut."""
    if plugin in INFRASTRUCTURE:
        return (
            f"une automatisation ne peut pas appeler « {plugin} », qui sert toutes les organisations. "
            "Pour prévenir quelqu'un, utilisez l'action doc.notify de xcore-doctype."
        )
    if isinstance(payload, dict) and "tenant_id" in payload and payload["tenant_id"] != tenant_id:
        return "une automatisation n'agit que dans son organisation : retirez `tenant_id` de cette étape."
    return None


def definition_refusals(steps: Any, tenant_id: str) -> List[str]:
    """Les mêmes refus, dits au déploiement. Un `tenant_id` calculé (`{{ … }}`) ne se juge qu'à l'exécution."""
    out = []
    for step in steps:
        if step.type != "action":
            continue
        computed = "{{" in str(step.payload.get("tenant_id", ""))
        if why := refusal(step.plugin, {} if computed else step.payload, tenant_id):
            out.append(f"Étape « {step.id} » : {why}")
    return out
