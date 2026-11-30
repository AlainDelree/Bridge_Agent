#!/usr/bin/env python3
"""Test — issue #963 (adapté par #964) : aucun fichier chiffré ou clé ne
doit être suivi par git (SEC-011 de l'audit #113 de Diagnostique_Programme
— « aucun secret, même chiffré, dans le dépôt »).

Quatre fichiers suivis à tort (`gh.bin`, `bootstrap_publique.pem`,
`test_pause_p1.txt`, `screen/Image_collee.png`) ont été retirés du suivi et
ajoutés au `.gitignore` par l'issue #963. Ce test est le garde-fou
pérenne : il échoue si un fichier chiffré ou une clé (extensions `.bin`,
`.pem`, `.key`, `.p12`, `.pfx`) redevient suivi, où qu'il soit dans
l'arborescence.

Deux modes de détection (issue #964), car le crochet `pre-push` de
Bridge_Agent n'exécute pas les tests dans le dépôt : il extrait le commit
poussé avec `git archive` dans un dossier temporaire sans `.git` et y lance
la suite.
- Dans un vrai dépôt git : `git ls-files` (comme avant #964).
- Sans dépôt git (extraction `git archive`, ou `git` introuvable) :
  parcours direct des fichiers du dossier racine — une telle extraction ne
  contient par construction que les fichiers suivis par git, donc la même
  règle s'applique sans changement.
Si aucun des deux modes n'est utilisable (dossier illisible), le test
échoue avec un message clair plutôt que d'être sauté en silence : le
crochet `pre-push` est précisément le moment où cette protection compte.

`EXCEPTIONS` liste les chemins (relatifs à la racine) explicitement
autorisés malgré leur extension — vide au départ : toute entrée future doit
être ajoutée ici consciemment, avec justification en commentaire.

Exécution :  python3 -m pytest tests/test_secrets_hors_suivi_git_963.py
         ou  python3 tests/test_secrets_hors_suivi_git_963.py
"""

import os
import subprocess
import sys
from pathlib import Path

import pytest

RACINE = Path(__file__).resolve().parent.parent

EXTENSIONS_SURVEILLEES = (".bin", ".pem", ".key", ".p12", ".pfx")

# Chemins (relatifs à la racine du dépôt) explicitement autorisés malgré une
# extension surveillée — vide au départ (issue #963). Toute entrée ajoutée
# ici doit être justifiée en commentaire.
EXCEPTIONS: set[str] = set()


def _env_sans_git_herite() -> dict:
    """Environnement sans les variables `GIT_*` héritées de l'appelant (ex.
    `GIT_DIR` positionné par un crochet git en cours d'exécution) : la
    détection « dépôt ou pas » d'un chemin donné doit reposer uniquement
    sur ce qui s'y trouve réellement, jamais sur le contexte git de qui a
    lancé ce test."""
    return {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}


def _via_git_ls_files(racine: Path) -> "list[str] | None":
    """`git ls-files` si `racine` est un vrai dépôt git ; `None` sinon
    (`git` introuvable, ou code de retour non nul — ex. code 128 « pas un
    dépôt git » dans une extraction `git archive`)."""
    try:
        resultat = subprocess.run(
            ["git", "ls-files"], cwd=racine, capture_output=True, text=True,
            env=_env_sans_git_herite())
    except FileNotFoundError:
        return None
    if resultat.returncode != 0:
        return None
    return resultat.stdout.splitlines()


def _via_parcours_dossier(racine: Path) -> "list[str] | None":
    """Repli sans `.git` (extraction `git archive`, ou `git` introuvable) :
    parcourt tous les fichiers du dossier racine. Une telle extraction ne
    contient que les fichiers suivis par git, donc la même règle s'applique
    directement, sans avoir à reproduire les exclusions de `.gitignore`.
    `None` si le dossier n'est pas lisible."""
    try:
        fichiers = []
        for base, _dossiers, noms in os.walk(racine):
            for nom in noms:
                fichiers.append(str((Path(base) / nom).relative_to(racine)))
        return sorted(fichiers)
    except OSError:
        return None


def _fichiers_suivis(racine: Path) -> "list[str]":
    fichiers = _via_git_ls_files(racine)
    if fichiers is not None:
        return fichiers
    fichiers = _via_parcours_dossier(racine)
    if fichiers is not None:
        return fichiers
    raise RuntimeError(
        f"impossible de lister les fichiers de {racine} : ni `git "
        "ls-files` (pas un dépôt git, ou git introuvable) ni le parcours "
        "direct du dossier (illisible) n'ont fonctionné — ce test ne peut "
        "rien vérifier et refuse donc de passer en silence")


def _fichiers_a_risque(fichiers: "list[str]", exceptions: "set[str]") -> "list[str]":
    return sorted(
        f for f in fichiers
        if f.lower().endswith(EXTENSIONS_SURVEILLEES) and f not in exceptions)


# Instantané pris au chargement du module (phase de collecte pytest, avant
# l'exécution de tout test) — pas dans la fonction de test elle-même. En mode
# sans dépôt git, le parcours direct du dossier ne doit lister que les
# fichiers de l'extraction `git archive` initiale, pas des fichiers créés en
# cours de route par effet de bord d'autres tests de la suite (ex.
# `configs/secret_key.bin`, régénéré à la volée par `create_app()` — constaté
# en conditions réelles du crochet `pre-push`, issue #964).
_FICHIERS_SUIVIS_AU_CHARGEMENT = _fichiers_suivis(RACINE)


def test_aucun_fichier_chiffre_ou_cle_suivi():
    a_risque = _fichiers_a_risque(_FICHIERS_SUIVIS_AU_CHARGEMENT, EXCEPTIONS)
    assert not a_risque, (
        "fichier(s) chiffré(s) ou clé(s) suivi(s) par git (SEC-011, issue "
        f"#963) : {a_risque} — retirer du suivi (`git rm --cached`) et "
        "ajouter au .gitignore, ou ajouter explicitement à EXCEPTIONS avec "
        "justification si réellement légitime")


def test_mode_sans_git_detecte_fichier_interdit(tmp_path):
    (tmp_path / "secret.pem").write_text("clé factice")
    (tmp_path / "ok.txt").write_text("rien à voir")
    assert _via_git_ls_files(tmp_path) is None  # pas de .git : bascule confirmée
    fichiers = _via_parcours_dossier(tmp_path)
    assert fichiers is not None
    assert _fichiers_a_risque(fichiers, set()) == ["secret.pem"]


def test_mode_sans_git_copie_propre_passe(tmp_path):
    (tmp_path / "ok.txt").write_text("rien à voir")
    (tmp_path / "sous_dossier").mkdir()
    (tmp_path / "sous_dossier" / "autre.py").write_text("pass")
    fichiers = _via_parcours_dossier(tmp_path)
    assert fichiers is not None
    assert _fichiers_a_risque(fichiers, set()) == []


def test_exception_toleree_sans_git(tmp_path):
    (tmp_path / "autorise.key").write_text("clé factice autorisée pour ce scénario")
    fichiers = _via_parcours_dossier(tmp_path)
    assert fichiers is not None
    assert _fichiers_a_risque(fichiers, {"autorise.key"}) == []


def test_exception_toleree_avec_git(tmp_path):
    env = _env_sans_git_herite()
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True, env=env)
    (tmp_path / "autorise.key").write_text("clé factice autorisée pour ce scénario")
    subprocess.run(["git", "add", "autorise.key"], cwd=tmp_path, check=True, env=env)
    fichiers = _via_git_ls_files(tmp_path)
    assert fichiers is not None
    assert _fichiers_a_risque(fichiers, {"autorise.key"}) == []


def test_aucun_mode_disponible_echoue_sans_silence(tmp_path, monkeypatch):
    mod = sys.modules[__name__]
    monkeypatch.setattr(mod, "_via_git_ls_files", lambda racine: None)
    monkeypatch.setattr(mod, "_via_parcours_dossier", lambda racine: None)
    with pytest.raises(RuntimeError):
        _fichiers_suivis(tmp_path)


def main() -> int:
    try:
        test_aucun_fichier_chiffre_ou_cle_suivi()
        print("  ✓ test_aucun_fichier_chiffre_ou_cle_suivi")
    except AssertionError as e:
        print(f"  ✗ test_aucun_fichier_chiffre_ou_cle_suivi\n      {e}")
        print("\n❌ 1 scénario(s) en échec.")
        return 1
    print("\n✅ Tous les scénarios passent.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
