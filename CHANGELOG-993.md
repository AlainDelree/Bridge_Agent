## 5 décembre 2026 — issue #993

Retrait de ntfy, étape E (reprise de #991, jamais fusionnée car bâtie sur
une base antérieure à l'étape A) : dernière étape, nettoyage final du code,
des tests et de la documentation. Contrôle d'état de départ confirmé avant
de commencer : la fonction d'envoi ntfy, la propriété d'URL ntfy et les
constantes des labels `notif_gsm`/`notif_tous` n'existaient déjà plus
(étape A, #992) ; `topic_ntfy` existait encore dans `Config`.

**`watcher.py`** — champ `topic_ntfy` de `Config` et lecture de
`TOPIC_NTFY` dans `charger_config` supprimés. Une ligne `TOPIC_NTFY`
résiduelle dans un `.conf` continue de se charger sans erreur (clé
simplement ignorée, non reprise dans `CHAMPS_REQUIS`). Trois commentaires
devenus inexacts corrigés en même temps (mentions isolées de « ntfy » dans
des docstrings décrivant des canaux de notification actuels, sans rapport
avec `topic_ntfy` lui-même) ; un exemple de champ `.conf` protégé
(`PERIMETRE, TOPIC_NTFY, FICHIER_CONTEXTE`) remplacé par `MOT_DE_PASSE`.

**Tests** — retrait mécanique du passage explicite de `topic_ntfy=` dans
les ~31 fichiers qui construisaient `Config(...)` ; comportement vérifié
inchangé. `tests/test_topic_ntfy_facultatif_667.py` : le cas qui lisait
`cfg.topic_ntfy` (champ disparu) est remplacé par un cas qui vérifie
l'absence du champ après chargement, et un nouveau cas ajouté pour un
`.conf` portant encore une ligne `TOPIC_NTFY` résiduelle — fichier
conservé (les cas sur `nouveau_projet.ecrire_conf`/`sauvegarder_conf`,
indépendants de `Config.topic_ntfy`, restent utiles). Trois autres
mentions obsolètes de « ntfy » corrigées dans des commentaires/docstrings
de tests (`test_poller_issues_ccw_624.py` : attribut mort `url_ntfy` d'un
mock + deux docstrings ; `test_son_issue_630.py` : un commentaire).
`tests/test_retrait_ntfy_interface_990.py` et les tests qui simulent
volontairement un `.conf` avec une ligne `TOPIC_NTFY` résiduelle
(étapes C/D, web) ne sont pas touchés.

**Documentation** — `BRIDGE_AGENT_DOC.md` : section 4.1 réécrite sans le
canal ntfy (notif_pc, bip, bulle, `NOTIFIER_LOCAL`, y compris le cas du
watcher Windows en service qui n'a désormais plus aucun canal de repli) ;
`notif_gsm`/`notif_tous` marqués « Retiré » dans le tableau des labels
(§4) ; label de notification par défaut (§3.4) et exemple de champ
`.conf` protégé (§12) corrigés. `ARCHITECTURE.md`, `WORKTREES.md`,
`TACHES-ISSUES.md`, `BUILD_WINDOWS_CCW.md`,
`provisioning/windows/ROUTAGE_LABELS_POSTE_SEUL.md`,
`consignes/globales.md` : mentions obsolètes de ntfy retirées ou
corrigées. `VERIFICATIONS_MANUELLES.md` : points de contrôle sur
`TOPIC_NTFY`/cases GSM-Tous devenus sans objet retirés.
`provisioning/windows/REINSTALLATION_CCW.md` : ne mentionne plus
`TOPIC_NTFY` ; l'étape 5 (« poser les tokens ») ne décrit plus de
placeholder `TOPIC_NTFY` que `provisionner.ps1` n'écrit plus. `CONTEXTE.md`
inchangé (ligne d'index §4.1 toujours exacte, taille inchangée).

Occurrences de « ntfy »/`TOPIC_NTFY`/`notif_gsm`/`notif_tous` restant
volontairement dans le code applicatif et les scripts PowerShell
(`app/ccw.py`, `app/notifications_poller.py`, `app/projet_ccw.py`,
`nouveau_projet.py`, `creer_projet_ccw_complet.ps1`,
`provisioning/windows/ajouter_projet_ccw.ps1`,
`provisioning/windows/finaliser_projet_ccw.ps1`,
`provisioning/windows/finaliser_projet_ccw_auto.ps1`,
`provisioning/windows/lister_projets_ccw.ps1`) : notes historiques déjà
posées aux étapes B/C/D (#988/#989/#990), hors périmètre de cette issue,
qui documentent fidèlement une tolérance explicite à une ligne `TOPIC_NTFY`
résiduelle ou un champ `topic` conservé pour compatibilité des appelants
sans être ré-écrit. De même pour les tests qui simulent volontairement un
tel résidu (`test_auto_extinction_217.py`, `test_ccw_renouveler_un_seul_jeton_743.py`,
`test_coupure_reseau_952.py`, `test_creation_bootstrap_ccw_556.py`,
`test_droits_conf_600_967.py`,
`test_garde_fou_configs_actions_legitimes_724.py`,
`test_labels_auto_watcher_816.py`, `test_modele_ccl_liste_deroulante_656.py`,
`test_projet_ccw_559.py`, `test_retrait_son_par_projet_643.py`,
`test_retrait_ntfy_interface_990.py`) et le nom de fichier cité en exemple
dans `test_copie_non_proprietaire_869.py`.

Hors périmètre, réservé à Alain : retirer à la main les champs
`TOPIC_NTFY` des `.conf` réels (`configs/*.conf`, jamais modifiés par
CCL/CCW), et l'entrée de `.audit.json` sur l'URL `ntfy.sh` (service tiers
listé comme accepté), devenue sans objet puisque `watcher.py` ne contient
plus ce littéral.
