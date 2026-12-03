#!/usr/bin/env python3
"""Test — issue #979 : retrait du topic ntfy codé en dur dans
`creer_projet_ccw_complet.ps1` (audit #113, SEC-010 — aucun secret en dur
dans le code). L'issue #667 avait déjà fait ce retrait côté
`nouveau_projet.py` / watcher / notifications ; ce test couvre le dernier
endroit où l'ancien topic partagé subsistait.

Analyse STATIQUE du texte du script (pas d'exécution PowerShell réelle,
indisponible sous Linux) — même approche que
`test_ajouter_projet_ccw_env_558.py`.

Couvre :
- le paramètre `-TopicNtfy` de `creer_projet_ccw_complet.ps1` n'a plus de
  valeur par défaut codée en dur ;
- l'ancien topic (`hippocampe-ff-galerie-xyz123`) n'apparaît plus dans
  aucun fichier suivi par git, hors `CHANGELOG.md` (qui garde l'historique) ;
- le message affiché à l'étape TOPIC_NTFY distingue le cas « topic fourni »
  du cas « ntfy désactivé, aucun topic fourni ».

Exécution :  python3 -m pytest tests/test_topic_ntfy_ccw_complet_979.py
         ou  python3 tests/test_topic_ntfy_ccw_complet_979.py
"""

import subprocess
import sys
from pathlib import Path

RACINE = Path(__file__).resolve().parent.parent
SCRIPT = RACINE / "creer_projet_ccw_complet.ps1"

ANCIEN_TOPIC = "hippocampe-ff-galerie-xyz123"


def _contenu_script() -> str:
    return SCRIPT.read_text(encoding="utf-8-sig")


def test_parametre_topic_ntfy_sans_defaut_code_en_dur():
    contenu = _contenu_script()
    assert '[string]$TopicNtfy' in contenu
    assert ANCIEN_TOPIC not in contenu
    # Pas de `= "..."` après la déclaration du paramètre : facultatif mais
    # sans valeur par défaut imposée (vide si non fourni, cf. #667).
    for ligne in contenu.splitlines():
        if "$TopicNtfy" in ligne and "param" not in ligne.lower():
            assert "=" not in ligne or "TopicNtfy =" in ligne or "TOPIC_NTFY" in ligne


def test_message_etape_distingue_topic_fourni_ou_non():
    contenu = _contenu_script()
    assert "if ($TopicNtfy)" in contenu
    assert "desactivees" in contenu.replace("é", "e").replace("è", "e")


def test_ancien_topic_absent_des_fichiers_suivis():
    """Aucune occurrence de l'ancien topic dans les fichiers suivis par
    git, hors CHANGELOG*.md (qui garde l'historique des issues passées)."""
    resultat = subprocess.run(
        ["git", "ls-files"], cwd=RACINE, capture_output=True, text=True)
    if resultat.returncode != 0:
        # Pas un dépôt git (ex. extraction git archive sans .git) : repli
        # sur un parcours direct, qui ne contient par construction que des
        # fichiers suivis.
        fichiers = [str(p.relative_to(RACINE)) for p in RACINE.rglob("*")
                    if p.is_file()]
    else:
        fichiers = resultat.stdout.splitlines()

    fautifs = []
    for rel in fichiers:
        if Path(rel).name.startswith("CHANGELOG"):
            continue
        chemin = RACINE / rel
        try:
            texte = chemin.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        if ANCIEN_TOPIC in texte:
            fautifs.append(rel)
    assert not fautifs, (
        f"ancien topic ntfy '{ANCIEN_TOPIC}' encore présent dans : {fautifs}")


def main() -> int:
    tests = [
        test_parametre_topic_ntfy_sans_defaut_code_en_dur,
        test_message_etape_distingue_topic_fourni_ou_non,
        test_ancien_topic_absent_des_fichiers_suivis,
    ]
    echecs = 0
    for fn in tests:
        try:
            fn()
            print(f"  ✓ {fn.__name__}")
        except AssertionError as e:
            echecs += 1
            print(f"  ✗ {fn.__name__}\n      {e}")
    if echecs:
        print(f"\n❌ {echecs} scénario(s) en échec.")
        return 1
    print("\n✅ Tous les scénarios passent.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
