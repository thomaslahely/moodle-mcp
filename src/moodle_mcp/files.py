"""Où et sous quel nom enregistrer un fichier téléchargé, sans jamais rien écraser."""

from __future__ import annotations

import os
from email.message import Message
from pathlib import Path
from urllib.parse import unquote, urlparse

MAX_NAME = 150  # caractères, extension comprise


def download_folder() -> Path:
    """~/Downloads/URCA, ou le dossier donné par la variable MOODLE_MCP_DOWNLOADS."""
    custom = os.environ.get("MOODLE_MCP_DOWNLOADS")
    return Path(custom).expanduser() if custom else Path.home() / "Downloads" / "URCA"


def filename_from(content_disposition: str | None, url: str) -> str:
    """Le nom donné par le serveur (en-tête Content-Disposition), sinon la fin de l'adresse."""
    if content_disposition:
        message = Message()
        message["content-disposition"] = content_disposition
        # get_filename gère aussi la forme encodée filename*=UTF-8''…
        name = message.get_filename()
        if name:
            return name
    return unquote(urlparse(url).path.rsplit("/", 1)[-1])


def safe_name(name: str, fallback: str = "fichier") -> str:
    """Un nom de fichier simple : pas de dossier (/, ..), pas de caractère invisible, pas trop long.

    Le nom vient du serveur ou du modèle : on ne lui fait pas confiance, sinon
    « ../../.zshrc » écrirait en dehors du dossier de téléchargement.
    """
    name = name.replace("/", "_").replace("\\", "_")
    name = "".join(ch for ch in name if ch.isprintable())
    name = name.strip().lstrip(".").strip()
    if not name:
        return fallback
    if len(name) > MAX_NAME:
        stem, dot, suffix = name.rpartition(".")
        if dot and len(suffix) <= 10:
            name = stem[: MAX_NAME - len(suffix) - 1] + "." + suffix
        else:
            name = name[:MAX_NAME]
    return name


def unique_path(folder: Path, name: str) -> Path:
    """folder/name, ou « name (1) », « name (2) »… si le fichier existe déjà."""
    path = folder / name
    stem, suffix = path.stem, path.suffix
    number = 1
    while path.exists():
        path = folder / f"{stem} ({number}){suffix}"
        number += 1
    return path
