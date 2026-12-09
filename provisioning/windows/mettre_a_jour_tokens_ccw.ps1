<#
.SYNOPSIS
    Met à jour les tokens (GH_TOKEN, CLAUDE_CODE_OAUTH_TOKEN) du service
    Windows CCW-Watcher, sans manipulation manuelle de chaîne PowerShell.

.DESCRIPTION
    À exécuter sur le PC CCW (physique) (issue #168). Renouvellement des tokens
    (alignés ~90 j, cf. issue d'expiration #167) :

    1. Récupère les deux valeurs SANS les passer en argument de commande :
       soit interactivement en SecureString (elles ne restent pas affichées en
       clair une fois collées), soit — avec -FichierTokens (issue #174) — en les
       lisant dans un fichier « clé=valeur » poussé par l'appelant. Ce second
       mode permet à l'onglet CCW (interface web, Linux) de poser les tokens à
       distance via SSH/SCP sans saisie manuelle sur le PC CCW.

       Issue #743 : UN SEUL des deux tokens peut être fourni (vide/absent du
       fichier accepté pour l'autre) — au moins un est requis. Le token omis
       est alors reconduit TEL QUEL depuis l'environnement ACTUEL du service
       (« nssm get <service> AppEnvironmentExtra », jamais affiché ni écrit
       sur disque en dehors de la mise à jour du service elle-même). Si cette
       lecture échoue ou que la variable y est absente, abandon SANS AUCUNE
       modification, avec un message clair demandant de fournir les deux
       tokens. Comportement inchangé quand les deux tokens sont fournis.

       Issue #744 : la sortie de « nssm get » n'est PAS du texte propre dans
       tous les contextes d'exécution — nssm écrit en UTF-16, parfois redécodé
       comme du texte 8 bits (un caractère NUL après chaque caractère, des
       lignes parasites d'un seul NUL entre variables). La lecture nettoie
       donc TOUS les NUL avant de redécouper en lignes, puis refuse de
       reconduire une valeur douteuse (vide, caractère de contrôle résiduel,
       variable en double ou absente) — abandon sans modification dans ce
       cas. Un jeton reconduit subit aussi un contrôle de longueur plausible
       avant écriture, et un contrôle de longueur après écriture/redémarrage
       (relecture, comparaison, jamais la valeur) — tout écart est signalé
       « à vérifier » dans le résumé final. Voir ARCHITECTURE.md §10.
    2. Reconstruit AppEnvironmentExtra comme TROIS lignes distinctes : PATH
       (machine + <CompteService>\.local\bin + WindowsApps), GH_TOKEN,
       CLAUDE_CODE_OAUTH_TOKEN — issue #658, point 1. AVANT cette issue, la
       ligne PATH posée par provisionner.ps1 lors du provisioning initial
       était PERDUE ici, puisque « nssm set … AppEnvironmentExtra » REMPLACE
       toute la valeur au lieu de l'étendre : un service recréé sans PATH ne
       voit alors ni claude.exe ni les autres exécutables per-user, même si
       la session interactive du même compte les trouve sans problème. Le
       PATH est donc reconstruit ICI À NEUF (pas préservé tel quel : il peut
       avoir changé depuis le provisioning, ex. nouvelle installation entre
       temps) plutôt qu'écrasé. ATTENTION séparateur : constaté le 27/09/2026
       — une chaîne UNIQUE avec des `n comme séparateur ENTRE les lignes ne
       fonctionne PAS avec « nssm set » ; chaque ligne doit être un argument
       SÉPARÉ (nssm set $Nom AppEnvironmentExtra $ligne1 $ligne2 $ligne3).
       Réconcilié avec l'ancien commentaire « BUG #558 » d'ajouter_projet_ccw.ps1
       par l'issue #659 : ce fix #558 avait été appliqué par seule lecture du
       code (jamais reproduit sur nssm réel, jamais testé avec une ligne PATH,
       absente d'AppEnvironmentExtra à l'époque) — les arguments séparés sont
       désormais la SEULE méthode dans tout le dépôt (ajouter_projet_ccw.ps1 et
       creer_projet_ccw_complet.ps1 alignés pareil).
    3. Applique via « nssm set CCW-Watcher AppEnvironmentExtra … » puis
       redémarre le service (« nssm restart CCW-Watcher »).
    4. Attend quelques secondes, puis affiche jusqu'aux 10 dernières lignes de
       logs\ccw-service.log pour confirmer immédiatement l'absence d'erreur
       d'authentification, sans avoir à retaper la commande. Issue #997,
       point 8 : seules les lignes ÉCRITES APRÈS le redémarrage sont
       examinées (position de fichier relevée juste avant « nssm restart »)
       — une ligne d'avant le redémarrage ne peut plus masquer une erreur
       toute fraîche derrière un faux « Tout semble OK ».
    5. Affiche l'état du service (« nssm status ») en fin de script (issue
       #997, point 8), systématiquement — pas seulement sur relance manuelle.
    6. Résumé final : OK si aucune ligne ERROR/« [identite] » (watcher.py
       refuse de démarrer sans COMPTE_GITHUB résolu, sys.exit SANS le mot
       ERROR — issue #997, point 8) dans les lignes postérieures au
       redémarrage, sinon invite à vérifier manuellement.

    Le token en clair n'est JAMAIS affiché à l'écran : il n'existe en clair
    qu'en mémoire, le temps de construire la chaîne, puis les buffers non
    managés (BSTR) sont libérés.

.NOTES
    Écrit côté CCL (Linux) — non exécuté contre un PC CCW réel. Test manuel
    par Alain au prochain renouvellement de token.
#>

[CmdletBinding()]
param(
    # Nom du service Windows géré par NSSM.
    [string]$NomService = 'CCW-Watcher',
    # Dépôt cloné sur le PC CCW (cf. provisionner.ps1, RepCCW\Bridge_Agent).
    [string]$RepDepot = 'C:\CCW\Bridge_Agent',
    # Nom du fichier de log du service, dans <RepDepot>\logs. Par défaut celui de
    # CCW-Watcher (mono-projet) ; pour un service multi-projets CCW-Watcher-<Nom>,
    # passer 'ccw-<nom>-service.log' (cf. ajouter_projet_ccw.ps1, issue #173).
    [string]$NomLog = 'ccw-service.log',
    # Mode NON interactif (issue #174) : chemin d'un fichier « clé=valeur » (UTF-8)
    # contenant les lignes GH_TOKEN=… et CLAUDE_CODE_OAUTH_TOKEN=…. Quand ce
    # paramètre est fourni, les valeurs sont LUES depuis ce fichier au lieu d'être
    # demandées interactivement (Read-Host) — c'est ce qui permet de piloter la
    # pose des tokens à distance depuis l'onglet CCW de l'interface web (Linux)
    # sans jamais passer les secrets en argument de ligne de commande. Le fichier
    # est fourni par l'appelant (poussé via scp, permissions
    # restreintes) et supprimé par lui ; ce script ne l'écrit ni ne le supprime.
    [string]$FichierTokens = '',
    # Secondes d'attente avant lecture des logs (laisser le watcher démarrer).
    [int]$DelaiSecondes = 6,
    # Nombre de lignes de log à afficher pour confirmation.
    [int]$NbLignesLog = 10,
    # Compte Windows sous lequel tourne le service (NSSM ObjectName) — même
    # défaut que provisionner.ps1/ajouter_projet_ccw.ps1 : le compte qui lance
    # CE script (issue #860, ne convient à aucune machine en particulier,
    # contrairement à l'ancien défaut codé en dur 'AlainW'). Utilisé pour
    # reconstruire la ligne PATH de AppEnvironmentExtra (issue #658, point 1) :
    # .local\bin et WindowsApps du compte de service, sans lesquels le service
    # ne verrait ni claude.exe ni les autres exécutables per-user. Correct tant
    # que ce script tourne sous le MÊME compte que celui réellement posé en
    # ObjectName (cas normal — ajouter_projet_ccw.ps1/provisionner.ps1
    # utilisent le même défaut) ; sinon, le fournir explicitement.
    [string]$CompteService = $env:USERNAME
)

$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest

function Info($msg)  { Write-Host "[tokens] $msg" -ForegroundColor Cyan }
function Ok($msg)    { Write-Host "[tokens] $msg" -ForegroundColor Green }
function Avert($msg) { Write-Host "[tokens] AVERTISSEMENT : $msg" -ForegroundColor Yellow }

# Convertit un SecureString en texte brut le temps strictement nécessaire,
# puis libère immédiatement le buffer non managé (BSTR).
function ConvertFrom-SecureStringPlain([System.Security.SecureString]$secure) {
    $ptr = [System.Runtime.InteropServices.Marshal]::SecureStringToBSTR($secure)
    try {
        return [System.Runtime.InteropServices.Marshal]::PtrToStringBSTR($ptr)
    } finally {
        [System.Runtime.InteropServices.Marshal]::ZeroFreeBSTR($ptr)
    }
}

# Lit une valeur « CLE=valeur » dans un fichier clé=valeur (mode non interactif,
# issue #174). Renvoie la valeur brute (tout ce qui suit le premier « = », sans
# rognage des espaces internes ; seuls le CR/LF de fin sont retirés). Renvoie
# $null si la clé est absente. La valeur n'est jamais affichée.
function Lire-ValeurFichier([string]$chemin, [string]$cle) {
    foreach ($ligne in [System.IO.File]::ReadAllLines($chemin)) {
        $idx = $ligne.IndexOf('=')
        if ($idx -lt 1) { continue }
        if ($ligne.Substring(0, $idx).Trim() -eq $cle) {
            return $ligne.Substring($idx + 1).TrimEnd("`r", "`n")
        }
    }
    return $null
}

# Bornes de plausibilité pour la longueur d'un jeton RECONDUIT (issue #744,
# point 3) — net de sécurité grossier contre une troncature/duplication
# passée inaperçue après nettoyage, PAS une validation de format : les deux
# jetons réels ont des longueurs très différentes (GH_TOKEN classique ~40
# caractères, fin granularité plus long ; CLAUDE_CODE_OAUTH_TOKEN souvent
# nettement plus long encore). Jamais la valeur elle-même dans un message —
# seule cette longueur peut y figurer.
$script:LongueurJetonMin = 20
$script:LongueurJetonMax = 4096

# Nettoie la sortie BRUTE de « nssm get <service> AppEnvironmentExtra »
# (issue #744) : un essai réel (service CCW-Watcher-Scrabble) a montré que
# cette sortie n'est PAS du texte propre — nssm écrit en UTF-16, mais la
# console qui l'exécute (notamment lancée à distance, où le décodage peut
# différer de la session interactive) la redécode parfois comme du texte 8
# bits. Il en résulte un caractère NUL (code 0) après CHAQUE caractère
# ORIGINAL, plus des lignes parasites d'un seul NUL entre les variables (le
# CR et le LF UTF-16 découpés séparément). On NE FAIT PLUS confiance au
# découpage en lignes déjà effectué par PowerShell en capturant `$lignes` :
# on rejoint tout, on retire TOUS les NUL (peu importe leur position), PUIS
# on redécoupe proprement, on coupe les espaces, et on ignore les lignes
# vides. Fonctionne aussi bien sur une sortie déjà propre (sans aucun NUL).
function ConvertTo-LignesEnvironnementPropres([string[]]$sortieBrute) {
    $texte = ($sortieBrute -join "`n").Replace([string][char]0, '')
    return @($texte -split "`r`n|`r|`n" | ForEach-Object { $_.Trim() } | Where-Object { $_ -ne '' })
}

# Extrait la valeur de `$cle` dans des lignes déjà nettoyées
# (ConvertTo-LignesEnvironnementPropres), en découpant chaque ligne sur le
# PREMIER signe égal seulement. Ne reconduit JAMAIS une valeur douteuse
# (issue #744, point 2) : refuse — $null, `$raison` renseignée — si la clé
# est absente, présente EN DOUBLE, ou si la valeur trouvée est vide ou
# contient encore un caractère de contrôle (NUL résiduel ou autre). `$raison`
# ne documente que la NATURE du refus, jamais la valeur.
function Extraire-ValeurEnvironnementPropre([string[]]$lignesPropres, [string]$cle, [ref]$raison) {
    $trouvees = @()
    foreach ($ligne in $lignesPropres) {
        $idx = $ligne.IndexOf('=')
        if ($idx -lt 1) { continue }
        if ($ligne.Substring(0, $idx).Trim() -eq $cle) {
            $trouvees += $ligne.Substring($idx + 1)
        }
    }
    if ($trouvees.Count -eq 0) { $raison.Value = 'absente de l''environnement du service'; return $null }
    if ($trouvees.Count -gt 1) { $raison.Value = "présente $($trouvees.Count) fois dans l'environnement du service"; return $null }
    $valeur = $trouvees[0]
    if ([string]::IsNullOrEmpty($valeur)) { $raison.Value = 'valeur vide après nettoyage'; return $null }
    if ($valeur -match '[\x00-\x1f]') { $raison.Value = 'caractère de contrôle résiduel après nettoyage'; return $null }
    $raison.Value = $null
    return $valeur
}

# Lit la valeur ACTUELLE de `$cle` dans AppEnvironmentExtra du service, via
# « nssm get » (issue #743 — permet de reconduire un token non fourni sans
# effacer l'autre, puisque « nssm set » REMPLACE toute la valeur), avec la
# lecture robuste ci-dessus (issue #744). $null si la lecture échoue
# (service/nssm indisponible), que la variable est absente, en double, ou
# que sa valeur est douteuse après nettoyage (`$raison` renseignée dans tous
# les cas de refus). La valeur n'est NI affichée NI écrite sur disque — elle
# ne sort jamais de cette fonction/de l'appelant direct qui la réinjecte dans
# AppEnvironmentExtra.
function Lire-EnvironnementActuelService([string]$nomService, [string]$cle, [ref]$raison) {
    $sortieBrute = & nssm get $nomService AppEnvironmentExtra 2>$null
    if ($LASTEXITCODE -ne 0 -or -not $sortieBrute) { $raison.Value = 'lecture nssm impossible'; return $null }
    $lignesPropres = ConvertTo-LignesEnvironnementPropres $sortieBrute
    return Extraire-ValeurEnvironnementPropre $lignesPropres $cle $raison
}

# ---------------------------------------------------------------------------
# 0. Vérifications préalables.
# ---------------------------------------------------------------------------
if (-not (Get-Command nssm -ErrorAction SilentlyContinue)) {
    Avert "Commande « nssm » introuvable dans le PATH. Ce script doit tourner sur le PC CCW (NSSM installé par provisionner.ps1)."
    exit 1
}
if (-not (Get-Service -Name $NomService -ErrorAction SilentlyContinue)) {
    Avert "Service « $NomService » introuvable. Provisioning effectué ? (voir provisionner.ps1)."
    exit 1
}

$LogService = Join-Path $RepDepot (Join-Path 'logs' $NomLog)

# ---------------------------------------------------------------------------
# 1. Récupération des deux valeurs.
#    Deux sources possibles, JAMAIS en argument de ligne de commande :
#      • interactif (défaut) : Read-Host -AsSecureString (jamais affiché) ;
#      • non interactif (-FichierTokens) : lecture d'un fichier clé=valeur
#        poussé par l'appelant (onglet CCW, issue #174). Utile pour piloter la
#        pose des tokens à distance sans saisie manuelle sur le PC CCW.
# ---------------------------------------------------------------------------
if ([string]::IsNullOrWhiteSpace($FichierTokens)) {
    Info 'Renouvellement des tokens du service CCW-Watcher.'
    Info 'Colle chaque valeur quand demandé (elle ne restera pas affichée en clair).'
    Write-Host ''

    $secGh    = Read-Host -AsSecureString 'Collez la valeur de GH_TOKEN (depuis Bitwarden) '
    $secOauth = Read-Host -AsSecureString 'Collez la valeur de CLAUDE_CODE_OAUTH_TOKEN (depuis Bitwarden) '

    $gh    = ConvertFrom-SecureStringPlain $secGh
    $oauth = ConvertFrom-SecureStringPlain $secOauth
} else {
    if (-not (Test-Path $FichierTokens)) {
        Avert "Fichier de tokens introuvable : $FichierTokens — abandon."
        exit 1
    }
    Info 'Lecture des tokens depuis le fichier fourni (mode non interactif)…'
    $gh    = Lire-ValeurFichier $FichierTokens 'GH_TOKEN'
    $oauth = Lire-ValeurFichier $FichierTokens 'CLAUDE_CODE_OAUTH_TOKEN'
}

# ---------------------------------------------------------------------------
# 2. Résolution des DEUX valeurs : au moins une doit être fournie (issue
#    #743). Celle qui est vide/absente est reconduite depuis l'environnement
#    ACTUEL du service (Lire-EnvironnementActuelService, ci-dessus) — jamais
#    affichée ni écrite sur disque. Si elle y est introuvable (service neuf,
#    lecture impossible), abandon SANS AUCUNE modification : au moins un
#    jeton composé reste requis dans ce cas précis, message clair.
# ---------------------------------------------------------------------------
if ([string]::IsNullOrWhiteSpace($gh) -and [string]::IsNullOrWhiteSpace($oauth)) {
    Avert 'Aucun jeton fourni — abandon, aucun changement appliqué. Fournissez au moins GH_TOKEN ou CLAUDE_CODE_OAUTH_TOKEN.'
    exit 1
}
if ([string]::IsNullOrWhiteSpace($gh)) {
    Info 'GH_TOKEN non fourni — lecture de sa valeur actuelle sur le service…'
    $raisonGh = $null
    $gh = Lire-EnvironnementActuelService $NomService 'GH_TOKEN' ([ref]$raisonGh)
    if ([string]::IsNullOrWhiteSpace($gh)) {
        Avert "GH_TOKEN non fourni et introuvable (ou douteux : $raisonGh) dans l'environnement actuel du service « $NomService » — abandon, aucun changement appliqué. Fournissez les deux tokens."
        exit 1
    }
    # Contrôle de cohérence AVANT écriture (issue #744, point 3) — jamais la
    # valeur, seule sa longueur peut figurer dans le message.
    if ($gh.Length -lt $script:LongueurJetonMin -or $gh.Length -gt $script:LongueurJetonMax) {
        Avert "GH_TOKEN reconduit a une longueur implausible ($($gh.Length) caractères) — abandon, aucun changement appliqué."
        exit 1
    }
}
if ([string]::IsNullOrWhiteSpace($oauth)) {
    Info 'CLAUDE_CODE_OAUTH_TOKEN non fourni — lecture de sa valeur actuelle sur le service…'
    $raisonOauth = $null
    $oauth = Lire-EnvironnementActuelService $NomService 'CLAUDE_CODE_OAUTH_TOKEN' ([ref]$raisonOauth)
    if ([string]::IsNullOrWhiteSpace($oauth)) {
        Avert "CLAUDE_CODE_OAUTH_TOKEN non fourni et introuvable (ou douteux : $raisonOauth) dans l'environnement actuel du service « $NomService » — abandon, aucun changement appliqué. Fournissez les deux tokens."
        exit 1
    }
    if ($oauth.Length -lt $script:LongueurJetonMin -or $oauth.Length -gt $script:LongueurJetonMax) {
        Avert "CLAUDE_CODE_OAUTH_TOKEN reconduit a une longueur implausible ($($oauth.Length) caractères) — abandon, aucun changement appliqué."
        exit 1
    }
}

# ---------------------------------------------------------------------------
# 3. Construction des TROIS lignes de AppEnvironmentExtra (PATH, GH_TOKEN,
#    CLAUDE_CODE_OAUTH_TOKEN) — issue #658, point 1.
#
#    PATH reconstruit À NEUF (pas préservé depuis l'ancienne valeur) : « nssm
#    set … AppEnvironmentExtra » REMPLACE toute la valeur au lieu de
#    l'étendre, donc sans cette ligne le service perdrait tout accès à
#    claude.exe et aux autres exécutables per-user — constaté le 27/09/2026.
#
#    Chaque ligne est un argument SÉPARÉ passé à « nssm set » (voir plus bas) :
#    une chaîne UNIQUE avec des `n comme séparateur ne fonctionne PAS
#    (constaté le 27/09/2026 — contredit le commentaire « BUG #558 »
#    d'ajouter_projet_ccw.ps1, à réconcilier séparément si confirmé plus
#    largement). On travaille en clair le strict minimum, sans jamais
#    afficher les valeurs.
# ---------------------------------------------------------------------------

$cheminLocalBin = "C:\Users\$CompteService\.local\bin"
$cheminWindowsApps = "C:\Users\$CompteService\AppData\Local\Microsoft\WindowsApps"
$pathMachine = [System.Environment]::GetEnvironmentVariable('Path', 'Machine')
$lignePath  = "PATH=$pathMachine;$cheminLocalBin;$cheminWindowsApps"
$ligneGh    = "GH_TOKEN=$gh"
$ligneOauth = "CLAUDE_CODE_OAUTH_TOKEN=$oauth"

# Longueurs de ce qui va être ÉCRIT, retenues pour le contrôle après
# redémarrage (issue #744, point 4) — jamais les valeurs elles-mêmes.
$longueurGhEcrite    = $gh.Length
$longueurOauthEcrite = $oauth.Length

# ---------------------------------------------------------------------------
# 4. Application via NSSM puis redémarrage du service.
#
#    Taille du log relevée AVANT le redémarrage (issue #997, point 8) : les
#    étapes 5/6 ci-dessous ne doivent examiner que ce qui est ÉCRIT APRÈS ce
#    redémarrage, jamais des lignes antérieures (un faux « Tout semble OK »
#    a déjà été rendu alors que le watcher refusait de démarrer avec un
#    message « [identite] Impossible de déterminer… » resté hors des 10
#    dernières lignes examinées jusqu'ici, datées d'avant ce redémarrage).
# ---------------------------------------------------------------------------
$tailleLogAvantRedemarrage = 0
if (Test-Path $LogService) { $tailleLogAvantRedemarrage = (Get-Item $LogService).Length }

try {
    Info "Écriture de AppEnvironmentExtra sur « $NomService » (PATH + GH_TOKEN + CLAUDE_CODE_OAUTH_TOKEN)…"
    nssm set $NomService AppEnvironmentExtra $lignePath $ligneGh $ligneOauth | Out-Null

    Info "Redémarrage du service « $NomService »…"
    nssm restart $NomService | Out-Null
} finally {
    # Effacer les copies en clair de la mémoire dès que possible.
    $gh = $null; $oauth = $null; $lignePath = $null; $ligneGh = $null; $ligneOauth = $null
    [System.GC]::Collect()
}

# ---------------------------------------------------------------------------
# 4bis. Contrôle APRÈS écriture et redémarrage (issue #744, point 4) : relit
#       l'environnement du service avec la même lecture robuste, et compare
#       la LONGUEUR de chaque jeton à ce qui a été écrit. Un écart (longueur
#       différente, lecture impossible) est signalé « à vérifier » dans le
#       résumé final — jamais de valeur affichée, seules des longueurs.
# ---------------------------------------------------------------------------
$raisonVerifGh = $null
$ghRelu = Lire-EnvironnementActuelService $NomService 'GH_TOKEN' ([ref]$raisonVerifGh)
$aVerifierLongueur = $false
if ($null -eq $ghRelu -or $ghRelu.Length -ne $longueurGhEcrite) {
    $aVerifierLongueur = $true
    Avert "GH_TOKEN : longueur relue après redémarrage ne correspond pas à ce qui a été écrit (à vérifier)."
}
$raisonVerifOauth = $null
$oauthRelu = Lire-EnvironnementActuelService $NomService 'CLAUDE_CODE_OAUTH_TOKEN' ([ref]$raisonVerifOauth)
if ($null -eq $oauthRelu -or $oauthRelu.Length -ne $longueurOauthEcrite) {
    $aVerifierLongueur = $true
    Avert "CLAUDE_CODE_OAUTH_TOKEN : longueur relue après redémarrage ne correspond pas à ce qui a été écrit (à vérifier)."
}
$ghRelu = $null; $oauthRelu = $null

# ---------------------------------------------------------------------------
# 5. Attente puis affichage des lignes de log ÉCRITES DEPUIS le redémarrage
#    (issue #997, point 8 — voir commentaire de la section 4). Lecture par
#    position de fichier (pas par date/heure, pas de dépendance au format du
#    log) : seul ce qui a été ajouté APRÈS $tailleLogAvantRedemarrage est
#    retenu. Si le fichier est plus COURT qu'avant (rotation du log pendant
#    le redémarrage, cf. JournalRotatifDate de watcher.py), on relit tout le
#    fichier courant par repli — il est alors entièrement postérieur au
#    redémarrage.
# ---------------------------------------------------------------------------
Info "Attente de $DelaiSecondes s (démarrage du watcher)…"
Start-Sleep -Seconds $DelaiSecondes

$lignesDepuisRedemarrage = @()
if (Test-Path $LogService) {
    $tailleActuelle = (Get-Item $LogService).Length
    if ($tailleActuelle -ge $tailleLogAvantRedemarrage) {
        $positionDepart = $tailleLogAvantRedemarrage
    } else {
        # Rotation pendant le redémarrage : tout le fichier courant est postérieur.
        $positionDepart = 0
    }
    $flux = [System.IO.File]::Open($LogService, [System.IO.FileMode]::Open, [System.IO.FileAccess]::Read, [System.IO.FileShare]::ReadWrite)
    try {
        $flux.Seek($positionDepart, [System.IO.SeekOrigin]::Begin) | Out-Null
        $lecteur = New-Object System.IO.StreamReader($flux, [System.Text.Encoding]::UTF8)
        $contenuNouveau = $lecteur.ReadToEnd()
    } finally {
        $flux.Dispose()
    }
    $lignesDepuisRedemarrage = @($contenuNouveau -split "`r`n|`r|`n" | Where-Object { $_ -ne '' })
}

Write-Host ''
Info "Lignes de $LogService écrites depuis le redémarrage (jusqu'aux $NbLignesLog dernières affichées) :"
Write-Host '----------------------------------------------------------------------'
if ($lignesDepuisRedemarrage.Count -gt 0) {
    $lignesDepuisRedemarrage | Select-Object -Last $NbLignesLog | ForEach-Object { Write-Host $_ }
} elseif (Test-Path $LogService) {
    Write-Host '(aucune nouvelle ligne depuis le redémarrage)'
} else {
    Avert "Fichier de log introuvable : $LogService"
}
Write-Host '----------------------------------------------------------------------'
Write-Host ''

# ---------------------------------------------------------------------------
# 5bis. État du service (issue #997, point 8) — affiché systématiquement en
#       fin de script, pas seulement sur demande manuelle.
# ---------------------------------------------------------------------------
$statutService = & nssm status $NomService 2>&1
Info "État du service « $NomService » (nssm status) : $statutService"

# ---------------------------------------------------------------------------
# 6. Résumé : OK si aucune ligne ERROR/[identite] dans les lignes examinées
#    (TOUTES celles écrites depuis le redémarrage, pas seulement les
#    $NbLignesLog affichées) ET que le contrôle de longueur post-redémarrage
#    (4bis) n'a rien signalé.
#
#    [identite] traité comme une erreur (issue #997, point 8) : le watcher
#    refuse de démarrer avec un message « [identite] Impossible de
#    déterminer le compte GitHub autorisé… » (sys.exit, sans le mot ERROR —
#    voir watcher.py::verifier_identite_demarrage) quand identite_locale.conf
#    est absent et qu'aucun compte `gh` n'est connecté (voir aussi point 9).
# ---------------------------------------------------------------------------
$erreurs = @($lignesDepuisRedemarrage | Where-Object { $_ -match 'ERROR|Bad credentials|\[identite\]' })

if (-not (Test-Path $LogService)) {
    Avert "Impossible de confirmer : log absent. Vérifie manuellement (état relevé ci-dessus : $statutService)."
    exit 2
} elseif ($erreurs.Count -gt 0) {
    Avert "$($erreurs.Count) ligne(s) suspecte(s) (ERROR / Bad credentials / [identite]) depuis le redémarrage."
    Avert "À VÉRIFIER MANUELLEMENT : valeurs de tokens, séparateur, état du service (nssm status : $statutService)."
    exit 2
} elseif ($aVerifierLongueur) {
    Avert "À VÉRIFIER MANUELLEMENT : longueur d'un jeton relu après redémarrage différente de ce qui a été écrit (nssm status : $statutService)."
    exit 2
} else {
    Ok "Tokens mis à jour et service redémarré — aucune ligne ERROR/[identite] depuis le redémarrage."
    Ok "Tout semble OK (nssm status : $statutService). Un doute ? Relis le log ci-dessus ou : Get-Content logs\ccw-service.log -Tail 30"
    exit 0
}
