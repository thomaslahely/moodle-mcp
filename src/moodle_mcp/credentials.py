"""Identifiants CAS rangés dans le trousseau du système (Trousseau d'accès sur macOS).

Rien n'est écrit dans un fichier du projet : ni l'identifiant, ni le mot de passe.
"""

from __future__ import annotations

import json

import keyring
from keyring.errors import PasswordDeleteError

SERVICE = "moodle-mcp"
ACCOUNT = "cas"


class MissingCredentials(Exception):
    """Aucun identifiant n'a encore été enregistré."""


def save(username: str, password: str) -> None:
    """Range l'identifiant et le mot de passe dans le trousseau."""
    keyring.set_password(SERVICE, ACCOUNT, json.dumps({"username": username, "password": password}))


def load() -> tuple[str, str]:
    """Relit l'identifiant et le mot de passe depuis le trousseau."""
    raw = keyring.get_password(SERVICE, ACCOUNT)
    if raw is None:
        raise MissingCredentials("Aucun identifiant enregistré : lance `uv run moodle-mcp setup`.")
    data = json.loads(raw)
    return data["username"], data["password"]


def delete() -> bool:
    """Supprime les identifiants. Renvoie False s'il n'y avait rien à supprimer."""
    try:
        keyring.delete_password(SERVICE, ACCOUNT)
    except PasswordDeleteError:
        return False
    return True
