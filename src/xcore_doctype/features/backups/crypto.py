"""Chiffrement des archives `.xdtbk` (process/sauvegarde.md §2).

Une archive est un fichier opaque pour l'exploitant : sans la phrase secrète, rien n'en sort. Le conteneur est

    magic("XDTBK1") ‖ sel(16 o) ‖ nonce(12 o) ‖ AES-256-GCM(zip)

Le sel sert à la dérivation `scrypt` de la clé (16 octets aléatoires par archive) ; il n'est pas secret et le décalage
`magic ‖ sel` est authentifié comme données associées, si bien qu'aucun octet de l'en-tête ne peut être modifié sans que
le déchiffrement échoue. Le `nonce` fait 12 octets (GCM). La clé ne quitte jamais la mémoire et n'est jamais écrite dans
l'archive.

Déviation assumée par rapport à la formule abrégée de la spec : le SEL n'y figure pas, mais `scrypt` en exige un. Il est
placé dans l'en-tête (avant le nonce) ; la version de l'en-tête reste portée par `magic` (`XDTBK1`), qu'un futur
changement de paramètres fera passer à `XDTBK2`.

`scrypt` est volontairement coûteux (N = 2^15, r = 8, p = 1 ≈ 32 Mio de mémoire par tentative) : une phrase devinable
par dictionnaire coûte cher à qui essaie de la casser. `cryptography` est une dépendance cœur du paquet.
"""

from __future__ import annotations

import os

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.scrypt import Scrypt

from . import offload

MAGIC = b"XDTBK1"
SALT_SIZE = 16
NONCE_SIZE = 12
KEY_SIZE = 32

# La borne mémoire par défaut d'OpenSSL (32 Mio) vaut exactement 128·N·r pour N = 2^15, r = 8 : c'est le maximum
# acceptable sans `maxmem` (que la liaison `cryptography` 50 n'expose pas). Dépasser N = 2^15 échouerait.
SCRYPT_N = 2**15
SCRYPT_R = 8
SCRYPT_P = 1

_HEADER = len(MAGIC) + SALT_SIZE + NONCE_SIZE


class BackupCryptoError(Exception):
    """Une archive n'a pas pu être scellée ou ouverte (phrase absente, format inconnu, archive altérée, mauvaise clé)."""


def _derive(passphrase: str, salt: bytes) -> bytes:
    if not isinstance(passphrase, str) or not passphrase:
        raise BackupCryptoError("phrase secrète absente")
    return Scrypt(salt=salt, length=KEY_SIZE, n=SCRYPT_N, r=SCRYPT_R, p=SCRYPT_P).derive(
        passphrase.encode("utf-8")
    )


def seal(plain: bytes, passphrase: str) -> bytes:
    """Scelle `plain` (le zip en clair) : renvoie le contenu exact du fichier `.xdtbk`."""
    if not isinstance(plain, (bytes, bytearray)):
        raise BackupCryptoError("contenu à sceller invalide")
    salt = os.urandom(SALT_SIZE)
    nonce = os.urandom(NONCE_SIZE)
    key = _derive(passphrase, salt)
    header = MAGIC + salt
    ciphertext = AESGCM(key).encrypt(nonce, bytes(plain), header)
    return header + nonce + ciphertext


def open(blob: bytes, passphrase: str) -> bytes:
    """Ouvre une archive `.xdtbk`. Nommée `open` comme son pendant `seal`, jamais importée par `*`."""
    if not isinstance(blob, (bytes, bytearray)):
        raise BackupCryptoError("archive invalide")
    blob = bytes(blob)
    if len(blob) < _HEADER:
        raise BackupCryptoError("archive trop courte")
    if not blob.startswith(MAGIC):
        raise BackupCryptoError("ce n'est pas une archive .xdtbk")
    salt = blob[len(MAGIC) : len(MAGIC) + SALT_SIZE]
    nonce = blob[len(MAGIC) + SALT_SIZE : _HEADER]
    ciphertext = blob[_HEADER:]
    header = blob[: len(MAGIC) + SALT_SIZE]
    key = _derive(passphrase, salt)
    try:
        return AESGCM(key).decrypt(nonce, ciphertext, header)
    except InvalidTag:
        raise BackupCryptoError("phrase secrète incorrecte ou archive altérée") from None


def is_archive(blob: bytes) -> bool:
    """Vrai si l'en-tête porte le magic d'une archive `.xdtbk` (sans la déchiffrer)."""
    return isinstance(blob, (bytes, bytearray)) and bytes(blob[: len(MAGIC)]) == MAGIC


async def seal_async(plain: bytes, passphrase: str) -> bytes:
    """`seal` hors de la boucle d'événements : c'est par ici que passe toute route et toute tâche.

    `scrypt` est coûteux par construction (32 Mio, ~75 ms mesurés pour la seule dérivation) et AES-GCM traverse
    l'archive entière : appelé tel quel dans une route `async`, le scellé fait attendre les requêtes des autres.
    `seal` reste pour les outils synchrones (tests, ligne de commande), comme `to_pdf` à côté de `to_pdf_async`.
    """
    return await offload.in_thread(seal, plain, passphrase)


async def open_async(blob: bytes, passphrase: str) -> bytes:
    """`open` hors de la boucle d'événements (même raison : la dérivation coûte autant à l'ouverture qu'au scellé)."""
    return await offload.in_thread(open, blob, passphrase)
