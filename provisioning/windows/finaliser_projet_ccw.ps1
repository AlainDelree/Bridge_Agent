<#
  finaliser_projet_ccw.ps1 — Finaliser un projet CCW en UNE commande (issue #173, suite #170).

  Après ajouter_projet_ccw.ps1 (clone + config + service), il restait deux
  étapes manuelles dispersées : créer le token GitHub dédié (forcément
  manuel, navigateur), puis relancer mettre_a_jour_tokens_ccw.ps1 avec les
  bons -NomService/-RepDepot reconstitués à partir du nom du projet. Ce
  script enchaîne le tout :

    1. À partir du seul -NomProjet, DÉRIVE (même logique qu'ajouter_projet_ccw.ps1)
       le service CCW-Watcher-<NomProjet>, le dossier C:\CCW\<NomProjet> et le
       config configs\<nom-minuscule>-ccw.conf, et VÉRIFIE que ces chemins
       existent (sinon : renvoie vers ajouter_projet_ccw.ps1).
    2. Rappelle la marche à suivre pour créer le token GitHub dédié (repo
       unique, permissions, expiration alignée — mêmes instructions
       qu'ajouter_projet_ccw.ps1), avec une PAUSE pour le faire.
    3. Appelle DIRECTEMENT mettre_a_jour_tokens_ccw.ps1 (pas de duplication de
       code) avec les paramètres déduits à l'étape 1 : saisie masquée des deux
       tokens, pose de AppEnvironmentExtra, redémarrage du service, vérification
       finale des logs. -CompteService est transmis tel quel (issue #860) pour
       que la ligne PATH reconstruite reste correcte — sans effet sur le compte
       RÉEL du service (ObjectName), posé par ajouter_projet_ccw.ps1 et jamais
       modifié ici.
    4. Résumé final clair reprenant le résultat de cette vérification.

  Retrait de ntfy, étape B (issue #988) : ce script ne demande plus
  TOPIC_NTFY (ni ne réécrit cette ligne du config) — un éventuel config
  encore pourvu d'une ligne TOPIC_NTFY (placeholder ou valeur héritée)
  n'est plus touché par ce script, dans un sens comme dans l'autre.

  Prérequis : le projet doit AVOIR ÉTÉ CRÉÉ au préalable par ajouter_projet_ccw.ps1
  (le clone, le config et le service doivent exister). Exécution en administrateur,
  sur le PC CCW (physique).

  Exemple concret (Scrabble) :
    powershell -ExecutionPolicy Bypass -File provisioning\windows\finaliser_projet_ccw.ps1 `
        -NomProjet Scrabble

  Non exécuté contre un PC CCW réel — test manuel par Alain.
#>

[CmdletBinding()]
param(
    # Nom du projet, tel que passé à ajouter_projet_ccw.ps1 (ex. Scrabble).
    # Demandé interactivement s'il n'est pas fourni. Sert à dériver le service,
    # le dossier et le config — aucune autre saisie de chemin n'est nécessaire.
    [string]$NomProjet,

    # Racine de travail dédiée à CCW côté invité (comme ajouter_projet_ccw.ps1).
    [string]$RepCCW = 'C:\CCW',

    # Compte Windows sous lequel tourne le service du projet (NSSM ObjectName) —
    # transmis à mettre_a_jour_tokens_ccw.ps1 pour reconstruire correctement la
    # ligne PATH (.local\bin / WindowsApps de CE compte, issue #860). Par
    # défaut, le compte qui lance CE script — correct tant que c'est le même
    # compte que celui passé à -CompteService lors de ajouter_projet_ccw.ps1
    # (cas normal, machine mono-utilisateur). À fournir explicitement sinon
    # (ou -ConserverLocalSystem avait été utilisé à la création : la valeur
    # par défaut reste alors correcte, voir ajouter_projet_ccw.ps1).
    [string]$CompteService = $env:USERNAME
)

$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest

# Helpers d'affichage (Info/Ok/Avert) et dérivation de chemins projet,
# communs aux scripts CCW locaux (issue #606).
Import-Module (Join-Path $PSScriptRoot 'ccw-commun.psm1') -Force
Set-PrefixeCcw 'finaliser'

# ---------------------------------------------------------------------------
# 1. Paramètre + DÉRIVATION des chemins (même logique qu'ajouter_projet_ccw.ps1)
#    puis VÉRIFICATION de leur existence.
# ---------------------------------------------------------------------------
if ([string]::IsNullOrWhiteSpace($NomProjet)) {
    $NomProjet = Read-Host 'Nom du projet à finaliser (ex. Scrabble)'
}
$NomProjet = $NomProjet.Trim()
if ([string]::IsNullOrWhiteSpace($NomProjet)) { throw 'Nom de projet vide — abandon.' }

$chemins    = Get-CheminsProjetCcw -NomProjet $NomProjet -RepCCW $RepCCW
$NomService = $chemins.NomService
$RepDepot   = $chemins.RepDepot
$NomConf    = $chemins.NomConf
$NomLog     = $chemins.NomLog
$CheminConf = $chemins.CheminConf

Info "Projet      : $NomProjet"
Info "Dossier     : $RepDepot"
Info "Service     : $NomService"
Info "Config      : $CheminConf"
Info "Log service : logs\$NomLog"
Write-Host ''

# Le projet doit exister (créé par ajouter_projet_ccw.ps1). Messages clairs
# sinon, renvoyant explicitement vers le script de création.
if (-not (Test-Path (Join-Path $RepDepot '.git'))) {
    Avert "Dossier « $RepDepot » absent (ou non cloné) : le projet « $NomProjet » n'a pas encore été créé."
    Avert 'Lance d''abord ajouter_projet_ccw.ps1 :'
    Avert "  powershell -File provisioning\windows\ajouter_projet_ccw.ps1 -NomProjet $NomProjet -Depot votre-compte-github/$NomProjet"
    exit 1
}
if (-not (Test-Path $CheminConf)) {
    Avert "Fichier config « $CheminConf » introuvable : le projet « $NomProjet » n'a pas été correctement créé."
    Avert 'Relance ajouter_projet_ccw.ps1 pour (re)générer le config :'
    Avert "  powershell -File provisioning\windows\ajouter_projet_ccw.ps1 -NomProjet $NomProjet -Depot votre-compte-github/$NomProjet"
    exit 1
}
if (-not (Get-Service -Name $NomService -ErrorAction SilentlyContinue)) {
    Avert "Service « $NomService » introuvable : le projet « $NomProjet » n'a pas été enregistré."
    Avert 'Relance ajouter_projet_ccw.ps1 pour (re)créer le service :'
    Avert "  powershell -File provisioning\windows\ajouter_projet_ccw.ps1 -NomProjet $NomProjet -Depot votre-compte-github/$NomProjet"
    exit 1
}

# ---------------------------------------------------------------------------
# 2. Rappel de création du token GitHub dédié + PAUSE.
#    Mêmes instructions qu'ajouter_projet_ccw.ps1 : repo unique, permissions,
#    expiration alignée. La pause laisse le temps de créer le token avant la
#    saisie masquée de l'étape 3.
# ---------------------------------------------------------------------------
Info 'AVANT de coller les tokens : crée le token GitHub fine-grained DÉDIÉ à ce projet'
Info '(GitHub → Settings → Developer settings → Fine-grained tokens) :'
Info "  • Repository access → votre-compte-github/$NomProjet UNIQUEMENT"
Info '  • Permissions : Issues = Read and write, Metadata = Read-only'
Info '  • Expiration : LA MÊME DATE que le token Bridge_Agent (≈ 2026-10-17,'
Info "    aligné sur l'éval Windows) — ne pas laisser dériver (cf. §16)."
Write-Host ''
Read-Host 'Ne colle RIEN ici : une fois le token créé et copié, appuie juste sur Entrée pour continuer (le collage se fera à l''étape suivante)' | Out-Null
Write-Host ''

# ---------------------------------------------------------------------------
# 3. Pose des tokens : on APPELLE directement mettre_a_jour_tokens_ccw.ps1
#    (aucune duplication de la logique de saisie masquée / AppEnvironmentExtra /
#    redémarrage / vérification). On lui passe les paramètres déduits à l'étape 1,
#    dont -NomLog pour qu'il vérifie le BON log de service (ccw-<nom>-service.log).
# ---------------------------------------------------------------------------
$scriptTokens = Join-Path $PSScriptRoot 'mettre_a_jour_tokens_ccw.ps1'
if (-not (Test-Path $scriptTokens)) {
    throw "Script attendu introuvable : $scriptTokens (doit être dans le même dossier)."
}

Info "Pose des tokens sur « $NomService » via mettre_a_jour_tokens_ccw.ps1…"
Write-Host ''
& $scriptTokens -NomService $NomService -RepDepot $RepDepot -NomLog $NomLog -CompteService $CompteService
# Le call operator '&' isole le exit du script appelé : il fixe $LASTEXITCODE
# et rend la main ici (0 = OK, 2 = à vérifier, 1 = abandon saisie).
$codeTokens = $LASTEXITCODE

# ---------------------------------------------------------------------------
# 4. Résumé final, à partir du code renvoyé par mettre_a_jour_tokens_ccw.ps1.
#    État du service (nssm status) affiché explicitement ici aussi (issue
#    #997, point 8) — mettre_a_jour_tokens_ccw.ps1 l'affiche déjà au fil de
#    son exécution ci-dessus, mais le reprendre dans CE résumé final le rend
#    visible sans avoir à remonter la sortie.
# ---------------------------------------------------------------------------
$statutServiceFinal = & nssm status $NomService 2>&1
Write-Host ''
Write-Host '======================================================================'
if ($codeTokens -eq 0) {
    Ok "Projet « $NomProjet » FINALISÉ : tokens posés,"
    Ok "service « $NomService » redémarré — aucune ligne ERROR dans les derniers logs."
    Ok "État du service (nssm status) : $statutServiceFinal"
} else {
    Avert "Projet « $NomProjet » : les tokens ont été appliqués, mais la"
    Avert "vérification finale n'est pas concluante (code $codeTokens de mettre_a_jour_tokens_ccw.ps1)."
    Avert "État du service (nssm status) : $statutServiceFinal"
    Avert 'Relis les dernières lignes de log affichées ci-dessus, ou :'
    Avert "  Get-Content (Join-Path $RepDepot 'logs\$NomLog') -Tail 30"
}
Write-Host '======================================================================'

exit $codeTokens
