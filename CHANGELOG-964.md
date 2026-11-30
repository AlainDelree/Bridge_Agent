## 1 décembre 2026 — issue #964

Suite de l'issue #963 : son test `tests/test_secrets_hors_suivi_git_963.py` passait dans le dépôt mais faisait refuser tous les pushes, car le crochet `pre-push` de Bridge_Agent n'exécute pas les tests dans le dépôt — il extrait le commit poussé avec `git archive` dans un dossier temporaire sans `.git`, où `git ls-files` s'arrête avec le code 128. Défaut situé dans le test, pas dans le crochet (non versionné, non modifié ici).

**`tests/test_secrets_hors_suivi_git_963.py`** : la détection des fichiers suivis bascule désormais sur deux modes — `git ls-files` dans un vrai dépôt (comme avant), parcours direct des fichiers du dossier racine sinon (extraction `git archive`, ou `git` introuvable), qui ne contient par construction que les fichiers suivis. Mêmes extensions surveillées, même liste `EXCEPTIONS` (vide), inchangées. Si aucun des deux modes n'est utilisable (dossier illisible), le test échoue avec un message clair plutôt que de passer en silence. L'appel à `git` ignore désormais les variables `GIT_*` héritées de l'appelant, pour que la détection « dépôt ou pas » ne dépende que du chemin testé. Cinq scénarios ajoutés sur `tmp_path` (fichier interdit détecté hors dépôt, copie propre hors dépôt, exception tolérée avec et sans dépôt, aucun mode disponible).

**Vérification réelle** : `git archive HEAD` extrait dans un dossier temporaire, suite complète (`pytest tests/`) lancée dans cette copie sans `.git` avec le Python du projet — 1 échec avant le fix (le test #963 lui-même, code 128 sur `git ls-files`), tout passe après.

**Documentation** : `ARCHITECTURE.md` §20 complété d'une phrase ; `CONTEXTE.md` — nouvelle convention « Tests ».
