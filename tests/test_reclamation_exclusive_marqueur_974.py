#!/usr/bin/env python3
"""Test de non-régression — issue #974 : création EXCLUSIVE du marqueur de
propriétaire dans `scripts/watcher_issues_inbox.py`.

Contexte : l'issue #972 a fermé la course entre la réclamation d'un fichier
déposé et la reprise des fichiers orphelins, en écrivant le marqueur de
propriétaire (`.proprietaires/<fichier>.pid`) AVANT le renommage vers
`en_cours/`. Un cas résiduel, plus étroit, subsistait : le marqueur porte le
nom du fichier, donc il est le MÊME pour deux traitements qui visent le
même nom au même instant. Avant #974, `_ecrire_proprietaire` écrivait ce
sidecar sans condition : deux traitements A et B l'écrivaient tous les deux
(le second écrasait le premier) ; A gagnait le renommage vers `en_cours/` ;
le renommage de B échouait (le fichier avait déjà disparu) ; B supprimait
alors le marqueur — qui était celui de A — laissant le fichier de A dans
`en_cours/` SANS marqueur lisible : il ressemblait alors à un orphelin et
pouvait être repris à tort par `recuperer_fichiers_en_cours_orphelins`.

Reproduction déterministe, SANS aucune durée fixe (règle d'ARCHITECTURE.md
§22) : deux threads A et B, synchronisés par `threading.Event`, forcés dans
l'interleaving le plus défavorable — B écrit/tente son propre marqueur
exactement entre l'écriture du marqueur de A et le renommage de A, puis (si
jamais il allait jusque là) tenterait son propre renommage seulement après
que celui de A ait réussi. Les threads partagent le même PID (même
process) : l'invariant vérifié n'est donc PAS « le marqueur contient le bon
PID » (indistinguable ici) mais « le fichier gagnant garde un marqueur
LISIBLE, et n'est jamais repris comme orphelin » — observable sans avoir à
simuler deux PID différents.

Exécution :  python3 -m pytest tests/test_reclamation_exclusive_marqueur_974.py -v
"""

import sys
import threading
from pathlib import Path
from types import SimpleNamespace

RACINE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(RACINE))
sys.path.insert(0, str(RACINE / "scripts"))

import pytest  # noqa: E402

import watcher_issues_inbox as w  # noqa: E402

DELAI_SECURITE_S = 2.0  # jamais un blocage indéfini si l'hypothèse d'interleaving ne se vérifie pas


@pytest.fixture(autouse=True)
def _isoler_watcher_issues_inbox():
    """Même garde-fou que les autres tests de cette famille — module
    singleton partagé par toute la session pytest."""
    noms = ("DOSSIER_SCRIPT", "charger_config", "_ecrire_proprietaire")
    originaux = {nom: getattr(w, nom) for nom in noms}
    yield
    for nom, valeur in originaux.items():
        setattr(w, nom, valeur)


def _cfg_projet(nom, rep_travail):
    return SimpleNamespace(depot="AlainDelree/Bridge_Agent", nom=nom, timeout_claude=300,
                            timeout_chef=1200, max_essais=3, rep_travail=rep_travail,
                            perimetre_dynamique=False)


def _preparer_cfg(tmp_path: Path) -> "w.ConfigInbox":
    (tmp_path / "configs").mkdir(parents=True, exist_ok=True)
    w.DOSSIER_SCRIPT = tmp_path
    w.charger_config = lambda chemin: _cfg_projet(chemin.stem, tmp_path)
    cfg = w.ConfigInbox(rep_travail=tmp_path, inbox_dir=tmp_path / "issues_inbox",
                         rejected_dir=tmp_path / "issues_inbox" / "rejected")
    cfg.inbox_dir.mkdir(parents=True, exist_ok=True)
    cfg.rejected_dir.mkdir(parents=True, exist_ok=True)
    return cfg


def test_reclamant_perdant_ne_touche_jamais_au_marqueur_du_gagnant(tmp_path, monkeypatch):
    cfg = _preparer_cfg(tmp_path)
    fichier = cfg.inbox_dir / "meme_nom.txt"
    fichier.write_text("| PROJET | bridge_agent |\n\n#Titre: T.\nCorps.\n", encoding="utf-8")

    a_ecrit_marqueur = threading.Event()
    b_a_tente_marqueur = threading.Event()
    a_a_renomme = threading.Event()
    resultat = {}

    ecrire_original = w._ecrire_proprietaire
    rename_original = Path.rename

    def ecrire_instrumente(cfg_arg, nom_fichier):
        moi = threading.current_thread().name
        ok = ecrire_original(cfg_arg, nom_fichier)
        if moi == "A":
            # A vient de (tenter de) créer le marqueur — laisse B tenter le
            # sien exactement maintenant, avant que A ne poursuive vers le
            # renommage (fenêtre la plus défavorable de l'ancien défaut).
            a_ecrit_marqueur.set()
            b_a_tente_marqueur.wait(timeout=DELAI_SECURITE_S)
        elif moi == "B":
            b_a_tente_marqueur.set()
        return ok

    def rename_instrumente(self, cible):
        moi = threading.current_thread().name
        if self == fichier and moi == "B":
            # Ne tente son renommage qu'une fois celui de A terminé — sans
            # cette attente, l'ordre des deux renommages serait indéterminé.
            a_a_renomme.wait(timeout=DELAI_SECURITE_S)
        retour = rename_original(self, cible)
        if self == fichier and moi == "A":
            a_a_renomme.set()
        return retour

    monkeypatch.setattr(w, "_ecrire_proprietaire", ecrire_instrumente)
    monkeypatch.setattr(Path, "rename", rename_instrumente)

    def traitement_a():
        resultat["a"] = w._reclamer_fichier(cfg, fichier)

    def traitement_b():
        if not a_ecrit_marqueur.wait(timeout=DELAI_SECURITE_S):
            resultat["timeout_b"] = True
            return
        resultat["b"] = w._reclamer_fichier(cfg, fichier)

    ta = threading.Thread(target=traitement_a, name="A")
    tb = threading.Thread(target=traitement_b, name="B")
    ta.start()
    tb.start()
    ta.join(timeout=5)
    tb.join(timeout=5)

    assert not resultat.get("timeout_b"), "l'interleaving attendu ne s'est pas produit (bloqué)"

    # Exactement un gagnant — l'autre renonce proprement (None), sans avoir
    # jamais déplacé ni le fichier déposé ni le marqueur du gagnant.
    gagnants = [v for v in (resultat.get("a"), resultat.get("b")) if v is not None]
    assert len(gagnants) == 1, f"un seul gagnant attendu : {resultat}"
    assert gagnants[0] == cfg.en_cours_dir / "meme_nom.txt"

    # Le fichier gagnant garde TOUJOURS un marqueur lisible — cœur du défaut
    # résiduel #974 : avant la correction, le perdant supprimait ce
    # marqueur partagé après l'échec de son propre renommage.
    marqueur = w._chemin_proprietaire(cfg, "meme_nom.txt")
    assert marqueur.exists(), "le marqueur du gagnant ne doit jamais disparaître"
    assert marqueur.read_text(encoding="utf-8").strip(), "le marqueur doit rester lisible (non vide)"

    # Ne doit jamais être repris comme orphelin : le propriétaire (ce
    # process de test) est bien vivant, et le marqueur bien présent.
    nb_recuperes = w.recuperer_fichiers_en_cours_orphelins(cfg)
    assert nb_recuperes == 0, "le fichier réclamé ne doit jamais être repris comme orphelin"
    assert (cfg.en_cours_dir / "meme_nom.txt").exists(), "doit être resté dans en_cours/"
    assert not (cfg.inbox_dir / "meme_nom.txt").exists(), "ne doit jamais avoir été remis dans issues_inbox/"


def test_vrai_orphelin_toujours_recuperable_apres_creation_exclusive(tmp_path, monkeypatch):
    """Garde-fou : la création exclusive du marqueur (#974) ne doit pas
    empêcher la récupération d'un VRAI orphelin (propriétaire mort depuis un
    arrêt brutal) — comportement inchangé par rapport à #881/#972."""
    cfg = _preparer_cfg(tmp_path)
    cfg.en_cours_dir.mkdir(parents=True, exist_ok=True)
    orphelin = cfg.en_cours_dir / "orphelin974.txt"
    orphelin.write_text("| PROJET | bridge_agent |\n\n#Titre: T.\nCorps.\n", encoding="utf-8")
    assert w._ecrire_proprietaire(cfg, "orphelin974.txt") is True
    monkeypatch.setattr(w, "_pid_vivant", lambda pid: False)

    nb = w.recuperer_fichiers_en_cours_orphelins(cfg)

    assert nb == 1
    assert not orphelin.exists()
    assert (cfg.inbox_dir / "orphelin974.txt").exists()


def test_ecrire_proprietaire_exclusif_second_appel_echoue(tmp_path):
    """Unitaire : deux appels successifs sur le MÊME nom — le premier
    réussit (crée le marqueur), le second échoue sans rien modifier."""
    cfg = _preparer_cfg(tmp_path)

    assert w._ecrire_proprietaire(cfg, "x.pid") is True
    contenu_initial = w._chemin_proprietaire(cfg, "x.pid").read_text(encoding="utf-8")

    assert w._ecrire_proprietaire(cfg, "x.pid") is False
    assert w._chemin_proprietaire(cfg, "x.pid").read_text(encoding="utf-8") == contenu_initial
