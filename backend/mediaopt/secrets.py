"""Passwords and keys, kept in the operating system's credential store (Windows Credential Manager).

They are never written to the database, the logs or API responses. The store belongs to
the Windows account that runs the app.
"""

from __future__ import annotations

from pathlib import Path

import keyring
import keyring.errors

from .config import APP_NAME, app_root

# The places where the operating system itself encrypts what is stored.
_SECURE = {"keyring.backends.Windows": "Windows Credential Manager", "keyring.backends.macOS": "macOS Keychain",
           "keyring.backends.SecretService": "Secret Service", "keyring.backends.kwallet": "KWallet"}


class SecretStoreError(RuntimeError):
    pass


def store() -> dict:
    """Where secrets are kept, for the pages. ``secure`` is claimed only for stores known to be."""
    module = type(keyring.get_keyring()).__module__
    return {"secure": module in _SECURE, "name": _SECURE.get(module)}


def built_in(name: str) -> str | None:
    """A key of the app itself that the builder put next to it: packaging/<name>.key, which git ignores."""
    root = app_root()
    folders = (root / "bin", root) if root is not None else (Path(__file__).resolve().parents[2] / "packaging",)
    for folder in folders:
        try:
            key = (folder / f"{name}.key").read_text(encoding="utf-8-sig").strip()
            if key:
                return key
        except (OSError, UnicodeDecodeError):
            continue
    return None


def get_secret(service: str, name: str) -> str | None:
    try:
        return keyring.get_password(f"{APP_NAME}/{service}", name)
    except keyring.errors.KeyringError as e:
        raise SecretStoreError(f"the credential store is not available ({type(e).__name__})") from None


def set_secret(service: str, name: str, value: str) -> None:
    try:
        keyring.set_password(f"{APP_NAME}/{service}", name, value)
    except keyring.errors.KeyringError as e:
        raise SecretStoreError(f"could not save to the credential store ({type(e).__name__})") from None


def delete_secret(service: str, name: str) -> None:
    try:
        keyring.delete_password(f"{APP_NAME}/{service}", name)
    except keyring.errors.PasswordDeleteError:
        pass  # nothing stored
    except keyring.errors.KeyringError as e:
        raise SecretStoreError(f"the credential store is not available ({type(e).__name__})") from None
