# ARCHITECTURE.md — documentation technique de Bridge_Agent

Document **technique interne**, destiné aux sessions de développement sur
Bridge_Agent lui-même (CCL ouvrier ou humain modifiant le code).

> À ne pas confondre avec `BRIDGE_AGENT_DOC.md`, qui est destiné à tous les
> Claude Chat, pour tous les projets, et décrit *l'usage* du bridge. Ici on
> décrit la *mécanique interne* de l'interface web `new_issue.py` / package
> `app/`. Pour la vision produit et le protocole des issues, voir
> `BRIDGE_AGENT_DOC.md`.

---

## 1. Structure du code

Arborescence de l'application web de création d'issues (le watcher `watcher.py`
est un composant séparé, non détaillé ici).

```
Bridge_Agent/
├── new_issue.py            Point d'entrée CLI : parsing des args, création de
│                           l'app via app.create_app(), démarrage du serveur,
│                           gestion des signaux d'arrêt. Aucune logique métier.
├── watcher.py              Composant séparé : surveille les issues GitHub et
│                           exécute les tâches. Fournit Config / charger_config,
│                           réutilisés par app/ (lecture des .conf).
│
├── app/                    Package Flask de l'interface web.
│   ├── __init__.py         Fabrique create_app() : instancie Flask, pose l'état
│   │                       partagé dans app.config, enregistre toutes les routes
│   │                       via _enregistrer_routes() (imports différés).
│   ├── etat.py             Accesseurs get/set à l'état partagé (app.config lu via
│   │                       current_app) + charger_mot_de_passe() depuis le .conf.
│   ├── auth.py             Authentification : décorateur login_requis, routes
│   │                       login/login_post/logout, gabarit de connexion inline.
│   ├── projets.py          Un .conf = un projet : lister_projets, projet_par_nom,
│   │                       lecture/écriture des clés éditables du .conf, routes
│   │                       get_config/post_config. Ajoute la racine au sys.path.
│   ├── issues.py           Création/consultation/annulation d'issues : construction
│   │                       du body markdown + labels, routes apercu/envoyer/
│   │                       issues_liste/issue_detail/issues_en_attente/annuler.
│   ├── watchers.py         Cycle de vie des processus watcher (démarrage, arrêt,
│   │                       détection PID) + routes utilisées par le panneau
│   │                       latéral Infrastructure et l'onglet Configuration.
│   ├── journal.py          Route SSE : streame le fichier de log d'un watcher en
│   │                       temps réel (tail + suivi + détection de rotation).
│   ├── cycle_vie.py        Cycle de vie serveur ↔ onglet : heartbeat, SSE /events
│   │                       (shutdown), route /quitter, thread surveiller_heartbeat.
│   ├── tunnel.py           Tunnel cloudflared (mode --externe) : démarrage/arrêt
│   │                       automatique de « cloudflared tunnel run bridge-agent ».
│   ├── vues.py             Vue générale : route index() qui rend le gabarit
│   │                       principal de l'interface.
│   └── statique.py         Versionnage cache-busting des statiques : url_statique
│                           et importmap_socle, globales Jinja (§6.6, issue #625).
│
├── templates/
│   ├── index.html          Squelette : inclut les fragments (issue #625).
│   └── fragments/          Un fragment par onglet / panneau / modale (§6.5).
├── static/
│   ├── css/                Feuilles découpées par zone, ordre = cascade (§6.5).
│   └── js/
│       ├── app.js          Ancien front (script CLASSIQUE, vidé par étapes).
│       └── socle/          Briques ES : store/api/sse/toasts/dom/persistance,
│                           pont de transition, tests (§6.2). Refonte issue #625.
│
├── configs/                Un fichier <projet>.conf par projet actif.
├── logs/                   Journaux watcher-<projet>.log et fichiers .pid.
└── ssl/                    Certificat auto-signé (cert.pem/key.pem) pour --externe.
```

> `tests/` (Python) : chaque fichier a sa propre fonction `main()`, exécutable
> en direct (`python3 tests/test_xxx.py`) et qui affiche le détail de chaque
> scénario via la petite valeur (dict/texte) renvoyée par chaque test — d'où
> le `return` en fin de test. Sous pytest, ce retour déclenche
> `PytestReturnNotNoneWarning` ; comme il est voulu et ne doit pas être
> retiré, `pytest.ini` (racine du dépôt) l'ignore spécifiquement sans
> masquer les autres avertissements (issue #821).

---

## 2. Décisions d'architecture

### 2.1 Flask Blueprints / application factory (`create_app()`)

L'application est construite par une **fabrique** `create_app()` plutôt que par
un objet Flask global créé à l'import. Bénéfices :

- **Pas d'effet de bord à l'import** : instancier l'app (et donc lire l'état,
  poser la SECRET_KEY, enregistrer les routes) ne se produit qu'à l'appel
  explicite de `create_app()`. Un simple `from app import ...` reste inerte.
- **Testabilité / réentrance** : on peut créer plusieurs instances isolées, ou
  n'en créer aucune, sans que le module force un état global.
- **Ordre de démarrage maîtrisé** : `new_issue.py` crée l'app, *puis* charge le
  mot de passe, *puis* installe les signaux — chaque étape sur une app déjà
  construite mais pas encore lancée.

Les routes sont enregistrées à la main via `app.add_url_rule()` dans
`_enregistrer_routes()` (cf. §3), le décorateur `login_requis` étant appliqué
au cas par cas.

### 2.2 État partagé via `app.config` (pas de globales de module)

Tout l'état mutable du serveur (mode externe, mot de passe, arrêt demandé,
heartbeat, processus tunnel) vit dans **`app.config`**, posé par `create_app()`
et lu **à la requête** via `app/etat.py` (`etat.get` / `etat.set`, qui passent
par `current_app`). Aucune de ces valeurs n'est une variable globale de module.

Pourquoi :

- **Imports circulaires** : si l'état était une globale dans un module X, tous
  les modules de routes devraient importer X, et X pourrait avoir besoin d'eux —
  on retombe vite dans des cycles. `app.config` est le point de vérité neutre,
  déjà partagé par tout Flask.
- **Liaisons figées à l'import** : une globale lue au niveau module (ex.
  `MODE_EXTERNE = ...`) capture sa valeur *au moment de l'import*, avant même que
  `new_issue.py` ait décidé du mode. En lisant `app.config` à la requête, on lit
  toujours la valeur courante, mise à jour après coup (ex. `--externe` positionne
  `MODE_EXTERNE = True` seulement après `create_app()`).

Hors contexte de requête (thread daemon, gestionnaire de signal), on n'a pas
`current_app` : on passe alors l'**instance** de l'app explicitement
(cf. `surveiller_heartbeat(app_instance)`, `demarrer_tunnel(app_instance)`) et
on lit `app_instance.config` directement.

### 2.3 Imports différés dans `_enregistrer_routes()`

Les `from app.xxx import ...` sont **à l'intérieur** de `_enregistrer_routes()`,
pas en tête de `app/__init__.py`. Raison : les modules de routes font
`from app import etat` (et parfois `create_app`). Or au moment où Python exécute
le corps de `app/__init__.py`, le package `app` n'est pas encore complètement
initialisé — un import en tête de fichier déclencherait un cycle
(`__init__` → `auth` → `app` pas prêt). En différant ces imports jusqu'à
l'appel de la fonction (donc après que `create_app` a fini de définir le
package), le cycle est rompu.

### 2.4 Générateurs SSE : capturer `current_app.config` avant le générateur

Les routes SSE (`cycle_vie.events`, et par extension `journal.journal`)
retournent un `Response` qui enveloppe une **fonction génératrice**. Ce
générateur est itéré par le serveur *après* la fin de la fonction de vue —
c'est-à-dire **hors du contexte de requête**. À ce moment `current_app` n'est
plus disponible et y accéder lève une erreur.

La parade (voir `cycle_vie.events`) : **capturer `current_app.config` dans une
variable locale pendant qu'on est encore dans le contexte de requête**, puis
n'utiliser que cette variable capturée à l'intérieur du générateur :

```python
def events():
    config = current_app.config          # capturé DANS le contexte de requête
    def generer():
        while True:
            if config.get("ARRET_DEMANDE"):   # lecture directe, PAS etat.get()
                yield "event: shutdown\ndata: stop\n\n"
                return
            ...
    return Response(generer(), mimetype="text/event-stream", ...)
```

À l'intérieur d'un générateur SSE, ne jamais appeler `etat.get()`/`etat.set()`
(qui reposent sur `current_app`) : lire/écrire directement l'objet `config`
capturé.

### 2.5 `DOSSIER_SCRIPT = Path(__file__).resolve().parent.parent`

Chaque module de `app/` qui a besoin de la **racine du projet** la recalcule
localement :

```python
DOSSIER_SCRIPT = Path(__file__).resolve().parent.parent
```

`__file__` pointe le module dans `app/` ; `.parent` donne `app/`, `.parent`
encore donne la racine `Bridge_Agent/` — là où vivent `watcher.py`, `configs/`,
`templates/`, `static/`, `ssl/`. (Dans `app/__init__.py` la même constante
s'appelle `RACINE`.) On l'utilise pour :

- compléter `sys.path` afin que `from watcher import ...` fonctionne même quand
  un module `app/` est importé isolément (`app/projets.py`) ;
- pointer Flask vers `templates/` et `static/` (`app/__init__.py`) ;
- localiser les `.conf`, le `watcher.py` à lancer, les fichiers PID/log.

`.resolve()` rend le chemin absolu et insensible au répertoire de travail
courant : le code marche que l'on lance `python3 new_issue.py` depuis la racine
ou depuis ailleurs.

### 2.6 Garde-fou `configs/*.conf` et actions légitimes d'Alain (issue #724)

`watcher.py` détecte et annule toute modification de `configs/*.conf` survenue
pendant le traitement d'une issue (`_empreinte_configs`/
`_restaurer_configs_modifies`, comparaison du contenu avant/après chaque
tentative — voir `BRIDGE_AGENT_DOC.md` §12 pour la règle elle-même). Comme
`configs/` est **commun à tous les projets**, ce garde-fou traiterait à tort
comme une violation tout geste volontaire d'Alain qui y écrit pendant qu'une
issue tourne sur un **autre** projet. Trois points de `new_issue.py` qui
écrivent légitimement dans `configs/` — création de projet
(`nouveau_projet.ecrire_conf`), suppression (`supprimer_projet._supprimer_conf`)
et enregistrement de l'onglet Configuration (`app/projets.sauvegarder_conf`) —
appellent donc `etat_configs_legitimes.enregistrer(nom_fichier)` juste après
l'écriture disque, horodatée dans `logs/configs_legitimes.json` (purge
automatique au-delà d'une heure, `DUREE_VALIDITE_S`). `_restaurer_configs_modifies`
consulte cette trace avant d'agir sur un fichier changé : une action légitime
postérieure au début du traitement de l'issue n'est ni annulée ni restaurée
(message INFO au lieu du WARNING habituel). Un quatrième point appelle aussi
`enregistrer()` depuis l'issue #804 : l'écriture automatique de la clé
`REP_TRAVAIL_CCW` par `app/projet_ccw.py` (`_ecrire_rep_travail_ccw`). Seuls
ces quatre points appellent `enregistrer()` — le traitement d'une issue
(`watcher.py`, `lancer_claude`, `traiter_issue`) n'appelle jamais cette
fonction, seulement sa contrepartie en lecture (`instant_legitime`) : une
issue ne peut donc pas s'ajouter elle-même à cette trace.

Ce garde-fou technique (`watcher.py`, issue #318) ne distingue pas une
modification manuelle d'Alain (édition directe d'un `configs/*.conf`
pendant qu'une issue mode_write tourne) d'une modification faite par
l'issue elle-même : elle est annulée dans les deux cas, sauf à l'enregistrer
au préalable via `etat_configs_legitimes.enregistrer("<nom>.conf")`, ou à
attendre qu'aucune issue en écriture ne soit en cours.

---

## 3. Ajouter une nouvelle route — procédure

1. **Choisir / créer le bon module `app/`** selon le domaine :
   - authentification → `auth.py`
   - projets / `.conf` → `projets.py`
   - issues GitHub → `issues.py`
   - processus watcher → `watchers.py`
   - journal SSE → `journal.py`
   - cycle de vie serveur/onglet → `cycle_vie.py`
   - vue de page → `vues.py`
   - nouveau domaine → créer `app/mon_module.py` (docstring en tête, même style).

2. **Écrire la fonction de vue** dans ce module. Conventions :
   - accéder à l'état partagé via `etat.get` / `etat.set` (jamais de globale) ;
   - dans un générateur SSE, capturer `current_app.config` avant le générateur
     (§2.4) ;
   - si le module a besoin de la racine, définir
     `DOSSIER_SCRIPT = Path(__file__).resolve().parent.parent` (§2.5) ;
   - retourner du JSON via `jsonify(...)` pour les endpoints API.

3. **Enregistrer la route dans `_enregistrer_routes()` de `app/__init__.py`** :
   - ajouter l'import de la vue au bloc d'imports différés en tête de fonction ;
   - ajouter un `app.add_url_rule(chemin, nom_endpoint, vue, methods=[...])`.

4. **Protéger la route si nécessaire** en enveloppant la vue avec
   `login_requis` au moment de l'enregistrement :

   ```python
   app.add_url_rule("/ma-route", "ma_route", login_requis(ma_vue), methods=["POST"])
   ```

   Utiliser `login_requis` pour toute route de l'interface manipulant des
   données ou des actions. Laisser **sans** `login_requis` uniquement les
   endpoints qui doivent rester accessibles sans session : `/login`,
   `/login_post`, `/logout`. (Rappel : `login_requis` n'est actif qu'en mode
   `--externe`/`--lan` avec un mot de passe configuré ; en mode local il
   laisse tout passer.) `/heartbeat` est sous `login_requis` depuis l'issue
   #962 (voir §19) ; les sept routes `/notifier-*` restent, elles, sans
   `login_requis` — leur propre garde (secret partagé, §19) ne se pose PAS
   en l'enveloppant comme `login_requis`, mais via un crochet
   `before_request` séparé (`app/garde_notifier.py`).

5. **Vérifier** : `python3 -m py_compile app/mon_module.py app/__init__.py`,
   puis lancer `python3 new_issue.py` et tester la route.

---

## 4. Vision multi-agent (résumé)

La direction visée — un CCL « chef d'orchestre » qui découpe une tâche complexe
en sous-tâches, crée une issue GitHub par sous-tâche, et fait traiter celles-ci
en parallèle par des CCL « ouvriers » avant d'assembler les résultats — est
décrite en détail à la **section 14 de `BRIDGE_AGENT_DOC.md`** (flux,
points à concevoir : découpage, synchronisation, anti-boucle, concurrence git,
timeout global, échec partiel).

**Lien avec le découpage modulaire de ce code** : le refactoring de `app/` en
modules à responsabilité unique n'est pas qu'esthétique — il prépare ce modèle
multi-agent. Chaque module (`auth`, `issues`, `watchers`, `journal`,
`cycle_vie`, `tunnel`, `projets`, `vues`) est une **frontière nette** qui peut
devenir la **sous-tâche d'un ouvrier** : « modifie l'auth », « ajoute une route
issues » sont des périmètres indépendants, limitant les conflits git quand
plusieurs CCL écrivent en parallèle (le point « périmètre & concurrence » de la
section 14). Plus le code est modulaire, plus le découpage en sous-tâches
indépendantes est naturel.

---

## 5. Historique des refactorings majeurs

### 2026-07 — refactoring modulaire (issues #65 → #73, assemblage #74–#75)

Passage d'un `new_issue.py` monolithique à un package `app/` structuré :

- **`new_issue.py` : 2762 → 150 lignes.** Ne reste que le point d'entrée CLI
  (parsing des args, `create_app()`, démarrage du serveur, gestion des signaux).
- **Frontend extrait** hors du Python vers `templates/index.html`,
  `static/css/style.css` et `static/js/app.js` (les gabarits/JS étaient
  auparavant des chaînes inline). Exception assumée : le petit gabarit de login
  reste inline dans `auth.py` car utilisé uniquement par ce module.
- **9 modules dans `app/`**, chacun à responsabilité unique, extraits par étapes
  successives : `projets`, `auth`, `tunnel`, `watchers`, `issues`, puis
  `journal` / `cycle_vie` / `vues` (étape 8), et enfin l'assemblage via
  `create_app()` dans `app/__init__.py` (#74–#75), qui a introduit l'état
  partagé dans `app.config` (`etat.py`) et les imports différés.

Résultat : responsabilités isolées, état partagé propre, aucune globale de
module — la base sur laquelle s'appuient les décisions du §2 et le §4.

---

## 6. Refonte de l'interface web — carte de migration (issue #625)

> **Document de référence des étapes suivantes.** Il se veut auto-suffisant :
> une issue « sortir la fonctionnalité X de app.js » doit pouvoir s'appuyer sur
> ce seul §6. Les étapes suivantes peuvent tourner **en parallèle**, dans des
> worktrees distincts, en touchant autant que possible des fichiers différents.

### 6.1 Pourquoi et principe

`static/js/app.js` (~6400 lignes), `templates/index.html` (~900) et l'ancien
`static/css/style.css` (~500) sont refondus **par étapes**. Architecture retenue
par Alain : **modules JavaScript natifs** (`<script type="module">`), **sans
étape de build**, organisés autour de **briques partagées** (le « socle ») et de
**modules par fonctionnalité** (à venir). **Contrainte absolue : aucun changement
visible pour l'utilisateur à aucune étape.**

L'étape 1 (issue #625) pose le socle et découpe les fichiers **sans rien
remplacer** : l'ancien `app.js` reste seul aux commandes. Le socle est **inerte**
(chargé, testé, mais ne pilote aucun rendu et n'ouvre aucune connexion SSE).

### 6.2 Arborescence des modules du socle (`static/js/socle/`)

```
static/js/socle/
├── package.json      {"type":"module"} — fait traiter les .js comme ESM par Node
│                     (tests). Ignoré par le navigateur.
├── index.js          Point d'entrée chargé comme MODULE. Assemble les briques,
│                     installe le pont. N'ouvre PAS le SSE, n'enregistre AUCUNE
│                     délégation (socle inerte à l'étape 1).
├── store.js          Source de vérité unique (voir §6.3).
├── api.js            Accès unique aux routes Flask, vérifie response.ok,
│                     remonte toute erreur via toasts (plus d'erreur avalée).
├── sse.js            Canal /stream centralisé (connecté depuis l'étape 3, #627
│                     — voir §6.3) ; `/events` reste géré par l'ancien app.js.
├── toasts.js         Notifications non bloquantes + LA modale de confirmation
│                     destructive. Styles auto-injectés (classes `socle-`).
├── dom.js            Utilitaires DOM + registre de délégation d'événements.
├── persistance.js    localStorage restreint aux préférences d'interface.
├── panne_github.js   Alerte explicite de panne GitHub (issue #732, voir §7).
├── pont.js           Mécanisme de transition ancien⇄nouveau (voir §6.4).
└── tests/            Tests `node:test` (store, persistance, dom) + README.
```

### 6.3 Responsabilité de chaque brique (ce qu'elle expose)

- **store** — état applicatif centralisé, indexé de façon stable. Tranches :
  `issues` (dictionnaire indexé par `cleIssue(projet, numero)` = `"projet#numero"`),
  `selection`, `filtres`, `projets`, `watchers`, `issuesInbox`, `son`,
  `rateLimit`. API : `get` / `set` / `maj` / `abonner` / `abonnerCle`, plus les
  aides issues `lireIssue` / `ecrireIssue` / `remplacerIssues` / `listerIssues`.
  `creerStore(etatInitial)` est la fabrique générique testable.
- **api** — `api.get/post/supprimer(url, …)` : vérifie **systématiquement**
  `response.ok`, lève `ErreurApi{statut,url,corps}` et affiche un toast (sauf
  `{silencieux:true}`). Remplace les ~68 `fetch()` en dur qui testaient un champ
  métier du JSON et laissaient passer les 500.
- **sse** — `creerCanalSse(url, gestionnaires, opts)` + `sse.stream`, préconfiguré
  pour écrire dans le store. Connecté par `static/js/resultats.js::initialiser()`
  (issue #627) — pas par `index.js`, pour qu'un import du module reste sûr sous
  Node. `/events` n'est pas repris ici : il reste géré par l'ancien app.js.
- **toasts** — `toasts.info/succes/erreur/avertissement(msg, comptabilise=true)`
  (éphémère, jamais de « OK » à cliquer) et `toasts.confirmer(msg, opts) →
  Promise<boolean>` (LA seule modale, réservée au destructif). Remplace
  `alert()` / `confirm()` / `afficherToast()`. Tout message affiché est
  journalisé (icône + panneau consultable, pastille de non-lus). Le dernier
  argument `comptabilise` (issue #747) permet de déclarer un message « non
  comptabilisé » dans la pastille — même affichage, même journal, mais aucune
  incrémentation du compteur : réservé aux confirmations d'actions triviales
  que l'utilisateur vient lui-même de déclencher et de voir (« Issue lancée »,
  « Rapport copié dans le presse-papier », etc., voir `attente.js` et
  `resultats_coches.js`). Ignoré pour `erreur`/`avertissement`, toujours
  comptabilisés.
- **dom** — `echapperHtml` (pure) et le **registre de délégation** :
  `surAction(selecteur, type, handler)` + `installerDelegation()`.
  Un seul écouteur par type d'événement, routé par `closest(selecteur)` — destiné
  à remplacer les gestionnaires inline du HTML et ceux générés en texte.
- **persistance** — `lire/ecrire` (JSON), `lireTexte/ecrireTexte` (brut, compat
  clés historiques), `supprimer`, `supprimerParPrefixe`, `toutesLesEntrees`
  (scan à préfixe variable), `cleCacheDetail`, `purgerCacheDetailProjets` /
  `purgerCacheDetailHorsProjets` / `purgerProjet` (purge du cache détail, y
  compris à la suppression d'un projet — issue #644), et `CLES` (les clés
  localStorage de l'interface). **Uniquement des préférences d'interface
  locales.** Migration terminée à l'issue #644 : app.js n'accède plus DU TOUT
  au `localStorage` en direct, uniquement via `window.Bridge.persistance`
  (pont, cf. §6.4) — c'est désormais le SEUL point d'accès du code JS.
- **panne_github** — `signalerEchecPossible(reponseJson)`, à appeler avec le
  JSON d'une réponse en échec d'une route gh surveillée. Voir §7 pour le
  mécanisme complet (backend + journal des pannes).

### 6.4 Mécanisme de transition (`pont.js`) — à retirer à la dernière étape

L'ancien `app.js` **doit rester un script CLASSIQUE**, chargé À CÔTÉ du module
(pas importé par lui) : dans un module tout est isolé et en mode strict, or les
>70 gestionnaires inline du HTML et les handlers générés en texte appellent les
~233 fonctions d'app.js **par leur nom global**. L'importer comme module casserait
l'interface.

`pont.js` est **le seul point de contact** entre les deux mondes, dans les deux
sens :

1. **ancien → socle** : `installerPont({store, api, …})` publie les briques sous
   `window.Bridge`. L'ancien code peut donc, temporairement, faire
   `window.Bridge.toasts.info(...)` ou lire `window.Bridge.store`.
2. **socle → ancien** : `appelerAncien('nomFonction', …args)` appelle une
   fonction globale de l'ancien app.js sans y référer en dur (elle n'est pas
   importable), avec un `warn` si absente.

**Cohabitation avec le store** : à l'étape 1 le store ne pilote rien. Quand une
donnée migrera dans le store et que l'ancien code en aura encore besoin, on
posera **dans pont.js** un miroir explicite (`store.abonnerCle(cle, …)` →
variable/DOM ancien), retiré avec le reste.

**Suppression** : à la dernière étape (app.js vidé), supprimer `pont.js`, l'appel
`installerPont()` dans `index.js`, et toute référence à `window.Bridge` /
`appelerAncien`. Aucune autre brique ne dépend de `pont.js`.

**Ordre de chargement** (`templates/fragments/scripts.html`) — à préserver :
1. `<script type="importmap">` (versionnage des modules, cf. §6.6) ;
2. `<script>` inline Jinja : `window.COULEURS_PERSISTEES`,
   `window.MIMES_IMAGE_ACCEPTES` (doit précéder les deux mondes) ;
3. `<script src=app.js>` (classique, s'exécute au parsing) ;
4. `<script type="module" src=index.js>` (différé ⇒ s'exécute **après** app.js et
   après le script inline : l'ancien code et les variables Jinja sont prêts).

### 6.5 Correspondance zones de l'interface ↔ fichiers

**Fragments HTML** (`templates/index.html` = squelette qui `{% include %}`) :

| Zone | Fragment (`templates/fragments/`) |
|------|-----------------------------------|
| Entête (titre, rate-limit, Quitter, Déconnexion) | `entete.html` |
| Bandeaux (échéances annuaire, repli REP_TRAVAIL, connexion perdue #917, sélecteur projet) | `bandeaux.html` |
| Barre d'onglets | `onglets.html` |
| Onglet Nouvelle issue | `onglet_creation.html` |
| Onglet Résultats (+ inclut le panneau latéral) | `onglet_resultats.html` |
| Panneau latéral Infrastructure | `panneau_lateral.html` |
| Onglet Configuration | `onglet_config.html` |
| Onglet Journal | `onglet_journal.html` |
| Onglet CCW | `onglet_ccw.html` |
| Onglet En attente (champ `ATTENTE`, #713/#714) | `onglet_attente.html` |
| Modales | `modale_confirmation.html`, `modale_nouveau_projet.html`, `modale_supprimer_projet.html`, `modale_recherche_titre.html`, `modale_interrompre.html`, `overlay_arret.html` |
| Voile de veille/réveil (issue #917) | `voile_veille.html` |
| Scripts (importmap + Jinja + app.js + module) | `scripts.html` |

**Feuilles CSS** — chargées dans cet ORDRE dans `<head>` (ordre = cascade ;
concaténation byte-identique à l'ancien `style.css`, vérifiée) :

| Ordre | Feuille (`static/css/`) | Zone |
|-------|-------------------------|------|
| 1 | `base.css` | reset, mise en page, primitives de formulaire |
| 2 | `composants.css` | boutons, messages, aperçu, rappels Nouveau projet, terminal |
| 3 | `resultats.css` | onglet Résultats (liste, détail, panneau latéral, diff) |
| 4 | `modales.css` | overlay/carte de modale, boutons destructifs, overlay d'arrêt, voile de veille (#917) |
| 5 | `recherche-interruption.css` | recherche par titre + interruption (zone Résultats) — **DOIT rester après `modales.css`** (`.modal-recherche-titre` surcharge `.modal-carte` à specificité égale) |
| 6 | `inbox.css` | reliquat de l'ancien onglet « Résultats inbox » (supprimé, issue #639) : badge d'alerte (onglet Résultats) + historique du watcher spool (panneau latéral) |
| 7 | `attente.css` | onglet En attente (champ `ATTENTE`, #713/#714 ; boutons monter/descendre, #819 ; bouton copier le titre, #823) |

**Modules JS par fonctionnalité** : un module par zone, dans `static/js/`,
importé par `index.js` (voir §6.7). Chaque module utilise les briques du socle.
Déjà sortis : `onglets.js` (bascule entre onglets, issue #626, étape 2),
`resultats.js` (moteur de l'onglet Résultats, issue #627, étape 3),
`panneau_lateral.js` (panneau latéral, issue #628, étape 4),
`resultats_coches.js` (case « traité/lu » à état serveur + copie fiable, issue
#636, étape 5b), `actions_ligne.js` (actions cliquables sur la ligne d'une
issue ouverte + son par issue, issue #641, étape 6), `ccw.js` (onglet CCW,
pilotage du PC fixe Windows, issue #649), `journal.js` (onglet Journal
watcher, issue #650), `config.js` (onglet Configuration + zone dangereuse
de suppression de projet, issue #651, étape 12), `creation.js` (formulaire
« Nouvelle issue » complet, issue #652), `attente.js` (onglet En attente,
champ `ATTENTE` #713/#714, ordre manuel #819, bouton copier le titre #823)
et `veille.js` (voile de veille/réveil, rafraîchissement périodique du projet
sélectionné, issue #917 — voir docs/contexte/interface_rafraichissement.md).
Futurs modules (ex.
`nouveau_projet.js`) suivent le même patron,
`nouveau_projet.js`) suivent le même patron.

**Onglet Watchers supprimé (issue #626, étape 2)** : le tableau des watchers
+ cases à cocher + actions Lancer/Relancer/Éteindre par lot n'existent plus.
La surveillance des watchers (un par ligne, statut actif/inactif) reste dans
le **panneau latéral Infrastructure** (`panneau_lateral.html`, actions par
projet individuel — pas de sélection multiple). Résultats est l'onglet actif au
chargement de la page (avant l'issue #626, c'était Nouvelle issue ; l'ordre
actuel des onglets figure dans la note « Onglet Résultats inbox supprimé »
ci-dessous, issue #639).

**Onglet Résultats inbox supprimé (issue #639, étape 9b)** : le fragment
`onglet_inbox.html` et l'entrée `inbox` de la barre d'onglets n'existent plus.
Le suivi des dépôts `issues_inbox/` est fusionné dans la liste Résultats (lignes
« 📥 fichier reçu » / « ✕ fichier refusé », alimentées par les événements SSE
`fichier_recu`/`creation_issue`/`fichier_refuse` de l'étape 9a #631 et
reconstruites au rechargement depuis `/issues-inbox/etat`, `resultats.js`) ; le
badge d'alerte 🚨 est passé sur l'onglet Résultats ; l'historique du watcher
spool a rejoint le panneau latéral. Ordre actuel de la barre d'onglets :
Résultats, Journal watcher, Configuration, CCW, Nouvelle issue.

**Démarrage direct du watcher spool, sans boîte de durée (issue #754)** : le
bouton « ▶ Démarrer »/« ↺ Relancer » du watcher spool (zone extras du
panneau latéral) démarre/relance directement
(`sidebarDemarrerWatcherInbox`, `panneau_lateral.js`), sans durée limite —
la boîte « Démarrer le watcher spool » (choix Indéfiniment/30 min/minutes
personnalisées, gabarit `modale_duree_watcher_inbox.html`, issue #485)
répondait à un besoin disparu (le spool ne surveille qu'un dossier local,
sans coût GitHub) et a été retirée, gabarit, fonctions
(`sidebarOuvrirDureeWatcherInbox`/`sidebarFermerDureeWatcherInbox`/
`sidebarConfirmerDureeWatcherInbox`) et branchements compris. Le support
serveur de la durée (paramètre `duree_min` de `POST
/issues-inbox/demarrer-watcher`, option `--duree-min` de
`scripts/watcher_issues_inbox.py`, affichage de l'extinction restante dans
le panneau) reste en place — simplement plus utilisé par l'interface,
`duree_min=0`/absent valant toujours « indéfiniment ».

> **Étape 3 réalisée — `static/js/resultats.js` (issue #627)** : premier module
> par fonctionnalité. Il sort d'`app.js` le **moteur** de l'onglet Résultats —
> chargement de la liste (initial unique + ↻, sans cache localStorage), canal
> `/stream` (via la brique `sse`, UNIQUE connexion), traitement CIBLÉ des
> événements `debut_issue`/`fin_issue`/`creation_issue`, fetch unique
> post-dépassement #334, et calcul + application des badges de décompte/estimation
> — avec le **store** (tranches `issues` + `timing`) pour source de vérité unique.
> `app.js` conserve, pendant la transition, le rendu DOM d'une ligne et les
> fonctionnalités hors périmètre (filtres, case à cocher, badges ✅/Diff/All,
> détail, recherche, panneau latéral), qui lisent un MIROIR du store via quelques
> hooks `window.__resultats*` posés dans `app.js` et appelés par `resultats.js`.
> Tests de logique pure : `static/js/tests/resultats.test.js`. L'import map
> (§6.6) couvre désormais aussi ces modules de `static/js/` (hors `app.js`).

> **Étape 5b réalisée — `static/js/resultats_coches.js` (issue #636)** : sort
> d'`app.js` la **case « traité/lu »** de chaque ligne Résultats. Son état ne vit
> plus dans le `localStorage` mais **côté serveur** (`store.casesCochees`,
> synchronisé via les routes `/cases-cochees` de l'étape 5a, issue #629) : une
> SEULE requête `GET /cases-cochees/<projet>` par projet au chargement, plus une
> **migration idempotente** au premier lancement (les clés
> `resultat-coche:<projet>:<numero>` du `localStorage` sont envoyées en une fois à
> `POST /cases-cochees/importer` puis retirées). `app.js` ne garde que de minces
> relais (`estResultatCoche`/`basculerCocheResultat` → module via le pont). Le
> module porte aussi le **moteur de copie fiable** : cocher une case (ou cliquer
> un badge ✅/Diff/All) engage la copie **pendant le geste** — `ClipboardItem`
> alimenté par une promesse en contexte sécurisé (localhost/HTTPS), texte
> **préchargé** + `execCommand` synchrone en `--lan` (HTTP non-localhost, API
> presse-papier moderne absente) — au lieu de fetcher AVANT d'écrire (ce qui
> sortait de la fenêtre d'activation et faisait échouer la copie par
> intermittence). **Revu par l'issue #858** : entre #782 et #858, le texte
> était au contraire entièrement préparé AVANT de demander l'écriture
> (sérialisation via `chaineCopieModerne`), ce qui sortait de la fenêtre
> d'activation pour une préparation lente (NotAllowedError, #824) ; #858
> restaure l'engagement synchrone d'avant #782 (`copierModerne`,
> `navigator.clipboard.write` appelé AU CLIC avec un contenu différé qui ne
> rejette jamais) et traite les clics rapprochés par un compteur de
> génération (`generationCopieModerne`/`copieSupplantee`) plutôt que par une
> file : seule la DERNIÈRE copie demandée compte, une copie supplantée est
> abandonnée en silence (ni toast, ni fenêtre de secours). `chaineCopieModerne`
> ne sert plus qu'à `copierTexteConnu` (#823, inchangé). **Vidage immédiat du
> presse-papier au clic** (issue #857, `lancerCopie`/`viderPressePapier`) :
> AVANT toute préparation, le presse-papier est vidé (chaîne vide, SANS repli
> sur un espace en mode moderne depuis #858 — un second appel y risquerait
> d'annuler l'écriture du rapport qui suit immédiatement) pour qu'une
> préparation lente ou un échec d'écriture ne laisse jamais l'ANCIEN contenu
> en place. **Feedback honnête** : jamais de ✓ sur échec (toast d'erreur),
> et le cochage (persistance/grisage/pastilles) ne dépend jamais de la copie.
> Enfin, « Cocher tout » est aligné sur le périmètre des pastilles (les N
> premières issues par projet, `premieresParProjet`), et un bouton **« Tout à
> zéro »** marque comme cochées, côté serveur, toutes les issues chargées de tous
> les projets (confirmation légère, aucune copie). Tests de logique pure :
> `static/js/tests/resultats_coches.test.js`.

> **Étape 6 réalisée — `static/js/actions_ligne.js` (issue #641)** : remplace,
> pour une ligne OUVERTE de l'onglet Résultats, les préfixes statiques ⚠️
> needs-human / ✏️ mode_write par des actions cliquables directement sur la
> ligne (retirer needs-human, interrompre) — `interrompreIssue()`/
> `relancerIssue()` (`app.js`) restent la SEULE implémentation (même route,
> même confirmation, même modale) : la ligne les appelle directement, sans
> duplication. S'y ajoute un contrôle compact « G/P/C/S » (S=Silence, #699)
> pour le son PROPRE à l'issue (#630/#637), dont les fonctions pures ont été **déplacées** (pas
> dupliquées) depuis `panneau_lateral.js` : `sonIssueDepuisReponse`,
> `normaliserChoixSonIssue`, `etatsOptionsSonIssue`. Chargement réseau du son :
> une SEULE requête `GET /son-issue/<projet>` (nouvelle route groupée) par
> projet connu, jamais par ligne — même stratégie que l'étape 5b. En
> contrepartie, le panneau latéral perd les 3 actions désormais sur la ligne
> (Interrompre seul, Retirer needs-human, contrôle de son) — un seul
> emplacement par action ; il garde l'infrastructure (watchers, watcher
> spool), l'interrupteur GLOBAL de son, les toggles 🔔 Notifications,
> « Interrompre et relancer » et **Fermer définitivement** (clôture manuelle
> distincte, jamais demandée sur la ligne). Tests de logique pure :
> `static/js/tests/actions_ligne.test.js`.

> **Correctif étape 6 (issue #642)** : #641 avait rendu ✏️ mode_write cliquable
> pour interrompre — mais cette action existe aussi pour une issue en LECTURE
> (sans le label mode_write), qui n'avait alors plus aucun moyen d'être
> interrompue depuis sa ligne (régression). Correctif : ✏️ redevient PUREMENT
> INFORMATIF (infobulle « Mode écriture en cours », plus de clic) ; une icône
> DÉDIÉE d'interruption (carré vert ✓ au repos, rouge ✕ au survol, pur CSS)
> s'affiche désormais sur toute issue OUVERTE actuellement EN COURS — lecture
> OU écriture — à partir de `afficherIconeInterruption(labels, timing)`
> (`actions_ligne.js`), basée sur le MÊME état (`timing.debut`) que le décompte
> TIMEOUT actif de `resultats.js`, jamais sur le seul label mode_write. Comme ce
> `timing` n'est pas toujours connu au moment de la construction de la ligne,
> l'icône est toujours posée masquée (`display:none`) puis révélée par
> `resultats.js::majBadges()` à chaque recalcul (import direct de la fonction
> pure d'`actions_ligne.js`) — même patron que `.ligne-tempsrestant`/
> `.ligne-estimation`. Le clic appelle directement `interrompreDepuisLigne()` →
> `interrompreIssue()` (app.js, INCHANGÉES) : même route/confirm()/modale,
> aucune logique dupliquée. Le bouton « Interrompre et relancer (watcher CCL) »
> du panneau latéral reste inchangé (action à l'échelle du watcher, pas de
> l'issue seule).

> **Onglet CCW réalisé — `static/js/ccw.js` (issue #649)** : sort d'`app.js`
> l'onglet CCW (pilotage du PC fixe Windows et de ses projets via SSH/SCP,
> routes `/ccw/*`) — `ccwMessage`, `ccwAfficherSortie`, `ccwOccupe`,
> `ccwOuvrirOnglet`, `ccwChargerProjets`, `ccwPreselectionnerProjet`,
> `ccwRedemarrerProjet`, `ccwDemarrerProjet`, `ccwArreterProjet`,
> `ccwNettoyerVerrous`, `ccwAjouterProjet`, `ccwFinaliserProjet`, ainsi que
> l'état `ccwProjetsConnus`/`obtenirCcwProjetsConnus` (issue #375, lu par le
> panneau latéral). Appels réseau migrés vers **api** (`{silencieux:true}`,
> l'erreur restant affichée dans la zone `#ccw-message` dédiée plutôt qu'en
> double par un toast), confirmations natives (`confirm()`) remplacées par
> **toasts.confirmer()**, `alert()` par **toasts**. Gestionnaires `onclick=`
> inline retirés (fragment `onglet_ccw.html` + lignes générées du tableau des
> projets) au profit de la délégation du socle (`dom.surAction`) : la règle de
> pré-sélection d'une ligne ignore désormais explicitement les clics dont la
> cible est un `<button>` (la délégation à écouteur unique du socle ne rejoue
> pas la bulle DOM entre règles — `event.stopPropagation()`, utilisé par
> l'ancien code, n'a ici aucun effet sur les autres règles déjà enregistrées).
> **Couplage avec le panneau latéral (rapport #632)** : `panneau_lateral.js`
> importe désormais DIRECTEMENT `obtenirCcwProjetsConnus`/`ccwChargerProjets`/
> `ccwRedemarrerProjet`/`ccwNettoyerVerrous` depuis `ccw.js` (deux modules ES,
> plus simple et plus sûr que le pont — erreur de compilation immédiate si un
> nom disparaît). Le sens inverse (`ccw.js` doit déclencher
> `rafraichirPanneauLateralResultats()` après un rechargement de la liste)
> reste sur le pont : importer `panneau_lateral.js` depuis `ccw.js`
> créerait un cycle d'imports ES, et cette fonction n'est de toute façon
> publiée que comme globale (`window.rafraichirPanneauLateralResultats`, pour
> l'ancien app.js) — usage du pont dans le sens module → module qu'il ne dessert
> normalement pas, retenu ici pour éviter le cycle sans dupliquer la fonction.
> `ccwOuvrirOnglet` et `ccwRedemarrerProjet` restent en outre publiées en
> globales (`window.*`) : la première pour le mécanisme générique
> `initialisationsPour('ccw')` d'`onglets.js` (inchangé, il atteint aussi bien
> une fonction d'app.js qu'une globale publiée par un module), la seconde pour
> l'appel direct fait par `interrompreEtRelancer()` (app.js, script classique,
> ne peut pas importer ce module). Logique pure extraite et testée
> (`couleurEtatCcw`, `libelleTopicCcw`, `afficherBoutonDemarrer`/
> `afficherBoutonArreter`, `selectionRestauree`) : `static/js/tests/ccw.test.js`.
> La case « Projet CCW » de la modale Nouveau projet (bootstrap initial,
> `npCcw*`) est une fonctionnalité distincte, non touchée par cette étape.

> **Étape 11 réalisée — `static/js/journal.js` (issue #650)** : sort d'`app.js`
> l'onglet **Journal watcher** — `demarrerJournal()` (connexion SSE
> `/journal/<projet>`, une seule à la fois, lignes colorées insérées en tête de
> `#terminal`) et `viderTerminal()`. La variable `sourceSSE`, propriété exclusive
> de ces deux fonctions (vérifié : aucune autre partie d'app.js ne la lisait),
> devient une variable de module (`sourceJournal`), non exposée. **Branchement
> par import direct** (pas par le pont) : `static/js/onglets.js` importe
> `demarrerJournal` et l'appelle directement dans `activerOnglet('journal')` ;
> `index.js` appelle `initJournal()` une fois (délégation du bouton « Vider
> l'affichage », `data-action="journal-vider"`, retire l'`onclick=` inline du
> fragment `onglet_journal.html`). Tests de logique pure (code couleur d'une
> ligne selon son contenu) : `static/js/tests/journal.test.js`.

> **Étape 12 réalisée — `static/js/config.js` (issue #651)** : sort d'`app.js`
> l'onglet **Configuration** — `chargerConfig()`/`sauvegarderConfig()` et
> l'ensemble de la **zone dangereuse** (suppression de projet, issue #587) :
> `ouvrirSupprimerProjet()`, sa modale de confirmation (checklist des 3 cibles
> + nom retapé, aperçu dry-run `GET /supprimer-projet/verifier/<nom>`) et la
> soumission (`POST /supprimer-projet`). **Branchement par import direct**
> (comme `journal.js`, étape 11) : `static/js/onglets.js` importe
> `chargerConfig` et l'appelle directement dans `activerOnglet('config')` ;
> `initialisationsPour('config')` ne pousse plus `'chargerConfig'`.
> Particularité propre à cet onglet (contrairement à `journal.js`) :
> `chargerConfig()` reste aussi appelée directement par l'ancien `app.js`
> (`onProjetChange`, quand l'onglet est déjà actif au moment d'un changement de
> projet) — `config.js` la publie donc AUSSI en `window.chargerConfig`, comme
> une globale ordinaire (même patron que
> `window.rafraichirPanneauLateralResultats`, `panneau_lateral.js`).
> `retirerProjetDuSelecteur` (symétrique d'`ajouterProjetAuSelecteur`) **reste
> dans `app.js`** : il manipule le sélecteur global `#projet` du bandeau
> supérieur, pas un élément de l'onglet Configuration — `config.js` l'appelle
> via le pont (`appelerAncien`). Le bouton global « + Nouveau projet » (même
> bandeau) et tout son flux restent également hors périmètre de cette issue.
> `index.js` appelle `initialiserConfig()` une fois (délégation des boutons
> Enregistrer/Enregistrer et relancer/Supprimer ce projet, du curseur Tâches en
> parallèle et de la modale de suppression — `data-action`, retire tous les
> `onclick=`/`onchange=`/`oninput=` inline de `onglet_config.html` et
> `modale_supprimer_projet.html`). Trois fonctions PURES extraites et testées
> (`static/js/tests/config.test.js`) : `construireResumeIdentite` (résumé HTML
> de l'identité du projet), `suppressionActivable` (les 3 cases cochées ET le
> nom retapé à l'identique, insensible à la casse/aux espaces) et
> `messageStatutCommitDoc` (message de fin selon le statut du commit
> automatique de `BRIDGE_AGENT_DOC.md`, issue #645).
> **Étape 10 réalisée — purge des fuites `localStorage`, migration terminée
> (issue #644)** : `persistance.js` était conçu depuis l'étape 1 comme LE point
> d'accès unique au `localStorage`, mais son propre en-tête documentait que
> l'ancien `app.js` continuait d'y accéder directement pour les clés
> historiques. Cette étape termine la migration : `app.js` (script classique)
> passe désormais systématiquement par `window.Bridge.persistance` (pont, cf.
> §6.4) — plus aucun accès `localStorage` direct en dehors de `persistance.js`.
> Deux amorçages tournaient AVANT `DOMContentLoaded` (donc avant que le module
> socle publie `window.Bridge`, cf. `scripts.html`) : `restaurerProjet()` et
> `initNotifPc()` sont désormais posés sur `window.addEventListener(
> 'DOMContentLoaded', …)`, comme `rafraichirReplisRepTravail` le faisait déjà.
> **Fuite corrigée** : `soumettreSupprimerProjet()` (flux #587) ne purgeait
> AUCUNE clé `localStorage` du projet supprimé — `persistance.purgerProjet(nom)`
> retire désormais son cache détail (`bridge_cache_detail_<nom>_*`) et son
> entrée dans `bridge_filtres_resultats`. **Accumulation réduite** : le cache
> détail (TTL appliqué à la LECTURE seulement, jamais purgé de lui-même) est
> maintenant vidé en totalité à chaque ↻ (`purgerCacheDetailProjets(null)`,
> simplification — les projets actifs étaient de toute façon déjà repurgés à
> chaque ↻ avant #644), et des entrées des projets sortis du filtre à chaque
> bascule de filtre (`purgerCacheDetailHorsProjets`, `basculerFiltreProjet` /
> `basculerTousLesFiltres`) : un projet consulté puis masqué ne s'accumule plus
> indéfiniment. Nouvelles fonctions PURES testées (`clesCacheDetailPourProjets`,
> `clesCacheDetailHorsProjets`) + `toutesLesEntrees()` (remplace le scan brut de
> `resultats_coches.js::migrerLocalStorage`, seul autre accès direct trouvé au
> grep exhaustif).

> **Formulaire « Nouvelle issue » sorti — `static/js/creation.js` (issue #652)** :
> tout l'onglet de création quitte `app.js` (~1200 lignes retirées), comportement
> STRICTEMENT inchangé (objectif structurel). Le module regroupe :
> `collecterFormulaire`, `envoyerIssue`, la bibliothèque de **templates** (#284),
> la **pièce jointe image** (#191/#192), l'**envoi en lot** (#135/#505), les
> **détecteurs d'en-tête à la frappe** (`#Titre`, `PROJET` #109, `TIMEOUT` #111,
> `MODE` #326) + le **résumé d'en-tête** (#117), l'**aperçu**, les modales
> (confirmation/incohérence/erreur) et la **mémorisation de `notif_pc`** (#93).
> Les gestionnaires `onclick=`/`onchange=` inline de `onglet_creation.html`
> (le fragment qui en portait le plus) sont remplacés par la **délégation** du
> socle (`data-action="creation-*"`, `dom.surAction`), y compris les détecteurs
> déclenchés sur `input` de `#corps`, enregistrés dans le même ordre qu'avant.
> **Initialisation par IMPORT DIRECT** depuis `onglets.js` (`initCreation`,
> idempotente, à la première activation de l'onglet) — plus par le pont ; d'où
> `initialisationsPour('creation') === []`. Pont résiduel : `creation.js` publie
> `window.chargerTemplates` / `window.afficherMessage` (appelées par leur nom
> depuis `app.js` — `onProjetChange`, `lancerWatcher`) et appelle
> `onProjetChange()` / `mettreAJourInfoProjet()` via `appelerAncien`. `notif_pc`
> n'étant utilisée QUE par ce formulaire (le panneau latéral dérive l'état de ses
> cases 🔔 des labels GitHub, cf. `etatsCasesNotif`), sa lecture/écriture passe
> par la clé unique `persistance.CLES.notifPc` (déjà point d'accès depuis #644),
> sans duplication. Fonctions PURES nouvellement testées (jusqu'ici non
> couvertes) : `zoneEntete`, `lireChampEntete`, `retirerLigneEntete`,
> `reconnaitreModeTexte`, `detecterIncoherenceProjet`, `decouperCorpsEnBlocs`,
> `projetEffectifBloc`, `modeEffectifBloc` (`tests/creation.test.js`) ;
> `pont_globales.test.js` gagne un garde-fou du **pont inverse** (globales
> `window.*` qu'`app.js` appelle encore par leur nom).

> **Onglet En attente — ordre manuel (issue #819, suite #713/#714)** : l'onglet
> (`static/js/attente.js`, `app/issues_inbox.py`) liste les éléments de
> `issues_inbox/en_attente/` (champ d'en-tête `ATTENTE`, mis de côté par
> `scripts/watcher_issues_inbox.py` AVANT toute création). Jusqu'à l'issue
> #819, l'ordre était figé par la date de dépôt (mtime, plus ancien d'abord) —
> désormais chaque ligne porte deux boutons **↑/↓** (`POST
> /issues-attente/deplacer`, `{id, sens: "haut"|"bas"}`, échange avec le
> voisin direct dans l'ordre courant ; la première ligne n'a pas de ↑ actif,
> la dernière pas de ↓, cf. `decisionDeplacementAttente`). L'ordre choisi est
> persisté dans `issues_inbox/en_attente/.ordre/ordre.json` — **jamais** un
> fichier directement dans `en_attente/` : un sous-dossier n'est jamais un
> `chemin.is_file()`, donc `_nb_en_attente()`/la liste l'ignorent déjà
> naturellement (même principe que `rejected/.motifs`, issue #631) — rien
> dans ce mécanisme n'est donc jamais compté, affiché, lancé ou supprimé
> comme une issue en attente, et un déplacement ne touche jamais au CONTENU
> d'un fichier d'`en_attente/`. La fonction PURE
> `app/issues_inbox.py::fusionner_ordre_attente` recalcule l'ordre affiché à
> chaque lecture (`GET /issues-attente` et `POST .../deplacer`) à partir de
> ce fichier + de l'état réel du dossier : un identifiant mémorisé disparu
> du dossier (élément lancé ou supprimé) est abandonné sans laisser de trace
> ; un fichier présent mais absent de l'ordre mémorisé (dépôt manuel,
> ancienne installation) est ajouté en fin de liste, du plus ancien au plus
> récent — repli identique au comportement #713 pour tout élément jamais
> encore déplacé. Le résultat fusionné est réécrit sur disque à chaque
> lecture (auto-guérison), ce qui garantit la survie de l'ordre au
> rechargement de la page ET au redémarrage de `new_issue.py`. Côté JS,
> succès d'un déplacement → rechargement complet de la liste
> (`chargerListeAttente`), le serveur restant la seule source de vérité de
> l'ordre (pas de réorganisation DOM locale). Tests :
> `tests/test_ordre_attente_819.py` (fusion pure + routes Flask) et
> `static/js/tests/attente.test.js` (`decisionDeplacementAttente`).

> **Onglet En attente — bouton « copier » du titre (issue #823)** : pour
> recopier le titre exact d'une issue en attente vers le Chat de projet (ex.
> relancer une issue déjà traitée, #820) sans le sélectionner à la main,
> chaque ligne pose un bouton 📋 juste après `.attente-titre`
> (`data-action="attente-copier-titre"`, voir `construireLigneDOM`). AUCUN
> nouveau mécanisme de copie : le bouton réutilise `copierTexteConnu` et
> `signalerEchecCopie`, **exportés** depuis `static/js/resultats_coches.js`
> (import direct, même pattern que `resultats.js` important `resultatsCoches`
> depuis ce même fichier). `copierTexteConnu` applique exactement le même
> choix de mode que les copies de l'onglet Résultats (`modeCopie`/
> `decisionModeCopie`, #636/#782) — ClipboardItem chaîné (`chaineCopieModerne`)
> en contexte sécurisé, `execCommand('copy')` en repli HTTP non-localhost
> (`--lan`) — mais SANS la couche fetch/cache de `lancerCopie`
> (`textesPrepares`/`precharger`) : inutile ici, le titre est déjà connu
> AVANT le clic (lu dans le fichier d'`issues_inbox/en_attente/`, aucune
> requête serveur). Jamais de faux succès : `succes()` n'est appelé que si
> l'écriture a réellement eu lieu ; un échec réutilise `signalerEchecCopie`,
> qui joint le titre dans une zone sélectionnable pour un Ctrl+C manuel
> (même filet que Résultats). Logique pure : `texteACopierAttente(item)`
> renvoie le titre EXACT du fichier, jamais le repli `(sans titre)` de
> `descriptionLigneAttente` — `null` si l'élément n'a pas de titre, et dans
> ce cas `construireLigneDOM` ne pose AUCUN bouton (pas seulement masqué).
> Le titre est transmis au clic via `element.dataset.titreCopie` (propriété
> DOM, jamais concaténé dans le `innerHTML` de la ligne) ; le gestionnaire
> délégué (`dom.surAction`) appelle `evenement.stopPropagation()` pour qu'un
> clic ne puisse jamais être réinterprété comme Lancer/Supprimer/↑/↓. Tests :
> `static/js/tests/attente.test.js` (`texteACopierAttente`).

> **Onglet En attente — pastille durée typique/maximale (issue #842)** :
> chaque ligne affiche désormais, à côté de la date de dépôt, une petite
> pastille indicative « ≈ 12min · max 30min » (durée typique connue) ou
> « max 30min » seul (sinon), « durée inconnue » si rien n'est disponible.
> `max` est le `TIMEOUT` d'**une** tentative (lu dans le texte de l'issue,
> `app/issues.py::_parser_timeout`, défaut du mode compris) multiplié par
> `MAX_ESSAIS` du projet (`app/projets.py::projet_par_nom`, 3 si le projet
> est introuvable) — pour une issue **critique** (priorité `haute` ou
> `critique`, `watcher.PRIORITES_CRITIQUES`), `max` devient le mot **« infini »**
> en rouge (jamais abandonnée, reprise à chaque cycle, `watcher._gerer_abandon_max_essais`),
> avec sa propre classe CSS (`.pastille-duree-infini`, gras + couleur — le
> gras seul garantit la lisibilité sans la couleur). La durée **typique**
> (`≈`) réutilise **exactement** la même source que la pastille des issues
> en cours de l'onglet Résultats (`app.issues.estimer_duree` sur
> `logs/historique_durees.json`, repli sur `logs/etat_timeout.json` si trop
> peu d'échantillons récents) — pas une seconde source — pour la combinaison
> projet + type (`watcher.deduire_type_issue`) + mode + complexité déclarés
> dans l'en-tête de l'issue encore en attente ; lecture **best-effort**, sans
> verrou ni écriture (`None` si aucune calibration connue ou en cas d'erreur
> de lecture, cf. `app/issues_inbox.py::_lire_item_attente`/
> `_duree_typique_attente`). Ces sept champs (`timeout_s`, `max_essais`,
> `critique`, `duree_max_s`, `mode`, `complexite`, `duree_typique_s`) sont
> purement informatifs : ils ne changent ni l'ordre (#819), ni la condition
> d'attente, ni la signature de rechargement automatique (#825 — un fichier
> remplacé par une version à autre `TIMEOUT` est donc relu et sa pastille
> mise à jour sans action manuelle), ni les calculs de calibration du
> watcher. Formatage de la pastille : `static/js/attente.js::
> descriptionPastilleDureeAttente`, qui réutilise `formaterDuree`
> (`resultats.js`) sans le reproduire. Tests : `tests/test_duree_attente_842.py`
> et `static/js/tests/attente.test.js`.

> **Précharge du rapport — périmètre, ordre et borne (issue #835 point 1,
> suite #832)** : jusqu'ici, `precharderVisibles` (`static/js/resultats_coches.js`)
> préparait les premières issues non cochées de TOUS les projets connus,
> affichés ou non — sans tenir compte des pastilles sélectionnées
> (`projetsFiltresActifs`/`projetsActifsDansFiltreResultats`, `app.js`) ni
> d'un ordre précis. `candidatsPrechargement` (pure, testée sous Node) reçoit
> désormais en paramètres la liste des projets sélectionnés et une **borne
> totale** (`BORNE_TOTALE_PRECHARGEMENT = 6`, constante exportée) : elle ne
> retient que les issues des projets sélectionnés, dans la fenêtre « par
> projet : N premières » (même périmètre que `premieresParProjet`, donc que
> les pastilles), non cochées, pas déjà préparées — triées de la plus
> ANCIENNE à la plus RÉCENTE (date de création croissante, à égalité le
> numéro), tous projets sélectionnés confondus, puisqu'Alain traite les
> résultats affichés dans cet ordre. La file d'exécution
> (`filePrechargement`, un tableau explicite remplaçant l'ancienne chaîne de
> promesses) relit la sélection courante à CHAQUE défilée : une entrée dont
> le projet a été désélectionné pendant qu'elle attendait son tour est
> abandonnée SANS être préparée ; les préparations déjà PRÊTES
> (`textesPrepares`) ne sont, elles, jamais retirées. Toujours une
> préparation à la fois, rien quand `document.hidden`, comme avant.

> **Repère « prêt à copier » (issue #835 point 2)** : sur la ligne d'une
> issue non cochée, un petit repère (pastille à contour vert `✓`, classe CSS
> `.repere-pret-copie`, toujours présente dans le DOM — masquée par défaut,
> même patron que `.badge-modele`) apparaît juste après la case quand le
> texte que celle-ci copie (variante `reponse`, la SEULE copiée par la case
> depuis #787) est préparé et encore valide (`texteEstValide`). Décision pure
> `reperePretACopier(coche, entreeTexte, cleValiditeActuelle, maintenant,
> ageMaxMs)` : caché si cochée, si périmé (âge maximum ou clé de validité qui
> change) ou si rien n'est préparé. Mis à jour par `majReperesVisibles` (non
> exportée vers le pont, mais publiée dans l'objet `resultatsCoches` pour
> qu'`app.js` l'appelle après un redessin) : à la fin de chaque préparation,
> et au plus toutes les 30s tant que la page est visible
> (`setInterval`/`document.hidden`, posé dans `initialiser`). Un texte d'aide
> (`title`) porte le message complet — le repère n'est donc pas qu'une
> question de couleur.

> **Mesure côté page de la précharge (issue #835 point 4)** : à la fin de
> chaque série de préparations (file vide), un résumé court — nombre
> d'issues préparées, requêtes réseau faites (compteur `api.nombreRequetes()`
> de `static/js/socle/api.js`, avant/après la série), durée totale et
> maximale d'une préparation, mode de copie — est envoyé en `POST
> /mesure-precharge` (`silencieux:true`, échec sans incidence sur
> l'interface). Voir §14 pour le format de ligne et le rapport.

> **Module `static/js/veille.js` (issue #917, revu par #933 et #937)** : voile de
> veille/réveil, rechargement CIBLÉ de la liste sur événements et surveillance
> du flux `/stream` — détail complet dans
> `docs/contexte/interface_rafraichissement.md` (état actuel du mécanisme,
> pas l'historique). Résumé : après `delaiVeilleMin` minutes d'inactivité
> (défaut 30, 0 désactive — SEUL réglage restant du module), un voile gris
> (`#voile-veille`, `templates/fragments/voile_veille.html`) couvre
> l'interface et absorbe le premier clic/la première touche ; ce geste vérifie
> d'abord l'ancienneté du flux `/stream` (le rouvre si besoin) puis lance
> `resultats.rafraichirSelection(projetsActifsDansFiltreResultats())` — une
> variante de `rafraichir()` RESTREINTE à la sélection courante — plus le
> panneau Infrastructure et le préchargement des rapports visibles, avec un
> délai maximum (30s) et un état d'erreur explicite + bouton Réessayer. Le
> rafraîchissement PÉRIODIQUE à intervalle fixe de #917 a été RETIRÉ par #933 :
> hors veille, ce sont désormais les événements SSE `debut_issue`/`fin_issue`
> (doublons rapprochés de `fin_issue` regroupés, `doitRechargerSurFin`) qui
> déclenchent le rechargement ciblé (`resultats.chargerListe`) du PROJET
> CONCERNÉ, comme `creation_issue` (rattrapage à durée FIXE désormais,
> `RATTRAPAGE_CREATION_SEC`, plus réglable). Un minuteur local (sans appel
> GitHub) surveille en parallèle le silence du flux `/stream` lui-même (3×
> l'intervalle des battements serveur, un événement SSE NOMMÉ `battement`
> depuis #937 — `sse.js`, PAS un commentaire SSE invisible du navigateur
> comme avant ce correctif) pour le rouvrir explicitement si besoin, avec un
> délai de grâce avant la première ouverture et après chaque réouverture
> explicite (#937, sans quoi la surveillance s'auto-entretenait en boucle) et
> un seul rechargement de liste par épisode de silence. Réglage
> (`CLES.veilleDelaiMin`, `persistance.js`) affiché dans le
> panneau Infrastructure, partie globale (`#pl-zone-veille`, juste après
> l'interrupteur de son). Le bandeau rouge « connexion perdue » (point 8,
> distinct du voile) et la fenêtre de repli de la copie du rapport (point 7)
> restent hors de ce module — voir respectivement `static/js/app.js`
> (`sourceEvents.onerror`/`onopen`) et `static/js/resultats_coches.js`.

> **Note parallélisme** : HTML et JS se découpent proprement par zone. Le CSS
> est plus contraint : la cascade impose de garder l'ordre source, donc quelques
> règles partagées (`button`, `.message`, primitives) vivent dans `base.css` /
> `composants.css`. Règle : une étape ajoute ses règles dans la feuille de SA
> zone ; ne toucher `base.css`/`composants.css` que pour un changement réellement
> transverse.

### 6.6 Versionnage des fichiers servis (cache-busting)

`app/statique.py` expose deux globales Jinja (`enregistrer_aides_statiques`
dans `create_app`) :

- `url_statique(chemin)` = `url_for('static', …)` + `?v=<mtime>`. Utilisée pour
  chaque CSS, pour `app.js` et pour le `src` du module d'entrée : dès qu'un
  fichier change, son URL change, le navigateur refetch — sans vider le cache.
- `importmap_socle()` = un **import map** JSON remappant chaque module du socle
  vers son URL `?v=<mtime>`. Nécessaire car les imports RELATIFS entre modules ES
  (`import './store.js'`) ne propagent pas le `?v=` de l'importateur. Les modules
  gardent des imports relatifs (indispensables à `node --test`) ; le navigateur
  applique l'import map pour le cache-busting par fichier.

Les fichiers statiques ne sont **pas** derrière `login_requis` : les modules et
CSS sont donc servis (statut 200, `text/javascript` / `text/css`) en local,
`--lan` et `--externe`, **même session expirée** (la page protégée redirige vers
`/login`, mais pas ses ressources statiques). Vérifié par un test serveur.
`--lan` exige désormais un mot de passe comme `--externe` (issue #831,
`ACCES_RESEAU`) — ce point précis n'en change rien : seules les PAGES sont
protégées, jamais les fichiers statiques, quel que soit le mode.

### 6.7 Procédure type — sortir une fonctionnalité de l'ancien code

Pour chaque fonctionnalité migrée (étapes suivantes), dans l'ordre :

1. **Créer/compléter son module** dans `static/js/` (ex. `resultats.js`),
   importé par `index.js`. Y déplacer les fonctions concernées d'app.js ; leur
   état passe dans le **store**, leurs appels réseau passent par **api**, leurs
   messages par **toasts**.
2. **Brancher ses événements via le registre de délégation** (`dom.surAction`)
   au lieu des `onclick=` inline.
3. **Retirer les gestionnaires inline** de sa zone (fragment HTML) et les
   handlers générés en texte correspondants.
4. **Supprimer le code correspondant d'app.js.** Vérifier qu'aucune autre partie
   d'app.js n'appelle encore ces fonctions (sinon, passer par le pont le temps
   de la transition).
5. **Vérifier** : `node --test static/js/socle/tests/` (+ tests du nouveau
   module si ajoutés) et **rejouer `VERIFICATIONS_MANUELLES.md`** (au moins la
   zone touchée + le préambule « une seule connexion SSE »).

Quand app.js est vide : retirer le pont (§6.4) et le `<script src=app.js>`.

---

## 7. Alerte explicite de panne GitHub (issue #732)

### 7.1 Pourquoi

Pendant un incident GitHub (constaté les 06 et 07/10/2026), les échecs de `gh`
affichés (« Résultats — échec de chargement », erreurs 502) ne disaient pas si
la cause était une panne GitHub, la connexion internet locale ou le jeton —
il fallait aller consulter soi-même https://www.githubstatus.com/.

### 7.2 Backend — `app/github_status.py`

- `classer_echec_gh(message)` : classification **pure**, fondée sur le message
  d'erreur déjà construit par chaque appelant (`res.stderr.strip()`, "Timeout
  (gh n'a pas répondu en 30s).", …) plutôt que sur des booléens d'exception à
  plomber partout. `True` seulement pour un timeout, une erreur réseau ou une
  réponse 5xx — jamais pour une erreur normale (404/401/403/422) ni pour la
  limite de débit (déjà signalée par le bandeau ⚡, §"Indicateur de rate
  limit" / `app/rate_limit.py`).
- `verifier_statut()` : interroge `summary.json` de githubstatus.com (API
  publique, sans authentification), avec un **cache serveur d'environ une
  minute** (`SEUIL_CACHE_S`) — au plus une requête réseau par minute, quel que
  soit le nombre d'appels `gh` en échec entre-temps. Délai court
  (`TIMEOUT_REQUETE_S` = 5s) et ne lève jamais : toute erreur de la
  vérification elle-même retombe sur le message de repli « injoignable »,
  jamais sur une erreur visible supplémentaire.
- Trois messages de repli, par ordre de gravité (`calculer_message_statut`) :
  incident signalé (nom de l'incident + composants concernés parmi `Issues`,
  `API Requests`, `Git Operations`, `Webhooks`) → GitHub opérationnel malgré
  l'erreur (cause probablement locale) → GitHub et sa page de statut tous deux
  injoignables (connexion internet probable).
- **Points d'appel branchés** (`signaler_resultat_gh`, cherché avant d'écrire
  du nouveau code — aucun point central de ce type n'existait) : listes
  d'issues (`_lister_issues_labels`), détail (`issue_detail`), création
  (`creer_issue_gh`), relance (`app/interruption.py::relancer_issue`), labels
  (`modifier_label_notif`) — tous dans `app/issues.py` sauf la relance. Chaque
  réponse JSON d'échec porte un champ `panne_probable` (calculé par
  `classer_echec_gh`, aucun appel réseau à cet endroit) que le JS utilise pour
  décider de vérifier le statut — **jamais dans le chemin de la requête qui a
  échoué** : la vérification réseau elle-même n'a lieu que dans la route
  `GET /github-statut`, appelée séparément par le navigateur.
- Épisodes de panne (pas une erreur individuelle) : `signaler_resultat_gh`
  ouvre un épisode au premier échec classé `panne_probable`, le referme dès
  qu'un appel `gh` surveillé réussit de nouveau. Persisté dans
  `logs/etat_panne_github.json` (survit à un redémarrage de new_issue.py en
  cours d'épisode) ; sa cause est mise à jour à chaque `verifier_statut()`
  (y compris celles déclenchées par le polling JS, voir §7.3) pour refléter,
  à la fermeture, la DERNIÈRE cause connue pendant l'épisode.

### 7.3 Frontend — `static/js/socle/panne_github.js`

`signalerEchecPossible(reponseJson)` ne fait rien si `panne_probable` est
absent/faux. Sinon, `GET /github-statut` (séparé, non bloquant) affiche un
toast selon la gravité reçue (`erreur` pour incident/injoignable,
`avertissement` pour « cause probablement locale ») et, tant que la réponse
porte `panne:true`, se répète toutes les 60s ; dès le retour à `panne:false`,
un message « GitHub est rétabli. » s'affiche une seule fois. Branché aux cinq
points d'appel ci-dessus : `resultats.js` (listes), `app.js` (détail, relance
— via `window.Bridge.panneGithub`, script classique), `creation.js`
(création, mono-issue et lot), `panneau_lateral.js` (labels).

### 7.4 Journal des pannes — `logs/pannes_github.log`

Non versionné (sous `logs/`, déjà gitignoré). **Une ligne par épisode**,
jamais par erreur individuelle, format `cle=valeur` séparé par ` | ` (`debut`,
`fin`, `duree_s`, `cause`, `incident`, `composants`) — voir
`github_status.formater_ligne_journal`/`parser_ligne_journal`. Taille bornée à
`RETENTION_JOURS` (~un an) : purgé à chaque écriture
(`_purger_anciennes_lignes`). Ne contient jamais de jeton ni de contenu
d'issue — uniquement des horodatages et des libellés de cause/composant.

`scripts/resume_pannes_github.py` (lecture seule, aucun effet sur le reste du
fonctionnement) affiche le nombre d'épisodes et la durée cumulée, par mois et
par cause — pour juger, avec ses propres chiffres, si les coupures viennent de
GitHub ou de la connexion locale.

**Limite documentée** (issue #732) : ce journal ne voit que les pannes
survenues PENDANT que `new_issue.py` tournait ET qu'un appel `gh` d'un des
cinq points surveillés a échoué. Une coupure internet qui empêcherait aussi
`new_issue.py` de tourner, ou un échec `gh` hors de ces cinq points (ex.
`annuler_issue`/`fermer_issue`, ou tout appel de `watcher.py`/
`scripts/watcher_issues_inbox.py`, hors périmètre de cette issue), n'y
apparaît pas.

### 7.5 Limite constatée, non corrigée — `issues_inbox/` pendant une panne GitHub

Hors périmètre de l'issue #732 (le Watcher spool n'est pas modifié), mais
vérifié par lecture de code : quand `scripts/watcher_issues_inbox.py` traite
un fichier et que `gh issue create` échoue (panne GitHub comprise — aucune
distinction de cause à cet endroit), `traiter_fichier()` appelle `_rejeter()`
qui déplace le fichier vers `issues_inbox/rejected/` via
`_deplacer_vers_rejected()` — **exactement comme pour un rejet définitif**
(PROJET inconnu, titre dupliqué, etc.). Le fichier n'est donc pas perdu (il
reste visible dans `rejected/`, avec son motif, et déclenche l'alarme de
l'onglet « Résultats inbox », `app/issues_inbox.py::etat_inbox`), mais rien
ne le reprend automatiquement une fois la panne terminée — sans intervention
manuelle (le redéposer dans `issues_inbox/`), un fichier arrivé pendant une
panne GitHub de quelques minutes finit dans le même état qu'une erreur
définitive. Même mécanisme pour un lot multi-issues (`_traiter_lot`, déplacé
vers `rejected/` seulement si TOUS les blocs ont échoué).

---

## 8. Création et suppression de projet (`nouveau_projet.py` / `supprimer_projet.py`)

Même orchestrateur pour le CLI et le bouton web correspondant (mêmes étapes,
mêmes messages, comportement idempotent identique).

**`creer_projet()`** (issues #98/#99, complété par #257) : dépôt GitHub
(`gh repo create` si absent, public par défaut — issue #528) ; génère
`configs/<nom>.conf` depuis un gabarit interne ; crée les labels GitHub
requis (idempotent) ; crée `CONTEXTE.md` vide dans le répertoire de travail ;
si ce répertoire n'est pas encore un dépôt git, `git init` + `git remote add
origin` en **HTTPS** (jamais SSH) + commit initial, avec **push automatique**
**seulement si le répertoire était réellement vide** avant cette étape
(détection par ce que `git add -A` indexe réellement, pas un inventaire brut
du disque — issues #258/#260, pour ne pas confondre un `venv/` gitignoré
préexistant avec du contenu à relire avant push) ; enfin régénère
`BRIDGE_AGENT_DOC.md` (§2/§7, date en bas).

**Casse des valeurs par défaut dépôt/répertoire (issue #738)** : le NOM
interne (clé, nom du `.conf`, labels) reste toujours calculé en minuscules.
Mais `depot_defaut()`/`rep_defaut()` reçoivent désormais le nom **tel que
saisi**, pas sa version mise en minuscules, et `casse_proposee()` décide la
forme à proposer : un nom contenant au moins une majuscule interne
(`AnnuaireToken`, `ChessCoach`) est repris tel quel ; un nom entièrement en
minuscules garde le comportement historique (première lettre capitalisée :
`rummikub` → `Rummikub`). Avant #738, la casse saisie était perdue en trois
endroits avant même d'atteindre ces fonctions : `creer_projet()`,
l'assistant CLI (`etape_nom()`), et la route `verifier_nouveau_projet()`
(`app/nouveau_projet.py`) mettaient tous le nom en minuscules en entrée — et
côté JavaScript, `npVerifier()` (`static/js/app.js`) faisait de même avant
l'appel réseau. Les valeurs proposées restent modifiables à la main, comme
avant. `rep_casse_differente()` ajoute un avertissement non bloquant : si le
répertoire proposé n'existe pas encore mais qu'un dossier de même nom à
casse différente existe déjà dans le même dossier parent (Linux distingue
les majuscules, contrairement à Windows/macOS par défaut), la route
`/nouveau-projet/verifier` le signale (`rep_casse_differente` dans la
réponse JSON) et le modal l'affiche sous le champ répertoire — pour éviter
de créer un second dossier pointant sur un `.conf` différent de celui déjà
en place.

**`supprimer_projet()`** (issue #587, côté CCL/local uniquement — dépôt
GitHub, labels et côté CCW restent hors scope, traités par une issue dédiée)
démonte, dans l'ordre inverse de la création : répertoire de travail du
projet (dépôt git local inclus) ; `configs/<nom>.conf` ; régénération de
`BRIDGE_AGENT_DOC.md`. Mode `--dry-run`/aperçu disponible, sans toucher au
disque. Route web protégée par double confirmation (3 cases à cocher + nom
du projet retapé, revérifié côté serveur).

**Mise à jour de `BRIDGE_AGENT_DOC.md` — commit ET push automatiques (issue
#645)** : `regenerer_tableaux_projets.committer_pousser_doc()` committe et
pousse cette mise à jour dans le dépôt Bridge_Agent après une création ou une
suppression de projet, sans intervention manuelle — un push en échec (réseau,
conflit…) ne fait pas échouer la création/suppression, seule la doc reste à
repousser à la main.

**Garde-fou « aucun `.conf` trouvé » (issue #739)** : `regenerer()` refuse de
réécrire les tableaux §2/§7 si `configs/*.conf` ne fournit aucun projet
(dossier absent, vide, ou sans `.conf` valide) — document inchangé, erreur
renvoyée aux appelants. Protège notamment un worktree CCL isolé (`configs/`
gitignoré, donc vide hors du clone de travail principal) d'un appel qui
vidrait sinon les deux tableaux (vécu deux fois, issues #736/#737).

---

## 9. Bandeau d'expiration des jetons de l'annuaire (`app/jetons_annuaire.py`, issue #741)

Le projet séparé **annuairetoken** tient l'annuaire des échéances d'Alain
(métadonnées seulement, jamais de valeur de jeton) dans un fichier
`jetons.json`, hors de ce dépôt et hors git. Bridge_Agent le lit **en
lecture seule**, jamais ne l'écrit, pour prévenir avant qu'une échéance
n'arrive. Les seuils/niveaux (`_niveau()`, `SEUIL_ORANGE`=14j,
`SEUIL_ROUGE`=5j) vivent directement dans ce module.

**Retrait des bandeaux historiques « Éval Windows CCW » et « OAuth Token
CCW » (issue #746).** Ces deux bandeaux lisaient
`provisioning/windows/eval-expiration.json` (`app/eval_windows.py`,
supprimé) : l'échéance de la licence d'évaluation Windows du PC fixe
CCW (issue #454) et celle du `CLAUDE_CODE_OAUTH_TOKEN` du service CCW
(issue #456). L'annuaire suit désormais ces deux échéances comme deux
entrées ordinaires de `jetons.json` (saisies côté AnnuaireToken), pour
éviter le doublon d'affichage et n'avoir plus qu'un seul endroit à tenir à
jour. Le libellé du bandeau de l'annuaire est donc générique — « Échéance
`<service>` (`<id>`) », plutôt que « Jeton `<service>` (`<id>`) » — pour
rester exact face à une entrée qui n'est pas un jeton (la licence Windows).
`provisioning/windows/eval-expiration.json` et le script qui le lisait,
`provisioning/windows/verifier_expiration_ccw.py`, inutilisés depuis ce
retrait, ont été supprimés (issue #798). **L'échéance de la licence
Windows se suit désormais uniquement dans l'annuaire, à mettre à jour
quand le PC fixe CCW est réinstallé.**

**Chemin du fichier** : par défaut `~/.config/annuairetoken/jetons.json`,
surchargeable par la variable d'environnement `BRIDGE_JETONS_CHEMIN` —
réglage **global à Bridge_Agent, pas par projet**. Aucun mécanisme de
réglage global (hors `configs/*.conf`, par projet et interdit en écriture à
CCL/CCW) n'existe à ce jour dans ce dépôt pour ce genre de valeur ; une
variable d'environnement a donc été choisie faute d'alternative.

**Format lu (version 1)** : objet JSON `{"version": int, "jetons": [...]}`.
Chaque entrée de `jetons` : `id`, `service` (requis, sinon entrée ignorée),
`statut` (`actif`/`abandonné`/`expiré`, sinon ignorée), `expiration`
(`AAAA-MM-JJ` ou `""` = n'expire jamais ; mal formée → ignorée). `projets`,
`depots`, `creation`, `note` sont lus par le format mais **pas utilisés** par
le bandeau (pas de valeur par défaut nécessaire côté Bridge_Agent). Le
format n'évolue que par ajout de clés : toute clé inconnue est ignorée sans
erreur.

**Robustesse** (jamais de plantage de l'interface) :
- fichier absent → aucune alerte, silencieusement (`None`) ;
- fichier illisible (JSON invalide, ou clés `version`/`jetons` absentes) →
  message neutre « jetons.json illisible, bandeau désactivé » (niveau
  `gris`, nouvelle variante CSS de `.bandeau-eval-windows`), détail (chemin
  + exception) journalisé via `logging.getLogger(__name__).warning(...)` ;
- entrée individuelle invalide (statut inconnu, date mal formée, id/service
  manquant) → ignorée, mais comptée et affichée (« N entrée(s) ignorée(s)
  dans jetons.json ») pour qu'un jeton ne disparaisse jamais en silence ;
- statut `abandonné`/`expiré`, ou `expiration` vide → jamais d'alerte,
  jamais compté comme ignoré (entrée valide, juste sans rien à afficher) ;
- jeton `actif` dont la date est dépassée → niveau `rouge` automatiquement
  (jours restants négatifs ≤ `SEUIL_ROUGE`), message « expiré depuis N j » ;
  jours restants = 0 → « expire aujourd'hui ».

**Frontend** : `app/vues.py::index()` passe `jetons_annuaire=
etat_jetons_annuaire()` au gabarit ; `templates/fragments/bandeaux.html`
l'affiche dans un bandeau unique, réutilisant la même classe CSS
(`static/css/base.css`, `.bandeau-eval-windows` — nom de classe conservé
depuis le bandeau historique #746, inchangé).

**Tri et plafond d'affichage** (issue #742) : les jetons en alerte sont
triés par urgence — `jours_restants` croissant (les jetons déjà expirés,
jours négatifs, en premier, le plus en retard d'abord), égalité départagée
par `id` pour un affichage stable. L'affichage est plafonné à
`MAX_LIGNES_JETONS` (= 3, constante en tête du module) lignes de jetons ;
au-delà, les lignes suivantes sont remplacées par une seule ligne de
synthèse (« ⚠️ + N autre(s) jeton(s) à renouveler — voir l'annuaire »,
accord singulier/pluriel selon N). Le niveau du bandeau (`rouge`/`orange`)
reste calculé sur TOUS les jetons en alerte, avant troncature, jamais
seulement sur les lignes visibles — bien que le tri par urgence garantisse
déjà qu'un jeton masqué ne peut jamais être plus grave qu'un jeton visible.
La ligne « N entrée(s) ignorée(s) dans jetons.json » reste distincte :
toujours en dernier, hors de ce plafond, logique de niveau inchangée.

**Tests** : `tests/test_bandeau_jetons_annuaire_741.py`, fichiers factices
(`JETON_FACTICE_*`) dans des dossiers `/tmp` jetables via
`BRIDGE_JETONS_CHEMIN`, jamais sur le vrai fichier d'Alain. Sans réseau.
Couvre aussi le tri (désordre, jetons expirés d'abord, égalité par id) et
le plafond à 3 lignes (exactement 3, 4, 20 jetons ; niveau rouge même si le
jeton critique est masqué ; ligne des entrées ignorées toujours en dernier).
`tests/test_retrait_bandeaux_historiques_746.py` couvre spécifiquement le
retrait (`app/eval_windows.py` absent, `app/vues.py` propre), les seuils
réutilisés depuis `app/jetons_annuaire.py`, le nouveau libellé « Échéance »
(jeton classique et entrée de type licence Windows), et le rendu du
gabarit sans l'ancien bandeau.

## 10. Renouveler un seul jeton CCW, et le poser sur tous les services en une fois (issue #743)

Avant #743, le bouton **Finaliser** de l'onglet CCW exigeait TOUJOURS les
deux jetons (`GH_TOKEN`, propre à chaque service ; `CLAUDE_CODE_OAUTH_TOKEN`,
identique pour tous) : renouveler le seul jeton Claude obligeait à retrouver
et recoller, service par service, le `GH_TOKEN` déjà en place — long et
sujet aux erreurs de collage. Cause : `provisioning/windows/
mettre_a_jour_tokens_ccw.ps1` reconstruit l'environnement du service en un
seul `nssm set … AppEnvironmentExtra`, qui **remplace** toute la valeur —
un jeton non fourni aurait été effacé plutôt que reconduit.

**Un seul jeton peut désormais être fourni** (au moins un reste requis) :
- `app/ccw.py::ccw_finaliser_projet()` n'écrit dans le fichier de valeurs
  (clé=valeur, 0600, supprimé des deux côtés — sécurité inchangée) QUE les
  tokens effectivement fournis ; la clé absente est le signal, côté
  PowerShell, qu'il faut reconduire l'ancienne valeur plutôt que l'effacer.
- `mettre_a_jour_tokens_ccw.ps1` (section 2, nouvelle fonction
  `Lire-EnvironnementActuelService`) lit, pour le jeton omis, sa valeur
  ACTUELLE via `nssm get <service> AppEnvironmentExtra` — jamais affichée ni
  écrite sur disque, réinjectée telle quelle dans les trois lignes
  reconstruites (section 3, PATH + GH_TOKEN + CLAUDE_CODE_OAUTH_TOKEN,
  inchangé depuis #658). Si cette lecture échoue ou que la variable y est
  absente (service neuf), abandon **sans aucune modification**, message
  clair demandant de fournir les deux jetons. Comportement STRICTEMENT
  inchangé quand les deux jetons sont fournis. `finaliser_projet_ccw_auto.ps1`
  n'a pas eu besoin d'être modifié : il ne fait que relayer le même fichier
  de valeurs à `mettre_a_jour_tokens_ccw.ps1` (`-FichierTokens`).
- Port Python PUR de cet algorithme (`_extraire_valeur_env_service`,
  `_resoudre_jetons_renouvellement`), même patron que les fonctions SDDL de
  l'issue #717 (`_sddl_contient_sid` etc.) : jamais exécuté en production
  (nssm ne tourne que sur le PC fixe Windows), gardé uniquement pour des
  tests unitaires sans dépendre de Windows. Toute évolution de l'algorithme
  doit être répercutée dans les deux implémentations.

**Nouvelle action — « Poser ce jeton Claude sur tous les services CCW »**
(`static/js/ccw.js::ccwPoserTokenTousLesServices`, section dédiée du
gabarit `templates/fragments/onglet_ccw.html`) : une seule saisie du jeton
Claude, posée séquentiellement sur chaque service `CCW-Watcher*` connu
(`obtenirCcwProjetsConnus()`) en **réutilisant** la route `/ccw/finaliser-
projet` existante (sans `gh_token` ni `topic` — reconduits/ignorés côté
serveur, voir ci-dessus), jamais de nouvelle route dédiée. Résumé par
service (`OK` / `à vérifier` / `échec` / `sauté`) affiché après coup
(`#ccw-tous-resume`) ; un service en échec n'interrompt pas les suivants.

**Garde-fou avant redémarrage — un service occupé n'est jamais interrompu
de force** (point 4 de l'issue) : `planifierPoseTokenTous()` (logique pure,
`static/js/ccw.js`) réutilise ce que l'interface sait déjà de l'état « en
cours » de chaque projet — `appelerAncien('resumeProjetMonitoring', projet)`
(existant depuis #381/#627, `static/js/app.js`), **aucun appel réseau
supplémentaire**. `enCours > 0` → service sauté, signalé dans le résumé,
jamais redémarré ; état non déterminable (fonction absente/retour non
numérique) → **sauté par défaut**, sauf confirmation explicite de l'opérateur
via une seconde modale listant les projets concernés.

**Interface** (point 5) : les champs `GH_TOKEN`/`CLAUDE_CODE_OAUTH_TOKEN` de
la section « Finaliser un projet » indiquent désormais « vide = conserver
l'actuel » ; un jeton saisi reste masqué (type password + bouton œil), et
n'est jamais réaffiché après soumission (comportement déjà existant pour
les deux champs, désormais vrai aussi pour le nouveau champ de la pose
groupée).

**Tests** : `tests/test_ccw_renouveler_un_seul_jeton_743.py` (logique
Python pure + route `ccw_finaliser_projet` avec SSH substitué, jamais de
vraie machine Windows — un seul jeton accepté, aucun jeton refusé sans
appel SSH, deux jetons fournis inchangés, environnement actuel illisible ⇒
refus sans modification, aucune valeur de jeton dans les réponses JSON) et
`static/js/tests/ccw.test.js` (`planifierPoseTokenTous`,
`resumerResultatsPoseTokenTous` : service occupé sauté, état indéterminable
sauté par défaut puis posé après confirmation, décompte par statut).

### 10.1. Correctif — sortie de `nssm get` corrompue par des NUL UTF-16 (issue #744)

Un essai réel sur le service **CCW-Watcher-Scrabble** a confirmé — et
infirmé — l'hypothèse de §10 : la sortie de `nssm get <service>
AppEnvironmentExtra` est bien une ligne par variable, mais ce n'est PAS du
texte propre dans PowerShell. nssm écrit en UTF-16 ; la console qui
l'exécute (le décodage diffère entre session interactive et lancement à
distance par SSH) la redécode parfois comme du texte 8 bits. Résultat
observé : un caractère **NUL** (code 0) après CHAQUE caractère de la ligne
(la ligne `GH_TOKEN` faisait 204 caractères pour ~102 utiles), plus des
lignes parasites d'un seul NUL entre chaque variable (CR et LF UTF-16
découpés séparément — 9 lignes pour 3 variables). Les anciennes fonctions
`Lire-EnvironnementActuelService` (PowerShell) et `_extraire_valeur_env_service`
(port Python), qui cherchaient une ligne « commence par CLE= », ne
trouvaient rien d'exploitable dans ce cas — risque principal : une
extraction mal écrite aurait pu reconduire un jeton tronqué/altéré sans
message d'erreur évident, et le service aurait redémarré avec un jeton
faux.

**Lecture robuste**, quel que soit le contexte d'exécution :
1. récupérer TOUTE la sortie, retirer TOUS les NUL (peu importe leur
   position) — `ConvertTo-LignesEnvironnementPropres` (PowerShell) /
   `_nettoyer_lignes_env_service` (Python) ;
2. redécouper en lignes (CR, LF ou CRLF), couper les espaces, ignorer les
   lignes vides ;
3. extraire chaque variable en découpant sur le PREMIER signe égal
   seulement — `Extraire-ValeurEnvironnementPropre` / `_extraire_valeur_env_service`
   (signature Python inchangée depuis #743, comportement renforcé en
   interne).

**Ne jamais reconduire une valeur douteuse** (point 2) : refus — sans
modifier le service — si, après nettoyage, la valeur est vide, contient
encore un caractère de contrôle, ou si la variable attendue apparaît
plusieurs fois ou pas du tout.

**Contrôle de longueur** (points 3 et 4, PowerShell uniquement — seul
`mettre_a_jour_tokens_ccw.ps1` écrit réellement sur le service) :
- AVANT écriture, la longueur d'un jeton RECONDUIT est comparée à une borne
  plausible (`LongueurJetonMin`/`LongueurJetonMax`, 20 à 4096 caractères —
  net de sécurité grossier, pas une validation de format) ; hors bornes →
  abandon sans modification ;
- APRÈS écriture et redémarrage, l'environnement du service est relu avec
  la même lecture robuste, et la longueur de chaque jeton comparée à ce qui
  a été écrit ; tout écart est signalé « à vérifier » dans le résumé final
  (code de sortie 2). Jamais de valeur affichée dans ces contrôles — la
  longueur seule peut figurer dans un message.

Port Python (`app/ccw.py::_longueur_plausible`) : même borne, fonction pure
testable, non câblée dans `_resoudre_jetons_renouvellement` (qui reste le
port de la RÉSOLUTION des deux jetons côté #743, comportement inchangé) —
le contrôle de longueur réel n'existe que côté PowerShell, seul endroit qui
écrit effectivement sur `nssm`.

**Tests** : `tests/test_lecture_robuste_env_nssm_744.py` — échantillon
FACTICE reproduisant fidèlement la sortie réelle (texte encodé en UTF-16
petit-boutiste puis redécodé comme texte 8 bits, exactement comme observé
sur CCW-Watcher-Scrabble) ; même algorithme sur une sortie déjà propre ;
lignes vides ignorées ; variable absente/en double ; valeur contenant un
signe égal ; valeur vide ou caractère de contrôle résiduel refusés ;
`_longueur_plausible` (bornes) ; aucune valeur de jeton dans les messages
d'erreur. Ce que CCL n'a pas pu tester (pas de vraie machine Windows) :
l'exécution réelle de `mettre_a_jour_tokens_ccw.ps1` modifié (contrôles de
longueur avant/après écriture, redémarrage effectif) — à vérifier par
Alain au premier renouvellement suivant la fusion de #744.

### 10.2. Contrôle de forme d'un jeton AVANT la finalisation (issue #849)

Avant #849, la section « Finaliser un projet » ne vérifiait qu'une chose
avant l'envoi : qu'au moins un des deux jetons était renseigné. Un jeton
collé avec un espace ou un retour à la ligne en trop, ou tronqué, partait
donc tel quel vers le service Windows — le contrôle de longueur de §10.1
n'intervient qu'APRÈS coup, côté PowerShell, une fois le service redémarré,
et seulement sur un jeton RECONDUIT (jamais sur celui qui vient d'être
saisi).

**Contrôle en direct côté navigateur**, à chaque frappe/collage (événement
`input`) — `static/js/ccw.js::controlerFormeJeton(valeurBrute, typeJeton)` :
UNE SEULE fonction, paramétrée par le type de jeton (`'gh'` ou `'oauth'`),
appliquée aux trois champs concernés — `GH_TOKEN` et
`CLAUDE_CODE_OAUTH_TOKEN` de « Finaliser un projet », et le champ unique de
« Poser ce jeton Claude sur tous les services CCW ». Jamais la valeur du
jeton n'est affichée, seulement ce que renvoie cette fonction (longueur,
préfixe reconnu, booléens) — mis en forme par `libelleFormeJeton()` (ex.
« 93 caractères, préfixe github_pat_ : plausible »).

- Repères de forme ISOLÉS dans la constante `FORMES_JETONS_CONNUES`, en
  tête de `static/js/ccw.js`, pour être ajustés facilement si le format
  GitHub/Anthropic évolue : pour `gh`, `github_pat_` (93 caractères) ou
  `ghp_` (40 caractères) ; pour `oauth`, `sk-ant-oat01` (108 caractères —
  mesuré sur le jeton Claude réellement en service au moment de l'issue,
  pas une garantie de format officielle).
- Un espace ou un retour à la ligne EN BORD de jeton (début ou fin) est
  retiré AUTOMATIQUEMENT du champ et signalé dans le message affiché
  (« Espace(s)/retour(s) à la ligne de bord retirés automatiquement. »).
- Un espace ou un caractère de contrôle qui SUBSISTE au milieu du jeton une
  fois les bords nettoyés (`bloquant`) empêche la finalisation — message
  clair affiché dans le bandeau, bouton non désactivé mais la soumission
  (`ccwFinaliserProjet`/`ccwPoserTokenTousLesServices`) s'arrête avant tout
  appel réseau.
- Un préfixe inconnu ou une longueur qui ne correspond pas à la forme
  reconnue (`plausible` à `false`) donne un simple avertissement
  (« inhabituel ») qui n'empêche JAMAIS de continuer — rappelé dans le
  texte de la fenêtre de confirmation « Finaliser… » (longueur + préfixe de
  chaque jeton effectivement fourni, jamais sa valeur).

**Défense en profondeur côté serveur** (`app/ccw.py::ccw_finaliser_projet`,
`_nettoyer_bords_jeton` / `_jeton_a_caractere_bloquant`) : le contrôle
navigateur pouvant être contourné (appel direct à la route), la route
retire elle aussi les espaces/retours à la ligne de bord, puis refuse —
SANS appel SSH, et sans jamais recopier le jeton dans la réponse JSON, les
journaux ou le message d'erreur — un jeton contenant encore un espace ou un
caractère de contrôle en son milieu. Seule cette partie BLOQUANTE est
reproduite côté serveur ; la plausibilité de préfixe/longueur reste un
avertissement purement côté navigateur (elle ne protège rien côté serveur,
inutile de la dupliquer). Un jeton accepté est écrit dans le fichier de
valeurs sous sa forme NETTOYÉE (bords retirés), jamais la valeur brute
reçue.

**Inchangé** : le contrôle de longueur de §10.1 (`LONGUEUR_JETON_MIN`/
`LONGUEUR_JETON_MAX`, PowerShell uniquement, sur un jeton RECONDUIT) et la
façon dont les jetons sont effectivement posés sur les services
(`mettre_a_jour_tokens_ccw.ps1`, non modifié par #849).

**Tests** : `tests/test_controle_forme_jetons_849.py` (`_nettoyer_bords_jeton`,
`_jeton_a_caractere_bloquant` — jeton plausible non bloqué, retour à la
ligne final déjà retiré non bloquant, espace/caractère de contrôle au
milieu bloqué ; route `ccw_finaliser_projet` — refus sans appel SSH ni
fuite du jeton dans la réponse pour un jeton abîmé au milieu, acceptation
et nettoyage d'un jeton avec seulement un espace/retour à la ligne de bord)
et `static/js/tests/ccw.test.js` (`controlerFormeJeton`/`libelleFormeJeton` :
jeton plausible — GH et OAuth —, tronqué, préfixe inconnu, espace au
milieu, caractère de contrôle au milieu, retour à la ligne final et espaces
de bord retirés automatiquement, jamais la valeur affichée dans le
libellé).

---

## 11. Interruption d'une issue et verrous de traitement (issue #748, suite #323/#584/#322/#742)

### 11.1 Verrous fichier (`logs/verrous/*.lock`)

Un verrou (`watcher.py::acquerir_verrou`/`liberer_verrou`/`_chemin_verrou`)
protège chaque `REP_TRAVAIL`/worktree pendant son traitement — fichier
`<basename>-<empreinte_sha1>.lock` sous `DOSSIER_VERROUS` (gitignoré),
contenu `pid=<watcher> projet=<nom> mode=<lecture|ecriture> numero=<issue>
rep=<chemin>`. `numero=` (issue #946) identifie l'issue réellement protégée
par ce verrou, dans les trois modes (écriture, lecture active, lecture
simple — un seul point d'écriture, `_acquerir_verrou_pour_issue`) ; toujours
placé AVANT `rep=`, comme `mode=`/`projet=`/`pid=`, pour ne jamais dépendre
du chemin (seule valeur pouvant contenir un espace). Compatibilité : un
verrou posé avant cette issue (champ absent) ou une valeur corrompue sont lus
exactement comme avant, numéro simplement inconnu (None), jamais une erreur.
Un verrou est considéré périmé (repris par un autre traitement) soit par
ancienneté (`max_essais × (timeout + pause) + marge`), soit — filet
complémentaire #584 — si le PID propriétaire (`pid=`) n'est plus vivant
(sondé via `_pid_vivant`, voir §11.2) : dans ce cas la reprise est immédiate,
sans attendre la péremption par ancienneté. `watcher.taches_en_cours(nom)`
relit ces fichiers pour exposer, hors du process watcher (consommé par
`app/watchers.py::tache_en_cours`/route `/watchers`, panneau latéral
Infrastructure), la liste des tâches réellement en cours d'un projet — un
verrou dont le PID propriétaire n'est plus vivant (mort OU zombie, voir
§11.2) y est ignoré (pas compté comme « en cours »), SANS jamais supprimer
le fichier lui-même (pas son rôle — seul `acquerir_verrou`, au moment de la
REPRISE effective, le fait).

Second consommateur (issue #947, prépare la fermeture propre d'une issue,
étude #939) : `GET /issues-en-cours/<nom_projet>` (`app/watchers.py::
issues_en_cours`, même famille que `/watchers`) renvoie, pour UN projet et à
l'instant de l'appel, `{watcher_actif, issues: [{numero, mode}, ...]}` —
numéro `null` pour un verrou ancien sans `numero=`. Source unique :
`tache_en_cours`/`taches_en_cours` ci-dessus (aucun appel GitHub, aucune
lecture de la liste d'issues de l'interface) ; limite héritée : un verrou
ancien n'ayant pas de numéro, l'issue qu'il protège reste « inconnue ».
Paramètre `?exclure=<numero>` optionnel pour obtenir « les autres issues en
cours » — un numéro inconnu n'est jamais exclu par erreur.

`watcher.nettoyer_verrous_perimes()` (issue #751), appelée une fois au
démarrage de `new_issue.py`, est le SEUL endroit qui supprime un verrou
proactivement, hors reprise par `acquerir_verrou` : elle parcourt
`DOSSIER_VERROUS` et retire tout verrou dont le PID propriétaire est
certainement mort (absent ou zombie, même sonde `_pid_vivant` que §11.2) —
évite d'avoir à les retirer à la main avant un redémarrage (vécu le
11/10/2026 : Bridge_Agent #573, Relecture_Bridge #73 et #100, désignant des
process disparus et des worktrees supprimés depuis longtemps). La décision
repose UNIQUEMENT sur le process, jamais sur l'existence du `rep=` : un
verrou dont le process est VIVANT n'est jamais supprimé ici, même si son
dossier de travail a disparu — ce cas (issue restée bloquée, par exemple)
est seulement journalisé en warning (nom du verrou + PID), pour vérification
manuelle. Un verrou illisible, sans champ `pid=` exploitable, ou posé depuis
moins de 2 minutes (`AGE_MIN_NETTOYAGE_VERROUS`, course possible avec un
watcher en train de le poser) est également laissé tel quel. Best-effort
total (toute erreur est journalisée, n'empêche jamais le démarrage) et
idempotent ; ne touche jamais à un worktree ou un dossier de travail —
uniquement aux fichiers `*.lock`. Rien n'est affiché dans l'interface, tout
est journalisé dans `logs/new_issue.log`.

### 11.2 `_pid_vivant` et la détection des zombies (issue #748)

Sonde best-effort cross-plateforme (`watcher.py::_pid_vivant`, issue #584) :
POSIX via `os.kill(pid, 0)`, Windows via `OpenProcess` en droits minimaux.
Asymétrie volontaire : PID introuvable ⇒ `False` (fait certain, aucun PID
recyclé ne peut tromper une absence) ; PID trouvé vivant, sonde en échec ou
plateforme non gérée ⇒ `True` par prudence (un PID mort peut avoir été
RECYCLÉ par l'OS — « vivant » ne prouve jamais qu'il s'agit du MÊME
process).

Un second fait certain s'ajoute depuis #748 : sous Linux, `os.kill(pid, 0)`
**réussit** pour un process **zombie** (état `Z`, entrée encore présente
dans la table des process tant que son parent ne l'a pas réapé via
`waitpid`) — or un zombie n'exécute plus rien, exactement comme un PID
absent. `_pid_vivant` lit donc en complément le 3ᵉ champ de
`/proc/<pid>/stat` (`_etat_processus_linux`) ; `'Z'` ⇒ `False`. Repli sur le
comportement antérieur (prudence, `True`) si `/proc` est absent (autre OS
POSIX) ou la lecture échoue — jamais de faux zombie faute de pouvoir le
confirmer. Rien ne change côté Windows.

Incident à l'origine (Scrabble #452, 11/10/2026) : un watcher tué devenu
zombie restait considéré « vivant » — l'attente de 5s dans
`interrompre_linux` (§11.3) n'aboutissait jamais, le verrou (principal et de
worktrees) n'était jamais supprimé, et le panneau Infrastructure affichait à
tort un point vert + une tâche « en cours ». Un seul point de correction
(`_pid_vivant`) profite automatiquement à tous ses appelants :
`acquerir_verrou`, `taches_en_cours`, `app/watchers.py::watcher_actif`
(point vert/dot du panneau), le watcher spool (`app/issues_inbox.py`), et
les deux boucles d'attente de 5s d'`app/interruption.py` (Linux et
Windows). Le texte « N en cours, N en file » du panneau latéral
(`resumeProjetMonitoring`, `static/js/app.js`) reste lui basé sur les
labels GitHub (`listeIssuesResultats`), pas sur les verrous — non affecté
par cette correction, déjà correct une fois la liste d'issues rechargée
(le label `needs-human` est posé inconditionnellement en tout premier par
`route_interrompre`, voir §11.3).

`_reaper_best_effort` (`app/interruption.py`) tente un `waitpid` non
bloquant sur le PID du watcher PENDANT l'attente de 5s : il ne peut réaper
que si ce PID est un enfant DIRECT du process Flask courant (celui qui l'a
lancé via `demarrer_watcher`) — un watcher zombie dont le vrai parent est un
AUTRE process (ex. après un redémarrage de `new_issue.py`) échappe à ce
mécanisme ; c'est alors `_pid_vivant` seul qui permet de conclure
correctement.

### 11.3 Flux serveur `/interrompre` (`app/interruption.py`)

`route_interrompre()` : pose le label `needs-human` (toujours, en premier),
puis `interrompre_linux(cfg)` ou `interrompre_windows(cfg)` selon le label
`for-windows`, puis poste un commentaire — jamais de fermeture d'issue, ni
de rallumage automatique du watcher. Ces deux fonctions ciblent l'arbre
ENTIER du watcher LOCAL d'un **projet** (pas une issue précise) : sous
Linux, remontée `/proc` par PPID (`_lister_arbre`) depuis le PID publié dans
`logs/watcher-<nom>.pid`, SIGKILL de tout l'arbre, puis attente de 5s
(`_pid_vivant` sur chaque survivant, voir §11.2) avant de conclure « arbre
mort » et de supprimer le verrou principal (`_chemin_verrou(cfg.rep_travail)`)
et ceux des worktrees `mode_write` actifs (issue #337/#340). Un process
encore considéré vivant après les 5s laisse le verrou en place
(`echec_critique`, action manuelle requise) — ne JAMAIS risquer un double
traitement. Sous Windows (watcher local natif, hors délégation SSH CCW) :
même contrat, mais via le Job Object persistant du watcher
(`_arreter_arbre_windows`, issue #701/#695) — `/proc` est absent.

**Protection anti-concurrence par projet (issue #748)** : avant #748,
`route_interrompre()` n'avait AUCUNE garde — deux appels rapprochés pour le
même projet (ex. double clic faute de retour visuel, cf. §11.4) exécutaient
chacun entièrement label + étapes + commentaire, en double (vérifié par
lecture de code et par
`tests/test_interruption_double_appel_748.py::scenario_sans_garde_deux_appels_dupliquent_tout`,
qui appelle le cœur technique directement depuis deux threads). Désormais,
un verrou en mémoire (`threading.Lock` + `set` de noms de projet,
`_projets_en_interruption`) protège l'exécution : un second appel pour un
projet déjà en cours d'interruption répond IMMÉDIATEMENT (HTTP 409,
`deja_en_cours: true`) sans exécuter la moindre étape. Le cœur technique
(label + étapes agent + commentaire + statut global) est factorisé dans
`_executer_interruption()`, appelable directement SANS cette garde par les
tests qui documentent le comportement antérieur.

### 11.4 Retour visuel et garde JS (issue #748)

L'appel réseau de `/interrompre` peut durer plusieurs secondes (arbre de
process + attente de 5s côté serveur) ; avant #748, aucun retour visuel
n'accompagnait cette attente (`interrompreIssue`, `static/js/app.js`), d'où
le double clic à l'origine de l'incident Scrabble #452. Désormais, dès la
confirmation acceptée : les déclencheurs existants (bouton « Interrompre »
de la ligne — `interrompreDepuisLigne`/`actions_ligne.js`, mécanisme ciblé
#949 ou historique selon l'issue, voir §11.7 — et bouton « Interrompre et
relancer » du panneau latéral — `data-action="pl-interrompre-relancer"`,
`interrompreEtRelancer`, qui réutilise `interrompreIssue` tel quel) sont
désactivés visuellement (`_marquerInterruptionEnCours`, curseur d'attente,
libellé « Interruption en cours… » sur le bouton) jusqu'à la réponse ; en
cas d'erreur, réactivés et l'erreur affichée comme avant ; en cas de succès,
la fenêtre de résultat existante s'ouvre comme avant (liste/panneau
reconstruits, rien à restaurer).

Garde JS par couple (projet, numéro) partagée par les deux déclencheurs
(tous deux appellent `interrompreIssue`) : un clic pendant qu'une
interruption est déjà en cours pour ce couple est ignoré avec un message
court. Logique pure testable (`cleInterruption`/`demarrerInterruption`/
`terminerInterruption`, `static/js/actions_ligne.js`, exposées via
`window.Bridge.actionsLigne`) — seule l'application au DOM reste dans
`app.js` (non testable sous Node, cf. `static/js/tests/README.md`).

### 11.5 Boucle d'attente de `claude` (issue #948, préparation de l'étude #939)

Dans `lancer_claude`, l'ancien `proc.communicate(timeout=timeout)` bloquant
est remplacé par `_attendre_fin_claude` : une boucle de sondage par tours
d'environ 3s (`INTERVALLE_SONDAGE_CLAUDE_S`), sans aucun changement de
résultat observable (stdout/stderr/code retour, gestion du dépassement de
délai identiques) hors interruption explicite (§11.6). Chaque tour appelle
`_verifier_demande_interruption`, le point d'extension que branche #949.

### 11.6 Interruption propre d'UNE issue (issue #949, étude #939)

Contrairement à `/interrompre` (§11.3, watcher ENTIER d'un projet),
`app.interruption.route_demander_interruption` dépose un fichier-sentinelle
propre à (projet, numéro) sous `logs/demandes_interruption/`, relu par
`_verifier_demande_interruption` ci-dessus : seule CETTE issue est arrêtée
(`needs-human`, pas un échec), priorité absolue sur l'arrêt dit « critique ».
Détail complet, limites connues (processus détachés, mode interactif) :
`docs/contexte/interruption_issue.md`.

### 11.7 Actions par issue sur la LIGNE de résultat (issue #950)

Les boutons « Annuler l'issue » / « Interrompre » / « Relancer » / « Fermer »
vivent désormais sur la ligne de chaque issue (`static/js/actions_ligne.js`,
décision pure `boutonsActionLigne`), jamais dans le panneau de détail ni le
panneau Infrastructure — un bouton de panneau peut viser une autre issue que
celle crue affichée (sélection qui « saute », §9quater de
`docs/contexte/interface_rafraichissement.md`), un bouton de ligne ne peut
viser que SA PROPRE issue. « Interrompre » bascule sur le mécanisme ciblé
§11.6 ou sur le mécanisme historique §11.3 selon que l'issue est interactive
(`mecanismeInterruptionLigne`). « Annuler l'issue » (`app.issues.annuler_issue`)
revérifie via `app.watchers.tache_en_cours` (§11.1) que l'issue n'a pas
démarré entre-temps avant de la fermer. Détail complet :
`docs/contexte/interruption_issue.md`.

### 11.8 Fermeture propre d'une issue EN COURS depuis sa ligne (issue #951)

« Fermer » apparaît désormais aussi sur une issue EN COURS (pas seulement
`needs-human`, §11.7) : `static/js/app.js::fermerIssueEnCoursDepuisLigne`
orchestre, CÔTÉ CLIENT et sans nouvelle route, la séquence « dépose la
demande ciblée §11.6 → attend (30s max, sondage local `/issues-en-cours`
§11.1) que l'issue ne figure plus en cours → ferme seulement alors
(`/fermer-issue`, §11.7) » pour une issue normale ; pour une issue
interactive (jamais couverte par §11.6), une fenêtre propose d'interrompre
d'abord les autres issues en cours du projet (ou ferme directement s'il n'y
en a aucune), sans jamais arrêter quoi que ce soit sans ce choix explicite.
`app.issues.fermer_issue` retire en outre `needs-human` APRÈS la fermeture
(best-effort) : une issue fermée manuellement ne s'affiche donc plus comme
un échec. Détail complet : `docs/contexte/interruption_issue.md`.

---

## 12. Plancher TIMEOUT pour les issues en écriture (issue #752)

Avant #752, une issue en écriture dont le fichier déposé omettait `TIMEOUT`
recevait le défaut `TIMEOUT_CLAUDE` du projet (300s pour la plupart) — bien
trop court pour une tâche d'écriture typique (300-1100s), cause de plusieurs
dépassements. Le défaut est désormais décidé **au dépôt**, puisque c'est le
seul point où l'absence de `TIMEOUT` est encore distinguable d'une valeur
voulue (une fois écrit dans l'en-tête de l'issue, les deux cas sont
indiscernables).

Constante unique `watcher.PLANCHER_TIMEOUT_ECRITURE` (900s), importée par
`scripts/watcher_issues_inbox.py` et `app/issues.py` — jamais redéfinie.

- **Dépôt par fichier** (`scripts/watcher_issues_inbox.py::construire_body`) :
  sans `TIMEOUT` dans le fichier, une issue en écriture reçoit
  `max(TIMEOUT_CLAUDE, PLANCHER_TIMEOUT_ECRITURE)` ; une tâche Chef en
  écriture reçoit en plus `max(TIMEOUT_CHEF, PLANCHER_TIMEOUT_ECRITURE)` ;
  lecture/lecture active restent inchangées (`TIMEOUT_CLAUDE` tel quel). Un
  `TIMEOUT` présent dans le fichier n'est jamais relevé par ce plancher
  (seule exception préexistante : le plancher Chef de l'issue #111). La
  fonction retourne aussi `info_timeout` (texte ou `None`), journalisé dans
  `logs/issues_inbox.log` (« TIMEOUT absent : défaut de 900s appliqué »)
  quand le défaut a dû être calculé.
- **Formulaire web** (`static/js/creation.js::timeoutDefautSelonMode` /
  `appliquerTimeoutDefaut`) : même règle pour la valeur PRÉ-REMPLIE du champ
  Timeout, recalculée au changement de projet et de mode — jamais si le
  champ a déjà été modifié à la main ou synchronisé depuis un `TIMEOUT`
  collé (`detecterTimeoutDansCorps`). Publiée en globale `window.*` (pont,
  §6.4) pour `app.js::mettreAJourInfoProjet`, qui reste seul à appeler
  `/config/<projet>`.
- **Filet de sécurité** (`watcher.py::extraire_timeout`) : une issue en
  écriture créée à la main sur GitHub, donc sans passer par les deux chemins
  ci-dessus, reçoit le même plancher si elle n'a AUCUNE ligne `TIMEOUT` —
  `mode` (déduit des labels GitHub par l'appelant, jamais du corps) est
  désormais un paramètre de la fonction.
- `app/issues.py::_parser_timeout` (badge d'estimation, miroir documenté de
  `watcher.extraire_timeout`) applique la même règle, pour que le badge
  affiché à l'écran corresponde au budget réellement utilisé par le watcher.
- `nouveau_projet.py::GABARIT_CONF` : `TIMEOUT_CLAUDE` par défaut passé de
  300 à 900 pour les **nouveaux** projets uniquement — aucun `configs/*.conf`
  existant n'est modifié.

## 13. Panneau Infrastructure — « ↺ Relancer les allumés » (issue #753)

Avant #753, pour déployer un changement de `watcher.py`, seul « ↺ Relancer
tous les CCL » permettait de relancer les watchers déjà actifs — mais il
allume aussi tous les éteints (14 projets), qui scrutent alors GitHub toutes
les 11s pendant leurs 20 min d'auto-extinction sans aucune utilité (~1500
appels, près d'un tiers du quota horaire). « ▶ Lancer les éteints » ne
couvrait pas non plus ce besoin (sens inverse).

Nouveau bouton **« ↺ Relancer les allumés »** (`static/js/panneau_lateral.js`,
zone `#pl-zone-monitoring`, entre les deux boutons existants) : relance
uniquement les watchers CCL **actuellement actifs** (même source `/watchers`
que « ▶ Lancer les éteints »), un à la fois — la relance en échec d'un projet
ne bloque pas les suivants (`relancerSequentiellement`). Il **n'affiche
même pas** le bouton s'il n'y a aucun watcher actif (comme « ▶ Lancer les
éteints » ne s'affiche pas s'il n'y a aucun éteint).

Il **saute** (sans le relancer) tout watcher actif dont le décompte « en
cours » n'est pas nul (`resumeProjetMonitoring`, déjà en mémoire côté
`app.js` pour l'affichage du monitoring — aucun fetch réseau supplémentaire) :
un redémarrage interromprait la tâche en cours. Logique pure, testée sans DOM
(`static/js/tests/panneau_lateral.test.js`) :
- `selectionnerWatchersActifsARelancer(noms, watchersMap, resumeParProjet)` →
  `{relances, ignores}` (un éteint n'apparaît dans AUCUNE des deux listes —
  hors périmètre de ce bouton, pas un « ignoré » à signaler) ;
- `resumerRelanceActifs(relances, ignores)` → texte « N relancé(s), M
  ignoré(s) » (+ noms des projets occupés si M>0) et type de toast : `succes`
  (non comptabilisé, option de l'issue #747 — l'utilisateur vient de cliquer)
  tant qu'aucun projet n'est occupé, `avertissement` (toujours comptabilisé)
  dès qu'un seul l'est ;
- `relancerSequentiellement(projets, lancerUnProjet)` — même patron que les
  boucles déjà en place dans `sidebarRelancerTousEteints`/
  `sidebarRelancerTousCCL`, extrait ici pour rester testable sous Node.

Les deux boutons existants sont inchangés dans leur fonctionnement — seule
une info-bulle a été ajoutée sur « ↺ Relancer tous les CCL » rappelant qu'il
allume aussi les watchers éteints.

## 14. Mesure continue de charge de l'interface web (issue #835)

### 14.1 Pourquoi

La précharge du rapport (#832, étendue #835 — voir §6.5) coûte du processeur
serveur (fetch + reconstruction du texte, appels `git` sous-jacents) et des
requêtes réseau supplémentaires, sans qu'aucun chiffre n'existe pour juger si
un frein est nécessaire. Plutôt qu'une mesure ponctuelle, un échantillonneur
tourne en continu pendant l'usage normal ; un script agrège ensuite le
journal produit. Cette issue ne limite PAS la précharge elle-même — le frein
éventuel se décidera sur ces chiffres, dans une issue ultérieure.

### 14.2 Échantillonneur serveur — `mesure_charge_interface.py`

Module racine, **indépendant de Flask** (même répartition que
`etat_cases_cochees.py` / `app/cases_cochees.py`) : `app/charge_interface.py`
est la seule couche qui importe `flask`.

- **Compteurs de requêtes** (`enregistrer_requete`/`relever_et_remettre_a_zero`) :
  protégés par un verrou (`threading.Lock`) — le serveur de développement
  Flask tourne avec `threaded=True` (`new_issue.py`), plusieurs requêtes
  peuvent appeler `enregistrer_requete` en même temps. Posés par les
  crochets `before_request`/`after_request` (`app/charge_interface.py`,
  `enregistrer_hooks(app)`, appelée depuis `create_app()`) — volontairement
  légers : une lecture d'horloge (`time.monotonic`) et une addition, jamais
  d'E/S disque par requête. La **route enregistrée est le GABARIT Flask**
  (`request.url_rule.rule`, ex. `/issue/<nom_projet>/<numero>`), **jamais
  l'URL résolue** : substituer le vrai nom de projet/numéro d'issue violerait
  l'exigence « aucun numéro d'issue, aucun titre, aucun secret » de cette
  mesure.
- **CPU serveur + fils** (`differences_cpu(avant, apres)`, pure) : différence
  de deux appels `os.times()` (`user+system`, propres ET enfants — couvre les
  sous-processus `git` lancés par le serveur), jamais une valeur absolue
  isolée.
- **Boucle d'échantillonnage** (`_boucle_echantillonnage`, thread daemon
  démarré par `demarrer_echantillonnage()`) : une ligne JSON par minute
  (`INTERVALLE_ECHANTILLON_S = 60`) dans `logs/charge_interface.log`, rotation
  par taille réutilisant `JournalRotatifDate` de `watcher.py` (5 Mo,
  5 archives — `TAILLE_MAX_OCTETS`/`NB_ARCHIVES`). Une exception sur UN
  échantillon est rattrapée et journalisée sur stderr, jamais propagée : la
  boucle continue indéfiniment, le serveur n'est jamais affecté. Démarré
  **explicitement par `new_issue.py`** (comme `surveiller_heartbeat`/
  `surveiller_transitions`), pas depuis `create_app()` — sinon chaque
  application Flask créée par un test en démarrerait un.

Exemple de ligne d'échantillon :
```json
{"type": "echantillon", "horodatage": "2026-11-01T10:00:00+00:00", "cpu_s": 0.42, "nb_requetes": 7, "duree_totale_s": 1.23, "duree_max_s": 0.5, "route_plus_lente": "/issue/<nom_projet>/<numero>"}
```

### 14.3 Résumé côté page — `POST /mesure-precharge`

À la fin de chaque série de préparations (file vide, voir §6.5), la page
envoie un résumé court : `nb_issues_preparees`, `nb_requetes`,
`duree_totale_ms`, `duree_max_ms` (nombres ≥ 0) et `mode`
(`'moderne'|'repli'`). La route (`app/charge_interface.py::route_resume_precharge`,
`login_requis` comme toute route utilisateur) rejette un corps au-delà de
`TAILLE_MAX_CORPS_RESUME` (1 Ko), tout champ inconnu ou manquant, toute
valeur non conforme — rien d'autre n'est jamais journalisé. Écrit un second
type de ligne (`"type": "resume_precharge"`) dans le MÊME journal. L'envoi
échoue en silence côté page (`silencieux:true` + `.catch`) : ce n'est qu'une
mesure, jamais un chemin critique.

### 14.4 Rapport — `scripts/rapport_charge_interface.py`

Lecture seule, ne modifie jamais rien. Lit le journal actif ET ses archives
de rotation (`lire_journal_et_archives`, glob `charge_interface.log.*`),
regroupe par jour (date UTC de l'horodatage) et affiche, par jour : nombre
d'échantillons, processeur moyen/pic/95e centile **par minute, en
pourcentage d'un cœur** (`cpu_s` de l'échantillon ÷ 60s — un dépassement de
100% signale plusieurs cœurs sollicités en parallèle, pas une anomalie),
requêtes totales et route la plus lente du jour, puis pour les séries de
précharge : leur nombre, durée médiane et maximale, nombre moyen de
requêtes. `--jours N` (défaut 7) limite le rapport aux N journées les plus
**RÉCENTES PRÉSENTES DANS LE JOURNAL** — pas aux N derniers jours
calendaires à l'instant où le rapport tourne (un serveur resté éteint une
semaine produirait sinon un rapport vide alors que les données existent).
Sans journal : message clair, code de sortie 0.

---

## 15. Template d'audit par projet et bouton « Préparer l'audit » (issue #848)

### 15.1 Pourquoi

Les issues d'audit d'un projet sont toujours structurellement les mêmes pour
ce projet, mais chaque projet a son propre texte. Avant cette issue, lancer
un audit demandait de redemander le texte au Chat de Diagnostique_Programme
puis de le déposer à la main dans `issues_inbox/`. L'onglet Configuration du
projet à auditer permet désormais d'IMPORTER ce texte une fois (template
d'audit) puis de PRÉPARER l'issue d'audit en un clic — l'issue est toujours
créée sur `diagnostique_programme`, jamais sur le projet audité.

### 15.2 Backend — `app/audit.py`

Un seul template d'audit par projet, stocké dans `configs/audit_<projet>.json`
(gitignoré) — un objet UNIQUE, volontairement DISTINCT de
`configs/templates_<projet>.json` (bibliothèque de templates ordinaires,
issue #284, `app/templates.py`) : stockage séparé pour que le template
d'audit n'apparaisse jamais, par erreur, dans la liste déroulante « Charger
un template » du formulaire du projet audité lui-même (`GET
/templates/<projet>` ne lit jamais ce fichier).

L'import (`POST /audit/<projet>/importer`, multipart, champ `fichier`)
réutilise **telle quelle** `scripts/watcher_issues_inbox.py::extraire_champs()`
— le même parseur que les fichiers déposés dans `issues_inbox/` — plutôt que
d'en écrire un second : un fichier produit par un Claude Chat (même format,
en-tête `| CHAMP | valeur |` + `#Titre:` + corps, §3.3 du DOC) s'importe tel
quel. La COMPLEXITE, elle, n'est PAS un champ d'en-tête de ce parseur (elle
reste embarquée dans le corps, voir §6 du DOC et le commentaire de
`CHAMPS_ENTETE`) : elle est extraite séparément via
`watcher.extraire_complexite_pour_historique()`, avec repli `'normal'` +
avertissement si absente ou non reconnue, puis sa ligne est retirée du corps
conservé (`retirer_ligne_entete`) pour qu'elle ne soit jamais dupliquée avec
celle que le sélecteur de complexité du formulaire web (§15.3) ajoutera à la
création de l'issue d'audit.

Les champs `PROJET` et `REPO_CIBLE` du fichier importé sont TOUJOURS ignorés
(jamais enregistrés) : l'audit est créé sur `diagnostique_programme` et son
Dépôt cible est calculé depuis le `REP_TRAVAIL` (Linux) du projet audité au
clic sur « Préparer l'audit » (jamais depuis le fichier). Un avertissement
est renvoyé — mais n'empêche jamais l'import — si `PROJET` est présent et
différent de `diagnostique_programme`, ou si `REPO_CIBLE` est présent et ne
correspond pas (chemin résolu) au `REP_TRAVAIL` du projet audité.

Trois routes (`app/__init__.py`), toutes `login_requis` comme le reste de
l'interface :
- `GET /audit/<projet>` — template courant, ou `{"existe": false}` ;
- `POST /audit/<projet>/importer` — importe/REMPLACE le template existant
  (toujours un seul objet, pas d'historique) ;
- `DELETE /audit/<projet>` — supprime le template (404 si aucun).

Aucun éditeur : la section affiche un aperçu en LECTURE SEULE ; pour modifier
un audit, on modifie le fichier `.txt` puis on le réimporte (confirmation
côté navigateur avant d'écraser un template déjà présent).

### 15.3 Sélecteur de complexité du formulaire « Nouvelle issue » (point 4)

`templates/fragments/onglet_creation.html` porte désormais un sélecteur
`#complexite` (quatre valeurs exactes `rapide`/`court`/`normal`/`lourd`,
défaut `normal`, à côté de Priorité/Timeout). `creation.js::collecterFormulaire()`
le transmet (`complexite`), mémorisé/rechargé par la bibliothèque de
templates (issue #284) au même titre que les autres champs — `CHAMPS_TEMPLATE_DEFAUTS`
(`app/templates.py`) y ajoute `complexite` (défaut `"normal"`) ET
`repo_cible` (défaut `""`, point 5 : le Dépôt cible est désormais mémorisé
par TOUS les templates, pas seulement utilisable à l'audit) — un ANCIEN
template, enregistré avant cette issue sans ces deux clés, se recharge sans
erreur (défauts appliqués comme pour tout champ absent).

Côté serveur, `app.issues.formater_entete()` acceptait déjà un paramètre
`complexite` optionnel (issue #601) jamais alimenté par le formulaire web :
`construire_body()` lui transmet maintenant `data["complexite"]` (ignoré si
hors de `watcher.NIVEAUX_COMPLEXITE`, comme `modele_ponctuel`/`repo_cible`).
`construire_labels()` ne pose plus `LABEL_SANS_COMPLEXITE` (issue #844) dès
que ce champ porte une valeur reconnue — en plus de l'ancienne condition
(ligne `COMPLEXITE` déjà présente dans un corps collé directement) — pour
qu'une issue créée par ce sélecteur porte la ligne `COMPLEXITE` et jamais le
label informatif « sans-complexite ».

### 15.4 Bouton « Préparer l'audit » — `static/js/config.js` (point 2)

Toute la logique vit dans `static/js/config.js` (même fichier que le reste de
l'onglet Configuration) : `chargerAudit()` est appelée à chaque
(re)chargement de l'onglet, au même titre que `chargerConfig()`. Le bouton
« Préparer l'audit » (`disabled` tant qu'`auditPreparable()` est faux — sans
template, un message explique pourquoi) :

1. lit le `REP_TRAVAIL` du projet audité (`GET /config/<projet>`) ;
2. bascule le sélecteur global `#projet` sur `diagnostique_programme` puis
   **attend** `onProjetChange()` — rendue ASYNC dans `static/js/app.js` pour
   cette occasion (elle ne faisait auparavant qu'un fire-and-forget sur
   `mettreAJourInfoProjet`) : sans cet `await`, le remplissage du TIMEOUT par
   défaut et de la visibilité du champ Dépôt cible, tous deux asynchrones,
   risqueraient de s'exécuter APRÈS nos propres valeurs et de les effacer
   (course) ;
3. remplit titre/corps/timeout/mode/complexité (template d'audit) et Dépôt
   cible (REP_TRAVAIL du projet audité, PAS celui de Windows) ;
4. affiche un bandeau (`#audit-bandeau`, `onglet_creation.html`) nommant
   explicitement le projet audité ET `diagnostique_programme` — jamais
   silencieux sur la destination réelle de l'issue ;
5. bascule sur l'onglet « Nouvelle issue » par un clic DOM délégué
   (`.onglet[data-onglet="creation"]`), pas par un import direct
   d'`onglets.js::activerOnglet` — `onglets.js` importe déjà
   `config.js::chargerConfig`, un import retour créerait un cycle.

Le formulaire et ses vérifications existantes (titre obligatoire,
anti-doublon, validation du Dépôt cible pour un projet dynamique…) sont
réutilisés tels quels : Alain relit puis clique lui-même sur « Envoyer »,
aucun envoi automatique.

### 15.5 Cas particulier — audit de `diagnostique_programme` lui-même (point 3)

Quand le projet audité EST `diagnostique_programme`, le Dépôt cible calculé
est son propre `REP_TRAVAIL` : `REPO_CIBLE` résolu == `REP_TRAVAIL` résolu,
traité par `watcher.py` comme un périmètre FIXE normal (§7 du DOC, issue
#837) — aucun code spécifique n'était nécessaire côté audit, ce cas découle
naturellement du flux décrit en 15.4.

---

## 16. Watchers : trace d'arrêt, arrêt non propre, alerte « en file, watcher éteint » (issue #945)

### 16.1 Pourquoi

Le 23/11/2026, un watcher de projet a disparu brutalement (aucun signal
tracé, aucune exception, aucune auto-extinction) et l'issue suivante de ce
projet est restée en file sans que rien ne le signale dans l'interface
(étude #938). Trois volets, aucune supervision qui relancerait un watcher
mort (ça reste hors périmètre, cf. #682) :

### 16.2 Trace de la cause d'un arrêt (`watcher.py`)

`signal.signal(signal.SIGTERM, _gestionnaire_signal_arret)`, posé dans
`main()` juste après `acquerir_verrou_processus` (§11) — seul signal de
terminaison qui, sans gestionnaire, tuerait le process immédiatement et
silencieusement (SIGINT lève déjà `KeyboardInterrupt`, géré et tracé depuis
toujours dans la boucle principale, désormais avec le nom du signal en plus).
`_gestionnaire_signal_arret` journalise le nom du signal puis reproduit
EXACTEMENT le même arrêt propre que `KeyboardInterrupt`/l'auto-extinction
(retrait du fichier PID, `sys.exit(0)`) — le comportement d'arrêt ne change
pas, seule la trace est ajoutée. `if __name__ == "__main__":` journalise en
plus (`log.critical`) toute exception qui échapperait à `main()` sans passer
par un de ces chemins déjà tracés, avant de se propager normalement. Un
signal NON interceptable (SIGKILL, OOM killer) ne laisse par construction
toujours rien — c'est le volet suivant qui le détecte après coup.

### 16.3 Détection d'un arrêt non propre au démarrage suivant (`watcher.py`)

`detecter_arret_non_propre(cfg)`, appelée dans `main()` juste après le
verrou et AVANT que le fichier PID ne soit réécrit avec le PID de cette
nouvelle instance : si `logs/watcher-<nom>.pid` existe encore et que son PID
n'est plus vivant (`_pid_vivant`, §11.2), journalise un `log.warning` net
(`formuler_avertissement_arret_non_propre`, logique pure) citant ce PID et
la dernière ligne du journal lue AVANT ce démarrage
(`_derniere_ligne_journal`). Les trois sorties propres existantes
(auto-extinction, `KeyboardInterrupt`, et désormais `_gestionnaire_signal_arret`
ci-dessus) retirent toutes ce fichier avant de sortir — aucune ne déclenche
donc cet avertissement au démarrage suivant ; seul un arrêt dont la cause
échappe entièrement au process (SIGKILL, OOM killer) le laisse en place.

### 16.4 Alerte « en file, watcher éteint » dans l'interface

Quand un projet a au moins une issue en file (`resumeProjetMonitoring.enFile`,
`static/js/app.js`, déjà en mémoire) alors que son watcher est éteint
(`store.watchers`, déjà en mémoire — **aucun appel GitHub supplémentaire**),
depuis plus d'un délai de grâce de 60s (`DELAI_GRACE_ALERTE_WATCHER_MS`,
`static/js/panneau_lateral.js`) — ce délai évite une fausse alerte pendant la
fenêtre où `redemarrer_si_eteint` (app/watchers.py) vient de relancer le
watcher au dépôt d'une issue mais n'a pas encore eu le temps de publier son
fichier PID.

`evaluerAlertesWatchers(watchersMap)` (`panneau_lateral.js`), appelée à
chaque lecture de `/watchers` (`rafraichirWatchersPartages`, tourne en
continu dès le chargement de la page, panneau Infrastructure ouvert ou non)
est l'UNIQUE calcul : un point de départ de grâce par projet
(`referenceAlerteWatcherMs`, réarmé dès que la condition cesse d'être
réunie) et un épisode déjà signalé (`episodeAlerteWatcherSignale`) pour
n'émettre qu'UN SEUL toast par épisode (`toasts.avertissement`, cf. §6.3) —
même patron que la détection de silence du flux `/stream` (§14 du DOC,
issue #937). Le résultat (`{nom: {alerte, enFile}}`) est écrit dans
`store.alertesWatchers` et lu aux deux endroits demandés, sans second
calcul :
- la ligne du panneau Infrastructure (`rendrePanneauLateralMonitoring`) —
  `<div class="pl-alerte-watcher">⚠️ N en file, watcher éteint</div>`, juste
  sous le résumé « en cours/en file » existant, à côté du bouton « ▶ Lancer »
  déjà présent ;
- le badge du filtre projet de la liste des résultats (`majAlertesBadgesProjets`,
  `static/js/app.js`, abonné à `store.alertesWatchers`) — classe CSS
  `.filtre-projet.alerte-watcher` (bordure ambre + ⚠️) et `title` au survol.

Logique pure testée sans DOM (`static/js/tests/panneau_lateral.test.js`) :
`enAttenteWatcherEteint(enFile, watcherActif)`, `fautAlerterWatcherEteint(depuisMs,
seuilMs)`, `doitNotifierAlerteWatcher(alerteActive, episodeDejaSignale)`,
`texteAlerteWatcher(enFile)`. L'alerte disparaît d'elle-même (aucune action
requise) dès que le watcher redevient actif ou que plus aucune issue n'attend
— `evaluerAlertesWatchers` réévalue tout à chaque cycle de `/watchers`, sans
mémoire d'un état « alerté » persistant au-delà de ces deux conditions.
Aucun redémarrage automatique du watcher n'est déclenché par cette alerte.

### 16.5 Lancement automatique au dépôt d'une issue — constat (sans changement de comportement)

Deux composants lancent le watcher local **à la demande**, tous deux via
`app/watchers.py::redemarrer_si_eteint(cfg)` → `demarrer_watcher(cfg,
forcer=False)` (jamais `demarrer_watcher_ou_differer`, réservé au bouton
manuel « Enregistrer et relancer »/panneau latéral, §13) :
`app/issues.py::envoyer()` (formulaire web, issue #202) et
`scripts/watcher_issues_inbox.py::_traiter_bloc` (spool `issues_inbox/`,
issue #486 — chemin probable d'une issue déposée par CC). `demarrer_watcher(forcer=False)`
ne (re)lance que si `watcher_actif(cfg)` répond `False` — lecture du fichier
PID puis `_pid_vivant` (§11.2).

Hypothèse retenue pour l'incident du 23/11/2026 (#937 non relancé alors que
le watcher était mort depuis #934) : l'asymétrie VOLONTAIRE de `_pid_vivant`
(« PID trouvé vivant, sonde en échec ⇒ `True` par prudence — un PID mort
peut avoir été RECYCLÉ par l'OS », §11.2) s'applique ICI SANS le filet du
verrou OS `acquerir_verrou_processus` (§11, issue #908) — celui-ci protège
uniquement contre un SECOND watcher lancé par erreur, il n'intervient pas
dans `watcher_actif()`/`redemarrer_si_eteint`. Si le PID resté dans
`logs/watcher-<nom>.pid` après le crash a été RECYCLÉ par l'OS pour un autre
process quelconque avant 17:48:46, `watcher_actif()` répond alors (à tort)
`actif=True` et `demarrer_watcher(forcer=False)` ne relance rien — sans la
moindre trace (ni exception, ni log.warning, cohérent avec le constat de
#938). L'hypothèse zombie est écartée : `_pid_vivant` détecte déjà
spécifiquement ce cas (`'Z'` ⇒ `False`, §11.2), qui aurait donc correctement
permis la relance.

Non vérifié avec les journaux réels de l'incident (`logs/issues_inbox.log`,
`logs/new_issue.log`) : ces fichiers n'existent pas dans ce worktree isolé
(gitignorés, propres au déploiement réel, hors périmètre de ce worktree) —
à confirmer par Alain sur le déploiement. Correctif le plus simple si
confirmé : ne plus se fier à la seule liveness du PID dans
`watcher_actif()`/`redemarrer_si_eteint` pour un fichier PID plus ancien que
l'auto-extinction la plus longue observée, ou faire porter à ce fichier une
empreinte supplémentaire (heure de démarrage du process lue sur
`/proc/<pid>/stat`, comparée à l'écriture) pour distinguer un PID recyclé —
non implémenté ici (pas « quelques lignes » évidentes, et nécessite une
vérification sur le déploiement réel avant tout correctif).

## 17. Résistance à une coupure réseau (issue #952)

### 17.1 Pourquoi

Coupure internet du 24/11/2026 (~14:10-14:35) : trois issues laissées dans
un état bancal sur trois projets différents (rummikub #265, alchess #383,
diagnostique_programme #115), alors que le travail avait été fait ou
presque. Cause commune : `watcher.py` ne distinguait pas « GitHub ou le
service d'IA est injoignable » de « il n'y a rien à faire » ou « cette
tentative a vraiment échoué » — trois symptômes concrets :
- `lister_issues()` renvoyait `[]` aussi bien pour « aucune issue » que pour
  « `gh issue list` a échoué » : une issue `needs-human` absente de cette
  liste à tort était déclarée « disparue des issues ouvertes (fermeture
  manuelle probable) » et sa place libérée, et l'auto-extinction (§16,
  issue #200) comptait la panne comme de l'inactivité réelle (watchers
  alchess/rummikub éteints en pleine coupure) ;
- un commentaire (résultat, échec...) qui échouait après ses tentatives
  immédiates (`commenter_resultat_avec_retry`, 1+3 essais) était seulement
  journalisé puis PERDU — rummikub #265 : texte du rapport perdu (fichier
  temporaire déjà supprimé), issue restée ouverte sans label ;
- une tentative `claude` échouant vite (code 1, ~79 caractères de sortie)
  parce que l'outil n'atteignait plus son service était prise pour une vraie
  erreur (authentification absente #763, ou bloquante #760) et déclenchait
  un abandon définitif immédiat — consommant les tentatives restantes pour
  rien (alchess #383, diagnostique_programme #115).

### 17.2 Distinguer l'échec d'une liste d'une liste vide (`lister_issues`)

`lister_issues()` retourne désormais `None` (et non plus `[]`) quand l'appel
`gh issue list` échoue lui-même (code de retour non nul ou exception) — `[]`
ne signifie plus que « appel réussi, aucune issue trouvée ». `main()` teste
`issues is None` avant tout traitement :
- si `None` : **aucun** des traitements habituels n'a lieu ce cycle
  (`_reconcilier_issues_en_cours_fermees`, calcul de `travail_a_faire`,
  `traiter_issue`) — aucune issue n'est déclarée disparue, aucune règle de
  fermeture manuelle (issue #576) n'est appliquée ;
- le compteur d'inactivité (`derniere_activite`) n'est ni remis à zéro ni
  testé pendant la panne (variable `en_panne_liste`, vraie entre le cycle où
  la liste échoue et celui où elle réussit de nouveau) : à la sortie de
  panne, `derniere_activite` est DÉCALÉE de la durée exacte de la panne
  (`derniere_activite += duree_panne`) — le temps passé sans pouvoir lire la
  liste ne compte ainsi jamais comme de l'inactivité, sans pour autant
  prolonger artificiellement la fenêtre d'auto-extinction au-delà de ce qui
  aurait été observé sans la panne ;
- une seule ligne de journal au début de la panne (`log.error`) et une seule
  à son retour (`log.info`), jamais une par cycle.

### 17.3 Publications GitHub en attente (`logs/publications_en_attente/<projet>/`)

`commenter_issue`, `ajouter_label`, `fermer_issue`/`_fermer_issue_sans_done`
et `commenter_resultat_avec_retry` restent des wrappers PUBLICS (même
signature, même comportement de retry existant) autour de primitives
« brutes » sans mise en attente (`_commenter_issue_brut`,
`_ajouter_label_brut`, `_fermer_issue_brut`). Quand le wrapper public épuise
ses tentatives immédiates déjà existantes (1 essai pour `commenter_issue`/
`ajouter_label`/`fermer_issue`, 1+3 pour `commenter_resultat_avec_retry`),
`_mettre_en_attente(numero, action, payload)` écrit un fichier JSON sous
`logs/publications_en_attente/<projet>/` (gitignoré comme tout `logs/`) :
nom `<ns>-issue<N>-<action>.json` (préfixe en nanosecondes, tri
lexicographique = ordre FIFO), contenu `{projet, numero, action,
horodatage, ...payload}` avec le TEXTE COMPLET (jamais tronqué) ou le nom
du label. Quatre actions : `"commentaire"`, `"commentaire_resultat"`,
`"label"`, `"fermeture"`.

Rejeu (`rejouer_publications_en_attente`) : appelé juste après chaque
`lister_issues()` réussi (preuve fraîche que GitHub répond, sans appel
réseau supplémentaire pour le constater) ET une fois au démarrage de
`main()` (watcher arrêté pendant la panne). Parcourt les fichiers dans
l'ORDRE D'ORIGINE et s'arrête au premier échec (jamais de saut qui
inverserait l'ordre) ; un fichier rejoué avec succès est supprimé
immédiatement, jamais rejoué une seconde fois. Cas particulier
`"commentaire_resultat"` : au succès de la republication, l'issue est
ENFIN fermée (`fermer_issue`, qui se remet elle-même en attente si elle
échoue à son tour) — jusque-là elle reste ouverte, SANS label, occupant
toujours sa place dans `issues_en_cours`/`_issues_write_bloquees_needs_
human` (`_guards_precoces_et_bootstrap` refuse de la retraiter tant qu'une
publication `"commentaire_resultat"` reste en attente pour elle —
`_publication_en_attente_pour`, couvre aussi un redémarrage du watcher
PENDANT la panne, `issues_en_cours` reparti à vide).

Limite connue, assumée : la republication différée d'un commentaire de
résultat ferme l'issue mais ne met PAS à jour l'historique des durées ni la
calibration TIMEOUT (§12/BRIDGE_AGENT_DOC.md §19), et n'émet pas la
notification de succès (bip/notify-send) — seule la notification
d'échec initiale a été émise à l'utilisateur. Un succès republié après une
panne reste donc visible sur GitHub (commentaire + fermeture) mais invisible
des statistiques de calibration.

### 17.4 Ne pas consommer une tentative pendant une panne réseau

Dans la boucle de tentatives (`_traiter_issue_synchrone`), immédiatement
après le test d'interruption demandée (#949, priorité absolue inchangée) et
AVANT tous les autres garde-fous d'échec (verdict illisible #777, erreur
bloquante #760, tentative anormalement rapide #763, trace de timeout,
abandon `max_essais`) : si la tentative qui vient d'échouer est un échec de
PROCESS réel (`stderr_brut is not None` — jamais un rapport d'agent reclassé
après coup par #581/#757, où `stderr_brut` vaut toujours `None`) ET que
`_reseau_disponible()` répond faux, le watcher appelle
`_attendre_retour_reseau(numero)` : sondage espacé de
`INTERVALLE_SONDAGE_RESEAU_S` (30s) jusqu'au retour du réseau ou
`DUREE_MAX_ATTENTE_RESEAU_S` (30 min). Si le réseau revient : la tentative
est refaite À L'IDENTIQUE, SANS être comptée (`tentative -= 1` puis
`continue`). Au-delà du délai maximal : abandon NORMAL, exactement comme si
`CFG.max_essais` était atteint (`_gerer_abandon_max_essais`, qui respecte la
distinction critique/non-critique inchangée) — le commentaire d'échec qui
en résulte passe par la mise en attente du §17.3 s'il échoue lui aussi.

`_reseau_disponible()` : une connexion TCP nue (pas de TLS, pas de requête
HTTP — `_hote_joignable`, 5s de timeout par hôte) vers `github.com` ET vers
l'hôte du service d'IA de l'agent courant (`HOTES_SERVICE_IA`, défini pour
`"claude"` → `api.anthropic.com`, best-effort non confirmé pour `"vibe"` →
`api.mistral.ai`). **Limite explicitement assumée** (demandée par l'issue
#952) : un hôte joignable au niveau TCP ne prouve PAS que l'API qu'il sert
répond réellement (authentification, quota, panne applicative isolée) —
seule une vraie tentative `claude`/`gh` le dirait avec certitude, ce qui
consommerait justement ce qu'on cherche à préserver pendant une panne.

Hors panne (réseau disponible — cas très largement majoritaire), ce bloc ne
change RIEN : `_reseau_disponible()` répond vrai immédiatement et tout le
reste de la gestion d'échec continue exactement comme avant l'issue #952.

### 17.5 Visibilité

Journal : une ligne au début et à la fin de chacune des deux pannes
possibles (liste, §17.2 ; tentative, §17.4), jamais une par cycle/sondage.
Interface (`app/watchers.py::watchers()`, route déjà existante, déjà
sondée toutes les 30s par le panneau latéral) : deux champs supplémentaires
par projet, lecture locale PURE (fichier marqueur + comptage de fichiers,
AUCUN appel GitHub) —
- `en_panne_reseau` : existence de `logs/watcher-<nom>.reseau_panne`, posé
  par `watcher._signaler_entree_panne_reseau`/`_signaler_sortie_panne_
  reseau` (compteur de raisons actives, partagé entre le cycle principal et
  les threads mode_write — le marqueur ne disparaît que quand aucune raison
  n'est plus active) ;
- `publications_en_attente` : `watcher.nb_publications_en_attente(nom)`,
  nombre de fichiers sous `logs/publications_en_attente/<nom>/`.

`static/js/panneau_lateral.js` affiche ces deux champs sous forme d'une
ligne « ⚠️ en attente du réseau — N publication(s) en attente » par projet
concerné (réutilise la classe `pl-alerte-watcher` déjà stylée).

Marqueur jamais figé (issue #1005) : constat du 21-24/12/2026 (alchess),
marqueur périmé affiché pendant 3 jours sur un watcher pourtant inactif —
les threads mode_write qui tiennent une raison sont DÉMONS (#337), donc
tués sans passer par leur `finally` si le process se termine pendant qu'ils
attendent le réseau (arrêt brutal, mais aussi un arrêt PROPRE demandé/pour
inactivité survenant à ce moment précis). Double filet : `watcher.main()`
supprime tout marqueur déjà présent à CHAQUE démarrage
(`nettoyer_marqueur_panne_reseau_perime`, le compteur de raisons actives
reparti à zéro redétectera une panne toujours en cours normalement) ET
chaque sortie du watcher (signal, extinction pour inactivité, exception non
interceptée) vide elle-même le compteur et retire le marqueur
(`_reinitialiser_panne_reseau_a_la_sortie`). Affichage : « en attente du
réseau » n'apparaît plus jamais pour un watcher INACTIF — seul le compte de
publications réellement en attente reste affiché dans ce cas, lui toujours
utile (`texteAlerteReseau`, panneau_lateral.js).

### 17.6 Ce qui n'a pas changé

Aucun délai, aucune règle de tentative ni aucun message ne change hors
panne : `PAUSE_ENTRE_TENTATIVES`, `CFG.max_essais` (3 tentatives réelles
pour une vraie erreur réseau disponible), la calibration du TIMEOUT (§12),
les verrous (§11.1), l'interruption par issue (#949, §11.6) restent
strictement inchangés. `configs/*.conf` n'a reçu aucune modification.

### 17.7 Recherche filtrée par label GitHub peu fiable (issue #971)

Le 02/12/2026, à deux reprises, `gh issue list --label <label> --state
open` (l'appel qu'utilisait `lister_issues()` jusqu'ici) a renvoyé une
liste incomplète ou vide alors que l'issue existait bien, ouverte, avec le
bon label : fin d'après-midi, #968 invisible plus de vingt minutes (le
watcher s'est éteint de lui-même, cru inactif) ; vers 20h30, #970
(Bridge_Agent) et #513 (Scrabble) absentes de la liste filtrée, #513
apparue puis disparue. Dans les deux cas, `gh issue list --state open`
(SANS filtre de label) renvoyait bien toutes les issues ouvertes, avec leur
label correct, et `gh issue view` fonctionnait — le défaut était
spécifique à la recherche filtrée côté serveur GitHub, sans la moindre
erreur signalée (distinct du §17.2 : ici l'appel RÉUSSIT, juste avec un
contenu tronqué). La page d'état publique de GitHub affichait « All
Systems Operational » pendant le second incident : elle ne détecte pas ce
défaut, et n'est donc jamais consultée pour ça.

`lister_issues()` ne filtre donc plus par `--label` côté GitHub : elle lit
TOUTES les issues ouvertes (`gh issue list --state open --limit
LIMITE_ISSUES_LISTE`, limite explicite à 500 pour ne jamais tronquer
silencieusement — la CLI tronquerait sinon à 30), puis filtre sur
`CFG.label` en Python. Les filtres existants (sécurité for-linux/for-windows
#477, garde auteur #563, tri FIFO #134) restent inchangés, appliqués après
ce filtrage. Le watcher se fie désormais à cette liste complète pour
décider quoi traiter.

En complément, un simple CONTRÔLE (`verifier_filtre_label_github`, appelé
depuis `lister_issues()` à chaque cycle mais n'effectuant la requête de
contrôle elle-même qu'au plus une fois toutes les
`INTERVALLE_CONTROLE_FILTRE_LABEL_S` secondes, ~5 min — jamais à chaque
cycle de 10s) reproduit l'ANCIENNE requête `--label` (`_lister_issues_
filtre_label_brut`) et la compare à la liste complète filtrée sur
`CFG.label` (`_comparer_listes_label`). Si une issue y figure mais est
absente du résultat de l'ancienne requête : un seul `log.warning` («  La
recherche filtrée de GitHub oublie des issues (ex. #970) : le watcher les
voit quand même grâce à la liste complète. ») et une seule notification par
les canaux existants (`notifier()`, opt-in `notif_pc` de l'issue
concernée) — jamais répétés tant que le défaut
persiste (état `_defaut_filtre_label_actif`) ; une seule ligne `log.info`
quand les deux listes redeviennent identiques. Ce contrôle ne modifie
JAMAIS `issues` : toute erreur de la requête de contrôle elle-même (code de
retour non nul, JSON illisible, exception) est ignorée en silence, sans
jamais interrompre le cycle. La page d'état GitHub n'est volontairement
jamais consultée par ce contrôle (voir ci-dessus, elle ne signale pas ce
défaut).

Délai de grâce (issue #975) : une issue absente de l'ancienne requête mais
créée depuis moins de `DELAI_GRACE_NOUVELLE_ISSUE_S` (3 min, `_issue_
assez_ancienne`, d'après `createdAt`) n'est ni comptée ni citée — simple
délai normal d'indexation de la recherche filtrée côté GitHub (quelques
secondes à quelques dizaines de secondes), observé à presque chaque dépôt
d'issue les 02 et 03/12/2026, et bien plus court que le vrai défaut visé
ci-dessus (plus de vingt minutes). Une date de création absente ou
illisible est traitée par prudence comme ancienne (jamais écartée).

## 18. Garde CSRF, liste d'hôtes acceptés et cookie de session (issue #961)

Premier audit de Bridge_Agent (#113 de Diagnostique_Programme, règle
SEC-018) : aucune des 53 routes POST et 3 routes DELETE n'avait de
protection contre les requêtes envoyées depuis un autre site — risque
présent même en local, sans mot de passe (n'importe quel site ouvert dans
le navigateur peut viser `127.0.0.1:5100`), aggravé en `--lan`/`--externe`
où une session par cookie est en jeu.

`app/garde_csrf.py::garde_csrf_origine` (crochet `before_request`, posé
dans `create_app()` avant les crochets de mesure de charge) pose deux
contrôles, sans jeton CSRF ni changement du JavaScript :
- **Origine** — requête POST/PUT/PATCH/DELETE avec un en-tête `Origin`
  présent dont l'hôte diffère de l'hôte de la requête (`Origin: null`
  compte comme différent) → 403. `Origin` absent (scripts/outils locaux,
  ex. `/notifier-*`) laisse passer : leur propre garde est une issue
  séparée.
- **Liste d'hôtes acceptés** — TOUTE requête (lecture comprise : seul
  rempart contre le rebinding DNS, où un site hostile pointé sur
  127.0.0.1 envoie un `Origin` égal à son `Host`) doit avoir un `Host`
  (hôte:port) dans la liste DYNAMIQUE du mode réseau courant
  (`_hotes_acceptes`, relue à chaque requête depuis `app.config` —
  `PORT`/`MODE_RESEAU` posés par `new_issue.py` via
  `garde_csrf.configurer_reseau()`, `TUNNEL_HOTE` posé par
  `app/tunnel.py::demarrer_tunnel` une fois le tunnel levé). `127.0.0.1`
  et `localhost` restent acceptés dans les trois modes (appels locaux des
  scripts) ; `--lan` ajoute l'adresse IP de la machine (déterminée par
  connexion UDP factice) et son nom d'hôte ; `--externe` ajoute l'hôte
  public du tunnel, connu seulement après son démarrage.

Cookie de session (`app.config`, posé dans `create_app()`) :
`SESSION_COOKIE_SAMESITE = "Lax"` dans les trois modes ; `HttpOnly` déjà
actif par défaut dans Flask ; `SESSION_COOKIE_SECURE` posé à `True`
UNIQUEMENT en `--externe` par `configurer_reseau()` — sûr dans ce mode
car `new_issue.py` y fournit `ssl_context` à `app.run()`, donc le port
5100 n'accepte alors QUE des connexions TLS (aucun accès HTTP direct n'est
possible pendant que le mode `--externe` tourne).

## 19. Garde des routes `/notifier-*`, secret partagé et `/heartbeat` sous `login_requis` (issue #962)

Suite du premier audit de Bridge_Agent (#113 de Diagnostique_Programme,
règles SEC-015 « authentification exigée dès que la surface exposée peut
écrire » et SEC-029 « garde couvrant tous les chemins ») : les sept routes
`/notifier-fin-issue`, `/notifier-debut-issue`, `/notifier-fichier-recu`,
`/notifier-creation-issue`, `/notifier-fichier-refuse`,
`/notifier-case-decochee` et `/notifier-issue-a-surveiller` n'ont jamais
porté `login_requis` (appelées par des scripts locaux, pas par le
navigateur — §18 les exemptait déjà explicitement du contrôle d'origine).
Deux d'entre elles ont un effet réel sur l'état persistant
(`/notifier-case-decochee`, `/notifier-issue-a-surveiller`) ; les autres
diffusent de faux événements SSE. La garde CSRF (§18) seule ne suffisait
pas : en `--externe`, le tunnel cloudflared tourne SUR cette machine, donc
ses requêtes relayées arrivent aussi depuis la boucle locale (voir le
commentaire de `_adresse_cliente` dans `app/auth.py`).

**Garde commune** — `app/garde_notifier.py::garde_notifier`, crochet
`before_request` posé dans `create_app()` en plus de (pas à la place de)
`garde_csrf_origine` (§18). Ne s'applique qu'aux chemins commençant par
`/notifier-` (`request.path.startswith("/notifier-")`) : couvre par
construction toute future route de cette famille, sans qu'il faille penser
à l'y ajouter (SEC-029 ; voir `tests/test_garde_notifier_962.py`, qui
parcourt `app.url_map`). Refuse (403, message générique qui ne révèle pas
la condition en cause) toute requête qui ne remplit pas LES QUATRE
conditions suivantes :
1. adresse source = boucle locale (`remote_addr` 127.0.0.1/::1) ;
2. aucun en-tête posé par le tunnel — familles `Cf-*` et `X-Forwarded-*` ;
3. aucun en-tête `Origin` (un script n'en envoie jamais, un navigateur si
   — ferme aussi la porte à un site web ouvert dans le navigateur) ;
4. secret partagé (en-tête `X-Secret-Notifications`) présent et correct —
   comparaison à temps constant (`hmac.compare_digest`). Secret serveur
   absent/illisible/vide → refus de TOUTES les requêtes `/notifier-*`,
   jamais d'acceptation par défaut.

Une fois ces conditions passées, la taille du corps est bornée
(`MAX_CORPS_OCTETS`, 400 — pas 403, ce n'est plus une question
d'authentification).

**Secret partagé** — `app/secret_notifications.py`, même principe que
`configs/secret_key.bin` (issue #676) : `configs/secret_notifications.bin`,
créé par `create_app()` s'il est absent (création EXCLUSIVE,
`os.O_CREAT|os.O_EXCL`, droits 600 posés DIRECTEMENT par `os.open`, sans
fenêtre où le fichier existerait avec des droits plus permissifs ; droits
resserrés à 600 s'il existait déjà avec d'autres permissions). Nom
volontairement SANS extension `.conf` : le garde-fou de `watcher.py`
(`_empreinte_configs`/`_restaurer_configs_modifies`, issue #318) ne
surveille que `configs/*.conf`, jamais ce fichier. Propre à CHAQUE
MACHINE, jamais partagé entre le ThinkPad et le PC Windows (décision
d'Alain) : `watcher.py` et les scripts sont le même code sur les deux,
mais chaque machine a son propre couple `new_issue`/watcher et vise
toujours SA PROPRE interface locale. Jamais committé (`.gitignore`), jamais
journalisé ni affiché. `scripts/traitement_fin.py` et
`scripts/watcher_issues_inbox.py` le relisent à CHAQUE appel (jamais à
l'import) et l'envoient hexadécimal dans l'en-tête dédié ; fichier
absent/illisible → appel SAUTÉ et journalisé en une ligne (journal du
script, ou sortie d'erreur à défaut), jamais d'exception.

**Validation des entrées** — `app/validation_notifier.py` (numéro entier
strictement positif, nom de fichier simple, textes/listes de taille
bornée) + vérification que `projet`/`depot` correspond à un projet
RÉELLEMENT configuré (`app.projets.projet_par_nom`/`projet_par_depot`),
appliquée PAR ROUTE (`app/fin_issue.py`, `app/cases_cochees.py`,
`app/notifications_poller.py`) avant tout effet — 400 si invalide.

**`/heartbeat` sous `login_requis`** — contrairement aux sept routes
ci-dessus, `/heartbeat` (`app/cycle_vie.py`) est appelé par le NAVIGATEUR
(`static/js/app.js`), jamais par un script local : il ne peut donc pas
porter le secret partagé, mais peut porter la session comme le reste de
l'interface. Vérifié dans le code (pas seulement supposé) : il n'est
chargé que par la page principale (déjà derrière `login_requis`),
`templates/login.html` ne l'appelle jamais — la protection ne retire donc
rien d'utile avant connexion. Session expirée/déconnectée dans un onglet
resté ouvert : le `fetch('/heartbeat', ...).catch(() => {})` de
`static/js/app.js` suit la redirection 302 vers `/login` sans jamais lever
d'erreur JS (promesse résolue, pas rejetée) — le heartbeat cesse
simplement de faire avancer `LAST_HEARTBEAT`, exactement comme `/events`
(déjà sous `login_requis`) cesse de faire avancer `LAST_SSE_ACTIVITE` dans
le même cas : `surveiller_heartbeat()` (`app/cycle_vie.py`) finit par
couper le serveur, un comportement déjà présent avant cette issue, pas une
régression.

## 20. Retrait des fichiers chiffrés/clés parasites du suivi git (issue #963)

Suite du premier audit de Bridge_Agent (#113 de Diagnostique_Programme,
règle SEC-011 « aucun secret, même chiffré, dans le dépôt ») : `gh.bin`
(jeton GitHub chiffré, mort), `bootstrap_publique.pem` (copie racine
obsolète — le code utilise `configs/ccw_bootstrap_publique.pem`, déjà
gitignoré), `test_pause_p1.txt` et `screen/Image_collee.png` (fichiers
parasites) étaient suivis par git à tort. Retirés du suivi (`git rm
--cached`, copies locales conservées, aucune réécriture d'historique) et
ajoutés au `.gitignore`, avec un garde-fou général `/*.bin` / `/*.pem` à la
racine. `tests/test_secrets_hors_suivi_git_963.py` échoue si un fichier
`.bin`/`.pem`/`.key`/`.p12`/`.pfx` redevient suivi par `git ls-files`,
hors `EXCEPTIONS` (vide par défaut). Ce test fonctionne aussi dans une
copie sans `.git` (extraction `git archive`, comme le fait le crochet
`pre-push`) : il bascule alors sur un parcours direct des fichiers du
dossier (issue #964), figé dans un instantané pris au chargement du module
pour ne pas être contaminé par d'autres tests qui recréent en cours de
route des fichiers normalement gitignorés (`configs/secret_key.bin`,
etc.) ; `tests/lancer_tous_les_tests.py` l'exécute en tout premier (liste
`FICHIERS_PRIORITAIRES`) pour que cet instantané voie l'extraction telle
que livrée, avant que les autres tests de la suite n'y écrivent quoi que
ce soit (issue #965).

Même audit #113, volet chaîne d'approvisionnement : `requirements.txt` et
`requirements-dev.txt` épinglent désormais des versions exactes (dépendances
indirectes comprises) au lieu de simples bornes minimales, pour qu'une
réinstallation ne tire jamais une version non testée (issue #966).

Même audit #113 : `configs/*.conf` et `identite_locale.conf` (réglages
propres à la machine, dont les topics de notification) sont désormais
créés/réécrits en droits 600 (`permissions_conf.py`, même principe que
`configs/secret_notifications.bin` #962), et resserrés à 600 au démarrage de
`new_issue.py` s'ils l'étaient moins (`watcher.resserrer_permissions_configs`,
issue #967) ; le garde-fou #318 (`watcher._restaurer_configs_modifies`) ne
comparant que le contenu, un simple changement de droits n'est jamais pris
pour une modification à restaurer.

---

## 21. Onglet « Nouvelle issue » — roue de secours personnelle d'Alain (issue #968)

L'onglet « Nouvelle issue » (`data-onglet="creation"`, template
`templates/fragments/onglet_creation.html`) reste dans l'interface, mais
c'est une roue de secours strictement **personnelle à Alain** : Claude Chat
n'y a pas accès, ne s'y réfère pas et ne raisonne jamais en fonction de lui
(décision #968). Pour Claude Chat, la seule méthode de création d'une issue
est le dépôt d'un fichier `.txt` dans `issues_inbox/` (`BRIDGE_AGENT_DOC.md`
§3). Ce qui suit documente, pour CCL/CCW, le comportement propre à ce
formulaire — déplacé ici depuis `BRIDGE_AGENT_DOC.md` pour ne rien perdre :

- **`LABELS`** : consommé par `new_issue.py` (route de création) pour
  ajouter des labels GitHub supplémentaires à ceux posés d'office — même
  mécanisme (`construire_labels()`) que celui mis en miroir côté fichier
  déposé dans `scripts/watcher_issues_inbox.py`.
- **`REPO_CIBLE`** : le formulaire affiche, pour les projets à
  `PERIMETRE_DYNAMIQUE=true` (issue #125), un champ obligatoire « Dépôt
  cible » (issue #829).
- **`DOMAINES`** : pas de champ dédié côté formulaire (à la différence de
  `LABELS`) — à écrire en texte libre dans le corps de l'issue.
- **`CREATION`** : n'est généré que par le formulaire, via la case
  « Projet CCW » — déclenche le bootstrap automatique d'un nouveau service
  CCW dédié de bout en bout (§16 de `BRIDGE_AGENT_DOC.md`).
- **Pièces jointes image** (issues #191, #248) : Alain ajoute une image
  depuis cet onglet (upload PNG/JPEG/GIF, intégré automatiquement au corps
  via une URL `raw.githubusercontent.com`).
- **Démarrage automatique du service `for-windows`** (issues #709/#711) :
  créer une issue `for-windows` depuis ce formulaire démarre aussi
  automatiquement en arrière-plan le service dédié du projet, au même titre
  qu'un fichier déposé dans `issues_inbox/` (`BRIDGE_AGENT_DOC.md` §14).

À ne pas confondre avec le formulaire « Nouveau projet » (`modale_nouveau_
projet.html`), qui reste utilisé et documenté normalement dans
`BRIDGE_AGENT_DOC.md` (§2, §8.3) — il ne concerne pas la création d'issue
mais celle d'un projet.

## 22. Tests concurrents : jamais de durée fixe pour provoquer ou éviter une course (issue #970)

`tests/test_instance_unique_et_reclamation_881.py` élargissait la fenêtre
de course entre deux threads avec un `time.sleep` fixe — instable sous
charge (le thread retardé pouvait arriver après la fin de l'autre). Remplacé
par une synchronisation par événements (le thread qui crée n'en ressort
qu'une fois les autres threads concernés revenus de leur propre tentative),
avec un délai de sécurité généreux pour ne jamais bloquer. Règle pour tout
futur test concurrent de ce dépôt : synchroniser sur un événement constaté,
jamais sur une durée fixe.

Diagnostic : la reproduction (voir rapport de clôture #970) a aussi révélé
une course réelle, indépendante de ce test, entre `_reclamer_fichier()` et
`recuperer_fichiers_en_cours_orphelins()` dans
`scripts/watcher_issues_inbox.py` — corrigée par l'issue #972 (voir
`tests/test_course_reclamation_orphelins_972.py`, reproduction par
instrumentation de `Path.rename`, toujours sans durée fixe). Solution
retenue : `_reclamer_fichier()` écrit désormais le marqueur de propriétaire
AVANT le renommage vers en_cours/, pas après — le fichier n'est donc jamais
visible dans en_cours/ sans marqueur lisible.

Cas résiduel, plus étroit (deux traitements visant le MÊME nom de fichier
au même instant — marqueur partagé), **corrigé par l'issue #974** (voir
`tests/test_reclamation_exclusive_marqueur_974.py`) : `_ecrire_proprietaire()`
crée désormais ce marqueur de façon EXCLUSIVE (`O_CREAT | O_EXCL`) — c'est
cette création, pas le renommage, qui constitue la réclamation ; celui qui
la perd renonce sans toucher au fichier ni au marqueur de l'autre.

---

*Document technique interne — voir `BRIDGE_AGENT_DOC.md` pour l'usage du bridge.*
