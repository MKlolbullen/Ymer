"""The SSH key a factory deploys with: made by Ymer, or pasted by an editor, and kept
encrypted (AES-GCM, bound to the factory) with a key derived from
``YMER_AI_CREDENTIAL_SECRET`` (or ``YMER_SECRET_KEY``). It is never sent back; only its
public half is shown, to add to the server's ``~/.ssh/authorized_keys``.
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


def _cipher(settings: Settings) -> AESGCM:
    secret = settings.ai_credential_secret or settings.secret_key
    if len(secret) < 32:
        raise DeployError(
            "Set a random YMER_AI_CREDENTIAL_SECRET of at least 32 characters on the server "
            "before saving deploy keys."
        )
    key = HKDF(
        algorithm=hashes.SHA256(), length=32, salt=None, info=b"ymer/deploy-ssh-key/v1"
    ).derive(secret.encode())
    return AESGCM(key)


def _aad(factory_id: uuid.UUID) -> bytes:
    return b"deploy-key/" + factory_id.bytes


def encrypt(settings: Settings, factory_id: uuid.UUID, private_key: str) -> bytes:
    nonce = os.urandom(12)
    return nonce + _cipher(settings).encrypt(nonce, private_key.encode(), _aad(factory_id))


def decrypt(settings: Settings, target: FactoryDeployTarget) -> str:
    data = target.ssh_key_encrypted
    if not data:
        raise DeployError("There is no deploy key. Save the server settings again.")
    try:
        return _cipher(settings).decrypt(data[:12], data[12:], _aad(target.factory_id)).decode()
    except (InvalidTag, ValueError) as exc:
        raise DeployError(
            "The deploy key cannot be read (the server's secret changed). Make a new key "
            "in the server settings."
        ) from exc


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
        except (paramiko.SSHException, ValueError, TypeError):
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
