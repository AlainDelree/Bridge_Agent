## 3 décembre 2026 — issue #978

L'issue #977 a posé dans `consignes/globales.md` l'interdiction pour CCL de
fusionner une autre branche/worktree d'issue dans le sien, mais cette
consigne n'est injectée qu'à l'exécution : les Claude Chat qui rédigent les
issues ne la voient pas et ne savaient donc pas comment rédiger une issue
dépendante d'une autre pas encore fusionnée.

**`BRIDGE_AGENT_DOC.md`** — §12.1 : nouveau paragraphe « Issues qui
dépendent d'une autre » expliquant au Claude Chat rédacteur que CCL ne
fusionne jamais une autre branche d'issue, qu'une issue dépendante doit le
dire clairement dans son corps et utiliser le champ `ATTENTE` (§3.16) pour
retarder sa création jusqu'à la fusion de la précédente, que le repli de
CCL (partie indépendante seule, signalée en tête de rapport) doit être
surveillé à la relecture, et que seule une demande explicite nommant la
branche autorise CCL à fusionner. §3.16 : une phrase de renvoi vers ce
paragraphe pour ce cas d'usage. `CONTEXTE.md` non modifié (entrée d'index
existante vers §12.1 suffisante).
