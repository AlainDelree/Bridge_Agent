## 10 décembre 2026 — issue #997

Fiabilisation du provisionnement du PC fixe CCW, à partir des défauts
réellement constatés lors de la réinstallation du 09/12/2026 (Windows 11
IoT Enterprise LTSC Evaluation, compte local neuf, sans Visual C++) :
l'opération avait abouti, mais seulement après plusieurs contournements
manuels. Dix points corrigés dans `provisioning/windows/` et à la racine,
plus les apprentissages de la réinstallation reportés dans la documentation.

**`provisioning/windows/provisionner.ps1`** :
- OpenSSL n'est plus résolu via une URL figée (`Win64OpenSSL_Light-3_4_0.exe`,
  retirée du site de l'éditeur, HTTP 404) : `Resoudre-DerniereOpenSSL3x`
  interroge désormais le fichier JSON publié par Shining Light Productions
  (`slproweb/opensslhashes/win32_openssl_hashes.json`) et retient la
  dernière version de la série 3.x (Win64, variante Light, `.exe`) —
  volontairement pas la 4.x, une montée majeure devant rester un choix
  délibéré. Erreur explicite si la résolution échoue.
- Nouvelle fonction `Installer-VCRedist` : installe le Visual C++
  Redistributable x64 (`aka.ms/vs/17/release/vc_redist.x64.exe`) AVANT
  OpenSSL, idempotente, avec le même cache de téléchargement que les autres
  installeurs — lève à la racine le blocage de l'installeur OpenSSL
  (question invisible en session SSH sur un Windows vierge sans ce
  prérequis, 13 minutes constatées). Codes de sortie acceptés : 0, 3010,
  1638.
- Nouvelle fonction `Start-ProcessusAvecDelai` (`WaitForExit` borné,
  processus arrêté et erreur explicite au-delà du délai) : remplace tous
  les `Start-Process -Wait` nus pour Git, GitHub CLI, Python, le Visual
  C++ Redistributable et OpenSSL. Nouveaux paramètres
  `-DelaiTelechargementSecondes` / `-DelaiInstallateurSecondes` (300 s par
  défaut chacun), aussi appliqués aux téléchargements
  (`Invoke-WebRequest`/`Invoke-RestMethod -TimeoutSec`).
- Deux correctifs de mode strict (`Set-StrictMode -Version Latest`) qui
  faisaient planter le script sur un Windows vierge : la résolution du
  chemin de `python` (accès à `.Source` sur un `Get-Command` `$null` — en
  particulier en `-DryRun`, puisque rien n'est installé en simulation) et
  le comptage des entrées du PATH utilisateur lors de l'ajout de
  `.local\bin` (pipeline `Where-Object` sans correspondance renvoyant
  `$null`, pas un tableau vide). Même recherche menée sur les autres
  scripts de `provisioning/windows/*.ps1` et `ccw-commun.psm1` : une
  troisième occurrence du même défaut trouvée et corrigée dans
  `ajouter_projet_ccw.ps1` (voir plus bas) ; les autres usages de `.Count`
  du dépôt étaient déjà protégés par `@()` ou par un garde explicite.
- `UsoSvc` (Update Orchestrator Service) désactivé en plus de `wuauserv` :
  `wuauserv` seul repassait de `Disabled` à `Manual` après le premier
  redémarrage. État final des deux services repris dans le résumé de fin
  de script.
- `identite_locale.conf` écrit automatiquement s'il est absent
  (`COMPTE_GITHUB=…`, nouveau paramètre `-CompteGithub`, repli sur
  `gh api user` si déjà authentifié à cet instant) — sans ce fichier NI
  jeton déjà posé, le watcher refuse de démarrer (`[identite]` dans le
  log) ; état signalé dans le résumé final s'il reste absent.

**`provisioning/windows/configurer_ssh_ccw.ps1`** :
- La connexion réseau active est passée en catégorie **Privée** si elle
  est encore Publique (la règle pare-feu `OpenSSH-Server-In-TCP` n'est
  active que pour Privé/Domaine sur un Windows neuf) — ce réglage est de
  toute façon exigé plus tard pour `CCW_Share`.
- Accès Internet vérifié (`Test-NetConnection`) AVANT l'installation de la
  capacité `OpenSSH.Server` : message clair en cas d'échec au lieu du code
  `0x8024402c` incompréhensible.

**`provisioning/windows/ajouter_projet_ccw.ps1`** : mêmes deux correctifs
de mode strict que `provisionner.ps1` (résolution de `python`, comptage
des lignes manquantes de `.git\info\exclude` — ce dernier plantait
systématiquement sur une relance où les deux exclusions étaient déjà
présentes).

**`provisioning/windows/mettre_a_jour_tokens_ccw.ps1`** : la vérification
finale n'examine plus que les lignes de log écrites APRÈS le redémarrage
du service (position de fichier relevée juste avant `nssm restart`, avec
repli sur le fichier entier en cas de rotation pendant le redémarrage) —
avant, un message d'échec pouvait dater d'avant le redémarrage et être
ignoré, ou une ligne fraîche se perdre parmi les anciennes. Le message
`[identite] Impossible de déterminer le compte GitHub autorisé…`
(`sys.exit` de `watcher.py`, sans le mot `ERROR`) est désormais traité
comme une erreur. L'état du service (`nssm status`) est affiché
systématiquement en fin de script.

**`provisioning/windows/finaliser_projet_ccw.ps1`** : affiche aussi l'état
du service (`nssm status`) dans son résumé final (il appelle
`mettre_a_jour_tokens_ccw.ps1` pour la vérification des logs elle-même,
déjà corrigée ci-dessus).

**`creer_projet_ccw_complet.ps1`** : nouvelle fonction
`Lire-TokenAvecControle` — avertit dès la saisie (pas après les deux
jetons collés) quand la longueur ou le préfixe semble anormal (jetons
GitHub dédiés attendus avec le préfixe `github_pat_`), et propose de
ressaisir plutôt que de découvrir le problème via un 401 brut après coup.
Une erreur HTTP 401 malgré tout rencontrée sur l'un des deux tests de
jeton affiche désormais la commande de reprise exacte, limitée à l'étape
des tokens : `finaliser_projet_ccw.ps1 -NomProjet <nom>`.

**Documentation** (`provisioning/windows/REINSTALLATION_CCW.md` et
`REINSTALLATION_WINDOWS.md`) : apprentissages de la réinstallation du
09/12/2026 reportés sans récit — nécessité de formater (ou vider
`C:\CCW` manuellement) si l'installation Windows ne formate pas la
partition ; nom d'hôte requis par le montage CIFS du ThinkPad
(`/etc/fstab`, option `domain`) à restaurer avant le premier montage ;
ordre des opérations (SSH avant la désactivation de Windows Update) ;
`UsoSvc` nécessaire en plus de `wuauserv`, tâches planifiées
`UpdateOrchestrator` inutiles et refusées (« Access is denied ») ; réseau
en catégorie Privée avant de tester SSH ; environnement d'installation en
QWERTY ; ajout de l'export/réimport des tâches planifiées propres au PC
(ex. les deux tâches Rummikub) à la sauvegarde et à la restauration.

**Tests** : `tests/test_provisioning_fiabilise_997.py`, nouveau — analyse
statique (pas d'exécution PowerShell/nssm réelle, indisponible sous
Linux) couvrant les dix points : résolution dynamique d'OpenSSL,
installation du Visual C++ Redistributable avant OpenSSL, présence d'un
délai maximum, absence des deux anciens défauts de mode strict (avec
contrôle négatif), désactivation de `UsoSvc`, passage du réseau en
catégorie Privée, vérification de l'accès Internet avant la capacité SSH,
examen des seules lignes de log postérieures au redémarrage, traitement de
`[identite]` comme une erreur, affichage de `nssm status`, écriture
d'`identite_locale.conf`, contrôle des tokens à la saisie et interception
du 401. `tests/lancer_tous_les_tests.py` exécuté sur l'ensemble du dépôt :
152/155 fichiers réussis, les 3 échecs restants
(`test_arret_verdict_illisible_commits_777.py`,
`test_auto_extinction_217.py`, `test_coupure_reseau_952.py`) sont
préexistants, sans rapport avec cette issue (tests de minutage de
`watcher.py`, non touché ici).

### Ce qui reste à valider sur le PC Windows (CCL ne peut rien exécuter côté Windows)

- `provisioner.ps1 -DryRun` complet sur une machine réellement vierge,
  jusqu'au bout (c'est précisément le défaut du point 4 que ce `-DryRun`
  s'arrêtait avant la fin).
- Une vraie réinstallation (ou a minima un test en VM) pour confirmer :
  la résolution dynamique d'OpenSSL 3.x et son installation silencieuse ;
  que le Visual C++ Redistributable s'installe bien silencieusement et
  lève le blocage OpenSSL ; que les délais de `Start-ProcessusAvecDelai`
  n'interrompent pas une installation lente mais normale sur ce PC
  (ajuster `-DelaiInstallateurSecondes` si besoin) ; que `UsoSvc` reste
  bien désactivé après DEUX redémarrages.
- `configurer_ssh_ccw.ps1` sur une connexion réseau fraîchement classée
  Publique : vérifier le passage en Privée et l'accès SSH qui s'ensuit ;
  et sans accès Internet, vérifier le message d'erreur clair.
- `mettre_a_jour_tokens_ccw.ps1` / `finaliser_projet_ccw.ps1` : provoquer
  un refus `[identite]` réel (service neuf, sans `identite_locale.conf` ni
  jeton) et confirmer qu'il est bien signalé comme une erreur, avec
  `nssm status` affiché.
- `creer_projet_ccw_complet.ps1` : saisir un jeton volontairement tronqué
  pour vérifier l'avertissement et la proposition de ressaisie, puis un
  jeton invalide pour vérifier l'interception du 401 et le message de
  reprise.
- Confirmer que `identite_locale.conf` est bien créé par `provisionner.ps1`
  quand `-CompteGithub` est fourni, et que le résumé signale clairement son
  absence sinon.
