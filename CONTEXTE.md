# CONTEXTE — bridge_agent

Injecté en tête de chaque prompt CCL (`FICHIER_CONTEXTE`, plafond 4000 car.).
Référence complète : `BRIDGE_AGENT_DOC.md` (+ `ARCHITECTURE.md`).

## Règles
- Bridge inter-agents : Claude Chat (CC) délègue des tâches à Claude Code
  Linux (CCL) — et Windows (CCW) — via des GitHub Issues. Flux : CC crée une
  issue → `watcher.py` la détecte → l'agent exécute → poste le résultat en
  commentaire → ferme l'issue → notification. Bridge_Agent se développe
  lui-même par ses propres issues (dogfooding).
- Maintenance de ce fichier : si ta tâche modifie une règle, une
  convention, l'architecture ou une dépendance, mets à jour ce CONTEXTE.md
  dans le même commit, en 1 à 3 lignes (jamais un récit — il va dans
  `CHANGELOG-<N>.md`). Au-delà de 4000 car., déplace le détail dans un
  fichier `docs/contexte/<domaine>.md`, indexé ci-dessous.

## Architecture
Structure du code, modules `app/`, décisions : `ARCHITECTURE.md` §1-2.
- **`watcher.py`** — watcher générique unique (`--config configs/<nom>.conf`),
  partagé par tous les projets et les deux plateformes (un watcher + un log
  par projet). Flux, verrou d'instance : `BRIDGE_AGENT_DOC.md` §1.
- **`new_issue.py` + `app/`** — interface web Flask (port 5100), tourne en
  permanence sur le ThinkPad. `--externe` → tunnel cloudflared + login.
- **`configs/`** (gitignoré, un `.conf`/projet) ; **`provisioning/windows/`**
  + **`systemd/`** pour le déploiement ; **`scripts/`** (bip).

## Conventions
- **Français** pour tout ce qui est nommé librement (identifiants,
  commentaires, clés de config) ; anglais gardé pour les contrats existants
  (labels GitHub, drapeaux CLI, mots-clés Python).
- **Mode par défaut : lecture seule.** N'armer l'écriture que si demandé
  explicitement. **CCL ne pousse JAMAIS** : il committe `backup + fix` en
  local, Alain vérifie puis pousse lui-même.
- **Scripts `.ps1` : BOM UTF-8 obligatoire** (octets `EF BB BF`) dès la
  création, sinon PowerShell 5.1 plante sur les accents.
- **Tests** : passent dans une copie sans `.git` (crochet `pre-push` via
  `git archive`).
- **Dépendances** : versions exactes épinglées ; montée volontaire et
  testée, jamais automatique.

## Index des fichiers de domaine
- `docs/contexte/mode_interactif.md` — à lire avant de toucher au mode
  interactif (session tmux, surveillance non bloquante).
- `ARCHITECTURE.md §1` — à lire avant de toucher à la structure des
  modules `app/`.
- `ARCHITECTURE.md §6` — à lire avant de toucher au socle web
  (`static/js/socle/`).
- `BRIDGE_AGENT_DOC.md §19` — à lire avant de toucher à la calibration du
  `TIMEOUT`.
- `BRIDGE_AGENT_DOC.md §12.1` — à lire avant de toucher aux consignes à
  trois couches (`consignes/`).
- `BRIDGE_AGENT_DOC.md §18` — à lire avant de toucher aux pièces jointes
  d'issue.
- `BRIDGE_AGENT_DOC.md §4.1` — à lire avant de toucher aux notifications.
- `BRIDGE_AGENT_DOC.md §16` — à lire avant de toucher à l'agent Windows /
  l'onglet CCW.
- `BRIDGE_AGENT_DOC.md §3.16` — à lire avant de toucher au champ `ATTENTE`
  d'`issues_inbox/`.
- `docs/contexte/interface_rafraichissement.md` — veille/réveil/copie du rapport.
- `docs/contexte/interruption_issue.md` — à lire avant de toucher à
  l'interruption d'une issue.
- `docs/contexte/lancement_agent.md` — à lire avant de toucher à
  l'environnement/l'accès GitHub de l'agent lancé.
- `BRIDGE_AGENT_DOC.md §19.2` — à lire avant de toucher à la sortie
  conservée de l'agent (`logs/sorties_agent/`, hors worktree).
