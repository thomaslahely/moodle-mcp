"""Un faux CAS et un faux Moodle, pour tester sans réseau ni vrai compte."""

from __future__ import annotations

import json
from collections.abc import Callable
from urllib.parse import parse_qs

import httpx

from moodle_mcp.moodle import LOGIN_URL, MoodleClient

CAS_PAGE = """<html><body>
<form id="fm1" method="post" action="login">
  <input type="text" name="username" value="">
  <input type="password" name="password" value="">
  <input type="checkbox" name="rememberMe" value="true">
  <input type="hidden" name="execution" value="EXEC-1">
  <input type="hidden" name="_eventId" value="submit">
  <input type="hidden" name="geolocation" value="">
  <button type="submit" name="submitBtn" value="SE CONNECTER">Se connecter</button>
</form></body></html>"""

COURSES = [{"id": 1, "fullname": "IA collective"}, {"id": 2, "fullname": "Anglais"}]
CALENDAR = "core_calendar_get_action_events_by_timesort"


def make_event(
    event_id: int, name: str, timesort: int, course_id: int = 1, course_name: str = "IA collective",
    action: str | None = "Ajouter un travail", actionable: bool = True,
) -> dict:
    """Une échéance comme les renvoie Moodle (seulement les champs utiles)."""
    return {
        "id": event_id,
        "name": name,
        "timesort": timesort,
        "modulename": "assign",
        "course": {"id": course_id, "fullname": course_name},
        "action": {"name": action, "actionable": actionable} if action else None,
        "url": f"https://cours.univ-reims.fr/mod/assign/view.php?id={event_id}",
    }


def moodle_page(sesskey: str) -> str:
    return f'<script>M.cfg = {{"wwwroot":"https://cours.univ-reims.fr","sesskey":"{sesskey}"}};</script>'


class FakeSite:
    """Imite le CAS et Moodle : redirections, ticket, cookie de session, sesskey et AJAX."""

    def __init__(self, password: str = "bon-mot-de-passe", cas_page: str = CAS_PAGE) -> None:
        self.password = password
        self.cas_page = cas_page
        self.cas_posts: list[dict[str, list[str]]] = []
        self.logins = 0
        self.sesskey = ""
        self.reject_ajax = False  # True : Moodle refuse toujours la sesskey
        self.events: list[dict] = []  # échéances du calendrier
        self.ajax_calls: list[dict] = []  # appels AJAX reçus (méthode et arguments)
        self.session_id = ""  # valeur attendue du cookie MoodleSession
        self.course_state: dict = {}  # réponse de core_courseformat_get_state
        # Pages et fichiers servis, par chemin avec sa requête (« /mod/x/view.php?id=1 »).
        self.pages: dict[str, Callable[[], httpx.Response]] = {}
        self.requested: list[str] = []  # chemins demandés hors connexion et AJAX

    def expire_session(self) -> None:
        """Moodle oublie la session : le cookie et la sesskey ne valent plus rien."""
        self.session_id = "expiree"
        self.sesskey = "expiree"

    def add_page(self, path: str, html: str) -> None:
        self.pages[path] = lambda: httpx.Response(200, html=html)

    def add_file(self, path: str, content: bytes, filename: str, content_type: str = "application/pdf") -> None:
        headers = {"Content-Type": content_type, "Content-Disposition": f'inline; filename="{filename}"'}
        self.pages[path] = lambda: httpx.Response(200, headers=headers, content=content)

    def add_redirect(self, path: str, location: str) -> None:
        self.pages[path] = lambda: httpx.Response(303, headers={"Location": location})

    def handle(self, request: httpx.Request) -> httpx.Response:
        url = request.url
        if url.host == "cours.univ-reims.fr" and url.path == "/login/index.php":
            if "ticket" not in url.params:
                cas = httpx.URL("https://cas.univ-reims.fr/cas/login", params={"service": LOGIN_URL})
                return httpx.Response(303, headers={"Location": str(cas)})
            # Ticket reçu : nouvelle session Moodle, nouvelle sesskey.
            self.logins += 1
            self.sesskey = f"SK{self.logins}"
            self.session_id = f"S{self.logins}"
            return httpx.Response(
                303,
                headers={
                    "Location": "https://cours.univ-reims.fr/my/",
                    "Set-Cookie": f"MoodleSession={self.session_id}; Path=/; Secure; HttpOnly",
                },
            )
        if url.host == "cas.univ-reims.fr" and url.path == "/cas/login":
            if request.method == "GET":
                return httpx.Response(200, html=self.cas_page)
            form = parse_qs(request.content.decode(), keep_blank_values=True)
            self.cas_posts.append(form)
            if form.get("password") != [self.password]:
                return httpx.Response(401, html=self.cas_page)
            return httpx.Response(302, headers={"Location": f"{LOGIN_URL}&ticket=ST-1"})
        if url.host == "cours.univ-reims.fr" and url.path == "/my/":
            if not self.logged_in(request):
                return httpx.Response(303, headers={"Location": LOGIN_URL})
            return httpx.Response(200, html=moodle_page(self.sesskey))
        if url.host == "cours.univ-reims.fr" and url.path == "/lib/ajax/service.php":
            if self.reject_ajax or url.params.get("sesskey") != self.sesskey:
                error = {"errorcode": "invalidsesskey", "message": "Clé de session invalide"}
                return httpx.Response(200, json=[{"error": True, "exception": error}])
            call = json.loads(request.content)[0]
            assert call["methodname"] == url.params["info"]
            self.ajax_calls.append(call)
            if call["methodname"] == CALENDAR:
                return httpx.Response(200, json=[{"error": False, "data": self.calendar(call["args"])}])
            if call["methodname"] == "core_courseformat_get_state":
                # Comme le vrai Moodle : l'état du cours arrive en chaîne JSON.
                return httpx.Response(200, json=[{"error": False, "data": json.dumps(self.course_state)}])
            return httpx.Response(200, json=[{"error": False, "data": {"courses": COURSES, "nextoffset": 2}}])
        if url.host == "cours.univ-reims.fr":
            path = url.raw_path.decode()
            self.requested.append(path)
            if not self.logged_in(request):
                # Session expirée : Moodle renvoie vers sa page de connexion.
                return httpx.Response(303, headers={"Location": "https://cours.univ-reims.fr/login/index.php"})
            if path in self.pages:
                return self.pages[path]()
        return httpx.Response(404)

    def logged_in(self, request: httpx.Request) -> bool:
        return bool(self.session_id) and f"MoodleSession={self.session_id}" in request.headers.get("cookie", "")

    def calendar(self, args: dict) -> dict:
        """Imite Moodle : tri par date, fenêtre [from, to], pages de limitnum après aftereventid."""
        start, end = args.get("timesortfrom", 0), args.get("timesortto")
        events = sorted(self.events, key=lambda e: (e["timesort"], e["id"]))
        events = [e for e in events if e["timesort"] >= start and (end is None or e["timesort"] <= end)]
        if args.get("aftereventid"):
            ids = [e["id"] for e in events]
            events = events[ids.index(args["aftereventid"]) + 1:]
        page = events[: args.get("limitnum", 20)]
        return {"events": page, "firstid": page[0]["id"] if page else 0, "lastid": page[-1]["id"] if page else 0}


def make_client(site: FakeSite, password: str = "bon-mot-de-passe") -> MoodleClient:
    return MoodleClient("etudiant", password, transport=httpx.MockTransport(site.handle))


# --- Pages de test, écrites à la main sur le modèle des vraies --------------------

ASSIGN_PAGE = """<html><head><title>SMA: Rendu | URCA</title></head><body>
<nav><a href="/my/">Tableau de bord</a></nav>
<div id="page-header"><h1>Rendu_TP2</h1></div>
<div id="region-main">
  <div data-region="activity-information" class="activity-information">
    <div data-region="activity-dates" class="activity-dates">
      <div><strong>Ouvert le :</strong> lundi 7 décembre 2026, 00:00</div>
      <div><strong>À rendre :</strong> dimanche 13 décembre 2026, 23:59</div>
    </div>
  </div>
  <div class="activity-description" id="intro">
    <p>Implémenter le <b>réseau</b> du TP2, voir le <a href="/pluginfile.php/1/mod_assign/intro/schema.png">schéma</a>.</p>
    <ul><li><a href="/pluginfile.php/1/mod_assign/introattachment/0/sujet_TP2.pdf">sujet_TP2.pdf</a> 22 octobre 2026</li></ul>
  </div>
  <form><button>Ajouter un travail</button></form>
  <h2>Statut de remise</h2>
  <table class="generaltable table-bordered">
    <tr><th>Statut des travaux remis</th><td>Aucun devoir n’a encore été remis</td></tr>
    <tr><th>Temps restant</th><td>6 heures 10 min restants</td></tr>
    <tr><th>Commentaires</th><td>___picture___ ___name___</td></tr>
  </table>
  <a href="/mod/forum/subscribe.php?id=3&amp;sesskey=SECRET">Se désabonner</a>
  <script>var cache = 1;</script>
</div></body></html>"""

COURSE_STATE = {
    "course": {
        "id": "9094",
        "sectionlist": ["10", "11"],
        "baseurl": "https://cours.univ-reims.fr/course/view.php?id=9094",
    },
    "section": [
        {"id": "10", "number": 0, "title": "Généralités", "visible": True, "cmlist": ["100"]},
        {
            "id": "11", "number": 1, "title": "Rendus TPs", "visible": True, "hassummary": True,
            "sectionurl": "https://cours.univ-reims.fr/course/section.php?id=11", "cmlist": ["101", "102"],
        },
    ],
    "cm": [
        {"id": "100", "name": "Annonces", "modname": "Forum", "uservisible": True,
         "url": "https://cours.univ-reims.fr/mod/forum/view.php?id=100"},
        {"id": "101", "name": "Rendu_TP2", "modname": "Devoir", "uservisible": True,
         "url": "https://cours.univ-reims.fr/mod/assign/view.php?id=101"},
        {"id": "102", "name": "Examen", "modname": "Test", "uservisible": False, "hascmrestrictions": True,
         "url": "https://cours.univ-reims.fr/mod/quiz/view.php?id=102"},
    ],
}
