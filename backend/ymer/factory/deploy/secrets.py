"""The SSH key a factory deploys with: made by Ymer, or pasted by an editor, and kept
encrypted (AES-GCM, bound to the factory) with a key derived from
``YMER_AI_CREDENTIAL_SECRET`` (or ``YMER_SECRET_KEY`` when that is unset; ``ymerctl
init`` sets both, so rotating the session secret leaves deploy keys readable). It is
never sent back; only its public half is shown, to add to the server's ``~/.ssh/authorized_keys``.
"""

from __future__ import annotations

import io
import os
import uuid

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from ymer.config import Settings
from ymer.factory.deploy import DeployError
from ymer.models import FactoryDeployTarget

MAX_KEY = 16_000


def _derive(secret: str) -> AESGCM:
    key = HKDF(
        algorithm=hashes.SHA256(), length=32, salt=None, info=b"ymer/deploy-ssh-key/v1"
    ).derive(secret.encode())
    return AESGCM(key)


def _cipher(settings: Settings) -> AESGCM:
    """The cipher keys are saved with: ``YMER_AI_CREDENTIAL_SECRET``, which stays the same
    when the session secret is rotated, or else ``YMER_SECRET_KEY``."""
    secret = settings.ai_credential_secret or settings.secret_key
    if len(secret) < 32:
        raise DeployError(
            "Set a random YMER_AI_CREDENTIAL_SECRET of at least 32 characters on the server "
            "before saving deploy keys."
        )
    return _derive(secret)


def _readers(settings: Settings) -> list[AESGCM]:
    """Ciphers a saved key may be read with: the current one first, then the secrets it
    may have been saved with before a rotation."""
    out = [_cipher(settings)]
    for secret in (settings.secret_key, settings.deploy_secret_previous):
        if secret and len(secret) >= 32 and secret != settings.ai_credential_secret:
            out.append(_derive(secret))
    return out


def _aad(factory_id: uuid.UUID) -> bytes:
    return b"deploy-key/" + factory_id.bytes


def encrypt(settings: Settings, factory_id: uuid.UUID, private_key: str) -> bytes:
    nonce = os.urandom(12)
    return nonce + _cipher(settings).encrypt(nonce, private_key.encode(), _aad(factory_id))


def _read(settings: Settings, target: FactoryDeployTarget) -> tuple[str, bool]:
    """(private key, whether it was saved with an older secret)."""
    data = target.ssh_key_encrypted
    if not data:
        raise DeployError("There is no deploy key. Save the server settings again.")
    for index, cipher in enumerate(_readers(settings)):
        try:
            text = cipher.decrypt(data[:12], data[12:], _aad(target.factory_id)).decode()
        except (InvalidTag, ValueError):
            continue
        return text, index > 0
    raise DeployError(
        "The deploy key cannot be read (the server's secret changed). Set the old secret as "
        "YMER_DEPLOY_SECRET_PREVIOUS on the server, or make a new key in the server settings."
    )


def decrypt(settings: Settings, target: FactoryDeployTarget) -> str:
    """The target's private key. Reading never changes what is stored; ``rekey`` saves
    keys again with the current secret."""
    return _read(settings, target)[0]


def rekey(session, settings: Settings) -> tuple[int, int]:
    """Save every deploy key read with an older secret again with the current one.
    Returns (rekeyed, unreadable). A key an editor replaced meanwhile is left as it is:
    the update only applies while the stored ciphertext is the one that was read."""
    from sqlalchemy import select, update

    done = bad = 0
    for target in session.scalars(
        select(FactoryDeployTarget).where(FactoryDeployTarget.ssh_key_encrypted.is_not(None))
    ).all():
        before = target.ssh_key_encrypted
        try:
            text, old = _read(settings, target)
        except DeployError:
            bad += 1
            continue
        if not old:
            continue
        result = session.execute(
            update(FactoryDeployTarget)
            .where(
                FactoryDeployTarget.factory_id == target.factory_id,
                FactoryDeployTarget.ssh_key_encrypted == before,
            )
            .values(ssh_key_encrypted=encrypt(settings, target.factory_id, text))
            .execution_options(synchronize_session=False)
        )
        done += result.rowcount
    session.commit()
    return done, bad


def generate() -> str:
    """A new Ed25519 private key in OpenSSH format."""
    return (
        Ed25519PrivateKey.generate()
        .private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.OpenSSH,
            serialization.NoEncryption(),
        )
        .decode()
    )


def load(private_key: str):
    """The key as paramiko uses it. Raises ValueError for a key it cannot use."""
    import paramiko

    text = (private_key or "").strip() + "\n"
    if len(text) > MAX_KEY or "PRIVATE KEY" not in text:
        raise ValueError("Paste an unencrypted private key (it starts with -----BEGIN).")
    for cls in (paramiko.Ed25519Key, paramiko.ECDSAKey, paramiko.RSAKey):
        try:
            return cls.from_private_key(io.StringIO(text))
        except paramiko.PasswordRequiredException as exc:
            raise ValueError(
                "This key has a passphrase. Use a key without one, made only for deploys."
            ) from exc
        except (paramiko.SSHException, ValueError, TypeError, IndexError):
            continue
    raise ValueError("This is not a private key Ymer can use (Ed25519, ECDSA or RSA).")


def public_line(private_key: str, comment: str = "ymer-deploy") -> str:
    key = load(private_key)
    return f"{key.get_name()} {key.get_base64()} {comment}"


def public_key_for(target: FactoryDeployTarget, settings: Settings) -> str | None:
    if not target.ssh_key_encrypted:
        return None
    try:
        return public_line(decrypt(settings, target), f"ymer-deploy-{target.factory_id.hex[:8]}")
    except (DeployError, ValueError):
        return None
