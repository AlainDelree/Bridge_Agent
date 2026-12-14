#!/usr/bin/env python3
"""Test de non-régression — issue #1002 (diagnostic #1000, incident alchess
#416) : avant cette issue, le watcher ne gardait la sortie d'une tentative
qu'EN MÉMOIRE — tronquée à `LIMITE_STDERR_LOG` (2000 caractères, les 2000
DERNIERS survivant) dès que le garde-fou #581/#757 reclassait la tentative
(verdict absent ou d'échec explicite). Sur un rapport de 4448 caractères, les
2448 premiers avaient disparu : impossible de savoir après coup si pytest
avait tourné, combien de fois, ni avec quel résultat.

Vérifie :
1. `watcher._conserver_sortie_tentative` écrit le texte INTÉGRAL (au-delà de
   2000 caractères) dans un fichier nommé sans ambiguïté (projet, numéro
   d'issue, numéro de tentative), sous `DOSSIER_SORTIES_AGENT` — jamais dans
   un worktree.
2. Une impossibilité d'écrire (dossier remplacé par un fichier) est avalée :
   aucune exception ne remonte, la fonction retourne simplement `None`.
3. `watcher._purger_sorties_agent_perimees` ne supprime que les fichiers DE
   CE PROJET plus anciens que la rétention demandée — les fichiers récents
   et ceux d'un AUTRE projet sont conservés ; `retention_jours <= 0` désarme
   la purge.
4. Intégration bout en bout dans `_executer_une_tentative` (`lancer_claude`
   patché) : la sortie COMPLÈTE (> 2000 caractères, sans ligne de verdict)
   est conservée intégralement sur disque AVANT que le garde-fou #581 ne
   tronque `sortie` pour la suite du traitement — le comportement de
   décision (détection du verdict) reste inchangé, seul le texte original
   n'est plus perdu.

Exécution :  python3 tests/test_conservation_sortie_tentative_1002.py
Sortie      :  code 0 si tous les scénarios passent, 1 sinon.
"""

import os
import sys
import tempfile
import time
from pathlib import Path

RACINE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(RACINE))

import watcher  # noqa: E402


def _isoler(tmp_path: Path, nom_projet: str = "test1002"):
    """Isolation minimale (même esprit que les autres tests du dépôt) :
    `DOSSIER_SORTIES_AGENT` et `CFG` redirigés vers un répertoire jetable,
    jamais le vrai `logs/` du dépôt."""
    ancien_dossier = watcher.DOSSIER_SORTIES_AGENT
    ancien_cfg = watcher.CFG
    watcher.DOSSIER_SORTIES_AGENT = tmp_path / "sorties_agent"
    watcher.CFG = watcher.Config(
        nom=nom_projet, depot="AlainDelree/depot-inexistant-test1002",
        rep_travail=tmp_path,
    )
    return ancien_dossier, ancien_cfg


def _restaurer(ancien_dossier, ancien_cfg):
    watcher.DOSSIER_SORTIES_AGENT = ancien_dossier
    watcher.CFG = ancien_cfg


def test_fichier_cree_avec_contenu_integral_au_dela_de_2000_car():
    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        ancien_dossier, ancien_cfg = _isoler(tmp_path)
        try:
            sortie_longue = "x" * 4448  # même longueur que le rapport perdu (incident alchess #416)
            chemin = watcher._conserver_sortie_tentative(1234, 2, sortie_longue)
            assert chemin is not None, "l'écriture aurait dû réussir"
            assert chemin.exists()
            contenu = chemin.read_text(encoding="utf-8")
            assert len(contenu) == 4448, f"contenu tronqué : {len(contenu)} caractères au lieu de 4448"
            assert contenu == sortie_longue
            # Nom lisible : projet, numéro d'issue, numéro de tentative.
            assert "test1002" in chemin.name
            assert "1234" in chemin.name
            assert chemin.name.endswith("tentative2.txt")
            # Jamais dans un worktree/dépôt projet — isolé sous DOSSIER_SORTIES_AGENT.
            assert chemin.is_relative_to(watcher.DOSSIER_SORTIES_AGENT)
        finally:
            _restaurer(ancien_dossier, ancien_cfg)
    return {"longueur": 4448}


def test_echec_ecriture_navale_aucune_exception_et_retourne_none():
    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        ancien_dossier, ancien_cfg = _isoler(tmp_path)
        try:
            bloque = tmp_path / "bloque"
            bloque.write_text("fichier, pas un dossier", encoding="utf-8")
            # .mkdir(parents=True) lèvera NotADirectoryError : simule disque
            # plein/droits refusés sans dépendre d'un vrai disque plein.
            watcher.DOSSIER_SORTIES_AGENT = bloque / "sorties_agent"
            resultat = watcher._conserver_sortie_tentative(1, 1, "contenu quelconque")
            assert resultat is None, "une erreur d'écriture doit retourner None, jamais lever"
        finally:
            _restaurer(ancien_dossier, ancien_cfg)
    return {"ok": True}


def test_purge_ne_supprime_que_les_fichiers_du_projet_assez_anciens():
    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        ancien_dossier, ancien_cfg = _isoler(tmp_path, nom_projet="projA")
        try:
            watcher.DOSSIER_SORTIES_AGENT.mkdir(parents=True, exist_ok=True)
            vieux_meme_projet = watcher._chemin_sortie_tentative("projA", 1, 1)
            recent_meme_projet = watcher._chemin_sortie_tentative("projA", 2, 1)
            vieux_autre_projet = watcher._chemin_sortie_tentative("projB", 3, 1)
            for chemin in (vieux_meme_projet, recent_meme_projet, vieux_autre_projet):
                chemin.write_text("contenu", encoding="utf-8")

            il_y_a_60_jours = time.time() - 60 * 86400
            os.utime(vieux_meme_projet, (il_y_a_60_jours, il_y_a_60_jours))
            os.utime(vieux_autre_projet, (il_y_a_60_jours, il_y_a_60_jours))

            watcher._purger_sorties_agent_perimees("projA", 30)

            assert not vieux_meme_projet.exists(), "fichier périmé du même projet aurait dû être supprimé"
            assert recent_meme_projet.exists(), "fichier récent ne doit jamais être supprimé"
            assert vieux_autre_projet.exists(), "fichier d'un AUTRE projet ne doit jamais être touché"
        finally:
            _restaurer(ancien_dossier, ancien_cfg)
    return {"ok": True}


def test_purge_desarmee_si_retention_non_positive():
    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        ancien_dossier, ancien_cfg = _isoler(tmp_path, nom_projet="projC")
        try:
            watcher.DOSSIER_SORTIES_AGENT.mkdir(parents=True, exist_ok=True)
            vieux = watcher._chemin_sortie_tentative("projC", 1, 1)
            vieux.write_text("contenu", encoding="utf-8")
            il_y_a_1000_jours = time.time() - 1000 * 86400
            os.utime(vieux, (il_y_a_1000_jours, il_y_a_1000_jours))

            watcher._purger_sorties_agent_perimees("projC", 0)

            assert vieux.exists(), "retention_jours <= 0 doit désarmer la purge"
        finally:
            _restaurer(ancien_dossier, ancien_cfg)
    return {"ok": True}


def test_purge_jamais_levee_si_retention_configuree_non_numerique():
    """Issue #1003 : `_purger_sorties_agent_perimees` doit rester best-effort
    même quand `retention_jours` n'est pas un entier (ex. `CFG` mocké dans
    un test sans ce champ explicitement posé — `Mock` auto-généré, comme
    vécu par `test_verification_commentaire_237.py`). Doit retomber sur la
    valeur par défaut (30 jours) sans jamais lever, et purger en conséquence
    (pas désarmé, contrairement à `retention_jours <= 0`)."""
    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        ancien_dossier, ancien_cfg = _isoler(tmp_path, nom_projet="projD")
        try:
            watcher.DOSSIER_SORTIES_AGENT.mkdir(parents=True, exist_ok=True)
            vieux = watcher._chemin_sortie_tentative("projD", 1, 1)
            recent = watcher._chemin_sortie_tentative("projD", 2, 1)
            vieux.write_text("contenu", encoding="utf-8")
            recent.write_text("contenu", encoding="utf-8")
            il_y_a_60_jours = time.time() - 60 * 86400
            os.utime(vieux, (il_y_a_60_jours, il_y_a_60_jours))

            from unittest import mock
            watcher._purger_sorties_agent_perimees("projD", mock.Mock())  # ne doit lever aucune exception

            assert not vieux.exists(), "réglage non numérique doit retomber sur le défaut (30j) et purger"
            assert recent.exists(), "fichier récent ne doit jamais être supprimé"
        finally:
            _restaurer(ancien_dossier, ancien_cfg)
    return {"ok": True}


def test_conserver_sortie_tentative_jamais_levee_si_retention_non_numerique():
    """Reproduction directe de l'incident du test 237 (issue #1003) :
    `CFG.retention_sorties_agent_jours` est un `Mock` (CFG lui-même mocké
    sans ce champ posé). `_conserver_sortie_tentative` doit quand même
    réussir à écrire le fichier et ne jamais lever — c'est la purge
    best-effort qui absorbe le réglage invalide, pas l'écriture elle-même."""
    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        ancien_dossier = watcher.DOSSIER_SORTIES_AGENT
        ancien_cfg = watcher.CFG
        watcher.DOSSIER_SORTIES_AGENT = tmp_path / "sorties_agent"
        from unittest import mock
        watcher.CFG = mock.Mock(nom="test1003", depot="AlainDelree/depot-inexistant-test1003")
        try:
            chemin = watcher._conserver_sortie_tentative(42, 1, "contenu de test")
            assert chemin is not None, "l'écriture aurait dû réussir malgré le réglage de rétention invalide"
            assert chemin.read_text(encoding="utf-8") == "contenu de test"
        finally:
            watcher.DOSSIER_SORTIES_AGENT = ancien_dossier
            watcher.CFG = ancien_cfg
    return {"ok": True}


def test_sortie_conservee_integralement_avant_troncature_verdict_absent():
    """Reproduction directe du mécanisme de l'incident alchess #416 : un
    rapport de 4448 caractères SANS aucune ligne de verdict déclenche le
    garde-fou #581 (`_executer_une_tentative`), qui tronque `sortie` pour la
    suite du traitement — mais le fichier conservé sur disque, lui, doit
    garder le texte intégral."""
    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        ancien_dossier, ancien_cfg = _isoler(tmp_path, nom_projet="test1002b")
        ancien_lancer_claude = watcher.lancer_claude
        sortie_longue = "y" * 4448  # aucune ligne de verdict dedans
        watcher.lancer_claude = lambda *a, **k: (True, sortie_longue)
        try:
            succes, sortie, stderr_brut, duree, verdict_absent = watcher._executer_une_tentative(
                numero=99991, titre="t", body="b", dry_run=False, mode=watcher.MODE_ECRITURE,
                timeout=60, modele="", perimetre_effectif="", cwd_effectif=tmp_path,
                verrou=None, chemin_scratch=None, chemin_worktree=None,
                empreinte_configs_avant=None, tentative=1,
            )
            # Comportement de décision INCHANGÉ (#581) : verdict absent →
            # échec, et `sortie` renvoyée à l'appelant reste tronquée (seul
            # le fichier sur disque garde le texte intégral).
            assert verdict_absent is True
            assert succes is False
            assert len(sortie) < 4448, "la sortie renvoyée à l'appelant doit rester tronquée (comportement de décision inchangé)"

            chemin = watcher._chemin_sortie_tentative("test1002b", 99991, 1)
            assert chemin.exists(), "le fichier de sortie conservée doit exister"
            assert chemin.read_text(encoding="utf-8") == sortie_longue, "le fichier conservé doit garder le texte intégral"
        finally:
            watcher.lancer_claude = ancien_lancer_claude
            _restaurer(ancien_dossier, ancien_cfg)
    return {"ok": True}


def main() -> int:
    tests = [
        ("Fichier créé avec le contenu intégral (> 2000 caractères)",
         test_fichier_cree_avec_contenu_integral_au_dela_de_2000_car),
        ("Échec d'écriture (disque plein/droits simulés) : aucune exception, None retourné",
         test_echec_ecriture_navale_aucune_exception_et_retourne_none),
        ("Purge : seuls les fichiers assez anciens DU PROJET sont supprimés",
         test_purge_ne_supprime_que_les_fichiers_du_projet_assez_anciens),
        ("Purge désarmée si retention_jours <= 0",
         test_purge_desarmee_si_retention_non_positive),
        ("Purge jamais levée si retention_jours configuré non numérique (#1003)",
         test_purge_jamais_levee_si_retention_configuree_non_numerique),
        ("_conserver_sortie_tentative jamais levée si retention non numérique (#1003)",
         test_conserver_sortie_tentative_jamais_levee_si_retention_non_numerique),
        ("Intégration _executer_une_tentative : texte intégral conservé avant troncature #581",
         test_sortie_conservee_integralement_avant_troncature_verdict_absent),
    ]

    echecs = 0
    for nom, fn in tests:
        try:
            rap = fn()
            print(f"  ✓ {nom}  ({rap})")
        except AssertionError as e:
            echecs += 1
            print(f"  ✗ {nom}\n      {e}")
        except Exception as e:  # noqa: BLE001
            echecs += 1
            print(f"  ✗ {nom} — erreur inattendue : {type(e).__name__}: {e}")

    if echecs:
        print(f"\n❌ {echecs} scénario(s) en échec.")
        return 1
    print("\n✅ Tous les scénarios passent.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
