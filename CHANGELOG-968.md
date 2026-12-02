## 2 décembre 2026 — issue #968

Décision d'Alain : l'onglet « Nouvelle issue » du formulaire web (`new_issue.py`) est une roue de secours strictement personnelle — il reste dans l'application, mais `BRIDGE_AGENT_DOC.md` (lu par Claude Chat en début de conversation) ne doit plus s'y référer, ni raisonner en fonction de lui. Pour Claude Chat, la seule méthode de création d'une issue reste le dépôt d'un fichier `.txt` dans `issues_inbox/` (§3).

Une quinzaine de mentions du formulaire retirées de `BRIDGE_AGENT_DOC.md` : les consignes d'interdiction/repli (§3.1, §11, §12) reformulées positivement sans nommer le formulaire ; les comportements propres au formulaire (champ `LABELS`, champ obligatoire « Dépôt cible » pour `REPO_CIBLE`, absence de champ dédié pour `DOMAINES`, champ `CREATION` généré via la case « Projet CCW », upload d'images §18, démarrage auto du service `for-windows` §14) déplacés sans perte dans une nouvelle section 21 d'`ARCHITECTURE.md`. Le formulaire « Nouveau projet » (§2, §8.3) n'est pas concerné et reste documenté tel quel. Zone générée du tableau des projets actifs (§2) et titres de section non touchés.

Mentions trouvées dans `BUILD_WINDOWS_CCW.md` et `TACHES-ISSUES.md` (documents aussi lus par Claude Chat) : non modifiées, signalées dans le rapport de clôture pour décision d'Alain.
