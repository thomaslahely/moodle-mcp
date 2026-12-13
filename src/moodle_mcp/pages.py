"""Lecture des pages HTML de Moodle : conversion en Markdown et extraction des infos utiles.

Ce module ne fait aucune requête : il reçoit du HTML et renvoie du texte. On peut
donc le tester avec de petites pages écrites à la main.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from urllib.parse import urljoin

from bs4 import BeautifulSoup, Tag
from markdownify import markdownify

# Éléments sans intérêt pour le modèle : scripts, menus, formulaires, images, textes cachés.
NOISE = "script, style, noscript, nav, form, button, svg, img, .sr-only, .visually-hidden, .accesshide"


def _soup(html: str) -> BeautifulSoup:
    return BeautifulSoup(html, "html.parser")


def _text(node: Tag) -> str:
    """Le texte d'un élément, sur une ligne, espaces compris."""
    return " ".join(node.get_text(" ", strip=True).split())


def main_region(soup: BeautifulSoup) -> Tag:
    """Le contenu principal de la page, sans l'en-tête, les menus et le pied de page."""
    return soup.select_one("#region-main") or soup.select_one("[role=main]") or soup.body or soup


def page_title(soup: BeautifulSoup) -> str:
    heading = soup.select_one("#page-header h1")
    if heading:
        return _text(heading)
    return _text(soup.title) if soup.title else ""


def clean(root: Tag, base_url: str) -> None:
    """Retire le bruit, rend les liens absolus et neutralise les liens d'action.

    Un lien qui contient une sesskey déclenche une action dans Moodle (se désinscrire
    d'un forum, se déconnecter…). On garde son texte mais on retire le lien, pour que
    le modèle ne puisse jamais le suivre.
    """
    for element in root.select(NOISE):
        element.decompose()
    for link in root.find_all("a", href=True):
        href = urljoin(base_url, link["href"])
        if "sesskey=" in href:
            link.unwrap()
        else:
            link["href"] = href


def to_markdown(node: Tag) -> str:
    text = markdownify(str(node), heading_style="ATX", bullets="-", escape_underscores=False)
    text = "\n".join(line.rstrip() for line in text.splitlines())
    return re.sub(r"\n{3,}", "\n\n", text).strip()


# --- Une page quelconque -----------------------------------------------------------


@dataclass
class Page:
    title: str
    markdown: str


def read_page(html: str, url: str) -> Page:
    """Une page Moodle en Markdown : seulement le contenu principal."""
    soup = _soup(html)
    title = page_title(soup)
    main = main_region(soup)
    clean(main, url)
    return Page(title, to_markdown(main))


def find_file_link(html: str, url: str) -> str | None:
    """Le lien du fichier dans une page intermédiaire de ressource (« cliquez pour ouvrir »)."""
    link = main_region(_soup(html)).select_one("a[href*='/pluginfile.php/']")
    return urljoin(url, link["href"]) if link else None


# --- Un devoir ---------------------------------------------------------------------


@dataclass
class Assignment:
    title: str
    dates: list[str] = field(default_factory=list)
    description: str = ""
    attachments: list[tuple[str, str]] = field(default_factory=list)  # (nom, lien)
    # Une entrée par tableau de la page : (titre, [(libellé, valeur), ...])
    tables: list[tuple[str, list[tuple[str, str]]]] = field(default_factory=list)


def parse_assignment(html: str, url: str) -> Assignment:
    """Lit la page d'un devoir (mod/assign/view.php) : dates, consigne, pièces jointes, statut."""
    soup = _soup(html)
    assignment = Assignment(title=page_title(soup))
    main = main_region(soup)
    clean(main, url)

    # Dates : « Ouvert le : … », « À rendre : … », une par bloc.
    dates = main.select_one("[data-region=activity-dates]")
    if dates:
        lines = [_text(div) for div in dates.find_all("div", recursive=False)]
        assignment.dates = [line for line in lines if line] or [_text(dates)]

    # Consigne, et les fichiers joints par l'enseignant.
    description = main.select_one(".activity-description")
    if description:
        links = description.select("a[href*='/pluginfile.php/']")
        assignment.attachments = [(_text(link) or link["href"].rsplit("/", 1)[-1], link["href"]) for link in links]
        # Moodle range les pièces jointes dans une liste sous la consigne : on la retire
        # du texte, puisqu'elles ont leur propre section. Les liens dans une phrase restent.
        for link in links:
            item = link.find_parent("li")
            if item is not None:
                item.decompose()
        for empty_list in description.find_all(["ul", "ol"]):
            if not empty_list.find("li"):
                empty_list.decompose()
        assignment.description = to_markdown(description)

    # Tableaux : statut de remise, et commentaires de l'enseignant quand il y en a.
    for table in main.select("table.generaltable"):
        heading = table.find_previous(["h2", "h3"])
        rows = []
        for row in table.select("tr"):
            label, value = row.find("th"), row.find("td")
            if not label or not value:
                continue
            value_text = _text(value)
            # Les modèles JavaScript (« ___picture___ ») ne sont pas du contenu.
            if "___" in value_text:
                continue
            rows.append((_text(label), value_text or "-"))
        if rows:
            assignment.tables.append((_text(heading) if heading else "Informations", rows))
    return assignment
