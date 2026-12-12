"""Chiffrement des archives `.xdtbk` (features/backups/crypto.py).

Le conteneur doit être opaque : mauvaise phrase, en-tête modifié et octet de chiffré altéré échouent tous AVANT de rendre
le moindre octet ; deux archives de même contenu ne se ressemblent pas (sel et nonce aléatoires). On abaisse le coût
`scrypt` en test — la lenteur est une propriété de production, pas des assertions.
"""

from __future__ import annotations

import pytest

from xcore_doctype.features.backups import crypto


@pytest.fixture(autouse=True)
def _cheap_kdf(monkeypatch):
    monkeypatch.setattr(crypto, "SCRYPT_N", 2**12)


def test_an_archive_round_trips():
    payload = b"PK\x03\x04 pas vraiment un zip" * 50
    blob = crypto.seal(payload, "correct horse battery staple")

    assert crypto.is_archive(blob)
    assert crypto.open(blob, "correct horse battery staple") == payload


def test_the_header_carries_magic_salt_and_nonce_but_never_the_key():
    blob = crypto.seal(b"x", "phrase")
    assert blob.startswith(crypto.MAGIC)
    header = len(crypto.MAGIC) + crypto.SALT_SIZE + crypto.NONCE_SIZE
    assert len(blob) > header


def test_two_seals_of_the_same_bytes_differ():
    a = crypto.seal(b"meme contenu", "phrase")
    b = crypto.seal(b"meme contenu", "phrase")
    assert a != b


def test_a_wrong_passphrase_yields_nothing():
    blob = crypto.seal(b"secret", "bonne phrase")
    with pytest.raises(crypto.BackupCryptoError):
        crypto.open(blob, "mauvaise phrase")


def test_a_tampered_ciphertext_is_refused():
    blob = bytearray(crypto.seal(b"secret", "phrase"))
    blob[-1] ^= 0xFF
    with pytest.raises(crypto.BackupCryptoError):
        crypto.open(bytes(blob), "phrase")


def test_a_tampered_header_is_refused():
    blob = bytearray(crypto.seal(b"secret", "phrase"))
    blob[len(crypto.MAGIC)] ^= 0xFF
    with pytest.raises(crypto.BackupCryptoError):
        crypto.open(bytes(blob), "phrase")


def test_a_foreign_or_truncated_file_is_refused():
    with pytest.raises(crypto.BackupCryptoError):
        crypto.open(b"not an archive at all", "phrase")
    with pytest.raises(crypto.BackupCryptoError):
        crypto.open(crypto.MAGIC + b"too short", "phrase")


def test_an_empty_passphrase_cannot_seal():
    with pytest.raises(crypto.BackupCryptoError):
        crypto.seal(b"x", "")


def test_is_archive_recognises_only_the_magic():
    assert crypto.is_archive(crypto.seal(b"x", "p"))
    assert not crypto.is_archive(b"PK\x03\x04")
    assert not crypto.is_archive(b"")
