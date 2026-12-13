"""Tests du serveur MCP : un vrai client MCP lui parle, en mémoire, sans réseau."""

from __future__ import annotations

import httpx
import pytest
from fake_site import ASSIGN_PAGE, COURSE_STATE, FakeSite, make_event

from moodle_mcp import credentials
from moodle_mcp.moodle import MoodleClient
from moodle_mcp.server import build_server, format_courses, format_date
from mcp.client import Client

pytestmark = pytest.mark.anyio


def server_for(site: FakeSite, password: str = "bon-mot-de-passe"):
    """Serveur branché sur le faux site au lieu du vrai Moodle."""
    transport = httpx.MockTransport(site.handle)
    return build_server(lambda: MoodleClient("etudiant", password, transport=transport))


def text_of(result) -> str:
    return "\n".join(part.text for part in result.content)


async def test_l_outil_est_annonce_en_lecture_seule():
    async with Client(server_for(FakeSite())) as client:
        tools = (await client.list_tools()).tools
    tool = next(t for t in tools if t.name == "list_courses")
    assert tool.annotations.read_only_hint is True
    assert "filter" in tool.input_schema["properties"]


async def test_list_courses_renvoie_du_markdown():
    async with Client(server_for(FakeSite())) as client:
        result = await client.call_tool("list_courses", {})
    assert not result.is_error
    assert "2 cours" in text_of(result)
    assert "**IA collective** (id 1)" in text_of(result)


async def test_filtre_sur_le_nom():
    async with Client(server_for(FakeSite())) as client:
        result = await client.call_tool("list_courses", {"filter": "anglais"})
    assert "1 cours" in text_of(result)
    assert "Anglais" in text_of(result)


async def test_mot_de_passe_refuse_message_lisible_et_un_seul_essai():
    site = FakeSite()
    async with Client(server_for(site, password="faux")) as client:
        first = await client.call_tool("list_courses", {})
        second = await client.call_tool("list_courses", {})
    assert first.is_error and second.is_error
    assert "refusé" in text_of(first)
    assert len(site.cas_posts) == 1


async def test_sans_identifiants_le_modele_sait_quoi_faire():
    def no_credentials():
        raise credentials.MissingCredentials("Aucun identifiant enregistré : lance `uv run moodle-mcp setup`.")

    async with Client(build_server(no_credentials)) as client:
        result = await client.call_tool("list_courses", {})
    assert result.is_error
    assert "moodle-mcp setup" in text_of(result)


def test_format_avec_categorie_progression_et_entites_html():
    course = {
        "id": 7,
        "fullname": "Maths &amp; IA",
        "coursecategory": "M2 IA",
        "hasprogress": True,
        "progress": 45,
        "hidden": False,
    }
    assert format_courses([course], None) == "1 cours :\n- **Maths & IA** (id 7 · M2 IA · progression 45 %)"


# --- Échéances -----------------------------------------------------------------

# Dimanche 13/12/2026 à 13:59, heure de Paris ; DUE_TONIGHT = le même jour à 23:59.
NOW = 1797166740
DUE_TONIGHT = 1797202740
DAY = 86400


def deadline_server(site: FakeSite):
    transport = httpx.MockTransport(site.handle)
    return build_server(
        lambda: MoodleClient("etudiant", "bon-mot-de-passe", transport=transport),
        clock=lambda: NOW,
    )


def site_with_deadlines() -> FakeSite:
    site = FakeSite()
    site.events = [
        make_event(10, "Slides doit être rendu", NOW - 5 * DAY),
        make_event(11, "Rendu_TP2 doit être rendu", DUE_TONIGHT, course_id=2, course_name="Deep Learning"),
        make_event(12, "Quiz final", NOW + 3 * DAY, action="Faire le test", actionable=False),
        make_event(13, "Projet", NOW + 40 * DAY),
    ]
    return site


def test_date_a_l_heure_de_paris():
    assert format_date(DUE_TONIGHT) == "dim. 13/12 à 23:59"


async def test_echeances_en_retard_puis_a_venir():
    async with Client(deadline_server(site_with_deadlines())) as client:
        result = await client.call_tool("list_deadlines", {})
    text = text_of(result)
    assert not result.is_error
    assert text.index("En retard (1)") < text.index("Slides") < text.index("À venir")
    assert "**dim. 13/12 à 23:59** · Rendu_TP2 doit être rendu · Deep Learning (cours 2)" in text
    assert "Faire le test (pas encore possible)" in text
    assert "Projet" not in text  # dans 40 jours, hors des 14 jours par défaut


async def test_echeances_sans_retard_et_par_cours():
    site = site_with_deadlines()
    async with Client(deadline_server(site)) as client:
        result = await client.call_tool("list_deadlines", {"include_overdue": False, "course_id": 2, "days": 60})
    text = text_of(result)
    assert "En retard" not in text
    assert "Rendu_TP2" in text and "Quiz final" not in text and "Projet" not in text
    assert site.ajax_calls[-1]["args"]["timesortfrom"] == NOW


async def test_aucune_echeance():
    async with Client(deadline_server(FakeSite())) as client:
        result = await client.call_tool("list_deadlines", {"include_overdue": False})
    assert "Aucune échéance à venir" in text_of(result)


async def test_nombre_de_jours_borne():
    async with Client(deadline_server(FakeSite())) as client:
        result = await client.call_tool("list_deadlines", {"days": 0})
    assert result.is_error


# --- Plan de cours, pages, devoirs, téléchargements ---------------------------------


def tools_server(site: FakeSite, downloads=None):
    transport = httpx.MockTransport(site.handle)
    return build_server(
        lambda: MoodleClient("etudiant", "bon-mot-de-passe", transport=transport),
        downloads=downloads,
    )


async def test_plan_du_cours():
    site = FakeSite()
    site.course_state = COURSE_STATE
    async with Client(tools_server(site)) as client:
        result = await client.call_tool("get_course", {"course_id": 9094})
    text = text_of(result)
    assert text.index("## Généralités") < text.index("## Rendus TPs")
    assert "- [Devoir] Rendu_TP2 (id 101) · https://cours.univ-reims.fr/mod/assign/view.php?id=101" in text
    assert "Texte d'introduction : read_page(https://cours.univ-reims.fr/course/section.php?id=11)" in text
    assert "[Test] Examen (id 102) · pas accessible pour toi" in text


async def test_detail_d_un_devoir():
    site = FakeSite()
    site.add_page("/mod/assign/view.php?id=101", ASSIGN_PAGE)
    async with Client(tools_server(site)) as client:
        result = await client.call_tool("get_assignment", {"assignment_id": 101})
    text = text_of(result)
    assert not result.is_error
    assert text.startswith("# Rendu_TP2")
    assert "- À rendre : dimanche 13 décembre 2026, 23:59" in text
    assert "## Fichiers joints par l'enseignant" in text
    assert "- Statut des travaux remis : Aucun devoir n’a encore été remis" in text


async def test_un_id_qui_n_est_pas_un_devoir():
    site = FakeSite()
    site.add_page("/mod/assign/view.php?id=5", "<div id='region-main'>Erreur : module inconnu</div>")
    async with Client(tools_server(site)) as client:
        result = await client.call_tool("get_assignment", {"assignment_id": 5})
    assert result.is_error
    assert "ne ressemble pas à un devoir" in text_of(result)


async def test_longue_page_lue_en_plusieurs_morceaux():
    site = FakeSite()
    site.add_page("/mod/page/view.php?id=5", "<div id='region-main'><p>" + "mot " * 5000 + "</p><p>FIN</p></div>")
    async with Client(tools_server(site)) as client:
        first = text_of(await client.call_tool("read_page", {"url": "/mod/page/view.php?id=5"}))
        assert "Page coupée" in first and "FIN" not in first
        offset = int(first.rsplit("offset=", 1)[1].rstrip(".]"))
        second = text_of(await client.call_tool("read_page", {"url": "/mod/page/view.php?id=5", "offset": offset}))
    assert "(suite" in second and "FIN" in second and "Page coupée" not in second


async def test_lien_exterieur_explique_au_modele():
    site = FakeSite()
    site.add_redirect("/mod/url/view.php?id=6", "https://example.org/doc")
    async with Client(tools_server(site)) as client:
        result = await client.call_tool("read_page", {"url": "https://cours.univ-reims.fr/mod/url/view.php?id=6"})
    assert result.is_error
    assert "hors de Moodle, vers https://example.org/doc" in text_of(result)


async def test_telechargement_dans_un_sous_dossier(tmp_path):
    site = FakeSite()
    site.add_file("/pluginfile.php/9/x/TP2.pdf", b"%PDF-1.4", "TP2.pdf")
    async with Client(tools_server(site, downloads=tmp_path)) as client:
        result = await client.call_tool(
            "download_file", {"url": "/pluginfile.php/9/x/TP2.pdf", "subfolder": "../Deep Learning"}
        )
    saved = tmp_path / "_Deep Learning" / "TP2.pdf"
    assert text_of(result) == f"Fichier enregistré : {saved} (1 Ko)"
    assert saved.read_bytes() == b"%PDF-1.4"


async def test_download_file_annonce_qu_il_ecrit_sans_effacer():
    async with Client(tools_server(FakeSite())) as client:
        tools = {t.name: t for t in (await client.list_tools()).tools}
    assert set(tools) == {"list_courses", "list_deadlines", "get_course", "read_page", "get_assignment", "download_file"}
    assert tools["download_file"].annotations.read_only_hint is False
    assert tools["download_file"].annotations.destructive_hint is False
    assert tools["read_page"].annotations.read_only_hint is True
