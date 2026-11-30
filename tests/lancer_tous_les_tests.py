#!/usr/bin/env python3
"""Lanceur unique des tests autonomes `tests/test_*.py` — issue #704.

Ces 37 fichiers ne sont PAS collectés par pytest : chacun est un script
autonome avec son propre `main()` (`python3 tests/test_xxx.py`, code de
sortie 0/1). Ce lanceur les exécute un par un, dans un sous-processus isolé,
avec `PYTHONUTF8=1` forcé dans son environnement : sans ce forçage, une
sortie redirigée (fichier/pipe) retombe sous Windows sur l'encodage cp1252
de la console, qui ne sait pas écrire les symboles ✓/✗/❌ des tests (même
famille que le correctif d'encodage #686/#688) — le script plante au tout
premier affichage, avant d'avoir testé quoi que ce soit (faux positif
massif : 30 fichiers sur 37 mesurés en échec le 29-30/09/2026, 33/37 une
fois PYTHONUTF8=1 forcé).

Un test qui s'ignore proprement sous Windows (code de sortie 0 + message
« (ignoré : ... non applicable sous Windows) ») compte comme réussi — c'est
la convention du dépôt pour les scénarios strictement POSIX.

Avant toute exécution, le lanceur vérifie que les dépendances du projet
(`requirements.txt` + `requirements-dev.txt`) sont bien importables dans
l'interpréteur courant — issue #765 : lancé hors de l'environnement virtuel
du projet, `flask` (et donc toute l'interface web) est introuvable, et une
quarantaine de fichiers échouent d'un coup sans que la cause ne soit
indiquée nulle part (pris pour une régression à deux reprises le même
jour). Vérification fondée sur la disponibilité réelle des paquets plutôt
que sur un chemin `venv/` en dur, pour ne pas déclencher de faux positif
dans un environnement équivalent installé ailleurs (ex. provisioning
Windows, qui installe directement dans l'interpréteur système sans venv).

`FICHIERS_PRIORITAIRES` liste les fichiers à exécuter en tête, avant le
tri alphabétique du reste — issue #965 : `test_secrets_hors_suivi_git_963.py`
doit s'exécuter avant tout autre test de la suite, pour voir l'extraction
`git archive` telle que livrée par le crochet `pre-push`, avant que
d'autres tests n'y recréent des fichiers normalement gitignorés
(`configs/secret_key.bin`, etc.) qu'il prendrait à tort pour suivis par git
en l'absence de `.git`.

Exécution :  python3 tests/lancer_tous_les_tests.py
Sortie      :  code 0 si tous les fichiers réussissent (code de sortie 0
                chacun), 1 si au moins un échoue ou dépasse son délai,
                2 si l'environnement (dépendances manquantes) empêche même
                de commencer — code distinct pour ne pas confondre ce refus
                avec un échec de test.
"""

import importlib.util
import os
import subprocess
import sys
import time
from pathlib import Path

DOSSIER_TESTS = Path(__file__).resolve().parent
RACINE = DOSSIER_TESTS.parent
DELAI_MAX_PAR_FICHIER = 120  # secondes

# Paquets déclarés dans requirements.txt (interface web, dont dépendent la
# quarantaine de fichiers de tests touchés par #765) et requirements-dev.txt
# (pytest, importé par plusieurs fichiers).
DEPENDANCES_REQUISES = ("flask", "werkzeug", "pytest")

CODE_ENVIRONNEMENT_INVALIDE = 2

# Fichiers à exécuter en premier, avant tous les autres (tri alphabétique
# normal pour le reste) — issue #965 : dans une extraction `git archive`
# sans `.git` (crochet `pre-push`), `test_secrets_hors_suivi_git_963.py`
# distingue un fichier suivi d'un fichier gitignoré par simple parcours du
# dossier, faute de `git ls-files` disponible ; il doit donc voir
# l'extraction telle que livrée avant que d'autres tests de la suite n'y
# recréent `configs/secret_key.bin` / `configs/secret_notifications.bin`
# (normalement gitignorés), sous peine de les prendre pour des fichiers
# suivis. Sous pytest, ce n'est pas nécessaire : l'instantané pris au
# chargement du module (issue #964) suffit, tous les modules étant chargés
# avant l'exécution du moindre test.
FICHIERS_PRIORITAIRES = ("test_secrets_hors_suivi_git_963.py",)


def dependances_manquantes(noms=None) -> list[str]:
    if noms is None:
        noms = DEPENDANCES_REQUISES
    return [nom for nom in noms if importlib.util.find_spec(nom) is None]


def _message_environnement_invalide(manquantes: list[str]) -> str:
    liste = ", ".join(manquantes)
    return (
        f"❌ Dépendance(s) manquante(s) dans l'interpréteur courant "
        f"({sys.executable}) : {liste}\n"
        "   Cause probable : l'environnement virtuel du projet n'est pas "
        "activé.\n"
        "   Activation (Linux/macOS) :  source venv/bin/activate\n"
        "   Activation (Windows)     :  venv\\Scripts\\activate\n"
        "   Si les dépendances sont installées ailleurs (sans venv), "
        "installez-les ici :\n"
        "   pip install -r requirements.txt -r requirements-dev.txt"
    )


def _derniere_ligne_utile(texte: str) -> str:
    lignes = [l.strip() for l in texte.splitlines() if l.strip()]
    return lignes[-1] if lignes else "(aucune sortie)"


def _lignes_echec(texte: str) -> list[str]:
    """Lignes à afficher pour un fichier en échec : celles qui portent le
    marqueur de scénario en échec (✗) ou le résumé final (« scénario(s) en
    échec »), ou à défaut les 15 dernières lignes de la sortie — la dernière
    ligne seule peut n'être que du bruit normal émis par un scénario qui
    passe (issue #706, cas 516/REPO_CIBLE)."""
    lignes = [l.rstrip() for l in texte.splitlines() if l.strip()]
    if not lignes:
        return ["(aucune sortie)"]
    pertinentes = [l for l in lignes if "✗" in l or "scénario(s) en échec" in l]
    return pertinentes if pertinentes else lignes[-15:]


def _lancer_un_fichier(chemin: Path) -> tuple[int, str]:
    env = dict(os.environ)
    env["PYTHONUTF8"] = "1"
    try:
        resultat = subprocess.run(
            [sys.executable, str(chemin)],
            cwd=RACINE,
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=DELAI_MAX_PAR_FICHIER,
        )
        sortie = (resultat.stdout or "") + (resultat.stderr or "")
        return resultat.returncode, sortie
    except subprocess.TimeoutExpired as e:
        sortie = (e.stdout or "") + (e.stderr or "")
        return 1, f"(délai dépassé : > {DELAI_MAX_PAR_FICHIER}s)\n{sortie}"


def main() -> int:
    # Robustesse du lanceur lui-même face à une sortie redirigée sous
    # Windows (même catégorie de problème que celle visée par PYTHONUTF8=1
    # dans les sous-processus) : n'affecte ni stdin ni l'environnement des
    # sous-processus lancés ci-dessous.
    for flux in (sys.stdout, sys.stderr):
        try:
            flux.reconfigure(encoding="utf-8", errors="backslashreplace")
        except AttributeError:
            pass

    # Garde-fou #765 : avant quoi que ce soit, s'assurer que l'interpréteur
    # courant a bien accès aux dépendances du projet — sinon la quarantaine
    # de fichiers dépendant de l'interface web échoue d'un coup pour une
    # raison qui n'apparaît dans aucun des résumés individuels.
    manquantes = dependances_manquantes()
    if manquantes:
        print(_message_environnement_invalide(manquantes), file=sys.stderr)
        return CODE_ENVIRONNEMENT_INVALIDE

    fichiers = sorted(DOSSIER_TESTS.glob("test_*.py"))
    if not fichiers:
        print("Aucun fichier tests/test_*.py trouvé.")
        return 1

    prioritaires = [f for f in fichiers if f.name in FICHIERS_PRIORITAIRES]
    prioritaires.sort(key=lambda f: FICHIERS_PRIORITAIRES.index(f.name))
    reste = [f for f in fichiers if f.name not in FICHIERS_PRIORITAIRES]
    fichiers = prioritaires + reste

    echecs = []
    debut_total = time.monotonic()
    for chemin in fichiers:
        debut = time.monotonic()
        code, sortie = _lancer_un_fichier(chemin)
        duree = time.monotonic() - debut
        statut = "✓" if code == 0 else "✗"
        if code == 0:
            print(f"  {statut} {chemin.name:<48} exit={code}  ({duree:.1f}s)  "
                  f"{_derniere_ligne_utile(sortie)}")
        else:
            print(f"  {statut} {chemin.name:<48} exit={code}  ({duree:.1f}s)")
            for ligne in _lignes_echec(sortie):
                print(f"      {ligne}")
            echecs.append(chemin.name)

    duree_totale = time.monotonic() - debut_total
    print(f"\n{len(fichiers)} fichier(s) exécuté(s) en {duree_totale:.1f}s — "
          f"{len(fichiers) - len(echecs)} réussi(s), {len(echecs)} échec(s).")
    if echecs:
        print("❌ Échecs : " + ", ".join(echecs))
        return 1
    print("✅ Tous les fichiers de tests passent.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
