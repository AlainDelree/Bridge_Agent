#!/usr/bin/env python3
"""Test de non-régression — issue #999 : suite de la réinstallation CCW du
09/12/2026 (heure du PC, alerte « watcher éteint » trompeuse pour les issues
for-windows, commentaires systemd périmés, documentation).

Couvre, par analyse STATIQUE du texte des scripts/docs concernés (pas
d'exécution PowerShell réelle — même discipline que
tests/test_provisioning_fiabilise_997.py) :

  - provisionner.ps1 (point 1) : paramètres -FuseauHoraire/-ServeurTemps,
    réglage du fuseau, démarrage auto + configuration + synchronisation du
    service de temps w32time, avertissement explicite en cas d'échec de
    synchronisation, résumé final qui reprend l'heure/le fuseau obtenus ;
  - installer_services.sh + systemd/watcher@.service (point 3) : les
    commentaires n'affirment plus un démarrage automatique au boot ou un
    `enable` de l'unité — alignés sur le comportement réel depuis l'issue
    #682 (démarrage via l'interface ou le dépôt d'une issue) ;
  - REINSTALLATION_CCW.md (point 4) : issues de test for-windows en lecture
    seule par projet CCW après la pose des tokens, remarque sur la ligne de
    journal « secret_notifications.bin introuvable » (normale sur ce PC),
    et vérification heure/fuseau ajoutée à la liste de contrôle de fin de
    réinstallation.

Le point 2 (alerte « watcher éteint » ne comptant que les issues for-linux)
est couvert par les tests JavaScript (static/js/tests/panneau_lateral.test.js,
node --test), pas par ce fichier.

Exécution :  python3 tests/test_reinstallation_ccw_999.py
Sortie      :  code 0 si tous les scénarios passent, 1 sinon.
"""

import re
import sys
from pathlib import Path

RACINE = Path(__file__).resolve().parent.parent
DOSSIER_PS = RACINE / "provisioning" / "windows"

PROVISIONNER = DOSSIER_PS / "provisionner.ps1"
REINSTALLATION_CCW = DOSSIER_PS / "REINSTALLATION_CCW.md"
INSTALLER_SERVICES = RACINE / "installer_services.sh"
WATCHER_SERVICE = RACINE / "systemd" / "watcher@.service"


def _lire(chemin: Path) -> str:
    assert chemin.is_file(), f"fichier introuvable : {chemin}"
    return chemin.read_text(encoding="utf-8-sig")


# ─── Point 1 : heure et fuseau horaire du PC Windows ───────────────────────

def scenario_parametres_fuseau_et_serveur_temps():
    texte = _lire(PROVISIONNER)
    assert re.search(r"\[string\]\$FuseauHoraire\s*=\s*'Romance Standard Time'", texte), (
        "paramètre -FuseauHoraire (défaut Romance Standard Time) introuvable"
    )
    assert re.search(r"\[string\]\$ServeurTemps\s*=\s*'time\.windows\.com'", texte), (
        "paramètre -ServeurTemps (défaut time.windows.com) introuvable"
    )
    return {}


def scenario_fonction_configurer_heure_fuseau_appelee():
    texte = _lire(PROVISIONNER)
    assert "function Configurer-HeureFuseau" in texte, "fonction Configurer-HeureFuseau introuvable"
    assert re.search(r"^Configurer-HeureFuseau\s*$", texte, re.MULTILINE), (
        "Configurer-HeureFuseau ne semble pas appelée"
    )
    # Appelée APRÈS la désactivation de Windows Update, AVANT l'enregistrement
    # du service NSSM (ordre documenté en tête de section 9bis).
    m_appel = re.search(r"^Configurer-HeureFuseau\s*$", texte, re.MULTILINE)
    m_wu = re.search(r"^Desactiver-WindowsUpdate\s*$", texte, re.MULTILINE)
    m_nssm = re.search(r"nssm install \$NomService", texte)
    assert m_wu and m_appel and m_nssm and m_wu.start() < m_appel.start() < m_nssm.start(), (
        "Configurer-HeureFuseau doit être appelée après Desactiver-WindowsUpdate et avant le service NSSM"
    )
    return {}


def scenario_reglage_fuseau_et_service_temps():
    texte = _lire(PROVISIONNER)
    assert "Set-TimeZone -Id $FuseauHoraire" in texte, "réglage du fuseau (Set-TimeZone) introuvable"
    assert re.search(r"Set-Service\s+-Name\s+'w32time'\s+-StartupType\s+Automatic", texte), (
        "passage du service w32time en démarrage automatique introuvable"
    )
    assert re.search(r"Start-Service\s+-Name\s+'w32time'", texte), "démarrage du service w32time introuvable"
    assert "/manualpeerlist:$ServeurTemps" in texte, "configuration du serveur de temps (w32tm /config) introuvable"
    assert "/syncfromflags:manual" in texte, "/syncfromflags:manual introuvable (configuration NTP)"
    assert "w32tm /resync" in texte, "synchronisation forcée (w32tm /resync) introuvable"
    return {}


def scenario_echec_synchronisation_jamais_silencieux():
    texte = _lire(PROVISIONNER)
    assert re.search(r"if\s*\(-not\s+\$syncReussie\)\s*\{", texte), (
        "test explicite de l'échec de synchronisation introuvable"
    )
    m_echec = re.search(r"if\s*\(-not\s+\$syncReussie\)\s*\{", texte)
    # Le bloc qui suit doit appeler Avert (pas seulement Info) — jamais un silence.
    bloc = texte[m_echec.end():m_echec.end() + 400]
    assert "Avert" in bloc, "un échec de synchronisation doit produire un AVERTISSEMENT explicite (Avert), jamais un silence"
    return {}


def scenario_resume_final_reprend_heure_et_fuseau():
    texte = _lire(PROVISIONNER)
    assert "Heure et fuseau horaire (issue #999, point 1)" in texte, (
        "le résumé final ne reprend pas la section heure/fuseau horaire"
    )
    assert "Get-TimeZone" in texte, "lecture du fuseau horaire effectif (Get-TimeZone) absente du résumé"
    assert "Get-Date" in texte, "lecture de l'heure effective (Get-Date) absente du résumé"
    # Avertissement explicite si la synchro a échoué, repris dans le résumé.
    assert "EtatHeureFuseau" in texte and "SyncReussie" in texte, (
        "l'état de la synchronisation (EtatHeureFuseau.SyncReussie) n'est pas propagé jusqu'au résumé"
    )
    return {}


# ─── Point 3 : commentaires périmés sur le démarrage systemd des watchers ──

def scenario_installer_services_plus_affirmation_demarrage_automatique():
    texte = _lire(INSTALLER_SERVICES)
    assert "Plus besoin de cliquer" not in texte, (
        "installer_services.sh affirme encore qu'un clic sur « Lancer » n'est plus nécessaire (périmé depuis #682)"
    )
    assert "systemd s'en charge." not in texte, (
        "installer_services.sh affirme encore que systemd démarre seul les watchers (périmé depuis #682)"
    )
    # La réalité (jamais enable, démarrage via l'interface ou une issue) doit être présente.
    assert "jamais" in texte.lower() and "enable" in texte.lower(), (
        "installer_services.sh ne précise plus que l'unité n'est JAMAIS enable (comportement #682)"
    )
    assert "démarrage à la demande" in texte or "dépôt d'une issue" in texte, (
        "installer_services.sh ne mentionne plus le démarrage normal réel (interface / dépôt d'une issue)"
    )
    return {}


def scenario_watcher_service_commentaire_installation_aligne():
    texte = _lire(WATCHER_SERVICE)
    assert "enable --now" not in texte, (
        "systemd/watcher@.service mentionne encore « enable --now » dans son commentaire d'installation (périmé)"
    )
    assert "JAMAIS" in texte and "enable" in texte, (
        "systemd/watcher@.service ne précise plus que `enable` n'est jamais appelé depuis #682"
    )
    return {}


# ─── Point 4 : ajouts à REINSTALLATION_CCW.md ──────────────────────────────

def scenario_issues_test_for_windows_lecture_seule_par_projet():
    texte = _lire(REINSTALLATION_CCW)
    assert "7bis" in texte, "nouvelle étape 7bis (issues de test) introuvable"
    for projet in ("actualise", "rummikub", "scrabble", "Bridge_Agent"):
        assert projet in texte, f"projet {projet} absent de l'étape des issues de test for-windows"
    assert "for-windows" in texte and "lecture" in texte, (
        "mention d'une issue for-windows en mode lecture introuvable"
    )
    assert "addComment" in texte, (
        "le cas réel motivant cette étape (erreur addComment du 09/12/2026) n'est pas cité"
    )
    return {}


def scenario_remarque_secret_notifications_normale_sur_ccw():
    texte = _lire(REINSTALLATION_CCW)
    assert "secret_notifications.bin" in texte, "remarque sur secret_notifications.bin introuvable"
    assert "normale" in texte.lower(), "le caractère NORMAL de cette ligne de journal n'est pas affirmé"
    assert "new_issue.py" in texte, "le lien avec l'absence d'interface locale (new_issue.py) est absent"
    return {}


def scenario_liste_controle_contient_verification_heure_fuseau():
    texte = _lire(REINSTALLATION_CCW)
    assert "Liste de contrôle de fin de réinstallation" in texte, (
        "liste de contrôle de fin de réinstallation introuvable"
    )
    m_liste = texte.index("Liste de contrôle de fin de réinstallation")
    m_lignes = texte.index("Prérequis côté Linux")
    bloc = texte[m_liste:m_lignes]
    assert "Heure et fuseau horaire" in bloc or "fuseau horaire" in bloc.lower(), (
        "la vérification heure/fuseau n'est pas dans la liste de contrôle de fin de réinstallation"
    )
    return {}


def main() -> int:
    tests = [
        ("point 1 : paramètres -FuseauHoraire / -ServeurTemps", scenario_parametres_fuseau_et_serveur_temps),
        ("point 1 : Configurer-HeureFuseau définie et appelée au bon endroit", scenario_fonction_configurer_heure_fuseau_appelee),
        ("point 1 : réglage fuseau + service de temps + synchronisation forcée", scenario_reglage_fuseau_et_service_temps),
        ("point 1 : échec de synchronisation jamais silencieux (Avert)", scenario_echec_synchronisation_jamais_silencieux),
        ("point 1 : résumé final reprend heure et fuseau obtenus", scenario_resume_final_reprend_heure_et_fuseau),
        ("point 3 : installer_services.sh n'affirme plus un démarrage automatique au boot", scenario_installer_services_plus_affirmation_demarrage_automatique),
        ("point 3 : systemd/watcher@.service aligné (jamais enable depuis #682)", scenario_watcher_service_commentaire_installation_aligne),
        ("point 4 : issues de test for-windows (lecture seule) par projet CCW", scenario_issues_test_for_windows_lecture_seule_par_projet),
        ("point 4 : remarque secret_notifications.bin normale sur CCW", scenario_remarque_secret_notifications_normale_sur_ccw),
        ("point 4 : liste de contrôle — vérification heure/fuseau ajoutée", scenario_liste_controle_contient_verification_heure_fuseau),
    ]
    echecs = 0
    for nom, fn in tests:
        try:
            rap = fn()
            print(f"  ✓ {nom}" + (f"  ({rap})" if rap else ""))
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
