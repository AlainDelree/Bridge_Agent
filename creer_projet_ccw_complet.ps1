# creer_projet_ccw_complet.ps1
#
# Enchaine TOUTES les etapes mecaniques pour ajouter un projet CCW
# (issue #492) : clone + .conf + service NSSM + PATH correct des le depart
# (evite le piege rencontre avec Scrabble : services NSSM demarres au boot
# n'heritent pas du PATH utilisateur, notamment %USERPROFILE%\.local\bin
# ou vit claude.exe).
#
# Ne demande QUE ce qui ne peut pas etre automatise : les deux tokens.
# Le reste (nom, depot, dossiers, service) est deduit du nom de projet.
#
# Usage :
#   cd C:\CCW\Bridge_Agent
#   powershell -ExecutionPolicy Bypass -File creer_projet_ccw_complet.ps1 -NomProjet actualise -Depot votre-compte-github/Actualise
#
# Avant de lancer : cree le token GitHub dedie (repo unique, Issues=RW,
# Metadata=RO, expiration alignee ~2026-11-14 comme les tokens CCW recents)
# sur github.com/settings/tokens, et prepare `claude setup-token` en tete.

param(
    [Parameter(Mandatory=$true)][string]$NomProjet,
    [Parameter(Mandatory=$true)][string]$Depot
)

$ErrorActionPreference = "Stop"

# Helpers d'affichage (Info/Ok/Avert) et dérivation de chemins projet,
# communs aux scripts CCW locaux (issue #606).
Import-Module (Join-Path $PSScriptRoot 'provisioning\windows\ccw-commun.psm1') -Force
Set-PrefixeCcw 'creer-projet-complet'

$chemins      = Get-CheminsProjetCcw -NomProjet $NomProjet
$NomService   = $chemins.NomService
$RepTravail   = $chemins.RepDepot
$NomLog       = $chemins.NomLog
$CheminClaude = Join-Path $env:USERPROFILE ".local\bin"

# Convertit un SecureString en texte brut le temps strictement necessaire,
# puis libere immediatement le buffer non manage (BSTR) - le secret ne
# reste pas en memoire jusqu'au GC (meme pattern que
# provisioning\windows\mettre_a_jour_tokens_ccw.ps1).
function ConvertFrom-SecureStringPlain([System.Security.SecureString]$Secure) {
    $bstr = [System.Runtime.InteropServices.Marshal]::SecureStringToBSTR($Secure)
    try {
        return [System.Runtime.InteropServices.Marshal]::PtrToStringBSTR($bstr)
    } finally {
        [System.Runtime.InteropServices.Marshal]::ZeroFreeBSTR($bstr)
    }
}

# Lit un jeton en saisie masquee, en avertissant DES LA SAISIE (pas apres les
# DEUX saisies, comme avant) si sa longueur ou son prefixe semble anormal -
# issue #997, point 10. Cas reel du 09/12/2026 : un GH_TOKEN tronque a 49
# caracteres (au lieu de ~93) et un token Claude tronque a 68 (au lieu de
# ~108) n'avaient ete detectes qu'apres la saisie CONJOINTE des deux jetons,
# via un 401 HTTP brut puis l'arret du script. Propose desormais de ressaisir
# au lieu d'abandonner.
function Lire-TokenAvecControle {
    param(
        [Parameter(Mandatory=$true)][string]$Libelle,
        [Parameter(Mandatory=$true)][string]$Invite,
        [int]$LongueurMin = 20,
        [int]$LongueurMax = 300,
        [string]$PrefixeAttendu = $null
    )
    while ($true) {
        $secure = Read-Host $Invite -AsSecureString
        $brut   = ConvertFrom-SecureStringPlain $secure
        # Nettoyage anti-saut-de-ligne (piege Scrabble : un token affiche sur
        # 2 lignes visuellement par le terminal peut etre colle avec un vrai
        # retour a la ligne inclus -> "Invalid Authorization header value").
        $brut = $brut -replace "`r`n|`n|`r", ""

        Info "Longueur $Libelle saisie : $($brut.Length) caracteres"

        $anomalies = @()
        if ($brut.Length -lt $LongueurMin -or $brut.Length -gt $LongueurMax) {
            $anomalies += "longueur inhabituelle (attendu environ $LongueurMin-$LongueurMax caracteres) - un copier-coller tronque est probable"
        }
        if ($PrefixeAttendu -and -not $brut.StartsWith($PrefixeAttendu)) {
            $anomalies += "ne commence pas par '$PrefixeAttendu' (prefixe attendu pour un jeton dedie)"
        }
        if ($anomalies.Count -eq 0) { return $brut }

        Avert "$Libelle suspect : $($anomalies -join ' ; ')."
        $reponse = Read-Host "Ressaisir $Libelle ? (O = ressaisir / N = continuer quand meme avec cette valeur)"
        if ($reponse -notmatch '^[oOyY]') { return $brut }
    }
}

Info "Projet      : $NomProjet"
Info "Depot       : $Depot"
Info "Dossier     : $RepTravail"
Info "Service     : $NomService"
Write-Host ""

# --- Etape 1 : clone + .conf + service (scripts officiels existants) -------
# -ConserverLocalSystem (issue #860) : ce helper est specifique a Claude Code
# (etape 2 ci-dessous teste `claude --print` / `claude setup-token`, jamais
# Vibe) - garde le comportement HISTORIQUE (LocalSystem) pour ne pas ajouter
# une saisie de mot de passe inattendue a ce flux deja scripte. Pour un
# service qui doit tourner sous un compte nomme (ex. Vibe, trousseau
# Windows), appeler ajouter_projet_ccw.ps1 directement avec -CompteService.
Info "Etape 1/2 - ajouter_projet_ccw.ps1..."
powershell -ExecutionPolicy Bypass -File provisioning\windows\ajouter_projet_ccw.ps1 -NomProjet $NomProjet -Depot $Depot -ConserverLocalSystem

# --- Etape 2 : tokens + PATH correct (LA partie qui a pose probleme pour Scrabble) ---
# Retrait de ntfy, etape B (issue #988) : ce script ne demande/n'ecrit plus
# TOPIC_NTFY -- ajouter_projet_ccw.ps1 (etape 1 ci-dessus) laisse desormais
# le .conf sans cette ligne pour un nouveau projet.
Write-Host ""
Info "Etape 2/2 - Tokens et PATH"
Info "Cree le token GitHub dedie si pas deja fait :"
Info "  - Repository access -> $Depot UNIQUEMENT"
Info "  - Permissions : Issues = Read and write, Metadata = Read-only"
Info "  - Expiration : aligne-toi sur les tokens CCW recents (~2026-11-14)"
Write-Host ""
Read-Host "Appuie sur Entree une fois le token GitHub cree et copie (rien a taper ici)"

# Controle des la saisie (issue #997, point 10) : un jeton fine-grained
# GitHub dedie commence par "github_pat_" et compte environ 93 caracteres ;
# un token tronque a 49 caracteres (cas reel du 09/12/2026) est detecte ICI,
# avec proposition de ressaisir, au lieu d'abandonner apres un 401 brut.
$ghTokenPlain = Lire-TokenAvecControle -Libelle 'GH_TOKEN' -Invite 'Colle la valeur de GH_TOKEN' `
    -LongueurMin 70 -LongueurMax 260 -PrefixeAttendu 'github_pat_'

Write-Host ""
Info "Genere maintenant le token Claude Code :"
Info "  claude setup-token"
Info "(lance-le dans un AUTRE terminal si besoin, puis reviens ici)"
Write-Host ""
# Longueur attendue ~108 caracteres (cas reel du 09/12/2026 : tronque a 68) ;
# pas de prefixe fixe connu pour ce jeton, donc aucun -PrefixeAttendu ici.
$claudeTokenPlain = Lire-TokenAvecControle -Libelle 'CLAUDE_CODE_OAUTH_TOKEN' -Invite 'Colle la valeur de CLAUDE_CODE_OAUTH_TOKEN' `
    -LongueurMin 70 -LongueurMax 260

Write-Host ""
Info "Longueur GH_TOKEN : $($ghTokenPlain.Length) caracteres"
Info "Longueur CLAUDE_CODE_OAUTH_TOKEN : $($claudeTokenPlain.Length) caracteres"
if ($ghTokenPlain.Length -eq 0 -or $claudeTokenPlain.Length -eq 0) {
    Avert "ERREUR : un des deux tokens est vide (saisie ratee). Arret."
    exit 1
}

# Test des DEUX tokens en isolation AVANT de les appliquer au service (issue
# #492 bis : mieux vaut echouer ici, vite et clairement, que decouvrir un 401
# apres redemarrage du service en devinant depuis les logs).
Write-Host ""
Info "Test du GH_TOKEN sur $Depot ..."
$env:GH_TOKEN = $ghTokenPlain
$testGh = gh repo view $Depot 2>&1
if ($LASTEXITCODE -ne 0) {
    Avert "ERREUR : GH_TOKEN invalide ou mal scope sur $Depot"
    Write-Host $testGh
    if ($testGh -match '401') {
        # Interception explicite du 401 (issue #997, point 10) : reprise
        # SANS tout refaire, uniquement l'etape des tokens.
        Avert "Erreur HTTP 401 (jeton invalide, expire ou tronque). Reprends UNIQUEMENT l'etape des tokens, sans recreer le projet :"
        Avert "  .\provisioning\windows\finaliser_projet_ccw.ps1 -NomProjet $NomProjet"
    }
    Avert "Verifie le token sur github.com/settings/tokens (repository access, expiration) et relance."
    exit 1
}
Ok "GH_TOKEN OK."

Info "Test du CLAUDE_CODE_OAUTH_TOKEN..."
$env:CLAUDE_CODE_OAUTH_TOKEN = $claudeTokenPlain
$testClaude = claude --print "reponds juste OK" 2>&1
if ($LASTEXITCODE -ne 0) {
    Avert "ERREUR : CLAUDE_CODE_OAUTH_TOKEN invalide"
    Write-Host $testClaude
    if ($testClaude -match '401') {
        Avert "Erreur HTTP 401 (jeton invalide, expire ou tronque). Reprends UNIQUEMENT l'etape des tokens, sans recreer le projet :"
        Avert "  .\provisioning\windows\finaliser_projet_ccw.ps1 -NomProjet $NomProjet"
    }
    Avert "Regenere-le avec : claude setup-token"
    exit 1
}
Ok "CLAUDE_CODE_OAUTH_TOKEN OK."

# PATH complet + dossier claude.exe explicite (LE fix du probleme Scrabble :
# un service NSSM demarre au boot n'herite pas forcement du PATH utilisateur
# ou vit claude.exe sous %USERPROFILE%\.local\bin).
#
# Reconciliation issue #659 : une chaine UNIQUE jointe par `n (ci-dessous
# jusqu'a #659) ne pose PAS de ligne PATH effective sur nssm 2.24 (constate
# le 27/09/2026, issue #658) - PATH contient des espaces (ex. "Program
# Files"), contrairement aux tokens. Seule methode retenue dans tout le
# depot : chaque ligne comme argument nssm SEPARE (meme pattern que
# mettre_a_jour_tokens_ccw.ps1 et ajouter_projet_ccw.ps1).
$pathActuel = $env:PATH
$lignePath  = "PATH=$pathActuel;$CheminClaude"
$ligneGh    = "GH_TOKEN=$ghTokenPlain"
$ligneOauth = "CLAUDE_CODE_OAUTH_TOKEN=$claudeTokenPlain"

Write-Host ""
Info "Ecriture de AppEnvironmentExtra (avec PATH incluant $CheminClaude)..."
nssm set $NomService AppEnvironmentExtra $lignePath $ligneGh $ligneOauth | Out-Null

Info "Redemarrage du service $NomService ..."
nssm restart $NomService | Out-Null
Start-Sleep -Seconds 8

Write-Host ""
Info "Dernieres lignes de $RepTravail\logs\$NomLog :"
Write-Host "----------------------------------------------------------------------"
Get-Content "$RepTravail\logs\$NomLog" -Tail 10
Write-Host "----------------------------------------------------------------------"
Write-Host ""
Ok "Projet $NomProjet cree et finalise."
Info "Verif : nssm status $NomService  /  Get-Service $NomService"
Info "Si erreur 401 ci-dessus : le GH_TOKEN a probablement un espace ou saut de ligne parasite. Relance uniquement l etape des tokens en collant plus prudemment."
