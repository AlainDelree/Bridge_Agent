## 10 décembre 2026 — issue #999

Suite de la réinstallation CCW du 09/12/2026 (#997) : quatre points révélés
par les tests de bout en bout qui ont suivi, aucun ne touchant au
comportement des watchers — provisionnement, affichage et documentation.

**`provisioning/windows/provisionner.ps1`** (point 1 — heure et fuseau) :
- Nouveaux paramètres `-FuseauHoraire` (défaut `Romance Standard Time`) et
  `-ServeurTemps` (défaut `time.windows.com`).
- Nouvelle fonction `Configurer-HeureFuseau` (section 9bis, après la
  désactivation de Windows Update, avant le service NSSM) : règle le
  fuseau horaire (`Set-TimeZone`), passe le service `w32time` en démarrage
  automatique, configure le serveur NTP (`w32tm /config`) puis force une
  synchronisation (`w32tm /resync`) — un échec de synchronisation produit
  un avertissement explicite (jamais un silence). L'heure et le fuseau
  obtenus sont repris dans le résumé final.
- Constat du 09/12/2026 : le PC était resté sur le fuseau par défaut d'une
  image vierge (Pacifique), horloge en retard de 9 heures, service de
  temps arrêté — sans aucun signal visible (journaux, dates de commit et
  heures de tâches planifiées faussés en silence).
- **Reste à valider sur le PC Windows réel** (même discipline que #997 :
  analyse statique du script, pas d'exécution PowerShell réelle) :
  `Set-TimeZone -Id 'Romance Standard Time'` accepte bien cet identifiant
  sur cette édition Windows ; `w32tm /resync` réussit réellement derrière
  le pare-feu/réseau de ce PC ; le résumé affiche l'heure/le fuseau
  attendus après une vraie exécution.

**`static/js/app.js` + `static/js/panneau_lateral.js`** (point 2 — alerte
« watcher éteint ») :
- `resumeProjetMonitoring` (app.js) renvoie désormais aussi `enFileLinux`
  (compte « en file » restreint aux issues `for-linux`), en plus de
  `enFile` (les deux types, inchangé — toujours utilisé par l'affichage
  « N en cours, N en file » du panneau).
- Nouvelle fonction pure `enFilePourAlerteWatcher` (panneau_lateral.js),
  utilisée par `evaluerAlertesWatchers` pour le déclenchement ET le nombre
  affiché de l'alerte « N en file, watcher éteint » — ne compte plus les
  issues `for-windows`, traitées par le service CCW du projet (ou le canal
  central for-windows/Bridge_Agent), jamais par le watcher CCL surveillé
  ici.
- Constat du 09/12/2026 : une issue `for-windows` de Scrabble en file
  affichait à tort « 1 en file, watcher éteint » sur le badge projet et le
  panneau Infrastructure, alors que le watcher CCL de Scrabble n'avait
  aucune raison de la traiter.
- Tests complétés : `static/js/tests/panneau_lateral.test.js` (nouveaux cas
  `enFilePourAlerteWatcher`, dont le scénario réel Scrabble).
- `docs/contexte/interface_rafraichissement.md` §10 mis à jour (nouveau
  champ `enFileLinux` / fonction `enFilePourAlerteWatcher`).

**`installer_services.sh` + `systemd/watcher@.service`** (point 3 —
commentaires périmés) : l'en-tête n'affirme plus un démarrage automatique
des watchers au boot ni un `enable` de l'unité (plus vrai depuis l'issue
#682 : ce script ne fait que démarrer l'unité, jamais l'activer ; un
watcher démarre via l'interface ou le dépôt d'une issue). Aucun changement
de comportement, seuls les commentaires sont réalignés sur le code réel.

**`provisioning/windows/REINSTALLATION_CCW.md`** (point 4) :
- Nouvelle étape 7bis : déposer une issue `for-windows` de test en lecture
  seule par projet CCW (`actualise`, `rummikub`, `scrabble`, `Bridge_Agent`
  pour le service central) une fois tous les tokens posés, et vérifier le
  résultat en commentaire — un jeton qui peut lire mais pas écrire ne se
  révèle qu'à la première issue réellement traitée (cas réel : le service
  CCW de Scrabble répétant `Resource not accessible by personal access
  token (addComment)` toutes les 12 secondes le 09/12/2026).
- Nouvelle « Liste de contrôle de fin de réinstallation » (vérification de
  l'heure/du fuseau incluse) et remarque sur la ligne de journal
  « notification sautée … secret_notifications.bin introuvable » : normale
  sur ce PC, vérifiée dans le code (`app/secret_notifications.py` /
  `app/__init__.py::create_app`) — ce secret n'est créé que là où tourne
  `new_issue.py`, absent sur le PC fixe CCW.

**Tests** : `tests/test_reinstallation_ccw_999.py` (nouveau, analyse
statique — points 1, 3 et 4) ; `static/js/tests/panneau_lateral.test.js`
complété (point 2). `tests/test_provisioning_fiabilise_997.py` toujours au
vert (non-régression).
