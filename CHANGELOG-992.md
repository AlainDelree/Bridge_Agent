## 5 décembre 2026 — issue #992

Retrait de ntfy, étape A (reprise de l'étape #985, jamais fusionnée et dont
le travail avait été perdu) : retire le cœur du mécanisme d'envoi ntfy.
Seul le label `notif_pc` (bulle de bureau + bip) survit ; `notif_gsm` et
`notif_tous` disparaissent du code et de l'interface. Le champ `topic_ntfy`
de `Config` (et la lecture de `TOPIC_NTFY` dans le `.conf`) restent
présents mais deviennent inertes — leur retrait final est reporté à
l'étape E, de même que la documentation.

**`notifications.py`** — `notifier_ntfy` (la commande `curl` vers ntfy.sh)
supprimée. `LABEL_NOTIF_GSM`/`LABEL_NOTIF_TOUS` retirés ; `a_un_label_notif`
et `notifier()` ne connaissent plus que `LABEL_NOTIF_PC`. `notifier()` perd
ses paramètres `url_ntfy` et `priorite_ntfy`.

**`watcher.py`** — propriété `Config.url_ntfy` (qui construisait l'URL
`https://ntfy.sh/<topic>`) supprimée : plus aucun littéral `ntfy.sh` dans le
code. `LABEL_NOTIF_GSM`/`LABEL_NOTIF_TOUS` retirés. `notifier_ntfy()`
(enveloppe) supprimée ; `notifier()` perd `priorite_ntfy`, retiré à ses 13
sites d'appel (succès, échec, alertes critiques).

**`app/notifications_poller.py`** — les deux appels à
`notifications.notifier()` (transitions `done`/`needs-human` détectées par
polling GitHub pour les issues CCW) ne transmettent plus `cfg.url_ntfy` ni
`priorite_ntfy`. Comportement bip/bulle et `NOTIFIER_LOCAL` inchangés.

**`labels_github.py`** — labels `notif_gsm`/`notif_tous` retirés de
`LABELS` (treize labels requis désormais, au lieu de quinze).

**`app/issues.py`** — `LABEL_NOTIF_GSM`/`LABEL_NOTIF_TOUS` retirés de
l'import et de `LABELS_NOTIF_AUTORISES` (liste blanche de la route
`/modifier-label-notif` du panneau flottant) : seul `notif_pc` reste
basculable sans passer par GitHub.

**`scripts/watcher_issues_inbox.py`** — mêmes retraits dans
`LABELS_NOTIF` (labels de notification reconnus pour le défaut `notif_pc`
à la création depuis un fichier déposé). Un fichier dont le champ `LABELS`
demande encore explicitement `notif_gsm`/`notif_tous` n'est ni rejeté ni en
erreur : ces labels, non reconnus, sont transmis tels quels (inertes), et
`notif_pc` est ajouté par défaut comme pour tout fichier sans label de
notification reconnu.

**Interface** (`templates/fragments/onglet_creation.html`,
`static/js/creation.js`, `static/js/panneau_lateral.js`,
`static/css/resultats.css`) — les deux cases à cocher GSM/Tous de l'onglet
de création et les deux interrupteurs du panneau latéral flottant retirés,
avec leur logique JS (`etatsCasesNotif`, rendu des interrupteurs) et le
commentaire CSS correspondant. Seule la case/l'interrupteur `notif_pc`
reste.

Tests adaptés : `test_topic_ntfy_facultatif_667.py` perd les cas qui
testaient `Config.url_ntfy` et l'envoi `notifications.notifier_ntfy`
(fonctions supprimées) — les cas sur `TOPIC_NTFY` absent du `.conf` généré
et sur sa préservation en écriture (étapes C/D, inchangées) restent.
`static/js/tests/panneau_lateral.test.js` : le scénario couvrant les 3
labels simultanés est retiré, les autres n'attendent plus que l'état de
`notif_pc`.

Une issue GitHub existante qui porte encore `notif_gsm`/`notif_tous`, ou un
fichier `issues_inbox/` qui les demande, continue d'être traité
normalement : aucune erreur, aucun rejet, simplement aucun envoi ntfy (plus
aucun code ne sait en émettre).
