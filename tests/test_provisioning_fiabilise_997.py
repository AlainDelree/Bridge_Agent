#!/usr/bin/env python3
"""Test de non-régression — issue #997 : fiabiliser le provisionnement du PC
fixe CCW, défauts constatés à la réinstallation du 09/12/2026.

Couvre, par analyse STATIQUE du texte des scripts .ps1 concernés (pas
d'exécution PowerShell/nssm réels — indisponibles sous Linux, même discipline
que tests/test_ajouter_projet_ccw_env_558.py) :

  - provisionner.ps1 : résolution DYNAMIQUE de la dernière version OpenSSL
    3.x (plus d'URL figée 3.4.0, point 1) ; installation du Visual C++
    Redistributable x64 AVANT OpenSSL (point 2) ; délai maximum sur les
    téléchargements et les installeurs silencieux (point 3) ; les deux
    correctifs de mode strict (pythonExe / comptage du PATH utilisateur,
    point 4a/4b) ; désactivation de UsoSvc en plus de wuauserv (point 5) ;
    écriture d'identite_locale.conf si absent (point 9) ;
  - ajouter_projet_ccw.ps1 : mêmes deux correctifs de mode strict, dupliqués
    (point 4a/4b) ;
  - configurer_ssh_ccw.ps1 : passage du réseau actif en catégorie Privée
    (point 6) et vérification de l'accès Internet avant la capacité
    OpenSSH.Server (point 7) ;
  - mettre_a_jour_tokens_ccw.ps1 : n'examine que les lignes de log écrites
    APRÈS le redémarrage, traite « [identite] » comme une erreur, affiche
    l'état du service (point 8) ;
  - finaliser_projet_ccw.ps1 : affiche aussi l'état du service (point 8) ;
  - creer_projet_ccw_complet.ps1 : contrôle de longueur/préfixe à la saisie
    de chaque jeton, interception du 401 avec la commande de reprise
    (point 10).

Exécution :  python3 tests/test_provisioning_fiabilise_997.py
Sortie      :  code 0 si tous les scénarios passent, 1 sinon.
"""

import re
import sys
from pathlib import Path

RACINE = Path(__file__).resolve().parent.parent
DOSSIER_PS = RACINE / "provisioning" / "windows"

PROVISIONNER = DOSSIER_PS / "provisionner.ps1"
AJOUTER_PROJET = DOSSIER_PS / "ajouter_projet_ccw.ps1"
CONFIGURER_SSH = DOSSIER_PS / "configurer_ssh_ccw.ps1"
METTRE_A_JOUR_TOKENS = DOSSIER_PS / "mettre_a_jour_tokens_ccw.ps1"
FINALISER_PROJET = DOSSIER_PS / "finaliser_projet_ccw.ps1"
CREER_PROJET_COMPLET = RACINE / "creer_projet_ccw_complet.ps1"


def _lire(chemin: Path) -> str:
    assert chemin.is_file(), f"script introuvable : {chemin}"
    return chemin.read_text(encoding="utf-8-sig")


def _sans_lignes_commentaires(texte: str) -> str:
    """Retire les lignes entièrement commentées (``# ...``) avant une
    recherche de motif — évite les faux positifs sur les commentaires
    explicatifs qui CITENT volontairement l'ancien code fautif (ex. les
    commentaires ajoutés par cette même issue #997)."""
    return "\n".join(
        ligne for ligne in texte.splitlines() if not ligne.strip().startswith("#")
    )


# ─── Point 1 : OpenSSL résolu dynamiquement (plus d'URL figée) ─────────────

def scenario_openssl_plus_de_version_figee():
    texte = _sans_lignes_commentaires(_lire(PROVISIONNER))
    assert "Win64OpenSSL_Light-3_4_0.exe" not in texte, (
        "l'ancienne URL figée (retirée par l'éditeur, HTTP 404) est encore codée en dur"
    )
    assert "$script:OpenSSLVersion" not in texte, (
        "une version OpenSSL figée est encore déclarée (devrait être résolue dynamiquement)"
    )
    return {}


def scenario_openssl_resolution_dynamique_3x():
    texte = _lire(PROVISIONNER)
    assert "slproweb/opensslhashes" in texte, "résolution via slproweb/opensslhashes introuvable"
    assert "Resoudre-DerniereOpenSSL3x" in texte, "fonction de résolution dynamique introuvable"
    assert re.search(r"basever\s+-like\s+'3\.\*'", texte), (
        "le filtre sur la série 3.x (basever -like '3.*') est introuvable"
    )
    # Appelée depuis Installer-OpenSSL (pas seulement définie et jamais utilisée).
    assert re.search(r"\$asset\s*=\s*Resoudre-DerniereOpenSSL3x", texte), (
        "Resoudre-DerniereOpenSSL3x ne semble pas appelée par Installer-OpenSSL"
    )
    return {}


# ─── Point 2 : Visual C++ Redistributable avant OpenSSL ────────────────────

def scenario_vcredist_installe_avant_openssl():
    texte = _lire(PROVISIONNER)
    assert "vc_redist.x64.exe" in texte, "URL du Visual C++ Redistributable x64 introuvable"
    assert "Installer-VCRedist" in texte, "fonction Installer-VCRedist introuvable"
    for code in ("0", "3010", "1638"):
        assert code in texte, f"code de sortie acceptable {code} non géré pour le VC++ Redistributable"

    m_appel_vc = re.search(r"^Installer-VCRedist\s*$", texte, re.MULTILINE)
    m_appel_ssl = re.search(r"^Installer-OpenSSL\s*$", texte, re.MULTILINE)
    assert m_appel_vc and m_appel_ssl, "appels Installer-VCRedist / Installer-OpenSSL introuvables dans la séquence"
    assert m_appel_vc.start() < m_appel_ssl.start(), (
        "Installer-VCRedist doit être appelé AVANT Installer-OpenSSL (prérequis silencieux)"
    )
    return {}


# ─── Point 3 : délai maximum sur téléchargements et installeurs ───────────

def scenario_delai_maximum_present():
    texte = _lire(PROVISIONNER)
    assert "Start-ProcessusAvecDelai" in texte, "fonction d'attente bornée des installeurs introuvable"
    assert "WaitForExit" in texte, "attente bornée (WaitForExit) introuvable"
    assert "-TimeoutSec $DelaiTelechargementSecondes" in texte, (
        "délai maximum sur les téléchargements (Invoke-WebRequest -TimeoutSec) introuvable"
    )
    # Les installeurs historiquement bloquants (Git, GitHubCli, Python, OpenSSL)
    # doivent tous passer par la fonction bornée, plus par un "Start-Process -Wait" nu.
    assert not re.search(r"Start-Process\s+-FilePath\s+\$exe\s+-ArgumentList[^\n]*-Wait\s+-PassThru", texte), (
        "un appel Start-Process -Wait non borné persiste (devrait passer par Start-ProcessusAvecDelai)"
    )
    return {}


# ─── Point 4 : correctifs de mode strict (provisionner.ps1 + ajouter_projet_ccw.ps1) ─

MOTIF_GET_COMMAND_SOURCE_NON_GARDE = re.compile(
    r"\(Get-Command\s+\S+\s+-ErrorAction\s+SilentlyContinue\)\.Source"
)


def scenario_pythonexe_garde_contre_null():
    for nom, chemin in (("provisionner.ps1", PROVISIONNER), ("ajouter_projet_ccw.ps1", AJOUTER_PROJET)):
        texte_brut = _lire(chemin)
        texte = _sans_lignes_commentaires(texte_brut)
        assert not MOTIF_GET_COMMAND_SOURCE_NON_GARDE.search(texte), (
            f"{nom} : accès direct à .Source sur un Get-Command potentiellement $null "
            "(plante sous Set-StrictMode Latest si rien n'est installé — ex. -DryRun sur machine vierge)"
        )
        assert re.search(r"\$cmdPython\s*=\s*Get-Command\s+python", texte), (
            f"{nom} : Get-Command stocké dans une variable avant test introuvable"
        )
        assert re.search(r"if\s*\(\$cmdPython\)\s*\{\s*\$cmdPython\.Source\s*\}\s*else", texte), (
            f"{nom} : garde explicite ($cmdPython ? .Source : 'python') introuvable"
        )
    return {}


def scenario_count_sur_pipeline_toujours_protege_par_array():
    texte_prov = _lire(PROVISIONNER)
    assert re.search(
        r"@\(\$pathUtilisateur\s+-split\s+';'\s+\|\s+Where-Object[^)]*\)\.Count",
        texte_prov,
    ), "provisionner.ps1 : wrapping @() du comptage PATH utilisateur introuvable"

    texte_ajout = _lire(AJOUTER_PROJET)
    assert re.search(
        r"\$LignesManquantesExclude\s*=\s*@\(\$LignesRequisesExclude\s+\|\s+Where-Object",
        texte_ajout,
    ), "ajouter_projet_ccw.ps1 : wrapping @() du filtrage des exclusions introuvable"
    return {}


def scenario_le_motif_non_garde_aurait_ete_detecte():
    """Contrôle négatif : le motif utilisé ci-dessus détecte bien l'ANCIEN
    code fautif, pour prouver que le test n'est pas vide de sens."""
    ancienne_ligne = "$pythonExe = (Get-Command python -ErrorAction SilentlyContinue).Source"
    assert MOTIF_GET_COMMAND_SOURCE_NON_GARDE.search(ancienne_ligne), (
        "le motif de détection ne repère pas l'ancien défaut — test inutile"
    )
    return {}


# ─── Point 5 : UsoSvc désactivé en plus de wuauserv ────────────────────────

def scenario_usosvc_desactive():
    texte = _lire(PROVISIONNER)
    assert "UsoSvc" in texte, "service UsoSvc introuvable"
    assert re.search(r"'wuauserv'\s*,\s*'UsoSvc'", texte), (
        "wuauserv et UsoSvc ne semblent pas désactivés ensemble"
    )
    return {}


# ─── Point 6/7 : configurer_ssh_ccw.ps1 ────────────────────────────────────

def scenario_reseau_passe_en_prive():
    texte = _lire(CONFIGURER_SSH)
    assert "Set-NetConnectionProfile" in texte, "passage en catégorie Privée introuvable"
    assert "NetworkCategory" in texte and "Private" in texte, (
        "catégorie réseau Private introuvable"
    )
    return {}


def scenario_acces_internet_verifie_avant_capacite():
    texte = _lire(CONFIGURER_SSH)
    m_internet = re.search(r"Test-NetConnection", texte)
    # L'INVOCATION réelle (pas la simple mention dans le docstring d'en-tête,
    # qui décrit toutes les étapes avant le code et précéderait toujours).
    m_capacite = re.search(r"Add-WindowsCapability\s+-Online", texte)
    assert m_internet, "vérification de l'accès Internet (Test-NetConnection) introuvable"
    assert m_capacite, "invocation réelle de Add-WindowsCapability -Online introuvable"
    assert m_internet.start() < m_capacite.start(), (
        "la vérification d'accès Internet doit précéder l'installation de la capacité OpenSSH.Server"
    )
    return {}


# ─── Point 8 : logs postérieurs au redémarrage, [identite], nssm status ───

def scenario_tokens_examine_seulement_logs_apres_redemarrage():
    texte = _lire(METTRE_A_JOUR_TOKENS)
    assert "$tailleLogAvantRedemarrage" in texte, (
        "taille du log relevée avant redémarrage introuvable"
    )
    m_taille = re.search(r"\$tailleLogAvantRedemarrage\s*=\s*0", texte)
    m_restart = re.search(r"nssm\s+restart\s+\$NomService", texte)
    assert m_taille and m_restart and m_taille.start() < m_restart.start(), (
        "la taille du log doit être relevée AVANT l'appel à « nssm restart »"
    )
    return {}


def scenario_tokens_identite_traite_comme_erreur():
    texte = _lire(METTRE_A_JOUR_TOKENS)
    assert r"\[identite\]" in texte, "détection du message « [identite] » comme erreur introuvable"
    assert re.search(r"-match\s+'ERROR\|Bad credentials\|\\\[identite\\\]'", texte), (
        "le motif de détection d'erreur ne couvre pas « [identite] »"
    )
    return {}


def scenario_tokens_et_finaliser_affichent_nssm_status():
    for nom, chemin in (
        ("mettre_a_jour_tokens_ccw.ps1", METTRE_A_JOUR_TOKENS),
        ("finaliser_projet_ccw.ps1", FINALISER_PROJET),
    ):
        texte = _lire(chemin)
        assert re.search(r"nssm\s+status\s+\$NomService", texte), (
            f"{nom} : affichage de l'état du service (nssm status) introuvable"
        )
    return {}


# ─── Point 9 : identite_locale.conf écrit si absent ────────────────────────

def scenario_identite_locale_ecrite_si_absente():
    texte = _lire(PROVISIONNER)
    assert "Assurer-IdentiteLocale" in texte, "fonction Assurer-IdentiteLocale introuvable"
    assert "identite_locale.conf" in texte, "identite_locale.conf non référencé"
    assert "COMPTE_GITHUB" in texte, "écriture de COMPTE_GITHUB introuvable"
    assert "$CompteGithub" in texte, "paramètre -CompteGithub introuvable"
    return {}


# ─── Point 10 : contrôle des tokens à la saisie + interception 401 ─────────

def scenario_creer_projet_controle_tokens_a_la_saisie():
    texte = _lire(CREER_PROJET_COMPLET)
    assert "Lire-TokenAvecControle" in texte, "fonction de contrôle des tokens à la saisie introuvable"
    assert "github_pat_" in texte, "préfixe attendu des jetons GitHub dédiés introuvable"
    assert "Ressaisir" in texte, "proposition de ressaisie introuvable"
    # Les DEUX saisies (GH_TOKEN et CLAUDE_CODE_OAUTH_TOKEN) doivent passer par ce contrôle.
    assert texte.count("Lire-TokenAvecControle -Libelle") >= 2, (
        "les deux jetons ne passent pas tous les deux par Lire-TokenAvecControle"
    )
    return {}


def scenario_creer_projet_intercepte_401():
    texte = _lire(CREER_PROJET_COMPLET)
    occurrences_401 = re.findall(r"-match\s+'401'", texte)
    assert len(occurrences_401) >= 2, (
        "l'interception du 401 doit couvrir les DEUX tests (GH_TOKEN et CLAUDE_CODE_OAUTH_TOKEN)"
    )
    assert "finaliser_projet_ccw.ps1 -NomProjet" in texte, (
        "le message de reprise après 401 ne pointe pas vers finaliser_projet_ccw.ps1 -NomProjet <nom>"
    )
    return {}


def main() -> int:
    tests = [
        ("point 1 : plus d'URL OpenSSL figée", scenario_openssl_plus_de_version_figee),
        ("point 1 : résolution dynamique OpenSSL 3.x (slproweb/opensslhashes)", scenario_openssl_resolution_dynamique_3x),
        ("point 2 : Visual C++ Redistributable installé avant OpenSSL", scenario_vcredist_installe_avant_openssl),
        ("point 3 : délai maximum sur téléchargements/installeurs", scenario_delai_maximum_present),
        ("point 4a : pythonExe gardé contre Get-Command $null (provisionner/ajouter_projet)", scenario_pythonexe_garde_contre_null),
        ("point 4b : comptage sur pipeline toujours protégé par @()", scenario_count_sur_pipeline_toujours_protege_par_array),
        ("contrôle négatif : le motif détecte bien l'ancien défaut 4a", scenario_le_motif_non_garde_aurait_ete_detecte),
        ("point 5 : UsoSvc désactivé en plus de wuauserv", scenario_usosvc_desactive),
        ("point 6 : réseau actif passé en catégorie Privée", scenario_reseau_passe_en_prive),
        ("point 7 : accès Internet vérifié avant la capacité OpenSSH.Server", scenario_acces_internet_verifie_avant_capacite),
        ("point 8 : tokens — n'examine que les logs postérieurs au redémarrage", scenario_tokens_examine_seulement_logs_apres_redemarrage),
        ("point 8 : tokens — « [identite] » traité comme une erreur", scenario_tokens_identite_traite_comme_erreur),
        ("point 8 : tokens + finaliser — état du service affiché (nssm status)", scenario_tokens_et_finaliser_affichent_nssm_status),
        ("point 9 : identite_locale.conf écrit si absent", scenario_identite_locale_ecrite_si_absente),
        ("point 10 : contrôle des tokens dès la saisie (longueur/préfixe)", scenario_creer_projet_controle_tokens_a_la_saisie),
        ("point 10 : interception du 401 avec commande de reprise", scenario_creer_projet_intercepte_401),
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
