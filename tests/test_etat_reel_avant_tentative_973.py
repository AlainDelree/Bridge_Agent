#!/usr/bin/env python3
"""Test de non-régression — issue #973.

Contexte (incident #969 du 02/12/2026, voir
docs/contexte/interruption_issue.md) : l'issue #969 avait été fermée
proprement depuis l'interface (needs-human posé, fermeture GitHub,
needs-human retiré) mais `lister_issues()` (recherche GitHub, pas une
lecture directe) était en retard ce jour-là — le watcher a continué à voir
#969 comme ouverte et sans needs-human, et l'a relancée à plusieurs
reprises. Cette issue ajoute une revérification de l'état réel par lecture
DIRECTE (`gh issue view`, jamais une liste) juste avant de lancer ou de
relancer une tentative de traitement (`watcher._raison_ignorer_avant_tentative`,
`watcher._etat_reel_issue`, appelés depuis `_traiter_issue_synchrone`).

Vérifie :
1. Issue ouverte sans needs-human → traitée normalement (comportement
   inchangé, scenario_ouverte_sans_needs_human_traitee_normalement).
2. Issue fermée (lecture directe) → claude jamais invoqué, aucun
   commentaire ni label posté sur GitHub, verrou libéré, une ligne de
   journal claire (scenario_fermee_non_traitee).
3. Issue marquée needs-human (lecture directe) → même traitement
   (scenario_needs_human_non_traitee).
4. Fermeture apparue ENTRE deux tentatives : la première tentative a lieu et
   échoue, la deuxième n'a pas lieu (scenario_fermeture_apparue_entre_deux_tentatives).
5. Lecture directe en échec (commande `gh` en erreur) → comportement
   inchangé, aucun blocage (scenario_lecture_directe_en_echec_comportement_inchange).
6. Relance volontaire d'une issue qui portait needs-human → toujours traitée
   une fois le label réellement retiré (scenario_relance_apres_needs_human_toujours_traitee).

Complété par quelques scénarios unitaires sur `_etat_reel_issue` /
`_raison_ignorer_avant_tentative` eux-mêmes, sans passer par le traitement
complet.

`claude` et `gh` sont remplacés par de faux exécutables (même technique que
tests/test_interruption_issue_949.py) : aucun appel réseau réel.

Exécution :  python3 tests/test_etat_reel_avant_tentative_973.py
Sortie      :  code 0 si tous les scénarios passent, 1 sinon.
"""

import contextlib
import json
import logging
import os
import stat
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from unittest import mock

RACINE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(RACINE))

import watcher  # noqa: E402
import app.interruption as interruption  # noqa: E402
from garde_fou_faux_executables import (  # noqa: E402
    verifier_dossier_sous_tmp,
    verifier_faux_executables_actifs,
)

# Faux `gh` — stateful par numéro (même schéma que FAUX_GH de
# tests/test_interruption_issue_949.py) :
# - `issue view --json state,labels` lit `$TEST_973_DIR/etat-<numero>.json`
#   (OPEN/[] par défaut si absent) — sauf si `etat_echec-<numero>` existe,
#   qui simule un `gh` en erreur (code 1) pour CETTE requête précise.
# - `issue view --json comments` reste le schéma de confirmation de
#   commentaire posté (issue #237), inchangé.
# - toute autre sous-commande (comment/edit/close) est journalisée dans
#   `appels_gh.log` puis réussit silencieusement (exit 0).
FAUX_GH = r"""#!/bin/bash
echo "$@" >> "$TEST_973_DIR/appels_gh.log"
if [ "$1" = "issue" ] && [ "$2" = "view" ]; then
    numero="$3"
    champs=""
    prev=""
    for arg in "$@"; do
        if [ "$prev" = "--json" ]; then
            champs="$arg"
        fi
        prev="$arg"
    done
    if [ "$champs" = "state,labels" ]; then
        if [ -f "$TEST_973_DIR/etat_echec-$numero" ]; then
            echo "erreur simulee gh (issue #973)" >&2
            exit 1
        fi
        if [ -f "$TEST_973_DIR/etat-$numero.json" ]; then
            cat "$TEST_973_DIR/etat-$numero.json"
        else
            echo '{"state":"OPEN","labels":[]}'
        fi
        exit 0
    fi
    if [ -f "$TEST_973_DIR/marqueur-$numero" ]; then
        echo '{"comments":[{"body":"<!-- bridge:resultat -->\nfake"}]}'
    else
        echo '{"comments":[]}'
    fi
    exit 0
fi
if [ "$1" = "issue" ] && [ "$2" = "comment" ]; then
    numero="$3"
    bodyfile=""
    prev=""
    for arg in "$@"; do
        if [ "$prev" = "--body-file" ]; then
            bodyfile="$arg"
        fi
        prev="$arg"
    done
    if [ -n "$bodyfile" ] && grep -q -- '<!-- bridge:resultat -->' "$bodyfile" 2>/dev/null; then
        touch "$TEST_973_DIR/marqueur-$numero"
    fi
    exit 0
fi
exit 0
"""
FAUX_NOTIFY_SEND = "#!/bin/bash\nexit 0\n"

# Faux `claude` — succès. Écrit un marqueur « demarre-<numero> » au
# lancement, dort une durée pilotée par « sleep-<numero> » (0.2s par
# défaut), puis un rapport de clôture normal.
FAUX_CLAUDE_SUCCES = r"""#!/bin/bash
if [ "$#" -ge 2 ]; then
    prompt="${@: -1}"
    numero=$(echo "$prompt" | grep -oE 'Issue #[0-9]+' | head -1 | grep -oE '[0-9]+')
    touch "$TEST_973_DIR/demarre-$numero"
    duree="0.2"
    if [ -f "$TEST_973_DIR/sleep-$numero" ]; then
        duree=$(cat "$TEST_973_DIR/sleep-$numero")
    fi
    sleep "$duree"
    touch "$TEST_973_DIR/fin-naturelle-$numero"
    echo "<!-- bridge:verdict:succes -->"
    echo "✅ Tâche terminée — test #973 numéro $numero"
fi
exit 0
"""

# Faux `claude` — échec systématique (verdict d'échec, code de retour 0).
# Compte ses invocations dans « compteur-<numero> » et écrit un marqueur
# « demarre-<numero>-<n> » distinct à chaque tentative, pour que le test
# puisse vérifier EXACTEMENT combien de tentatives ont eu lieu.
FAUX_CLAUDE_ECHEC = r"""#!/bin/bash
if [ "$#" -ge 2 ]; then
    prompt="${@: -1}"
    numero=$(echo "$prompt" | grep -oE 'Issue #[0-9]+' | head -1 | grep -oE '[0-9]+')
    compteur_file="$TEST_973_DIR/compteur-$numero"
    n=0
    if [ -f "$compteur_file" ]; then n=$(cat "$compteur_file"); fi
    n=$((n+1))
    echo "$n" > "$compteur_file"
    touch "$TEST_973_DIR/demarre-$numero-$n"
    duree="0.2"
    if [ -f "$TEST_973_DIR/sleep-$numero" ]; then
        duree=$(cat "$TEST_973_DIR/sleep-$numero")
    fi
    sleep "$duree"
    echo "<!-- bridge:verdict:echec -->"
    echo "❌ Échec simulé tentative $n (test #973)"
fi
exit 0
"""


def _preparer_bin(tmp_path: Path, claude_script: str) -> Path:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    for nom, contenu in (("claude", claude_script), ("gh", FAUX_GH), ("notify-send", FAUX_NOTIFY_SEND)):
        chemin = bin_dir / nom
        chemin.write_text(contenu, encoding="utf-8")
        chemin.chmod(chemin.stat().st_mode | stat.S_IEXEC | stat.S_IXGRP | stat.S_IXOTH)
    return bin_dir


def _init_depot_git(rep: Path) -> None:
    subprocess.run(["git", "init", "-q", "-b", "master", str(rep)], check=True)
    (rep / "fichier.txt").write_text("original\n", encoding="utf-8")
    subprocess.run(["git", "add", "-A"], cwd=rep, check=True, capture_output=True)
    subprocess.run(["git", "-c", "user.email=t@t", "-c", "user.name=t",
                     "commit", "-q", "-m", "initial"], cwd=rep, check=True, capture_output=True)


def _issue_minimale(numero: int, titre: str) -> dict:
    return {
        "number": numero,
        "title": titre,
        "body": "| PRIORITE | normale |\n| TIMEOUT | 30s |\n",
        "labels": [{"name": "mode_write"}],
    }


def _ecrire_etat(test_dir: Path, numero: int, state: str, labels: list[str]) -> None:
    (test_dir / f"etat-{numero}.json").write_text(
        json.dumps({"state": state, "labels": [{"name": l} for l in labels]}),
        encoding="utf-8",
    )


@contextlib.contextmanager
def _pause_entre_tentatives_reduite(valeur: float):
    ancien = watcher.PAUSE_ENTRE_TENTATIVES
    watcher.PAUSE_ENTRE_TENTATIVES = valeur
    try:
        yield
    finally:
        watcher.PAUSE_ENTRE_TENTATIVES = ancien


@contextlib.contextmanager
def _contexte_isole(tmp_path: Path, **kwargs_config):
    """Même isolation que tests/test_interruption_issue_949.py."""
    ancien_cfg                     = watcher.CFG
    ancien_dossier_verrous         = watcher.DOSSIER_VERROUS
    ancien_dossier_demandes        = watcher.DOSSIER_DEMANDES_INTERRUPTION
    ancien_dossier_logs            = watcher.DOSSIER_LOGS
    ancien_fichier_historique      = watcher.FICHIER_HISTORIQUE
    ancien_fichier_etat_timeout    = watcher.FICHIER_ETAT_TIMEOUT
    ancien_fichier_etat_ambiance   = watcher.FICHIER_ETAT_AMBIANCE
    ancien_dossier_worktrees_dedie = watcher.DOSSIER_WORKTREES_DEDIE
    ancien_threads                 = list(watcher._threads_ecriture)
    ancien_issues_en_cours         = set(watcher.issues_en_cours)
    ancien_bloquees                = set(watcher._issues_write_bloquees_needs_human)

    watcher.DOSSIER_VERROUS = tmp_path / "verrous"
    watcher.DOSSIER_DEMANDES_INTERRUPTION = tmp_path / "demandes_interruption"
    watcher.DOSSIER_LOGS = tmp_path / "logs"
    watcher.FICHIER_HISTORIQUE = watcher.DOSSIER_LOGS / "historique_durees.json"
    watcher.FICHIER_ETAT_TIMEOUT = watcher.DOSSIER_LOGS / "etat_timeout.json"
    watcher.FICHIER_ETAT_AMBIANCE = watcher.DOSSIER_LOGS / "etat_ambiance.json"
    watcher.DOSSIER_WORKTREES_DEDIE = tmp_path / "worktrees_dedies"
    verifier_dossier_sous_tmp(watcher.DOSSIER_WORKTREES_DEDIE, "DOSSIER_WORKTREES_DEDIE")
    watcher._threads_ecriture.clear()
    watcher.issues_en_cours.clear()
    watcher._issues_write_bloquees_needs_human.clear()
    watcher.CFG = watcher.Config(**kwargs_config)
    try:
        yield
    finally:
        watcher.CFG = ancien_cfg
        watcher.DOSSIER_VERROUS = ancien_dossier_verrous
        watcher.DOSSIER_DEMANDES_INTERRUPTION = ancien_dossier_demandes
        watcher.DOSSIER_LOGS = ancien_dossier_logs
        watcher.FICHIER_HISTORIQUE = ancien_fichier_historique
        watcher.FICHIER_ETAT_TIMEOUT = ancien_fichier_etat_timeout
        watcher.FICHIER_ETAT_AMBIANCE = ancien_fichier_etat_ambiance
        watcher.DOSSIER_WORKTREES_DEDIE = ancien_dossier_worktrees_dedie
        watcher._threads_ecriture.clear()
        watcher._threads_ecriture.extend(ancien_threads)
        watcher.issues_en_cours.clear()
        watcher.issues_en_cours.update(ancien_issues_en_cours)
        watcher._issues_write_bloquees_needs_human.clear()
        watcher._issues_write_bloquees_needs_human.update(ancien_bloquees)


@contextlib.contextmanager
def _capturer_compte_rendu():
    """Même esprit que tests/test_interruption_issue_949.py : observe les
    appels SANS remplacer leur effet réel (la vérification du commentaire
    de résultat, issue #237, a besoin du vrai appel `gh`)."""
    commentaires, labels_poses = [], []
    ancien_commenter = watcher.commenter_issue
    ancien_ajouter_label = watcher.ajouter_label
    ancien_notifier = watcher.notifier
    ancien_notifier_fin_sse = watcher.notifier_fin_sse

    def _commenter(num, msg):
        commentaires.append((num, msg))
        return ancien_commenter(num, msg)

    def _ajouter_label(num, lab):
        labels_poses.append((num, lab))
        return ancien_ajouter_label(num, lab)

    watcher.commenter_issue = _commenter
    watcher.ajouter_label = _ajouter_label
    watcher.notifier = lambda *a, **k: None
    watcher.notifier_fin_sse = lambda *a, **k: None
    try:
        yield commentaires, labels_poses
    finally:
        watcher.commenter_issue = ancien_commenter
        watcher.ajouter_label = ancien_ajouter_label
        watcher.notifier = ancien_notifier
        watcher.notifier_fin_sse = ancien_notifier_fin_sse


@contextlib.contextmanager
def _capturer_journal():
    """Capture les messages émis via `watcher.log`, quel que soit le niveau
    déjà configuré (élevé temporairement à INFO, restauré ensuite) — sert à
    vérifier le texte exact de la ligne « #N ignorée : ... »."""
    lignes = []

    class _Handler(logging.Handler):
        def emit(self, record):
            lignes.append(record.getMessage())

    handler = _Handler()
    ancien_niveau = watcher.log.level
    watcher.log.setLevel(logging.INFO)
    watcher.log.addHandler(handler)
    try:
        yield lignes
    finally:
        watcher.log.removeHandler(handler)
        watcher.log.setLevel(ancien_niveau)


@contextlib.contextmanager
def _path_et_test_dir(bin_dir: Path, test_dir: Path):
    ancien_path = os.environ.get("PATH", "")
    os.environ["PATH"] = f"{bin_dir}{os.pathsep}{ancien_path}"
    os.environ["TEST_973_DIR"] = str(test_dir)
    try:
        verifier_faux_executables_actifs(bin_dir, ["claude", "gh", "notify-send"])
    except Exception:
        os.environ["PATH"] = ancien_path
        raise
    try:
        yield
    finally:
        if ancien_path:
            os.environ["PATH"] = ancien_path
        else:
            os.environ.pop("PATH", None)
        os.environ.pop("TEST_973_DIR", None)


# ─── Scénario 1 : issue ouverte sans needs-human → traitée normalement ────

def scenario_ouverte_sans_needs_human_traitee_normalement():
    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        rep_travail = tmp_path / "projet"
        rep_travail.mkdir()
        _init_depot_git(rep_travail)
        test_dir = tmp_path / "etat"
        test_dir.mkdir()
        bin_dir = _preparer_bin(tmp_path, FAUX_CLAUDE_SUCCES)
        numero = 97301

        with _contexte_isole(
            tmp_path, nom="test973a", depot="AlainDelree/depot-test973a",
            rep_travail=rep_travail, topic_ntfy="test973a",
            max_essais=3, timeout_claude=30, max_write_parallele=1,
        ), _path_et_test_dir(bin_dir, test_dir), \
             _capturer_compte_rendu() as (commentaires, _labels_poses), \
             _capturer_journal() as lignes_journal:

            issue = _issue_minimale(numero, "Test #973 — issue ouverte, sans needs-human")
            watcher.traiter_issue(issue, dry_run=False)

        assert (test_dir / f"demarre-{numero}").exists(), "claude aurait dû être lancé"
        assert (test_dir / f"fin-naturelle-{numero}").exists(), "l'issue aurait dû aboutir normalement"
        assert any(f"#{numero}" in m for _n, m in commentaires), "un commentaire de résultat était attendu"
        assert not any(f"#{numero} ignorée" in l for l in lignes_journal), lignes_journal
    return {}


# ─── Scénario 2 : issue fermée (lecture directe) → non traitée ───────────

def scenario_fermee_non_traitee():
    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        rep_travail = tmp_path / "projet"
        rep_travail.mkdir()
        _init_depot_git(rep_travail)
        test_dir = tmp_path / "etat"
        test_dir.mkdir()
        bin_dir = _preparer_bin(tmp_path, FAUX_CLAUDE_SUCCES)
        numero = 97302
        _ecrire_etat(test_dir, numero, "CLOSED", [])

        with _contexte_isole(
            tmp_path, nom="test973b", depot="AlainDelree/depot-test973b",
            rep_travail=rep_travail, topic_ntfy="test973b",
            max_essais=3, timeout_claude=30, max_write_parallele=1,
        ), _path_et_test_dir(bin_dir, test_dir), \
             _capturer_compte_rendu() as (commentaires, labels_poses), \
             _capturer_journal() as lignes_journal:

            issue = _issue_minimale(numero, "Test #973 — issue fermée, lecture directe")
            watcher.traiter_issue(issue, dry_run=False)

            assert numero not in watcher.issues_en_cours, (
                "la place aurait dû être libérée comme un traitement terminé"
            )

        assert not (test_dir / f"demarre-{numero}").exists(), "claude n'aurait JAMAIS dû être lancé"
        assert not any(n == numero for n, _m in commentaires), (
            "aucun commentaire n'aurait dû être posté sur GitHub"
        )
        assert not any(n == numero for n, _l in labels_poses), (
            "aucun label n'aurait dû être posé sur GitHub"
        )
        lignes_num = [l for l in lignes_journal if f"#{numero}" in l]
        assert any(f"#{numero} ignorée : issue fermée (lecture directe)." in l for l in lignes_num), lignes_num

        verrou = watcher._chemin_verrou(rep_travail)
        assert not verrou.exists(), "le verrou aurait dû être libéré"
    return {}


# ─── Scénario 3 : issue needs-human (lecture directe) → non traitée ──────

def scenario_needs_human_non_traitee():
    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        rep_travail = tmp_path / "projet"
        rep_travail.mkdir()
        _init_depot_git(rep_travail)
        test_dir = tmp_path / "etat"
        test_dir.mkdir()
        bin_dir = _preparer_bin(tmp_path, FAUX_CLAUDE_SUCCES)
        numero = 97303
        _ecrire_etat(test_dir, numero, "OPEN", ["needs-human"])

        with _contexte_isole(
            tmp_path, nom="test973c", depot="AlainDelree/depot-test973c",
            rep_travail=rep_travail, topic_ntfy="test973c",
            max_essais=3, timeout_claude=30, max_write_parallele=1,
        ), _path_et_test_dir(bin_dir, test_dir), \
             _capturer_compte_rendu() as (commentaires, labels_poses), \
             _capturer_journal() as lignes_journal:

            issue = _issue_minimale(numero, "Test #973 — issue needs-human, lecture directe")
            watcher.traiter_issue(issue, dry_run=False)

        assert not (test_dir / f"demarre-{numero}").exists(), "claude n'aurait JAMAIS dû être lancé"
        assert not any(n == numero for n, _m in commentaires), (
            "aucun commentaire n'aurait dû être posté sur GitHub"
        )
        assert not any(n == numero for n, _l in labels_poses), (
            "aucun label n'aurait dû être posé sur GitHub"
        )
        lignes_num = [l for l in lignes_journal if f"#{numero}" in l]
        assert any(f"#{numero} ignorée : issue marquée needs-human (lecture directe)." in l for l in lignes_num), lignes_num

        verrou = watcher._chemin_verrou(rep_travail)
        assert not verrou.exists(), "le verrou aurait dû être libéré"
    return {}


# ─── Scénario 4 : fermeture apparue ENTRE deux tentatives ─────────────────

def scenario_fermeture_apparue_entre_deux_tentatives():
    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        rep_travail = tmp_path / "projet"
        rep_travail.mkdir()
        _init_depot_git(rep_travail)
        test_dir = tmp_path / "etat"
        test_dir.mkdir()
        bin_dir = _preparer_bin(tmp_path, FAUX_CLAUDE_ECHEC)
        numero = 97304
        _ecrire_etat(test_dir, numero, "OPEN", [])  # ouverte au lancement

        with _contexte_isole(
            tmp_path, nom="test973d", depot="AlainDelree/depot-test973d",
            rep_travail=rep_travail, topic_ntfy="test973d",
            max_essais=3, timeout_claude=30, max_write_parallele=1,
        ), _pause_entre_tentatives_reduite(0.3), \
             _path_et_test_dir(bin_dir, test_dir), \
             _capturer_compte_rendu() as (commentaires, labels_poses), \
             _capturer_journal() as lignes_journal:

            issue = _issue_minimale(numero, "Test #973 — fermeture entre deux tentatives")

            thread = threading.Thread(target=watcher.traiter_issue, args=(issue, False))
            thread.start()

            fin_attente = time.monotonic() + 10
            while not (test_dir / f"demarre-{numero}-1").exists() and time.monotonic() < fin_attente:
                time.sleep(0.05)
            assert (test_dir / f"demarre-{numero}-1").exists(), "la première tentative n'a jamais démarré"

            # La fermeture survient PENDANT que la première tentative tourne
            # encore (bien avant la pause entre tentatives + le contrôle qui
            # suit) — la deuxième tentative ne doit jamais démarrer.
            _ecrire_etat(test_dir, numero, "CLOSED", [])

            thread.join(timeout=10)
            assert not thread.is_alive(), "le traitement n'a jamais rendu la main"

        assert (test_dir / f"demarre-{numero}-1").exists()
        assert not (test_dir / f"demarre-{numero}-2").exists(), (
            "la deuxième tentative n'aurait jamais dû avoir lieu"
        )
        compteur = int((test_dir / f"compteur-{numero}").read_text().strip())
        assert compteur == 1, f"une seule tentative attendue, obtenu : {compteur}"

        lignes_num = [l for l in lignes_journal if f"#{numero}" in l]
        assert any(f"#{numero} ignorée : issue fermée (lecture directe)." in l for l in lignes_num), lignes_num

        # Seul l'ACK de début de traitement (posté AVANT la première
        # tentative, comportement inchangé) est attendu — ni le skip
        # lui-même, ni un éventuel commentaire d'échec, n'ajoutent rien de
        # plus pour cette issue.
        commentaires_num = [m for n, m in commentaires if n == numero]
        assert len(commentaires_num) == 1 and "ACK" in commentaires_num[0], commentaires_num
        assert not any(n == numero for n, _l in labels_poses), labels_poses

        verrou = watcher._chemin_verrou(rep_travail)
        assert not verrou.exists(), "le verrou aurait dû être libéré"
    return {}


# ─── Scénario 5 : lecture directe en échec → comportement inchangé ───────

def scenario_lecture_directe_en_echec_comportement_inchange():
    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        rep_travail = tmp_path / "projet"
        rep_travail.mkdir()
        _init_depot_git(rep_travail)
        test_dir = tmp_path / "etat"
        test_dir.mkdir()
        bin_dir = _preparer_bin(tmp_path, FAUX_CLAUDE_SUCCES)
        numero = 97305
        (test_dir / f"etat_echec-{numero}").write_text("x", encoding="utf-8")

        with _contexte_isole(
            tmp_path, nom="test973e", depot="AlainDelree/depot-test973e",
            rep_travail=rep_travail, topic_ntfy="test973e",
            max_essais=3, timeout_claude=30, max_write_parallele=1,
        ), _path_et_test_dir(bin_dir, test_dir), \
             _capturer_compte_rendu() as (commentaires, _labels_poses), \
             _capturer_journal() as lignes_journal:

            issue = _issue_minimale(numero, "Test #973 — lecture directe en échec")
            watcher.traiter_issue(issue, dry_run=False)

        assert (test_dir / f"demarre-{numero}").exists(), "claude aurait dû être lancé malgré l'échec de lecture"
        assert (test_dir / f"fin-naturelle-{numero}").exists(), "l'issue aurait dû aboutir normalement"
        assert any(f"#{numero}" in m for _n, m in commentaires), "un commentaire de résultat était attendu"
        assert not any(f"#{numero} ignorée" in l for l in lignes_journal), (
            "un échec de lecture directe n'aurait jamais dû bloquer le traitement"
        )
    return {}


# ─── Scénario 6 : relance volontaire après needs-human → toujours traitée ─

def scenario_relance_apres_needs_human_toujours_traitee():
    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        rep_travail = tmp_path / "projet"
        rep_travail.mkdir()
        _init_depot_git(rep_travail)
        test_dir = tmp_path / "etat"
        test_dir.mkdir()
        bin_dir = _preparer_bin(tmp_path, FAUX_CLAUDE_SUCCES)
        numero = 97306
        depot = "AlainDelree/depot-test973f"

        with _contexte_isole(
            tmp_path, nom="test973f", depot=depot,
            rep_travail=rep_travail, topic_ntfy="test973f",
            max_essais=3, timeout_claude=30, max_write_parallele=1,
        ), _path_et_test_dir(bin_dir, test_dir), \
             _capturer_compte_rendu() as (commentaires, _labels_poses), \
             _capturer_journal() as lignes_journal:

            # L'issue PORTAIT needs-human sur GitHub (lecture directe le
            # confirme encore à cet instant).
            _ecrire_etat(test_dir, numero, "OPEN", ["needs-human"])

            cfg = watcher.CFG
            with mock.patch.object(interruption, "projet_par_depot", lambda d: cfg), \
                 mock.patch.object(interruption, "_retirer_label_gh",
                                    lambda d, n, l: ("succes", "ok")), \
                 mock.patch.object(interruption, "_commenter_gh",
                                    lambda d, n, m: ("succes", "ok")), \
                 mock.patch.object(interruption.github_status, "signaler_resultat_gh",
                                    lambda *a, **k: None):
                statut, etapes = interruption.relancer_issue(depot, numero)
            assert statut == "ok", etapes

            # Relance effectuée : needs-human a RÉELLEMENT été retiré sur
            # GitHub (simulé par _retirer_label_gh ci-dessus) — la prochaine
            # lecture directe doit donc le refléter.
            _ecrire_etat(test_dir, numero, "OPEN", [])

            issue = _issue_minimale(numero, "Test #973 — relance après needs-human")
            watcher.traiter_issue(issue, dry_run=False)

        assert (test_dir / f"demarre-{numero}").exists(), (
            "l'issue relancée aurait dû être traitée — needs-human a bien été retiré"
        )
        assert (test_dir / f"fin-naturelle-{numero}").exists()
        assert not any(f"#{numero} ignorée" in l for l in lignes_journal), lignes_journal
    return {}


# ─── Scénarios unitaires : _etat_reel_issue / _raison_ignorer_avant_tentative ──

def scenario_unitaire_etat_reel_issue_formes_variees():
    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        test_dir = tmp_path / "etat"
        test_dir.mkdir()
        bin_dir = _preparer_bin(tmp_path, FAUX_CLAUDE_SUCCES)

        with _contexte_isole(
            tmp_path, nom="test973g", depot="AlainDelree/depot-test973g",
            rep_travail=tmp_path, topic_ntfy="test973g",
        ), _path_et_test_dir(bin_dir, test_dir):

            _ecrire_etat(test_dir, 1, "OPEN", [])
            assert watcher._etat_reel_issue(1) == (False, [])
            assert watcher._raison_ignorer_avant_tentative(1) is None

            _ecrire_etat(test_dir, 2, "CLOSED", [])
            assert watcher._etat_reel_issue(2) == (True, [])
            assert watcher._raison_ignorer_avant_tentative(2) == "issue fermée"

            _ecrire_etat(test_dir, 3, "OPEN", ["needs-human", "mode_write"])
            fermee, labels = watcher._etat_reel_issue(3)
            assert fermee is False and "needs-human" in labels
            assert watcher._raison_ignorer_avant_tentative(3) == "issue marquée needs-human"

            # Fermée ET needs-human : la fermeture prévaut (raison la plus
            # définitive, cohérent avec le texte produit).
            _ecrire_etat(test_dir, 4, "CLOSED", ["needs-human"])
            assert watcher._raison_ignorer_avant_tentative(4) == "issue fermée"
    return {}


def scenario_unitaire_etat_reel_issue_gh_absent_retourne_none():
    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        with _contexte_isole(
            tmp_path, nom="test973h", depot="AlainDelree/depot-test973h",
            rep_travail=tmp_path, topic_ntfy="test973h",
        ):
            ancien_path = os.environ.get("PATH", "")
            # PATH sans AUCUN `gh` : FileNotFoundError, capturée par
            # `_etat_reel_issue`, qui doit retourner None sans jamais lever.
            os.environ["PATH"] = str(tmp_path)
            try:
                assert watcher._etat_reel_issue(12345) is None
                assert watcher._raison_ignorer_avant_tentative(12345) is None
            finally:
                os.environ["PATH"] = ancien_path
    return {}


def main():
    if os.name == "nt":
        print("  (ignoré : ce test s'appuie sur bash/git POSIX, non applicable sous Windows)")
        return 0

    tests = [
        ("issue ouverte sans needs-human → traitée normalement",
         scenario_ouverte_sans_needs_human_traitee_normalement),
        ("issue fermée (lecture directe) → non traitée, journal, verrou libéré",
         scenario_fermee_non_traitee),
        ("issue needs-human (lecture directe) → non traitée, journal, verrou libéré",
         scenario_needs_human_non_traitee),
        ("fermeture apparue ENTRE deux tentatives → la deuxième n'a pas lieu",
         scenario_fermeture_apparue_entre_deux_tentatives),
        ("lecture directe en échec → comportement inchangé, aucun blocage",
         scenario_lecture_directe_en_echec_comportement_inchange),
        ("relance volontaire après needs-human → toujours traitée",
         scenario_relance_apres_needs_human_toujours_traitee),
        ("_etat_reel_issue / _raison_ignorer_avant_tentative : formes variées",
         scenario_unitaire_etat_reel_issue_formes_variees),
        ("_etat_reel_issue : gh absent du PATH → None, jamais d'exception",
         scenario_unitaire_etat_reel_issue_gh_absent_retourne_none),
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
