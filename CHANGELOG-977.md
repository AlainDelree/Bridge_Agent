## 3 décembre 2026 — issue #977

Incident constaté sur le projet Scrabble (issues #514/#515) : pendant le
traitement de #515, CCL avait fusionné de lui-même la branche
`worktree-issue-514` (dépendance pas encore fusionnée dans `master`) dans
son propre worktree, sans le signaler dans son rapport — rendant le
contenu des deux issues inséparable. Aucune consigne lisible par CCL
n'interdisait explicitement ce geste.

**`consignes/globales.md`** — nouveau rappel systématique : CCL ne
fusionne/rebase/reprend jamais une autre branche ou worktree d'issue dans
le sien (même repris à la relance) ; en cas de dépendance non fusionnée,
il s'arrête sur la partie dépendante et le signale, sans chercher à
récupérer le travail manquant lui-même ; exception uniquement si l'issue
nomme explicitement la branche à fusionner, avec le hash du commit de
fusion dans le rapport.
