## 5 décembre 2026 — issue #989

Retrait de ntfy, étape C (suite des étapes A/B fusionnées, #984) : la chaîne
de création/finalisation de projet côté Python n'impose, ne lit ni n'écrit
plus `TOPIC_NTFY`, et le tableau des projets perd sa colonne « Topic ntfy ».

**`nouveau_projet.py`** — l'étape interactive 4 (`etape_conf`) ne demande
plus le topic ntfy ; le gabarit `.conf` (`GABARIT_CONF`) n'a plus de section
`TOPIC_NTFY`. `ecrire_conf()`/`creer_projet()` conservent leur paramètre
`topic` (compatibilité des appelants existants, dont la route Flask et les
tests) mais ne l'écrivent plus nulle part.

**`app/projet_ccw.py`** — l'issue de création de projet CCW (`_corps_issue_ccw`)
ne porte plus de champ `CREATION_TOPIC_NTFY`. `bootstrap_projet_ccw` continue
de recevoir/valider un `topic` (le formulaire web le requiert encore tant que
l'interface, étape D, n'est pas traitée) mais ne le transmet plus à l'issue.

**`watcher.py`** — `CHAMPS_CREATION` perd `CREATION_TOPIC_NTFY` :
`extraire_champs_creation` ne le lit plus, donc une ancienne issue de
création qui porte encore ce champ reste traitable sans erreur (champ
simplement ignoré). `_ecrire_fichier_valeurs_creation` n'écrit plus de ligne
`TOPIC_NTFY=` dans le fichier de valeurs transmis à
`finaliser_projet_ccw_auto.ps1` (déjà tolérant à son absence depuis l'étape B).

**`app/ccw.py`** (route `ccw_finaliser_projet`, finalisation d'un projet CCW)
— le fichier de secrets temporaire poussé au PC fixe n'a plus de ligne
`TOPIC_NTFY=`. Cette étape de fichier temporaire + copie est conservée : elle
porte toujours au moins un token (GH_TOKEN et/ou CLAUDE_CODE_OAUTH_TOKEN sont
requis par la route), donc jamais vide. Un éventuel `topic` encore envoyé par
le formulaire (interface traitée à l'étape D) est lu puis silencieusement
ignoré, sans erreur.

**`regenerer_tableaux_projets.py`** — le tableau §2 « Projets actifs » perd sa
colonne « Topic ntfy » ; la colonne « Couleur » reste en dernière position
(convention exigée par l'outil de relecture Relecture_Bridge). Zones
générées de `BRIDGE_AGENT_DOC.md` régénérées avec le script lui-même (pas une
édition manuelle). Rien d'autre dans ce dépôt ne lit ce tableau en dur par
position de colonne (`test_tableau_ccw_804.py` repère ses cellules par les
accents graves, indépendamment du nombre de colonnes).

Tests adaptés : création de projet et écriture du `.conf`
(`test_topic_ntfy_facultatif_667.py`, seulement ces deux cas), bootstrap CCW
(`test_projet_ccw_559.py`, `test_creation_bootstrap_ccw_556.py`,
`test_ccw_renouveler_un_seul_jeton_743.py`) et génération du tableau
(`test_garde_fou_aucun_conf_739.py`).

Non touché, conformément au périmètre de cette issue : l'interface et le
schéma des champs reconnus de `app/projets.py` (étape D), le champ
`topic_ntfy` de `Config` (étape E), la documentation hors zones générées,
`configs/*.conf`, `.audit.json`.
