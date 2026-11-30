#!/usr/bin/env python3
"""Test — issue #963 : aucun fichier chiffré ou clé ne doit être suivi par
git (SEC-011 de l'audit #113 de Diagnostique_Programme — « aucun secret,
même chiffré, dans le dépôt »).

Quatre fichiers suivis à tort (`gh.bin`, `bootstrap_publique.pem`,
`test_pause_p1.txt`, `screen/Image_collee.png`) ont été retirés du suivi et
ajoutés au `.gitignore` par cette même issue. Ce test est le garde-fou
pérenne : il échoue si `git ls-files` fait un jour réapparaître un fichier
chiffré ou une clé (extensions `.bin`, `.pem`, `.key`, `.p12`, `.pfx`), où
qu'il soit dans l'arborescence.

`EXCEPTIONS` liste les chemins (relatifs à la racine du dépôt) explicitement
autorisés malgré leur extension — vide au départ : toute entrée future doit
être ajoutée ici consciemment, avec justification en commentaire.

Exécution :  python3 -m pytest tests/test_secrets_hors_suivi_git_963.py
         ou  python3 tests/test_secrets_hors_suivi_git_963.py
"""

import subprocess
import sys
from pathlib import Path

RACINE = Path(__file__).resolve().parent.parent

EXTENSIONS_SURVEILLEES = (".bin", ".pem", ".key", ".p12", ".pfx")

# Chemins (relatifs à la racine du dépôt) explicitement autorisés malgré une
# extension surveillée — vide au départ (issue #963). Toute entrée ajoutée
# ici doit être justifiée en commentaire.
EXCEPTIONS: set[str] = set()


def _fichiers_suivis_a_risque() -> list[str]:
    resultat = subprocess.run(
        ["git", "ls-files"], cwd=RACINE, capture_output=True, text=True, check=True)
    fichiers = resultat.stdout.splitlines()
    return sorted(
        f for f in fichiers
        if f.lower().endswith(EXTENSIONS_SURVEILLEES) and f not in EXCEPTIONS)


def test_aucun_fichier_chiffre_ou_cle_suivi():
    a_risque = _fichiers_suivis_a_risque()
    assert not a_risque, (
        "fichier(s) chiffré(s) ou clé(s) suivi(s) par git (SEC-011, issue "
        f"#963) : {a_risque} — retirer du suivi (`git rm --cached`) et "
        "ajouter au .gitignore, ou ajouter explicitement à EXCEPTIONS avec "
        "justification si réellement légitime")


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
