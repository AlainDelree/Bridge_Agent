#!/usr/bin/env python3
"""Test de non-régression — issue #1007 (suite #1006) : estimer_duree()
calculait la médiane sur TOUTES les COMPLEXITE mélangées d'un même
projet+type+mode dès que l'échantillon global atteignait le seuil minimal
(SEUIL_ESTIM_CORRECT) — la COMPLEXITE n'intervenait que dans le repli
calibration (etat_timeout.json), presque jamais atteint pour un projet
actif. Une issue `lourd` recevait donc la même estimation qu'une issue
`rapide` du même projet/type/mode (étude #1006, sous-estimation nette sur
1767 tentatives en écriture).

Couvre :
1. Deux COMPLEXITE différentes d'un même projet/type/mode produisent des
   estimations DISTINCTES quand chacune a un échantillon suffisant.
2. Repli sur le mélange de toutes les COMPLEXITE quand l'échantillon filtré
   par COMPLEXITE est trop pauvre (< SEUIL_ESTIM_CORRECT) — comportement
   d'avant #1007, jamais d'absence d'estimation pour cette seule raison.
3. Les lignes d'historique SANS COMPLEXITE ne comptent jamais dans le
   filtrage précis par COMPLEXITE, seulement dans le repli mélange.
4. Les exclusions existantes (tentatives expirées `expiree=True`) restent
   appliquées, y compris dans le filtrage précis par COMPLEXITE.
5. Le repli sur la calibration EWMA (etat_timeout.json, issue #520) reste
   inchangé quand ni l'échantillon précis ni le mélange ne suffisent.

Aucun appel réseau ni `gh` réel — uniquement estimer_duree() sur des listes
en mémoire, avec FICHIER_ETAT_TIMEOUT redirigé sur un fichier temporaire
pour le scénario 5.

Exécution :  python3 -m pytest tests/test_estimation_par_complexite_1007.py
        ou : python3 tests/test_estimation_par_complexite_1007.py
"""

import json
import sys
from pathlib import Path

RACINE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(RACINE))

import pytest  # noqa: E402

import watcher  # noqa: E402


@pytest.fixture(autouse=True)
def _isoler(tmp_path, monkeypatch):
    """Comme les autres tests de watcher.py (ex. test_duree_attente_842.py) :
    FICHIER_ETAT_TIMEOUT redirigé, jamais le vrai logs/etat_timeout.json."""
    monkeypatch.setattr(watcher, "FICHIER_ETAT_TIMEOUT", tmp_path / "etat_timeout.json")


def _ligne(complexite, duree, expiree=False, **kwargs):
    ligne = {"projet": "p", "type": "normal", "mode": "write",
             "duree": duree, "expiree": expiree}
    if complexite is not None:
        ligne["complexite"] = complexite
    ligne.update(kwargs)
    return ligne


# ─── 1. Estimation distincte par COMPLEXITE ────────────────────────────────
def test_estimation_distincte_selon_complexite_meme_projet_type_mode():
    historique = (
        [_ligne("rapide", 100) for _ in range(5)]
        + [_ligne("lourd", 1000) for _ in range(5)]
    )
    estim_rapide = watcher.estimer_duree(historique, "p", "normal", "write", "rapide")
    estim_lourd = watcher.estimer_duree(historique, "p", "normal", "write", "lourd")
    assert estim_rapide == {"mediane": 100, "n": 5, "fiabilite": "correct"}, estim_rapide
    assert estim_lourd == {"mediane": 1000, "n": 5, "fiabilite": "correct"}, estim_lourd


# ─── 2. Repli sur le mélange quand l'échantillon par COMPLEXITE est pauvre ─
def test_repli_sur_melange_quand_echantillon_complexite_insuffisant():
    historique = (
        [_ligne("lourd", 1000) for _ in range(2)]    # trop peu pour "lourd" seul
        + [_ligne("rapide", 100) for _ in range(3)]
        + [_ligne("normal", 200) for _ in range(2)]
    )
    # 7 lignes au total (>= SEUIL_ESTIM_CORRECT=5), mélange de COMPLEXITE.
    resultat = watcher.estimer_duree(historique, "p", "normal", "write", "lourd")
    durees_triees = [100, 100, 100, 200, 200, 1000, 1000]
    assert resultat == {"mediane": 200, "n": 7, "fiabilite": "correct"}, (resultat, durees_triees)


# ─── 3. Lignes sans COMPLEXITE : comptent seulement dans le repli ─────────
def test_lignes_sans_complexite_ne_comptent_que_dans_le_repli():
    historique = (
        [_ligne("normal", 300) for _ in range(4)]    # < SEUIL_ESTIM_CORRECT pour "normal" seul
        + [_ligne(None, 300) for _ in range(3)]       # pas de champ "complexite" du tout
    )
    resultat = watcher.estimer_duree(historique, "p", "normal", "write", "normal")
    # Les 4 lignes "normal" seules ne suffisent pas (4 < 5) : repli sur les 7
    # lignes mélangées (les 3 sans COMPLEXITE comprises).
    assert resultat == {"mediane": 300, "n": 7, "fiabilite": "correct"}, resultat

    # Avec seulement les lignes sans COMPLEXITE (aucune ne matche jamais le
    # filtrage précis, quelle que soit la COMPLEXITE demandée) : repli direct.
    historique_sans_complexite = [_ligne(None, 300) for _ in range(5)]
    resultat2 = watcher.estimer_duree(historique_sans_complexite, "p", "normal", "write", "lourd")
    assert resultat2 == {"mediane": 300, "n": 5, "fiabilite": "correct"}, resultat2


# ─── 4. Exclusions existantes inchangées (tentative expirée) ─────────────
def test_tentative_expiree_exclue_y_compris_dans_le_filtrage_par_complexite():
    historique = (
        [_ligne("lourd", 1000, expiree=False) for _ in range(5)]
        + [_ligne("lourd", 50, expiree=True) for _ in range(5)]   # plafond TIMEOUT, pas une durée réelle
    )
    resultat = watcher.estimer_duree(historique, "p", "normal", "write", "lourd")
    assert resultat == {"mediane": 1000, "n": 5, "fiabilite": "correct"}, resultat


# ─── 5. Repli calibration EWMA inchangé (issue #520) ──────────────────────
def test_repli_calibration_inchange_quand_rien_ne_suffit():
    watcher.FICHIER_ETAT_TIMEOUT.write_text(json.dumps({"combinaisons": {
        "p|normal|write|lourd": {"duree_typique": 500.0, "n_observations": 20},
    }}), encoding="utf-8")
    resultat = watcher.estimer_duree([], "p", "normal", "write", "lourd")
    assert resultat == {"mediane": 500, "n": 20, "fiabilite": "sur"}, resultat


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-v"]))
