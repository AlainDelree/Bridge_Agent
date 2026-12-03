## 4 décembre 2026 — issue #981 (SEC-026)

Le premier audit de Bridge_Agent (issue #113) relevait SEC-026 : l'agent
tourne avec `--dangerously-skip-permissions` (aucune demande de
confirmation possible) et une copie intégrale de l'environnement du
watcher, donc les identifiants GitHub personnels d'Alain — l'interdiction
de `git push` ne reposait que sur une consigne de prompt.

**`watcher.py`** — nouvelle fonction `_env_github_neutralise()` et le
garde-fou `nettoyer_github` dans `lancer_claude` : en `mode_write`/
`mode_scratch`, sur Linux, sauf TYPE « chef » (qui a besoin de `gh issue
view`), l'agent reçoit désormais un environnement sans `GH_TOKEN`/
`GITHUB_TOKEN`, avec `GH_CONFIG_DIR` redirigé vers un dossier dédié
toujours vide (neutralise la config `gh` et le jeton de trousseau qu'elle
référence) et l'aide d'identification git réinitialisée
(`GIT_CONFIG_COUNT`/`KEY`/`VALUE`, sans toucher au `~/.gitconfig` réel).
L'instruction « crée une issue for-windows via `gh issue create` » du
gabarit de prompt ne s'applique plus que pour le TYPE « chef » ; sinon,
l'agent doit décrire l'issue proposée dans son rapport.

**`scripts/git_wrapper_sans_push/git`** (nouveau) — wrapper `git` minimal
posé en tête du PATH de l'agent (même portée que ci-dessus) : refuse toute
sous-commande `push` (y compris détournée, `git -C <dossier> push`),
délègue tout le reste au vrai `git`. Piste retenue après essai direct
ayant montré qu'une règle de refus dans les réglages Claude Code
(`permissions.deny`) ne tient PAS sous `--dangerously-skip-permissions`
(la commande s'exécute malgré tout). Vérifié que le crochet `pre-push`
d'Alain n'est ni remplacé ni désactivé (jamais atteint, le wrapper refuse
avant), et que le crochet `post-commit` de Relecture_Bridge se déclenche
toujours sur un commit fait via le wrapper.

**`consignes/globales.md`** — la note « Seule exception : une issue
`for-windows` que la tâche te demande expressément de créer » précise
désormais que cette exception ne peut plus s'exécuter techniquement hors
TYPE « chef » (décrire l'issue dans le rapport à la place).

**`BRIDGE_AGENT_DOC.md`** — §5 : la puce « JAMAIS `git push` » précise que
ce n'est plus seulement une consigne de prompt. Nouveau §8.4 : détail de
l'environnement nettoyé et du refus technique du push, limites (pas un
bac à sable). §14 : nouveau paragraphe sur l'exception volontaire du TYPE
« chef ».

**`CONTEXTE.md`** — nouvelle ligne d'index vers
`docs/contexte/lancement_agent.md` (nouveau fichier de domaine : pourquoi,
portée exacte, ce qui est retiré, piste retenue pour le refus du push et
piste écartée, limites, essai réel de lancement).

**`tests/test_lancement_sans_github_981.py`** (nouveau, 13 scénarios) :
logique pure de `_env_github_neutralise()` ; wrapper réel en sous-process
contre un dépôt distant bare LOCAL temporaire (jamais GitHub) — push
refusé avec l'environnement d'agent (y compris détourné `-C`), push
réussi avec l'environnement normal, commandes non-push inchangées,
crochet `post-commit` toujours déclenché ; câblage du garde-fou dans
`lancer_claude` (lecture de source).

Essai réel de lancement (point impératif de l'issue) : `claude --print
--dangerously-skip-permissions` avec l'environnement nettoyé exact a
répondu normalement (code 0) — l'authentification Claude Code auprès
d'Anthropic n'est pas affectée.

Hors périmètre, documenté comme limite : CCW/Windows (lancement par
service NSSM, environnement distinct) et le mode interactif tmux
(`_lancer_session_tmux`, hérite encore de l'environnement complet du
watcher) — ni l'un ni l'autre touchés par cette issue.
