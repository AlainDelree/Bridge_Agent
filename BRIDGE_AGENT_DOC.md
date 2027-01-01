# Bridge_Agent — Documentation de référence

Document destiné à Claude Chat (CC) pour comprendre et utiliser le bridge
inter-agents d'Alain. À lire en début de conversation impliquant Bridge_Agent.

---

## 1. Vue d'ensemble

Bridge_Agent permet à Claude Chat (toi) de déléguer des tâches via des
GitHub Issues, traitées par l'un de deux agents selon la plateforme requise :

- **CCL (Linux)** — label `for-linux`. S'exécute sur le ThinkPad d'Alain.
  Choix par défaut pour toute tâche sur un projet standard.
- **CCW (Windows)** — label `for-windows`. S'exécute sur un poste Windows.
  Réservé aux tâches qui ont réellement besoin de Windows (builds, tests
  PowerShell, etc. — détail au §16).

**Flux complet :**
```
Claude Chat → crée une issue → GitHub → watcher.py détecte → CCL/CCW exécute
→ poste le résultat en commentaire → ferme l'issue → notification
```

> **Rafraîchissement automatique.** En début de chaque cycle de polling,
> `watcher.py` met à jour son code (`git pull --ff-only`) avant de lister
> les issues, sans rien écraser s'il existe des commits locaux non poussés.

> **Instance unique par projet (issue #908).** `watcher.py` pose, dès son
> démarrage et avant toute autre chose, un verrou système (OS, pas un simple
> fichier PID) propre au projet, tenu toute sa durée de vie. Peu importe qui
> le lance — l'interface web, l'unité systemd `watcher@<projet>` (désactivée
> au démarrage, réservée aux tests manuels), un terminal — un second
> lancement pour le MÊME projet détecte le verrou déjà tenu, se l'interdit et
> s'arrête immédiatement sans rien traiter.

---

## 2. Projets actifs

<!-- DEBUT:TABLEAU_PROJETS_ACTIFS (généré automatiquement par regenerer_tableaux_projets.py
     depuis configs/*.conf — issue #571 ; ne pas éditer cette zone à la main,
     lancer `python3 regenerer_tableaux_projets.py` après toute création/suppression
     manuelle de projet) -->
| Nom | Dépôt GitHub | Répertoire de travail CCL | Couleur |
|-----|-------------|--------------------------|---------|
| `actualise` | AlainDelree/Actualise | ~/Actualise | `#009DD6` |
| `actualise_ccw` | AlainDelree/Actualise | C:\CCW\actualise | `#00FFDD` |
| `alchess` | AlainDelree/AlChess | ~/NicLink | `#00D68F` |
| `annuairetoken` | AlainDelree/Annuairetoken | ~/AnnuaireToken | `#FFE4CC` |
| `apiselect` | AlainDelree/ApiSelect | ~/ApiSelect | `#FFD429` |
| `bloc_score` | AlainDelree/Bloc_score | ~/Bloc_score | `#FF8595` |
| `bridge_agent` | AlainDelree/Bridge_Agent | ~/Bridge_Agent | `#EB0000` |
| `chesscoach` | AlainDelree/Chesscoach | ~/ChessCoach | `#BB00FF` |
| `diagnostique_programme` | AlainDelree/Diagnostique_Programme | ~/Diagnostique_Programme | `#FC00A8` |
| `ecole` | AlainDelree/Ecole | ~/Ecole | `#767676` |
| `ff_galerie` | AlainDelree/FF_Galerie | ~/FF_Galerie | `#767676` |
| `gestionmail` | AlainDelree/GestionMail | ~/GestionMail | `#3B45A0` |
| `relecture_bridge` | AlainDelree/Relecture_Bridge | ~/Relecture_Bridge | `#CCFF00` |
| `rummikub` | AlainDelree/Rummikub | ~/Rummikub | `#ADFF8F` |
| `rummikub_ccw` | AlainDelree/Rummikub | C:\CCW\rummikub | `#3DD8FF` |
| `scrabble` | AlainDelree/Scrabble | ~/Scrabble | `#7AFFFF` |
| `scrabble_ccw` | AlainDelree/Scrabble | C:\CCW\scrabble | `#767676` |
| `testvibe` | AlainDelree/Testvibe | ~/Testvibe | `#CCDDFF` |
<!-- FIN:TABLEAU_PROJETS_ACTIFS -->

Chaque projet a son propre watcher (`watcher.py --config configs/<nom>.conf`)
et son propre journal de log (`logs/watcher-<nom>.log`).

> **Lignes `<nom>_ccw`.** Un projet qui a un clone dédié sur le PC Windows
> (`.conf` portant `REP_TRAVAIL_CCW`) reçoit, juste après sa propre ligne,
> une seconde ligne `<nom>_ccw` — même dépôt GitHub, répertoire de travail
> le chemin Windows du clone (ex. `C:\CCW\rummikub`). Elle ne sert QU'à
> l'outil de relecture (`relecture_web`), qui l'identifie comme distante
> grâce à ce chemin : ce n'est PAS un projet — aucun `.conf` dédié, aucun
> watcher — et elle ne doit JAMAIS être utilisée comme valeur du champ
> `PROJET` d'une issue (issue #804).

---

## 3. Créer une issue — la méthode normale : watcher `issues_inbox` (issue #483)

### 3.1 Objectif et workflow

Une issue générée par Claude Chat est livrée sous la forme d'un fichier
`.txt` déposé dans **`~/Bridge_Agent/issues_inbox/`** : c'est l'unique
méthode de création dont dispose Claude Chat. Un watcher dédié
(`scripts/watcher_issues_inbox.py`) le détecte au cycle de polling suivant,
le valide, crée l'issue via `gh issue create` puis supprime le fichier. Un
fichier rejeté (en-tête malformé, projet inconnu, titre déjà porté par une
issue ouverte...) est déplacé dans `issues_inbox/rejected/`, jamais
retraité automatiquement.

### 3.2 Structure disque

- **`issues_inbox/`** (gitignoré) : fichiers `.txt` en attente, nommage libre.
- **`issues_inbox/rejected/`** : fichiers rejetés, laissés en place pour
  correction manuelle.
- **`issues_inbox/en_attente/`** : fichiers portant un champ `ATTENTE` non
  vide, mis de côté avant création (voir §3.16).
- **`issues_inbox/en_cours/`** (issue #881) : réclamation atomique avant
  traitement — un fichier prêt à être traité est d'abord déplacé ici sous
  son nom inchangé ; seule l'instance dont ce déplacement réussit poursuit.
  Vide en fonctionnement normal (le fichier en repart vers une création, un
  rejet ou `en_attente/` dès la fin du traitement) ; un fichier qui y reste
  après un arrêt brutal (process tué, coupure) est remis automatiquement
  dans `issues_inbox/` au cycle suivant, jamais perdu ni retraité deux fois.

**Instance unique du watcher (issue #881).** `scripts/watcher_issues_
inbox.py` pose, dès son démarrage et avant toute autre chose, un verrou
système (flock POSIX / verrouillage Windows selon la plateforme) tenu
pendant toute sa durée de vie — robuste à la réutilisation des numéros de
processus, contrairement à un simple fichier PID. Un second lancement
(ex. tâche planifiée de session Windows démarrée en parallèle d'un
lancement par `new_issue.py`, voir `provisioning/windows/
DEMARRAGE_SESSION_WINDOWS.md`) détecte immédiatement le verrou déjà tenu,
journalise un message clair dans `logs/issues_inbox.log` et s'arrête sans
avoir rien traité. La réclamation atomique ci-dessus (`en_cours/`) protège
en plus, même si deux instances coexistaient malgré tout par accident,
qu'un même fichier ne soit jamais traité par les deux — c'est l'incident
réel qui a motivé cette issue : deux issues GitHub identiques créées pour
un seul fichier déposé, chaque instance l'ayant vu avant que l'autre n'ait
terminé sa création (l'anti-doublon GitHub, basé sur `gh issue list`, ne
pouvait pas voir à temps une création encore en cours ailleurs).

**Prise de relais par la tâche planifiée (issue #883).** Sous Windows avec
démarrage de session (`DEMARRAGE_SESSION_WINDOWS.md`), l'arrêt immédiat
ci-dessus a un effet de bord : la tâche planifiée `…-IssuesInbox` démarre
~20 s après l'interface web (qui, elle, lance sa propre instance sans
délai) et perd donc presque toujours la course au verrou — elle s'arrête
proprement (code 0) et le superviseur de session ne la redémarre pas (arrêt
« propre », voulu). Si l'interface s'arrête ensuite (bouton « Quitter »,
tâche de session coupée, plantage), elle arrête aussi le watcher qu'elle
avait lancé : plus aucune instance ne traite `issues_inbox/` jusqu'à son
retour. Corrigé en passant `--attendre-si-occupe` à la SEULE instance
lancée par la tâche planifiée (`installer_demarrage_session.ps1`) : au lieu
de quitter, elle se met en veille (aucun fichier examiné, nouvelle tentative
d'acquisition du verrou toutes les `INTERVALLE_ATTENTE_VERROU_S` secondes,
5 s par défaut, sans bruit de log à chaque tentative) et devient l'instance
active dès que le verrou de l'interface se libère. Le lancement par
l'interface elle-même (boutons ▶/↺ du panneau Infrastructure,
auto-démarrage de `new_issue.py`) garde l'arrêt immédiat — comportement
Linux (systemd ne lance jamais ce script) strictement inchangé.

- **`logs/sorties_agent/`** (gitignoré, issue #1002) : texte intégral
  (non tronqué) de la sortie de l'agent pour CHAQUE tentative, quelle qu'en
  soit l'issue — fichier `<projet>-issue<numéro>-tentative<N>.txt`, écrit
  par `watcher._conserver_sortie_tentative` AVANT toute analyse de la
  sortie (détection du verdict comprise, elle, inchangée). Best-effort pur
  (une écriture ratée n'affecte jamais l'issue, simple avertissement dans
  `logs/watcher-<nom>.log`) ; effacement automatique des fichiers plus
  anciens que `RETENTION_SORTIES_AGENT_JOURS` (30 jours par défaut, clé
  optionnelle du `.conf`) à chaque écriture, par projet — voir §19.2.

### 3.3 Format attendu du fichier

Un en-tête `| CHAMP | Valeur |` optionnel et une ligne `#Titre: ...`, dans
**l'un ou l'autre ordre** (issue #512) — en-tête avant `#Titre:` ou
`#Titre:` avant l'en-tête, les deux sont équivalents — puis le corps.
Champs d'en-tête reconnus, tous optionnels sauf `PROJET` et `COMPLEXITE` :

| Champ       | Rôle                                                                |
|-------------|----------------------------------------------------------------------|
| `PROJET`    | **Obligatoire** — doit correspondre à `configs/<PROJET>.conf`        |
| `COMPLEXITE` | **Obligatoire, dans TOUTE issue, quel que soit le MODE** — une des quatre valeurs exactes `rapide`/`court`/`normal`/`lourd`, jamais un autre mot ; détail et critère de choix au §6 (issue #843). |
| `REDACTEUR` | Optionnel pour le code, mais à toujours renseigner par Claude Chat avec le nom du projet depuis lequel il écrit, validé pour cohérence avec `PROJET` (règle complète au §3.4). |
| `TIMEOUT`   | Nombre (secondes, suffixe `s` toléré) — sinon défaut du projet (`TIMEOUT_CLAUDE` du `.conf`), au moins 900 s en écriture (issue #752) ; à toujours fixer explicitement |
| `MODELE`    | Doit être une valeur reconnue (§6) si fourni                        |
| `MODE`      | Reconnu de façon tolérante (§5) — absent/non reconnu → `lecture`     |
| `LABELS`    | Labels GitHub additionnels, séparés par des virgules                 |
| `ATTENTE`   | Optionnel — condition en une phrase qui retarde la création de l'issue jusqu'à levée manuelle (§3.16) ; à poser par Claude Chat lui-même dès qu'une tâche est « à lancer après... ». |
| `RELANCE`   | Optionnel — `#N` d'une issue `needs-human` déjà ouverte à corriger/relancer plutôt que d'en créer une nouvelle (voir §3.14). |
| `REPO_CIBLE` | Chemin ABSOLU — **obligatoire** pour un projet à `PERIMETRE_DYNAMIQUE=true` (issue #125), **refusé** pour tout autre projet (issue #829). Réservé à ces projets : leur `REP_TRAVAIL` devient le `cwd` réel et le périmètre d'écriture de cette exécution, remplaçant celui du `.conf`. Si `REP_TRAVAIL` (où vit le code de l'outil) est DISJOINT de `REPO_CIBLE`, il reste quand même accessible en LECTURE et EXÉCUTION SEULEMENT, jamais en écriture (issue #833, détail §7). Supporté à la création (fichier déposé) — pas seulement corrigeable par `RELANCE` (§3.14). |
| `DOMAINES`  | Optionnel — noms de domaine séparés par des virgules, chacun candidat à `docs/contexte/<nom>.md` (détail §12.2). Validation TOLÉRANTE : un nom hors convention (minuscules/chiffres/`_`) est ignoré avec avertissement, jamais interprété comme un chemin, et ne rejette jamais l'issue. Absent/vide → comportement inchangé. Corrigeable par `RELANCE` (§3.14). |

> ⚠️ **Choix du MODE quand la tâche exécute un script (issue #722).** Si la
> « Tâche demandée » contient un mot déclencheur (**exécuter, lancer,
> mesurer, simuler, tester**, `python3`, `pytest`, **script**...), le mode
> `lecture` (défaut) ne convient presque jamais : en lecture seule, aucune
> commande en dehors d'une courte allowlist n'est exécutée, `python3` et
> tout script compris (voir §5). Choisir `| MODE | lecture active |` si le
> script ne doit pas toucher au projet, ou `| MODE | écriture |` s'il doit
> le modifier.

Label de notification par défaut : `notif_pc` est posé systématiquement,
sauf si `LABELS` le demande déjà explicitement.

**Lot multi-issues (issue #508) :** un fichier peut contenir plusieurs blocs
`#Titre:` à la suite — voir §3.13.

**Exemple canonique :**
```markdown
| PROJET     | bridge_agent |
| MODE       | écriture     |
| COMPLEXITE | normal       |

#Titre: Titre court et actionnable

## Contexte
Pourquoi cette tâche existe.

## Tâche demandée
Description précise. Indiquer explicitement si LECTURE SEULE.

## Résultat attendu
Ce que CCL doit produire ou confirmer.
```

### 3.4 Validation avant création et règles de rédaction

Un fichier est rejeté (déplacé vers `rejected/`, jamais créé sur GitHub) si :
`PROJET` absent/vide, `configs/<PROJET>.conf` introuvable ou invalide,
`#Titre:` absent/vide, `MODELE` fourni mais non reconnu, `TIMEOUT` fourni
mais non numérique, ou si le titre est déjà porté par une issue **ouverte**
du même dépôt (anti-doublon — utiliser `RELANCE`, §3.14, pour corriger une
issue déjà ouverte plutôt que de la redéposer) **ou par une création encore
EN COURS dans cette même instance** (registre en mémoire, issue #881 —
complète l'anti-doublon GitHub pour la fenêtre où `gh issue list` ne voit
pas encore une création que cette même instance vient de lancer ; deux
fichiers distincts partageant le même titre, traités l'un après l'autre).
Cette dernière vérification n'allège en rien l'anti-doublon GitHub, qui
reste consulté en premier — voir §3.2 pour l'instance unique et la
réclamation atomique. `REPO_CIBLE` (issue #829) :
rejet si le projet est à `PERIMETRE_DYNAMIQUE=true` et que ce champ est
absent (il serait de toute façon abandonné à l'exécution par le watcher,
sans aucun repli) ; rejet aussi si ce champ est fourni pour un projet qui
n'est **pas** à périmètre dynamique (ignoré sinon en silence), ou si le
chemin fourni est refusé par la même validation qu'à l'exécution (absolu,
existant, dossier, appartenant à l'utilisateur du watcher). Un lot (§3.13)
applique cette règle à **chaque bloc** séparément.

**Règle `REDACTEUR` (cas normal).** `REDACTEUR` doit être égal à `PROJET` —
y compris pour les projets qui ont leur propre service CCW dédié (Scrabble,
Rummikub, Actualise), dont les issues `for-windows` passent par ce service.
**Possibilité supplémentaire**, acceptée par le code pour n'importe quel
projet : le label `for-windows` avec `REDACTEUR=bridge_agent` envoie
l'issue au service CCW central de Bridge_Agent plutôt qu'au service dédié
du projet — à réserver à un besoin CCW exceptionnel sur ce projet. Dans ce
cas, indiquer aussi `SOUS_DOSSIER` (chemin du projet sous le dossier
partagé) : ce service central travaille dans un dossier parent commun à
tous les projets, pas dans le dossier d'un seul projet. Tout autre
`REDACTEUR` que ces deux cas → rejet. `REDACTEUR` absent → aucune
validation (rétrocompatibilité), mais pose le label `sans-redacteur` sur
l'issue créée, qui signale une issue rédigée sans déclarer son projet
d'origine et permet de repérer un projet qui rédige à la place d'un autre.

### 3.13 Lots multi-issues par fichier — mode mixte (issue #508)

Un fichier peut contenir **plusieurs** blocs `#Titre:` à la suite : dès
**2 occurrences ou plus**, le fichier bascule en mode lot — chaque bloc va
de son `#Titre:` jusqu'au `#Titre:` suivant (exclu) ou la fin du fichier, et
est traité **séquentiellement** comme une issue indépendante (validation,
anti-doublon, création). Un contenu placé avant le premier `#Titre:` d'un
fichier à plusieurs blocs n'appartient à aucun bloc et est ignoré. Chaque
bloc porte son propre `MODE` : un même lot peut librement mélanger lecture,
lecture active et écriture.

### 3.14 Champ `RELANCE` : corriger/relancer une issue `needs-human` existante (issues #516, #567, #726, #727)

Corriger une issue en échec (`needs-human`, ex. un `TIMEOUT` trop court)
sans sortir du flux `issues_inbox` : redéposer un fichier avec le même
titre échoue toujours (anti-doublon, §3.4, qui vaut aussi pour une issue
`needs-human` puisqu'elle reste ouverte) — `RELANCE` est le chemin
volontaire et distinct pour cibler une issue déjà ouverte.

**Format** : `| RELANCE | #N |` dans l'en-tête — détourne tout le bloc vers
la relance, `#Titre:` n'est alors plus requis et aucune issue n'est créée.

```markdown
| PROJET  | bridge_agent |
| RELANCE | #612 |
| TIMEOUT | 1800s |

Le TIMEOUT de 900s était trop court : la tâche a échoué par dépassement.
Reprendre le travail déjà committé dans le worktree plutôt que repartir
de zéro.
```

L'issue ciblée doit être **ouverte** et appartenir au dépôt du `PROJET`
indiqué, sinon rejet. Champs corrigibles dans son corps : `TIMEOUT`,
`MODELE`, `SOUS_DOSSIER`, `REPO_CIBLE` et `DOMAINES` (une ligne déjà
présente est corrigée, jamais insérée) — `MODE` et `LABELS` ne sont pas
corrigibles par ce chemin. Le texte libre du fichier (au-delà de l'en-tête et de
`#Titre:`) est ajouté en fin de corps de l'issue, dans une section
horodatée `## Relance du <date>` — c'est donc bien lu par CCL à la reprise.

**Modèle recommandé pour ce texte libre (issue #727)** : la cause de
l'échec, puis la correction apportée (ex. le nouveau `TIMEOUT`). Après un
échec par dépassement de délai, ajouter une phrase du type « Un travail
partiel existe peut-être déjà dans le worktree : le vérifier et le
compléter plutôt que de repartir de zéro. »

Hors périmètre de ce chemin : changer `MODE`/labels, insérer un champ
absent du corps cible, renommer le titre GitHub — une correction plus
large reste possible à la main sur GitHub.

### 3.16 Champ `ATTENTE` : mettre une issue de côté avant sa création (issue #713)

Pour une issue à lancer plus tard (après la fusion d'une autre étape, après
une vérification manuelle...) plutôt que tout de suite — à ne pas confondre
avec `needs-human`, qui s'applique à une issue déjà créée et déjà en échec.

**Format** : `| ATTENTE | <condition en une phrase> |` dans l'en-tête, texte
libre écrit par Claude Chat (ex. « après la fusion de l'étape C et l'arrêt
de Rummikub »). Valeur vide ou champ absent → traitée tout de suite, comme
d'habitude.

Cas d'usage fréquent : une issue qui dépend d'une autre issue pas encore
fusionnée — voir §12.1 pour la marche à suivre et les limites de CCL sur
les fusions.

Une valeur non vide détourne tout le bloc **avant** toute validation ou
création (même famille que `RELANCE`, mais en amont) : le fichier est
déplacé tel quel vers `issues_inbox/en_attente/`, aucune issue n'est créée.
**Aucune vérification automatique de la condition** — c'est Alain seul qui
juge, en relisant le texte, puis déclenche l'envoi depuis l'interface
(onglet dédié « En attente »). Pour un lot (§3.13), chaque bloc portant le
champ est mis de côté individuellement — une ligne par bloc dans l'onglet,
même si plusieurs blocs du même lot partagent exactement le même `#Titre:`
et le même `PROJET` (issue #854) ; les autres blocs suivent le circuit
normal.

Un lot déposé **directement** dans `issues_inbox/en_attente/` (dépôt
manuel, hors circuit ci-dessus — par exemple pour reporter en bloc tout un
ensemble de tâches) est lui aussi découpé automatiquement en un fichier par
bloc, avec le même nommage que ci-dessus, dès que l'onglet « En attente »
le lit (issue #855) : chaque bloc y apparaît ainsi sur sa propre ligne,
avec son propre titre, projet et condition (« aucune condition » pour un
bloc sans `ATTENTE`), au lieu d'une seule ligne pour tout le lot.

Un fichier `RELANCE` (§3.14) déposé directement dans `en_attente/` n'a
jamais de `#Titre:` : sa ligne affiche « Relance #N » à la place, et, sans
`ATTENTE` réel, « Relance de l'issue #N : sera exécutée au lancement » au
lieu de « (aucune condition) » (issue #953).

Chaque ligne affiche aussi, discrètement en bas (entre les flèches ↑/↓ et
Lancer/Supprimer), le **nom exact du fichier** présent dans `en_attente/`
— y compris pour un bloc issu d'un lot découpé ou un fichier `RELANCE` —
pour qu'Alain puisse vérifier sans ambiguïté qu'il correspond bien à ce
dont Claude Chat lui parle (issue #994).

**Corriger une issue encore en attente (issue #820).** Pas de nouveau champ
— la règle est implicite : redéposer un fichier avec **exactement le même
`#Titre:` ET le même `PROJET`** qu'un élément déjà présent dans « En
attente » REMPLACE cet élément (il garde sa place dans la liste) au lieu
d'en créer un second. Si le fichier corrigé porte toujours un `ATTENTE` non
vide, sa nouvelle condition devient celle de l'élément (toujours en
attente) ; sinon il suit le circuit normal de création, et l'ancien élément
n'est supprimé qu'une fois l'issue réellement créée (jamais avant — un
fichier rejeté laisse l'ancien élément intact). Dans un lot, cette
correspondance ne vise jamais un bloc FRÈRE du même lot (seulement un
élément déjà présent dans « En attente » avant ce dépôt, issue #854) :
deux blocs du même lot, même de titre et projet identiques, restent deux
lignes distinctes.

> ⚠️ **Le titre doit être recopié à l'identique, au caractère près**, même
> si la correction porte sur le sujet de l'issue : un titre modifié, même
> légèrement, crée un **second** élément en attente à côté de l'ancien,
> **sans aucun avertissement**. Si le titre doit vraiment changer, le Chat
> prévient Alain qu'il devra supprimer l'ancien élément à la main dans
> l'onglet « En attente ». Dans sa réponse, le Chat signale aussi à Alain
> qu'il produit un fichier de remplacement d'une issue en attente.

---

## 4. Labels disponibles

| Label | Effet |
|-------|-------|
| `for-linux` | **Requis** — le watcher CCL ne voit que ces issues |
| `for-windows` | **Requis** — le watcher CCW ne voit que ces issues |
| `bridge` | Marque l'issue comme tâche bridge (traçabilité) |
| `mode_write` | **ARME le mode écriture** — CCL/CCW peut modifier des fichiers |
| `needs-human` | Posé automatiquement après 3 échecs — stoppe le retraitement |
| `done` | Posé automatiquement au succès |
| `notif_pc` | Ajoute une notification bureau (notify-send) |
| `notif_gsm` | **Retiré** (issue #993, retrait de ntfy étape E) — peut subsister sur d'anciennes issues, sans effet |
| `notif_tous` | **Retiré** (issue #993, retrait de ntfy étape E) — peut subsister sur d'anciennes issues, sans effet |
| `mode_scratch` | **ARME le mode lecture active** — écriture confinée au dossier scratch, voir §5 |
| `mode_interactif` | Marqueur « interactif » (étude #888), **orthogonal** aux labels de mode ci-dessus — posé via le champ `INTERACTIF` (§6, spécifique à `issues_inbox/`). Exclut l'issue de la calibration automatique du TIMEOUT (§19). Depuis l'issue #901 (étape 2) : CCL est lancé dans une session **tmux** détachée (à laquelle Alain peut s'attacher, voir la commande postée dans l'issue) et surveillé de façon non bloquante jusqu'à la fin de la session ou l'expiration du TIMEOUT. Depuis l'issue #903 (étape 3) : la fin de session ne laisse plus jamais l'issue relançable — rapport de clôture écrit par CCL sur confirmation d'Alain (chemin fixe hors worktree) ⇒ clôture identique au chemin automatique (label `done`) ; session disparue sans rapport ⇒ fermeture SANS `done` ; TIMEOUT ⇒ label `needs-human`. Depuis l'issue #909 (étape 4) : le TIMEOUT est désormais suspendu pendant que CCL attend Alain (sentinelle de pause posée/retirée par des hooks Claude Code dédiés, réglages hors worktree) — une pause ne dure pas indéfiniment (limite absolue `DUREE_MAX_PAUSE_INTERACTIVE_S`, 12h), au-delà de laquelle c'est traité comme un TIMEOUT dépassé (`needs-human`, jamais une relance). Jamais retenu en lecture seule ni sur une issue destinée à Windows (`for-windows`) : comportement automatique appliqué, avec avertissement informatif, voir `watcher.est_interactif()`. Depuis l'issue #914 : un redémarrage du watcher pendant qu'une telle session est déjà amorcée (rapport, session tmux ou script orphelin présents) ne reposte plus l'ACK ni ne refait de commit de sauvegarde — la référence « depuis la sauvegarde » reste celle du tout premier lancement (`watcher._interactif_deja_amorce`/`_lire_etat_initial_interactif`) ; côté interface, aucun badge « tentative » n'est affiché pour ce label (indicateur sobre à la place, `static/js/resultats.js::estIssueInteractive`). Détail complet : `docs/contexte/mode_interactif.md`. |
| `sans-redacteur` | Posé automatiquement quand `REDACTEUR` est absent de l'en-tête — signale une issue rédigée sans déclarer son projet d'origine, pour repérer un projet qui rédige à la place d'un autre, voir §3.4 |
| `sans-complexite` | Posé automatiquement quand `COMPLEXITE` est absente ou non reconnue dans l'en-tête — signale une erreur de rédaction à corriger, l'issue ayant été traitée avec le repli `normal`, voir §6 |
| `agent-claude` | Posé automatiquement à la clôture — **agent d'exécution** Claude Code (clé `AGENT` du `.conf`, issue #768) |
| `agent-vibe` | Posé automatiquement à la clôture — **agent d'exécution** Mistral Vibe (clé `AGENT` du `.conf`, issue #768) |

> `agent-claude`/`agent-vibe` identifient l'agent qui a RÉELLEMENT traité
> l'issue (`CFG.label_agent`), distinct de `for-linux`/`for-windows` (qui ne
> désignent que la plateforme visée). Comme `sans-redacteur` et `mode_scratch`,
> ils sont provisionnés d'office sur tout nouveau projet
> (`labels_github.LABELS`) — posés best-effort, un échec de pose (label
> absent du dépôt) ne bloque jamais la clôture elle-même.

> Sans label `notif_pc`, aucune notification sonore ou bureau n'est
> déclenchée. Le bip est strictement opt-in. `notif_gsm`/`notif_tous` sont
> retirés (issue #993) et n'ont plus aucun effet s'ils subsistent sur une
> ancienne issue.

### 4.1 Notifications — canaux et plateformes (issue #863, retrait de ntfy issue #993)

Deux canaux, tous deux best-effort (un échec ne bloque et ne fait jamais
échouer une issue, seulement journalisé) : le **bip**
(`scripts/traitement_fin.py`, toujours émis si le label `notif_pc` est posé)
et la **bulle de bureau** (`notifications.py::notifier_bureau`, `notif_pc`).

- **Linux (CCL, ThinkPad)** : bip via `aplay`, bulle via `notify-send`
  (paquet `libnotify-bin`) — comportement historique, inchangé par #863.
- **Windows (CCW)** : depuis #863, un chemin natif existe pour les deux
  canaux locaux, sans aucune dépendance Python supplémentaire :
  - bip → module `winsound` de la bibliothèque standard Python (disponible
    uniquement sous Windows, aucun paquet à installer) ;
  - bulle → une commande PowerShell pilotant l'assembly .NET
    `System.Windows.Forms.NotifyIcon` (balloon tip), déjà présente sur tout
    Windows avec .NET Framework — pas de module PowerShell externe (type
    BurntToast) ni de paquet Python (type `win10toast`) à installer.
  - Si `aplay`/`winsound` ou `notify-send`/PowerShell sont introuvables, ou
    échouent (timeout, erreur), le canal est simplement ignoré et journalisé
    — cela ne peut plus faire échouer la fin de traitement d'une issue
    (correctif #863 : auparavant, une exception dans la lecture du bip
    pouvait interrompre `traitement_fin.py` avant le POST SSE de fin
    d'issue vers `new_issue.py`).
- **Watcher Windows en SERVICE, sans session de bureau ouverte** : la bulle
  et le bip ne peuvent physiquement pas s'afficher/s'entendre (pas de
  bureau interactif en « Session 0 »). Ce cas n'est pas détecté a priori
  (aucune dépendance supplémentaire pour l'interroger) : il se traduit par
  un timeout ou une erreur PowerShell/`winsound`, journalisée comme tout
  autre échec de ces deux canaux. **Depuis le retrait de ntfy (issue #993),
  il n'existe plus aucun canal de repli** pour une telle installation : une
  issue traitée par un watcher Windows en service, sans session de bureau,
  ne produit alors aucune notification perceptible — seule la trace dans le
  journal watcher et le commentaire de clôture de l'issue restent
  disponibles.
- **Notification locale sur une machine Windows SEULE** (pas de ThinkPad
  CCL lançant `new_issue.py` pour centraliser) : le réglage `NOTIFIER_LOCAL`
  du `.conf` (défaut `true`, clé lue par `watcher.py`) doit rester à `true`
  côté CCW pour que ce watcher émette lui-même bip/bulle à la fin de chaque
  issue. Sur une installation à deux postes (ThinkPad CCL + PC CCW),
  `NOTIFIER_LOCAL=false` est au contraire recommandé côté CCW, pour laisser
  `new_issue.py` (lancé sur le ThinkPad) centraliser toutes les
  notifications sans doublon — voir §16 et `app/notifications_poller.py`.
  Rappel : CCL/CCW ne modifie jamais `configs/*.conf` lui-même (ce réglage
  est réservé à Alain, voir §11).

> `mode_scratch` (lecture active, voir §5) a longtemps manqué de cette
> provision automatique (introduit par #327, oublié de `nouveau_projet.LABELS`
> jusqu'à #785) : sur un dépôt où le label n'a jamais été créé à la main,
> `creer_issue_gh` le retirait silencieusement (même repli que #648/#768
> ci-dessus) et l'issue s'exécutait en lecture seule sans que rien ne le
> signale — voir l'écart MODE déclaré/retenu journalisé et commenté sur
> l'issue (§5) depuis #785, qui détecte désormais ce cas (et tout autre
> label de mode manquant) au lancement.

> **Ajouter un label** (issue #816) : il suffit de l'ajouter à
> `labels_github.LABELS`. Chaque watcher (CCL et CCW, même `watcher.py`) le
> crée de lui-même sur son dépôt au démarrage du processus — les quatre
> incidents ci-dessus (`sans-redacteur`, `agent-claude`/`agent-vibe`,
> `mode_scratch`) venaient tous de labels restés absents de dépôts déjà
> provisionnés jusqu'à un `gh label create` manuel. Pour ne pas attendre le
> prochain redémarrage de chaque watcher, `python3 rattraper_labels.py`
> applique la même vérification tout de suite à tous les projets déclarés
> (`configs/*.conf`). Dans les deux cas : idempotent, jamais de modification
> ni de suppression d'un label déjà présent.

---

## 5. Modes lecture seule / lecture active / écriture

Le watcher pilote un MODE à trois valeurs, déduit des labels de l'issue par
ordre de priorité : `mode_write` (écriture) > `mode_scratch` (lecture
active) > aucun des deux (lecture seule, défaut).

**Lecture seule (défaut)** — CCL peut lire, analyser, grep, rapporter. Ne
peut PAS écrire de fichier ni exécuter de commande modifiant le système.
Idéal pour : diagnostics, audits, lectures de fichiers, comptages.

> ⚠️ **Aucun script ne s'exécute en lecture seule (issue #722).** En dehors
> d'une courte allowlist (`git fetch`, `git pull --ff-only`, et l'équivalent
> CCW de chargement d'assembly), tout le reste est bloqué derrière une
> approbation interactive inatteignable en session non-interactive —
> `python3`, `pytest`, un shell script, peu importe le langage : aucune
> exception. Une tâche qui doit **exécuter** un script d'analyse, de
> simulation ou de mesure, sans toucher au projet, doit choisir la
> **lecture active** (`| MODE | lecture active |`, ci-dessous) ; une tâche
> qui doit exécuter un script **modifiant** le projet doit choisir
> l'**écriture** (`| MODE | écriture |`).

**Lecture active (`mode_scratch`)** — CCL peut écrire, mais **UNIQUEMENT**
dans un dossier scratch dédié (`/tmp/bridge_scratch_<projet>/`, détruit
après la tâche), jamais dans le projet. Utile aux outils d'analyse qui
exigent un vrai fichier de config sur disque. Le livrable attendu reste un
**rapport**, comme en lecture seule — ce mode n'autorise pas de modifier le
projet. Défense en profondeur : une consigne de prompt interdit toute
écriture hors du scratch, et une vérification technique après coup détecte
et restaure automatiquement toute écriture malgré tout survenue dans le
projet (échec marqué `needs-human`). **Indisponible pour l'agent `vibe`**
(issue #761) : l'outil n'a aucun moyen d'ouvrir le scratch en écriture sans
ouvrir aussi le projet — une issue en lecture active sur un projet réglé
sur cet agent échoue.

**Mode écriture (`mode_write`)** — CCL peut modifier des fichiers, exécuter
des commandes, faire des commits git. Garde-fous automatiques :
- Backup pinné **avant** toute modification — commit git fait par le
  **watcher lui-même**, juste avant de lancer CCL (issue #846), sauf
  commande de sauvegarde personnalisée dans `CMD_BACKUP` (issue #847 :
  une valeur vide ou la commande standard écrite par `nouveau_projet.py` —
  `git add -A && git commit -m "avant-<description>" --allow-empty`, quel
  que soit le message — ne compte pas comme personnalisée et laisse le
  watcher committer ; seule une commande réellement différente, ex.
  alchess, reste la consigne que CCL exécute lui-même)
- **JAMAIS `git push`** — Alain pousse lui-même après vérification. Depuis
  l'issue #981 (SEC-026), ce n'est plus seulement une consigne de prompt :
  CCL n'a techniquement plus accès à GitHub (ni jeton, ni config `gh`, ni
  aide d'identification git) et tout `git push` est refusé par un wrapper
  posé en tête de PATH, en mode écriture comme en lecture active — détail
  et limites (pas un bac à sable, exception du rôle « chef ») dans
  `docs/contexte/lancement_agent.md`.
- Aucune commande destructrice sans demande explicite
- Périmètre strict : CCL ne travaille que dans le dossier configuré
- Avertissement best-effort « Succès sans commit » (issues #764/#856) :
  signalé dans le commentaire de clôture si un succès ne laisse AUCUN commit
  propre à la tâche depuis le HEAD d'avant traitement (en excluant le commit
  de sauvegarde du watcher seulement s'il en a réellement fait un — jamais
  par position, pour ne pas se tromper sur un projet à `CMD_BACKUP`
  personnalisée comme alchess, qui n'en a aucun). Ton neutre, jamais
  bloquant : peut être parfaitement légitime (rien à modifier).

> `configs/*.conf` reste interdit à l'écriture **quel que soit le mode**
> (lecture active comme écriture) — garde-fou technique, voir §11.

---

## 6. Champs spéciaux dans le corps de l'issue

Le watcher lit ces champs dans le tableau markdown de l'en-tête :

| Champ | Valeur | Effet |
|-------|--------|-------|
| `MODE` | `lecture`, `lecture active` ou `écriture` | Défaut `lecture` si absent/non reconnu. Voir §5 pour le comportement de chaque mode. |
| `PRIORITE` | `haute` ou `critique` | Retry infini (au lieu de 3 max) |
| `TIMEOUT` | ex. `600s` | Surcharge le défaut du projet (`TIMEOUT_CLAUDE` du `.conf`), au moins 900 s en écriture si absent (issue #752) ; à toujours fixer explicitement |
| `MODELE` | une des valeurs reconnues (`app/projets.py`) : `claude-sonnet-5`, `claude-opus-4-8`, `claude-haiku-4-5`, `claude-fable-5` | Force un modèle CCL spécifique pour cette issue |
| `PROJET` | ex. `bridge_agent` | Détection d'incohérence par `new_issue.py`. Claude Chat doit l'inclure dans toutes les issues qu'il génère, avec le nom exact du projet cible. |
| `TYPE` | `chef` ou `ouvrier` | Identifie le rôle de l'issue dans le pattern multi-agent (voir §14). `chef` = orchestre les ouvriers. `ouvrier` = sous-tâche créée par le chef. Absent = issue normale. |
| `SUITE_DE` | ex. `#5` | Indique que cette issue fait suite à l'issue #N — préfixer alors aussi le titre par `Suite #N : `. Absent = issue inédite. |
| `RELANCE` | ex. `#612` | **Spécifique à `issues_inbox/`**, voir §3.14 — détourne le fichier déposé vers la correction/relance de l'issue #N déjà ouverte plutôt que de créer une nouvelle issue. |
| `REDACTEUR` | ex. `bridge_agent` | **Spécifique à `issues_inbox/`**, voir §3.4 pour la règle complète — nom du projet depuis le contexte duquel Claude Chat a rédigé l'issue, validé pour cohérence avec `PROJET`. À toujours renseigner par Claude Chat. |
| `COMPLEXITE` | **uniquement** `rapide` / `court` / `normal` / `lourd` — aucun autre mot | **Obligatoire dans toute issue, quel que soit le MODE** (lecture, lecture active, écriture) — estimée par Claude Chat au moment de rédiger l'issue, jamais omise. 4e dimension de la calibration automatique du TIMEOUT (voir §19). `Absent ou non reconnu = normal` est un **repli technique du code**, pas un choix de rédaction légitime (voir encadré ci-dessous, issue #843). |
| `RESEAU` | `oui` ou `non` | Tag réseau pour la calibration TIMEOUT (voir §19) : `oui` = issue impliquant de lourdes opérations réseau, `non` = purement locale. Optionnel. |
| `INTERACTIF` | `oui` | **Spécifique à `issues_inbox/`** (étude #888, étape 1 — issue #900) — pose le label `mode_interactif` à la création, sur le même principe que `MODE` ci-dessus. Toute autre valeur ou champ absent : issue automatique, sans rejet. N'arme encore rien au lancement de CCL à cette étape ; exclut seulement l'issue de la calibration automatique du TIMEOUT. Jamais retenu en lecture seule ni sur une issue destinée à Windows, voir §4. |
| `PRIORITE_CPU` | `basse` | **CCL (Linux) uniquement**, issue #1004 — lance CCL avec une priorité **PROCESSEUR** basse (`nice`), héritée par tous les processus qu'il démarre (tests, builds), pour ne pas ralentir une autre tâche du poste (ex. une partie d'échecs Stockfish). Sans rapport avec le champ `PRIORITE` ci-dessus (nombre d'essais) — noms volontairement distincts. Absent, vide, `normale` ou toute autre valeur : priorité normale, comportement inchangé (défaut), sans rejet de l'issue. Niveau exact réglable par la clé `NICE_PRIORITE_BASSE` du `.conf` (défaut 15, échelle `nice` 0-19) ; `nice` introuvable dans le PATH → repli en priorité normale avec un simple avertissement journalisé, jamais un blocage du lancement. Couvre le chemin automatique ET le mode interactif tmux (§4) ; exclu de la calibration automatique du TIMEOUT (§19), comme `INTERACTIF`. |

> ⚠️ **`COMPLEXITE` obligatoire, quatre valeurs exactes (issue #843).** Une
> mesure sur ~1500 issues fermées des dépôts du système montre ce champ
> absent dans plus de la moitié des issues de plusieurs projets, et des
> valeurs hors liste ailleurs — le code range alors tout cela
> silencieusement dans `normal`, ce qui fausse la calibration du TIMEOUT.
> **Claude Chat doit donc inclure `| COMPLEXITE | <valeur> |` dans TOUTE
> issue qu'il rédige**, quel que soit le MODE, en choisissant **exactement**
> l'un de ces quatre mots — tout autre mot est interdit :
>
> - `rapide` (durée médiane ≈ 2-5 min en écriture) — correction ponctuelle
>   dans un seul fichier, sans test ni build : un libellé, une valeur de
>   config, une couleur CSS.
> - `court` (≈ 5-15 min en écriture) — modification simple limitée à 2-3
>   fichiers, sans refonte ni ajout de tests.
> - `normal` (≈ 10-35 min en écriture) — plusieurs fichiers, ajout ou
>   adaptation de tests, ou modification touchant à la fois le serveur et
>   une page/l'IHM.
> - `lourd` (≈ 20-60 min en écriture) — refonte ou migration,
>   mesure/analyse portant sur un périmètre étendu, ou tâche impliquant un
>   build/une installation longue.
>
> Ces fourchettes (issue #1007, étude #1006 sur 1767 tentatives) concernent
> le **mode écriture** — la lecture et la lecture active restent nettement
> plus courtes, n'exécutant ni test ni build. Un projet dont la suite de
> tests est elle-même très longue (ex. `alchess`, `chesscoach`) doit plus
> volontiers être évalué `lourd` dès qu'une tâche en écriture doit la
> lancer : la durée des tests domine alors largement celle de la
> modification elle-même.
>
> **En cas d'hésitation entre deux valeurs, toujours choisir la plus
> élevée** : une issue sous-estimée (TIMEOUT trop court, échec par
> dépassement) coûte plus cher qu'une issue surestimée.

Format dans le corps :
```markdown
| PRIORITE   | haute |
| TIMEOUT    | 600s  |
| MODELE     | claude-opus-4-8 |
| PROJET     | bridge_agent |
| COMPLEXITE | court |
```

> ⚠️ **Claude Chat doit toujours inclure** `| PROJET | <nom> |` dans l'en-tête
> des issues qu'il génère, avec le nom exact du projet cible
> (`bridge_agent`, `alchess`, `ff_galerie`).

> ℹ️ Le champ `| LABELS | … |` demande des labels GitHub additionnels, en
> plus de ceux posés d'office — voir `construire_labels()` dans
> `scripts/watcher_issues_inbox.py`.

---

## 7. Périmètre par projet

CCL est contraint à un répertoire précis par projet — il refuse de travailler
hors périmètre même si l'issue le demande explicitement :

> ℹ️ **Projet à périmètre dynamique (`PERIMETRE_DYNAMIQUE=true`) et dossier
> propre à l'outil (issue #833).** Pour ce type de projet (ex.
> `diagnostique_programme`, un outil d'audit qui analyse d'AUTRES dépôts, son
> code vivant dans son propre `REP_TRAVAIL`), le périmètre d'écriture et le
> `cwd` restent le seul `REPO_CIBLE` de l'issue. Mais quand `REP_TRAVAIL` est
> DISJOINT de `REPO_CIBLE` (ni identique, ni l'un contenu dans l'autre), il
> reste accessible en LECTURE et EXÉCUTION SEULEMENT — notamment pour
> importer ou lancer le code de l'outil lui-même (`PYTHONPATH`) — jamais en
> écriture. Ce confinement reste, comme pour le scratch de la lecture active
> (#327, §5), une CONVENTION DE PROMPT complétée par une détection technique
> après coup (empreinte `git status --porcelain -uall` avant/après la
> tentative) : une écriture détectée dans ce dossier est restaurée, l'échec
> est DÉFINITIF (pas de nouvelle tentative) et le label `needs-human` est
> posé. Comme pour ce même garde-fou #327, **les fichiers ignorés par git ne
> sont PAS détectés** (`git status` ne les voit pas sans `--ignored`).
> Agent `vibe` : jamais ouvert (aucune option de lecture seule par
> répertoire côté `vibe`) — un projet dynamique réglé sur cet agent reste
> incapable de lire/exécuter son propre code quand il est hors `REPO_CIBLE`.

> ℹ️ **Projet à périmètre dynamique : issue visant le dépôt du projet
> lui-même traitée comme un projet normal (issue #837).** Quand `REPO_CIBLE`
> d'une issue désigne EXACTEMENT `REP_TRAVAIL` (chemin résolu identique —
> cas de `diagnostique_programme` développant son propre code), cette issue
> précise suit les règles d'un projet à périmètre FIXE : worktree isolé
> (#337) et parallélisme selon `MAX_WRITE_PARALLELE`, verrou, commit de
> sauvegarde, contrôles habituels — `REPO_CIBLE` est alors seulement vérifié
> (même dossier), sans autre effet. Pour TOUTES LES AUTRES issues de ce même
> projet (`REPO_CIBLE` absent, différent, ou imbriqué dans un sens ou
> l'autre avec `REP_TRAVAIL`), le traitement reste celui décrit ci-dessus :
> direct dans `REP_TRAVAIL`, sans worktree ni parallélisme —
> `MAX_WRITE_PARALLELE` n'a alors AUCUN effet sur elles.

<!-- DEBUT:TABLEAU_PERIMETRE_PROJETS (généré automatiquement par regenerer_tableaux_projets.py
     depuis configs/*.conf — issue #571 ; ne pas éditer cette zone à la main,
     lancer `python3 regenerer_tableaux_projets.py` après toute création/suppression
     manuelle de projet) -->
| Projet | Périmètre autorisé |
|--------|-------------------|
| `actualise` | /home/alain/Actualise |
| `alchess` | /home/alain/NicLink |
| `annuairetoken` | /home/alain/AnnuaireToken |
| `apiselect` | /home/alain/ApiSelect |
| `bloc_score` | /home/alain/Bloc_score |
| `bridge_agent` | /home/alain/Bridge_Agent |
| `chesscoach` | /home/alain/ChessCoach |
| `diagnostique_programme` | /home/alain/Diagnostique_Programme |
| `ecole` | /home/alain/Ecole |
| `ff_galerie` | /home/alain/FF_Galerie |
| `gestionmail` | /home/alain/GestionMail |
| `relecture_bridge` | /home/alain/Relecture_Bridge |
| `rummikub` | /home/alain/Rummikub |
| `scrabble` | /home/alain/Scrabble |
| `testvibe` | /home/alain/Testvibe |
<!-- FIN:TABLEAU_PERIMETRE_PROJETS -->

---

## 8. Sécurité

Seul un auteur autorisé (`auteurs_autorises()` dans `watcher.py`) peut faire
traiter une issue — quel que soit le label posé dessus. Une issue par
ailleurs éligible (bons labels) mais d'auteur non autorisé est ignorée, quel
que soit le mode (lecture, écriture, bootstrap CCW).

**Identifiant GitHub paramétrable (issue #859).** Bridge_Agent est pensé
pour être installé par quelqu'un d'autre qu'Alain (compte GitHub différent) :
`auteurs_autorises()` ne contient plus `AlainDelree` en dur, mais le compte
renvoyé par `identite.compte_github()` — module `identite.py` à la racine du
dépôt, SEULE source de vérité pour cette valeur (également utilisée comme
propriétaire par défaut du dépôt dans `nouveau_projet.py`). Deux sources,
dans cet ordre de priorité :
1. `identite_locale.conf` à la racine du dépôt (gitignoré, jamais committé —
   format `CLÉ = valeur` comme `configs/*.conf`, mais délibérément HORS de ce
   dossier : §12 interdit à CCL/CCW toute écriture dans `configs/*.conf`, et
   ce fichier doit pouvoir y échapper même par accident) :
   `COMPTE_GITHUB = <login GitHub à utiliser>`.
2. à défaut : le compte `gh` connecté localement (`gh api user --jq
   .login`). Sur la machine d'Alain, c'est déjà `AlainDelree` —
   comportement inchangé sans rien configurer de plus.

Si aucune des deux sources ne fournit de valeur (ex. `gh` absent ou non
authentifié, et aucun `identite_locale.conf`), `auteurs_autorises()` renvoie
un ensemble **vide** — jamais `AlainDelree` par défaut ni « tout le monde » :
le watcher refuse alors de démarrer (`verifier_identite_demarrage()` dans
`main()`, `sys.exit` explicite) plutôt que de tourner en rejetant
silencieusement chaque issue. Même principe pour l'utilisateur SSH par
défaut du PC fixe CCW (`app/ccw.py`) : `identite.utilisateur_ssh_defaut()`
lit `UTILISATEUR_SSH` dans `identite_locale.conf`, à défaut retombe sur le
repli historique `AlainW` (seule installation existante à ce jour, sans
équivalent auto-détectable comme `gh`).

### 8.1 Mise à jour automatique facultative du dépôt au démarrage de `new_issue.py` (issue #868)

Sur le PC fixe d'Alain, un service CCW rafraîchit le clone de l'outil avant
chaque cycle de watcher (`rafraichir_depot()`, issue #185). Une installation
locale sans ce service (ex. un ami, poste Windows seul) n'a aucun équivalent :
sans action manuelle (`git pull --ff-only`), elle ne reçoit jamais les
correctifs publiés par Alain.

**Réglage facultatif, désactivé par défaut**, dans `identite_locale.conf`
(racine du dépôt, gitignoré — §8 ci-dessus) :
```
MAJ_AUTO_DEPOT          = oui        # active la fonctionnalité (absent/toute
                                      # autre valeur = désactivé, comportement
                                      # inchangé pour les installations
                                      # existantes d'Alain)
MAJ_AUTO_DEPOT_REMOTE   = <remote>   # facultatif, défaut : celui du dépôt
MAJ_AUTO_DEPOT_BRANCHE  = <branche>  # facultatif, défaut : celle du dépôt
MAJ_AUTO_DEPOT_DELAI    = <secondes> # facultatif, défaut : 30 (issue #872)
```
`MAJ_AUTO_DEPOT_REMOTE`/`MAJ_AUTO_DEPOT_BRANCHE` permettent à un ami qui
personnalise sa propre copie, sur sa propre branche, de malgré tout suivre
les mises à jour d'Alain sans toucher à sa branche de travail (ex.
`MAJ_AUTO_DEPOT_REMOTE = upstream`, `MAJ_AUTO_DEPOT_BRANCHE = master`).

**Comportement, une fois activé** (`watcher.tenter_maj_auto_demarrage()`,
appelé par `new_issue.py` juste avant de démarrer le serveur Flask) :
réutilise `rafraichir_depot()` — même sécurité par construction
(`--ff-only`, jamais rien écrasé) — avec des garanties supplémentaires
propres à ce contexte de démarrage : **renonce sans même tenter le pull si
le dépôt contient la moindre modification non enregistrée**, même dans les
cas où le pull resterait lui-même sans danger — une copie personnalisée par
un tiers ne doit jamais être altérée. Une divergence d'historique (commit
local non poussé) est elle aussi ignorée proprement (fast-forward
impossible).

**Révisé par l'issue #872** (faux « échec : délai dépassé (8 s) sur git
pull » constaté sur un PC Windows au démarrage de session, alors que le
dépôt avait en réalité bien avancé) :
- le délai du `git pull` passe de 8 s (bien trop court à l'ouverture de
  session : réseau, antivirus et autres tâches de démarrage ralentissent
  probablement `git` à ce moment précis — SUPPOSÉ, cohérent avec
  l'observation mais jamais confirmé faute de pouvoir reproduire depuis un
  environnement Linux) à **30 s par défaut**, réglable via
  `MAJ_AUTO_DEPOT_DELAI` ;
- en cas de délai dépassé, tout l'arbre de process du `git pull` (pas
  seulement son process de tête — limite documentée de
  `subprocess.run(timeout=…)`) est arrêté proprement (`_arreter_arbre_pull`),
  puis HEAD est comparé avant/après : **si le dépôt a malgré tout avancé, le
  résultat est annoncé comme une mise à jour réussie**, jamais comme un
  échec — fin du faux « échec » constaté ;
- si rien n'a avancé, le statut dépend de la sûreté de l'état du dépôt :
  état propre et sans verrou résiduel (cas normal, « réseau lent ») →
  ignoré, sans alarme ; un `index.lock` résiduel n'est supprimé QUE si
  l'arrêt du process qui l'a posé est CONFIRMÉ (jamais par simple ancienneté
  supposée, et jamais un verrou déjà présent AVANT la tentative) — sinon le
  résultat reste un échec explicite, pour ne jamais masquer un état
  incertain ;
- si l'échec est jugé transitoire (délai dépassé ou réseau indisponible),
  `tenter_maj_auto_demarrage()` retente automatiquement une fois, après une
  courte pause — utile si le réseau devient disponible quelques secondes
  après le premier essai, cas typique d'un démarrage de session.

**Rien n'est silencieux** : le résultat de chaque tentative (à jour, mis à
jour avec la liste des fichiers changés, ignoré avec sa raison, échec avec
sa raison) est à la fois affiché sur la sortie standard de `new_issue.py`
(capturée dans `logs/new_issue-session.log` sous l'installeur de démarrage
de session Windows) et exposé dans l'interface elle-même, en bandeau
(`app.config["MAJ_AUTO_DEPOT"]` → `app/vues.py::index()` →
`templates/fragments/bandeaux.html`). Après une mise à jour réelle, ce même
message rappelle explicitement que les watchers déjà démarrés tournent
encore sur l'ancien code tant qu'ils ne sont pas relancés.

**Corrigé par l'issue #875** : le message de réussite contient une flèche
« → » entre deux numéros de commit abrégés — sur un PC Windows, la console
encode par défaut en cp1252, qui ne sait pas l'écrire ; redirigée vers
`logs/new_issue-session.log` par le superviseur de session Windows
(`provisioning/windows/surveiller_processus_session.ps1`), cette sortie
levait une `UnicodeEncodeError` qui arrêtait `new_issue.py` en plein
affichage, juste après cette mise à jour — perdant le message (et le
bandeau) qu'elle venait précisément d'annoncer. Corrigé par un forçage
UTF-8 de la sortie (variables d'environnement côté superviseur + repli
défensif `watcher.forcer_utf8` dans `new_issue.py` lui-même, issue #698) —
voir `provisioning/windows/DEMARRAGE_SESSION_WINDOWS.md` §6.

### 8.2 Copie non-propriétaire du dépôt de l'outil (issue #869)

Sur la machine d'Alain, créer ou supprimer un projet (`nouveau_projet.py`,
`supprimer_projet.py`, bootstrap CCW) régénère les tableaux §2/§7 de
**ce document** depuis `configs/*.conf`, puis les committe et les pousse
automatiquement sur le dépôt Bridge_Agent (`regenerer_tableaux_projets.
committer_pousser_doc()`, issue #645) — voulu : Alain est propriétaire de ce
dépôt.

Sur une copie de l'outil tenue à jour par `git pull --ff-only` (§8.1,
`MAJ_AUTO_DEPOT`) chez un tiers sans droits d'écriture sur ce dépôt (ex. ami
sur PC Windows seul, issue #868), ce même comportement aurait trois effets
indésirables : les tableaux seraient réécrits avec les seuls projets du
tiers (perdant ceux d'Alain) ; un commit local créerait une divergence
d'historique qui casserait tous les `git pull --ff-only` suivants
(fast-forward impossible) ; et le push échouerait — ou, pire, écraserait la
doc d'Alain si les droits d'écriture étaient accordés par erreur.

**Réglage facultatif, désactivé par défaut**, dans `identite_locale.conf`
(racine du dépôt, gitignoré — §8 ci-dessus) :
```
COPIE_NON_PROPRIETAIRE = oui   # active le réglage (absent/toute autre valeur
                                # = désactivé, comportement STRICTEMENT
                                # inchangé pour les installations d'Alain)
```

**Comportement, une fois activé** (`identite.copie_non_proprietaire()`,
consulté par `nouveau_projet.mettre_a_jour_doc()`, `supprimer_projet.
mettre_a_jour_doc()` et le bootstrap CCW, `app/projet_ccw.py`) : plus aucune
écriture dans `BRIDGE_AGENT_DOC.md`, plus aucun commit ni push de ce
document. À la place, les tableaux des projets de CETTE machine (mêmes
informations que les tableaux §2/§7, générées depuis les mêmes
`configs/*.conf`) sont écrits dans `PROJETS_LOCAUX.md`, fichier **local,
gitignoré, jamais committé** (`regenerer_tableaux_projets.
regenerer_local()`, réutilise tel quel le mécanisme de régénération de
`regenerer()` — `lire_projets`/marqueurs HTML/bump de date — sur ce fichier
distinct plutôt que de le dupliquer). Ce fichier peut être donné tel quel à
l'assistant de l'utilisateur (Mistral Vibe, Claude…) pour qu'il connaisse
les noms valides de ses projets.

**Rien n'est présenté comme une erreur** : le résultat de la création/
suppression d'un projet annonce l'écriture du fichier local en une ligne
(étape « Documentation », ex. « liste des projets écrite dans
PROJETS_LOCAUX.md, doc de l'outil inchangée (COPIE_NON_PROPRIETAIRE) ») —
jamais de « push échoué » ni d'étape « Commit doc Bridge_Agent » (absente
dans ce cas). La copie reste identique à celle d'Alain, et `MAJ_AUTO_DEPOT`
(§8.1) continue de fonctionner.

**Correctif du faux message d'échec (issue #870)** : jusque-là,
`creer_projet()`/`supprimer_projet()` renvoyaient `doc_commit_statut = None`
dans ce cas précis (aucun commit jamais tenté, donc aucun statut
`committer_pousser_doc()` à rapporter) — mais les deux consommateurs côté
interface (`afficherRappelGit` dans `static/js/app.js`, `messageStatutCommitDoc`
dans `static/js/config.js`) traitaient `None` comme un échec, affichant un
encadré orange « Action requise — dépôt Bridge_Agent » ou un message
affirmant un commit/push automatique qui n'avait jamais eu lieu. Corrigé en
renvoyant un statut explicite `doc_commit_statut = "non_applicable"` dans ce
cas, désormais reconnu par les deux consommateurs (aucun encadré, aucun
message de commit).

**Garde-fou général envisagé, pas implémenté (issue #869)** : refuser tout
push de `BRIDGE_AGENT_DOC.md` vers un dépôt distant dont l'utilisateur
n'est pas propriétaire, sans dépendre d'un réglage explicite — nécessiterait
de déterminer de façon fiable le propriétaire du remote `origin` (ex.
comparer `identite.compte_github()`/le compte `gh` connecté à l'organisation/
utilisateur du remote), ce qui dépasse une petite modification ; laissé en
l'état, à discuter séparément.

### 8.3 Visibilité par défaut du dépôt créé (issue #879)

Le formulaire « Nouveau projet » propose une case « Dépôt public » (issue
#528) pour choisir la visibilité du dépôt GitHub s'il doit être créé —
historiquement **cochée par défaut** (dépôt public), un bon choix pour
l'installation d'Alain. Sur une copie non-propriétaire de l'outil (§8.2
ci-dessus, `COPIE_NON_PROPRIETAIRE = oui`), un dépôt public par défaut est en
revanche risqué : le contenu d'un projet d'un tiers n'a pas à devenir public
par simple oubli.

**Réglage facultatif**, dans `identite_locale.conf`, qui PRIME sur
`COPIE_NON_PROPRIETAIRE` dans les deux sens :
```
DEPOT_PRIVE_PAR_DEFAUT = oui   # privé par défaut, MÊME SANS COPIE_NON_PROPRIETAIRE
                                # (ex. Alain, qui voudrait ce choix sur SA
                                # propre installation)
DEPOT_PRIVE_PAR_DEFAUT = non   # public par défaut, MÊME AVEC COPIE_NON_PROPRIETAIRE
# absent (cas normal) : repli sur la règle de §8.2 — public par défaut, SAUF
# sur une copie non-propriétaire (privé par défaut dans ce seul cas)
```

**Résolu par `identite.depot_public_par_defaut()`**, lu par
`app/vues.py::index()` (variable de template `depot_public_par_defaut`,
consommée par `templates/fragments/modale_nouveau_projet.html` — case
cochée/décochée et libellé — et par `fragments/scripts.html` →
`window.DEPOT_PUBLIC_PAR_DEFAUT`, repris par `ouvrirNouveauProjet()`
dans `static/js/app.js` à chaque ouverture du modal) et par
`nouveau_projet.creer_projet()` (quand son paramètre `public` est omis —
la route Flask `POST /nouveau-projet`, elle, transmet toujours un booléen
explicite reflet de la case).

Le **libellé de la case est adapté à sa valeur par défaut** pour qu'il ne
contredise jamais son état réel : « Dépôt public (décocher pour un dépôt
privé) » quand cochée par défaut (comportement historique inchangé) ;
« Dépôt public (cocher pour un dépôt public ; privé par défaut sur cette
installation) » quand décochée par défaut — dans ce second cas,
l'avertissement ⚠ sous la case (permissions GH_TOKEN requises sur un dépôt
privé) est déjà visible sans action de l'utilisateur. La valeur
effectivement envoyée au serveur et appliquée à la création (`gh repo
create --public`/`--private`) suit toujours l'état réel de la case —
jamais un défaut codé en dur qui l'ignorerait — et le compte-rendu de
création (étape « Dépôt GitHub ») indique explicitement « créé (public) »
ou « créé (privé) ».

### 8.4 Agent sans accès GitHub, refus technique du push (issue #981, SEC-026)

Avant cette issue, l'interdiction de `git push` (§5) et le respect du
périmètre ne reposaient que sur une consigne de prompt et sur
`consignes/globales.md` : l'agent (lancé avec `--dangerously-skip-
permissions`, sans la moindre demande de confirmation) recevait une copie
INTÉGRALE de l'environnement du watcher, donc les mêmes identifiants
GitHub personnels qu'Alain. Deux mesures techniques, agents **Linux**
uniquement (CCL — CCW/Windows hors périmètre de cette issue, voir
`docs/contexte/lancement_agent.md`), appliquées en `mode_write` et
`mode_scratch` (les deux seuls modes qui désarment les permissions de
Claude Code), **sauf pour le TYPE « chef »** (§14 — a besoin de `gh issue
view` pour attendre la fermeture des issues qu'il crée, garde donc
l'environnement normal) :

1. **Environnement nettoyé** (`watcher._env_github_neutralise()`) :
   GH_TOKEN/GITHUB_TOKEN retirés, `GH_CONFIG_DIR` redirigé vers un dossier
   dédié toujours vide (neutralise la config `gh` ET le jeton de trousseau
   qu'elle référence), aide d'identification git réinitialisée
   (`GIT_CONFIG_COUNT`/`KEY`/`VALUE`, sans toucher au `~/.gitconfig` réel,
   partagé avec les push manuels d'Alain).
2. **Refus technique du push** : un wrapper `git` minimal
   (`scripts/git_wrapper_sans_push/git`) est placé en tête du `PATH` transmis
   à l'agent — il refuse toute invocation dont la sous-commande est `push`
   (y compris détournée, ex. `git -C <dossier> push`) et délègue tout le
   reste au vrai `git`, trouvé plus loin dans le PATH d'origine. N'affecte
   QUE le PATH de ce lancement précis — jamais celui d'Alain, jamais les
   crochets existants (le `pre-push` d'Alain n'est jamais atteint puisque le
   wrapper bloque avant d'invoquer le vrai `git` ; le `post-commit` de
   Relecture_Bridge continue de se déclencher normalement, `git commit`
   n'étant pas concerné).

**Limites assumées, pas un bac à sable** : ce nettoyage vaut contre
l'erreur (un `git push` lancé par accident ou par une consigne mal suivie),
pas contre un agent qui chercherait délibérément à le contourner (chemin
absolu vers le vrai binaire `git`, alias git personnalisé, agent SSH
laissé actif). L'agent garde par ailleurs un accès normal au réseau et au
reste du système — seul GitHub lui est retiré. Détail complet, essai réel
de lancement et résidus non traités : `docs/contexte/lancement_agent.md`.

---

## 9. Accès externe

**Lire la doc par curl** (le dépôt est public, pas d'authentification requise) :
```bash
curl -sL https://raw.githubusercontent.com/AlainDelree/Bridge_Agent/master/BRIDGE_AGENT_DOC.md
```

⚠️ **Cache CDN après un push très récent.** Dans les toutes premières minutes
suivant un `git push` sur `BRIDGE_AGENT_DOC.md`, `curl` peut encore servir
une version mise en cache par le CDN GitHub. Si le contenu lu ne semble pas
refléter un push très récent, ajouter un paramètre anti-cache avant de
conclure à une absence réelle du contenu :
```bash
curl -sL "https://raw.githubusercontent.com/AlainDelree/Bridge_Agent/master/BRIDGE_AGENT_DOC.md?nocache=$(date +%s)"
```

---

## 10. Structure du dépôt Bridge_Agent

Arborescence et détail de l'architecture technique interne : voir `ARCHITECTURE.md`.

**Agent d'exécution par projet** (clé `AGENT` du `.conf`, issue #759) :
`claude` par défaut. Un second agent, `vibe` (Mistral Vibe), est disponible
depuis l'issue #760 — son profil d'écriture versionné et la procédure de
déploiement (profil TOML + dossiers de confiance) vivent dans
`provisioning/vibe/` (voir `provisioning/vibe/README.md`). Basculer un
projet dessus reste une action manuelle, projet par projet. L'agent qui a
réellement traité une issue est tracé à sa clôture par un label GitHub
dédié (`agent-claude`/`agent-vibe`, issue #768, voir §4).

**Historique du projet** : vit dans `CHANGELOG.md` à la racine, une entrée
par issue (`## <date> — issue #N`), la plus récente en premier — pas dans ce
document. Une issue en écriture n'édite jamais `CHANGELOG.md` directement :
elle écrit sa propre entrée dans un fichier `CHANGELOG-<N>.md` à la racine de
son worktree, fusionné ensuite dans `CHANGELOG.md` par
`scripts/fusionner_changelog.py` — **après** avoir fusionné la branche
worktree dans `master`, jamais avant, et toujours depuis `REP_TRAVAIL`,
jamais depuis le worktree lui-même (détail et raison : `WORKTREES.md` §3).

**Toute issue qui modifie ce document** (`BRIDGE_AGENT_DOC.md`) doit, dans la
même opération, mettre à jour la toute dernière ligne du fichier — format
`*Dernière mise à jour : <date> — ...*` (tiret cadratin juste après la date)
— dont `regenerer_tableaux_projets.py` dépend par regex pour la rafraîchir
automatiquement. Viser la **toute fin du fichier** : une recherche sur
« Dernière mise à jour » remonte d'abord cet exemple-ci, pas le vrai pied de
page, bien plus bas.

---

## 11. Conventions de code

- **Langue** : français pour tout ce qu'Alain et Claude nomment librement
  (identifiants Python, commentaires, clés de config). Anglais conservé pour
  les contrats existants (noms de labels GitHub, drapeaux CLI, mots-clés Python).
- **Issues** : produire titre + corps avec `#Titre:` en première ligne du corps.
  Claude Chat dépose ce contenu dans un fichier `.txt` sous `issues_inbox/`
  (§3) : c'est l'unique méthode de création dont il dispose. **Si aucun outil
  fichier (`bash`, `create_file`, etc.) n'est disponible dans la conversation
  en cours** — donc impossible de produire ce `.txt` — Claude Chat ne cherche
  **jamais** une autre voie de saisie de sa propre initiative : il le
  signale explicitement à Alain (« je n'ai pas d'outil fichier dans cette
  conversation ») et lui demande comment procéder (issue #685, suite à un cas
  constaté sur le projet Rummikub où cette ambiguïté a conduit à présenter le
  texte en clair de bonne foi).
- **Mode par défaut** : lecture seule. N'armer `mode_write` que si la tâche
  demande explicitement une modification de fichier.
- **Scripts PowerShell (`.ps1`) : BOM UTF-8 obligatoire dès la création.**
  Tout fichier `.ps1` contenant des caractères accentués (donc quasiment tous,
  vu la langue française) **doit** commencer par un BOM UTF-8 (octets
  `EF BB BF`) : Windows PowerShell 5.1 — celui installé sur le PC fixe CCW —
  interprète sinon un fichier UTF-8 sans BOM comme de l'ANSI (Windows-1252),
  et le script plante au parsing dès la première exécution.
- **Dogfooding** : Bridge_Agent se développe lui-même via ses propres issues.
- **Niveau de détail des issues (issue #281)** : Claude Chat décrit le
  problème, la cause et l'intention du fix. Il ne rédige pas le code complet
  (blocs Avant/Après, implémentations entières) : CCL lit les fichiers
  source et fait l'implémentation lui-même. **Exception tolérée** : un
  snippet de 1-2 lignes si la syntaxe est non-triviale ou si l'intention
  serait ambiguë sans exemple.
  - *Mauvais exemple* : fournir les trois méthodes complètes Avant/Après
    pour un fix pywebview de navigation différée.
  - *Bon exemple* : « Dans `api.py`, pour les trois méthodes de navigation,
    différer l'appel dans un thread daemon avec `time.sleep(0.05)` avant
    de naviguer. »
- **Outil externe demandé (issue #897)** : si la tâche décrite exige un
  outil externe (ex. un linter d'audit), Claude Chat précise dans l'issue
  quoi faire s'il est absent côté CCL/CCW — environnement temporaire, ou
  arrêt et signalement (règle complète, destinée à CCL/CCW, dans
  `consignes/globales.md`).
- **Parallélisation `mode_write` (issue #337, information pour les projets
  utilisant Bridge_Agent)** : plusieurs issues `mode_write` d'un même projet
  peuvent tourner **en parallèle**, chacune dans son propre `git worktree`.
  Deux issues touchant les mêmes fichiers ou les mêmes zones de code peuvent
  donc générer un conflit de merge à résoudre manuellement par Alain.
  **Recommandation** : scoper chaque issue sur un périmètre de fichiers aussi
  distinct que possible des autres issues `mode_write` en cours. Une
  `RELANCE` (§3.14) reprend le worktree déjà existant de l'issue ciblée
  plutôt que d'en recréer un neuf. Détail du mécanisme et du workflow de
  fusion : voir [`WORKTREES.md`](WORKTREES.md).

---

## 12. Règles d'usage

### Règle fondamentale : toujours passer par Claude Chat

Toute modification de Bridge_Agent ou des projets associés doit
être initiée par Claude Chat (CC) sous forme d'issue, même pour
les petits changements (une ligne CSS, un label, une couleur).

**Pourquoi :**
- **Traçabilité** : chaque modif a une issue qui explique le pourquoi,
  un diff connu de CC, un commit git pour le retour arrière.
- **Diagnostic** : si une régression apparaît, CC connaît le contexte
  exact de chaque changement récent.
- **Cohérence** : CC maintient une vision globale de l'architecture
  et évite les effets de bord.

**Workflow :**
1. Alain décrit l'idée à CC dans Claude Chat
2. CC dépose un fichier `.txt` dans `issues_inbox/` (§3)
3. CCL exécute, committe, ne pousse pas
4. Alain vérifie (`git show`) et pousse

**Exception :** les modifications de `configs/*.conf` (`PERIMETRE`,
`MOT_DE_PASSE`, `FICHIER_CONTEXTE`, etc.) sont réservées à **Alain seul** —
onglet Configuration de `new_issue.py`, ou directement à la main.
**CCL/CCW ne modifient JAMAIS `configs/*.conf`**, quel que soit le mode
(écriture comme lecture active) et même si l'issue le demande
explicitement en toutes lettres : toute modification survenue malgré tout
est détectée et annulée automatiquement par un garde-fou technique de
`watcher.py` (mécanisme détaillé dans `ARCHITECTURE.md`).

### 12.1 Consignes injectées — architecture à trois couches (issues #209, #211)

Le bridge injecte automatiquement des **consignes** à trois couches dans le
**prompt donné à CCL au moment du traitement de l'issue**, quel que soit le
chemin par lequel l'issue a été créée. Trois couches, de la plus générale à la
plus spécifique, lues dans le dossier `consignes/` (à la racine du dépôt,
communes à tous les projets) :

| Couche | Fichier | Portée | Optionnel ? |
|--------|---------|--------|-------------|
| **Globale** | `consignes/globales.md` | TOUTE issue, tout projet, tout TYPE | **Non** — rappels de sécurité transversaux (ne jamais pousser, backup avant modif, respect du périmètre, abandon immédiat au refus de permission / blocage sans progrès — mais PAS aux opérations longues légitimes qui progressent normalement ; contrainte d'exécution synchrone et bloquante, sans attente différée ni message pour une notification tardive après le rapport final, issue #957) |
| **Type** | `consignes/type_<type>.md` | Issues d'un TYPE donné (ex. `type_chef.md`) | **Oui** — créé à la demande |
| **Projet** | `consignes/projet_<projet>.md` | Issues ciblant un projet donné | **Oui** — créé à la demande |

⚠️ **Pour un Claude en conversation** (celui qui rédige une issue avant de
l'envoyer) : ce tableau décrit une injection qui n'a lieu qu'à l'exécution
(CCL/CCW) — tu ne vois donc pas ce contenu ici. Avant de proposer une issue,
consulte `consignes/globales.md` (rappels de sécurité, garde-fous) via :
```bash
curl -sL "https://raw.githubusercontent.com/AlainDelree/Bridge_Agent/master/consignes/globales.md"
```

**Issues qui dépendent d'une autre (issue #978).** CCL ne fusionne jamais
une autre branche ou un autre worktree d'issue dans le sien — c'est Alain
seul qui fusionne dans `master`. Si l'issue que tu rédiges dépend d'une
issue précédente pas encore fusionnée, écris-le clairement dans son corps
(de quelle issue elle dépend) et utilise le champ `ATTENTE` (§3.16) pour
retarder sa création jusqu'à la fusion de la précédente, en le signalant à
Alain. Si une telle issue est malgré tout lancée trop tôt, CCL s'arrête sur
la partie dépendante, fait seulement l'indépendant et le signale en tête de
son rapport : sois attentif à ce signalement en relisant le rapport.
Exception : si tu veux réellement qu'il fusionne, demande-le explicitement
dans le corps en nommant la branche — CCL signalera alors la fusion avec le
hash du commit obtenu.

### 12.2 Fichiers de contexte : `CONTEXTE.md` et fichiers de domaine (issues #889, #890)

Chaque projet a un `CONTEXTE.md` (chemin donné par `FICHIER_CONTEXTE` du
`.conf`), injecté en tête du prompt CCL — mais **seuls ses 4000 premiers
caractères** : au-delà, rien n'est vu par l'agent. Il ne garde donc que
l'essentiel (règles, architecture, conventions) et un index de fichiers de
détail par domaine, chacun sous `docs/contexte/<domaine>.md` — nom en
minuscules, sans accent, mots séparés par `_` (ex. `onglet_parametre.md`),
pour éviter les doublons de graphie. Chaque fichier de domaine suit la
même règle que `CONTEXTE.md` — état actuel, jamais l'historique — et se
met à jour dans les mêmes conditions (détail : `consignes/globales.md`).
Un sujet déjà tenu à jour ailleurs (section de ce document ou
d'`ARCHITECTURE.md`) n'a pas besoin d'un fichier de domaine dédié :
l'index de `CONTEXTE.md` peut citer directement cette section tant que le
« quand lire » reste utile à l'agent.

⚠️ **Pour Claude Chat, au moment de rédiger une issue touchant un domaine
déjà indexé** : inclure dans le corps de l'issue la ligne `Fichiers de
contexte à lire : <chemins>`, avec le ou les chemins exacts donnés par
l'index de `CONTEXTE.md`. **Pour un domaine nouveau** : demander
explicitement dans le corps la création du fichier (en donnant son nom
exact) et l'ajout de sa ligne à l'index de `CONTEXTE.md`.

**Champ d'en-tête `DOMAINES` (issue #892), en complément de la ligne de
texte libre ci-dessus.** Cette ligne dépend de l'attention de CCL et
d'aucun contrôle ; `| DOMAINES | nom1, nom2 |` (un ou plusieurs noms,
séparés par des virgules, chacun le nom d'un `docs/contexte/<nom>.md`,
§3.3) rend la lecture fiable : le watcher injecte lui-même, juste après le
bloc `CONTEXTE.md` du prompt, une ligne « Lis d'abord : ... » — avec, pour
un fichier manquant, la mention explicite de le créer si l'issue le
demande, sinon de le signaler dans le rapport. Pour un domaine nouveau :
Claude Chat fournit le nom exact dans `DOMAINES` et demande la création du
fichier dans le corps (comme ci-dessus) — un fichier créé sous
`docs/contexte/` est alors systématiquement signalé dans le commentaire de
clôture (liste des créations, avertissement si un nom cité reste
introuvable ou si un fichier créé n'a pas été cité, avertissement sur un
nom quasi identique à un fichier existant). `DOMAINES` reste facultatif et
sa validation TOLÉRANTE : un nom hors convention est ignoré avec
avertissement plutôt que de faire échouer l'issue.

### 12.3 Restructurer le contexte d'un projet (issue #898)

Procédure ponctuelle : `CONTEXTE.md` dépasse 4000 caractères, ou Alain le
demande. Les règles permanentes (limite, convention `docs/contexte/`,
nommage, champ `DOMAINES`) restent en §12.2 et dans `consignes/globales.md`
— ne pas les recopier ici.

1. Mesurer avec `wc -m` ; viser 3700 caractères au plus.
2. Rédiger, depuis le Chat du projet (`REDACTEUR` = `PROJET`), une issue en
   écriture ; au-delà d'environ 50 000 caractères, en faire deux : étude
   en lecture proposant le découpage par domaines, puis implémentation.
3. Demander : un inventaire d'abord (fichiers de contexte, taille,
   références) ; l'ordre imposé des sections (règles, architecture,
   conventions, index avec « quand le lire ») ; un seul emplacement par
   sujet sous `docs/contexte/<domaine>.md` (nommage §12.2), `git mv`
   vérifié sans dépendance code/test sur l'ancien chemin ; le tri du
   contenu — règle vivante dans son fichier de domaine, récit d'issue ou
   historique supprimé si un changelog le couvre (sinon listé pour
   décision), pas d'archive ; README, `ARCHITECTURE.md`, etc. ni déplacés
   ni dupliqués, l'index les cite par section ; vérifier que les mentions
   « à venir » ne sont pas périmées dans le code.
4. Interdire toute valeur sensible (adresse privée, clé, jeton). Un fichier
   de domaine n'est pas un journal : pas de récits datés ou numérotés
   d'issues, seulement ce qui reste vrai — un nom contenant « historique
   », « journal » ou « récit » est un signal d'alerte à examiner.
5. Exiger au rapport : taille finale de `CONTEXTE.md`, fichiers de contexte
   avant et après, ce qui a été déplacé, supprimé ou laissé pour
   décision.
6. Après fusion par Alain, le champ `DOMAINES` (§12.2) peut servir dans les
   issues suivantes.

---

## 14. Délégation Chef → Ouvrier (changement d'environnement)

**Principe :** quand une sous-tâche exige un environnement différent de celui
du CCL en cours (typiquement CCL Linux → CCW Windows), le CCL « chef » crée
lui-même une issue « ouvrier » ciblant le bon environnement via `gh issue
create`, puis surveille sa fermeture avant de livrer sa réponse.

**Quand NE PAS passer par un chef (issue #225) :**

- **Critère de décision** : le chef se justifie quand la tâche comporte du
  travail réel côté Linux (avant et/ou après) dans la même unité de travail.
  Si la TOTALITÉ de la tâche s'exécute sous Windows, créer directement
  l'issue avec `| LABELS | for-windows |` (champ `LABELS`, §6) — pas de chef.
- **Contre-exemple explicite** : un chef qui se contente de créer un ouvrier
  puis d'attendre sa fermeture, sans orchestration réelle, est du surcoût
  pur (deux issues, deux invocations `claude`, TIMEOUT long, attente
  synchrone bloquante).
- **⚠️ Contrepartie opérationnelle** : depuis les issues #709/#711, créer
  une issue `for-windows` par un fichier déposé dans `issues_inbox/` démarre
  automatiquement en arrière-plan le service dédié du projet — mais un
  échec (SSH par exemple) ne fait pas échouer la
  création de l'issue et n'affiche aucun message ; de plus, une issue créée
  par `gh issue create` direct ne bénéficie pas de ce démarrage
  automatique. Vérifier dans l'onglet CCW (§16) que le service est bien
  démarré avant d'envoyer une issue `for-windows` directe ou un ouvrier.

**Ce n'est pas déclenché automatiquement par `watcher.py`** : le chef agit
sur instruction explicite de l'issue qui le mandate (pas de détection auto
du rôle chef). La contrainte d'exécution synchrone et bloquante (attendre la
fermeture des ouvriers avant de conclure) est injectée automatiquement dans
le prompt via `consignes/globales.md` (§12.1) — rien à rappeler dans le
corps de l'issue chef.

**Exception explicite à l'environnement sans accès GitHub (issue #981,
SEC-026, §8.4) :** ce pattern dépend entièrement de `gh issue create` (pour
créer l'ouvrier) et `gh issue view` (pour surveiller sa fermeture) — le
TYPE « chef » est donc la SEULE exception volontaire au nettoyage de
l'environnement et au refus technique du push : une issue détectée comme
`chef` (champ `TYPE` ou préfixe de titre, `deduire_type_issue` dans
`watcher.py`) tourne avec l'environnement GitHub normal, inchangé. Pattern
reconnu comme peu utilisé en pratique (hors certaines issues `for-windows`,
à confirmer au cas par cas) mais gardé tel quel plutôt que supprimé.

**Format des titres :**
- **Chef** : titre préfixé par `Chef : ` (ex. `Chef : rebuild Scrabble avec
  nouveau dictionnaire`).
- **Ouvrier** : titre préfixé par `Ouvrier N : ` (ex. `Ouvrier 1 : ...`).
- Claude Chat génère toujours l'issue chef uniquement — l'ouvrier est créé
  par le chef lui-même.

**Timeout du chef :** si le chef attend la fermeture d'un ouvrier (surtout
CCW, dont le watcher peut nécessiter un rallumage), prévoir un `TIMEOUT`
généreux dans l'en-tête de l'issue chef (ex. 1800-3600s) pour couvrir le
cycle complet, plutôt que le timeout par défaut d'une issue simple.

---

## 16. Agent Windows CCW

**But.** Agent Claude Code sur un PC fixe Windows dédié, pour les issues
`for-windows` — principalement les builds `.exe` (PyInstaller) qui exigent
Windows natif. **CCW ne pousse jamais** (même règle que CCL) : il committe
localement, Alain vérifie et pousse.

La plupart des projets ont leur propre service CCW dédié (`REDACTEUR` =
`PROJET`, règle normale, §3.4). Pour un besoin CCW exceptionnel sur un
projet — même s'il a son propre service dédié —, `| LABELS | for-windows |`
avec `| REDACTEUR | bridge_agent |` route l'issue vers le service central de
Bridge_Agent (détail complet : §3.4) — indiquer alors aussi `SOUS_DOSSIER`,
ce service central travaillant dans un dossier partagé entre projets.

**Champs d'en-tête utiles à une issue `for-windows`** : `SOUS_DOSSIER`
(chemin RELATIF sous le dossier partagé, pour cibler un sous-projet précis
sans que `claude` démarre avec un cwd divergent du dossier visé par une
commande git) ; `REPO_CIBLE` (chemin ABSOLU, réservé aux projets à
périmètre dynamique, issue #125 — **obligatoire** pour ces projets,
**refusé** pour les autres, voir §3.3/§3.4 ; leur `REP_TRAVAIL`, s'il est
disjoint de `REPO_CIBLE`, reste accessible en lecture et exécution seules —
issue #833, détail §7 ; s'il désigne `REP_TRAVAIL` lui-même, l'issue est
traitée comme un projet normal — worktree, parallélisme, `MAX_WRITE_
PARALLELE` effectif — sinon directe, sans worktree ni parallélisme, issue
#837, détail §7) ; `CREATION` (déclenche le
bootstrap automatique d'un nouveau service CCW dédié de bout en bout —
jamais à produire soi-même dans un fichier déposé).

**Build : copie locale avant partage.** Un build lancé directement sur le
dossier réseau partagé peut produire des fichiers corrompus — copier
d'abord les sources en local sur le PC Windows, builder entièrement là,
puis ne recopier que l'artefact final vers le partage. Détails et
checklist par projet : `BUILD_WINDOWS_CCW.md`.

**Avant de rédiger une issue de build Windows**, lire
`BUILD_WINDOWS_CCW.md` avec
`curl -sL https://raw.githubusercontent.com/AlainDelree/Bridge_Agent/master/BUILD_WINDOWS_CCW.md`
— il contient le modèle d'issue à utiliser.

**Issue coincée.** Le bouton ⛔ « Interrompre cette issue » de l'interface
web arrête le service côté Windows et nettoie son verrou si le process est
bien confirmé mort ; l'issue n'est **pas** fermée (label `needs-human`
posé), le service reste à relancer manuellement.

Provisioning et réinstallation complète du PC fixe :
`provisioning/windows/REINSTALLATION_CCW.md`.

### 16.1 Poste Windows seul (pas de rôle CCW) — issue #866

Un agent (Claude Code ou l'agent Vibe) tournant **seul** sur un PC
Windows, sans second poste, utilise `installer_demarrage_session.ps1`
(#864, voir `provisioning/windows/DEMARRAGE_SESSION_WINDOWS.md`) — **pas**
le rôle CCW ci-dessus. Chaque watcher de projet y reste un watcher
**for-linux** ordinaire (clé `LABEL` du `.conf`, défaut `for-linux`,
inchangée) : il ne voit **jamais** une issue `for-windows`, exactement
comme sur le ThinkPad.

**Piège identifié (#866)** : une issue créée avec le label `for-windows`
sur un tel poste (champ `LABELS` rempli par erreur ou par habitude du
canal CCW, voir §16 ci-dessus) n'est traitée par **aucun** watcher local,
et le démarrage de repli tenté côté serveur
(`app/ccw.py::demarrer_service_ccw_arriere_plan`) essaie de lancer en
local un service NSSM `CCW-Watcher-<projet>` qui n'existe pas sur ce type
de poste (#864 n'installe que des tâches de session, jamais un service
CCW) — l'échec n'est journalisé que côté serveur (`app.ccw`), jamais sur
l'issue GitHub ni notifié à l'utilisateur (même limite que celle déjà
documentée en §14 pour un échec SSH). L'issue reste ouverte
indéfiniment, sans aucun signal visible. La case « Projet CCW » de la
modale de création de projet (bootstrap d'un **second** poste délégué)
n'a, elle non plus, rien à faire sur un poste seul.

**À faire aujourd'hui, sans changement de code** : sur un poste Windows
seul, ne jamais remplir `LABELS` avec `for-windows` ni cocher « Projet
CCW » à la création d'un projet — laisser `LABELS` vide : `construire_
labels()` pose alors `for-linux` par défaut, traité normalement par le
watcher local.

**Réglage `MACHINE_SEULE`, masquage d'interface seulement (issue #870)** :
dans `identite_locale.conf` (racine du dépôt, gitignoré — §8) :
```
MACHINE_SEULE = oui   # active le réglage (absent/toute autre valeur =
                       # désactivé, comportement STRICTEMENT inchangé pour
                       # les installations d'Alain)
```
Une fois actif (`identite.machine_seule()`, lu par `app/vues.py::index()`),
masque l'onglet « CCW » de la barre d'onglets et la case « Projet CCW » du
formulaire de nouveau projet (`templates/fragments/onglets.html` /
`modale_nouveau_projet.html`, `display:none` CSS — les deux éléments
restent dans le DOM, `static/js/app.js` les référence sans jamais vérifier
leur existence). **Ne règle PAS le piège lui-même** : le routage réel des
labels `for-linux`/`for-windows` sans second poste (`watcher.py::
lister_issues()` et les points de démarrage/relance cités ci-dessous)
reste non implémenté — ce réglage évite seulement qu'un onglet et une case
sans aucune utilité sur un poste seul n'induisent en erreur ou échouent
(case « Projet CCW », qui exige un second poste joignable).

**Solution de fond du routage lui-même, toujours non implémentée** : le
nom `MACHINE_SEULE` ci-dessus anticipe la solution déjà évoquée à l'issue
#866 (indiquer que ce poste joue tous les rôles, pour que les deux labels
soient traités localement sans SSH ni appel `nssm` distant) — mais
l'implémenter réellement nécessite de modifier `watcher.py::
lister_issues()` (interrogation GitHub par label) ainsi que les points de
démarrage/relance à la demande (`app/issues.py`, `scripts/
watcher_issues_inbox.py` ×2, `app/interruption.py`) : trop de fichiers
sensibles, dont le cœur du polling utilisé en continu par les deux
machines d'Alain, pour une petite modification — voir #867 pour
l'implémentation détaillée, toujours hors périmètre de #870.

Détail complet et historique de l'audit :
`provisioning/windows/ROUTAGE_LABELS_POSTE_SEUL.md`.

---

## 18. Pièces jointes image dans les issues (issues #191, #248)

Les images sont ajoutées par **Alain** lui-même, après la création de
l'issue — **Claude Chat n'en produit jamais** : il n'a pas la main sur cet
ajout et ne doit jamais prétendre le contraire dans une issue.

---

## 19. Calibration automatique du TIMEOUT (issues #220, #221, #222, #223, #434, #475, #590)

Toujours fixer un `TIMEOUT` dans l'en-tête d'une issue (sinon défaut du
projet, `TIMEOUT_CLAUDE` du `.conf`, au moins 900 s en écriture — §6, issue
#752). La valeur
`TIMEOUT_suggéré` affichée à la fin du commentaire de clôture d'une issue
est calculée depuis l'historique réel
des durées, bornée entre un plancher et un **plafond de 3600s** (issue
#590). C'est une **indication, pas une règle** : elle peut être trop haute
(gonflée après des dépassements répétés) comme trop basse — la confronter
à la durée réelle et à la complexité de l'issue avant de l'appliquer
telle quelle.

`RELANCE` (§3.14) corrige la valeur d'une ligne d'en-tête déjà présente
(`TIMEOUT`, `MODELE`, `SOUS_DOSSIER`, `REPO_CIBLE`) mais n'en ajoute
jamais : si l'issue d'origine n'avait pas de ligne `TIMEOUT`, la relance ne
change rien — fermer l'issue et en déposer une nouvelle avec un `TIMEOUT`.
`REPO_CIBLE` fait exception depuis l'issue #829 : il est désormais fourni
dès la création (fichier déposé, §3.3), `RELANCE` ne servant plus qu'à le
CORRIGER après coup, comme avant.

Voir §6 pour les champs `COMPLEXITE` et `RESEAU`, qui affinent cette
calibration (constantes actuelles du code : `K_VARIABILITE` = 3, issue
#475).

**Filtrage par COMPLEXITE de l'estimation affichée (issue #1007, étude
#1006).** `estimer_duree()` filtrait jusque-là l'historique par
projet+type+mode seulement, COMPLEXITE mélangées — une issue `lourd`
recevait donc la même estimation qu'une issue `rapide` du même projet,
biaisant systématiquement l'estimation vers le bas (sous-estimation nette
mesurée sur 1767 tentatives en écriture). `estimer_duree()` filtre
désormais l'historique D'ABORD par projet+type+mode+COMPLEXITE exacte de
l'issue, et applique le seuil minimal d'échantillon (`SEUIL_ESTIM_CORRECT`)
à cet échantillon précis. Si cet échantillon est trop pauvre, repli sur le
comportement d'avant #1007 (mélange de toutes les COMPLEXITE, lignes sans
COMPLEXITE comprises), puis sur la calibration EWMA comme avant — jamais
d'absence d'estimation affichée pour cette seule raison. Le format du champ
`estimation_lancement` et la rétrocompatibilité (§19.1) ne changent pas ;
le nombre `n` reflète l'échantillon réellement utilisé pour le calcul.

Une issue **interactive** (label `mode_interactif`, posé via le champ
`INTERACTIF`, §4/§6, étude #888, issue #900) est **exclue** de cette
calibration : sa durée dépend d'Alain (mode interactif), pas de la tâche.
Ni `enregistrer_duree` (historique des durées, §19.1) ni
`maj_calibration_timeout` (EWMA par combinaison) ne sont appelés pour elle,
à la clôture réussie comme à chaque tentative expirée — voir
`watcher.est_interactif()` pour les deux cas de repli (lecture seule,
destination Windows) qui désarment ce marqueur.

Même exclusion pour une issue à **priorité CPU basse** (champ
`PRIORITE_CPU`, §6, issue #1004) : sa durée dépend de l'occupation du
poste au moment du lancement (ex. une partie d'échecs en cours), pas de la
tâche elle-même — la mélanger à l'historique fausserait la calibration de
toutes les autres issues.

### 19.1 Format d'une ligne de `logs/historique_durees.json` (issue #845)

Fichier gitignoré (télémétrie locale), liste JSON append-only — une entrée
par tentative close (succès OU tentative expirée). Champs présents depuis
l'origine (issues #108/#220) : `projet`, `type`, `mode`, `duree` (secondes,
entier, `None` si inconnue), `date`, `longueur_corps_issue`,
`nb_etapes_checklist`, `nb_fichiers_cibles` (toujours `None`),
`nb_projets_actifs_au_lancement`, `expiree`, `k_utilise`, et `tag_reseau`
(absent si non détecté).

Champs ajoutés par l'issue #845, **tous optionnels** (absents sur toute
ligne écrite avant cette issue — voir rétrocompatibilité ci-dessous) :

| Champ                        | Contenu |
|-------------------------------|---------|
| `numero_issue`                | numéro de l'issue GitHub |
| `tentative`                   | rang de la tentative (1 = première) à laquelle cette ligne correspond |
| `timeout_applique`            | TIMEOUT (secondes) réellement utilisé pour lancer l'agent sur cette tentative |
| `complexite`                  | valeur RETENUE pour la calibration (identique à `extraire_complexite()`) : `rapide`/`court`/`normal`/`lourd` |
| `complexite_statut`           | `valide` (ligne COMPLEXITE reconnue), `absente` (aucune ligne), ou `non_reconnue` (ligne présente, valeur hors des 4 niveaux — repli sur `normal`) |
| `complexite_brute`            | valeur d'origine, telle qu'écrite — présent SEULEMENT si `complexite_statut == "non_reconnue"` |
| `timeout_suggere_lancement`   | `TIMEOUT_suggéré` (secondes) en vigueur AU LANCEMENT de l'issue, avant toute mise à jour de la calibration par ce traitement — absent si aucune suggestion n'était encore calculable |
| `estimation_lancement`        | estimation de durée affichée au lancement, même format que `estimer_duree()` : `{"mediane", "n", "fiabilite"}` |

`timeout_suggere_lancement`/`estimation_lancement` sont **figés une seule
fois, avant la première tentative** (`_demarrer_traitement`), puis
retransmis tels quels à chaque ligne écrite pour cette même issue (succès et
chaque tentative expirée) — jamais recalculés après coup : les recalculer
à la clôture, une fois la calibration déjà mise à jour par CETTE issue,
fausserait la mesure de leur propre fiabilité.

**Tentative expirée (`expiree: true`)** : `duree` y est le **plafond
TIMEOUT atteint**, pas une durée réelle de traitement — l'agent a été tué
avant d'avoir fini. Ne jamais l'interpréter comme une mesure de durée de
traitement réussi.

**Rétrocompatibilité** : une ligne écrite avant l'issue #845 n'a aucun de
ces nouveaux champs — tous les lecteurs (`estimer_duree`, l'estimation
affichée côté interface, `scripts/archiver_historique.py`) doivent
continuer à fonctionner sur une telle ligne sans lever d'exception.
`scripts/archiver_historique.py` déplace chaque entrée comme un dict
entier (jamais une reconstruction champ par champ) : une ligne archivée
conserve donc automatiquement tous ses champs, anciens comme nouveaux.

`estimer_duree()` (badge de fiabilité de l'interface, issue #108) vit
désormais dans `watcher.py` — SEULE source, importée par `app/issues.py` —
pour que le watcher puisse, au lancement d'une issue, figer l'EXACTE même
estimation que celle déjà affichée, sans dupliquer ce calcul.

### 19.2 Conservation et rétention de la sortie de l'agent (issue #1002)

`logs/sorties_agent/<projet>-issue<numéro>-tentative<N>.txt` (§3.2) :
texte intégral de chaque tentative, écrit par `_conserver_sortie_tentative`
juste après `lancer_claude`, avant toute troncature/reclassification
(#581/#757) ou détection de verdict — celle-ci reste inchangée, fondée sur
le texte intégral comme avant cette issue. Purgé automatiquement à chaque
écriture (`_purger_sorties_agent_perimees`, best-effort, par projet) :
fichiers plus anciens que `Config.retention_sorties_agent_jours` (clé
`.conf` optionnelle `RETENTION_SORTIES_AGENT_JOURS`, 30 jours par défaut —
aucun mécanisme de rotation par ÂGE n'existait déjà pour les autres
journaux : `JournalRotatifDate` tourne par taille/compte,
`scripts/archiver_historique.py` par âge mais à lancement manuel
uniquement). `retention_jours <= 0` désarme la purge.

---

*Dernière mise à jour : 14 décembre 2026 — issue #1002, conservation
intégrale de la sortie de l'agent à chaque tentative (diagnostic #1000,
incident alchess #416) : nouveau §3.2 (dossier `logs/sorties_agent/`,
gitignoré, hors worktree) et nouveau §19.2 (écriture par
`_conserver_sortie_tentative` avant toute troncature/détection de verdict,
qui restent inchangées, et purge automatique par âge — 30 jours par
défaut, clé `.conf` optionnelle `RETENTION_SORTIES_AGENT_JOURS`).*

*Mise à jour précédente : 5 décembre 2026 — issue #981 (SEC-026), agent
Linux lancé sans accès GitHub et refus technique du `git push` : §5 (mode
écriture) et nouveau §8.4 décrivent ce qui est désormais appliqué
techniquement (environnement nettoyé — jetons, config `gh`, aide
d'identification git — et wrapper `git` qui refuse `push` en tête de PATH)
plutôt que laissé à une consigne de prompt, l'exception volontaire du TYPE
« chef » (§14, qui a besoin de `gh`), et la limite « pas un bac à sable ».
Détail complet : `docs/contexte/lancement_agent.md`.*

*Mise à jour précédente : 3 décembre 2026 — issue #978, documentation pour
les Claude Chat des issues dépendantes et de l'interdiction de fusion pour
CCL (posée par l'issue #977 dans `consignes/globales.md`) : nouveau
paragraphe en §12.1 expliquant qu'une issue qui dépend d'une issue
précédente pas encore fusionnée doit le dire clairement et utiliser le
champ `ATTENTE` (§3.16) pour retarder sa création, avec le repli de CCL
(partie indépendante seule, signalée en tête de rapport) et l'exception
d'une fusion explicitement demandée en nommant la branche ; renvoi d'une
phrase ajouté en §3.16.*

*Mise à jour précédente : 24 novembre 2026 — issue #952, résistance du
watcher à une coupure réseau (coupure réelle du 24/11/2026, ~14:10-14:35,
ayant laissé trois issues bancales sur trois projets). Trois effets
visibles : (1) une coupure réseau ne fait plus déclarer une issue
`needs-human` « disparue » (fermeture manuelle présumée à tort), ni
s'éteindre le watcher pour « inactivité » pendant la panne ; (2) un
commentaire (résultat, échec...) qui échoue après ses tentatives déjà
prévues n'est plus perdu — mis en attente durable sous
`logs/publications_en_attente/<projet>/` et republié automatiquement dans
l'ordre dès que GitHub répond de nouveau, l'issue restant ouverte sans
nouveau traitement entre-temps (jamais relancée deux fois) ; (3) une
tentative `claude` qui échoue PENDANT une coupure réseau détectée
(GitHub et le service d'IA sondés par simple connexion TCP) n'est plus
comptée dans les 3 essais — le watcher attend le retour du réseau (jusqu'à
~30 min) puis refait la même tentative, au lieu d'abandonner tout de suite.
Rien ne change hors panne (délais, nombre de tentatives, calibration
TIMEOUT identiques). Visible dans le panneau latéral Infrastructure :
« ⚠️ en attente du réseau — N publication(s) en attente » sur la ligne du
projet concerné. Détail complet : `ARCHITECTURE.md` §17.*

*Mise à jour précédente : 22 novembre 2026 — issue #909, mode interactif,
étape 4 (étude #888) : le TIMEOUT était jusqu'ici un délai brut de bout en
bout — une pause de réflexion ou une absence d'Alain pouvait le faire
dépasser et tuer la session alors que CCL ne travaillait plus. Il est
désormais suspendu pendant que CCL attend Alain, via une sentinelle de
pause (`logs/interactif/<projet>-issue<numero>.pause`, même emplacement et
convention que le rapport de clôture de l'issue #903) posée/retirée par
quatre hooks Claude Code (signal retenu depuis l'étude #888 : `Stop`/
`Notification` = CCL attend Alain, `UserPromptSubmit`/`SessionEnd` = il
reprend ou la session se termine), eux-mêmes appelés par un petit script
autonome (`scripts/hook_pause_interactif.py`, ne lève jamais, code de
sortie toujours 0, écriture atomique). Les réglages de hooks sont écrits
pour chaque session (`logs/tmux/<session>.settings.json`, hors du worktree
du projet piloté, jamais capté par un commit) et passés via `claude
--settings <chemin>` — jamais pour le chemin automatique. Tant que la
sentinelle existe, chaque sondage de `_surveiller_session_tmux` recule
l'échéance de la durée dormie (ligne de log au début et à la fin de chaque
pause, avec sa durée) ; durée maximale absolue `DUREE_MAX_PAUSE_INTERACTIVE_S`
(12h, constante nommée) au-delà de laquelle c'est traité comme un TIMEOUT
dépassé (session tuée, `needs-human`, jamais une relance, commentaire
distinct précisant qu'il s'agit d'une pause trop longue). Redémarrage du
watcher pendant une pause : la sentinelle (hors worktree, horloge murale)
survit sans changement ; solution prudente retenue (échéance fraîche à la
reprise, comme pour toute session déjà existante) plutôt qu'une
reconstitution précise du temps déjà écoulé — ne risque jamais de tuer une
session à tort, la limite absolue des 12h restant comptée depuis la VRAIE
heure de début. Sentinelle toujours retirée par watcher.py à chaque fin de
session (rapport, sans rapport, TIMEOUT, pause trop longue) : jamais
orpheline. Chemin automatique strictement inchangé.
Détail complet : `docs/contexte/mode_interactif.md`.*

*Mise à jour précédente : 22 novembre 2026 — issue #908, instance unique par
projet (§1) : `watcher.py` pose désormais, au tout début de son démarrage,
un verrou système (flock POSIX / verrouillage de plage Windows, pas un
simple fichier PID) propre au projet (`logs/verrous/watcher-processus-
<projet>.lock`, nom distinct des verrous par issue existants) et le garde
toute sa durée de vie — réparant l'absence de garde-fou qui avait laissé
tourner deux watchers du même projet en parallèle le 18/11/2026 (interface
web + unité systemd démarrée à la main pour un test), chacun traitant la
même issue #903. Un second lancement détecte le verrou déjà tenu, journalise
un message clair et quitte avec un code de sortie dédié
(`EXIT_VERROU_DEJA_PRIS=43`, déclaré dans `SuccessExitStatus` de
`systemd/watcher@.service` à côté de `EXIT_INACTIVITE=42`) pour que
`Restart=on-failure` ne le relance pas en boucle. Verrou jamais hérité par
un enfant (`O_CLOEXEC`/`os.set_inheritable`) — vérifié qu'une session tmux
du mode interactif ne le reçoit jamais, cf.
`docs/contexte/mode_interactif.md`. Fonctionne sans changement côté
interface (`app/watchers.py`) : le fichier PID partagé qu'elle consulte déjà
reste fiable puisqu'un seul process peut désormais réellement tourner.
Comportement Windows (`msvcrt`) inchangé en pratique, non exécuté en test.*

*Mise à jour précédente : 18 novembre 2026 — issue #903, mode interactif,
étape 3 (étude #888) : la fin d'une session interactive ne laisse plus
jamais l'issue dans un état relançable au cycle suivant (défaut constaté
manuellement par Alain sur #902 : fin de session sans label ⇒ relance avec
nouveau worktree `-bis`). Trois issues, détectées à chaque sondage de
`_surveiller_session_tmux` (chemin fixe `logs/interactif/<projet>-issue
<numero>.md`, hors de tout worktree) : rapport de clôture écrit par CCL
(seulement sur confirmation d'Alain, jamais de sa propre initiative) et
STABLE (taille inchangée entre deux sondages, sauf session déjà disparue) ⇒
chaîne de clôture identique au chemin automatique (verdict, commentaire,
fermeture, label `done`) ; session disparue SANS rapport ⇒ commentaire
décrivant l'état du worktree (commits/fichiers non committés, même relevé
que le bouton « Avancement » #887) puis fermeture SANS `done` ; TIMEOUT
dépassé ⇒ en plus du nettoyage déjà existant, label `needs-human` posé,
comme le chemin automatique après un abandon. Reprise après un redémarrage
du watcher : un rapport déjà présent, ou le script de lancement tmux encore
présent sans session ni rapport, sont traités avant toute autre décision —
jamais une relance. Chemin automatique strictement inchangé.
Détail complet : `docs/contexte/mode_interactif.md`.*

*Mise à jour précédente : 17 novembre 2026 — issue #901, mode interactif,
étape 2 (étude #888) : pour une issue `mode_interactif` effective, CCL est
désormais lancé dans une session tmux détachée (nommée
`bridge-<projet>-issue<numero>`) plutôt qu'en `claude --print`, surveillée
de façon non bloquante jusqu'à la fin de la session ou l'expiration du
TIMEOUT (nettoyage identique au chemin automatique). Repli automatique sur
`claude --print`, avec avertissement, si tmux est absent ou le lancement
échoue — jamais un échec silencieux ; chemin automatique (issues sans le
label) strictement inchangé. Clôture encore manuelle (aucune fermeture
d'issue automatique) ; survie à un redémarrage du watcher tentée via
`systemd-run --user --scope` mais non vérifiée en conditions réelles.
Détail complet : `docs/contexte/mode_interactif.md`.*

*Mise à jour précédente : 17 novembre 2026 — issue #900, mode interactif,
étape 1 (étude #888) : nouveau label `mode_interactif` (§4), orthogonal aux
labels de mode, posé via le champ d'en-tête `INTERACTIF` du dépôt d'issues
par fichier (§6, `issues_inbox/`). N'arme encore rien au lancement de CCL
(une issue marquée reste traitée comme une issue automatique ordinaire) ;
exclut seulement l'issue de la calibration automatique du TIMEOUT (§19,
`enregistrer_duree`/`maj_calibration_timeout`), sa durée dépendant d'Alain
et non de la tâche. Deux cas de repli, jamais un rejet bloquant : la lecture
seule n'est jamais interactive, et le mode interactif ne concerne que le
ThinkPad (CCL) — une issue destinée à Windows reste automatique même
marquée (`watcher.est_interactif()`).*

*Mise à jour précédente : 11 novembre 2026 — issue #883, prise de relais par
le watcher de la tâche planifiée Windows (§3.2) : après #881, la tâche
planifiée `…-IssuesInbox` (démarrée ~20 s après l'interface web) perdait
presque toujours la course au verrou d'instance unique et s'arrêtait
proprement — un essai réel a montré qu'arrêter ensuite l'interface (bouton
« Quitter », tâche coupée, plantage) laissait alors `issues_inbox/` sans
aucune instance active jusqu'au retour de l'interface. Corrigé en passant
`--attendre-si-occupe` à cette SEULE instance (jamais à celle lancée par
l'interface) : au lieu de quitter, elle se met en veille et retente
l'acquisition du verrou à intervalle régulier, sans bruit de log, devenant
l'instance active dès que le verrou se libère.*

*Mise à jour précédente : 10 novembre 2026 — issue #881, instance unique et
réclamation atomique pour le watcher `issues_inbox` (§3.2, §3.4) : un essai
réel sous Windows avait produit deux issues GitHub identiques pour un seul
fichier déposé (deux process `watcher_issues_inbox.py` vivants en même
temps, l'un lancé par la tâche planifiée de session, l'autre par
`new_issue.py` lui-même, qui ne voyait pas le premier faute d'un fichier PID
renseigné par ce mode de lancement). Corrigé par un verrou système tenu
pendant toute la durée de vie du process (robuste à la réutilisation des
PID) et une réclamation atomique du fichier avant tout traitement
(`issues_inbox/en_cours/`, avec reprise automatique après un arrêt brutal) ;
l'anti-doublon GitHub est complété par un registre en mémoire des créations
en cours dans la même instance.*

Historique complet : voir [`CHANGELOG.md`](CHANGELOG.md).
