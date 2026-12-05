#!/usr/bin/env python3
"""Tests des droits 600 sur configs/*.conf et identite_locale.conf (issue
#967, suite au premier audit de Bridge_Agent — #113 de Diagnostique_Programme).

Travaillent UNIQUEMENT sur des dossiers temporaires (`tmp_path`/`monkeypatch`) :
jamais sur les vrais `configs/*.conf` ni le vrai `identite_locale.conf` du
dépôt (interdits à l'écriture pour CCL — garde-fou technique §318).

Couvre :
1. Création — permissions_conf.ecrire_conf_600 / nouveau_projet.ecrire_conf :
   le fichier existe en 600 dès le retour de l'appel.
2. Réécriture — app.projets.sauvegarder_conf et
   app.projet_ccw._ecrire_rep_travail_ccw : un .conf réécrit reste en 600,
   même parti de droits plus larges.
3. Resserrement au démarrage — watcher.resserrer_permissions_configs :
   fichiers plus ouverts resserrés à 600, fichiers déjà en 600 laissés
   intacts, identite_locale.conf couvert comme configs/*.conf.
4. Garde du watcher (#318/#724) insensible à un simple changement de droits :
   watcher._restaurer_configs_modifies ne compare que le CONTENU — un chmod
   seul (contenu inchangé) n'est jamais pris pour une modification.

Ignorés sous Windows (`os.name == "nt"`) : os.chmod n'y a aucun effet réel
sur les droits POSIX (NTFS), ces tests n'ont rien à vérifier (code partagé
avec CCW — voir permissions_conf.py et watcher.resserrer_permissions_configs).

Exécution :  python3 -m pytest tests/test_droits_conf_600_967.py
"""

import os
import stat
import sys
import tempfile
import time
from pathlib import Path

import pytest

RACINE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(RACINE))

pytestmark = pytest.mark.skipif(
    os.name == "nt",
    reason="droits POSIX 600 sans équivalent réel sous Windows/NTFS (issue #967)",
)

import permissions_conf  # noqa: E402
import watcher  # noqa: E402
import nouveau_projet as np_cli  # noqa: E402
import etat_configs_legitimes as ecl  # noqa: E402
from app import projets as route_projets  # noqa: E402
from app import projet_ccw as route_ccw  # noqa: E402


def _mode(chemin: Path) -> int:
    return stat.S_IMODE(chemin.stat().st_mode)


@pytest.fixture
def trace_isolee(monkeypatch):
    """Redirige etat_configs_legitimes.CHEMIN_ETAT/CHEMIN_VERROU vers un
    fichier jetable (même précaution que test_garde_fou_configs_actions_
    legitimes_724.py) : aucun scénario ne touche au vrai
    logs/configs_legitimes.json du dépôt."""
    tmp = tempfile.TemporaryDirectory()
    chemin_etat = Path(tmp.name) / "configs_legitimes.json"
    monkeypatch.setattr(ecl, "CHEMIN_ETAT", chemin_etat)
    monkeypatch.setattr(ecl, "CHEMIN_VERROU", chemin_etat.with_suffix(".lock"))
    yield
    tmp.cleanup()


# ─── 1. Création ────────────────────────────────────────────────────────────

def test_ecrire_conf_600_cree_directement_en_600(tmp_path):
    chemin = tmp_path / "nouveau.conf"
    permissions_conf.ecrire_conf_600(chemin, "NOM = nouveau\n")
    assert chemin.exists()
    assert _mode(chemin) == 0o600, oct(_mode(chemin))
    assert chemin.read_text(encoding="utf-8") == "NOM = nouveau\n"


def test_nouveau_projet_ecrire_conf_cree_en_600(tmp_path, monkeypatch, trace_isolee):
    monkeypatch.setattr(np_cli, "DOSSIER_CONFIGS", tmp_path)
    chemin = np_cli.ecrire_conf("demoprojet", "owner/demoprojet",
                                 "/tmp/demoprojet", "/tmp/demoprojet")
    assert chemin == tmp_path / "demoprojet.conf"
    assert _mode(chemin) == 0o600, oct(_mode(chemin))


# ─── 2. Réécriture ──────────────────────────────────────────────────────────

def test_sauvegarder_conf_garde_600_apres_reecriture(tmp_path, monkeypatch, trace_isolee):
    """TOPIC_NTFY n'est plus une clé éditable (issue #990, retrait de ntfy
    étape D) : LABEL sert ici de clé éditable de référence. La ligne
    TOPIC_NTFY résiduelle doit rester intacte après la réécriture."""
    monkeypatch.setattr(route_projets, "DOSSIER_SCRIPT", tmp_path)
    configs = tmp_path / "configs"
    configs.mkdir()
    chemin = configs / "projetx.conf"
    chemin.write_text("NOM = projetx\nTOPIC_NTFY = ancien\n", encoding="utf-8")
    os.chmod(chemin, 0o600)

    ok, _ = route_projets.sauvegarder_conf("projetx", {"LABEL": "nouveau"})
    assert ok
    assert _mode(chemin) == 0o600, oct(_mode(chemin))
    contenu = chemin.read_text(encoding="utf-8")
    assert "LABEL = nouveau" in contenu
    assert "TOPIC_NTFY = ancien" in contenu


def test_sauvegarder_conf_resserre_un_fichier_plus_ouvert(tmp_path, monkeypatch, trace_isolee):
    """Même si le .conf réécrit avait des droits plus larges AVANT cette
    réécriture (ex. créé avant l'issue #967, jamais resserré depuis), la
    réécriture elle-même doit déjà le ramener à 600 — sans attendre le
    prochain démarrage de new_issue.py."""
    monkeypatch.setattr(route_projets, "DOSSIER_SCRIPT", tmp_path)
    configs = tmp_path / "configs"
    configs.mkdir()
    chemin = configs / "projety.conf"
    chemin.write_text("NOM = projety\nTOPIC_NTFY = ancien\n", encoding="utf-8")
    os.chmod(chemin, 0o644)

    ok, _ = route_projets.sauvegarder_conf("projety", {"LABEL": "nouveau"})
    assert ok
    assert _mode(chemin) == 0o600, oct(_mode(chemin))


def test_ecrire_rep_travail_ccw_garde_600(tmp_path, monkeypatch, trace_isolee):
    monkeypatch.setattr(route_ccw, "DOSSIER_SCRIPT", tmp_path)
    configs = tmp_path / "configs"
    configs.mkdir()
    chemin = configs / "projetccw.conf"
    chemin.write_text("NOM = projetccw\n", encoding="utf-8")
    os.chmod(chemin, 0o640)

    ok = route_ccw._ecrire_rep_travail_ccw("projetccw", r"C:\Users\AlainW\projetccw")
    assert ok
    assert _mode(chemin) == 0o600, oct(_mode(chemin))
    assert "REP_TRAVAIL_CCW = C:\\Users\\AlainW\\projetccw" in chemin.read_text(encoding="utf-8")


# ─── 3. Resserrement au démarrage de new_issue.py ──────────────────────────

def test_resserrer_permissions_configs_resserre_les_plus_ouverts(tmp_path):
    configs = tmp_path / "configs"
    configs.mkdir()
    ouvert = configs / "ouvert.conf"
    ouvert.write_text("NOM = ouvert\n", encoding="utf-8")
    os.chmod(ouvert, 0o644)

    identite_locale = tmp_path / "identite_locale.conf"
    identite_locale.write_text("COMPTE_GITHUB = quelquun\n", encoding="utf-8")
    os.chmod(identite_locale, 0o664)

    resserres = watcher.resserrer_permissions_configs(
        dossier_configs=configs, fichier_identite_locale=identite_locale)

    assert set(resserres) == {"ouvert.conf", "identite_locale.conf"}
    assert _mode(ouvert) == 0o600, oct(_mode(ouvert))
    assert _mode(identite_locale) == 0o600, oct(_mode(identite_locale))


def test_resserrer_permissions_configs_laisse_intact_si_deja_600(tmp_path):
    configs = tmp_path / "configs"
    configs.mkdir()
    deja_bon = configs / "deja_bon.conf"
    deja_bon.write_text("NOM = deja_bon\n", encoding="utf-8")
    os.chmod(deja_bon, 0o600)
    mtime_avant = deja_bon.stat().st_mtime

    identite_locale = tmp_path / "identite_locale.conf"  # absent : ignoré sans erreur

    resserres = watcher.resserrer_permissions_configs(
        dossier_configs=configs, fichier_identite_locale=identite_locale)

    assert resserres == [], "un .conf déjà en 600 ne doit déclencher aucun chmod"
    assert _mode(deja_bon) == 0o600
    assert deja_bon.stat().st_mtime == mtime_avant


def test_resserrer_permissions_configs_silencieux_si_dossier_absent(tmp_path):
    configs = tmp_path / "configs_absent"
    identite_locale = tmp_path / "identite_locale.conf"  # absent aussi

    resserres = watcher.resserrer_permissions_configs(
        dossier_configs=configs, fichier_identite_locale=identite_locale)

    assert resserres == []


# ─── 4. Garde du watcher (#318/#724) insensible aux droits ─────────────────

def test_garde_ignore_un_simple_changement_de_droits(tmp_path, monkeypatch, trace_isolee, caplog):
    """Démonstration (issue #967, point 4) : la comparaison de
    `_restaurer_configs_modifies` porte UNIQUEMENT sur le contenu
    (`read_bytes`), jamais sur les permissions — un `chmod` du fichier
    survenu PENDANT le traitement (ex. le resserrement de l'étape 3 tombant
    pendant qu'une issue mode_write est en cours dans un AUTRE projet) n'est
    jamais pris pour une modification à restaurer."""
    monkeypatch.setattr(watcher, "DOSSIER_SCRIPT", tmp_path)
    configs = tmp_path / "configs"
    configs.mkdir()
    chemin = configs / "projetw.conf"
    contenu_original = "NOM = projetw\nTOPIC_NTFY = inchange\n"
    chemin.write_text(contenu_original, encoding="utf-8")
    os.chmod(chemin, 0o644)

    instant_debut = time.time()
    empreinte_avant = (watcher._empreinte_configs(), instant_debut)

    # Changement de droits SEUL, contenu inchangé — ex. le resserrement de
    # l'étape 3 (watcher.resserrer_permissions_configs) tombant en plein
    # traitement d'une issue dans un autre projet.
    os.chmod(chemin, 0o600)

    import logging
    with caplog.at_level(logging.WARNING, logger="watcher"):
        watcher._restaurer_configs_modifies(1, empreinte_avant)

    assert chemin.read_text(encoding="utf-8") == contenu_original, \
        "le contenu ne doit jamais être toucher par un chmod seul"
    assert _mode(chemin) == 0o600, \
        "le chmod volontaire ne doit pas être annulé par la garde"
    assert not any("projetw.conf" in m for m in caplog.messages), \
        "un simple changement de droits ne doit déclencher aucun avertissement du garde-fou #318"


def test_garde_restaure_600_apres_restauration_de_contenu(tmp_path, monkeypatch, trace_isolee):
    """Si l'ISSUE modifie réellement le contenu (cas distinct du précédent),
    la restauration du contenu d'avant (garde-fou #318) réaffirme aussi les
    droits 600 — même si le fichier modifié par l'issue se retrouvait avec
    des droits plus larges au passage (issue #967)."""
    monkeypatch.setattr(watcher, "DOSSIER_SCRIPT", tmp_path)
    configs = tmp_path / "configs"
    configs.mkdir()
    chemin = configs / "projetv.conf"
    contenu_original = "NOM = projetv\nTOPIC_NTFY = ancien\n"
    chemin.write_text(contenu_original, encoding="utf-8")
    os.chmod(chemin, 0o600)

    instant_debut = time.time()
    empreinte_avant = (watcher._empreinte_configs(), instant_debut)

    # L'ISSUE modifie le contenu ET laisse le fichier avec des droits plus
    # larges (aucune trace légitime associée).
    chemin.write_text("NOM = projetv\nTOPIC_NTFY = pirate\n", encoding="utf-8")
    os.chmod(chemin, 0o644)

    watcher._restaurer_configs_modifies(2, empreinte_avant)

    assert chemin.read_text(encoding="utf-8") == contenu_original
    assert _mode(chemin) == 0o600, oct(_mode(chemin))
