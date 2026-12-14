## 14 décembre 2026 — issue #1002

Conservation intégrale de la sortie de l'agent à chaque tentative, hors du
worktree (diagnostic #1000, incident alchess #416) : seuls les 2000
derniers caractères de la sortie survivaient en mémoire dès qu'une
tentative était reclassée (#581/#757) — sur un rapport de 4448 caractères,
les 2448 premiers avaient disparu, rendant tout diagnostic différé
impossible.

**`watcher.py`** :
- Nouveau `DOSSIER_SORTIES_AGENT` (`logs/sorties_agent/`, gitignoré,
  jamais dans un worktree ni dans le dépôt projet).
- Nouvelle fonction `_chemin_sortie_tentative(nom_projet, numero,
  tentative)` : chemin `logs/sorties_agent/<projet>-issue<numéro>-
  tentative<N>.txt` (même convention assainie que
  `_chemin_rapport_interactif`), lisible sans ambiguïté et portable
  Linux/Windows.
- Nouvelle fonction `_conserver_sortie_tentative(numero, tentative,
  sortie)`, appelée dans `_executer_une_tentative` juste après
  `lancer_claude`, AVANT les deux reclassifications #581/#757 qui
  tronquent/écrasent `sortie` — et donc avant toute détection de verdict,
  elle-même inchangée. Best-effort pur : une erreur d'écriture (disque
  plein, droits) est avalée et journalisée en avertissement, sans jamais
  affecter l'issue traitée. Ignorée en `dry_run` (aucun agent réel lancé).
- Nouvelle fonction `_purger_sorties_agent_perimees(nom_projet,
  retention_jours)`, appelée à chaque écriture réussie : supprime les
  fichiers de CE projet plus anciens que `retention_jours` (`st_mtime`),
  best-effort, jamais levée — aucun nettoyage manuel n'est nécessaire.
  `retention_jours <= 0` désarme la purge.
- Nouveau champ `Config.retention_sorties_agent_jours` (clé `.conf`
  optionnelle `RETENTION_SORTIES_AGENT_JOURS`, défaut 30 jours —
  `RETENTION_SORTIES_AGENT_JOURS_DEFAUT`). Aucun mécanisme de rotation
  automatique par ÂGE n'existait déjà dans le dépôt pour s'y greffer :
  `JournalRotatifDate` tourne les logs texte par taille/compte,
  `scripts/archiver_historique.py` archive par âge mais à lancement
  MANUEL uniquement — 30 jours retenu par cohérence avec la durée de
  session web (`app/__init__.py`) et comme compromis diagnostic/disque.
- À la fin de chaque tentative (succès, échec, verdict illisible,
  dépassement de délai, interruption demandée), une ligne `log.info`
  indique le chemin du fichier conservé. Le commentaire posté sur GitHub
  garde sa limite actuelle, inchangée.

**Mode interactif (tmux)** : NON concerné, pour deux raisons indépendantes
— aucune notion de « tentative » numérotée n'y existe (une seule session
par issue, jamais de relance) et le watcher ne capture de toute façon
jamais la sortie du process dans ce mode (session tmux détachée, jamais
lue par `proc.communicate()`). Le rapport de clôture, lui, est déjà
intégralement conservé hors worktree depuis l'issue #903
(`_chemin_rapport_interactif`, `logs/interactif/<projet>-issue<numéro>.md`)
— rien à y ajouter.

**Documentation** : `BRIDGE_AGENT_DOC.md` — nouvelle puce en §3.2
(structure disque) et nouveau §19.2 (conservation et rétention) ;
`CONTEXTE.md` — une ligne ajoutée à l'index des fichiers de domaine,
renvoyant vers §19.2.

**Tests** : `tests/test_conservation_sortie_tentative_1002.py` — fichier
créé avec le contenu intégral (> 2000 caractères), échec d'écriture avalé
sans exception, purge ne supprimant que les fichiers assez anciens DU
PROJET (jamais ceux d'un autre projet ni les récents), purge désarmée si
`retention_jours <= 0`, et intégration bout en bout dans
`_executer_une_tentative` (texte intégral conservé avant la troncature
#581, comportement de décision inchangé).

**Étude (sans implémentation) — relance automatique par message court
quand le verdict est illisible mais des commits existent déjà** :
faisabilité limitée et risquée en l'état. Le chemin existant
(`_gerer_verdict_illisible_avec_commits`, issue #777) pose déjà
`needs-human` et arrête le traitement dès qu'un verdict illisible
coïncide avec des commits au-delà de la sauvegarde — une relance
automatique y ajouterait une NOUVELLE invocation de l'agent (donc une
nouvelle session, un nouveau risque de répéter le travail si la demande
« ligne de verdict seule » est mal comprise) plutôt que de simplement
relire un texte déjà produit. Conditions à poser avant toute
implémentation, dans une issue séparée : (1) le message court doit
explicitement interdire toute nouvelle modification (lecture seule stricte
du worktree existant) ; (2) une limite stricte du nombre de relances de ce
type par issue (jamais de boucle) ; (3) un repli immédiat sur
`needs-human` si cette relance échoue aussi ou dépasse un timeout court
dédié ; (4) vérifier que la relance ne consomme pas une tentative du
compteur `MAX_ESSAIS` habituel (sémantique différente). Raisonnable
seulement sous ces conditions — pas une simple extension du garde-fou
actuel.
