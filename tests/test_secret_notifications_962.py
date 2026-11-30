#!/usr/bin/env python3
"""Tests du secret partagé des routes `/notifier-*` (issue #962, suite au
premier audit de Bridge_Agent — #113 de Diagnostique_Programme, règles
SEC-015/SEC-029) :

- `app/secret_notifications.py` : création exclusive en droits 600, valeur
  aléatoire, resserrement des droits si le fichier existait déjà avec
  d'autres permissions, relecture à chaque appel (jamais mise en cache),
  None si absent/illisible/vide ;
- `scripts/traitement_fin.py::_notifier` et
  `scripts/watcher_issues_inbox.py::_poster_best_effort` : envoient le
  secret dans l'en-tête dédié quand le fichier est lisible ; sautent
  l'appel et journalisent UNE ligne (sans jamais lever) quand il est
  absent/illisible — jamais de requête réseau dans ce cas.

Aucun accès réseau réel : `urllib.request.urlopen` est intercepté dans
tous les scénarios qui en ont besoin.

Exécution :  python3 -m pytest tests/test_secret_notifications_962.py
"""

import os
import stat
import sys
from pathlib import Path

RACINE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(RACINE))
sys.path.insert(0, str(RACINE / "scripts"))

import app.secret_notifications as sn  # noqa: E402
import traitement_fin  # noqa: E402
import watcher_issues_inbox as w  # noqa: E402


# ─── app/secret_notifications.py ───────────────────────────────────────────

def test_creation_droits_600_et_valeur_aleatoire(tmp_path):
    chemin = tmp_path / "secret_notifications.bin"
    sn.assurer_secret_notifications(chemin)
    assert chemin.exists()
    mode = stat.S_IMODE(chemin.stat().st_mode)
    assert mode == 0o600, oct(mode)
    contenu = chemin.read_bytes()
    assert len(contenu) == sn.TAILLE_SECRET_OCTETS
    assert contenu != b"\x00" * sn.TAILLE_SECRET_OCTETS


def test_idempotent_ne_regenere_pas_un_fichier_existant(tmp_path):
    chemin = tmp_path / "secret_notifications.bin"
    sn.assurer_secret_notifications(chemin)
    contenu_avant = chemin.read_bytes()
    sn.assurer_secret_notifications(chemin)
    assert chemin.read_bytes() == contenu_avant


def test_resserre_les_droits_dun_fichier_existant_trop_permissif(tmp_path):
    chemin = tmp_path / "secret_notifications.bin"
    chemin.write_bytes(b"x" * 32)
    os.chmod(chemin, 0o644)
    sn.assurer_secret_notifications(chemin)
    mode = stat.S_IMODE(chemin.stat().st_mode)
    assert mode == 0o600, oct(mode)
    assert chemin.read_bytes() == b"x" * 32, "le contenu existant n'est pas régénéré"


def test_lecture_absent_illisible_ou_vide_renvoie_none(tmp_path):
    chemin = tmp_path / "secret_notifications.bin"
    assert sn.lire_secret_notifications(chemin) is None  # absent
    chemin.write_bytes(b"")
    assert sn.lire_secret_notifications(chemin) is None  # vide


def test_lecture_jamais_mise_en_cache(tmp_path):
    chemin = tmp_path / "secret_notifications.bin"
    chemin.write_bytes(b"premier")
    assert sn.lire_secret_notifications(chemin) == b"premier"
    chemin.write_bytes(b"second")
    assert sn.lire_secret_notifications(chemin) == b"second"


# ─── scripts/traitement_fin.py::_notifier ──────────────────────────────────

def test_traitement_fin_envoie_le_secret_dans_len_tete(monkeypatch, tmp_path):
    chemin = tmp_path / "secret_notifications.bin"
    chemin.write_bytes(b"s" * 32)
    monkeypatch.setattr(traitement_fin, "FICHIER_SECRET_NOTIFICATIONS", chemin)
    monkeypatch.setenv("BRIDGE_AGENT_NOTIFS_RESEAU_FORCEES", "1")

    class _FauxReponse:
        def close(self):
            pass

    appels = []

    def _faux_urlopen(requete, timeout=None):
        appels.append(requete)
        return _FauxReponse()

    monkeypatch.setattr(traitement_fin.urllib.request, "urlopen", _faux_urlopen)

    traitement_fin.notifier_fin_issue("bridge_agent", 1)

    assert len(appels) == 1
    en_tetes = {k.lower(): v for k, v in appels[0].headers.items()}
    assert en_tetes.get(traitement_fin.HEADER_SECRET_NOTIFICATIONS.lower()) == (b"s" * 32).hex()


def test_traitement_fin_secret_absent_appel_saute_journalise_sans_erreur(monkeypatch, tmp_path, capsys):
    chemin = tmp_path / "secret_notifications.bin"  # jamais créé : absent
    monkeypatch.setattr(traitement_fin, "FICHIER_SECRET_NOTIFICATIONS", chemin)
    monkeypatch.setenv("BRIDGE_AGENT_NOTIFS_RESEAU_FORCEES", "1")

    appels = []
    monkeypatch.setattr(traitement_fin.urllib.request, "urlopen",
                         lambda *a, **k: appels.append((a, k)))

    traitement_fin.notifier_fin_issue("bridge_agent", 1)  # ne doit JAMAIS lever

    assert appels == [], "aucune requête réseau si le secret est absent"
    sortie = capsys.readouterr()
    assert "secret_notifications.bin" in sortie.err
    assert "notification sautée" in sortie.err


# ─── scripts/watcher_issues_inbox.py::_poster_best_effort ──────────────────

def test_watcher_inbox_envoie_le_secret_dans_len_tete(monkeypatch, tmp_path):
    chemin = tmp_path / "secret_notifications.bin"
    chemin.write_bytes(b"t" * 32)
    monkeypatch.setattr(w, "FICHIER_SECRET_NOTIFICATIONS", chemin)
    monkeypatch.setenv("BRIDGE_AGENT_NOTIFS_RESEAU_FORCEES", "1")

    class _FauxReponse:
        def close(self):
            pass

    appels = []

    def _faux_urlopen(requete, timeout=None):
        appels.append(requete)
        return _FauxReponse()

    monkeypatch.setattr(w.urllib.request, "urlopen", _faux_urlopen)

    w._notifier_fichier_recu("fichier.txt")

    assert len(appels) == 1
    en_tetes = {k.lower(): v for k, v in appels[0].headers.items()}
    assert en_tetes.get(w.HEADER_SECRET_NOTIFICATIONS.lower()) == (b"t" * 32).hex()


def test_watcher_inbox_secret_absent_appel_saute_journalise_sans_erreur(monkeypatch, tmp_path, caplog):
    chemin = tmp_path / "secret_notifications.bin"  # jamais créé : absent
    monkeypatch.setattr(w, "FICHIER_SECRET_NOTIFICATIONS", chemin)
    monkeypatch.setenv("BRIDGE_AGENT_NOTIFS_RESEAU_FORCEES", "1")

    appels = []
    monkeypatch.setattr(w.urllib.request, "urlopen",
                         lambda *a, **k: appels.append((a, k)))

    import logging
    with caplog.at_level(logging.WARNING, logger="watcher_issues_inbox"):
        w._notifier_fichier_recu("fichier.txt")  # ne doit JAMAIS lever

    assert appels == [], "aucune requête réseau si le secret est absent"
    assert any("secret_notifications.bin" in m for m in caplog.messages)
