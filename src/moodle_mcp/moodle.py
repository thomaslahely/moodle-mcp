"""Client pour le Moodle de l'URCA : connexion par le CAS, appels AJAX, pages et fichiers.

Le site n'ouvre pas l'API mobile de Moodle. On fait donc comme le navigateur :
on remplit le formulaire du CAS, on garde les cookies, on lit la sesskey dans
la page, puis on appelle /lib/ajax/service.php comme le fait le tableau de bord.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any, TypeVar
from urllib.parse import urljoin

import httpx
from bs4 import BeautifulSoup

from .files import filename_from, safe_name, unique_path
from .pages import find_file_link

T = TypeVar("T")

MOODLE = "https://cours.univ-reims.fr"
CAS = "https://cas.univ-reims.fr"
LOGIN_URL = f"{MOODLE}/login/index.php?authCAS=CAS"
AJAX_URL = f"{MOODLE}/lib/ajax/service.php"
USER_AGENT = "moodle-mcp (projet etudiant, usage personnel)"

# Codes d'erreur Moodle qui veulent dire « la session n'est plus valable ».
SESSION_ERRORS = {"servicerequireslogin", "invalidsesskey", "requireloginerror"}

# Moodle écrit la sesskey dans la page, dans l'objet M.cfg.
SESSKEY_RE = re.compile(r'"sesskey":"([^"]+)"')

MAX_REDIRECTS = 10
MAX_PAGE_BYTES = 5_000_000  # une page HTML plus grosse que ça n'est pas une page de cours
MAX_DOWNLOAD_BYTES = 300_000_000  # 300 Mo, un peu plus que la limite de dépôt du site (250 Mo)


class MoodleError(Exception):
    """Erreur renvoyée par Moodle, ou réponse inattendue."""


class LoginError(MoodleError):
    """Le CAS a refusé la connexion. On ne réessaie pas, pour ne pas bloquer le compte."""


class SessionExpired(MoodleError):
    """La session Moodle n'est plus valable."""


class ExternalLink(MoodleError):
    """Le lien mène hors de Moodle : on ne le suit pas."""

    def __init__(self, url: str) -> None:
        super().__init__(f"Ce lien mène hors de Moodle, vers {url}. Ce serveur ne lit que Moodle.")
        self.url = url


class NotAPage(MoodleError):
    """Le lien est un fichier (PDF…), pas une page."""


def origin(url: str | httpx.URL) -> str:
    """Renvoie « https://hôte » pour comparer deux adresses."""
    url = httpx.URL(url)
    return f"{url.scheme}://{url.host}"


def moodle_url(url: str) -> str:
    """Vérifie qu'une adresse donnée par le modèle est bien une page de Moodle.

    Les adresses relatives (« /mod/… ») sont complétées. Tout le reste est refusé :
    nos cookies de session ne doivent partir que vers Moodle. Une adresse avec une
    sesskey déclencherait une action (se déconnecter, se désinscrire…) : refusée aussi.
    """
    full = urljoin(MOODLE + "/", url.strip())
    parsed = httpx.URL(full)
    if origin(parsed) != MOODLE or parsed.port is not None or parsed.userinfo:
        raise MoodleError("Adresse refusée : ce serveur ne lit que les pages de cours.univ-reims.fr.")
    if "sesskey" in parsed.params:
        raise MoodleError("Adresse refusée : elle déclencherait une action dans Moodle (sesskey).")
    return full


def _is_login(url: str) -> bool:
    """Vrai si Moodle nous renvoie vers la connexion : la session a expiré."""
    return origin(url) == CAS or httpx.URL(url).path == "/login/index.php"


def _is_html(response: httpx.Response) -> bool:
    return response.headers.get("content-type", "").startswith("text/html")


def _check_status(response: httpx.Response) -> None:
    if response.status_code == 404:
        raise MoodleError("Page introuvable sur Moodle (404).")
    if response.status_code == 403:
        raise MoodleError("Moodle refuse l'accès à cette page (403).")
    response.raise_for_status()


def parse_cas_form(html: str) -> tuple[str, dict[str, str]]:
    """Lit le formulaire de connexion du CAS : son adresse d'envoi et tous ses champs."""
    soup = BeautifulSoup(html, "html.parser")
    form = soup.find("form", id="fm1") or soup.find("form")
    if form is None:
        raise MoodleError("Formulaire de connexion du CAS introuvable.")

    fields: dict[str, str] = {}
    for element in form.find_all(["input", "button"]):
        name = element.get("name")
        if not name:
            continue
        kind = (element.get("type") or "").lower()
        # Comme un navigateur : une case non cochée n'est pas envoyée.
        if kind in ("checkbox", "radio") and not element.has_attr("checked"):
            continue
        fields[name] = element.get("value", "")
    return form.get("action") or "", fields


def extract_sesskey(html: str) -> str:
    """Trouve la sesskey dans une page Moodle."""
    match = SESSKEY_RE.search(html)
    if match is None:
        raise SessionExpired("sesskey introuvable : la page n'est pas celle d'un utilisateur connecté.")
    return match.group(1)


def _error(method: str, code: str | None, message: str | None) -> MoodleError:
    """Transforme une erreur Moodle en exception Python."""
    text = f"{method} : {message or code or 'erreur inconnue'}"
    if code in SESSION_ERRORS:
        return SessionExpired(text)
    return MoodleError(text)


class MoodleClient:
    """Une session Moodle : se connecte quand il le faut et appelle les méthodes AJAX."""

    def __init__(
        self,
        username: str,
        password: str,
        *,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self._username = username
        self._password = password
        # Le client garde les cookies de cours. et de cas. d'une requête à l'autre.
        # transport ne sert qu'aux tests, pour remplacer le réseau par un faux site.
        self._http = httpx.Client(
            follow_redirects=True,
            timeout=30.0,
            headers={"User-Agent": USER_AGENT},
            transport=transport,
        )
        self._sesskey: str | None = None
        self._refused = False  # le CAS a dit non : plus aucune tentative

    def close(self) -> None:
        self._http.close()

    def __enter__(self) -> MoodleClient:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    # --- Connexion ---------------------------------------------------------

    def login(self) -> None:
        """Se connecte par le CAS et garde la sesskey."""
        if self._refused:
            raise LoginError("Le CAS a déjà refusé ces identifiants. Relance `moodle-mcp setup`.")
        self._http.cookies.clear()
        self._sesskey = None

        # 1. Moodle nous renvoie vers la page de connexion du CAS.
        page = self._http.get(LOGIN_URL)
        page.raise_for_status()
        if origin(page.url) == MOODLE:
            # Session CAS encore ouverte : Moodle nous a connectés directement.
            self._sesskey = extract_sesskey(page.text)
            return
        if origin(page.url) != CAS:
            raise MoodleError(f"Redirection inattendue vers {page.url.host}.")

        # 2. On remplit le formulaire en gardant tous ses champs cachés.
        action, fields = parse_cas_form(page.text)
        target = urljoin(str(page.url), action)
        if origin(target) != CAS:
            # Le mot de passe ne part jamais ailleurs que sur le CAS.
            raise MoodleError("Le formulaire du CAS envoie vers un autre site : abandon.")
        fields["username"] = self._username
        fields["password"] = self._password

        # 3. Le CAS nous renvoie vers Moodle avec un ticket, et Moodle ouvre la session.
        reply = self._http.post(target, data=fields)
        if reply.status_code >= 500:
            raise MoodleError(f"Le CAS est en erreur ({reply.status_code}), réessaie plus tard.")
        if origin(reply.url) != MOODLE:
            self._refused = True
            if reply.status_code == 401:
                raise LoginError("Identifiant ou mot de passe refusé par le CAS.")
            raise LoginError(
                "Le CAS n'a pas renvoyé vers Moodle (étape en plus, comme une double "
                "authentification ?). Connecte-toi une fois dans un navigateur."
            )
        reply.raise_for_status()
        self._sesskey = extract_sesskey(reply.text)

    # --- Appels AJAX -------------------------------------------------------

    def _with_session(self, action: Callable[[], T]) -> T:
        """Lance action en étant connecté. Si la session a expiré : une seule reconnexion."""
        if self._sesskey is None:
            self.login()
        try:
            return action()
        except SessionExpired:
            self.login()
            return action()

    def ajax(self, method: str, args: dict[str, Any] | None = None) -> Any:
        """Appelle une méthode AJAX de Moodle et renvoie son champ « data »."""
        return self._with_session(lambda: self._call(method, args or {}))

    def _call(self, method: str, args: dict[str, Any]) -> Any:
        response = self._http.post(
            AJAX_URL,
            params={"sesskey": self._sesskey, "info": method},
            json=[{"index": 0, "methodname": method, "args": args}],
        )
        if origin(response.url) != MOODLE:
            raise SessionExpired(f"{method} : Moodle a renvoyé vers la connexion.")
        response.raise_for_status()
        try:
            payload = response.json()
        except ValueError:
            raise MoodleError(f"{method} : réponse illisible, ce n'est pas du JSON.") from None

        # Erreur globale : la requête est refusée avant même d'appeler la méthode.
        if isinstance(payload, dict):
            raise _error(method, payload.get("errorcode"), payload.get("error"))
        # Sinon, une réponse par appel envoyé : ici un seul.
        result = payload[0]
        if result.get("error"):
            exception = result.get("exception") or {}
            raise _error(method, exception.get("errorcode"), exception.get("message"))
        return result.get("data")

    # --- Pages et fichiers ---------------------------------------------------

    def _open(self, url: str, *, stream: bool) -> httpx.Response:
        """GET sur Moodle en suivant les redirections nous-mêmes, sans jamais quitter Moodle.

        httpx suivrait n'importe quelle redirection, même vers un autre site. Ici on
        regarde chaque étape : retour vers la connexion = session expirée, autre site =
        ExternalLink (une activité « URL » de Moodle renvoie souvent vers l'extérieur).
        """
        url = moodle_url(url)
        for _ in range(MAX_REDIRECTS):
            request = self._http.build_request("GET", url)
            response = self._http.send(request, stream=stream, follow_redirects=False)
            if not response.is_redirect:
                return response
            response.close()
            url = urljoin(url, response.headers["location"])
            if _is_login(url):
                raise SessionExpired("Moodle demande de se reconnecter.")
            if origin(url) != MOODLE:
                raise ExternalLink(url)
        raise MoodleError("Trop de redirections.")

    def get_page(self, url: str) -> tuple[str, str]:
        """Renvoie (adresse finale, HTML) d'une page Moodle."""
        return self._with_session(lambda: self._get_page(url))

    def _get_page(self, url: str) -> tuple[str, str]:
        response = self._open(url, stream=True)
        try:
            _check_status(response)
            if not _is_html(response):
                kind = response.headers.get("content-type", "type inconnu").split(";")[0]
                raise NotAPage(f"Ce lien est un fichier ({kind}), pas une page : utilise download_file.")
            if int(response.headers.get("content-length") or 0) > MAX_PAGE_BYTES:
                raise MoodleError("Page trop grosse pour être lue.")
            response.read()
            return str(response.url), response.text
        finally:
            response.close()

    def download(self, url: str, folder: Path, max_bytes: int = MAX_DOWNLOAD_BYTES) -> tuple[Path, int]:
        """Télécharge un fichier de Moodle dans folder. Renvoie (chemin, taille en octets).

        Accepte le lien d'une ressource (mod/resource/view.php) ou d'un fichier
        (pluginfile.php). N'écrase jamais un fichier existant.
        """
        return self._with_session(lambda: self._download(url, folder, max_bytes, allow_page=True))

    def _download(self, url: str, folder: Path, max_bytes: int, *, allow_page: bool) -> tuple[Path, int]:
        response = self._open(url, stream=True)
        try:
            _check_status(response)
            if not _is_html(response):
                return self._save(response, folder, max_bytes)
            if not allow_page:
                raise MoodleError("Le lien du fichier mène à une page.")
            # Certaines ressources s'ouvrent sur une page « cliquez sur le lien » :
            # on y cherche le lien du fichier, une seule fois.
            response.read()
            link = find_file_link(response.text, str(response.url))
        finally:
            response.close()
        if link is None:
            raise NotAPage("Ce lien mène à une page Moodle, pas à un fichier : utilise read_page.")
        return self._download(link, folder, max_bytes, allow_page=False)

    def _save(self, response: httpx.Response, folder: Path, max_bytes: int) -> tuple[Path, int]:
        """Écrit le fichier morceau par morceau, en s'arrêtant s'il dépasse max_bytes."""
        too_big = MoodleError(f"Fichier trop gros (plus de {max_bytes // 1_000_000} Mo).")
        if int(response.headers.get("content-length") or 0) > max_bytes:
            raise too_big
        name = safe_name(filename_from(response.headers.get("content-disposition"), str(response.url)))
        folder.mkdir(parents=True, exist_ok=True)
        path = unique_path(folder, name)
        written = 0
        try:
            # « x » : création seulement, échoue si le fichier existe déjà.
            with path.open("xb") as out:
                for chunk in response.iter_bytes():
                    written += len(chunk)
                    if written > max_bytes:
                        raise too_big
                    out.write(chunk)
        except BaseException:
            path.unlink(missing_ok=True)  # pas de fichier à moitié écrit
            raise
        return path, written

    # --- Fonctions utiles --------------------------------------------------

    def list_courses(self, classification: str = "all") -> list[dict[str, Any]]:
        """Cours où l'on est inscrit, triés par nom (même source que le bloc « Mes cours »)."""
        data = self.ajax(
            "core_course_get_enrolled_courses_by_timeline_classification",
            {"offset": 0, "limit": 0, "classification": classification, "sort": "fullname"},
        )
        return data["courses"]

    def course_state(self, course_id: int) -> dict[str, Any]:
        """Plan d'un cours : sections et activités (même source que la page du cours)."""
        data = self.ajax("core_courseformat_get_state", {"courseid": course_id})
        # Moodle renvoie ici une chaîne JSON, pas un objet.
        return json.loads(data) if isinstance(data, str) else data

    def action_events(self, start: int, end: int | None = None, max_events: int = 200) -> list[dict[str, Any]]:
        """Échéances du calendrier (devoirs à rendre, tests…) entre deux dates en secondes Unix.

        Même source que le bloc « Chronologie » du tableau de bord. Moodle n'en renvoie
        que 50 par appel : on demande la page suivante à partir du dernier événement reçu.
        Seules les actions encore à faire reviennent (un devoir rendu disparaît).
        """
        page_size = 50
        events: list[dict[str, Any]] = []
        after = 0
        while len(events) < max_events:
            args: dict[str, Any] = {
                "timesortfrom": start,
                "limitnum": page_size,
                "aftereventid": after,
                "limittononsuspendedevents": True,
            }
            if end is not None:
                args["timesortto"] = end
            data = self.ajax("core_calendar_get_action_events_by_timesort", args)
            page = data["events"]
            events.extend(page)
            # Fin : page incomplète, ou Moodle n'avance plus (garde-fou contre une boucle).
            if len(page) < page_size or not data.get("lastid") or data["lastid"] == after:
                break
            after = data["lastid"]
        return events[:max_events]
