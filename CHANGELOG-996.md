## 9 décembre 2026 — issue #996

Point facultatif signalé par le suivi de l'audit de sécurité : `scripts/traitement_fin.py`
utilisait `tempfile.mktemp()` pour générer le nom du fichier `.wav` joué par le bip
(`bip_plat()` et `bip()`), deux occurrences. `mktemp()` ne fait que choisir un nom
sans créer le fichier, laissant une courte fenêtre de course où un autre processus
pourrait créer un fichier du même nom avant nous. Risque réel faible (fichier local,
temporaire, usage unique), correction simple.

**`scripts/traitement_fin.py`** : les deux occurrences remplacées par
`tempfile.mkstemp(suffix='.wav')` (réservation + création atomiques, droits
restreints à l'utilisateur — 0600 par défaut), descripteur fermé immédiatement
(`os.close(fd)`) puisque `wave.open()` réouvre le fichier par son chemin, sans
jamais le laisser ouvert pendant la lecture (Windows/`winsound`). La suppression
du fichier temporaire (`os.remove`) est passée sous `try`/`finally` : elle a
désormais lieu même si la génération ou la lecture du son échoue, ou si l'outil de
lecture (`aplay`) est absent — avant ce correctif, `bip()` (son « cloche ») pouvait
laisser un `.wav` orphelin dans le dossier temporaire si `aplay` manquait, l'appel
`subprocess.run` levant avant d'atteindre `os.remove(tmp)`. Comportement du bip
inchangé par ailleurs (mêmes sons, mêmes durées, `aplay`/`winsound` selon la
plateforme, notification de fin d'issue toujours envoyée — issue #863).

Recherche sur tout le dépôt : seules ces deux occurrences utilisaient
`tempfile.mktemp` (hors `tmp_path_factory.mktemp` de pytest dans plusieurs fichiers
de `tests/`, sans rapport — fixture de répertoire temporaire du framework de test,
pas la fonction dépréciée de la bibliothèque standard).

Tests ajoutés dans `tests/test_notifications_windows_863.py` : `bip()`/`bip_plat()`
n'appellent plus `tempfile.mktemp` (vérifié en le faisant lever une exception s'il
est appelé) et ne laissent aucun fichier `.wav` dans le dossier temporaire, ni en
cas de succès, ni quand l'outil de lecture est absent (`aplay` introuvable).
