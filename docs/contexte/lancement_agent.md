# Lancement de l'agent sans accès GitHub (issue #981, SEC-026)

État actuel du mécanisme (pas l'historique — voir `CHANGELOG.md` pour le
déroulé de l'issue #981). Code : `watcher._env_github_neutralise()` et le
garde-fou `nettoyer_github` dans `lancer_claude` (watcher.py) ;
`scripts/git_wrapper_sans_push/git`. Doc associée : `BRIDGE_AGENT_DOC.md`
§5 (mode écriture) et §8.4 (détail sécurité).

## Pourquoi

L'agent (lancé par `--dangerously-skip-permissions`, sans la moindre
demande de confirmation) recevait jusqu'ici une copie INTÉGRALE de
l'environnement du watcher, donc, sur l'installation d'Alain, les mêmes
identifiants GitHub personnels que lui (`gh` authentifié par trousseau,
aide d'identification git `!gh auth git-credential` pour github.com dans
`~/.gitconfig`). L'interdiction de `git push` et le respect du périmètre ne
reposaient que sur une consigne de prompt. Les jetons dédiés des watchers
(`GH_TOKEN` d'un projet CCW, scope « Issues en lecture-écriture » +
« Metadata en lecture seule ») n'étaient pas en cause — le risque portait
sur les identifiants personnels d'Alain, atteignables car l'agent tourne
sous son compte.

## Portée exacte

Deux mesures techniques, **agents Linux (CCL) uniquement** — CCW/Windows
n'est pas concerné par cette issue (lancement par service NSSM,
environnement PowerShell distinct ; une issue équivalente y serait
nécessaire si le besoin se confirme) — appliquées dans `lancer_claude`
UNIQUEMENT quand les trois conditions suivantes sont réunies :
- `os.name != "nt"` ;
- `mode` est `MODE_ECRITURE` (`mode_write`) ou `MODE_LECTURE_ACTIVE`
  (`mode_scratch`) — les deux seuls modes qui posent
  `--dangerously-skip-permissions` ;
- le TYPE de l'issue (`deduire_type_issue(titre, body)`) n'est PAS `chef`.

**MODE_LECTURE (lecture seule) n'est jamais concerné** : son allowlist
(`--allowedTools`, `OUTILS_LECTURE_AUTORISES` = `git fetch` et `git pull
--ff-only`) a besoin de l'identification GitHub normale pour fonctionner
sur un dépôt privé — elle reste donc intacte dans ce mode, comme avant
cette issue. Cette allowlist n'est de toute façon pas pilotée par
`--dangerously-skip-permissions` (absent en lecture seule), donc hors
sujet du refus technique du push (aucune sous-commande `push` dans cette
liste).

**Exception volontaire — TYPE « chef » (§14 de BRIDGE_AGENT_DOC.md) :**
ce rôle crée lui-même des issues « ouvrières » par `gh issue create` puis
attend leur fermeture par `gh issue view` en boucle — sans accès gh, il ne
fonctionnerait plus du tout. Il garde donc l'environnement normal,
inchangé. Reconnu par Alain (issue #981) comme un pattern historique, peu
utilisé en pratique aujourd'hui, peut-être encore pour certaines issues
`for-windows` (à confirmer au cas par cas) — gardé tel quel plutôt que
supprimé.

**Conséquence pour l'instruction « créer une issue for-windows » :** hors
TYPE « chef », l'agent n'a plus aucun moyen d'exécuter `gh issue create` —
le gabarit de prompt (`lancer_claude`) ne lui demande donc plus de le
faire, mais de décrire intégralement (titre + corps) l'issue for-windows
proposée dans son rapport de clôture, à créer par Alain ou Claude Chat.

## Ce qui est retiré (`_env_github_neutralise`)

1. `GH_TOKEN`/`GITHUB_TOKEN` : retirés de l'environnement s'ils étaient
   présents (absents en pratique sur l'installation d'Alain — `gh`/git
   s'authentifient par trousseau — mais une autre installation pourrait
   les exporter).
2. Configuration `gh` (`~/.config/gh/hosts.yml` + jeton de trousseau
   référencé depuis ce fichier) : `GH_CONFIG_DIR` redirigé vers
   `logs/gh_vide/` (toujours vide en pratique) → `gh`/`gh auth
   git-credential` se comportent comme non authentifiés.
3. Aide d'identification git (`credential.helper = store`, et la
   surcharge `[credential "https://github.com"] helper = !gh auth
   git-credential` du `~/.gitconfig` d'Alain) : réinitialisée via
   `GIT_CONFIG_COUNT`/`KEY_0`/`VALUE_0` (config dite « cmdline », appliquée
   après tous les fichiers, y compris les surcharges par URL) — **sans
   toucher au `~/.gitconfig` réel**, partagé avec les push manuels d'Alain.

Vérifié par essai direct sur l'installation d'Alain (issue #981) : `git
credential fill` pour `protocol=https`/`host=github.com` renvoie un
couple utilisateur/jeton valide sans ce réglage, et échoue (« could not
read Username ») avec.

## Refus technique du push

**Piste retenue : protection portée par l'environnement du lancement**
(`scripts/git_wrapper_sans_push/git`, un dossier prépendu au `PATH` de
l'agent). Le wrapper ignore les options globales à valeur (`-C`, `-c`,
`--git-dir`, `--work-tree`, `--namespace`, `--super-prefix`,
`--exec-path`) pour trouver la vraie sous-commande, refuse si c'est `push`
(y compris détourné, ex. `git -C <dossier> push`), et délègue tout le
reste au vrai `git` trouvé plus loin dans le PATH d'origine (jamais dans
son propre dossier, pour ne pas se rappeler en boucle).

**Piste écartée, par essai direct (issue #981) : règle de refus dans les
réglages de Claude Code** (`permissions.deny` dans `--settings`). Testé
avec `--dangerously-skip-permissions` + une règle `deny` sur un `Bash(...)`
précis : la commande s'exécute malgré tout — `--dangerously-skip-
permissions` désarme bien TOUTES les permissions, deny rules comprises.
Cette piste ne tient pas dans le seul mode où le refus du push est
nécessaire.

**Contraintes vérifiées après mise en place (toutes deux par essai réel,
dépôt bare LOCAL temporaire, jamais GitHub) :**
- le crochet `pre-push` d'Alain (dépôt Bridge_Agent) n'est ni remplacé ni
  désactivé — il n'est simplement jamais atteint pour un push d'agent, le
  wrapper refusant AVANT d'invoquer le vrai `git` ;
- le crochet `post-commit` de Relecture_Bridge (posé sur chaque projet) se
  déclenche normalement sur un commit fait via le wrapper : `git commit`
  n'est jamais la sous-commande interceptée, seul `push` l'est.

## Limites — pas un bac à sable

Cette protection vaut contre l'erreur (un `git push` lancé par accident ou
une consigne mal suivie), **pas contre un agent qui chercherait
délibérément à la contourner** : chemin absolu vers le vrai binaire `git`
(hors PATH), alias git personnalisé configuré dans un fichier que le
nettoyage ne couvre pas, agent SSH de session laissé actif (constaté
présent sur l'installation d'Alain, clés chargées via
`SSH_AUTH_SOCK` — non neutralisé : le remote de ce dépôt est en HTTPS, et
le wrapper bloque `git push` quel que soit le protocole sous-jacent, donc
ce résidu ne rouvre pas la possibilité de pousser). L'agent garde par
ailleurs un accès normal au réseau et au reste du système — seul GitHub
lui est retiré.

**Mode interactif (tmux, `--tmux`, issue #901) : NON couvert par cette
issue.** Ce chemin (`_lancer_session_tmux`) hérite aujourd'hui de
l'environnement complet du watcher sans passer par le point de
construction modifié ici — à traiter séparément si le besoin se confirme
(risque réduit en pratique : Alain est présent et peut intervenir
pendant la session).

## Détection de cet environnement dans les tests (issue #987)

`tests/conftest.py` (`environnement_agent_sec026()`, `skip_si_agent_sec026`,
`path_sans_wrapper_git_sec026()`) : seul point partagé de détection de cet
environnement pour les tests, fondé sur les deux éléments réels posés
ci-dessus (`GH_CONFIG_DIR` vide, PATH commençant par un dossier
`git_wrapper_sans_push`). Un test qui prépend sa PROPRE copie du wrapper
(ex. chemin d'un worktree) doit nettoyer le PATH reçu avec
`path_sans_wrapper_git_sec026()` avant de le faire : sans ce nettoyage,
superposer deux copies du wrapper crée une boucle d'exec infinie entre
elles pour toute commande non-push. Un test dont le succès dépend d'un
VRAI `git push` réussi (impossible pour un agent, même vers un dépôt
local) doit s'ignorer avec `@skip_si_agent_sec026` plutôt que de chercher
à le contourner.

## Essai réel de lancement (point impératif de l'issue #981)

Un appel `claude --print --dangerously-skip-permissions` minimal, avec
EXACTEMENT l'environnement produit par `_env_github_neutralise()` (aucun
jeton GitHub, `GH_CONFIG_DIR` vide, `credential.helper` réinitialisé, PATH
avec le wrapper en tête), a répondu normalement (code 0) — l'authentification
Claude Code auprès d'Anthropic (répertoire personnel de l'utilisateur,
jamais déplacé) n'est pas affectée par ce nettoyage, qui ne touche qu'à
GitHub.
