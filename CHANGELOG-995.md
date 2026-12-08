## 8 décembre 2026 — issue #995

SEC-001 (audit de suivi #128) : `werkzeug` était épinglé en 3.1.8 dans
`requirements.txt`, version portant l'avis PYSEC-2026-4312 (alias
CVE-2026-102598) — `safe_join` acceptait un nom de périphérique Windows
(`NUL:`) muni d'un flux alternatif NTFS vide, ce dont dépend
`send_from_directory`. Effet faible sur le serveur Linux d'Alain, mais le
projet tourne aussi sur un poste Windows ; montée triviale vers 3.1.9.
`click` et `markupsafe`, signalés en retard d'une version par le même
audit, sont restés hors périmètre (demandés explicitement hors champ par
l'issue).

**`requirements.txt`** : `werkzeug==3.1.8` → `werkzeug==3.1.9`, seule ligne
touchée (`flask`/`blinker`/`click`/`itsdangerous`/`jinja2`/`markupsafe`
inchangés). Aucune autre occurrence du numéro de version trouvée dans le
dépôt (`grep -rn "werkzeug"` : seules des mentions du nom du paquet dans
`new_issue.py`, `app/auth.py`, `app/issues.py`, la documentation
`provisioning/windows/`, des commentaires de test et l'historique
`CHANGELOG.md` — aucun fichier de dépendances annexe, aucun test ne
contrôlant un numéro précis).

**Installation réelle** : `pip install werkzeug==3.1.9 --no-deps` dans le
venv du projet (`/home/alain/Bridge_Agent/venv`, dépendance permise même
si le venv est partagé — c'est le fichier de dépendances du projet traité
qui est en jeu). `pip show werkzeug` confirme ensuite `Version: 3.1.9`.

**`safe_join` / `send_from_directory`** : aucun usage dans le dépôt
(`grep -rn "safe_join\|send_from_directory"` hors venv : aucune
correspondance). Le seul symbole `werkzeug` réellement utilisé par le code
du projet est `secure_filename` (`app/issues.py:21,730`, nom de fichier
d'une image jointe) — fonction distincte, non concernée par
PYSEC-2026-4312. La montée 3.1.8 → 3.1.9 ne change donc aucun
comportement observable de Bridge_Agent.

**Trois suites de tests** (environnement réel, après installation de
3.1.9) :
- `tests/lancer_tous_les_tests.py` : 154 fichiers, 151 réussis, 3 échecs —
  `test_arret_verdict_illisible_commits_777.py`,
  `test_auto_extinction_217.py`, `test_coupure_reseau_952.py`. Aucun des
  trois ne mentionne `werkzeug` ni `flask` (`grep` négatif) ; leurs échecs
  portent sur la logique du watcher (comptage de tentatives, extinction
  automatique, suspension pendant une coupure réseau) sans rapport avec
  cette montée — préexistants, non masqués, à traiter par une issue dédiée
  si Alain le souhaite.
- `pytest tests/` : 831 passés, 1 ignoré, 0 échec.
- `node --test` : `static/js/` → 706 passés, 0 échec ; `static/js/socle/`
  → 39 passés, 0 échec.

**`pip-audit`** : non exécuté. Le seul `.venv_outils` trouvé sur la
machine est `/home/alain/Diagnostique_Programme/.venv_outils`, hors du
périmètre strict de cette tâche (`/home/alain/worktrees/bridge_agent-issue995`
uniquement) ; `pip-audit` n'est pas non plus installé dans le venv du
projet. Aucune vérification automatisée de l'avis PYSEC-2026-4312
n'a donc pu être relancée ici — la correction s'appuie sur le changelog
amont de Werkzeug (3.1.9 corrige l'avis cité par l'audit #128).

**Poste Windows** (non touché, à faire par Alain) : réinstaller les
dépendances à partir de ce `requirements.txt` mis à jour, par exemple
`pip install -r requirements.txt --force-reinstall` (ou simplement
`pip install -r requirements.txt` si l'environnement n'épingle pas déjà
une autre version), puis vérifier `pip show werkzeug` → 3.1.9.
