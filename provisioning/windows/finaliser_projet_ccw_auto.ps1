<#
  finaliser_projet_ccw_auto.ps1 — Finaliser un projet CCW À DISTANCE, sans
  aucune saisie interactive (issue #174, variante non interactive de
  finaliser_projet_ccw.ps1 / issue #173).

  Pensé pour être poussé + exécuté par l'onglet CCW de l'interface web (Linux)
  via SSH/SCP. Ce script lit les deux tokens dans un fichier « clé=valeur »
  fourni par l'appelant, puis :

    1. dérive (même logique qu'ajouter_projet_ccw.ps1) le service
       CCW-Watcher-<NomProjet>, le dossier C:\CCW\<NomProjet> et le config
       configs\<nom-minuscule>-ccw.conf, et vérifie leur existence — SAUF pour
       le projet historique « Bridge_Agent », créé par provisionner.ps1 avant
       la généralisation #170, dont le service s'appelle « CCW-Watcher » (sans
       suffixe), config configs\ccw.conf, log ccw-service.log : même spécial-cas
       que lister_projets_ccw.ps1 (issue #177) ;
    2. APPELLE mettre_a_jour_tokens_ccw.ps1 en mode -FichierTokens (aucune
       duplication de la logique métier des tokens : construction de
       AppEnvironmentExtra, nssm set/restart, vérification des logs) en lui
       passant le MÊME fichier de valeurs (il n'y lit que GH_TOKEN et
       CLAUDE_CODE_OAUTH_TOKEN).

  Retrait de ntfy, étape B (issue #988) : ce script ne lit/n'écrit plus
  TOPIC_NTFY. Le côté Python (étape C à suivre) peut cependant encore
  transmettre une ligne TOPIC_NTFY= dans le fichier de valeurs (pour ne pas
  casser la finalisation pendant la transition) — ce champ est simplement
  IGNORÉ, qu'il soit présent (rempli ou vide) ou absent du fichier.

  SÉCURITÉ : les tokens ne transitent JAMAIS en argument de ligne de commande
  (invisibles dans les process/event logs Windows) — seulement via le fichier,
  poussé par scp avec des permissions restreintes. Ce script
  SUPPRIME ce fichier dans un finally (nettoyage côté PC CCW) ; l'appelant Linux
  supprime de son côté sa copie locale (nettoyage des deux côtés).

  Le code de sortie est celui de mettre_a_jour_tokens_ccw.ps1 (0 = OK,
  2 = à vérifier, 1 = abandon), pour que l'appelant conclue sans ambiguïté.

  Prérequis : le projet doit AVOIR ÉTÉ CRÉÉ par ajouter_projet_ccw.ps1.
  mettre_a_jour_tokens_ccw.ps1 doit être présent dans le MÊME dossier que ce
  script (l'appelant pousse les deux ensemble dans C:\Windows\Temp).
#>

[CmdletBinding()]
param(
    # Nom du projet, tel que passé à ajouter_projet_ccw.ps1 (ex. Scrabble).
    [Parameter(Mandatory = $true)]
    [string]$NomProjet,

    # Fichier « clé=valeur » (UTF-8) contenant GH_TOKEN et
    # CLAUDE_CODE_OAUTH_TOKEN (une éventuelle ligne TOPIC_NTFY= est ignorée,
    # voir « Retrait de ntfy » ci-dessus). Poussé par l'appelant, supprimé ici
    # (finally).
    [Parameter(Mandatory = $true)]
    [string]$FichierValeurs,

    # Racine de travail dédiée à CCW côté invité (comme les autres scripts CCW).
    [string]$RepCCW = 'C:\CCW',

    # Compte Windows sous lequel tourne le service du projet (NSSM ObjectName) —
    # transmis à mettre_a_jour_tokens_ccw.ps1 pour reconstruire correctement la
    # ligne PATH (issue #860, même rôle que dans finaliser_projet_ccw.ps1). Par
    # défaut, le compte sous lequel tourne CE script — correct tant que c'est
    # le même compte que celui passé à -CompteService lors de
    # ajouter_projet_ccw.ps1 (cas normal).
    [string]$CompteService = $env:USERNAME
)

$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest

function Info($msg)  { Write-Host "[finaliser-auto] $msg" -ForegroundColor Cyan }
function Ok($msg)    { Write-Host "[finaliser-auto] $msg" -ForegroundColor Green }
function Avert($msg) { Write-Host "[finaliser-auto] AVERTISSEMENT : $msg" -ForegroundColor Yellow }

try {
    if (-not (Test-Path $FichierValeurs)) {
        Avert "Fichier de valeurs introuvable : $FichierValeurs — abandon."
        exit 1
    }

    # -----------------------------------------------------------------------
    # 1. Dérivation des chemins (IDENTIQUE à ajouter_projet_ccw.ps1 /
    #    finaliser_projet_ccw.ps1) + vérification d'existence.
    # -----------------------------------------------------------------------
    $NomProjet  = $NomProjet.Trim()
    if ([string]::IsNullOrWhiteSpace($NomProjet)) { throw 'Nom de projet vide — abandon.' }

    # Cas particulier du projet historique « Bridge_Agent » (issue #177) : son
    # service a été créé par provisionner.ps1 AVANT la généralisation
    # multi-projets (#170), donc SANS suffixe (« CCW-Watcher » tout court) ni
    # préfixe minuscule dans les noms de config/log. On reproduit EXACTEMENT le
    # même spécial-cas que lister_projets_ccw.ps1, avec les valeurs littérales de
    # provisionner.ps1 (NomService 'CCW-Watcher', config 'ccw.conf', log
    # 'ccw-service.log', dossier C:\CCW\Bridge_Agent). Sans cela, un appel
    # « -NomProjet Bridge_Agent » ciblerait à tort le service inexistant
    # « CCW-Watcher-Bridge_Agent ». Comparaison insensible à la casse (-ieq).
    if ($NomProjet -ieq 'Bridge_Agent') {
        $NomService = 'CCW-Watcher'
        $RepDepot   = Join-Path $RepCCW 'Bridge_Agent'
        $NomConf    = 'ccw.conf'
        $NomLog     = 'ccw-service.log'
    } else {
        $nomMin     = $NomProjet.ToLowerInvariant()
        $NomService = "CCW-Watcher-$NomProjet"
        $RepDepot   = Join-Path $RepCCW $NomProjet
        $NomConf    = "$nomMin-ccw.conf"
        $NomLog     = "ccw-$nomMin-service.log"
    }
    $CheminConf = Join-Path (Join-Path $RepDepot 'configs') $NomConf

    Info "Projet      : $NomProjet"
    Info "Service     : $NomService"
    Info "Config      : $CheminConf"
    Info "Log service : logs\$NomLog"

    if (-not (Test-Path (Join-Path $RepDepot '.git'))) {
        Avert "Dossier « $RepDepot » absent : le projet « $NomProjet » n'a pas encore été créé (ajouter_projet_ccw.ps1)."
        exit 1
    }
    if (-not (Test-Path $CheminConf)) {
        Avert "Config « $CheminConf » introuvable : projet « $NomProjet » mal créé (ajouter_projet_ccw.ps1)."
        exit 1
    }
    if (-not (Get-Service -Name $NomService -ErrorAction SilentlyContinue)) {
        Avert "Service « $NomService » introuvable : projet « $NomProjet » non enregistré (ajouter_projet_ccw.ps1)."
        exit 1
    }

    # -----------------------------------------------------------------------
    # 2. Pose des tokens : on APPELLE mettre_a_jour_tokens_ccw.ps1 en mode
    #    non interactif (-FichierTokens). Aucune duplication de la logique des
    #    tokens : construction de AppEnvironmentExtra, nssm set/restart, vérif.
    #
    #    Retrait de ntfy, étape B (issue #988) : ce script ne lit ni n'écrit
    #    plus TOPIC_NTFY — une éventuelle ligne TOPIC_NTFY= dans
    #    $FichierValeurs (encore envoyée par l'appelant Python, étape C à
    #    suivre) est simplement IGNORÉE, qu'elle soit renseignée, vide ou
    #    absente du fichier. Le config du projet n'est plus touché ici.
    # -----------------------------------------------------------------------
    $scriptTokens = Join-Path $PSScriptRoot 'mettre_a_jour_tokens_ccw.ps1'
    if (-not (Test-Path $scriptTokens)) {
        throw "Script attendu introuvable : $scriptTokens (doit être poussé dans le même dossier)."
    }

    Info "Pose des tokens sur « $NomService » via mettre_a_jour_tokens_ccw.ps1 (mode fichier)…"
    Write-Host ''
    & $scriptTokens -NomService $NomService -RepDepot $RepDepot -NomLog $NomLog -FichierTokens $FichierValeurs -CompteService $CompteService
    $codeTokens = $LASTEXITCODE

    Write-Host ''
    Write-Host '======================================================================'
    if ($codeTokens -eq 0) {
        Ok "Projet « $NomProjet » FINALISÉ : tokens posés, service redémarré."
    } else {
        Avert "Projet « $NomProjet » : tokens appliqués, mais vérification finale non concluante (code $codeTokens)."
    }
    Write-Host '======================================================================'

    exit $codeTokens
}
finally {
    # Nettoyage côté PC CCW : suppression du fichier de valeurs quoi qu'il arrive.
    # (L'appelant Linux supprime de son côté sa copie locale — nettoyage des
    # deux côtés.)
    if (Test-Path $FichierValeurs) {
        Remove-Item -Path $FichierValeurs -Force -ErrorAction SilentlyContinue
    }
}
