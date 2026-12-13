"""Tests hors ligne du client Moodle : connexion CAS, sesskey et AJAX."""

from __future__ import annotations

import pytest
from fake_site import CALENDAR, CAS_PAGE, FakeSite, make_client, make_event, moodle_page

from moodle_mcp.moodle import (
    ExternalLink,
    NotAPage,
    LoginError,
    MoodleError,
    SessionExpired,
    extract_sesskey,
    parse_cas_form,
)


# --- Lecture des pages -------------------------------------------------------


def test_formulaire_cas_garde_les_champs_caches():
    action, fields = parse_cas_form(CAS_PAGE)
    assert action == "login"
    assert fields["execution"] == "EXEC-1"
    assert fields["_eventId"] == "submit"
    assert fields["geolocation"] == ""
    assert fields["submitBtn"] == "SE CONNECTER"
    assert "rememberMe" not in fields  # case non cochée


def test_formulaire_absent():
    with pytest.raises(MoodleError):
        parse_cas_form("<html>pas de formulaire</html>")


def test_sesskey_trouvee_dans_la_page():
    assert extract_sesskey(moodle_page("AbC123")) == "AbC123"


def test_sesskey_absente():
    with pytest.raises(SessionExpired):
        extract_sesskey("<html>page de connexion</html>")


# --- Connexion et AJAX -------------------------------------------------------


def test_connexion_puis_liste_des_cours():
    site = FakeSite()
    with make_client(site) as client:
        courses = client.list_courses()

    assert [c["fullname"] for c in courses] == ["IA collective", "Anglais"]
    sent = site.cas_posts[0]
    assert sent["username"] == ["etudiant"]
    assert sent["execution"] == ["EXEC-1"]
    assert sent["_eventId"] == ["submit"]
    assert "rememberMe" not in sent


def test_mot_de_passe_refuse_sans_nouvel_essai():
    site = FakeSite()
    client = make_client(site, password="faux")
    with pytest.raises(LoginError):
        client.list_courses()
    with pytest.raises(LoginError):
        client.list_courses()
    # Un seul envoi au CAS : le deuxième appel n'a rien envoyé.
    assert len(site.cas_posts) == 1


def test_mot_de_passe_jamais_envoye_hors_du_cas():
    page = CAS_PAGE.replace('action="login"', 'action="https://pirate.example/vol"')
    site = FakeSite(cas_page=page)
    with pytest.raises(MoodleError, match="autre site"):
        make_client(site).login()
    assert site.cas_posts == []


def test_session_expiree_une_seule_reconnexion():
    site = FakeSite()
    client = make_client(site)
    client.list_courses()
    site.sesskey = "fermee"  # Moodle a fermé la session
    assert len(client.list_courses()) == 2
    assert site.logins == 2


def test_pas_de_boucle_si_moodle_refuse_toujours():
    site = FakeSite()
    site.reject_ajax = True
    with pytest.raises(SessionExpired):
        make_client(site).list_courses()
    assert site.logins == 2  # connexion de départ + une seule reconnexion


def test_echeances_recuperees_page_par_page():
    site = FakeSite()
    site.events = [make_event(i, f"Devoir {i}", 1_000_000 + i) for i in range(1, 121)]
    events = make_client(site).action_events(start=0)
    assert [e["id"] for e in events] == list(range(1, 121))
    calendar_calls = [c for c in site.ajax_calls if c["methodname"] == CALENDAR]
    assert len(calendar_calls) == 3  # 50 + 50 + 20
    assert calendar_calls[1]["args"]["aftereventid"] == 50


# --- Pages et fichiers -------------------------------------------------------------

PDF = b"%PDF-1.4 faux contenu"


def test_adresses_refusees_sans_aucune_requete():
    site = FakeSite()
    client = make_client(site)
    for url in (
        "https://pirate.example/page",
        "https://cours.univ-reims.fr@pirate.example/",
        "http://cours.univ-reims.fr/my/",
        "https://cours.univ-reims.fr:8443/my/",
        "https://cours.univ-reims.fr/login/logout.php?sesskey=abc",
    ):
        with pytest.raises(MoodleError, match="refusée"):
            client.get_page(url)
    assert site.requested == []


def test_lecture_d_une_page_avec_adresse_relative():
    site = FakeSite()
    site.add_page("/mod/page/view.php?id=5", "<p>Bonjour</p>")
    url, html = make_client(site).get_page("/mod/page/view.php?id=5")
    assert url == "https://cours.univ-reims.fr/mod/page/view.php?id=5"
    assert "Bonjour" in html


def test_redirection_vers_l_exterieur_pas_suivie():
    site = FakeSite()
    site.add_redirect("/mod/url/view.php?id=6", "https://example.org/doc")
    with pytest.raises(ExternalLink) as error:
        make_client(site).get_page("/mod/url/view.php?id=6")
    assert error.value.url == "https://example.org/doc"


def test_session_expiree_sur_une_page():
    site = FakeSite()
    site.add_page("/mod/page/view.php?id=5", "<p>Bonjour</p>")
    client = make_client(site)
    client.get_page("/mod/page/view.php?id=5")
    site.expire_session()
    _, html = client.get_page("/mod/page/view.php?id=5")
    assert "Bonjour" in html
    assert site.logins == 2


def test_un_fichier_n_est_pas_une_page():
    site = FakeSite()
    site.add_file("/pluginfile.php/9/x/TP2.pdf", PDF, "TP2.pdf")
    with pytest.raises(NotAPage, match="download_file"):
        make_client(site).get_page("/pluginfile.php/9/x/TP2.pdf")


def test_telechargement_depuis_la_ressource_sans_ecraser(tmp_path):
    site = FakeSite()
    site.add_redirect("/mod/resource/view.php?id=7", "/pluginfile.php/9/mod_resource/content/1/TP2.pdf")
    site.add_file("/pluginfile.php/9/mod_resource/content/1/TP2.pdf", PDF, "TP2.pdf")
    client = make_client(site)
    path, size = client.download("https://cours.univ-reims.fr/mod/resource/view.php?id=7", tmp_path)
    assert path == tmp_path / "TP2.pdf" and path.read_bytes() == PDF and size == len(PDF)
    again, _ = client.download("https://cours.univ-reims.fr/mod/resource/view.php?id=7", tmp_path)
    assert again.name == "TP2 (1).pdf"
    assert path.read_bytes() == PDF  # le premier n'a pas bougé


def test_telechargement_via_une_page_intermediaire(tmp_path):
    site = FakeSite()
    site.add_page("/mod/resource/view.php?id=8", '<div id="region-main"><a href="/pluginfile.php/9/x/notes.pdf">notes.pdf</a></div>')
    site.add_file("/pluginfile.php/9/x/notes.pdf", PDF, "notes.pdf")
    path, _ = make_client(site).download("/mod/resource/view.php?id=8", tmp_path)
    assert path.name == "notes.pdf"


def test_page_sans_fichier_refusee(tmp_path):
    site = FakeSite()
    site.add_page("/mod/forum/view.php?id=9", "<div id='region-main'>Un forum</div>")
    with pytest.raises(NotAPage, match="read_page"):
        make_client(site).download("/mod/forum/view.php?id=9", tmp_path)


def test_fichier_trop_gros_rien_ne_reste(tmp_path):
    site = FakeSite()
    site.add_file("/pluginfile.php/9/x/gros.zip", b"x" * 100, "gros.zip", "application/zip")
    with pytest.raises(MoodleError, match="trop gros"):
        make_client(site).download("/pluginfile.php/9/x/gros.zip", tmp_path, max_bytes=10)
    assert list(tmp_path.iterdir()) == []


def test_nom_dangereux_reste_dans_le_dossier(tmp_path):
    site = FakeSite()
    site.add_file("/pluginfile.php/9/x/a.sh", b"echo", "../../evil.sh", "text/plain")
    path, _ = make_client(site).download("/pluginfile.php/9/x/a.sh", tmp_path)
    assert path.parent == tmp_path
