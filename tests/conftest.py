"""Aide partagée — issue #987 : détection de l'environnement neutralisé d'un
agent (SEC-026, issue #981) et désamorçage du wrapper git pour les tests qui
en ont besoin.

Importable directement (`from conftest import ...`), comme
`garde_fou_faux_executables.py` — le dossier `tests/` est déjà sur
`sys.path` (dir du script lancé directement, ou insertion par pytest en
l'absence de `tests/__init__.py`). Ce fichier double aussi comme conftest
pytest standard (aucune fixture/hook pour l'instant — seulement des
fonctions utilitaires importées explicitement par les tests concernés).
"""

import os
from pathlib import Path

import pytest

NOM_DOSSIER_WRAPPER_GIT = "git_wrapper_sans_push"


def environnement_agent_sec026() -> bool:
    """Détecte si le process tourne dans l'environnement neutralisé posé par
    watcher._env_github_neutralise() pour un agent (SEC-026, issue #981),
    plutôt que dans le terminal normal d'Alain. Fondé sur les deux éléments
    que SEC-026 pose réellement (docs/contexte/lancement_agent.md), jamais
    sur une variable ad hoc :
    - GH_CONFIG_DIR pointe vers un dossier existant et VIDE (DOSSIER_GH_VIDE,
      toujours vide en pratique) ;
    - le PATH commence par un dossier nommé `git_wrapper_sans_push` (le
      wrapper git sans push, posé en tête — chemin exact non comparé : un
      worktree a sa propre copie, à un chemin différent du dépôt principal,
      mais même nom de dossier)."""
    gh_config_dir = os.environ.get("GH_CONFIG_DIR", "")
    if not gh_config_dir:
        return False
    dossier = Path(gh_config_dir)
    try:
        if not dossier.is_dir() or any(dossier.iterdir()):
            return False
    except OSError:
        return False
    premiere_entree = os.environ.get("PATH", "").split(os.pathsep, 1)[0]
    return Path(premiere_entree).name == NOM_DOSSIER_WRAPPER_GIT


RAISON_SKIP_AGENT_SEC026 = (
    "environnement agent SEC-026 : wrapper git sans push + GH_CONFIG_DIR "
    "vide (issue #981) — vérifié par le crochet pre-push d'Alain"
)

skip_si_agent_sec026 = pytest.mark.skipif(
    environnement_agent_sec026(), reason=RAISON_SKIP_AGENT_SEC026)


def path_sans_wrapper_git_sec026(valeur_path: str) -> str:
    """Retire du PATH reçu toute entrée dont le dossier s'appelle
    `git_wrapper_sans_push` — qu'il s'agisse de la copie posée par le
    watcher (production) ou d'une autre copie (ex. celle d'un worktree,
    chemin différent, même nom). Sans ce nettoyage, superposer un second
    exemplaire du wrapper (prepend d'un test par-dessus un PATH déjà
    neutralisé par le watcher) crée une boucle d'exec infinie entre les deux
    copies : chacune, cherchant le « vrai » git en ignorant seulement
    SON PROPRE dossier, retrouve l'AUTRE comme premier candidat — jamais
    constaté dans le terminal normal d'Alain, qui ne porte aucune copie du
    wrapper dans son PATH."""
    entrees = valeur_path.split(os.pathsep) if valeur_path else []
    return os.pathsep.join(e for e in entrees if Path(e).name != NOM_DOSSIER_WRAPPER_GIT)
