#!/usr/bin/env python3
"""Test de non-régression — issue #1005 : un marqueur de panne réseau
(`logs/watcher-<nom>.reseau_panne`, issue #952) ne doit jamais survivre à
son watcher.

Constat (24/12/2026) : le marqueur `watcher-alchess.reseau_panne` datait du
21/12/2026 00:14:48 (3 jours), alors qu'Alain avait internet et travaillait
normalement — le watcher alchess était « inactif » au moment du constat.
Hypothèse retenue (voir ARCHITECTURE.md §17.5, rapport de clôture de cette
issue) : un arrêt brutal du watcher (coupure d'alimentation, `kill -9`, OOM
killer — ou, pour les threads mode_write DÉMONS, même un arrêt PROPRE
survenant pendant qu'ils attendent le réseau) interrompt le code avant qu'il
ait pu retirer sa raison de panne (`_signaler_sortie_panne_reseau`, dans un
`finally` jamais atteint dans ce cas) ; rien ne nettoyait ensuite ce
marqueur, qui restait affiché indéfiniment dans le panneau Infrastructure.

Couvre :
1. `nettoyer_marqueur_panne_reseau_perime` : supprime un marqueur déjà
   présent au démarrage (silence si absent) — scenario_nettoyage_demarrage*.
2. `_reinitialiser_panne_reseau_a_la_sortie` : vide le compteur de raisons
   actives ET retire le marqueur à CHAQUE sortie du watcher (arrêt demandé,
   extinction, erreur), y compris si `CFG` est encore `None` —
   scenario_reinitialisation_sortie*.
3. Bout en bout : `watcher.main()` retire bien un marqueur périmé pré-
   existant AVANT son premier cycle — scenario_integration_demarrage.

Exécution :  python3 tests/test_marqueur_panne_reseau_perime_1005.py
Sortie      :  code 0 si tous les scénarios passent, 1 sinon.
"""

import sys
import tempfile
from pathlib import Path
from unittest import mock

RACINE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(RACINE))

import watcher  # noqa: E402


class StopLoop(Exception):
    """Sentinelle : rompt la boucle infinie de main() sans tuer le process
    de test (même patron que test_coupure_reseau_952.py)."""


def _config_minimal(tmp: Path, nom: str) -> "watcher.Config":
    return watcher.Config(nom=nom, depot="exemple/depot-test", rep_travail=tmp)


# ─── 1. nettoyer_marqueur_panne_reseau_perime ──────────────────────────────

def scenario_nettoyage_demarrage_marqueur_absent_silence():
    """Pas de marqueur à ce démarrage (cas normal, largement majoritaire) :
    aucun log, rien à faire."""
    with tempfile.TemporaryDirectory() as d:
        dossier = Path(d)
        cfg = _config_minimal(dossier, "test_1005_absent")
        with mock.patch.object(watcher, "DOSSIER_LOGS", dossier), \
             mock.patch.object(watcher, "CFG", cfg), \
             mock.patch.object(watcher.log, "warning") as m_warn:
            watcher.nettoyer_marqueur_panne_reseau_perime()
        m_warn.assert_not_called()
    return {"ok": True}


def scenario_nettoyage_demarrage_marqueur_present_supprime_et_journalise():
    """Marqueur périmé présent (cas alchess du 21/12/2026) : supprimé
    inconditionnellement, avec UN avertissement net citant l'issue."""
    with tempfile.TemporaryDirectory() as d:
        dossier = Path(d)
        cfg = _config_minimal(dossier, "test_1005_present")
        marqueur = dossier / "watcher-test_1005_present.reseau_panne"
        marqueur.write_text("2026-12-21T00:14:48", encoding="utf-8")
        with mock.patch.object(watcher, "DOSSIER_LOGS", dossier), \
             mock.patch.object(watcher, "CFG", cfg), \
             mock.patch.object(watcher.log, "warning") as m_warn:
            watcher.nettoyer_marqueur_panne_reseau_perime()
        assert not marqueur.exists(), "Le marqueur périmé aurait dû être supprimé."
        m_warn.assert_called_once()
        (texte,) = m_warn.call_args.args
        assert "1005" in texte, f"L'avertissement devrait citer l'issue #1005 : {texte}"
    return {"ok": True}


# ─── 2. _reinitialiser_panne_reseau_a_la_sortie ────────────────────────────

def scenario_reinitialisation_sortie_sans_raison_active_silence():
    """Aucune raison active à cette sortie (cas normal) : aucun log, le
    marqueur (déjà absent) le reste."""
    with tempfile.TemporaryDirectory() as d:
        dossier = Path(d)
        cfg = _config_minimal(dossier, "test_1005_sortie_vide")
        with mock.patch.object(watcher, "DOSSIER_LOGS", dossier), \
             mock.patch.object(watcher, "CFG", cfg), \
             mock.patch.object(watcher, "_raisons_panne_reseau", set()), \
             mock.patch.object(watcher.log, "warning") as m_warn:
            watcher._reinitialiser_panne_reseau_a_la_sortie("test sans raison")
        m_warn.assert_not_called()
    return {"ok": True}


def scenario_reinitialisation_sortie_avec_raison_active_nettoie_tout():
    """Une raison encore active à cette sortie (ex. un thread mode_write
    DÉMON tué sans passer par son `finally`, issue #337) : le compteur
    repart à vide ET le marqueur est retiré, avec un avertissement citant le
    contexte de sortie fourni par l'appelant."""
    with tempfile.TemporaryDirectory() as d:
        dossier = Path(d)
        cfg = _config_minimal(dossier, "test_1005_sortie_pleine")
        marqueur = dossier / "watcher-test_1005_sortie_pleine.reseau_panne"
        marqueur.write_text("2026-12-24T00:00:00", encoding="utf-8")
        with mock.patch.object(watcher, "DOSSIER_LOGS", dossier), \
             mock.patch.object(watcher, "CFG", cfg), \
             mock.patch.object(watcher, "_raisons_panne_reseau", {"tentative_issue_42"}), \
             mock.patch.object(watcher.log, "warning") as m_warn:
            watcher._reinitialiser_panne_reseau_a_la_sortie("arrêt demandé (test)")
            assert watcher._raisons_panne_reseau == set(), (
                "Le compteur de raisons actives aurait dû repartir à zéro."
            )
        assert not marqueur.exists(), "Le marqueur aurait dû être retiré."
        m_warn.assert_called_once()
        (texte,) = m_warn.call_args.args
        assert "arrêt demandé (test)" in texte, f"Le contexte de sortie devrait apparaître dans le log : {texte}"
    return {"ok": True}


def scenario_reinitialisation_sortie_cfg_absent_ne_plante_pas():
    """`CFG` encore `None` (exception levée AVANT son chargement, tout début
    de `main()`) : le compteur en mémoire est quand même vidé, sans tenter
    d'accéder au disque (pas de crash)."""
    with mock.patch.object(watcher, "CFG", None), \
         mock.patch.object(watcher, "_raisons_panne_reseau", {"liste_issues"}):
        watcher._reinitialiser_panne_reseau_a_la_sortie("exception avant chargement config")
        assert watcher._raisons_panne_reseau == set()
    return {"ok": True}


# ─── 3. Intégration : démarrage réel de main() ─────────────────────────────

def scenario_integration_demarrage_supprime_marqueur_perime():
    """Bout en bout : un marqueur laissé par une session précédente tuée
    brutalement est supprimé par `watcher.main()` lui-même, AVANT même le
    premier appel à `lister_issues()` — jamais besoin d'une suppression
    manuelle (celle qu'Alain a dû faire à la main le 24/12/2026 pour faire
    disparaître l'alerte persistante d'alchess)."""
    nom_cfg = "test_1005_integration_demarrage"
    rep_travail = Path(tempfile.mkdtemp(prefix=f"rep_{nom_cfg}_"))
    conf = tempfile.NamedTemporaryFile(mode="w", suffix=".conf", delete=False, encoding="utf-8")
    conf.write(
        f"NOM = {nom_cfg}\n"
        "DEPOT = exemple/depot-test\n"
        f"REP_TRAVAIL = {rep_travail}\n"
        f"TOPIC_NTFY = {nom_cfg}\n"
        "INTERVALLE = 1\n"
        "DELAI_INACTIVITE_MIN = 20\n"
    )
    conf.close()
    conf_path = Path(conf.name)

    watcher.DOSSIER_LOGS.mkdir(parents=True, exist_ok=True)
    marqueur = watcher.DOSSIER_LOGS / f"watcher-{nom_cfg}.reseau_panne"
    marqueur.write_text("2026-12-21T00:14:48", encoding="utf-8")

    # `lister_issues` renvoie simplement une liste vide (jamais d'exception
    # DEPUIS l'intérieur du `try` de la boucle principale : elle y serait
    # silencieusement avalée par son `except Exception`, laissant la boucle
    # tourner indéfiniment — même piège déjà documenté par
    # scenario_rejeu_au_demarrage de test_coupure_reseau_952.py). C'est
    # `time.sleep` (APRÈS ce `try/except`, en fin de corps de boucle) qui
    # arrête la boucle ici.
    def fake_lister():
        return []

    def fake_sleep(_):
        raise StopLoop()

    argv = ["watcher.py", "--config", str(conf_path)]
    try:
        with mock.patch.object(watcher, "lister_issues", fake_lister), \
             mock.patch.object(watcher, "rafraichir_depot", lambda *a, **k: None), \
             mock.patch.object(watcher, "verifier_accumulation_worktrees", lambda: None), \
             mock.patch.object(watcher, "verifier_plafond_max_write_parallele", lambda: None), \
             mock.patch.object(watcher, "verifier_identite_demarrage", lambda: None), \
             mock.patch.object(watcher, "_reconcilier_issues_en_cours_fermees", lambda *a, **k: None), \
             mock.patch.object(watcher, "rejouer_publications_en_attente", lambda *a, **k: None), \
             mock.patch.object(watcher.time, "sleep", fake_sleep), \
             mock.patch.object(watcher.sys, "argv", argv):
            try:
                watcher.main()
            except StopLoop:
                pass
    finally:
        conf_path.unlink(missing_ok=True)
        (watcher.DOSSIER_LOGS / f"watcher-{nom_cfg}.pid").unlink(missing_ok=True)
        marqueur_existe_encore = marqueur.exists()
        marqueur.unlink(missing_ok=True)

    assert not marqueur_existe_encore, (
        "Le marqueur périmé aurait dû être supprimé dès le démarrage de "
        "main(), avant le premier cycle (issue #1005)."
    )
    return {"ok": True}


def main():
    tests = [
        ("nettoyer_marqueur_panne_reseau_perime : marqueur absent → silence",
         scenario_nettoyage_demarrage_marqueur_absent_silence),
        ("nettoyer_marqueur_panne_reseau_perime : marqueur présent → supprimé + journalisé",
         scenario_nettoyage_demarrage_marqueur_present_supprime_et_journalise),
        ("_reinitialiser_panne_reseau_a_la_sortie : sans raison active → silence",
         scenario_reinitialisation_sortie_sans_raison_active_silence),
        ("_reinitialiser_panne_reseau_a_la_sortie : avec raison active → tout nettoyé",
         scenario_reinitialisation_sortie_avec_raison_active_nettoie_tout),
        ("_reinitialiser_panne_reseau_a_la_sortie : CFG absent → ne plante pas",
         scenario_reinitialisation_sortie_cfg_absent_ne_plante_pas),
        ("Intégration : main() supprime le marqueur périmé avant le 1er cycle",
         scenario_integration_demarrage_supprime_marqueur_perime),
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
