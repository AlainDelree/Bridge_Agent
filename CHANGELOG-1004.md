## 15 décembre 2026 — issue #1004

Priorité processeur basse à la demande (champ d'en-tête `PRIORITE_CPU`),
pour ne pas ralentir une autre tâche du poste (ex. une partie d'échecs
Stockfish, très gourmande en CPU) pendant qu'une issue (et surtout les
tests qu'elle lance, plusieurs minutes de calcul) est traitée. Comportement
par défaut (champ absent, vide, `normale` ou toute autre valeur)
strictement inchangé — priorité basse uniquement sur demande explicite,
issue par issue, Linux (CCL) seulement.

**`watcher.py`** :
- Nouvelle constante `NICE_PRIORITE_BASSE_DEFAUT` (15, échelle `nice`
  0-19) — compromis entre « nettement en dessous de toute tâche normale du
  poste » et « pas la valeur extrême (19), pour ne pas risquer la famine
  complète et un dépassement du TIMEOUT sur une machine déjà saturée ».
  Nouvelle clé `.conf` facultative `NICE_PRIORITE_BASSE` (défaut 15),
  nouveau champ `Config.nice_priorite_basse`.
- `_priorite_cpu_basse_demandee(body)` : lit le champ d'en-tête
  `PRIORITE_CPU` (`basse` → `True`, absent/vide/autre valeur → `False`),
  avec une comparaison EXACTE du nom de champ (jamais un simple test de
  sous-chaîne, qui confondrait sa ligne avec celle du champ `PRIORITE`
  existant — préfixe partagé).
- `_cmd_avec_priorite_basse(cmd, numero)` : préfixe `cmd` par `nice -n
  <niveau>` (chemin résolu du binaire). Repli SANS modification, avec un
  simple avertissement journalisé, si `nice` est introuvable dans le PATH
  — jamais un blocage du lancement.
- `lancer_claude` : applique ce préfixe à la commande réellement lancée,
  sur le chemin automatique ET sur le mode interactif tmux (même point de
  construction de `cmd`/`cmd_tmux` dans les deux cas) — `nice` règle sa
  propre priorité puis `exec()` le programme réel, priorité héritée par
  tous les processus démarrés ensuite (tests, builds). Aucun autre
  changement : droits, périmètre, gestion de la sortie/code retour/TIMEOUT
  strictement inchangés. Robustesse supplémentaire : si le lancement avec
  `nice` échoue malgré sa présence dans le PATH, nouvelle tentative
  automatique SANS lui, avec un avertissement journalisé.
- `extraire_priorite` (champ `PRIORITE` existant) et son miroir
  `app.issues._parser_priorite` : comparaison EXACTE du nom de champ
  (au lieu d'un simple `in`) — l'ajout de `PRIORITE_CPU` aurait sinon pu
  être confondu avec une ligne `PRIORITE` par un test de sous-chaîne naïf
  (`PRIORITE` est un préfixe de `PRIORITE_CPU`). Comportement inchangé
  pour tout corps sans `PRIORITE_CPU`.
- `_deduire_mode_et_logguer` : journalise (log.info) une demande de
  priorité CPU basse retenue, même esprit que l'avertissement existant
  pour le mode interactif.
- Exclusion de la calibration automatique du TIMEOUT (§19 du DOC), même
  principe que le mode interactif (issue #900) : `_finaliser_succes` et
  `_tracer_tentative_expiree` n'appellent plus `enregistrer_duree` ni
  `maj_calibration_timeout` pour une issue à priorité CPU basse — sa durée
  dépend de l'occupation du poste au moment du lancement, pas de la tâche.

**Champ `PRIORITE_CPU`, dépôt `issues_inbox/`** : volontairement absent de
`CHAMPS_ENTETE` (`scripts/watcher_issues_inbox.py`), comme `PRIORITE` et
`COMPLEXITE` — traverse donc `extraire_champs`/`valider` sans être ni
retiré du corps ni rejeté, exactement comme ces deux champs aujourd'hui.
Aucun changement de code nécessaire dans ce fichier, vérifié par test.

**Mode interactif (tmux)** : couvert par le même mécanisme dès cette
issue — `cmd_tmux` (construit par `_construire_cmd_claude_interactif`)
reçoit le même préfixe `nice` que le chemin automatique, avant d'être
écrit dans le script de lancement de la session (`exec nice -n <niveau>
claude ...`).

**Windows (agent CCW)** : non traité par cette issue — aucun environnement
Windows disponible pour valider `BELOW_NORMAL_PRIORITY_CLASS` de bout en
bout (code retour, intégrité de la sortie, interaction avec l'objet Job
déjà utilisé pour le nettoyage de l'arbre de process) avant de l'expédier
sans test. Le comportement Linux n'en dépend pas : `priorite_cpu_basse`
est calculé avec `os.name != "nt"`, comme le refus technique du push
(SEC-026).

**`BRIDGE_AGENT_DOC.md`** : nouvelle ligne `PRIORITE_CPU` dans la table du
§6, et courte extension du §19 (exclusion de la calibration, même
principe que `INTERACTIF`).

**`tests/test_priorite_cpu_1004.py`** (nouveau, 33 scénarios) : détection
du champ (absent/vide/basse/valeur inconnue/casse, non-confusion avec
`PRIORITE`), non-régression `extraire_priorite`/`_parser_priorite`, clé
`.conf`, préfixage de `cmd` (chemin automatique et tmux), repli si `nice`
est introuvable ou échoue à l'exécution, exclusion de la calibration du
TIMEOUT, acceptation par `issues_inbox/` sans rejet.
