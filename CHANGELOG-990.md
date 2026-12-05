## 5 décembre 2026 — issue #990

Retrait de ntfy, étape D (suite de l'étape C, #989) : l'interface web et le
schéma des champs de configuration reconnus n'exposent plus aucun champ ni
colonne « topic ntfy ». `watcher.py` et son champ `topic_ntfy` (étape E) ne
sont pas touchés : une ligne `TOPIC_NTFY` résiduelle dans un `.conf`
existant continue d'être chargée normalement et reste tolérée partout.

**`app/projets.py`** — `TOPIC_NTFY` retiré de `CLES_EDITABLES` et de la
sérialisation JSON de `get_config`. Conséquence directe de
`sauvegarder_conf` (déjà écrite pour ignorer toute clé hors
`CLES_EDITABLES`, sans changement de code nécessaire ici) : une ligne
`TOPIC_NTFY` résiduelle d'un `.conf` existant n'est plus jamais modifiée ni
supprimée par un enregistrement depuis l'onglet Configuration, même si un
ancien cache de page la soumettait encore.

**Modale « Nouveau projet »** (`templates/fragments/modale_nouveau_projet.html`,
`static/js/app.js`) — champ « Topic ntfy (notifications) » retiré ; la
validation « Projet CCW coché ⇒ topic obligatoire » disparaît avec lui (plus
rien à valider à cette étape). `npCcwBootstrap`/`npCcwAfficherPostBloc` ne
transportent plus de `topic` ; le payload envoyé à `POST /nouveau-projet` et
à `POST /projet-ccw/bootstrap` n'a plus de clé `topic`.

**`app/projet_ccw.py`** — `bootstrap_projet_ccw` n'exige plus `topic` (resté
requis à l'étape C en attendant que l'interface, ici, cesse de le fournir) :
seuls `nom`/`depot` sont désormais requis avant les 2 tokens. Un éventuel
`topic` encore envoyé par un ancien cache de page est silencieusement
ignoré.

**Onglet Configuration** (`templates/fragments/onglet_config.html`,
`static/js/config.js`) — champ « Topic ntfy » retiré du formulaire et de
`sauvegarderConfig`/`chargerConfig`.

**Onglet CCW** (`templates/fragments/onglet_ccw.html`, `static/js/ccw.js`)
— colonne « TOPIC_NTFY » du tableau des projets et champ « TOPIC_NTFY » de
la section « Finaliser un projet » retirés, avec `libelleTopicCcw` (devenue
morte) et les messages qui y renvoyaient encore (redémarrage, ajout,
finalisation, pose groupée du jeton Claude). La colonne/le statut
`topicStatut` encore renvoyés par `/ccw/projets` (script PowerShell côté
CCW, hors périmètre de cette étape) sont désormais simplement ignorés par le
rendu du tableau.

Tests adaptés : les scénarios de `test_droits_conf_600_967.py` et
`test_garde_fou_configs_actions_legitimes_724.py` qui exerçaient
`sauvegarder_conf` avec `TOPIC_NTFY` comme clé éditable de démonstration
utilisent désormais `LABEL` ; `test_retrait_son_par_projet_643.py` traite
maintenant `TOPIC_NTFY` comme une clé retirée au même titre que
`SCRIPT_BIP`/`TONALITE_BIP` ; `test_topic_ntfy_facultatif_667.py` adapte son
test de sauvegarde à la préservation (et non plus l'effacement) d'une ligne
`TOPIC_NTFY` résiduelle. Nouveau fichier `test_retrait_ntfy_interface_990.py`
(schéma `CLES_EDITABLES`/`get_config`, préservation d'une ligne résiduelle,
`bootstrap_projet_ccw` sans `topic`). Côté JavaScript, `ccw.test.js` perd les
tests de `libelleTopicCcw` et son test de `ccwViderChampsFinalisation` ne
couvre plus un champ topic qui n'existe plus.

Non touché, conformément au périmètre de cette issue : `watcher.py` et son
champ `topic_ntfy` (étape E), la documentation, `configs/*.conf`,
`.audit.json`.
