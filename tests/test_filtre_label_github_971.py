#!/usr/bin/env python3
"""Test de non-régression — issue #971 : la recherche GitHub filtrée par
label (`gh issue list --label <label>`) s'est révélée incomplète ou vide à
deux reprises le 02/12/2026 (issues #968, #970 de Bridge_Agent, #513 de
Scrabble), sans la moindre erreur. `lister_issues()` lit désormais TOUJOURS
la liste COMPLÈTE des issues ouvertes (sans `--label`, avec une limite
explicite), et filtre sur `CFG.label` côté watcher — le watcher se fie à
cette liste complète pour décider quoi traiter.

En complément, un simple CONTRÔLE espacé (~5 min, jamais à chaque cycle de
10s) reproduit l'ANCIENNE requête filtrée et la compare à la liste
complète : un avertissement clair (journal + UNE notification, jamais une
par cycle) est émis si le défaut se reproduit, et une ligne d'information
quand les deux listes redeviennent identiques. Toute erreur de CE contrôle
est ignorée en silence — il ne modifie jamais ce que le watcher traite.

Couvre :
- une issue présente dans la liste complète mais absente de la liste
  filtrée simulée est bien traitée (lister_issues() s'en sert) —
  scenario_issue_oubliee_par_le_filtre_est_traitee_quand_meme ;
- le filtrage par label fonctionne pour for-linux ET for-windows —
  scenario_filtrage_par_label_for_linux / scenario_filtrage_par_label_for_windows ;
- la limite explicite est bien présente dans les DEUX commandes `gh` (liste
  complète et contrôle) — scenario_limite_explicite_presente ;
- listes identiques : rien n'est écrit (ni log, ni notification) —
  scenario_listes_identiques_rien_ecrit ;
- liste filtrée incomplète : UN SEUL avertissement + UNE notification, rien
  de répété aux contrôles suivants tant que le défaut persiste, puis UNE
  ligne d'info au retour à la normale —
  scenario_defaut_un_seul_avertissement_puis_retour_normal ;
- requête de contrôle en échec ou illisible : rien, aucune exception —
  scenario_controle_en_echec_silencieux ;
- l'échec de la liste COMPLÈTE elle-même reste traité exactement comme
  avant (#952, None distinct de liste vide), et le contrôle n'est même pas
  tenté dans ce cas — scenario_echec_liste_complete_inchange_952.

Aucun appel réseau réel : `subprocess.run` est monkeypatché à la main (même
technique que tests/test_filtre_auteur_563.py).

Exécution :  python3 tests/test_filtre_label_github_971.py
Sortie      :  code 0 si tous les scénarios passent, 1 sinon.
"""

import json
import logging
import sys
import time
from pathlib import Path
from unittest import mock

RACINE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(RACINE))

import watcher  # noqa: E402


def _issue_gh(numero, auteur="AlainDelree", labels=("for-linux",)):
    return {
        "number": numero,
        "title": f"issue #{numero}",
        "body": "",
        "labels": [{"name": l} for l in labels],
        "createdAt": "2026-12-02T10:00:00Z",
        "author": {"login": auteur},
    }


class _CaptureLog(logging.Handler):
    def __init__(self):
        super().__init__()
        self.records = []

    def emit(self, record):
        self.records.append(record)


def _reset_etat_controle():
    """Remet l'état module-level à zéro entre deux scénarios indépendants."""
    watcher._dernier_controle_filtre_label = 0.0
    watcher._defaut_filtre_label_actif = False


def _resultat(returncode=0, stdout="[]", stderr=""):
    import subprocess
    return subprocess.CompletedProcess(["gh"], returncode, stdout=stdout, stderr=stderr)


def _executer_lister_issues(issues_completes, issues_filtrees_numeros, label="for-linux",
                             echec_liste_complete=False):
    """Appelle watcher.lister_issues() avec un `gh` simulé : la commande SANS
    `--label` renvoie `issues_completes`, celle AVEC `--label` (requête de
    contrôle) renvoie les numéros de `issues_filtrees_numeros`. Capture les
    logs et les appels à watcher.notifier. Renvoie (issues, warnings/infos,
    appels_gh, appels_notifier)."""
    appels_gh = []

    def faux_run(cmd, **kwargs):
        appels_gh.append(cmd)
        if "--label" in cmd:
            if echec_liste_complete:
                raise AssertionError("le contrôle ne doit pas être tenté si la liste complète échoue")
            return _resultat(stdout=json.dumps(
                [{"number": n} for n in issues_filtrees_numeros]
            ))
        if echec_liste_complete:
            return _resultat(returncode=1, stderr="erreur simulee")
        return _resultat(stdout=json.dumps(issues_completes))

    watcher.CFG = watcher.Config(
        nom="test_971",
        depot="exemple/depot-test",
        rep_travail=Path("/tmp/rep_test_971"),
        topic_ntfy="",
        label=label,
    )
    _reset_etat_controle()

    capture = _CaptureLog()
    capture.setLevel(logging.DEBUG)
    watcher.log.addHandler(capture)
    ancien_niveau = watcher.log.level
    watcher.log.setLevel(logging.DEBUG)
    appels_notifier = []
    try:
        with mock.patch.object(watcher.subprocess, "run", side_effect=faux_run), \
             mock.patch.object(watcher.identite, "compte_github", return_value="AlainDelree"), \
             mock.patch.object(watcher, "notifier", side_effect=lambda *a, **k: appels_notifier.append((a, k))):
            issues = watcher.lister_issues()
    finally:
        watcher.log.removeHandler(capture)
        watcher.log.setLevel(ancien_niveau)

    return issues, capture.records, appels_gh, appels_notifier


def scenario_issue_oubliee_par_le_filtre_est_traitee_quand_meme():
    """#970 : présente dans la liste complète, absente de la liste filtrée
    simulée — lister_issues() la retourne quand même."""
    completes = [_issue_gh(970)]
    issues, records, appels_gh, appels_notifier = _executer_lister_issues(
        completes, issues_filtrees_numeros=[]  # la requête filtrée "oublie" #970
    )
    assert [i["number"] for i in issues] == [970], (
        f"L'issue #970 doit être traitée malgré son absence de la liste filtrée : {issues}"
    )
    warnings = [r for r in records if r.levelno == logging.WARNING]
    assert len(warnings) == 1 and "970" in warnings[0].getMessage(), (
        f"Un avertissement unique mentionnant #970 était attendu : {warnings}"
    )
    assert len(appels_notifier) == 1, (
        f"Une notification unique était attendue : {appels_notifier}"
    )


def scenario_filtrage_par_label_for_linux():
    completes = [_issue_gh(1, labels=("for-linux",)), _issue_gh(2, labels=("for-windows",))]
    issues, _, _, _ = _executer_lister_issues(completes, issues_filtrees_numeros=[1, 2], label="for-linux")
    assert [i["number"] for i in issues] == [1], f"Seule l'issue for-linux devait être retenue : {issues}"


def scenario_filtrage_par_label_for_windows():
    completes = [_issue_gh(1, labels=("for-linux",)), _issue_gh(2, labels=("for-windows",))]
    issues, _, _, _ = _executer_lister_issues(completes, issues_filtrees_numeros=[1, 2], label="for-windows")
    assert [i["number"] for i in issues] == [2], f"Seule l'issue for-windows devait être retenue : {issues}"


def scenario_limite_explicite_presente():
    completes = [_issue_gh(1)]
    issues, _, appels_gh, _ = _executer_lister_issues(completes, issues_filtrees_numeros=[1])
    assert len(appels_gh) == 2, f"Deux commandes gh attendues (liste complète + contrôle) : {appels_gh}"
    for cmd in appels_gh:
        assert "--limit" in cmd, f"Limite explicite manquante dans la commande : {cmd}"
        idx = cmd.index("--limit")
        assert cmd[idx + 1] == str(watcher.LIMITE_ISSUES_LISTE), (
            f"La limite doit valoir LIMITE_ISSUES_LISTE : {cmd}"
        )
    sans_label = [cmd for cmd in appels_gh if "--label" not in cmd]
    avec_label = [cmd for cmd in appels_gh if "--label" in cmd]
    assert len(sans_label) == 1 and len(avec_label) == 1, (
        f"Une commande sans --label (liste complète) et une avec (contrôle) attendues : {appels_gh}"
    )


def scenario_listes_identiques_rien_ecrit():
    """Les deux listes concordent : aucun log, aucune notification."""
    completes = [_issue_gh(1)]
    issues, records, _, appels_notifier = _executer_lister_issues(completes, issues_filtrees_numeros=[1])
    pertinents = [r for r in records if r.levelno >= logging.INFO and "971" in r.getMessage()]
    assert not pertinents, f"Rien ne devait être journalisé pour des listes identiques : {pertinents}"
    assert not appels_notifier, "Aucune notification attendue pour des listes identiques."


def scenario_defaut_un_seul_avertissement_puis_retour_normal():
    """Appelle directement _comparer_listes_label (sans l'espacement dans le
    temps, testé séparément) : défaut détecté deux contrôles de suite → UN
    SEUL avertissement + UNE notification (pas de répétition), puis retour à
    la normale → UNE ligne d'info."""
    watcher.CFG = watcher.Config(
        nom="test_971b", depot="exemple/depot-test",
        rep_travail=Path("/tmp/rep_test_971b"), topic_ntfy="", label="for-linux",
    )
    _reset_etat_controle()
    issue_970 = _issue_gh(970)

    capture = _CaptureLog()
    capture.setLevel(logging.DEBUG)
    watcher.log.addHandler(capture)
    ancien_niveau = watcher.log.level
    watcher.log.setLevel(logging.DEBUG)
    appels_notifier = []
    try:
        with mock.patch.object(watcher, "notifier", side_effect=lambda *a, **k: appels_notifier.append((a, k))):
            # Contrôle 1 : défaut (requête filtrée renvoie un ensemble vide).
            with mock.patch.object(watcher, "_lister_issues_filtre_label_brut", return_value=set()):
                watcher._comparer_listes_label([issue_970])
            # Contrôle 2, toujours en défaut : AUCUN nouvel avertissement/notif.
            with mock.patch.object(watcher, "_lister_issues_filtre_label_brut", return_value=set()):
                watcher._comparer_listes_label([issue_970])
            # Contrôle 3 : retour à la normale (la requête filtrée renvoie #970).
            with mock.patch.object(watcher, "_lister_issues_filtre_label_brut", return_value={970}):
                watcher._comparer_listes_label([issue_970])
    finally:
        watcher.log.removeHandler(capture)
        watcher.log.setLevel(ancien_niveau)

    warnings = [r for r in capture.records if r.levelno == logging.WARNING]
    infos = [r for r in capture.records if r.levelno == logging.INFO and "971" in r.getMessage()]
    assert len(warnings) == 1, f"Un seul avertissement attendu sur trois contrôles : {warnings}"
    assert len(appels_notifier) == 1, f"Une seule notification attendue : {appels_notifier}"
    assert len(infos) == 1, f"Une seule ligne de retour à la normale attendue : {infos}"


def scenario_controle_en_echec_silencieux():
    """La requête de contrôle échoue (None) : aucune exception, aucun log,
    aucune notification."""
    watcher.CFG = watcher.Config(
        nom="test_971c", depot="exemple/depot-test",
        rep_travail=Path("/tmp/rep_test_971c"), topic_ntfy="", label="for-linux",
    )
    _reset_etat_controle()
    capture = _CaptureLog()
    capture.setLevel(logging.DEBUG)
    watcher.log.addHandler(capture)
    appels_notifier = []
    try:
        with mock.patch.object(watcher, "notifier", side_effect=lambda *a, **k: appels_notifier.append((a, k))), \
             mock.patch.object(watcher, "_lister_issues_filtre_label_brut", return_value=None):
            watcher._comparer_listes_label([_issue_gh(970)])  # ne doit pas lever
    finally:
        watcher.log.removeHandler(capture)
    assert not capture.records, f"Rien ne devait être journalisé si le contrôle échoue : {capture.records}"
    assert not appels_notifier, "Aucune notification attendue si le contrôle échoue."

    # Même garantie via verifier_filtre_label_github() (enveloppe de timing) :
    # une exception LEVÉE par le contrôle lui-même ne doit jamais remonter.
    _reset_etat_controle()
    with mock.patch.object(watcher, "_comparer_listes_label", side_effect=RuntimeError("boom")):
        watcher.verifier_filtre_label_github([_issue_gh(970)])  # ne doit pas lever


def scenario_echec_liste_complete_inchange_952():
    """Si l'appel `gh issue list` SANS --label échoue déjà (code non nul),
    lister_issues() retourne None exactement comme avant l'issue #971
    (#952), ET le contrôle de comparaison n'est même pas tenté (une seule
    commande gh observée)."""
    issues, records, appels_gh, appels_notifier = _executer_lister_issues(
        [], issues_filtrees_numeros=[], echec_liste_complete=True
    )
    assert issues is None, "La liste complète en échec doit renvoyer None (#952)."
    erreurs = [r for r in records if r.levelno == logging.ERROR]
    assert len(erreurs) == 1, f"Un seul log.error attendu (comportement #952 inchangé) : {erreurs}"
    assert len(appels_gh) == 1, f"Le contrôle ne doit pas être tenté si la liste complète échoue : {appels_gh}"
    assert not appels_notifier


def main():
    tests = [
        ("#970 oubliée par le filtre GitHub → traitée quand même, 1 avertissement + 1 notif",
         scenario_issue_oubliee_par_le_filtre_est_traitee_quand_meme),
        ("filtrage par label for-linux", scenario_filtrage_par_label_for_linux),
        ("filtrage par label for-windows", scenario_filtrage_par_label_for_windows),
        ("limite explicite dans les deux commandes gh", scenario_limite_explicite_presente),
        ("listes identiques → rien n'est écrit", scenario_listes_identiques_rien_ecrit),
        ("défaut persistant → 1 avertissement, pas de répétition, puis retour normal",
         scenario_defaut_un_seul_avertissement_puis_retour_normal),
        ("contrôle en échec/illisible → silencieux, aucune exception",
         scenario_controle_en_echec_silencieux),
        ("échec de la liste complète → comportement #952 inchangé",
         scenario_echec_liste_complete_inchange_952),
    ]
    echecs = 0
    for nom, fn in tests:
        try:
            fn()
            print(f"  ✓ {nom}")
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
