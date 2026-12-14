## 14 décembre 2026 — issue #1003 (suite #1002)

La conservation/purge de la sortie de l'agent introduite par #1002 n'était
best-effort qu'en apparence : seule `OSError` (écriture disque) était
avalée. `_purger_sorties_agent_perimees` comparait `retention_jours` à `0`
AVANT tout `try` — avec un `CFG` mocké sans ce champ posé explicitement
(`Mock` auto-généré, cas vécu par `tests/test_verification_commentaire_
237.py`), cette comparaison lève `TypeError` (« Mock et entier »), qui
remontait jusque dans `traiter_issue` : le scénario « traiter_issue ne
ferme pas l'issue si la vérification échoue » échouait, bloquant le
crochet `pre-push` (156/157).

**`watcher.py`** :
- `_purger_sorties_agent_perimees` : tout le corps (y compris la
  comparaison `retention_jours <= 0`) est maintenant dans le `try`, et le
  `except` capte `Exception` au lieu du seul `OSError` — aucune erreur
  inattendue de la purge ne remonte plus à l'appelant. `retention_jours`
  absent/non entier retombe silencieusement sur
  `RETENTION_SORTIES_AGENT_JOURS_DEFAUT` (30 jours) au lieu de lever.
- `_conserver_sortie_tentative` : le calcul du chemin est désormais DANS
  le `try`, et le `except` capte `Exception` au lieu du seul `OSError` —
  même durcissement, pour que ni l'écriture ni la purge qui la suit ne
  puisse jamais faire échouer le traitement d'une issue.

**`tests/test_verification_commentaire_237.py`** : inchangé — la
correction ci-dessus suffit à faire repasser les deux scénarios sans
toucher au test.

**`tests/test_conservation_sortie_tentative_1002.py`** : deux nouveaux
scénarios — `_purger_sorties_agent_perimees` avec un `retention_jours`
non numérique (`Mock`) ne lève pas et retombe sur le défaut (30 jours,
purge active) ; `_conserver_sortie_tentative` avec un `CFG` mocké sans
`retention_sorties_agent_jours` explicite réussit quand même à écrire le
fichier.
