## 30 novembre 2026 — issue #963

Premier audit de Bridge_Agent (#113 de Diagnostique_Programme, règle SEC-011 « aucun secret, même chiffré, dans le dépôt ») : quatre fichiers suivis par git sans y avoir leur place — `gh.bin` (jeton GitHub chiffré, désormais mort), `bootstrap_publique.pem` (copie racine obsolète d'une clé publique de bootstrap CCW ; le code utilise `configs/ccw_bootstrap_publique.pem`, déjà gitignoré), `test_pause_p1.txt` (reste d'un essai, issue #913) et `screen/Image_collee.png` (vieille capture d'écran). Décision d'Alain : pas de réécriture d'historique, retrait du suivi seulement.

**Retrait du suivi** (`git rm --cached`, copies locales conservées intactes) des quatre fichiers, et ajout au `.gitignore` avec un commentaire par fichier expliquant pourquoi, plus un garde-fou général `/*.bin` / `/*.pem` à la racine — vérifié au préalable (`git ls-files`) qu'aucun autre fichier légitime suivi n'a ces extensions à la racine, ni ailleurs dans le dépôt.

**Recherche de références** (code, scripts, docs) : aucun élément ne lit plus `gh.bin`, `test_pause_p1.txt` ou `screen/Image_collee.png` à leur emplacement actuel (aucune occurrence). Pour `bootstrap_publique.pem`, les occurrences trouvées visent toutes un autre chemin : `C:\CCW\cles_bootstrap\bootstrap_publique.pem` (PC Windows distant, `app/projet_ccw.py`, `provisioning/windows/provisionner.ps1`, `REINSTALLATION_CCW.md`, `watcher.py`), `configs/ccw_bootstrap_publique.pem` (déjà gitignoré), ou des fichiers temporaires créés par les tests (`tests/test_projet_ccw_559.py`, `tests/test_creation_bootstrap_ccw_556.py`) — aucune ne lit la copie racine retirée du suivi.

**Test** : `tests/test_secrets_hors_suivi_git_963.py` — échoue si `git ls-files` contient un fichier `.bin`/`.pem`/`.key`/`.p12`/`.pfx`, hors `EXCEPTIONS` (liste explicite, vide par défaut).

**Documentation** : `ARCHITECTURE.md` — nouveau §20.

**À savoir pour le PC Windows** : au prochain `git pull`, ces quatre fichiers disparaîtront de sa copie de travail — voulu, aucun ne sert à Windows.
