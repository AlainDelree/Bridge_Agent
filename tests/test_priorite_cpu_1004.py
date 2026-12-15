#!/usr/bin/env python3
"""Test de non-régression — issue #1004 : priorité processeur basse à la
demande (champ d'en-tête `PRIORITE_CPU`), pour ne pas ralentir une partie
d'échecs (Stockfish, gourmand en CPU) tournant sur le même poste pendant
qu'une issue (et surtout les tests qu'elle lance) est traitée.

Comportement par défaut (champ absent, vide, `normale` ou toute autre
valeur) strictement inchangé — priorité basse uniquement sur demande
explicite, Linux (CCL) seulement.

Couvre :
1. `watcher._priorite_cpu_basse_demandee` : absent, vide, `basse`, valeur
   inconnue, casse/espaces tolérés, et surtout AUCUNE confusion avec le
   champ `PRIORITE` déjà existant (noms partageant un préfixe).
2. `watcher.extraire_priorite` / `app.issues._parser_priorite` : la
   présence de `PRIORITE_CPU` ne doit JAMAIS être interprétée à tort comme
   une valeur du champ `PRIORITE` (comparaison EXACTE du nom de champ,
   corrige un risque de confusion par sous-chaîne introduit par ce nouveau
   champ).
3. `watcher.Config.nice_priorite_basse` / clé `.conf` `NICE_PRIORITE_BASSE`
   — défaut 15, surchargeable.
4. `watcher._cmd_avec_priorite_basse` : préfixe par `nice -n <niveau>`
   (chemin résolu) quand `nice` est disponible ; repli SANS modification et
   avertissement journalisé sinon.
5. `watcher.lancer_claude` : la commande réellement lancée (chemin
   automatique ET mode tmux) n'est préfixée par `nice` QUE lorsque le champ
   `PRIORITE_CPU` vaut `basse` — jamais sinon. Robustesse : `nice` absent du
   PATH, ou échec du premier lancement avec `nice` → repli sur un
   lancement normal, jamais un échec de la tâche.
6. Exclusion de la calibration automatique du TIMEOUT (§19 du DOC), même
   principe que le mode interactif (issue #900) : `_finaliser_succes` et
   `_tracer_tentative_expiree` n'appellent ni `enregistrer_duree` ni
   `maj_calibration_timeout` pour une issue à priorité CPU basse.
7. `scripts/watcher_issues_inbox.py` : le champ `PRIORITE_CPU` n'est pas
   dans `CHAMPS_ENTETE` (comme `PRIORITE`/`COMPLEXITE`) — il traverse donc
   `extraire_champs`/`valider` sans être ni retiré du corps, ni rejeté.

Exécution :  python3 -m pytest tests/test_priorite_cpu_1004.py
        ou : python3 tests/test_priorite_cpu_1004.py
"""

import os
import shutil
import sys
from pathlib import Path

RACINE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(RACINE))
sys.path.insert(0, str(RACINE / "scripts"))

import pytest  # noqa: E402

import watcher  # noqa: E402
import watcher_issues_inbox as wii  # noqa: E402
from app import issues as app_issues  # noqa: E402


# ─── 1. _priorite_cpu_basse_demandee ───────────────────────────────────────

def test_priorite_cpu_absente():
    assert watcher._priorite_cpu_basse_demandee("corps sans en-tête particulier.") is False


def test_priorite_cpu_vide():
    assert watcher._priorite_cpu_basse_demandee("| PRIORITE_CPU |  |\n") is False


def test_priorite_cpu_normale_explicite():
    assert watcher._priorite_cpu_basse_demandee("| PRIORITE_CPU | normale |\n") is False


def test_priorite_cpu_valeur_inconnue():
    assert watcher._priorite_cpu_basse_demandee("| PRIORITE_CPU | tres_basse |\n") is False


def test_priorite_cpu_basse():
    assert watcher._priorite_cpu_basse_demandee("| PRIORITE_CPU | basse |\n") is True


def test_priorite_cpu_casse_et_espaces_tolerees():
    assert watcher._priorite_cpu_basse_demandee("|  priorite_cpu  |  BASSE  |\n") is True


def test_priorite_cpu_ne_confond_jamais_avec_priorite_seule():
    """Un champ PRIORITE (haute/critique) présent seul ne doit jamais être
    interprété comme une demande de priorité CPU basse."""
    assert watcher._priorite_cpu_basse_demandee("| PRIORITE | haute |\n") is False
    assert watcher._priorite_cpu_basse_demandee("| PRIORITE | critique |\n") is False
    assert watcher._priorite_cpu_basse_demandee("| PRIORITE | basse |\n") is False


def test_priorite_cpu_coexiste_avec_priorite_sans_interference():
    body = "| PROJET | bridge_agent |\n| PRIORITE | haute |\n| PRIORITE_CPU | basse |\n"
    assert watcher._priorite_cpu_basse_demandee(body) is True
    assert watcher.extraire_priorite(body) == "haute"


# ─── 2. extraire_priorite / _parser_priorite — pas de confusion par
#        sous-chaîne avec PRIORITE_CPU ───────────────────────────────────────

def test_extraire_priorite_non_affecte_par_priorite_cpu_seul():
    """Avant correction, "PRIORITE" in ligne.upper() matchait aussi la ligne
    PRIORITE_CPU (sous-chaîne) — régression directe de l'issue #1004."""
    body = "| PRIORITE_CPU | basse |\n"
    assert watcher.extraire_priorite(body) == "normale"


def test_extraire_priorite_priorite_cpu_avant_priorite_dans_le_corps():
    """Même quand PRIORITE_CPU précède PRIORITE dans le corps, la bonne
    ligne (PRIORITE) doit être retenue — pas la première contenant la
    sous-chaîne « PRIORITE »."""
    body = "| PRIORITE_CPU | basse |\n| PRIORITE | critique |\n"
    assert watcher.extraire_priorite(body) == "critique"


def test_extraire_priorite_comportement_inchange_sans_priorite_cpu():
    assert watcher.extraire_priorite("| PRIORITE | haute |\n") == "haute"
    assert watcher.extraire_priorite("corps sans champ.") == "normale"


def test_parser_priorite_app_issues_non_affecte_par_priorite_cpu():
    body = "| PRIORITE_CPU | basse |\n"
    assert app_issues._parser_priorite(body) == "normale"


def test_parser_priorite_app_issues_priorite_cpu_avant_priorite():
    body = "| PRIORITE_CPU | basse |\n| PRIORITE | haute |\n"
    assert app_issues._parser_priorite(body) == "haute"


# ─── 3. Config — clé .conf NICE_PRIORITE_BASSE ─────────────────────────────

def test_config_nice_priorite_basse_defaut():
    cfg = watcher.Config(nom="t", depot="x/y", rep_travail=Path("/tmp"))
    assert cfg.nice_priorite_basse == watcher.NICE_PRIORITE_BASSE_DEFAUT == 15


def test_charger_config_nice_priorite_basse_defaut(tmp_path):
    chemin = tmp_path / "proj.conf"
    chemin.write_text("NOM = p\nDEPOT = x/y\nREP_TRAVAIL = /tmp\n", encoding="utf-8")
    cfg = watcher.charger_config(chemin)
    assert cfg.nice_priorite_basse == 15


def test_charger_config_nice_priorite_basse_surcharge(tmp_path):
    chemin = tmp_path / "proj.conf"
    chemin.write_text(
        "NOM = p\nDEPOT = x/y\nREP_TRAVAIL = /tmp\nNICE_PRIORITE_BASSE = 12\n",
        encoding="utf-8")
    cfg = watcher.charger_config(chemin)
    assert cfg.nice_priorite_basse == 12


# ─── 4. _cmd_avec_priorite_basse ───────────────────────────────────────────

@pytest.fixture
def cfg_t1004(tmp_path):
    ancien_cfg = watcher.CFG
    watcher.CFG = watcher.Config(nom="t1004", depot="AlainDelree/x", rep_travail=tmp_path)
    yield watcher.CFG
    watcher.CFG = ancien_cfg


def test_cmd_avec_priorite_basse_nice_present(cfg_t1004):
    cmd = ["claude", "--print", "x"]
    out = watcher._cmd_avec_priorite_basse(cmd, 1)
    chemin_nice = shutil.which("nice")
    if chemin_nice is None:
        pytest.skip("'nice' introuvable sur cette machine — rien à vérifier ici.")
    assert out == [chemin_nice, "-n", "15"] + cmd


def test_cmd_avec_priorite_basse_nice_absent(cfg_t1004, monkeypatch, caplog):
    monkeypatch.setattr(watcher.shutil, "which", lambda nom: None)
    cmd = ["claude", "--print", "x"]
    with caplog.at_level("WARNING", logger=watcher.log.name):
        out = watcher._cmd_avec_priorite_basse(cmd, 7)
    assert out == cmd
    assert any("introuvable" in r.message for r in caplog.records)


def test_cmd_avec_priorite_basse_respecte_niveau_configure(cfg_t1004, monkeypatch):
    watcher.CFG.nice_priorite_basse = 11
    monkeypatch.setattr(watcher.shutil, "which", lambda nom: "/usr/bin/nice")
    out = watcher._cmd_avec_priorite_basse(["claude"], 1)
    assert out == ["/usr/bin/nice", "-n", "11", "claude"]


# ─── 5. lancer_claude — chemin automatique et mode tmux ────────────────────

def test_lancer_claude_automatique_sans_champ_cmd_inchange(cfg_t1004, monkeypatch, tmp_path):
    captures = {}

    def faux_popen(cmd, **kwargs):
        captures["cmd"] = cmd
        raise FileNotFoundError("claude introuvable (test)")

    monkeypatch.setattr(watcher.subprocess, "Popen", faux_popen)
    watcher.lancer_claude(
        1, "Titre", "corps sans champ.", dry_run=False, mode=watcher.MODE_LECTURE,
        timeout=60, cwd=tmp_path, mode_tmux=False)

    assert "nice" not in captures["cmd"][0]


def test_lancer_claude_automatique_priorite_basse_prefixe_cmd(cfg_t1004, monkeypatch, tmp_path):
    appels = []

    def faux_popen(cmd, **kwargs):
        appels.append(cmd)
        raise FileNotFoundError("claude introuvable (test)")

    monkeypatch.setattr(watcher.subprocess, "Popen", faux_popen)
    monkeypatch.setattr(watcher.shutil, "which", lambda nom: "/usr/bin/nice" if nom == "nice" else None)
    watcher.lancer_claude(
        2, "Titre", "| PRIORITE_CPU | basse |\n", dry_run=False, mode=watcher.MODE_LECTURE,
        timeout=60, cwd=tmp_path, mode_tmux=False)

    # Deux tentatives : la PREMIÈRE (celle qui nous intéresse ici) avec
    # `nice`, puis un repli sans lui (même FileNotFoundError simulée) —
    # couvert séparément par test_lancer_claude_echec_nice_lui_meme_
    # repli_sans_nice ci-dessous, avec un succès à la clé pour bien
    # distinguer « nice a échoué » de « claude introuvable ».
    assert appels[0][:3] == ["/usr/bin/nice", "-n", "15"]


def test_lancer_claude_automatique_valeur_inconnue_cmd_inchange(cfg_t1004, monkeypatch, tmp_path):
    captures = {}

    def faux_popen(cmd, **kwargs):
        captures["cmd"] = cmd
        raise FileNotFoundError("claude introuvable (test)")

    monkeypatch.setattr(watcher.subprocess, "Popen", faux_popen)
    watcher.lancer_claude(
        3, "Titre", "| PRIORITE_CPU | HAUTE |\n", dry_run=False, mode=watcher.MODE_LECTURE,
        timeout=60, cwd=tmp_path, mode_tmux=False)

    assert "nice" not in captures["cmd"][0]


def test_lancer_claude_tmux_priorite_basse_prefixe_cmd_tmux(cfg_t1004, monkeypatch, tmp_path):
    """Mode interactif (tmux) : même mécanisme, même champ — couvert par le
    même point de construction de `cmd` (issue #1004, point 3 du rapport)."""
    captures = {}

    def faux_lancer_session_tmux(nom_session, cmd, cwd, env_extra):
        captures["cmd"] = cmd
        return True, "meme_groupe"

    monkeypatch.setattr(watcher, "_lancer_session_tmux", faux_lancer_session_tmux)
    monkeypatch.setattr(watcher.shutil, "which", lambda nom: "/usr/bin/nice" if nom == "nice" else "/usr/bin/tmux")
    watcher.lancer_claude(
        4, "Titre", "| PRIORITE_CPU | basse |\n", dry_run=False, mode=watcher.MODE_LECTURE,
        timeout=60, cwd=tmp_path, mode_tmux=True)

    assert captures["cmd"][:3] == ["/usr/bin/nice", "-n", "15"]


def test_lancer_claude_tmux_sans_champ_cmd_inchange(cfg_t1004, monkeypatch, tmp_path):
    captures = {}

    def faux_lancer_session_tmux(nom_session, cmd, cwd, env_extra):
        captures["cmd"] = cmd
        return True, "meme_groupe"

    monkeypatch.setattr(watcher, "_lancer_session_tmux", faux_lancer_session_tmux)
    watcher.lancer_claude(
        5, "Titre", "corps sans champ.", dry_run=False, mode=watcher.MODE_LECTURE,
        timeout=60, cwd=tmp_path, mode_tmux=True)

    assert "nice" not in captures["cmd"][0]


# ─── 5b. Robustesse — échec de 'nice' lui-même, jamais un blocage ──────────

def test_lancer_claude_nice_absent_repli_lancement_normal(cfg_t1004, monkeypatch, tmp_path, caplog):
    """`nice` introuvable dans le PATH : la tâche est lancée malgré tout, à
    priorité normale, avec un simple avertissement — jamais un échec."""
    captures = {}

    def faux_popen(cmd, **kwargs):
        captures["cmd"] = cmd
        raise FileNotFoundError("claude introuvable (test)")

    monkeypatch.setattr(watcher.subprocess, "Popen", faux_popen)
    monkeypatch.setattr(watcher.shutil, "which", lambda nom: None)
    with caplog.at_level("WARNING", logger=watcher.log.name):
        ok, _sortie = watcher.lancer_claude(
            6, "Titre", "| PRIORITE_CPU | basse |\n", dry_run=False, mode=watcher.MODE_LECTURE,
            timeout=60, cwd=tmp_path, mode_tmux=False)

    assert "nice" not in captures["cmd"][0]
    assert any("introuvable" in r.message for r in caplog.records)
    # Le FileNotFoundError simulé ici vient du faux claude, pas de nice —
    # lancer_claude le reporte normalement comme un échec applicatif (pas
    # une levée d'exception), cohérent avec le comportement existant.
    assert ok is False


def test_lancer_claude_echec_nice_lui_meme_repli_sans_nice(cfg_t1004, monkeypatch, tmp_path, caplog):
    """`nice` est bien dans le PATH mais échoue réellement à l'exécution
    (ex. permission refusée) : nouvelle tentative SANS nice, jamais un
    abandon de la tâche pour cette seule raison."""
    appels = []

    def faux_popen(cmd, **kwargs):
        appels.append(list(cmd))
        if cmd and cmd[0] == "/usr/bin/nice":
            raise OSError("echec simule de nice")

        class FauxProc:
            pid = 4242
            returncode = 0
            stdout = __import__("io").StringIO("<!-- bridge:verdict:succes -->\nOK\n")
            stderr = __import__("io").StringIO("")

            def wait(self, timeout=None):
                return 0

        return FauxProc()

    monkeypatch.setattr(watcher.subprocess, "Popen", faux_popen)
    monkeypatch.setattr(watcher.shutil, "which", lambda nom: "/usr/bin/nice" if nom == "nice" else None)
    with caplog.at_level("WARNING", logger=watcher.log.name):
        ok, sortie = watcher.lancer_claude(
            7, "Titre", "| PRIORITE_CPU | basse |\n", dry_run=False, mode=watcher.MODE_LECTURE,
            timeout=60, cwd=tmp_path, mode_tmux=False)

    assert len(appels) == 2, "deux tentatives attendues : avec puis sans nice"
    assert appels[0][0] == "/usr/bin/nice"
    assert appels[1][0] != "/usr/bin/nice"
    assert ok is True
    assert "OK" in sortie
    assert any("échec" in r.message or "echec" in r.message for r in caplog.records)


# ─── 6. Exclusion de la calibration automatique du TIMEOUT ────────────────

@pytest.fixture
def _compteurs_calibration(monkeypatch):
    appels = {"duree": 0, "calib": 0}
    monkeypatch.setattr(watcher, "enregistrer_duree",
                         lambda *a, **k: appels.__setitem__("duree", appels["duree"] + 1))
    monkeypatch.setattr(watcher, "maj_calibration_timeout",
                         lambda *a, **k: (appels.__setitem__("calib", appels["calib"] + 1), 100.0)[1])
    return appels


def test_finaliser_succes_priorite_cpu_basse_exclut_calibration(monkeypatch, tmp_path, _compteurs_calibration):
    monkeypatch.setattr(watcher, "commenter_resultat_avec_retry", lambda numero, message: True)
    monkeypatch.setattr(watcher, "fermer_issue", lambda numero: True)
    monkeypatch.setattr(watcher, "editer_dernier_commentaire", lambda numero, message: True)
    monkeypatch.setattr(watcher, "notifier", lambda *a, **k: None)
    monkeypatch.setattr(watcher, "notifier_fin_sse", lambda numero: None)

    ancien_cfg = watcher.CFG
    watcher.CFG = watcher.Config(nom="t1004g", depot="AlainDelree/x", rep_travail=tmp_path)
    try:
        watcher._finaliser_succes(
            10040, "Titre", "| PRIORITE_CPU | basse |\n", labels=["mode_write"],
            mode=watcher.MODE_ECRITURE, timeout=300,
            avertissement_conflit="", avertissement_worktree_deja_pris="",
            avertissement_worktree_repris="",
            sortie="<!-- bridge:verdict:succes -->\n✅ OK\n",
            debut_traitement=0.0, nb_projets_actifs_debut=1, est_relance=False,
            dry_run=False, cwd_effectif=tmp_path, tete_avant_traitement=None,
            tentative=1, timeout_suggere_lancement=None, estimation_lancement={},
        )
    finally:
        watcher.CFG = ancien_cfg

    assert _compteurs_calibration == {"duree": 0, "calib": 0}, (
        "une issue à priorité CPU basse ne doit rien enregistrer dans "
        "l'historique des durées ni dans la calibration du TIMEOUT"
    )


def test_finaliser_succes_sans_priorite_cpu_alimente_calibration(monkeypatch, tmp_path, _compteurs_calibration):
    """Non-régression : sans le champ PRIORITE_CPU, comportement inchangé."""
    monkeypatch.setattr(watcher, "commenter_resultat_avec_retry", lambda numero, message: True)
    monkeypatch.setattr(watcher, "fermer_issue", lambda numero: True)
    monkeypatch.setattr(watcher, "editer_dernier_commentaire", lambda numero, message: True)
    monkeypatch.setattr(watcher, "notifier", lambda *a, **k: None)
    monkeypatch.setattr(watcher, "notifier_fin_sse", lambda numero: None)

    ancien_cfg = watcher.CFG
    watcher.CFG = watcher.Config(nom="t1004h", depot="AlainDelree/x", rep_travail=tmp_path)
    try:
        watcher._finaliser_succes(
            10041, "Titre", "corps sans champ.", labels=["mode_write"],
            mode=watcher.MODE_ECRITURE, timeout=300,
            avertissement_conflit="", avertissement_worktree_deja_pris="",
            avertissement_worktree_repris="",
            sortie="<!-- bridge:verdict:succes -->\n✅ OK\n",
            debut_traitement=0.0, nb_projets_actifs_debut=1, est_relance=False,
            dry_run=False, cwd_effectif=tmp_path, tete_avant_traitement=None,
            tentative=1, timeout_suggere_lancement=None, estimation_lancement={},
        )
    finally:
        watcher.CFG = ancien_cfg

    assert _compteurs_calibration == {"duree": 1, "calib": 1}


def test_tracer_tentative_expiree_priorite_cpu_basse_exclut_calibration(tmp_path, _compteurs_calibration):
    ancien_cfg = watcher.CFG
    watcher.CFG = watcher.Config(nom="t1004i", depot="AlainDelree/x", rep_travail=tmp_path)
    try:
        watcher._tracer_tentative_expiree(
            10042, "Titre", "| PRIORITE_CPU | basse |\n", ["mode_write"], watcher.MODE_ECRITURE,
            debut_traitement=0.0, nb_projets_actifs_debut=1,
            tentative=1, timeout=300, timeout_suggere_lancement=None, estimation_lancement={},
        )
    finally:
        watcher.CFG = ancien_cfg

    assert _compteurs_calibration == {"duree": 0, "calib": 0}


def test_tracer_tentative_expiree_sans_priorite_cpu_alimente_calibration(tmp_path, _compteurs_calibration):
    ancien_cfg = watcher.CFG
    watcher.CFG = watcher.Config(nom="t1004j", depot="AlainDelree/x", rep_travail=tmp_path)
    try:
        watcher._tracer_tentative_expiree(
            10043, "Titre", "corps sans champ.", ["mode_write"], watcher.MODE_ECRITURE,
            debut_traitement=0.0, nb_projets_actifs_debut=1,
            tentative=1, timeout=300, timeout_suggere_lancement=None, estimation_lancement={},
        )
    finally:
        watcher.CFG = ancien_cfg

    assert _compteurs_calibration == {"duree": 1, "calib": 1}


# ─── 7. scripts/watcher_issues_inbox.py — champ accepté sans rejet ────────

def test_priorite_cpu_absent_des_champs_entete_passe_tel_quel():
    """PRIORITE_CPU n'est PAS listé dans CHAMPS_ENTETE (comme PRIORITE et
    COMPLEXITE) : sa ligne n'est ni retirée du corps ni validée — elle
    traverse telle quelle vers le body GitHub final, exactement comme
    PRIORITE/COMPLEXITE aujourd'hui."""
    assert "PRIORITE_CPU" not in wii.CHAMPS_ENTETE


def test_extraire_champs_conserve_la_ligne_priorite_cpu():
    contenu = (
        "| PROJET | bridge_agent |\n"
        "| PRIORITE_CPU | basse |\n"
        "\n#Titre: Tâche\n\nCorps de la tâche.\n"
    )
    champs = wii.extraire_champs(contenu)
    assert "PRIORITE_CPU" in champs["corps"]
    assert "basse" in champs["corps"]


def test_valider_n_est_pas_bloque_par_priorite_cpu(tmp_path, monkeypatch):
    """Un champ PRIORITE_CPU dans le corps n'est jamais, par lui-même, une
    cause de rejet par valider() — aucun contrôle ne porte sur ce champ."""
    configs_dir = tmp_path / "configs"
    configs_dir.mkdir()
    (configs_dir / "projtest1004.conf").write_text(
        "NOM = projtest1004\nDEPOT = x/y\nREP_TRAVAIL = /tmp\n", encoding="utf-8")
    monkeypatch.setattr(wii, "DOSSIER_SCRIPT", tmp_path)

    champs = {
        "projet": "projtest1004", "redacteur": "", "titre": "Tâche",
        "modele": "", "timeout_brut": None, "repo_cible_brut": "",
    }
    ok, erreur, cfg_projet = wii.valider(champs)
    assert ok is True, erreur
    assert cfg_projet is not None


def main() -> int:
    return pytest.main([str(Path(__file__)), "-q"])


if __name__ == "__main__":
    sys.exit(main())
