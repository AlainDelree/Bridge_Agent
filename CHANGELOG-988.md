# CHANGELOG-988 — à fusionner dans CHANGELOG.md

## 5 décembre 2026 — issue #988

Retrait de ntfy, étape B (suite du recensement #984, après l'étape A fusionnée) :
les scripts PowerShell de provisionnement du poste Windows CCW n'imposent plus
`TOPIC_NTFY` — ils savent désormais s'en passer, tout en acceptant encore que
l'appelant Python (étape C, à venir) le leur transmette, pour ne pas casser la
finalisation d'un projet CCW pendant la transition.

**`provisioning/windows/provisionner.ps1`** — le `configs/ccw.conf` généré
n'a plus de section `TOPIC_NTFY` (placeholder `###TOPIC_NTFY_A_DEFINIR###`
retiré) ; le résumé final et le mode `-DryRun` ne mentionnent plus ce champ.

**`provisioning/windows/ajouter_projet_ccw.ps1`** — un nouveau projet reçoit
un `.conf` sans ligne `TOPIC_NTFY`. Si le `.conf` existant en contenait déjà
une (placeholder ou valeur héritée d'avant ce retrait), elle est reprise
telle quelle dans le contenu régénéré, sans erreur ni avertissement — ce
script réécrit intégralement le `.conf` à chaque exécution, il fallait donc
explicitement préserver cette ligne héritée pour ne pas la faire disparaître
en silence.

**`provisioning/windows/finaliser_projet_ccw.ps1`** — ne demande plus
`TOPIC_NTFY` en saisie interactive (`Read-Host`) et ne réécrit plus cette
ligne du config ; les deux étapes restantes (token GitHub + pose des tokens)
sont renumérotées.

**`provisioning/windows/finaliser_projet_ccw_auto.ps1`** — ne lit ni n'écrit
plus `TOPIC_NTFY` ; une éventuelle ligne `TOPIC_NTFY=` encore présente dans le
fichier de valeurs transmis par l'appelant Linux (`app/ccw.py`, côté Python
pas encore mis à jour) est désormais simplement ignorée, qu'elle soit
renseignée, vide ou absente du fichier.

**`provisioning/windows/lister_projets_ccw.ps1`** — l'inventaire JSON des
projets CCW n'émet plus le champ `topicStatut` (placeholder/renseigné/inconnu)
: ce script ne lit plus le `.conf` pour en déduire un état de topic.

**`creer_projet_ccw_complet.ps1`** — le paramètre `-TopicNtfy` et l'étape de
réécriture du placeholder dans le `.conf` sont retirés ; les deux étapes
restantes sont renumérotées (1/2, 2/2).

Non testé en exécution réelle (PowerShell indisponible côté Linux) — relecture
attentive du texte des scripts + suite de tests existante (Python, JS)
inchangée et passante.
