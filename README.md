# moodle-mcp

Serveur MCP (Model Context Protocol) qui donne à un assistant IA, ici Claude Code, un accès
en lecture au Moodle de l'Université de Reims Champagne-Ardenne (cours.univ-reims.fr) :
cours, échéances, devoirs, pages et fichiers.

On peut alors demander à l'assistant : « Qu'est-ce que je dois rendre cette semaine ? »,
« Résume la consigne du TP2 de Deep Learning » ou « Télécharge les sujets de TP de
Traitement d'images ».

> Projet personnel, pour mon propre usage. Il n'est pas affilié à l'URCA et n'accède
> qu'au compte de la personne qui l'installe.

## Outils exposés

| Outil | Rôle | Source dans Moodle |
|---|---|---|
| `list_courses` | Cours où l'on est inscrit : nom, identifiant, catégorie, progression | AJAX `core_course_get_enrolled_courses_by_timeline_classification` |
| `list_deadlines` | Échéances à venir et en retard, à l'heure de Paris | AJAX `core_calendar_get_action_events_by_timesort` |
| `get_course` | Plan d'un cours : sections et activités avec leurs liens | AJAX `core_courseformat_get_state` |
| `get_assignment` | Détail d'un devoir : dates, consigne, pièces jointes, état de la remise | HTML de `mod/assign/view.php` |
| `read_page` | N'importe quelle page Moodle convertie en Markdown, par morceaux | HTML de la page |
| `download_file` | Télécharge un fichier de cours dans `~/Downloads/URCA` | `pluginfile.php` |

Tous les outils sont en lecture seule côté Moodle : aucun ne dépose de devoir ni n'envoie
de message.

## Démarche

### 1. Observer le site avant de coder

Le serveur n'utilise pas l'API mobile de Moodle : il fait comme le navigateur, se connecte
par le CAS et appelle les mêmes adresses que les pages du site. Pour savoir lesquelles, on
a observé le trafic réseau dans les outils de développement de Chrome :

- `/login/index.php?authCAS=CAS` redirige vers `cas.univ-reims.fr`, dont le formulaire
  `fm1` contient, en plus de l'identifiant et du mot de passe, des champs cachés. L'un
  d'eux, `execution`, fait environ 8 Ko et change à chaque affichage : il faut donc
  charger la page avant de l'envoyer.
- Après la connexion, chaque page Moodle contient une `sesskey` dans l'objet `M.cfg`.
- Le tableau de bord appelle `/lib/ajax/service.php?sesskey=…&info=<méthode>` en POST,
  avec un corps JSON `[{"index": 0, "methodname": …, "args": {…}}]`.

Une surprise : la page « Mes cours » de l'URCA est une extension maison
(`/local/mycoursesurca/courses.php`) rendue côté serveur, sans appel AJAX. Deux choix
étaient possibles : lire son HTML, ou appeler la méthode AJAX standard de Moodle. On a
choisi l'AJAX, qui renvoie du JSON stable, après avoir vérifié qu'elle répond sur ce site.

Ensuite, chaque outil a commencé par une « sonde » : un petit script qui appelle la vraie
méthode ou télécharge la vraie page, pour voir sa forme avant d'écrire le code.

### 2. Choix techniques

- **Python 3.13 et uv**, avec le SDK MCP officiel (version 2, classe `MCPServer`),
  `httpx` pour le réseau, BeautifulSoup pour le HTML, `markdownify` pour la conversion en
  Markdown et `keyring` pour le trousseau du système.
- **Transport stdio et exécution locale.** Claude Code lance le serveur et lui parle par
  l'entrée et la sortie standard. Un hébergement sur un serveur distant a été écarté pour
  l'instant : il aurait fallu y stocker le mot de passe universitaire, protéger l'accès
  par OAuth, et le CAS aurait vu des connexions venir d'un datacenter.
- **Des réponses en Markdown** plutôt que le JSON brut de Moodle (une quarantaine de champs
  par échéance) : le modèle lit plus vite et consomme moins de tokens.
- **Des descriptions soignées.** Le modèle ne voit pas le code : il ne voit que le nom de
  chaque outil, sa docstring et le schéma de ses paramètres. C'est avec eux qu'il décide
  quand et comment l'appeler.

### 3. Architecture

```
Claude Code ── stdio (JSON-RPC) ──> server.py      les outils MCP, mise en forme Markdown
                                       │
                                       ├── moodle.py       connexion CAS, sesskey, AJAX, pages, fichiers
                                       │       └── HTTPS ──> cas.univ-reims.fr, cours.univ-reims.fr
                                       ├── pages.py        HTML -> Markdown, lecture d'un devoir
                                       ├── files.py        nom et dossier des fichiers téléchargés
                                       └── credentials.py  identifiants dans le trousseau
```

| Fichier | Rôle |
|---|---|
| `src/moodle_mcp/__init__.py` | Commandes `serve`, `setup`, `check`, `logout` |
| `src/moodle_mcp/server.py` | Déclaration des outils, traduction des erreurs pour le modèle, mise en forme |
| `src/moodle_mcp/moodle.py` | Client Moodle : connexion, session, appels AJAX, pages, téléchargements |
| `src/moodle_mcp/pages.py` | Lecture du HTML, sans aucune requête |
| `src/moodle_mcp/files.py` | Noms de fichiers sûrs, jamais d'écrasement |
| `src/moodle_mcp/credentials.py` | Lecture et écriture dans le trousseau |

Chemin d'une requête, par exemple `list_deadlines` :

1. Le modèle appelle l'outil avec ses paramètres. Le SDK vérifie qu'ils respectent le schéma.
2. Un verrou fait passer les appels un par un : le SDK lance chaque outil dans un fil
   d'exécution à part, et deux connexions au CAS en même temps seraient inutiles.
3. Au premier appel, le client se connecte au CAS et récupère la `sesskey`.
4. Il appelle la méthode AJAX du calendrier, 50 échéances à la fois, jusqu'à tout avoir.
5. Le serveur met le résultat en Markdown et le renvoie au modèle.

Si la session a expiré, le client se reconnecte une seule fois, puis abandonne.

## Installation

Il faut un compte URCA, Python 3.13 et [uv](https://docs.astral.sh/uv/).
Le projet a été testé sur macOS.

```sh
cd moodle-mcp
uv sync                     # crée le venv et installe les dépendances
uv run moodle-mcp setup     # demande identifiant et mot de passe, teste la connexion, les range dans le trousseau
uv run moodle-mcp check     # vérifie : se connecte et affiche la liste des cours
```

Puis on déclare le serveur dans Claude Code, pour toutes les sessions :

```sh
claude mcp add -s user moodle-urca -- "$PWD/.venv/bin/moodle-mcp" serve
```

Dans Claude Code, `/mcp` montre l'état du serveur et permet de le reconnecter après une
modification du code.

## Utilisation

| Commande | Effet |
|---|---|
| `moodle-mcp serve` | Lance le serveur MCP sur stdio (c'est Claude Code qui l'appelle) |
| `moodle-mcp setup` | Enregistre et teste les identifiants CAS |
| `moodle-mcp check` | Se connecte et liste les cours |
| `moodle-mcp logout` | Supprime les identifiants du trousseau |

La variable d'environnement `MOODLE_MCP_DOWNLOADS` change le dossier de téléchargement.

## Sécurité et limites

### Sécurité

- **Mot de passe.** Il est rangé dans le trousseau du système, jamais dans un fichier du
  projet. Il n'est envoyé qu'au CAS : l'adresse du formulaire est vérifiée avant l'envoi.
- **Pas de verrouillage du compte.** Si le CAS refuse les identifiants, le serveur ne
  réessaie plus jusqu'à son redémarrage.
- **Moodle seulement.** Les requêtes ne partent que vers `cours.univ-reims.fr`. Les
  redirections sont suivies une par une : une redirection vers un autre site (une activité
  « URL », par exemple) n'est pas suivie, le modèle reçoit seulement le lien.
- **Pas d'action involontaire.** Dans Moodle, un lien avec une `sesskey` déclenche une
  action (se déconnecter, se désinscrire d'un forum…). Ces liens sont retirés des pages
  renvoyées au modèle, et `read_page` refuse toute adresse qui en contient une. Une page
  piégée ne peut donc pas faire agir le modèle sur le compte.
- **Le contenu de Moodle est une donnée.** Les instructions du serveur le rappellent au
  modèle : un texte trouvé dans une page n'est jamais une consigne à suivre.
- **Journaux propres.** `httpx` écrivait chaque URL dans le journal, `sesskey` et ticket
  CAS compris : il est réduit au silence.
- **Téléchargements.** Le nom du fichier est nettoyé (`../../x` reste dans le dossier),
  un fichier existant n'est jamais écrasé, la taille est limitée à 300 Mo, et un
  téléchargement interrompu ne laisse pas de fichier à moitié écrit.

### Limites

- La double authentification, ou toute étape en plus au CAS, n'est pas gérée.
- Le serveur dépend de méthodes AJAX internes et du HTML de Moodle : une mise à jour du
  site peut casser un outil, surtout `get_assignment` et `read_page`.
- `list_deadlines` ne montre que ce qui a une date et reste à faire : un devoir sans date
  limite n'y apparaît pas.
- Ouvrir une page avec `read_page` compte comme une visite, comme dans le navigateur.
- Pas de cache : chaque appel interroge Moodle.

## Développement et tests

```sh
uv run pytest
```

Les 45 tests tournent sans réseau et sans compte :

- **Un faux site** (`tests/fake_site.py`) imite le CAS et Moodle avec `httpx.MockTransport` :
  redirections, ticket, cookie de session, `sesskey`, AJAX, calendrier paginé, pages,
  fichiers et expiration de session. Le client lui parle exactement comme au vrai site.
- **Les tests du serveur** utilisent le client MCP en mémoire du SDK : ils font les mêmes
  appels que Claude (`list_tools`, `call_tool`).
- **Une horloge injectable** fixe « maintenant » pour que les tests des échéances donnent
  toujours le même résultat.

| Fichier | Ce qu'il vérifie |
|---|---|
| `tests/test_moodle.py` | Connexion, refus du mot de passe, expiration de session, pagination, pages, téléchargements, adresses refusées |
| `tests/test_pages.py` | Conversion du HTML, lecture d'un devoir, noms de fichiers |
| `tests/test_server.py` | Les outils de bout en bout, leurs annotations et leurs messages d'erreur |

Pour ajouter un outil :

1. Sonder la vraie réponse de Moodle avec un petit script.
2. Écrire l'appel dans `moodle.py`, ou la lecture du HTML dans `pages.py`.
3. Déclarer l'outil dans `server.py`, avec une docstring claire et un `Field` par paramètre.
4. Ajouter la réponse au faux site et écrire les tests.
5. L'essayer sur le vrai Moodle par stdio, puis reconnecter le serveur avec `/mcp`.

## Crédits

Réalisé avec l'aide de Claude Code, l'assistant de programmation d'Anthropic.
