#!/usr/bin/env python3
"""Test de non-régression — issue #972 : course entre `_reclamer_fichier()`
et `recuperer_fichiers_en_cours_orphelins()` dans
`scripts/watcher_issues_inbox.py`.

Contexte : en rendant déterministe `tests/test_instance_unique_et_
reclamation_881.py` (issue #970), une course RÉELLE côté production a été
établie, chiffres à l'appui (voir son rapport de clôture et ARCHITECTURE.md
§22) : un premier traitement réclame un fichier (renommage vers en_cours/)
avant d'avoir écrit son marqueur de propriétaire (`.proprietaires/*.pid`) ;
un second traitement, qui appelle `recuperer_fichiers_en_cours_orphelins()`
en tête de son cycle, voit le fichier sans marqueur lisible, le prend pour
un orphelin et le remet dans issues_inbox/ — les deux traitent alors le même
fichier en parallèle. Ce test-ci reproduit CETTE course précisément (le test
881 la neutralise désormais explicitement dans ses deux scénarios
concurrents, elle n'était donc couverte par aucun test).

Reproduction déterministe, SANS aucune durée fixe (règle d'ARCHITECTURE.md
§22) : `Path.rename` est instrumenté pour, uniquement sur le renommage
inbox/ → en_cours/ de CE test, signaler un `threading.Event` juste après
avoir physiquement déplacé le fichier puis attendre (délai de sécurité
généreux, jamais un blocage indéfini) que le second thread ait fini de
constater l'état de en_cours/ — reproduit l'interleaving le plus défavorable
quel que soit l'ordre interne retenu par `_reclamer_fichier` (marqueur avant
ou après le renommage) : le point d'ancrage est le renommage lui-même,
commun aux deux ordres, jamais une supposition sur l'écart de temps entre
les deux opérations.

Exécution :  python3 -m pytest tests/test_course_reclamation_orphelins_972.py -v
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
    """Même garde-fou que test_instance_unique_et_reclamation_881.py — module
    singleton partagé par toute la session pytest."""
    noms = ("DOSSIER_SCRIPT", "charger_config")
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


def test_fichier_reclame_sans_marqueur_encore_lisible_non_repris_comme_orphelin(
        tmp_path, monkeypatch):
    cfg = _preparer_cfg(tmp_path)
    fichier = cfg.inbox_dir / "course.txt"
    fichier.write_text("| PROJET | bridge_agent |\n\n#Titre: T.\nCorps.\n", encoding="utf-8")

    renomme = threading.Event()
    verifie = threading.Event()
    resultat = {}
    rename_original = Path.rename

    def rename_instrumente(self, cible):
        retour = rename_original(self, cible)
        if self == fichier:
            # Le fichier vient tout juste de devenir visible dans en_cours/
            # (renommage atomique déjà effectué) — signale au second
            # traitement qu'il peut maintenant vérifier l'état, puis attend
            # son verdict avant de rendre la main à _reclamer_fichier.
            renomme.set()
            verifie.wait(timeout=DELAI_SECURITE_S)
        return retour

    monkeypatch.setattr(Path, "rename", rename_instrumente)

    def premier_traitement():
        resultat["reclame"] = w._reclamer_fichier(cfg, fichier)

    def second_traitement():
        """Le « second traitement » : appelle recuperer_fichiers_en_cours_
        orphelins() exactement pendant la fenêtre critique du premier."""
        if not renomme.wait(timeout=DELAI_SECURITE_S):
            resultat["timeout"] = True
            verifie.set()
            return
        resultat["nb_recuperes"] = w.recuperer_fichiers_en_cours_orphelins(cfg)
        resultat["en_cours_pendant"] = (cfg.en_cours_dir / "course.txt").exists()
        resultat["inbox_pendant"] = (cfg.inbox_dir / "course.txt").exists()
        verifie.set()

    t1 = threading.Thread(target=premier_traitement)
    t2 = threading.Thread(target=second_traitement)
    t1.start()
    t2.start()
    t1.join(timeout=5)
    t2.join(timeout=5)

    assert not resultat.get("timeout"), "l'interleaving attendu ne s'est pas produit (bloqué)"
    assert resultat["nb_recuperes"] == 0, (
        "le fichier réclamé, marqueur déjà lisible, ne doit JAMAIS être repris comme orphelin "
        f"pendant que le premier traitement le détient encore : {resultat}"
    )
    assert resultat["en_cours_pendant"], "le fichier doit être resté dans en_cours/ pendant la vérification"
    assert not resultat["inbox_pendant"], "le fichier ne doit jamais avoir été remis dans issues_inbox/"

    # État final, une fois le premier traitement terminé : réclamation réussie,
    # fichier bien dans en_cours/, jamais dupliqué dans issues_inbox/.
    assert resultat["reclame"] == cfg.en_cours_dir / "course.txt"
    assert (cfg.en_cours_dir / "course.txt").exists()
    assert not (cfg.inbox_dir / "course.txt").exists()


def test_vrai_orphelin_sans_proprietaire_toujours_repris(tmp_path, monkeypatch):
    """Garde-fou : la correction de la course ci-dessus ne doit pas empêcher
    la récupération d'un VRAI orphelin (propriétaire mort depuis un arrêt
    brutal) — comportement inchangé par rapport à l'issue #881."""
    cfg = _preparer_cfg(tmp_path)
    cfg.en_cours_dir.mkdir(parents=True, exist_ok=True)
    orphelin = cfg.en_cours_dir / "orphelin.txt"
    orphelin.write_text("| PROJET | bridge_agent |\n\n#Titre: T.\nCorps.\n", encoding="utf-8")
    w._ecrire_proprietaire(cfg, "orphelin.txt")
    monkeypatch.setattr(w, "_pid_vivant", lambda pid: False)

    nb = w.recuperer_fichiers_en_cours_orphelins(cfg)

    assert nb == 1
    assert not orphelin.exists()
    assert (cfg.inbox_dir / "orphelin.txt").exists()
