<#
  ajouter_projet_ccw.ps1 — Instancier un NOUVEAU projet CCW sur le PC CCW (issue #170).

  Généralisation multi-projets de CCW, sur le modèle des watchers CCL côté
  Linux : chaque projet a son propre clone, son propre config et son propre
  service NSSM. Là où provisionner.ps1 met en place l'agent CCW lui-même
  (Git/gh/Python/NSSM/OpenSSL + Claude Code + service CCW-Watcher pour
  Bridge_Agent — sans dépendre de winget depuis l'issue #658), CE script
  ajoute un projet SUPPLÉMENTAIRE une fois l'outillage déjà installé :
  il ne réinstalle rien, il se contente de cloner, configurer et enregistrer un
  service dédié.

  Ce qu'il fait, pour un projet <NomProjet> (dépôt <owner/repo>) :
    1. clone le dépôt (lecture seule) dans C:\CCW\<NomProjet> — jamais de push,
       même prudence que Bridge_Agent ;
    2. complète .git\info\exclude du clone avec configs\ et logs\ (issue #813)
       — réglage LOCAL au clone, jamais versionné dans le dépôt du projet,
       qui masque les fichiers non suivis du service CCW (config, logs) pour
       que relecture_web (projet Relecture_Bridge) ne les signale pas comme
       « modifications non committées » et ne refuse pas la fusion sur ce
       clone ; seules les lignes manquantes sont ajoutées, sans doublon ni
       écrasement du contenu existant ;
    3. écrit configs\<nom>-ccw.conf (NOM=<nom>-ccw, DEPOT=<owner/repo>,
       LABEL=for-windows, REP_TRAVAIL / PERIMETRE = C:\CCW\<NomProjet>) ;
    4. enregistre un NOUVEAU service NSSM « CCW-Watcher-<NomProjet> » qui lance
       watcher.py --config configs\<nom>-ccw.conf au démarrage : SERVICE_AUTO_START,
       AppExit Default Restart (un vrai plantage relance le service) + AppExit 42
       Exit (retrofit CCW, issue #712) — le code de sortie 42 signale l'auto-
       extinction du watcher après 20 min d'inactivité (issues #199/#200) : dans ce
       cas précis, NSSM laisse le service ÉTEINT au lieu de le relancer aussitôt ; il
       est rallumé à la demande par la création ou la relance d'une issue
       `for-windows` (formulaire web, `issues_inbox/`, relance — voir §16 du DOC),
       jamais par une boucle de redémarrage NSSM. AppRestartDelay, logs\ccw-<nom>-
       service.log inchangés ;
    5. configure le COMPTE de service (NSSM ObjectName) — issue #860 : par défaut
       -CompteService (le compte qui lance ce script), mot de passe demandé en
       saisie masquée (Read-Host -AsSecureString, jamais affiché ni écrit dans un
       journal). -ConserverLocalSystem garde le comportement HISTORIQUE
       (LocalSystem, défaut de NSSM) — voir encadré ci-dessous.

  ┌─────────────────────────────────────────────────────────────────────────┐
  │ COMPTE DE SERVICE — Vibe/Mistral et le trousseau Windows (issue #860).  │
  │                                                                          │
  │ Constat réel (test Vibe sous Windows) : un service NSSM tournant sous   │
  │ LocalSystem (comportement par défaut de NSSM tant qu'ObjectName n'est   │
  │ pas posé — c'était le cas de TOUS les services créés par ce script      │
  │ avant #860) ne voit PAS le trousseau Windows (Credential Manager /      │
  │ DPAPI) du compte utilisateur : Vibe y range sa connexion (voir           │
  │ provisioning/vibe/README.md §3) et ne la retrouve pas sous un autre     │
  │ compte, y compris LocalSystem. Le service doit donc tourner sous le     │
  │ compte qui POSSÈDE ~\.vibe (ou ~\.claude pour Claude Code).             │
  │                                                                          │
  │ -ConserverLocalSystem : à utiliser pour NE PAS casser un service Claude  │
  │ déjà en place qui fonctionne sous LocalSystem — Claude Code n'a pas ce   │
  │ problème de trousseau, ses jetons étant posés en clair dans             │
  │ AppEnvironmentExtra par mettre_a_jour_tokens_ccw.ps1, jamais via un      │
  │ trousseau OS.                                                           │
  │                                                                          │
  │ Idempotent dans les deux cas : relancer ce script avec -CompteService   │
  │ sur un service jusqu'ici LocalSystem le RECONFIGURE sous ce compte (et  │
  │ inversement, relancer avec -ConserverLocalSystem le reconfigure en      │
  │ LocalSystem) — nssm install (étape de recréation) réinitialise toujours │
  │ ObjectName à LocalSystem par défaut, chaque exécution repose le compte  │
  │ voulu explicitement.                                                    │
  └─────────────────────────────────────────────────────────────────────────┘

  Idempotent : relançable sans dommage — le clone est mis à jour par pull, et le
  service existant est arrêté/supprimé avant recréation (même pattern que
  provisionner.ps1).

  IMPORTANT — token GitHub : ce script ne configure PAS AppEnvironmentExtra.
  Chaque service CCW a son PROPRE token fine-grained (limité à SON seul dépôt),
  et TOUS les tokens partagent la MÊME date d'expiration que le token
  Bridge_Agent (≈ mi-octobre 2026, aligné sur l'éval Windows — cf. §16). La
  finalisation (pose du token + redémarrage + vérif) se fait
  ENSUITE en UNE SEULE commande (issue #173, rappel affiché en fin de script) :
    powershell -File provisioning\windows\finaliser_projet_ccw.ps1 `
        -NomProjet <NomProjet>

  Prérequis : provisionner.ps1 déjà passé (Git, Python, NSSM installés).
  Exécution en administrateur, sur le PC CCW (physique).

  Exemple concret (Scrabble, dépôt public — aucun token requis pour le clone) :
    powershell -ExecutionPolicy Bypass -File provisioning\windows\ajouter_projet_ccw.ps1 `
        -NomProjet Scrabble -Depot votre-compte-github/Scrabble
#>

[CmdletBinding()]
param(
    # Nom du projet (sert au dossier C:\CCW\<NomProjet>, au nom de service
    # CCW-Watcher-<NomProjet> et, en minuscules, au préfixe du config/log).
    # Demandé interactivement s'il n'est pas fourni.
    [string]$NomProjet,

    # Dépôt GitHub au format owner/repo (ex. votre-compte-github/Scrabble).
    # Demandé interactivement s'il n'est pas fourni.
    [string]$Depot,

    # Racine de travail dédiée à CCW côté invité (comme provisionner.ps1).
    [string]$RepCCW = 'C:\CCW',

    # Compte Windows sous lequel le service tourne (NSSM ObjectName) — compte
    # qui LANCE ce script par défaut (issue #860 : doit être le compte qui
    # POSSÈDE ~\.vibe / ~\.claude, sans quoi l'agent ne retrouve pas sa
    # connexion dans le trousseau Windows sous un autre compte). Mot de passe
    # demandé en saisie masquée (Read-Host -AsSecureString), jamais affiché ni
    # écrit dans un journal. Sans effet si -ConserverLocalSystem est fourni.
    [string]$CompteService = $env:USERNAME,

    # Garde le comportement HISTORIQUE (LocalSystem, défaut de NSSM) au lieu
    # de poser -CompteService — à utiliser pour NE PAS casser un service
    # Claude déjà en place qui fonctionne sous LocalSystem (issue #860 :
    # Claude Code n'a pas le problème de trousseau qui affecte Vibe, ses
    # jetons étant posés en clair dans AppEnvironmentExtra, pas via un
    # trousseau OS — voir l'encadré en tête de fichier).
    [switch]$ConserverLocalSystem
)

$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest

# Helpers d'affichage (Info/Avert) et dérivation de chemins projet, communs
# aux scripts CCW locaux (issue #606) — ce script est l'exception : à la fois
# local (dans le clone git) et poussé seul par SCP (app/ccw.py), donc le
# module est copié à ses côtés dans les deux cas (même dossier : $PSScriptRoot).
Import-Module (Join-Path $PSScriptRoot 'ccw-commun.psm1') -Force
Set-PrefixeCcw 'ajouter-projet'

# Convertit un SecureString en texte brut le temps strictement nécessaire,
# puis libère immédiatement le buffer non managé (BSTR) — même fonction que
# provisionner.ps1 / mettre_a_jour_tokens_ccw.ps1 (dupliquée à l'identique :
# chaque script CCW reste volontairement autonome pour cette fonction, voir
# ccw-commun.psm1 en tête).
function ConvertFrom-SecureStringPlain([System.Security.SecureString]$secure) {
    $ptr = [System.Runtime.InteropServices.Marshal]::SecureStringToBSTR($secure)
    try {
        return [System.Runtime.InteropServices.Marshal]::PtrToStringBSTR($ptr)
    } finally {
        [System.Runtime.InteropServices.Marshal]::ZeroFreeBSTR($ptr)
    }
}

# ---------------------------------------------------------------------------
# 0. Paramètres (arguments ou prompt interactif) + validation minimale.
# ---------------------------------------------------------------------------
if ([string]::IsNullOrWhiteSpace($NomProjet)) {
    $NomProjet = Read-Host 'Nom du projet (ex. Scrabble)'
}
if ([string]::IsNullOrWhiteSpace($Depot)) {
    $Depot = Read-Host 'Dépôt GitHub au format owner/repo (ex. votre-compte-github/Scrabble)'
}

$NomProjet = $NomProjet.Trim()
$Depot     = $Depot.Trim()

if ([string]::IsNullOrWhiteSpace($NomProjet)) { throw 'Nom de projet vide — abandon.' }
if ($Depot -notmatch '^[^/\s]+/[^/\s]+$') {
    throw "Dépôt « $Depot » invalide : attendu au format owner/repo (ex. votre-compte-github/Scrabble)."
}

# nom en minuscules pour le préfixe du config et du log (cohérent avec les
# configs CCL : bridge_agent.conf, scrabble.conf…). Le NomProjet d'origine
# (casse conservée) sert au dossier et au nom de service, plus lisibles.
$nomMin      = $NomProjet.ToLowerInvariant()
$chemins     = Get-CheminsProjetCcw -NomProjet $NomProjet -RepCCW $RepCCW
$NomService  = $chemins.NomService
$RepDepot    = $chemins.RepDepot
$NomConf     = $chemins.NomConf
$NomLog      = $chemins.NomLog

Info "Projet      : $NomProjet"
Info "Dépôt       : $Depot"
Info "Dossier     : $RepDepot"
Info "Service     : $NomService"
Info "Config      : configs\$NomConf"
Info "Log service : logs\$NomLog"
if ($ConserverLocalSystem) {
    Info "Compte      : LocalSystem (-ConserverLocalSystem)"
} else {
    Info "Compte      : $CompteService (mot de passe demandé plus bas)"
}
Write-Host ''

# ---------------------------------------------------------------------------
# 1. Clone (lecture seule) du dépôt dans C:\CCW\<NomProjet>.
#    Comme Bridge_Agent : jamais de push. Un dépôt PUBLIC (ex. Scrabble) ne
#    demande aucune authentification pour le clone (seul l'accès en écriture
#    aux Issues nécessitera le token dédié posé plus tard).
# ---------------------------------------------------------------------------
if (-not (Get-Command git -ErrorAction SilentlyContinue)) {
    throw 'git introuvable dans le PATH — provisionner.ps1 doit avoir été exécuté au préalable.'
}
if (-not (Test-Path $RepCCW)) { New-Item -ItemType Directory -Path $RepCCW | Out-Null }

if (Test-Path (Join-Path $RepDepot '.git')) {
    Info "Dépôt déjà cloné — mise à jour (git pull --ff-only)…"
    git -C $RepDepot pull --ff-only
} else {
    Info "Clonage de $Depot dans $RepDepot…"
    git clone "https://github.com/$Depot.git" $RepDepot
}

# ---------------------------------------------------------------------------
# 2. Exclusions locales du clone (.git\info\exclude) — issue #813.
#    configs\ et logs\ contiennent les fichiers du service CCW (config,
#    logs), non suivis par git (comme Bridge_Agent) mais aussi non listés
#    dans le .gitignore DU PROJET (ex. Rummikub, Actualise) — sans cette
#    exclusion LOCALE au clone, relecture_web (projet Relecture_Bridge) les
#    voit comme « modifications non committées » et refuse la fusion sur ce
#    clone (constaté le 24/10/2026 sur C:\CCW\rummikub et C:\CCW\scrabble).
#    Réglage propre à CE clone : jamais versionné dans le dépôt du projet.
#    Idempotent : seules les lignes manquantes sont ajoutées, sans doublon
#    ni écrasement du contenu existant de .git\info\exclude.
# ---------------------------------------------------------------------------
$RepGitInfo = Join-Path $RepDepot '.git\info'
if (-not (Test-Path $RepGitInfo)) { New-Item -ItemType Directory -Path $RepGitInfo -Force | Out-Null }
$CheminExclude = Join-Path $RepGitInfo 'exclude'

$LignesRequisesExclude = @('configs/', 'logs/')
$LignesExistantesExclude = @()
if (Test-Path $CheminExclude) {
    $LignesExistantesExclude = @(Get-Content -Path $CheminExclude)
}
# @(...) : sous Set-StrictMode Latest, une pipeline Where-Object qui ne
# trouve AUCUNE correspondance renvoie $null (pas un tableau vide) — sans ce
# wrapping, « .Count » plante ensuite avec « The property 'Count' cannot be
# found » (même défaut que provisionner.ps1, issue #997 point 4), ici
# systématique dès que les deux exclusions sont déjà présentes (ex. relance
# du script sur un clone déjà configuré).
$LignesManquantesExclude = @($LignesRequisesExclude | Where-Object { $LignesExistantesExclude -notcontains $_ })
if ($LignesManquantesExclude.Count -gt 0) {
    Add-Content -Path $CheminExclude -Value $LignesManquantesExclude
    Info "Exclusions locales ajoutées à .git\info\exclude : $($LignesManquantesExclude -join ', ')"
} else {
    Info "Exclusions locales (configs/, logs/) déjà présentes dans .git\info\exclude."
}

# ---------------------------------------------------------------------------
# 3. Écriture de configs\<nom>-ccw.conf.
#    REP_TRAVAIL / PERIMETRE pointent vers le clone dédié C:\CCW\<NomProjet>
#    (chaque projet est isolé dans son propre dossier, comme les REP_TRAVAIL
#    distincts des watchers CCL).
# ---------------------------------------------------------------------------
$RepConfigs = Join-Path $RepDepot 'configs'
if (-not (Test-Path $RepConfigs)) { New-Item -ItemType Directory -Path $RepConfigs | Out-Null }
$CheminConf = Join-Path $RepConfigs $NomConf

# Retrait de ntfy, étape B (issue #988) : ce script ne demande ni n'écrit plus
# TOPIC_NTFY pour un NOUVEAU projet. Si le config existant en contient encore
# une ligne (placeholder OU valeur héritée d'avant ce retrait), on la reprend
# TELLE QUELLE dans le contenu régénéré ci-dessous — ni erreur, ni
# avertissement, ni modification de sa valeur : seule l'écriture ACTIVE du
# topic disparaît ici (le côté Python, étape C à suivre, décidera du retrait
# définitif de la ligne elle-même).
$LigneTopicHeritee = $null
if (Test-Path $CheminConf) {
    $contenuExistant = [System.IO.File]::ReadAllText($CheminConf)
    $m = [regex]::Match($contenuExistant, '(?m)^[ \t]*TOPIC_NTFY[ \t]*=.*$')
    if ($m.Success) { $LigneTopicHeritee = $m.Value }
}

$contenuConf = @"
# configs/$NomConf — Config du watcher CCW pour le projet $NomProjet.
# Généré par ajouter_projet_ccw.ps1 (multi-projets, issue #170). Format : CLE = valeur.

# ─── Requis ───────────────────────────────────────────────────────────────────
NOM         = $nomMin-ccw
DEPOT       = $Depot
LABEL       = for-windows
# REP_TRAVAIL : clone dédié du projet dans C:\CCW\$NomProjet.
REP_TRAVAIL = $RepDepot

# ─── Périmètre CCW (dossiers autorisés) ───────────────────────────────────────
PERIMETRE   = $RepDepot

# ─── Optionnels (défaut si commenté) ──────────────────────────────────────────
# INTERVALLE     = 10
# MAX_ESSAIS     = 3
# TIMEOUT_CLAUDE = 600
"@

if ($LigneTopicHeritee) {
    $contenuConf += "`n`n# ─── ntfy (hérité, retrait en cours — issue #988) ─────────────────────────────`n$LigneTopicHeritee"
}

Info "Écriture de $CheminConf…"
# UTF-8 sans BOM pour rester lisible par le parseur .conf de watcher.py.
[System.IO.File]::WriteAllText($CheminConf, $contenuConf, (New-Object System.Text.UTF8Encoding($false)))
if ($LigneTopicHeritee) {
    Info "Ligne TOPIC_NTFY héritée conservée telle quelle dans $CheminConf (plus écrite pour un nouveau projet)."
}

# ---------------------------------------------------------------------------
# 4. Service Windows dédié (NSSM) : CCW-Watcher-<NomProjet>.
#    Mêmes réglages que CCW-Watcher (provisionner.ps1) : démarrage au boot sans
#    session, redémarrage automatique sur échec, logs dédiés.
#
#    IMPORTANT — séparation outillage / projet (issue #179, suite #170) :
#    watcher.py est l'OUTILLAGE PARTAGÉ du bridge, présent UNIQUEMENT dans le
#    clone Bridge_Agent (C:\CCW\Bridge_Agent). Le clone du projet
#    (C:\CCW\<NomProjet>) ne contient QUE le code du projet + son config + ses
#    logs, PAS watcher.py. On doit donc référencer watcher.py par un CHEMIN
#    ABSOLU vers Bridge_Agent, et non relativement à AppDirectory : ce dernier
#    reste le dossier du projet ($RepDepot) pour que REP_TRAVAIL/PERIMETRE et le
#    chemin relatif du config (configs\<nom>-ccw.conf) se résolvent bien AU
#    PROJET. Seul watcher.py est absolu.
# ---------------------------------------------------------------------------
if (-not (Get-Command nssm -ErrorAction SilentlyContinue)) {
    throw 'nssm introuvable dans le PATH — provisionner.ps1 doit avoir été exécuté au préalable.'
}

# Get-Command stocké AVANT d'accéder à .Source (issue #997, point 4a — même
# défaut que provisionner.ps1) : sous Set-StrictMode Latest, accéder à
# « .Source » sur un résultat $null (Get-Command qui ne trouve rien) plante
# au lieu de renvoyer $null.
$cmdPython = Get-Command python -ErrorAction SilentlyContinue
$pythonExe = if ($cmdPython) { $cmdPython.Source } else { 'python' }

# Chemin ABSOLU vers le watcher partagé, dans le clone Bridge_Agent (jamais dans
# le clone du projet). Bridge_Agent doit avoir été provisionné au préalable
# (provisionner.ps1) — sans lui, aucun watcher à lancer.
$CheminWatcher = Join-Path $RepCCW 'Bridge_Agent\watcher.py'
if (-not (Test-Path $CheminWatcher)) {
    throw "watcher.py introuvable : « $CheminWatcher ». Le clone Bridge_Agent " +
          "(l'outillage partagé du bridge) doit avoir été mis en place au " +
          "préalable via provisionner.ps1. watcher.py n'existe PAS dans le " +
          "clone du projet ($RepDepot) — il est propre à Bridge_Agent."
}

$RepLogs = Join-Path $RepDepot 'logs'
if (-not (Test-Path $RepLogs)) { New-Item -ItemType Directory -Path $RepLogs | Out-Null }
$LogService = Join-Path $RepLogs $NomLog

# Idempotence : si le service existe déjà, l'arrêter puis le supprimer avant de
# le recréer (même pattern que provisionner.ps1 — script relançable sans erreur).
# Préservation des tokens déjà posés (issue #181, suite #170) : nssm remove efface
# AppEnvironmentExtra (les tokens posés via l'onglet CCW / finaliser_projet_ccw.ps1).
# Avant de supprimer un service existant, on lit sa valeur actuelle pour la
# réappliquer après recréation. Première création → rien à préserver.
$envExtra        = @()
$tokensPreserve  = $false
$svcExistant = Get-Service -Name $NomService -ErrorAction SilentlyContinue
if ($svcExistant) {
    Info "Service « $NomService » déjà présent — arrêt puis suppression avant recréation…"
    # Lire AppEnvironmentExtra AVANT le remove. nssm get renvoie chaque variable
    # KEY=valeur sur sa propre ligne ; on ne garde que les lignes non vides.
    $envExtra = @(nssm get $NomService AppEnvironmentExtra 2>$null |
                  ForEach-Object { $_.Trim() } |
                  Where-Object { $_ -ne '' })
    if ($envExtra.Count -gt 0) {
        $tokensPreserve = $true
        Info "Tokens existants détectés (AppEnvironmentExtra) — seront réappliqués après recréation."
    }
    nssm stop   $NomService | Out-Null
    nssm remove $NomService confirm | Out-Null
}

Info "Enregistrement du service Windows « $NomService » (NSSM)…"

nssm install $NomService $pythonExe "`"$CheminWatcher`" --config configs\$NomConf"
nssm set $NomService AppDirectory     $RepDepot
nssm set $NomService Start            SERVICE_AUTO_START
nssm set $NomService AppExit Default  Restart
# AppExit 42 Exit (retrofit CCW, issue #712, réglage validé en réel le
# 03/10/2026 sur CCW-Watcher-Rummikub/-Scrabble/-Actualise) : le code 42
# signale l'auto-extinction du watcher après inactivité (#199/#200), PAS un
# plantage — dans ce cas, NSSM laisse le service éteint au lieu de le
# relancer ; il est rallumé à la demande par une issue for-windows (§16 du
# DOC). Default Restart ci-dessus reste en place pour les vrais plantages.
nssm set $NomService AppExit 42       Exit
nssm set $NomService AppRestartDelay  5000
# Rediriger stdout/stderr du service vers un fichier de log dédié.
nssm set $NomService AppStdout        $LogService
nssm set $NomService AppStderr        $LogService

# Réappliquer les tokens préservés (AppEnvironmentExtra) lus avant le remove, pour
# que la relance n'efface pas les tokens déjà posés (issue #181).
#
# Réconciliation issue #658 / #659 (contradiction avec l'ancien fix #558) : le fix
# #558 (chaîne unique jointe par `n, ci-dessous jusqu'à #659) avait été appliqué
# par SEULE lecture du code, jamais reproduit sur nssm réel (cf. clôture #558 :
# l'étape « reproduire le bug » de la tâche n'a pas été faite) — et n'a jamais été
# testé avec une ligne PATH (qui contient des espaces, ex. « Program Files »),
# absente d'AppEnvironmentExtra à l'époque. #658 a lui constaté, sur ce PC fixe et
# cette version de nssm (2.24), qu'une chaîne unique jointe par `n ne pose PAS de
# ligne PATH effective, alors que des arguments SÉPARÉS (un par ligne) fonctionnent
# — y compris pour cette valeur à espaces, donc a fortiori pour des tokens qui n'en
# ont pas. C'est ce pattern (arguments séparés), déjà utilisé par
# mettre_a_jour_tokens_ccw.ps1 (post-#658), qui est retenu ici comme SEULE méthode
# dans tout le dépôt (voir aussi creer_projet_ccw_complet.ps1, aligné pareil).
#
# $envExtra peut contenir 0 à 3 lignes selon l'historique du service (PATH n'existe
# que depuis #658) : on retrouve PATH / GH_TOKEN / CLAUDE_CODE_OAUTH_TOKEN par clé
# plutôt que par position, puis on les repasse à nssm comme autant d'arguments
# distincts (pas de tableau splatté @-variable : nombre d'arguments fixé
# explicitement pour rester sans ambiguïté).
if ($tokensPreserve) {
    $parCle = @{}
    foreach ($ligne in $envExtra) {
        $idx = $ligne.IndexOf('=')
        if ($idx -gt 0) { $parCle[$ligne.Substring(0, $idx)] = $ligne }
    }
    $lignesAReappliquer = @('PATH', 'GH_TOKEN', 'CLAUDE_CODE_OAUTH_TOKEN') |
        Where-Object { $parCle.ContainsKey($_) } |
        ForEach-Object { $parCle[$_] }

    switch ($lignesAReappliquer.Count) {
        1 { nssm set $NomService AppEnvironmentExtra $lignesAReappliquer[0] | Out-Null }
        2 { nssm set $NomService AppEnvironmentExtra $lignesAReappliquer[0] $lignesAReappliquer[1] | Out-Null }
        3 { nssm set $NomService AppEnvironmentExtra $lignesAReappliquer[0] $lignesAReappliquer[1] $lignesAReappliquer[2] | Out-Null }
        default { Avert "Aucune ligne PATH/GH_TOKEN/CLAUDE_CODE_OAUTH_TOKEN reconnue parmi les valeurs préservées — rien réappliqué." }
    }
    if ($lignesAReappliquer.Count -gt 0) {
        Info "Tokens existants réappliqués (AppEnvironmentExtra préservé, $($lignesAReappliquer.Count) ligne(s)) — relance sans perte."
    }
}

# ---------------------------------------------------------------------------
# 4bis. Compte de service (NSSM ObjectName) — issue #860. Voir l'encadré
#       « COMPTE DE SERVICE » en tête de fichier pour le détail du constat
#       (Vibe/trousseau Windows) et la raison de -ConserverLocalSystem.
#
#       nssm install (étape 4 ci-dessus, à chaque création OU recréation)
#       remet toujours ObjectName à LocalSystem par défaut : ce bloc le
#       reconfigure explicitement à CHAQUE exécution de ce script, dans un
#       sens ou dans l'autre selon -ConserverLocalSystem — jamais d'état
#       résiduel d'une exécution précédente.
# ---------------------------------------------------------------------------
if ($ConserverLocalSystem) {
    Info "-ConserverLocalSystem fourni — ObjectName non modifié pour « $NomService » (LocalSystem)."
} else {
    Info "Mot de passe du compte « $CompteService » requis pour l'exécution du service « $NomService » :"
    $secMotDePasse   = Read-Host -AsSecureString "Mot de passe de $CompteService"
    $motDePassePlain = ConvertFrom-SecureStringPlain $secMotDePasse
    try {
        nssm set $NomService ObjectName ".\$CompteService" $motDePassePlain | Out-Null
    } finally {
        $motDePassePlain = $null
        [System.GC]::Collect()
    }
    Info "Service « $NomService » configuré pour tourner sous le compte « $CompteService »."
}

# Démarrer immédiatement (le service repartira ensuite seul à chaque boot).
# Il tournera mais restera inactif tant que le token n'est pas renseigné —
# c'est attendu.
nssm start $NomService | Out-Null

# ---------------------------------------------------------------------------
# 5. Droits de démarrage/arrêt sans élévation UAC (issue #717, persistance).
#    nssm remove + nssm install (étape 3 ci-dessus) efface tout réglage
#    sc.exe sdset posé précédemment — on le repose donc ICI systématiquement,
#    à chaque création OU recréation, pour que le compte courant n'ait jamais
#    besoin de relancer manuellement autoriser_demarrage_ccw.ps1 après un
#    ajout de projet (compte par défaut : celui qui lance CE script, voir
#    ccw-commun.psm1::Autoriser-DemarrageServiceCcw, issue #861).
# ---------------------------------------------------------------------------
try {
    Autoriser-DemarrageServiceCcw -NomService $NomService | Out-Null
    Info "Droits de démarrage/arrêt sans élévation posés pour « $NomService »."
} catch {
    Avert "Pose des droits de démarrage (sc.exe sdset) échouée pour « $NomService » : $($_.Exception.Message)"
}

# ---------------------------------------------------------------------------
# Fin — rappels des actions MANUELLES restantes (hors périmètre du script).
# ---------------------------------------------------------------------------
Info ''
Info "Projet « $NomProjet » ajouté : clone + config + service « $NomService »."
if ($ConserverLocalSystem) {
    Info "Compte de service : LocalSystem (-ConserverLocalSystem)."
} else {
    Info "Compte de service : $CompteService."
}
Info ''
Info 'RESTE UNE SEULE COMMANDE pour finaliser (le service ne travaillera pas avant) :'
Info "     powershell -File provisioning\windows\finaliser_projet_ccw.ps1 -NomProjet $NomProjet"
Info ''
Info 'Elle enchaîne : pause pour créer le token GitHub dédié, saisie + pose des'
Info 'deux tokens, redémarrage du service et vérification finale des logs.'
Info 'Rappel des réglages du token dédié à créer :'
Info "  • Repository access → $Depot UNIQUEMENT"
Info '  • Permissions : Issues = Read and write, Metadata = Read-only'
Info '  • Expiration : LA MÊME DATE que le token Bridge_Agent (≈ 2026-10-17,'
Info "    aligné sur l'éval Windows) — ne pas laisser dériver (cf. §16)."
Info ''
Info "Vérif : nssm status $NomService  /  Get-Service $NomService"
