#!/usr/bin/env python3
"""Test — issue #990 (retrait de ntfy, étape D) : interface web et schéma
des champs de configuration reconnus — suite de l'étape C (#989,
provisionnement de projet côté Python), qui avait déjà retiré TOPIC_NTFY du
traitement watcher.py/PowerShell côté CCW.

Couvre :
- `app.projets.CLES_EDITABLES` ne contient plus `TOPIC_NTFY` ;
- `app.projets.get_config` ne renvoie plus de clé `topic_ntfy`, même sur un
  `.conf` qui porte encore une ligne TOPIC_NTFY (résidu d'avant #990) ;
- `app.projets.sauvegarder_conf` ne touche JAMAIS une ligne TOPIC_NTFY
  résiduelle : ni modifiée avec une valeur soumise par erreur (ancien cache
  de page côté front-end), ni supprimée — même quand une autre clé éditable
  change dans le même appel ;
- `app.projet_ccw.bootstrap_projet_ccw` n'exige plus `topic` (la case
  « Projet CCW » du formulaire de création ne le soumet plus, interface
  nettoyée à cette étape) : seuls `nom`/`depot` restent requis avant les
  tokens.

Exécution :  python3 -m pytest tests/test_retrait_ntfy_interface_990.py
"""

import sys
import tempfile
from pathlib import Path

RACINE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(RACINE))

import flask  # noqa: E402

import app.projets as projets  # noqa: E402
import etat_configs_legitimes as ecl  # noqa: E402
from app import projet_ccw  # noqa: E402

APP_FLASK = flask.Flask(__name__)


def test_cles_editables_sans_topic_ntfy():
    assert "TOPIC_NTFY" not in projets.CLES_EDITABLES
    return {"cles": sorted(projets.CLES_EDITABLES)}


def test_get_config_tolere_conf_existant_avec_topic_ntfy_sans_lexposer():
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        configs = tmp / "configs"
        rep_travail = tmp / "travail" / "monprojet"
        rep_travail.mkdir(parents=True)
        configs.mkdir()
        (configs / "monprojet.conf").write_text(
            f"NOM = monprojet\nDEPOT = AlainDelree/monprojet\n"
            f"REP_TRAVAIL = {rep_travail}\nTOPIC_NTFY = ancien-topic\n",
            encoding="utf-8")

        ancien = projets.DOSSIER_SCRIPT
        projets.DOSSIER_SCRIPT = tmp
        try:
            with APP_FLASK.test_request_context("/config/monprojet"):
                rep = projets.get_config("monprojet")
        finally:
            projets.DOSSIER_SCRIPT = ancien

        assert not isinstance(rep, tuple), f"erreur inattendue : {rep}"
        corps = rep.get_json()
        assert "topic_ntfy" not in corps
    return {"cles_reponse": sorted(corps.keys())}


def test_sauvegarder_conf_preserve_topic_ntfy_residuel():
    """Une ligne TOPIC_NTFY encore présente dans un .conf existant (résidu
    d'avant #990) doit rester intacte après un enregistrement depuis
    l'onglet Configuration — même si le front-end la soumettait encore par
    erreur, et même quand une autre clé éditable change dans le même
    appel."""
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        configs = tmp / "configs"
        configs.mkdir()
        chemin = configs / "monprojet.conf"
        chemin.write_text(
            "NOM = monprojet\nDEPOT = AlainDelree/monprojet\n"
            "REP_TRAVAIL = /tmp/monprojet\nTOPIC_NTFY = ancien-topic\n",
            encoding="utf-8")

        ancien_dossier = projets.DOSSIER_SCRIPT
        ancien_etat, ancien_verrou = ecl.CHEMIN_ETAT, ecl.CHEMIN_VERROU
        ecl.CHEMIN_ETAT = tmp / "configs_legitimes.json"
        ecl.CHEMIN_VERROU = ecl.CHEMIN_ETAT.with_suffix(".lock")
        projets.DOSSIER_SCRIPT = tmp
        try:
            ok, _ = projets.sauvegarder_conf(
                "monprojet", {"TOPIC_NTFY": "soumis-par-erreur", "LABEL": "for-linux"})
        finally:
            projets.DOSSIER_SCRIPT = ancien_dossier
            ecl.CHEMIN_ETAT, ecl.CHEMIN_VERROU = ancien_etat, ancien_verrou

        assert ok
        contenu = chemin.read_text(encoding="utf-8")
        assert "TOPIC_NTFY = ancien-topic" in contenu
        assert "soumis-par-erreur" not in contenu
        assert "LABEL = for-linux" in contenu
    return {"contenu": contenu}


def _appeler_bootstrap(payload: dict):
    with APP_FLASK.test_request_context("/projet-ccw/bootstrap", json=payload):
        return projet_ccw.bootstrap_projet_ccw().get_json()


def test_bootstrap_projet_ccw_sans_topic_echoue_sur_les_tokens_pas_sur_topic():
    """nom/depot présents, `topic` absent (l'interface ne le soumet plus) :
    la validation d'en-tête doit laisser passer — l'échec suivant doit être
    celui des tokens manquants, jamais « topic requis »."""
    r = _appeler_bootstrap({"nom": "monprojet", "depot": "AlainDelree/MonProjet"})
    assert not r["succes"], r
    assert "tokens" in r["erreur"].lower(), r
    return {}


def test_bootstrap_projet_ccw_nom_depot_absents_echoue_toujours():
    r = _appeler_bootstrap({"gh_token": "a", "oauth_token": "b"})
    assert not r["succes"], r
    assert "nom" in r["erreur"].lower() or "depot" in r["erreur"].lower(), r
    return {}


def main() -> int:
    import types
    tests = [(n, f) for n, f in globals().items()
             if n.startswith("test_") and isinstance(f, types.FunctionType)]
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
