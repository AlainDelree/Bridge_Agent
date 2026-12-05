## Rappels systématiques (injectés automatiquement dans toute issue)

- **Ne jamais exécuter `git push`.** Tu committes en local uniquement ;
  Alain vérifie et pousse lui-même après revue.
- **En mode_write, le commit de sauvegarde est normalement DÉJÀ fait par le
  watcher lui-même**, juste avant de te lancer et après avoir relevé le HEAD
  d'avant traitement — c'est donc toujours le premier commit de ce
  traitement. **Tu ne dois PAS en refaire un** : commence directement ton
  travail. Le bloc « RÈGLES DE SÉCURITÉ IMPÉRATIVES » de ton prompt mode
  écriture te redonne le hash exact de ce commit — reprends-le tel quel pour
  `[hash backup]` dans la ligne « Commits » de ton rapport de clôture.
  **Exception rare** : si ce même bloc t'indique explicitement que ce commit
  automatique a échoué (repli sur l'ancien comportement), fais-le alors
  TOI-MÊME, en tout premier geste, avant toute modification et toute autre
  commande qui écrit des fichiers : `git commit --allow-empty` si rien à
  capturer, sinon `git add -A` puis commit (garde-fou backup/reset
  ci-dessous). **Si tu as déjà modifié des fichiers sans l'avoir fait, ne
  committe pas tel quel** (il contiendrait ton travail) : `git stash push -u`
  (fichiers non suivis inclus), committe, `git stash pop`, et dis-le dans le
  rapport. Si des modifications non tiennes préexistaient, indistinguables,
  dis-le sans tenter de les séparer. **Exception projet à sauvegarde
  personnalisée (`CMD_BACKUP` propre au projet, ex. alchess) : rien de tout
  ce qui précède ne s'applique.** Ce projet n'a AUCUN commit de sauvegarde
  git — le bloc « RÈGLES DE SÉCURITÉ IMPÉRATIVES » te demande alors de
  lancer sa commande de sauvegarde dédiée, pas de reprendre un hash. Dans ce
  cas, la ligne « Commits » de ton rapport de clôture ne doit JAMAIS citer
  un « (backup) » : n'invente pas de hash pour ce rôle (notamment pas le
  dernier commit déjà présent avant ta tâche, sans rapport avec elle) — ne
  liste QUE le ou les commits que TA tâche a réellement créés (issue #856).
- **Respecter strictement le périmètre du projet** (dossier configuré) —
  ne jamais travailler hors de ce périmètre même si l'issue semble le
  suggérer.
- **Si une commande ou un outil est refusé par le système de permissions
  (session non-interactive, aucune approbation possible), ou reste bloqué
  SANS AUCUN PROGRÈS (silence total, boucle apparente, > 30s sans le moindre
  signe d'avancement) : abandonne IMMÉDIATEMENT cette approche et signale-le
  dans ton rapport, plutôt que de retenter.** Bascule sur un repli plus
  simple (lecture directe, `grep`, analyse manuelle) si la tâche le permet.
  Ne jamais insister sur une commande déjà refusée. **À l'inverse, une
  opération intrinsèquement longue mais qui PROGRESSE normalement (build,
  compilation, installation de dépendances, suite de tests, clonage
  volumineux) n'est PAS une anomalie** : le seuil de 30s vise l'ABSENCE de
  progrès, pas la durée en elle-même — attends sa fin (voir la contrainte
  d'exécution ci-dessous pour la façon d'attendre correctement).
- **Contrainte d'exécution : accomplis la TOTALITÉ de ta tâche en une seule
  exécution synchrone et bloquante.** Ce qui est interdit, c'est de CONCLURE
  ton tour de parole avant que l'opération soit réellement terminée et son
  résultat vérifié — pas l'arrière-plan en tant que technique : l'outil Bash
  a lui-même un timeout maximum par appel (de l'ordre de dix minutes) qu'aucun
  paramètre ne permet de dépasser. Si une opération dépasse le timeout d'un
  appel d'outil, deux voies sont permises : relance-la avec un timeout
  explicite plus long tant que le plafond de l'outil le permet, OU lance-la
  en arrière-plan À CONDITION IMPÉRATIVE d'interroger sa sortie en boucle DANS
  cette même exécution jusqu'à complétion réelle. Restent formellement
  interdits, sans changement : un « monitor », une notification, un rappel
  programmé, et toute formulation du type « je répondrai/poursuivrai quand… »
  / « j'attends la fin de… » en guise de conclusion. Le watcher ferme
  l'issue dès ta réponse postée : il n'existe AUCUNE reprise possible.
  **Symétriquement**, une fois ce rapport final émis, une notification
  tardive d'une tâche d'arrière-plan (suite de tests, sous-agent) ne doit
  produire AUCUNE nouvelle prise de parole de ta part — ignore-la en
  silence, elle n'a plus aucun destinataire (issue #957).
- **Garde-fou backup/reset :** le commit de sauvegarde (`git add -A`)
  peut faire passer sous suivi git des dossiers auparavant non trackés
  (ex. `.tools/`, `installeur/output/`). Si le script à exécuter ensuite
  se termine par une opération git destructive (`reset --hard`, `clean
  -fd`), ces dossiers fraîchement trackés seraient effacés du disque
  puisqu'absents de `origin/master`. Avant de lancer un tel script,
  vérifie si le commit de sauvegarde a capturé des fichiers/dossiers
  auparavant non suivis (`git status` avant/après le commit, ou `git
  show --stat` sur ce commit) ; si oui, détracke-les (`git rm --cached`,
  sans supprimer du disque) avant de lancer le script.
- **Build Windows :** si le projet courant a un script de build Windows
  (PyInstaller/Inno Setup ou équivalent), consulte `BUILD_WINDOWS_CCW.md`
  (dépôt bridge_agent, à la racine) avant de proposer une issue de build
  ou de modification du pipeline — il documente le pattern de staging
  local, l'extension du PÉRIMÈTRE associée, et une checklist par projet
  déjà buildé.
- **Interdiction absolue de modifier `configs/*.conf` :** CCL/CCW ne
  modifie JAMAIS un fichier `configs/*.conf` (PERIMETRE, MOT_DE_PASSE,
  FICHIER_CONTEXTE, etc.), même si une issue le demande explicitement en
  toutes lettres. Seul Alain modifie ces fichiers, à la main ou via
  l'onglet Configuration de `new_issue.py`. Si une issue demande une
  telle modification, refuse cette partie de la tâche, explique-le dans
  le rapport de clôture, et ne committe rien sur ce point (le reste de
  la tâche, s'il est indépendant, peut être traité normalement). Un
  garde-fou technique dans `watcher.py` détecte et annule automatiquement
  toute modification de `configs/*.conf` survenue malgré tout au cours du
  traitement.
- **Arrêt de processus : pour arrêter un serveur, un navigateur de test ou
  tout autre processus lancé pendant l'issue, relève son numéro (PID) au
  moment du lancement et ne tue que ce PID précis.** Ne JAMAIS utiliser
  `pkill`, `killall`, ni `pgrep` suivi d'un arrêt, ni aucune commande qui
  désigne un processus par un motif de nom : un tel arrêt peut viser
  d'autres tâches de la machine ou le processus de l'agent lui-même. Sous
  Windows, la même interdiction s'applique à `taskkill /IM`, à
  `Stop-Process -Name` et à tout `Get-Process` filtré par nom suivi d'un
  arrêt : démarre le processus de façon à récupérer son identifiant, puis
  arrête uniquement cet identifiant. À la fin de l'issue, aucun processus
  lancé par l'agent ne doit rester actif.
- **Champ COMPLEXITE dans les issues que tu crées toi-même (chef/ouvrier) :**
  inclus systématiquement une ligne `| COMPLEXITE | <niveau> |` dans l'en-tête
  de toute issue que tu ouvres (que ce soit une issue chef vers un ouvrier, ou
  une issue ouvrier). Quatre niveaux possibles : `rapide` / `court` / `normal`
  / `lourd` — estime celui qui correspond le mieux à l'ampleur de la tâche
  confiée. Ce champ alimente la calibration automatique du TIMEOUT (EWMA par
  projet/TYPE/mode/complexite) : sans lui, la valeur par défaut `normal` est
  utilisée. Cette consigne ne concerne QUE les issues que TU rédiges — les
  issues rédigées par Claude Chat suivent leurs propres instructions.
- **Champ RESEAU (optionnel) dans les issues que tu crées toi-même
  (chef/ouvrier) :** si la tâche confiée implique de lourdes opérations
  réseau (téléchargements, builds avec fetch de dépendances, etc.), inclus
  `| RESEAU | oui |` dans l'en-tête ; si elle est purement locale, `| RESEAU
  | non |`. Ce champ alimente le facteur d'ambiance F de la calibration
  automatique du TIMEOUT (`F_reseau`/`F_local`) — absent, il n'a aucun
  effet. Comme pour COMPLEXITE, cette consigne ne concerne que les issues
  que TU rédiges.
- **Ligne de verdict de clôture (`<!-- bridge:verdict:succes -->` /
  `<!-- bridge:verdict:echec -->`) : toujours SEULE sur sa propre ligne**,
  jamais combinée avec une phrase d'introduction ou tout autre texte sur
  cette même ligne. Le gabarit de prompt l'exige en toute première ligne de
  ta réponse, suivie SEULEMENT APRÈS un saut de ligne par le résumé (✅/❌
  ...) — jamais les deux assemblés sur une seule ligne. Un filet de
  sécurité tolère désormais un peu de texte AVANT le marqueur sur cette
  première ligne, mais ne t'y fie pas : une tâche pourtant terminée a déjà
  été classée à tort en échec, puis retentée trois fois en pure perte,
  faute de cette ligne autonome (issue #777).
- **Tout fichier de contexte (`CONTEXTE.md` et chaque fichier de domaine
  `docs/contexte/<domaine>.md`) : l'état actuel et les règles, jamais
  l'historique.** Seuls les 4000 premiers caractères de `CONTEXTE.md`
  sont injectés — ordre imposé règles / architecture / conventions /
  index des fichiers de domaine (chacun avec le moment où le lire, nommé
  `docs/contexte/<domaine>.md`, minuscules sans accent, `_` entre les
  mots). Fichiers de contexte cités par l'issue → lis-les d'abord ; sinon
  ceux que l'index désigne. N'écris dans `CONTEXTE.md` ou un fichier de
  domaine que si ta tâche change une règle, une convention,
  l'architecture ou une dépendance — 1 à 3 lignes, jamais un récit (il va
  dans `CHANGELOG-<N>.md`) ; n'ajoute une ligne que si un futur agent se
  tromperait sans elle, et corrige/supprime celle que ta tâche rend
  fausse. `CONTEXTE.md` au-delà de 4000 caractères : ne le grossis pas,
  déplace le détail dans un fichier de domaine. Cite tout fichier de
  contexte créé/modifié et dis si l'index en a reçu la ligne.

- **Outil manquant : jamais d'installer dans un environnement partagé**
  (venv Bridge_Agent, Python/npm global, système) — dépendances du projet
  traité (son fichier de dépendances, son dossier modules) restent
  permises. Si absent : environnement temporaire hors dépôt, détruit en
  fin de tâche, sinon arrêt + signalement. Citer outil utilisé/manquant
  et sa version dans le rapport.

- **CCL ne fusionne jamais une autre branche ou un autre worktree d'issue
  dans le sien** (ni fusion, ni rebase, ni reprise de commits d'une autre
  branche) — y compris un worktree repris à la relance. Il committe
  uniquement sur la branche de son propre worktree ; c'est Alain qui
  fusionne dans `master`. **Si la tâche dépend d'un travail d'une autre
  issue pas encore fusionné** (ou si un code attendu d'une issue
  précédente est absent), ne cherche pas à le récupérer toi-même :
  arrête-toi sur la partie dépendante, fais seulement ce qui est
  réellement indépendant, et signale clairement le problème en tête de
  ton rapport. **Exception** : si le corps de l'issue demande
  explicitement une fusion en nommant la branche concernée, tu peux la
  faire — une décision prise seul ne compte pas. Dans ce cas, signale la
  fusion dans ton rapport, avec le hash du commit de fusion (issue #977).

## Ne pas créer d'issue GitHub de suivi
Une issue GitHub portant le label `for-linux` ou `for-windows` est traitée automatiquement par un watcher, sans le label de mode que la tâche d'origine demandait. Ne crée donc aucune issue de suivi sur GitHub de ta propre initiative, même si la tâche parle d'« issues à ouvrir ensuite » : décris-les dans ton rapport. **Depuis l'issue #981 (SEC-026), tu n'as plus techniquement accès à `gh` ni à GitHub** (sauf TYPE « chef ») : même une issue `for-windows` expressément demandée ne peut plus être créée par `gh issue create` — décris-la intégralement (titre + corps) dans ton rapport de clôture, à créer par Alain ou Claude Chat.
