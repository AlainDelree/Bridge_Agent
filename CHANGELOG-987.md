## 5 décembre 2026 — issue #987

Depuis SEC-026 (issue #981), l'agent tourne avec un PATH commençant par
`scripts/git_wrapper_sans_push/` et `GH_CONFIG_DIR` redirigé vers un
dossier toujours vide. Quatre fichiers de `tests/` en souffraient : neuf
échecs et un test figé (`test_lancement_sans_github_981.py`), sans aucune
régression dans l'environnement normal d'Alain — où ni le wrapper ni la
neutralisation `gh` ne sont présents.

**`tests/conftest.py`** (nouveau) — aide partagée, importable directement
(`from conftest import ...`, comme `garde_fou_faux_executables.py`) :
- `environnement_agent_sec026()` : détecte l'environnement neutralisé d'un
  agent sur les deux éléments que SEC-026 pose réellement (`GH_CONFIG_DIR`
  dédié et vide, PATH commençant par un dossier `git_wrapper_sans_push`) —
  jamais sur un indice indirect ;
- `skip_si_agent_sec026` : marqueur `pytest.mark.skipif` prêt à l'emploi ;
- `path_sans_wrapper_git_sec026()` : retire du PATH reçu toute entrée
  nommée `git_wrapper_sans_push`, quel que soit son chemin exact (une
  copie de worktree et la copie de production partagent ce nom à des
  chemins différents).

**`tests/test_lancement_sans_github_981.py`** — `_env_avec_wrapper_en_tete()`
nettoie désormais le PATH reçu avant d'y poser sa propre copie du
wrapper : sans ce nettoyage, superposer une seconde copie (celle de ce
worktree) par-dessus celle déjà posée par le watcher de production créait
une boucle d'exec infinie entre les deux pour toute commande non-push
(chacune ignore seulement son propre dossier en cherchant le « vrai »
git, et retrouve l'autre) — c'était le test figé constaté sur l'issue
#985. `test_push_reussit_avec_environnement_normal_d_alain` construit
maintenant explicitement un environnement « normal » (PATH et variables
`GIT_CONFIG_*`/`GH_CONFIG_DIR` débarrassés de la neutralisation SEC-026)
plutôt que de recopier `os.environ` tel quel — ce dernier porte déjà
cette neutralisation pour un agent, rendant le push structurellement
impossible et le test faussement en échec.

**`tests/test_init_git_local_258.py`** — `test_timeout_git_ne_fait_pas_
echouer_la_creation` résolvait son « vrai » git via `which git` sur le
PATH ambiant, qui commence déjà par le wrapper SEC-026 pour un agent : le
faux `git` du test finissait par rappeler ce wrapper en boucle infinie
pour toute commande non-push (`git init`, `git add`…), jusqu'au timeout
interne de 15 s de `initialiser_git()`. Résolution désormais faite sur un
PATH nettoyé du wrapper.

**`tests/test_commit_doc_projet_645.py`** — `_init_repo_avec_origin()`
(plomberie de test : état de départ sur un dépôt bare LOCAL jetable, pas
le comportement sous test) pousse désormais avec un PATH nettoyé du
wrapper, pour ne pas être refusée comme n'importe quel `git push` d'agent
— cela suffit à rendre indépendants de l'environnement les deux tests qui
n'en dépendaient que pour leur état de départ (`test_push_echoue_commit_
local_conserve`, `test_aucun_changement_pas_de_commit_vide`).
`test_commit_et_push_succes` reste seul concerné : son issu dépend du
VRAI push de `committer_pousser_doc()`, structurellement impossible pour
un agent (SEC-026 refuse tout `git push`, même local) — ignoré
(`@skip_si_agent_sec026`), vérifié par le crochet `pre-push` d'Alain.

**`tests/test_casse_defauts_nouveau_projet_738.py`** — un fixture pytest
`autouse` fige désormais `identite.compte_github()` sur `"AlainDelree"`
pour chaque test de ce fichier. Le `mock.patch.object` déjà posé par
`main()` ne s'appliquait qu'à l'exécution directe du script
(`python3 tests/test_...py`) : sous pytest, qui appelle chaque `test_*`
sans passer par `main()`, cinq tests retombaient sur la vraie résolution
d'identité (fichier local ou `gh`) — introuvable pour un agent
(`GH_CONFIG_DIR` vide), d'où des assertions sur `AlainDelree/...` toujours
en échec. Chez Alain, ces cinq tests passaient par coïncidence (sa vraie
identité `gh` est justement `AlainDelree`) — pas une vérification
intentionnelle de la CASSE que ce fichier prétend couvrir.

Aucun changement de comportement du watcher, du wrapper git ou de
SEC-026 : uniquement les quatre fichiers de tests ci-dessus, plus le
nouveau fichier partagé `tests/conftest.py`. Suite complète dans
l'environnement de cet agent : 830 tests collectés, 829 réussis, 1 ignoré
(`test_commit_et_push_succes`), 0 échec, 16,15 s, aucun test figé.
