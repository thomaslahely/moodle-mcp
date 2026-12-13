"""moodle-mcp : accéder au Moodle de l'URCA depuis un assistant IA.

Commandes :
    moodle-mcp serve    lance le serveur MCP (c'est Claude Code qui l'appelle)
    moodle-mcp setup    enregistre et teste tes identifiants CAS
    moodle-mcp check    se connecte et liste tes cours
    moodle-mcp logout   supprime tes identifiants du trousseau
"""

from __future__ import annotations

import argparse
import getpass
import sys

import httpx

from . import credentials
from .moodle import MoodleClient, MoodleError


def setup() -> int:
    username = input("Identifiant URCA : ").strip()
    password = getpass.getpass("Mot de passe (il ne s'affiche pas) : ")
    # On teste la connexion avant d'enregistrer quoi que ce soit.
    with MoodleClient(username, password) as client:
        courses = client.list_courses()
    credentials.save(username, password)
    print(f"Connexion réussie, {len(courses)} cours trouvés. Identifiants rangés dans le trousseau.")
    return 0


def check() -> int:
    with MoodleClient(*credentials.load()) as client:
        courses = client.list_courses()
    for course in courses:
        print(f"{course['id']:>6}  {course['fullname']}")
    print(f"\n{len(courses)} cours.")
    return 0


def logout() -> int:
    if credentials.delete():
        print("Identifiants supprimés du trousseau.")
    else:
        print("Aucun identifiant à supprimer.")
    return 0


def serve() -> int:
    # Importé ici pour que les autres commandes restent rapides.
    from .server import build_server

    # stdio : on lit les requêtes sur stdin, on répond sur stdout. Plus aucun print après ça.
    build_server().run(transport="stdio")
    return 0


def main() -> None:
    parser = argparse.ArgumentParser(prog="moodle-mcp", description="Accès au Moodle de l'URCA.")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("serve", help="lancer le serveur MCP (stdio)")
    commands.add_parser("setup", help="enregistrer et tester ses identifiants CAS")
    commands.add_parser("check", help="se connecter et lister ses cours")
    commands.add_parser("logout", help="supprimer ses identifiants du trousseau")
    args = parser.parse_args()

    actions = {"serve": serve, "setup": setup, "check": check, "logout": logout}
    try:
        sys.exit(actions[args.command]())
    except (MoodleError, credentials.MissingCredentials) as error:
        print(f"Erreur : {error}", file=sys.stderr)
        sys.exit(1)
    except httpx.HTTPError as error:
        print(f"Erreur réseau : {error}", file=sys.stderr)
        sys.exit(1)
