"""Tests de la lecture du HTML (pages.py) et des noms de fichiers (files.py)."""

from __future__ import annotations

from fake_site import ASSIGN_PAGE

from moodle_mcp.files import filename_from, safe_name, unique_path
from moodle_mcp.pages import find_file_link, parse_assignment, read_page

URL = "https://cours.univ-reims.fr/mod/assign/view.php?id=101"


def test_page_garde_seulement_le_contenu_principal():
    page = read_page(ASSIGN_PAGE, URL)
    assert page.title == "Rendu_TP2"
    assert "Implémenter le **réseau** du TP2" in page.markdown
    assert "Tableau de bord" not in page.markdown  # menu, hors du contenu
    assert "var cache" not in page.markdown  # script
    assert "Ajouter un travail" not in page.markdown  # bouton
    assert "(https://cours.univ-reims.fr/pluginfile.php/1/mod_assign/introattachment/0/sujet_TP2.pdf)" in page.markdown


def test_lien_avec_sesskey_neutralise():
    markdown = read_page(ASSIGN_PAGE, URL).markdown
    assert "Se désabonner" in markdown
    assert "sesskey" not in markdown and "SECRET" not in markdown


def test_devoir_dates_consigne_pieces_jointes_statut():
    assignment = parse_assignment(ASSIGN_PAGE, URL)
    assert assignment.title == "Rendu_TP2"
    assert assignment.dates == ["Ouvert le : lundi 7 décembre 2026, 00:00", "À rendre : dimanche 13 décembre 2026, 23:59"]
    assert "réseau" in assignment.description
    assert assignment.attachments == [
        ("schéma", "https://cours.univ-reims.fr/pluginfile.php/1/mod_assign/intro/schema.png"),
        ("sujet_TP2.pdf", "https://cours.univ-reims.fr/pluginfile.php/1/mod_assign/introattachment/0/sujet_TP2.pdf"),
    ]
    # La liste des pièces jointes quitte la consigne ; le lien dans la phrase reste.
    assert "sujet_TP2.pdf" not in assignment.description
    assert "[schéma](https://cours.univ-reims.fr/pluginfile.php/1/mod_assign/intro/schema.png)" in assignment.description
    assert assignment.tables == [
        ("Statut de remise", [
            ("Statut des travaux remis", "Aucun devoir n’a encore été remis"),
            ("Temps restant", "6 heures 10 min restants"),
        ])
    ]  # la ligne « Commentaires » (modèle JavaScript) est ignorée


def test_lien_du_fichier_dans_une_page_intermediaire():
    html = '<div id="region-main"><p>Cliquez :</p><a href="/pluginfile.php/9/x/notes.pdf">notes.pdf</a></div>'
    assert find_file_link(html, URL) == "https://cours.univ-reims.fr/pluginfile.php/9/x/notes.pdf"
    assert find_file_link("<div id='region-main'>rien</div>", URL) is None


def test_nom_de_fichier_donne_par_le_serveur():
    assert filename_from('inline; filename="TP2.pdf"', "https://x/a/b") == "TP2.pdf"
    assert filename_from("attachment; filename*=UTF-8''Cours%20n%C2%B01.pdf", "https://x/a") == "Cours n°1.pdf"
    assert filename_from(None, "https://x/pluginfile.php/1/Mon%20fichier.pdf") == "Mon fichier.pdf"


def test_nom_de_fichier_sans_danger():
    name = safe_name("../../.zshrc")
    assert "/" not in name and not name.startswith(".")
    assert safe_name("") == "fichier"
    assert safe_name("a\x00b\nc.pdf") == "abc.pdf"
    long_name = safe_name("x" * 300 + ".pdf")
    assert len(long_name) == 150 and long_name.endswith(".pdf")


def test_jamais_d_ecrasement(tmp_path):
    (tmp_path / "TP2.pdf").write_bytes(b"ancien")
    assert unique_path(tmp_path, "TP2.pdf").name == "TP2 (1).pdf"
    assert unique_path(tmp_path, "autre.pdf").name == "autre.pdf"
