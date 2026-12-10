"""La phrase secrète d'une sauvegarde (process/sauvegarde.md §3).

Une archive `.xdtbk` ne s'ouvre qu'avec la phrase qui l'a scellée. Elle vient de deux endroits, et de deux seulement :

- un run PLANIFIÉ lit la phrase de sa `Backup Policy` — un champ `Password`, donc déjà scellé au repos par le moteur — en contexte
  système (`SystemReader.secret`) ;
- un run MANUEL peut recevoir la phrase dans la requête : elle ne touche jamais la base.

Ce module est la SEULE porte vers cette phrase. La couche « keys » du noyau (`data_key(tenant, …)`, format `v<n>:` de la spec)
n'existe pas encore dans la version épinglée de xcore : en attendant, le scellé d'une policy est celui du moteur (`Sealer` Fernet,
clé `doctype.secret_key`). Le jour où `keys` arrive, seule cette porte change — aucune archive n'est réécrite.
"""

from __future__ import annotations

from typing import Any

from xcore_doctype.core.errors import DoctypeError
from xcore_doctype.document.tx import SystemReaders

# La phrase protège TOUT ce que l'organisation a écrit : une phrase d'un caractère n'est pas une protection. Huit est un plancher,
# pas une recommandation (l'écran invite à une phrase longue ; ce n'est pas une politique de complexité).
MIN_PASSPHRASE = 8


class BackupSecretError(DoctypeError):
    """Phrase absente, trop courte, ou secret d'organisation indisponible (clé de chiffrement non configurée)."""

    def __init__(self, code: str, message: str, *, status: int = 422) -> None:
        super().__init__(code, message, status=status)


class BackupSecrets:
    """La phrase d'une `Backup Policy`, lue en système, et le contrôle de celle qu'un run manuel apporte."""

    def __init__(self, readers: SystemReaders) -> None:
        self._readers = readers

    async def policy_passphrase(self, tenant: str, policy: str) -> str:
        """La phrase en CLAIR de la policy, ou une erreur : une policy sans phrase ne peut pas produire d'archive."""
        phrase = await self._readers.system(tenant, "backup").secret("Backup Policy", policy, "secret")
        if not phrase:
            raise BackupSecretError(
                "backup_secret_missing",
                f"La politique {policy!r} n'a pas de phrase secrète : renseignez-la pour les sauvegardes planifiées",
            )
        return self.check(phrase)

    @staticmethod
    def check(phrase: Any) -> str:
        """La phrase d'un run manuel : non vide, au moins `MIN_PASSPHRASE` caractères, jamais un autre type."""
        if not isinstance(phrase, str) or len(phrase) < MIN_PASSPHRASE:
            raise BackupSecretError(
                "backup_passphrase_weak",
                f"La phrase secrète doit faire au moins {MIN_PASSPHRASE} caractères",
            )
        return phrase
