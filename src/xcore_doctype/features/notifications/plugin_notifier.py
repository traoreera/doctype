"""Prévenir quelqu'un depuis un plugin (service `doctype_notifier`) : la cloche, le temps réel et les canaux qui écoutent tout.

    notifier = self.get_service("doctype_notifier")
    await notifier.notify(tenant, ["rita@acme.test"], title="Votre export est prêt", link="#/app/Export/EXP-1")

C'est la notification DURABLE : elle attend le destinataire dans sa cloche, lue ou non. Un message qui n'a de sens que maintenant (une
progression, « Koné vous écrit ») passe par `xpulse.publish` et ne laisse rien (docs/guide.md §3.7).

Le code d'un plugin est de confiance : aucun droit n'est vérifié et le texte part tel quel. L'organisation est donnée par l'appelant
(jamais lue dans un corps de requête : `writer.context.tenant_id`), et seuls SES membres reçoivent. Rien ne lève : un plugin prévient après
avoir fait son travail, une cloche en panne ne le défait pas ; le nombre rendu dit combien de personnes ont été prévenues.
"""

from __future__ import annotations

from typing import Any, Sequence

from xcore_doctype.features.notifications.notifier import MAX_RECIPIENTS, MESSAGE, Notifier
from xcore_doctype.security.directory import Directory, member_id


class PluginNotifier:
    def __init__(self, notifier: Notifier, directory: Directory, logger: Any = None) -> None:
        self._notifier, self._directory, self._log = notifier, directory, logger

    async def notify(self, tenant: str, users: Sequence[str], title: str, message: str | None = None, link: str | None = None) -> int:
        """Prévient `users` (identifiants ou e-mails de membres de `tenant`), rend combien l'ont été. Un inconnu est ignoré et journalisé.
        `link` : `#/app/<type>/<nom>` ou `https://…`."""
        try:
            asked = [users] if isinstance(users, str) else list(users)
            members = await self._directory.members(tenant)
            found = {u: u if members is None else member_id(members, u) for u in asked if isinstance(u, str) and u}
            if unknown := sum(1 for i in found.values() if i is None):
                self._warn("notification addressees unknown", unknown=unknown, asked=len(found))  # leur nombre, jamais leurs adresses
            ids = list(dict.fromkeys(i for i in found.values() if i))
            reached = 0
            for start in range(0, len(ids), MAX_RECIPIENTS):
                reached += await self._notifier.notify(tenant, ids[start:start + MAX_RECIPIENTS], title=title, message=message, link=link, kind=MESSAGE)
            return reached
        except Exception as e:  # noqa: BLE001 - prévenir ne défait jamais le travail du plugin
            self._warn("plugin notification not sent", error=repr(e))
            return 0

    def _warn(self, message: str, **fields: Any) -> None:
        if self._log is not None:
            self._log.warning(message, **fields)
