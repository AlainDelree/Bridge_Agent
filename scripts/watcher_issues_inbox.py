#!/usr/bin/env python3
"""
watcher_issues_inbox.py — Watcher centralisé du dossier issues_inbox/ (issue #483).

Scrute en continu ~/Bridge_Agent/issues_inbox/ : TOUT fichier déposé (par
Claude Chat ou manuellement, quelle que soit son extension — issue #484,
le dossier fonctionne comme un pool d'impression, rien n'y traîne
silencieusement) est examiné. Un fichier .txt est parsé, validé, puis
transformé en issue GitHub via `gh issue create` — même format d'en-tête et
de labels que app/issues.py (construire_body/construire_labels), pour rester
cohérent avec le flux du formulaire web. Le fichier traité est supprimé
après création réussie ; un fichier invalide (PROJET inconnu, titre vide,
extension différente de .txt, etc.) est déplacé vers issues_inbox/rejected/
avec le détail de l'erreur en suffixe de nom. Anti-doublon (issue #491) :
avant création, réutilise app/issues.py::_issue_ouverte_meme_titre() (garde
du formulaire web, issue #189) pour rejeter un titre déjà porté par une
issue ouverte du même dépôt.

Champ RELANCE (issue #516) : `| RELANCE | #N |` dans l'en-tête détourne tout
le bloc vers la correction/relance de l'issue #N déjà ouverte (needs-human
typiquement) plutôt qu'une création — aucune issue créée, anti-doublon
court-circuité (il n'a de sens que pour une création). Voir _traiter_relance.
Depuis l'issue #572, une RELANCE redémarre aussi automatiquement le watcher
CCL du projet ciblé s'il s'est entre-temps auto-éteint par inactivité (#200)
— ce script-ci tourne en permanence, indépendamment des watchers de projet
(voir plus bas).

Champ REDACTEUR (issue #599) : `| REDACTEUR | <projet> |` optionnel dans
l'en-tête, comparé au champ PROJET avant tout traitement — filet de sécurité
contre une issue rédigée par Claude Chat dans le contexte d'un projet puis
déposée sous un PROJET différent (distraction, relecture insuffisante). Voir
valider_redacteur() pour les deux cas acceptés (REDACTEUR == PROJET, ou
canal CCW for-windows avec REDACTEUR == bridge_agent) ; absent, aucune
validation (rétrocompatibilité avec les issues existantes). Depuis l'issue
#647, une absence (jamais une incohérence, qui reste rejetée) pose en plus le
label `sans-redacteur` sur l'issue créée — signal purement visuel côté onglet
Résultats (badge, ne bloque jamais rien), voir construire_labels().

Champ ATTENTE (issue #713) : `| ATTENTE | <condition> |` optionnel dans
l'en-tête met tout le bloc de côté AVANT toute validation/création — déplacé
(mono-issue) ou écrit à part (bloc d'un lot) dans issues_inbox/en_attente/,
jamais créé sur GitHub. Alain juge lui-même si la condition est remplie
(AUCUNE vérification automatique) puis relance via `POST /issues-attente/
lancer` (app/issues_inbox.py), qui retire le champ et renvoie le fichier dans
issues_inbox/ pour un traitement normal. Voir lire_condition_attente()/
retirer_champ_attente() et §3.16 de BRIDGE_AGENT_DOC.md.

Remplacement d'un élément en attente (issue #820) : AVANT toute autre
validation, un bloc (mono-issue ou bloc d'un lot) dont le #Titre: ET le
PROJET correspondent EXACTEMENT à un élément déjà présent dans
issues_inbox/en_attente/ REMPLACE le contenu de cet élément au lieu de
suivre son propre circuit. Si le nouveau bloc porte lui-même un champ
ATTENTE non vide, sa condition devient celle de l'élément (toujours en
attente) ; sinon il suit le circuit normal de création et l'ancien élément
n'est supprimé qu'après un succès RÉEL (jamais avant un rejet). Voir
_identifier_bloc()/_item_en_attente_correspondant()/
_remplacer_item_en_attente()/_supprimer_item_en_attente_remplace().
Depuis l'issue #822, la date affichée dans l'onglet « En attente » suit ce
DERNIER dépôt (mtime laissé tel que l'écriture l'a posé, plus de
restauration de la date d'origine) — seule la PLACE de l'élément reste
garantie inchangée, désormais via l'ordre manuel persisté de l'issue #819
(figé juste avant l'écriture, cf. _figer_place_avant_remplacement), plus
robuste qu'un mtime restauré à la main et valable même pour un élément
jamais encore affiché/déplacé dans l'onglet.

Après création réussie de l'issue, le watcher CCL du projet concerné
(`watcher.py --config configs/<projet>.conf`) est démarré automatiquement
s'il n'est pas déjà actif (issue #486, mode « dépose et oublie ») — via
`redemarrer_si_eteint()` de app/watchers.py (issue #600), réutilisée telle quelle.

Instance unique + réclamation atomique (issue #881) : un essai réel sous
Windows a produit deux issues GitHub identiques pour un seul fichier déposé
— deux process `watcher_issues_inbox.py` tournaient en même temps (l'un
lancé par la tâche planifiée de session, l'autre par `new_issue.py` lui-même
à son propre démarrage), parce que `logs/watcher-issues_inbox.pid` — le
SEUL fichier consulté par `app.issues_inbox.watcher_inbox_actif()` — n'était
écrit QUE par `app.issues_inbox.demarrer_watcher_inbox()` (le lanceur),
jamais par ce script lui-même : un lancement direct (tâche planifiée) ne le
renseignait donc jamais, rendant l'instance déjà active invisible. Deux
correctifs indépendants, l'un n'excluant pas l'autre :
1. `acquerir_verrou_instance_unique()` : verrou système (flock POSIX /
   verrouillage de plage Windows via `msvcrt`) posé sur
   `logs/watcher-issues_inbox.instance.lock`, tenu sur le DESCRIPTEUR OUVERT
   pendant toute la durée de vie du process — libéré par l'OS dès que le
   process se termine, proprement ou par un arrêt brutal, quel que soit le
   futur PID réutilisé (contrairement à un simple fichier PID, jamais
   fiable face à la réutilisation des numéros de processus). Posé dans
   `main()` avant toute autre chose : un second lancement, détectant le
   verrou déjà tenu, journalise un message clair et quitte proprement
   (`sys.exit(0)`, jamais relancé par un superviseur qui ne redémarre pas
   sur un arrêt propre). `CHEMIN_PID` est désormais aussi publié par CE
   script lui-même dès l'acquisition du verrou (plus seulement par le
   lanceur) — même principe que `watcher.py` pour les watchers de projet,
   pour que `watcher_inbox_actif()` reconnaisse enfin toute instance, quel
   que soit son mode de lancement.
2. Réclamation atomique (`_reclamer_fichier`) : AVANT tout traitement,
   chaque fichier est déplacé de `issues_inbox/` vers `issues_inbox/
   en_cours/` sous son nom inchangé — seule l'instance dont ce déplacement
   réussit (le nom n'existe pas déjà dans `en_cours/`) poursuit le
   traitement ; belt-and-suspenders même si, par accident, deux instances
   coexistaient malgré le verrou ci-dessus. Un fichier resté dans
   `en_cours/` après un arrêt brutal (sidecar `.proprietaires/<nom>.pid`
   dont le PID n'est plus vivant) est remis dans `issues_inbox/` au cycle
   suivant par `recuperer_fichiers_en_cours_orphelins()` — jamais perdu, et
   jamais retraité deux fois tant que son propriétaire est vivant.
L'anti-doublon GitHub (`_issue_ouverte_meme_titre`) est complété par un
registre en mémoire des créations EN COURS dans cette même instance
(`_marquer_creation_en_cours`/`_demarquer_creation_en_cours`) — protège deux
fichiers distincts partageant le même titre, traités par la même instance
avant qu'une requête `gh issue list` n'ait pu voir la première création.

Prise de relais par le watcher de la tâche planifiée (issue #883) : sous
Windows avec démarrage de session (#864), l'instance lancée par l'interface
(`new_issue.py`, sans délai à son propre démarrage) gagne presque toujours le
verrou ci-dessus avant la tâche planifiée `…-IssuesInbox` (démarrée ~20s plus
tard, -DelaiDemarrageWatchersSec) — celle-ci s'arrête alors proprement
(sys.exit(0)) comme prévu par #881. Mais `surveiller_processus_session.ps1`
ne redémarre PAS sur un arrêt propre (code 0 dans -CodesSansRedemarrage,
exactement comme #881 le voulait pour éviter un second lancement immédiat) :
si l'interface s'arrête ensuite (bouton « Quitter », tâche de session
coupée, plantage), elle arrête AUSSI le watcher qu'elle avait lancé
(`arreter_watcher_inbox()`, new_issue.py) — plus aucune instance ne tourne,
et la tâche planifiée, déjà `Ready` depuis son propre arrêt propre, ne la
relance pas : un fichier déposé dans issues_inbox/ reste alors en attente
jusqu'au retour de l'interface (essai réel confirmé, sans perte ni doublon).

L'option `--attendre-si-occupe` change ce comportement UNIQUEMENT pour qui la
passe explicitement (comportement par défaut strictement inchangé — arrêt
immédiat sur verrou tenu, #881) : au lieu de quitter, le process se met EN
VEILLE (aucun fichier examiné/traité tant que le verrou n'est pas acquis,
voir attendre_prise_de_relais ci-dessous) et retente l'acquisition toutes les
INTERVALLE_ATTENTE_VERROU_S secondes, sans écrire de ligne de log à chaque
tentative — seulement à l'entrée en veille, puis à la PRISE DE RELAIS
(verrou enfin acquis). Dès que l'interface (ou son watcher) s'arrête, son
verrou système est libéré par l'OS (même mécanisme que #881, indépendant
d'un arrêt propre ou brutal) : la tâche planifiée, en veille, le remarque au
plus tard INTERVALLE_ATTENTE_VERROU_S secondes après et devient l'instance
active — plus aucune fenêtre où seule l'interface ferait tourner ce watcher.
Passée UNIQUEMENT par `installer_demarrage_session.ps1` à la tâche planifiée
(voir ce script) ; le lancement par l'interface elle-même
(`app.issues_inbox.demarrer_watcher_inbox`, boutons ▶/↺ du panneau
Infrastructure) garde l'arrêt immédiat — y mettre une instance en veille
n'aurait aucun sens (un redémarrage manuel attend déjà la fin de l'ancien
process, voir demarrer_watcher_inbox) et resterait un second concurrent
inutile si une tâche planifiée tournait déjà. Sous Linux (systemd), AUCUN
service ne lance ce script (seul watcher.py, par projet, est géré par
systemd/watcher@.service) — ce script n'y est démarré que par
`new_issue.py`/le panneau Infrastructure, jamais en double : comportement
JAMAIS concerné par cette option, ni avant ni après #883.

Usage :
    python3 scripts/watcher_issues_inbox.py
    python3 scripts/watcher_issues_inbox.py --config configs/watcher_issues_inbox.conf
    python3 scripts/watcher_issues_inbox.py --once   # un seul cycle (tests)
    python3 scripts/watcher_issues_inbox.py --attendre-si-occupe  # tâche planifiée (#883)

Config (configs/watcher_issues_inbox.conf, optionnelle — voir charger_config_inbox
ci-dessous) : NOM, REP_TRAVAIL, POLLING_INTERVAL, MAX_LOG_LINES, INBOX_DIR,
REJECTED_DIR, GH_TOKEN. Toutes les clés sont optionnelles ; en son absence, le
watcher tourne avec des défauts sensés (dossiers sous ~/Bridge_Agent). Ce
fichier .conf n'est PAS créé automatiquement par CCL — garde-fou §11 de
BRIDGE_AGENT_DOC.md (CCL ne modifie/crée jamais configs/*.conf) : c'est à
Alain de le créer à la main s'il veut surcharger les défauts.
"""

import argparse
import json
import logging
import os
import re
import subprocess
import sys
import tempfile
import time
import unicodedata
import urllib.request
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

# Verrouillage système cross-plateforme (issue #881, voir
# acquerir_verrou_instance_unique ci-dessous) : fcntl n'existe que sous
# POSIX, msvcrt que sous Windows — un seul des deux est jamais disponible,
# jamais les deux, jamais aucun hors plateforme exotique (repli journalisé
# dans ce dernier cas).
try:
    import fcntl
except ImportError:
    fcntl = None
try:
    import msvcrt
except ImportError:
    msvcrt = None

DOSSIER_SCRIPT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(DOSSIER_SCRIPT))

from watcher import (charger_config, lire_conf, est_titre_chef,  # noqa: E402
                     LABEL_NOTIF_PC, LABEL_NOTIF_GSM, LABEL_NOTIF_TOUS,
                     LABEL_SANS_REDACTEUR,  # (issue #647)
                     LABEL_SANS_COMPLEXITE, complexite_reconnue,  # (issue #844)
                     LABEL_INTERACTIF,  # (étude #888, étape 1 — issue #900)
                     PLANCHER_TIMEOUT_ECRITURE,  # (issue #752)
                     valider_sous_dossier, valider_repo_cible,  # noqa: E402 (issue #567)
                     forcer_utf8,  # (issue #698, étendue #875)
                     _pid_vivant)  # (issue #881 — reprise après arrêt brutal)
from app.watchers import redemarrer_si_eteint  # noqa: E402 (issue #486, #600)
from app.ccw import demarrer_service_ccw_arriere_plan  # noqa: E402 (issue #711, étape D — déjà
# importé transitivement via app.interruption ci-dessous ; direct ici pour la lisibilité.
# Les objets Flask de ce module (jsonify/request) ne sont utilisés que dans ses fonctions de
# route, jamais par demarrer_service_ccw_arriere_plan/_demarrer_service_ccw_sync — aucune requête
# Flask n'est donc requise dans ce process séparé (voir issue #711, point 4).
from app.issues import (_issue_ouverte_meme_titre, formater_entete,  # noqa: E402 (issues #491, #601, #624)
                        numero_depuis_url, donnees_temps_creation,  # (issue #634)
                        extraire_modele_entete, modele_defaut_projet,  # (issue #638, #640)
                        creer_issue_gh)  # (issue #648)
from app.projets import MODELES_VALIDES  # noqa: E402 (issue #656 — source unique, ex-dupliquée ici)
from app.interruption import relancer_issue  # noqa: E402 (issue #516)
import utils  # noqa: E402 (issue #635 — notifications_reseau_neutralisees)

# Ce script tourne dans un process SÉPARÉ de new_issue.py : il ne peut pas
# muter directement app.notifications_poller._ISSUES_SURVEILLEES (issue #624)
# ni pousser lui-même sur le canal SSE /stream (issue #631, app.fin_issue) —
# POST best-effort vers les routes dédiées, même famille que
# scripts/traitement_fin.py (timeout court, échec silencieux si new_issue.py
# n'est pas lancé — rattrapé au prochain démarrage par _balayage_initial()
# pour la liste surveillée ; aucun rattrapage pour le SSE, purement UI).
URL_SURVEILLER_ISSUE       = "http://localhost:5100/notifier-issue-a-surveiller"
URL_NOTIFIER_FICHIER_RECU   = "http://localhost:5100/notifier-fichier-recu"
URL_NOTIFIER_CREATION_ISSUE = "http://localhost:5100/notifier-creation-issue"
URL_NOTIFIER_FICHIER_REFUSE = "http://localhost:5100/notifier-fichier-refuse"
URL_NOTIFIER_CASE_DECOCHEE  = "http://localhost:5100/notifier-case-decochee"

# Secret partagé des routes /notifier-* (issue #962, suite au premier audit
# de Bridge_Agent, règles SEC-015/SEC-029) — propre à CETTE machine, jamais
# partagé avec le PC Windows (même fichier que celui créé par
# app/secret_notifications.py côté serveur, voir ce module pour le détail).
# Relu à CHAQUE appel (jamais à l'import) : l'ordre de démarrage entre
# new_issue.py et ce script ne doit pas compter.
FICHIER_SECRET_NOTIFICATIONS = DOSSIER_SCRIPT / "configs" / "secret_notifications.bin"
HEADER_SECRET_NOTIFICATIONS  = "X-Secret-Notifications"


def _lire_secret_notifications() -> bytes | None:
    """Relit le secret À CHAQUE appel, jamais mis en cache (issue #962) —
    None si le fichier est absent, illisible, ou vide."""
    try:
        contenu = FICHIER_SECRET_NOTIFICATIONS.read_bytes()
    except OSError:
        return None
    return contenu if contenu else None


def _poster_best_effort(url: str, payload: dict) -> None:
    """POST JSON best-effort vers new_issue.py — timeout court, échec
    silencieux si le serveur n'est pas lancé. Factorise le mécanisme partagé
    par _notifier_issue_a_surveiller (issue #624) et les trois émetteurs SSE
    issues_inbox ci-dessous (issue #631). Neutralisé pendant les tests
    (issue #635, utils.notifications_reseau_neutralisees).

    Secret partagé (issue #962) : si le fichier est absent ou illisible,
    l'appel est SAUTÉ (pas de requête envoyée) et journalisé en une ligne
    dans le journal habituel de ce script (`log`, voir configurer_logs())
    — jamais d'exception, l'appel reste « au mieux » comme avant cette
    issue."""
    if utils.notifications_reseau_neutralisees():
        return
    secret = _lire_secret_notifications()
    if secret is None:
        log.warning(f"notification sautée ({url}) : secret_notifications.bin introuvable ou illisible")
        return
    try:
        corps = json.dumps(payload).encode("utf-8")
        requete = urllib.request.Request(
            url, data=corps,
            headers={"Content-Type": "application/json",
                     HEADER_SECRET_NOTIFICATIONS: secret.hex()},
            method="POST",
        )
        urllib.request.urlopen(requete, timeout=1).close()
    except Exception:
        pass


def _notifier_issue_a_surveiller(depot: str, numero: int, labels: str) -> None:
    """Ajoute IMMÉDIATEMENT une issue for-windows fraîchement créée ou
    relancée à la liste surveillée par app.notifications_poller (issue #624),
    sans attendre le prochain démarrage de new_issue.py. `labels` : chaîne
    séparée par des virgules (même format que construire_labels)."""
    _poster_best_effort(URL_SURVEILLER_ISSUE, {
        "depot": depot, "numero": int(numero),
        "labels": [lab.strip() for lab in labels.split(",") if lab.strip()],
    })


def _notifier_fichier_recu(nom_fichier: str) -> None:
    """SSE `fichier_recu` (issue #631) — dès que ce watcher prend en charge un
    fichier déposé dans issues_inbox/, avant tout parsing/validation. Voir
    app.fin_issue.notifier_fichier_recu."""
    _poster_best_effort(URL_NOTIFIER_FICHIER_RECU, {"fichier": nom_fichier})


def _notifier_creation_issue(projet: str, numero: int, titre: str,
                              fichier: str | None = None,
                              labels: list | None = None,
                              timing: dict | None = None) -> None:
    """SSE `creation_issue` (issue #631) — après chaque création RÉUSSIE
    d'une issue (jamais pour un bloc RELANCE, qui n'en crée aucune).
    `labels`/`timing` (issue #634) : enrichissement calculé par
    `_traiter_bloc()` juste après la création (donnees_temps_creation), pour
    que la ligne apparaisse côté navigateur avec ses vrais labels et son
    estimation/« en file » sans appel GitHub supplémentaire. Voir
    app.fin_issue.notifier_creation_issue/emettre_creation_issue."""
    _poster_best_effort(URL_NOTIFIER_CREATION_ISSUE, {
        "projet": projet, "numero": int(numero), "titre": titre, "fichier": fichier,
        "labels": labels or [], "timing": timing or {},
    })


def _notifier_fichier_refuse(nom_fichier: str, titre: str | None, motif: str) -> None:
    """SSE `fichier_refuse` (issue #631) — pour chaque bloc refusé (fichier
    mono-issue entier, ou un bloc d'un lot multi-issues, §3.13). Voir
    app.fin_issue.notifier_fichier_refuse."""
    _poster_best_effort(URL_NOTIFIER_FICHIER_REFUSE, {
        "fichier": nom_fichier, "titre": titre or None, "motif": motif,
    })


def _notifier_case_decochee(projet: str, numero: int) -> None:
    """Décoche + SSE `case_decochee` (issue #720) — appelé après chaque
    RELANCE RÉUSSIE (champ RELANCE, §3.14, voir _traiter_relance) : cette
    issue va produire un nouveau résultat, elle ne doit plus apparaître
    comme déjà lue/traitée. Même mécanisme best-effort que les trois
    émetteurs ci-dessus : ce watcher ne peut pas écrire lui-même dans
    logs/etat_cases_cochees.json (fichier appartenant au process
    new_issue.py, risque de conflit d'écriture concurrente) — POST vers
    app.cases_cochees.notifier_case_decochee, qui réutilise l'opération de
    décochage existante (ecc.decocher_issue, idempotente) puis diffuse
    l'événement aux onglets Résultats déjà ouverts. Si new_issue.py n'est
    pas lancé, la RELANCE elle-même reste réussie — seule cette décoche est
    perdue, sans erreur (voir _poster_best_effort)."""
    _poster_best_effort(URL_NOTIFIER_CASE_DECOCHEE, {"projet": projet, "numero": int(numero)})

log = logging.getLogger("watcher_issues_inbox")

# ─── Config ─────────────────────────────────────────────────────────────────

DEFAUT_CHEMIN_CONFIG = DOSSIER_SCRIPT / "configs" / "watcher_issues_inbox.conf"

# Fichiers PID/échéance — mêmes chemins que app/issues_inbox.py::CHEMIN_PID /
# CHEMIN_ECHEANCE (issue #485). Jusqu'à l'issue #881, ce script ne créait
# JAMAIS CHEMIN_PID lui-même (seul le lanceur, app.issues_inbox.
# demarrer_watcher_inbox(), l'écrivait au lancement — même logique que
# app/watchers.py::demarrer_watcher) : un lancement DIRECT (tâche planifiée
# Windows de session, terminal) ne le renseignait donc jamais, rendant
# watcher_inbox_actif() aveugle à cette instance pourtant bien vivante —
# cause racine de la double création observée (voir docstring de module).
# Désormais publié par CE script lui-même dans main(), juste après
# l'acquisition du verrou d'instance unique ci-dessous (donc seulement par
# le process qui a réellement gagné le droit de tourner) — même principe que
# watcher.py pour les watchers de projet, qui se publient déjà eux-mêmes
# depuis toujours. Toujours supprimé à l'auto-extinction, pour que
# l'interface ne montre pas un PID orphelin.
CHEMIN_PID      = DOSSIER_SCRIPT / "logs" / "watcher-issues_inbox.pid"
CHEMIN_ECHEANCE = DOSSIER_SCRIPT / "logs" / "watcher-issues_inbox.echeance"

# ─── Instance unique, robuste à la réutilisation des PID (issue #881) ──────
# Fichier PID seul (ci-dessus) : vulnérable PAR CONSTRUCTION à la
# réutilisation d'un numéro de processus (un PID mort peut être repris par un
# processus SANS RAPPORT avant qu'on ne le relise) et, comme on vient de le
# voir, aveugle à toute instance qui ne l'écrit pas elle-même. Le verrou
# ci-dessous répare les deux : un verrou SYSTÈME (flock POSIX non bloquant /
# verrouillage de plage Windows via `msvcrt`, selon la plateforme détectée en
# tête de fichier) posé sur le descripteur de CHEMIN_VERROU_INSTANCE et tenu
# OUVERT pendant toute la durée de vie du process — l'OS le libère lui-même,
# automatiquement, dès que ce descripteur se ferme (fin propre OU brutale du
# process, y compris `kill -9`/coupure), quel que soit le PID qu'un AUTRE
# processus réutilisera plus tard. Fichier distinct de CHEMIN_PID (lisible
# par un humain, contenu non contractuel) : ce dernier reste la seule source
# consultée par watcher_inbox_actif()/l'onglet web, le verrou ne servant qu'à
# CE script pour refuser un second démarrage.
CHEMIN_VERROU_INSTANCE = DOSSIER_SCRIPT / "logs" / "watcher-issues_inbox.instance.lock"


def acquerir_verrou_instance_unique():
    """Tente de poser le verrou d'instance unique. Retourne l'objet fichier
    OUVERT (à conserver référencé — ne JAMAIS le fermer avant la fin du
    process, sous peine de libérer le verrou prématurément) si acquis, ou
    None si une AUTRE instance vivante le détient déjà.

    `fcntl.flock(..., LOCK_EX | LOCK_NB)` (POSIX) et `msvcrt.locking(...,
    LK_NBLCK, 1)` (Windows) sont tous deux des verrous NON BLOQUANTS : un
    appel échoue immédiatement (au lieu d'attendre) si un autre process tient
    déjà le verrou — comportement voulu (refuser le second lancement, pas
    attendre que le premier libère). Aucun des deux mécanismes n'est
    disponible → dégradé (verrou désactivé, instance unique NON garantie,
    journalisé) plutôt que de refuser de démarrer sur toute plateforme
    inconnue."""
    CHEMIN_VERROU_INSTANCE.parent.mkdir(parents=True, exist_ok=True)
    f = open(CHEMIN_VERROU_INSTANCE, "a+b")
    try:
        if f.seek(0, 2) == 0:
            # Fichier tout juste créé (ou vidé) : au moins un octet, requis
            # par msvcrt.locking pour verrouiller la plage [0, 1).
            f.write(b"0")
            f.flush()
        f.seek(0)
        if fcntl is not None:
            fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        elif msvcrt is not None:
            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            log.warning("Aucun mécanisme de verrouillage de fichier disponible sur cette "
                        "plateforme (ni fcntl ni msvcrt) — instance unique NON garantie "
                        "(issue #881).")
            return f
    except OSError:
        f.close()
        return None
    try:
        f.seek(0)
        f.truncate()
        f.write(f"pid={os.getpid()}\n".encode("utf-8"))
        f.flush()
    except OSError:
        pass   # best-effort : le verrou lui-même est déjà acquis, son contenu n'est qu'informatif
    return f


# ─── Prise de relais par une instance en veille (issue #883) — voir la
# docstring de module pour le scénario complet. Intervalle de retente
# volontairement court (quelques secondes) : chaque tentative n'est qu'un
# acquerir_verrou_instance_unique() non bloquant (un open() + un flock/
# locking NON BLOQUANT, cf. ci-dessus) — coût négligeable même répété
# indéfiniment, bien moins cher qu'un cycle de traitement normal
# (ConfigInbox.polling_interval, 5 s par défaut lui aussi).
INTERVALLE_ATTENTE_VERROU_S = 5


def attendre_prise_de_relais(intervalle: int = INTERVALLE_ATTENTE_VERROU_S):
    """Boucle JUSQU'À acquérir le verrou d'instance unique — appelée
    uniquement quand --attendre-si-occupe est passé ET que le premier essai
    (dans main()) a échoué. AUCUN fichier n'est examiné ni traité pendant
    cette attente (boucle() n'est appelée qu'après le retour de cette
    fonction, voir main()) : seule l'instance qui a RÉELLEMENT le verrou
    ouvre jamais issues_inbox/, exactement comme avant #883.

    Une seule ligne de log à l'ENTRÉE en veille, une seule à la PRISE DE
    RELAIS (verrou enfin acquis) — jamais à chaque tentative intermédiaire,
    pour ne pas noyer le journal alors que l'attente peut durer tant que
    l'autre instance tourne (potentiellement des heures)."""
    log.info(f"En veille : une autre instance tient déjà le verrou — nouvelle tentative "
              f"toutes les {intervalle}s jusqu'à ce qu'il se libère, aucun fichier ne sera "
              f"traité par CETTE instance avant (issue #883).")
    while True:
        time.sleep(intervalle)
        verrou = acquerir_verrou_instance_unique()
        if verrou is not None:
            log.info("Prise de relais : le verrou vient de se libérer — cette instance "
                      "devient l'instance active (issue #883).")
            return verrou


@dataclass
class ConfigInbox:
    nom: str              = "watcher_issues_inbox"
    rep_travail: Path     = DOSSIER_SCRIPT
    polling_interval: int = 5
    max_log_lines: int    = 50
    inbox_dir: Path       = DOSSIER_SCRIPT / "issues_inbox"
    rejected_dir: Path    = DOSSIER_SCRIPT / "issues_inbox" / "rejected"
    gh_token: str         = ""

    @property
    def fichier_log(self) -> Path:
        return DOSSIER_SCRIPT / "logs" / "issues_inbox.log"

    @property
    def en_attente_dir(self) -> Path:
        """Sous-dossier `en_attente/` du dossier d'entrée (issue #713) —
        toujours dérivé d'`inbox_dir`, pas une clé `.conf` séparée comme
        `REJECTED_DIR` : contrairement à ce dernier, rien ne justifie de
        pouvoir le déplacer ailleurs."""
        return self.inbox_dir / "en_attente"

    @property
    def en_cours_dir(self) -> Path:
        """Sous-dossier `en_cours/` du dossier d'entrée (issue #881) —
        réclamation atomique avant traitement, voir _reclamer_fichier/
        recuperer_fichiers_en_cours_orphelins. Même principe que
        `en_attente_dir` ci-dessus : toujours dérivé d'`inbox_dir`, jamais une
        clé `.conf` séparée."""
        return self.inbox_dir / "en_cours"


def charger_config_inbox(chemin: Path) -> ConfigInbox:
    """Charge configs/watcher_issues_inbox.conf s'il existe ; sinon retourne les
    défauts. Toutes les clés sont optionnelles (contrairement à charger_config()
    des projets) : ce watcher est utilisable dès l'installation, sans .conf."""
    if not chemin.exists():
        return ConfigInbox()

    brut = lire_conf(chemin)
    rep_travail = Path(brut.get("REP_TRAVAIL") or str(DOSSIER_SCRIPT)).expanduser()
    inbox_dir = Path(brut.get("INBOX_DIR") or str(rep_travail / "issues_inbox")).expanduser()
    rejected_dir = Path(brut.get("REJECTED_DIR") or str(inbox_dir / "rejected")).expanduser()

    def entier(cle: str, defaut: int) -> int:
        val = (brut.get(cle) or "").strip()
        return int(val) if val.isdigit() else defaut

    return ConfigInbox(
        nom              = brut.get("NOM") or "watcher_issues_inbox",
        rep_travail      = rep_travail,
        polling_interval = entier("POLLING_INTERVAL", 5),
        max_log_lines    = entier("MAX_LOG_LINES", 50),
        inbox_dir        = inbox_dir,
        rejected_dir     = rejected_dir,
        gh_token         = brut.get("GH_TOKEN") or "",
    )


# ─── Parsing d'en-tête (miroir Python de lireChampEntete/retirerLigneEntete de
# static/js/app.js — même regex, pour ne jamais diverger du format produit par
# Claude Chat / reconnu par le formulaire web) ──────────────────────────────

# Nombre de lignes depuis le tout début du fichier où chercher les champs
# d'en-tête (issue #512). Le bloc en-tête + #Titre: tient toujours largement
# dans cette marge (§3.3 du DOC : au plus une dizaine de champs + les lignes
# de décoration Markdown) ; au-delà, une mention d'un champ dans le corps
# explicatif (ex. exemple illustratif) n'est plus interprétée comme le
# véritable en-tête — seule la PREMIÈRE occurrence, proche du début, compte.
ZONE_ENTETE_LIGNES = 25


def _zone_entete(corps: str) -> str:
    """Préfixe de `corps` limité aux ZONE_ENTETE_LIGNES premières lignes — les
    indices retournés par une recherche dans ce préfixe restent valides tels
    quels dans `corps` (c'est un préfixe exact, pas une copie transformée)."""
    return "".join((corps or "").splitlines(keepends=True)[:ZONE_ENTETE_LIGNES])


def _regex_champ(champ: str) -> re.Pattern:
    # [ \t]* (espaces/tabulations) plutôt que \s* : \s* inclut le saut de ligne,
    # ce qui permet à `^` (ancre de DÉBUT DE LIGNE en mode MULTILINE) de matcher
    # au début d'une ligne VIDE précédant la ligne du champ, puis à \s* d'avaler
    # ce saut de ligne pour atteindre le « | » de la ligne suivante — le match
    # démarre alors une ligne trop tôt (issue #512 : ce cas survient typiquement
    # quand #Titre: précède l'en-tête tabulaire, une ligne vide séparant les
    # deux). retirer_ligne_entete calcule ensuite la fin de ligne avec
    # corps.find("\n", debut) : comme `debut` pointe sur la ligne vide (un seul
    # caractère "\n"), fin == debut et seul CE caractère est retiré — la ligne
    # du champ, elle, reste intacte dans le corps restant.
    return re.compile(rf"^[ \t]*\|[ \t]*{champ}[ \t]*\|([^|]*)\|", re.IGNORECASE | re.MULTILINE)


def lire_champ_entete(corps: str, champ: str) -> str | None:
    m = _regex_champ(champ).search(_zone_entete(corps))
    if not m:
        return None
    valeur = m.group(1).strip()
    return valeur or None


def retirer_ligne_entete(corps: str, champ: str) -> str:
    m = _regex_champ(champ).search(_zone_entete(corps))
    if not m:
        return corps
    debut = m.start()
    fin = corps.find("\n", debut)
    fin = len(corps) if fin == -1 else fin
    if fin < len(corps) and corps[fin] == "\n":
        return corps[:debut] + corps[fin + 1:]
    if debut > 0 and corps[debut - 1] == "\n":
        return corps[:debut - 1] + corps[fin:]
    return corps[:debut] + corps[fin:]


TITRE_RE = re.compile(r"^#Titre:\s*(.*)$", re.IGNORECASE | re.MULTILINE)

# RELANCE (issue #516) : champ optionnel en cohérence avec SUITE_DE (§6 du
# DOC) — présent, il détourne tout le bloc du chemin de création habituel
# vers le chemin de relance d'une issue EXISTANTE (voir _traiter_relance).
# SOUS_DOSSIER/REPO_CIBLE (issue #567) : extraits ici comme TIMEOUT/MODELE
# pour rester disponibles au chemin RELANCE (_fusionner_entete). SOUS_DOSSIER
# reste inutilisé côté création (construire_body ne le réinsère pas, ce champ
# n'étant pas un format supporté par issues_inbox pour créer une issue, §3.3
# du DOC) — non traité par l'issue #829 ci-dessous. REPO_CIBLE, lui, est
# désormais VALIDÉ puis réinséré à la création (issue #829, voir valider() et
# construire_body plus bas) : un projet à PERIMETRE_DYNAMIQUE=true sans ce
# champ est rejeté plutôt que de produire une issue inexécutable à coup sûr.
# REDACTEUR (issue #599) : champ optionnel — nom du projet depuis le contexte
# duquel Claude Chat a rédigé l'issue. Comparé à PROJET par valider_redacteur()
# (filet de sécurité anti-incohérence, §3.4 du DOC) ; comme SOUS_DOSSIER/
# REPO_CIBLE ci-dessus, jamais réinséré dans construire_body (pas un format
# supporté pour la création d'issue). Absent → rétrocompatible, aucune
# validation (issues existantes sans ce champ).
# ATTENTE (issue #713) : champ optionnel — texte libre de la condition qui
# retarde l'issue (ex. « après la fusion de l'étape C »). Présent dans cette
# liste uniquement pour que sa ligne soit nettoyée de `corps` comme les
# autres (y compris une valeur VIDE, cf. valeurs["ATTENTE"] ci-dessous, pour
# ne jamais laisser une ligne d'en-tête orpheline dans le corps créé) : la
# décision de mise en attente elle-même se prend bien plus tôt, sur le bloc
# BRUT, via lire_condition_attente() — avant même d'appeler extraire_champs()
# — puisqu'un bloc mis en attente n'est jamais validé ni créé (voir
# traiter_fichier). Un bloc qui atteint réellement extraire_champs() a donc
# toujours un champ ATTENTE vide ou absent.
# DOMAINES (issue #892) : champ optionnel, texte libre tolérant (validation
# faite côté watcher.py::domaines_demandes, jamais ici — aucun rejet possible
# pour ce champ). Comme REPO_CIBLE ci-dessus (et à la différence de
# SOUS_DOSSIER/REDACTEUR), réinséré À LA CRÉATION (construire_body plus bas)
# — une issue créée par fichier déposé sans cette ligne ferait perdre le
# champ, puisque extraire_champs() retire sa ligne de `corps` comme pour
# tous les CHAMPS_ENTETE. Reste aussi disponible au chemin RELANCE
# (_fusionner_entete, même traitement que TIMEOUT/MODELE/SOUS_DOSSIER/
# REPO_CIBLE : une correction d'un champ déjà présent dans le corps GitHub
# existant, jamais une insertion).
# INTERACTIF (étude #888, étape 1 — issue #900) : champ optionnel — valeur
# "oui" pose le label mode_interactif à la création (même principe que MODE
# ci-dessous, construire_labels()). Toute autre valeur, ou champ absent :
# issue automatique, sans rejet — jamais réinséré dans construire_body (pas
# un format supporté pour la création d'issue, comme MODE).
CHAMPS_ENTETE = ("PROJET", "REDACTEUR", "TIMEOUT", "MODELE", "MODE", "INTERACTIF",
                  "LABELS", "RELANCE", "SOUS_DOSSIER", "REPO_CIBLE", "ATTENTE", "DOMAINES")


def extraire_champs(contenu: str) -> dict:
    """Extrait les champs d'en-tête optionnels, le #Titre: et le corps restant
    (en-tête + ligne #Titre retirés, comme le fait le formulaire web à la
    frappe — cf. detecterProjetDansCorps/detecterTimeoutDansCorps/
    detecterModeDansCorps de static/js/app.js)."""
    valeurs = {champ: lire_champ_entete(contenu, champ) for champ in CHAMPS_ENTETE}

    reste = contenu
    for champ in CHAMPS_ENTETE:
        reste = retirer_ligne_entete(reste, champ)

    m = TITRE_RE.search(reste)
    titre = m.group(1).strip() if m else ""
    if m:
        debut = m.start()
        fin = reste.find("\n", debut)
        fin = len(reste) if fin == -1 else fin + 1
        reste = reste[:debut] + reste[fin:]

    return {
        "projet":       (valeurs["PROJET"] or "").strip(),
        "redacteur":    (valeurs["REDACTEUR"] or "").strip(),
        "timeout_brut": valeurs["TIMEOUT"],
        "modele":       (valeurs["MODELE"] or "").strip(),
        "mode_brut":    valeurs["MODE"],
        "interactif_brut": valeurs["INTERACTIF"],
        "labels_brut":  valeurs["LABELS"],
        "relance_brut": valeurs["RELANCE"],
        "sous_dossier_brut": valeurs["SOUS_DOSSIER"],
        "repo_cible_brut":   valeurs["REPO_CIBLE"],
        "attente_brut": valeurs["ATTENTE"],
        "domaines_brut": valeurs["DOMAINES"],
        "titre":        titre,
        "corps":        reste.strip("\n"),
    }


# ─── Champ ATTENTE — mise de côté avant création (issue #713) : deux
# fonctions pures sur un bloc BRUT (fichier mono-issue entier, ou un bloc d'un
# lot), réutilisant lire_champ_entete/retirer_ligne_entete telles quelles
# (même fenêtre ZONE_ENTETE_LIGNES, même tolérance de casse que les autres
# champs). Appelées AVANT extraire_champs() — voir traiter_fichier — puisque
# la décision de mise en attente court-circuite toute validation/création.
def lire_condition_attente(bloc: str) -> str | None:
    """Texte de la condition ATTENTE d'un bloc (espaces superflus retirés),
    ou None si le champ est absent ou vide — une valeur non vide signifie
    « mettre en attente »."""
    return lire_champ_entete(bloc, "ATTENTE")


def retirer_champ_attente(bloc: str) -> str:
    """Retire la ligne d'en-tête ATTENTE d'un bloc, reste intact — utilisé au
    lancement d'un élément en attente (POST /issues-attente/lancer) : le
    champ n'a plus de sens une fois l'issue renvoyée au circuit normal et ne
    doit pas brouiller CCL."""
    return retirer_ligne_entete(bloc, "ATTENTE")


# ─── Découpage multi-blocs — lot (miroir Python de decouperCorpsEnBlocs de
# static/js/app.js, issue #508) : un fichier peut contenir plusieurs blocs
# `#Titre:` à la suite, chacun traité comme une issue indépendante. Même
# principe que le formulaire web : chaque bloc va de son `#Titre:` jusqu'au
# `#Titre:` suivant (exclu) ou la fin du fichier ; le contenu éventuel AVANT
# le premier `#Titre:` n'appartient à aucun bloc et est ignoré — cohérent
# avec decouperCorpsEnBlocs (le mode lot n'existe que pour ≥ 2 occurrences).
# Un fichier ne portant qu'un seul `#Titre:` (ou aucun) reste traité comme
# aujourd'hui, sur le contenu ENTIER (pas sur ce découpage) : c'est le seul
# moyen de conserver la convention mono-issue existante (en-tête `| CHAMP |
# Valeur |` placé AVANT `#Titre:`, §3.3 du DOC) que ce découpage briserait
# s'il était appliqué à un fichier à un seul bloc.
def decouper_corps_en_blocs(contenu: str) -> list[str]:
    debuts = [m.start() for m in TITRE_RE.finditer(contenu or "")]
    if not debuts:
        return []
    texte = contenu
    blocs = []
    for i, debut in enumerate(debuts):
        fin = debuts[i + 1] if i + 1 < len(debuts) else len(texte)
        blocs.append(texte[debut:fin])
    return blocs


# ─── Mode (miroir de app.js::reconnaitreModeTexte / app/issues.py::MODES) ──
# Reconnaissance tolérante — jamais un motif de rejet en soi (§6 du DOC :
# défaut LECTURE si absent/non reconnu), seulement §3 du DOC demande de la
# « reconnaître », pas de la valider strictement.
MODE_SYNONYMES = (
    ("ecriture",       ("écriture", "ecriture", "write", "mode_write")),
    ("lecture_active", ("lecture active", "scratch", "mode_scratch")),
    ("lecture",        ("lecture seule", "lecture", "read", "mode_read")),
)
MODES = {
    "lecture":        ("lecture", None),
    "lecture_active": ("lecture active", "mode_scratch"),
    "ecriture":       ("écriture", "mode_write"),
}


def _sans_accents(texte: str) -> str:
    decompose = unicodedata.normalize("NFKD", texte or "")
    return "".join(c for c in decompose if not unicodedata.combining(c))


def reconnaitre_mode(brut: str | None) -> str:
    if not brut:
        return "lecture"
    normalise = _sans_accents(brut.strip().lower())
    for valeur, motifs in MODE_SYNONYMES:
        for motif in motifs:
            if _sans_accents(motif.lower()) in normalise:
                return valeur
    return "lecture"


# ─── REDACTEUR — cohérence avec PROJET (issue #599) ────────────────────────
# Claude Chat peut rédiger une issue en confondant le contexte projet actif
# (distraction/erreur), et Alain peut la déposer dans issues_inbox/ sans
# avoir relu le champ PROJET — aucun filet de sécurité n'existait jusqu'ici
# côté watcher pour détecter cette incohérence. REDACTEUR (optionnel, valeur
# attendue : nom du projet depuis le contexte duquel l'issue a été rédigée)
# comble ce trou, validé AVANT toute création d'issue GitHub (§3.4 du DOC).

def _label_for_windows(champs: dict) -> bool:
    """Vrai si le champ LABELS du fichier déposé demande explicitement le
    label `for-windows` — même parsing que construire_labels()."""
    extras = [lab.strip() for lab in (champs["labels_brut"] or "").split(",") if lab.strip()]
    return "for-windows" in extras


def valider_redacteur(champs: dict):
    """Retourne (True, "") si REDACTEUR est absent (rétrocompatibilité —
    n'importe pas les issues existantes) ou cohérent avec PROJET, sinon
    (False, détail_erreur). Règles (§3.4 du DOC) :
    1. REDACTEUR == PROJET → OK (cas normal).
    2. Label `for-windows` ET REDACTEUR == bridge_agent → OK (CCW passe
       toujours par le canal central bridge_agent, quel que soit le PROJET
       réellement ciblé par le build).
    3. Tout autre cas → rejet, avec le détail de la discordance."""
    redacteur = champs.get("redacteur")
    if not redacteur:
        return True, ""
    if redacteur == champs["projet"]:
        return True, ""
    if redacteur == "bridge_agent" and _label_for_windows(champs):
        return True, ""
    return False, (f"REDACTEUR incohérent avec PROJET : « {redacteur} » "
                    f"≠ « {champs['projet']} » (issue probablement rédigée "
                    f"dans le contexte d'un autre projet ; seule exception "
                    f"admise : REDACTEUR=bridge_agent avec le label "
                    f"for-windows, canal CCW).")


# ─── Validation ─────────────────────────────────────────────────────────────

def valider(champs: dict):
    """Retourne (True, "", cfg_projet) si le fichier est exploitable, sinon
    (False, détail_erreur, None)."""
    if not champs["projet"]:
        return False, "en-tête malformé : champ PROJET manquant ou vide.", None

    chemin_conf = DOSSIER_SCRIPT / "configs" / f"{champs['projet']}.conf"
    if not chemin_conf.exists():
        return False, f"projet inconnu : « {champs['projet']} » (configs/{champs['projet']}.conf introuvable).", None
    try:
        cfg_projet = charger_config(chemin_conf)
    except SystemExit as e:
        return False, f"config du projet « {champs['projet']} » invalide : {e}", None

    ok_redacteur, detail_redacteur = valider_redacteur(champs)
    if not ok_redacteur:
        return False, detail_redacteur, None

    if not champs["titre"]:
        return False, "titre manquant (ligne « #Titre: » absente ou vide).", None

    if champs["modele"] and champs["modele"] not in MODELES_VALIDES:
        return False, (f"MODELE inconnu : « {champs['modele']} » "
                        f"(valeurs acceptées : {', '.join(sorted(MODELES_VALIDES))})."), None

    if champs["timeout_brut"]:
        valeur = champs["timeout_brut"].strip().lower().rstrip("s")
        if not valeur.isdigit():
            return False, f"TIMEOUT invalide : « {champs['timeout_brut']} » (doit être un nombre).", None

    # REPO_CIBLE (issue #829, étend #125/#567) : MÊMES fonctions que le
    # chemin RELANCE (valider_relance ci-dessus) — perimetre_dynamique du
    # projet + valider_repo_cible — mais avec en PLUS le caractère OBLIGATOIRE
    # du champ pour un projet à périmètre dynamique : sans lui, watcher.py
    # abandonnerait de toute façon l'issue à l'exécution (« PERIMETRE_DYNAMIQUE
    # actif mais champ REPO_CIBLE absent »), sans aucun repli — mieux vaut
    # refuser la création que produire une issue inexécutable à coup sûr.
    perimetre_dynamique = getattr(cfg_projet, "perimetre_dynamique", False)
    if perimetre_dynamique and not champs.get("repo_cible_brut"):
        return False, (f"projet « {champs['projet']} » en périmètre dynamique "
                        f"(PERIMETRE_DYNAMIQUE=true) mais aucun champ REPO_CIBLE — "
                        f"ajouter la ligne « | REPO_CIBLE | <chemin absolu> | » à "
                        f"l'en-tête (issue #125)."), None
    if champs.get("repo_cible_brut"):
        if not perimetre_dynamique:
            return False, (f"REPO_CIBLE fourni mais le projet « {champs['projet']} » n'a pas "
                            f"PERIMETRE_DYNAMIQUE=true dans son .conf — ce champ n'a d'effet que "
                            f"pour un projet à périmètre dynamique (issue #125)."), None
        ok_rc, raison_rc = valider_repo_cible(champs["repo_cible_brut"])
        if not ok_rc:
            return False, f"REPO_CIBLE invalide : « {champs['repo_cible_brut']} » ({raison_rc}).", None

    return True, "", cfg_projet


# ─── RELANCE — corriger/relancer une issue needs-human existante sans repasser
# par GitHub (issue #516) : le champ `| RELANCE | #N |` détourne un bloc du
# chemin de création habituel (§3.4, anti-doublon compris — il n'a de sens
# que pour une CRÉATION) vers un chemin qui cible l'issue #N déjà ouverte,
# met à jour son corps avec les champs d'en-tête corrigés, retire le label
# needs-human et poste un commentaire de trace — en réutilisant
# app.interruption.relancer_issue() (cœur du bouton « 🔄 Relancer », issue
# #460) plutôt que de dupliquer le retrait de label + la pose du commentaire.
#
# Champs corrigibles : TIMEOUT, MODELE, SOUS_DOSSIER, REPO_CIBLE (issue #567
# pour ces deux derniers) et DOMAINES (issue #892) — champs de chemin/
# paramètre purement opérationnels, sans implication de sécurité. MODE reste exclu (le mode réel
# est arme par le label GitHub `mode_write`, pas par le texte du corps — le
# changer sans re-synchroniser ce label serait trompeur, et synchroniser un
# label qui ARME l'écriture pour CCL depuis ce chemin ouvrirait une voie de
# contournement du garde-fou d'auteur d'issue, issue #563) ; LABELS est exclu
# aussi (il n'apparaît jamais dans le corps — voir construire_body — donc
# « corriger le corps » n'a pas de sens pour ce champ). RELANCE ne fait que
# CORRIGER un champ déjà présent dans le corps existant : un champ absent du
# corps cible reste absent (pas d'insertion de ligne d'en-tête).
#
# SOUS_DOSSIER/REPO_CIBLE (#567) réutilisent leurs validateurs respectifs
# (valider_sous_dossier/valider_repo_cible, watcher.py) au moment de la
# relance, exactement comme à la première exécution — une correction
# invalide est rejetée, jamais acceptée silencieusement. REPO_CIBLE vérifie
# en plus que le projet a `PERIMETRE_DYNAMIQUE = true` dans son .conf : ce
# garde-fou existant (watcher.py, traitement de l'issue) s'applique de toute
# façon À CHAQUE traitement, RELANCE ou non — cette vérification côté
# `valider_relance` ne fait qu'échouer tôt et clairement plutôt que de
# laisser passer une correction qui serait silencieusement sans effet.
#
# Redémarrage auto du watcher cible (issue #572) : watcher_issues_inbox.py
# est un process séparé et toujours actif — voir docstring de module — donc
# une RELANCE déposée après l'auto-extinction par inactivité (#200) du
# watcher CCL du projet ciblé est bien vue et traitée par CE watcher-ci ;
# seul le REDÉMARRAGE du watcher cible manquait jusqu'ici (_traiter_relance
# appelait relancer_issue() sans jamais vérifier/relancer le watcher, à la
# différence du chemin de création qui le fait déjà depuis #486). Corrigé en
# réutilisant redemarrer_si_eteint() de app/watchers.py (issue #600) — même
# mécanisme que le bouton « Relancer le watcher » de new_issue.py.

RELANCE_RE = re.compile(r"^#?\s*(\d+)\s*$")

COMMENTAIRE_RELANCE_INBOX = "🔄 Relancée via issues_inbox/ (champ RELANCE, issue #516)."


def relance_demandee(bloc: str) -> bool:
    """True si ce bloc BRUT (fichier mono-issue entier, ou un bloc d'un lot)
    porte un champ RELANCE non vide — appelée AVANT extraire_champs()/
    _traiter_bloc, pour décider si `_notifier_fichier_recu` doit être sauté
    (issue #719, même principe que lire_condition_attente pour ATTENTE
    ci-dessus) : un bloc RELANCE ne crée jamais d'issue (donc jamais de
    creation_issue, cf. _traiter_relance) — en cas de succès, rien ne
    remplacerait/n'enlèverait alors une ligne « fichier reçu » émise pour lui.
    Un bloc RELANCE refusé garde sa propre ligne fichier_refuse (émise par
    _rejeter/_traiter_lot), inchangé — voir traiter_fichier."""
    return lire_champ_entete(bloc, "RELANCE") is not None


def _numero_relance(brut: str | None) -> int | None:
    if not brut:
        return None
    m = RELANCE_RE.match(brut.strip())
    return int(m.group(1)) if m else None


def valider_relance(champs: dict):
    """Retourne (True, "", cfg_projet, numero) si le bloc RELANCE est
    exploitable, sinon (False, détail_erreur, None, None). Ne vérifie PAS
    l'existence/l'ouverture/le dépôt de l'issue ciblée — cf. _recuperer_issue,
    qui s'en charge via `gh issue view --repo` (échoue déjà si l'issue #N
    n'appartient pas à ce dépôt).

    SOUS_DOSSIER/REPO_CIBLE (issue #567) sont validés ici avec les MÊMES
    fonctions qu'à la première exécution de l'issue (valider_sous_dossier/
    valider_repo_cible, watcher.py) — une correction invalide est rejetée,
    pas silencieusement acceptée. REPO_CIBLE vérifie en plus que le projet a
    `PERIMETRE_DYNAMIQUE = true` : sans ce réglage, watcher.py ignorerait de
    toute façon le champ à chaque traitement (garde-fou déjà appliqué, pas
    seulement à la création) — le rejeter ici évite juste une correction qui
    n'aurait aucun effet."""
    if not champs["projet"]:
        return False, "en-tête malformé : champ PROJET manquant ou vide.", None, None

    chemin_conf = DOSSIER_SCRIPT / "configs" / f"{champs['projet']}.conf"
    if not chemin_conf.exists():
        return False, f"projet inconnu : « {champs['projet']} » (configs/{champs['projet']}.conf introuvable).", None, None
    try:
        cfg_projet = charger_config(chemin_conf)
    except SystemExit as e:
        return False, f"config du projet « {champs['projet']} » invalide : {e}", None, None

    numero = _numero_relance(champs["relance_brut"])
    if numero is None:
        return False, f"RELANCE invalide : « {champs['relance_brut']} » (attendu #<numéro>).", None, None

    if champs["modele"] and champs["modele"] not in MODELES_VALIDES:
        return False, (f"MODELE inconnu : « {champs['modele']} » "
                        f"(valeurs acceptées : {', '.join(sorted(MODELES_VALIDES))})."), None, None

    if champs["timeout_brut"]:
        valeur = champs["timeout_brut"].strip().lower().rstrip("s")
        if not valeur.isdigit():
            return False, f"TIMEOUT invalide : « {champs['timeout_brut']} » (doit être un nombre).", None, None

    if champs.get("sous_dossier_brut"):
        ok_sd, raison_sd, _ = valider_sous_dossier(cfg_projet.rep_travail, champs["sous_dossier_brut"])
        if not ok_sd:
            return False, f"SOUS_DOSSIER invalide : « {champs['sous_dossier_brut']} » ({raison_sd}).", None, None

    if champs.get("repo_cible_brut"):
        if not getattr(cfg_projet, "perimetre_dynamique", False):
            return False, (f"REPO_CIBLE fourni mais le projet « {champs['projet']} » n'a pas "
                            f"PERIMETRE_DYNAMIQUE=true dans son .conf — ce champ n'a d'effet que "
                            f"pour un projet à périmètre dynamique (issue #125)."), None, None
        ok_rc, raison_rc = valider_repo_cible(champs["repo_cible_brut"])
        if not ok_rc:
            return False, f"REPO_CIBLE invalide : « {champs['repo_cible_brut']} » ({raison_rc}).", None, None

    return True, "", cfg_projet, numero


def _recuperer_issue(depot: str, numero: int):
    """(True, "", issue_dict) ou (False, détail_erreur, None). `gh issue view
    --repo <depot>` échoue déjà si l'issue n'existe pas dans CE dépôt — c'est
    ce qui couvre la vérification « appartient au bon dépôt/projet » exigée
    avant toute modification."""
    try:
        res = subprocess.run(
            ["gh", "issue", "view", str(numero), "--repo", depot,
             "--json", "number,state,body,title,labels"],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=30,
        )
        if res.returncode != 0:
            detail = (res.stderr or res.stdout or "").strip()
            return False, detail or f"issue #{numero} introuvable dans {depot}.", None
        return True, "", json.loads(res.stdout)
    except subprocess.TimeoutExpired:
        return False, "timeout (gh n'a pas répondu en 30s).", None
    except FileNotFoundError:
        return False, "gh introuvable dans le PATH.", None
    except (json.JSONDecodeError, OSError) as e:
        return False, str(e), None


def _maj_ligne_entete(corps: str, champ: str, valeur: str) -> str:
    """Remplace la valeur de `champ` si sa ligne existe déjà dans l'en-tête de
    `corps` (le corps GitHub EXISTANT de l'issue ciblée, pas le fichier
    déposé) ; sinon `corps` inchangé — RELANCE corrige un champ déjà présent,
    jamais n'en insère un nouveau."""
    m = _regex_champ(champ).search(_zone_entete(corps))
    if not m:
        return corps
    debut_valeur, fin_valeur = m.start(1), m.end(1)
    return corps[:debut_valeur] + f" {valeur} " + corps[fin_valeur:]


def _fusionner_entete(corps_existant: str, champs: dict) -> tuple[str, list]:
    """Applique au corps existant de l'issue ciblée les champs TIMEOUT/MODELE/
    SOUS_DOSSIER/REPO_CIBLE (issue #567 pour ces deux derniers) fournis par le
    fichier RELANCE. Retourne (nouveau_corps, champs_modifies) — la liste sert
    à la fois au commentaire de trace et au log."""
    nouveau = corps_existant
    modifies = []

    if champs["timeout_brut"]:
        valeur = f"{int(champs['timeout_brut'].strip().lower().rstrip('s'))}s"
        avant = nouveau
        nouveau = _maj_ligne_entete(nouveau, "TIMEOUT", valeur)
        if nouveau != avant:
            modifies.append(f"TIMEOUT → {valeur}")

    if champs["modele"]:
        avant = nouveau
        nouveau = _maj_ligne_entete(nouveau, "MODELE", champs["modele"])
        if nouveau != avant:
            modifies.append(f"MODELE → {champs['modele']}")

    if champs.get("sous_dossier_brut"):
        avant = nouveau
        nouveau = _maj_ligne_entete(nouveau, "SOUS_DOSSIER", champs["sous_dossier_brut"])
        if nouveau != avant:
            modifies.append(f"SOUS_DOSSIER → {champs['sous_dossier_brut']}")

    if champs.get("repo_cible_brut"):
        avant = nouveau
        nouveau = _maj_ligne_entete(nouveau, "REPO_CIBLE", champs["repo_cible_brut"])
        if nouveau != avant:
            modifies.append(f"REPO_CIBLE → {champs['repo_cible_brut']}")

    if champs.get("domaines_brut"):
        avant = nouveau
        nouveau = _maj_ligne_entete(nouveau, "DOMAINES", champs["domaines_brut"])
        if nouveau != avant:
            modifies.append(f"DOMAINES → {champs['domaines_brut']}")

    return nouveau, modifies


def _ajouter_texte_libre(corps: str, texte_libre: str) -> str:
    """Ajoute `texte_libre` (texte libre du fichier RELANCE, issue #726) en
    fin de `corps`, sous une section horodatée « ## Relance du <date> ».
    Les relances successives s'empilent (une section par appel, la plus
    récente en dernier) : jamais d'écrasement des sections précédentes.

    Complète systématiquement `corps` jusqu'à ZONE_ENTETE_LIGNES lignes avant
    d'ajouter la section, même s'il est plus court : garantit que la nouvelle
    section reste toujours HORS de la zone d'en-tête bornée (§3.3) lue par
    lire_champ_entete/_maj_ligne_entete (toutes deux bornées aux
    ZONE_ENTETE_LIGNES premières lignes, cf. _zone_entete) — sans cette
    marge, un texte libre court imitant une ligne d'en-tête (ex.
    « | MODE | ... | ») pourrait sinon tomber dans cette zone et être lu, à
    tort, comme un véritable champ d'en-tête lors d'une relance ultérieure."""
    horodatage = datetime.now().strftime("%d/%m/%Y %H:%M:%S")
    section = f"## Relance du {horodatage}\n\n{texte_libre}"

    lignes = corps.splitlines()
    if len(lignes) < ZONE_ENTETE_LIGNES:
        # Rejoint PUIS ajoute un "\n" final séparé (plutôt que rstrip("\n")
        # sur le résultat) : un rstrip aurait justement effacé les lignes
        # vides de complément qu'on vient d'ajouter, annulant la marge.
        lignes += [""] * (ZONE_ENTETE_LIGNES - len(lignes))
        corps = "\n".join(lignes) + "\n"
    elif not corps.endswith("\n"):
        corps += "\n"
    return corps + "\n" + section + "\n"


def _modifier_corps_gh(depot: str, numero: int, corps: str) -> tuple[bool, str]:
    with tempfile.NamedTemporaryFile(mode="w", suffix=".md", delete=False, encoding="utf-8") as f:
        f.write(corps)
        chemin_body = f.name
    try:
        res = subprocess.run(
            ["gh", "issue", "edit", str(numero), "--repo", depot, "--body-file", chemin_body],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=30,
        )
        if res.returncode == 0:
            return True, ""
        return False, (res.stderr or res.stdout or "erreur gh inconnue").strip()
    except subprocess.TimeoutExpired:
        return False, "timeout (gh n'a pas répondu en 30s)."
    except FileNotFoundError:
        return False, "gh introuvable dans le PATH."
    except Exception as e:
        return False, str(e)
    finally:
        Path(chemin_body).unlink(missing_ok=True)


def _traiter_relance(cfg: ConfigInbox, champs: dict):
    """Bloc RELANCE (issue #516) : cible l'issue GitHub #N déjà ouverte au
    lieu d'en créer une nouvelle. Retourne le même tuple que _traiter_bloc
    (succes, titre, projet, texte, resultat_gh, labels, donnees_temps) —
    `resultat_gh` toujours vide et `labels`/`donnees_temps` toujours None ici,
    RELANCE ne créant jamais d'issue (donc jamais d'événement creation_issue,
    issue #634)."""
    ok, detail, cfg_projet, numero = valider_relance(champs)
    if not ok:
        return (False, champs["titre"] or f"RELANCE {champs['relance_brut']}", champs["projet"],
                detail, "", None, None)

    depot = cfg_projet.depot
    ok_view, detail_view, issue = _recuperer_issue(depot, numero)
    if not ok_view:
        return (False, f"#{numero}", champs["projet"],
                f"issue #{numero} introuvable dans {depot} : {detail_view}", "", None, None)

    if (issue.get("state") or "").upper() != "OPEN":
        return (False, issue.get("title") or f"#{numero}", champs["projet"],
                f"issue #{numero} n'est pas ouverte (état : {issue.get('state')}).", "", None, None)

    corps_existant = issue.get("body") or ""
    nouveau_corps, modifies = _fusionner_entete(corps_existant, champs)
    if champs["corps"]:
        nouveau_corps = _ajouter_texte_libre(nouveau_corps, champs["corps"])

    if nouveau_corps != corps_existant:
        ok_edit, detail_edit = _modifier_corps_gh(depot, numero, nouveau_corps)
        if not ok_edit:
            return (False, issue.get("title") or f"#{numero}", champs["projet"],
                    f"mise à jour du corps de #{numero} échouée : {detail_edit}", "", None, None)

    # Labels de l'issue relancée, lus une seule fois (déjà rapatriés par
    # _recuperer_issue ci-dessus) — décident, comme à la création (#711, étape
    # D), lequel des deux mécanismes de démarrage à la demande s'applique.
    labels_issue = [(l.get("name") or "") for l in (issue.get("labels") or [])]

    # Redémarrage auto du watcher CCL cible si éteint (issue #572) : un
    # RELANCE déposé après que ce watcher se soit auto-éteint par inactivité
    # (§20 du DOC, issue #200) resterait sinon bloqué en file jusqu'à ce
    # qu'Alain clique lui-même sur « Relancer le watcher » dans new_issue.py —
    # ce watcher_issues_inbox.py tourne lui en permanence, indépendamment des
    # watchers de projet (voir docstring de module). Réutilise TEL QUEL
    # redemarrer_si_eteint() de app/watchers.py (issue #600) — même mécanisme
    # que ce bouton, pas de logique de démarrage séparée : ne fait rien si le
    # watcher tourne déjà, le démarre sinon. Tracé dans le commentaire posté
    # ci-dessous, quel que soit le cas (visibilité plutôt que correction
    # silencieuse, cf. §11 du DOC).
    #
    # for-windows (issue #711, étape D) : symétrique, mais vers le service CCW
    # délégué (PC fixe, SSH) via demarrer_service_ccw_arriere_plan (#709,
    # étape C) — strictement non bloquant (thread démon), jamais de retour
    # exploitable ici. Son résultat (asynchrone) n'a donc pas sa place dans le
    # commentaire de trace ci-dessous, à la différence du watcher CCL.
    watcher_demarre, watcher_pid, trace_watcher = None, None, ""
    if "for-linux" in labels_issue:
        watcher_demarre, watcher_pid, trace_watcher = redemarrer_si_eteint(cfg_projet, tracer=True)
        if watcher_demarre:
            log.info(f"Watcher CCL redémarré pour la relance de #{numero} "
                     f"(projet « {champs['projet']} », pid {watcher_pid}).")
    elif "for-windows" in labels_issue:
        log.info(f"Démarrage CCW à la demande tenté pour la relance de #{numero} "
                 f"(projet « {champs['projet']} »).")
        demarrer_service_ccw_arriere_plan(cfg_projet.nom)

    commentaire = COMMENTAIRE_RELANCE_INBOX
    if modifies:
        commentaire += "\n\nChamps corrigés : " + ", ".join(modifies) + "."
    commentaire += trace_watcher
    if champs["corps"]:
        commentaire += "\n\n" + champs["corps"]

    statut_global, etapes = relancer_issue(depot, numero, commentaire=commentaire)
    if statut_global != "ok":
        detail_erreurs = "; ".join(e["message"] for e in etapes if e["statut"] == "echec")
        return (False, issue.get("title") or f"#{numero}", champs["projet"],
                f"relance de #{numero} incomplète : {detail_erreurs}", "", None, None)

    # Décoche automatique de la case « traité/lu » (issue #720) : cette issue
    # va produire un nouveau résultat, elle ne doit plus apparaître comme déjà
    # lue — best-effort, sans effet si elle n'était pas cochée (idempotent).
    _notifier_case_decochee(champs["projet"], numero)

    # Ré-ajout à la liste surveillée par le poller de notifications (issue
    # #624) : l'issue avait été RETIRÉE de la liste à son échec définitif
    # (needs-human) — sans ce POST, ni sa future prise en charge (ACK) ni sa
    # clôture ne seraient plus détectées.
    if "for-windows" in labels_issue:
        _notifier_issue_a_surveiller(depot, numero, ",".join(labels_issue))

    suffixe = f" — relance de #{numero}" + (f" ({', '.join(modifies)})" if modifies else "")
    if watcher_demarre:
        suffixe += f" — watcher CCL démarré (pid {watcher_pid})"
    return True, issue.get("title") or f"#{numero}", champs["projet"], suffixe, "", None, None


# ─── Construction body/labels (miroir de app/issues.py::construire_body /
# construire_labels, pour produire des issues indiscernables de celles créées
# via le formulaire web) ────────────────────────────────────────────────────

LABELS_RE = re.compile(r"^\s*\|\s*LABELS\s*\|([^|]*)\|", re.IGNORECASE | re.MULTILINE)


LABELS_NOTIF = {LABEL_NOTIF_PC, LABEL_NOTIF_GSM, LABEL_NOTIF_TOUS}


def construire_labels(champs: dict) -> str:
    extras = [lab.strip() for lab in (champs["labels_brut"] or "").split(",") if lab.strip()]
    labels = ["bridge"]
    if "for-windows" not in extras:
        labels.append("for-linux")
    _, label_mode = MODES[reconnaitre_mode(champs["mode_brut"])]
    if label_mode:
        labels.append(label_mode)
    for extra in extras:
        if extra not in labels:
            labels.append(extra)
    # Label de notification par défaut (issue #490) : notif_pc, sauf si le
    # champ LABELS demande déjà explicitement notif_gsm/notif_tous (miroir du
    # comportement le plus courant côté formulaire, app/issues.py::construire_labels).
    if not (LABELS_NOTIF & set(labels)):
        labels.append(LABEL_NOTIF_PC)
    # Label « sans-redacteur » (issue #647) : posé UNIQUEMENT quand REDACTEUR
    # est ABSENT de l'en-tête (cas déjà accepté par valider_redacteur, qui
    # renvoie (True, "") pour ce cas — rétrocompatibilité, jamais de rejet).
    # REDACTEUR présent (cohérent ou non) → jamais posé ici : l'incohérence a
    # déjà son propre traitement (rejet vers rejected/, valider_redacteur),
    # inchangé. Purement informatif côté onglet Résultats (badge « Créée sans
    # REDACTEUR », calculerBadgeSansRedacteur de resultats.js) — ne bloque rien.
    if not champs.get("redacteur") and LABEL_SANS_REDACTEUR not in labels:
        labels.append(LABEL_SANS_REDACTEUR)
    # Label « sans-complexite » (issue #844) : posé quand le corps ne porte
    # aucune ligne COMPLEXITE reconnue (absente, ou valeur hors des quatre
    # niveaux — ex. faute de frappe) — même reconnaissance EXACTE que
    # watcher.extraire_complexite (calibration TIMEOUT), via
    # watcher.complexite_reconnue, pour qu'aucune issue acceptée par la
    # calibration ne reçoive ce label. COMPLEXITE n'étant pas dans
    # CHAMPS_ENTETE, sa ligne (si présente) reste intacte dans champs["corps"].
    # Purement informatif côté onglet Résultats — ne bloque jamais rien.
    if not complexite_reconnue(champs.get("corps") or "") and LABEL_SANS_COMPLEXITE not in labels:
        labels.append(LABEL_SANS_COMPLEXITE)
    # Label « mode_interactif » (étude #888, étape 1 — issue #900) : posé
    # UNIQUEMENT quand le champ d'en-tête INTERACTIF vaut exactement "oui" —
    # toute autre valeur, ou champ absent, laisse l'issue automatique, sans
    # rejet. Marqueur orthogonal aux labels de mode ci-dessus (une issue peut
    # être mode_write ET mode_interactif à la fois) — voir
    # watcher.est_interactif() pour les cas de repli appliqués à l'exécution
    # (lecture seule, destination Windows).
    if (champs.get("interactif_brut") or "").strip().lower() == "oui" and LABEL_INTERACTIF not in labels:
        labels.append(LABEL_INTERACTIF)
    return ",".join(labels)


def construire_body(champs: dict, cfg_projet) -> tuple[str, str | None]:
    """Construit le body markdown de l'issue à créer. Retourne (body, info_timeout) :
    `info_timeout` est None si le fichier déposé précisait un TIMEOUT (toujours
    respecté tel quel, jamais relevé — seule exception préexistante : le plancher
    Chef ci-dessous, issue #111), ou une phrase à journaliser (issue #752, §4) si
    une valeur par défaut a dû être calculée faute de ligne TIMEOUT.

    Défauts sans TIMEOUT dans le fichier (issue #752, §1) : une issue en écriture
    reçoit au moins PLANCHER_TIMEOUT_ECRITURE, même règle pour une tâche Chef en
    écriture (plancher appliqué EN PLUS de cfg_projet.timeout_chef) ; en lecture
    ou lecture active, TIMEOUT_CLAUDE du projet, inchangé."""
    mode_valeur = reconnaitre_mode(champs["mode_brut"])
    mode_label, _ = MODES[mode_valeur]

    chef = est_titre_chef(champs["titre"])
    info_timeout = None
    if champs["timeout_brut"]:
        timeout = int(champs["timeout_brut"].strip().lower().rstrip("s"))
        if chef:
            timeout = max(timeout, cfg_projet.timeout_chef)
    else:
        timeout = cfg_projet.timeout_chef if chef else cfg_projet.timeout_claude
        if mode_valeur == "ecriture":
            timeout = max(timeout, PLANCHER_TIMEOUT_ECRITURE)
        info_timeout = f"TIMEOUT absent : défaut de {timeout}s appliqué"

    entete = formater_entete(mode_label, "normale", timeout, cfg_projet.nom,
                              modele=champs["modele"],
                              repo_cible=champs.get("repo_cible_brut") or None,
                              domaines=champs.get("domaines_brut") or None)
    parties = [p for p in (entete, champs["corps"]) if p]
    return "\n\n".join(parties), info_timeout


# ─── Journalisation (rotation par NOMBRE DE LIGNES — max_log_lines, distincte
# de la rotation par taille des watchers de projet, cf. issue #483) ────────

def _ecrire_ligne_log(cfg: ConfigInbox, projet: str, statut: str, texte: str) -> None:
    horodatage = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    ligne = f"{horodatage} | {projet} | {statut} | {texte}"

    cfg.fichier_log.parent.mkdir(parents=True, exist_ok=True)
    lignes = []
    if cfg.fichier_log.exists():
        lignes = cfg.fichier_log.read_text(encoding="utf-8").splitlines()
    lignes.append(ligne)
    if len(lignes) > cfg.max_log_lines:
        lignes = lignes[-cfg.max_log_lines:]
    cfg.fichier_log.write_text("\n".join(lignes) + "\n", encoding="utf-8")


# ─── Rejet ──────────────────────────────────────────────────────────────────

def _slug(texte: str, longueur_max: int = 40) -> str:
    normalise = _sans_accents(texte or "").lower()
    slug = re.sub(r"[^a-z0-9]+", "-", normalise).strip("-")
    return slug[:longueur_max] or "erreur"


# Sidecar conservant le motif de refus EN TEXTE INTÉGRAL (issue #631) — le nom
# du fichier déplacé lui-même ne porte qu'un slug tronqué (_slug, 40 car.
# max, sans accents, voir nom_cible ci-dessous). Permet à `/issues-inbox/etat`
# (app/issues_inbox.py::_motif_rejet) d'exposer le motif complet, y compris
# après un redémarrage de new_issue.py (simple lecture disque, aucune
# dépendance au log qui tourne en rotation et n'est pas indexé par fichier).
# Rangé dans un SOUS-DOSSIER dédié rejected/.motifs/ (jamais directement dans
# rejected/) : un nom `<fichier>__REJETE-....motif` matcherait aussi tout code
# (existant ou futur) qui énumère rejected/ par motif de nom (ex. glob
# `*REJETE*`) — le sous-dossier isole complètement les sidecars de la liste
# des VRAIS fichiers rejetés.
DOSSIER_MOTIFS = ".motifs"
SUFFIXE_MOTIF = ".motif"


def _ecrire_motif_rejet(cible: Path, detail: str) -> None:
    """Écrit le sidecar `rejected/.motifs/<cible.name>.motif` best-effort —
    une panne d'écriture ne doit jamais faire échouer le rejet lui-même (déjà
    effectif, le fichier est déjà déplacé) : au pire `/issues-inbox/etat`
    retombe sur le nom tronqué comme avant #631."""
    try:
        dossier_motifs = cible.parent / DOSSIER_MOTIFS
        dossier_motifs.mkdir(parents=True, exist_ok=True)
        (dossier_motifs / (cible.name + SUFFIXE_MOTIF)).write_text(detail, encoding="utf-8")
    except OSError as e:
        log.warning(f"Sidecar de motif non écrit pour {cible.name} : {e}")


def purger_motifs_orphelins(cfg: ConfigInbox) -> int:
    """Supprime tout sidecar `rejected/.motifs/<nom>.motif` dont le fichier
    rejeté associé (`rejected/<nom>`) n'existe plus (issue #662) — par
    exemple après une suppression manuelle depuis l'explorateur de fichiers,
    en dehors de tout mécanisme applicatif. Purge silencieuse et purement
    ménagère : aucun effet observable côté interface ou `/issues-inbox/etat`
    (qui ignore déjà ce sous-dossier, cf. etat_inbox()), aucune ligne de log.
    Absence ou vacuité de `rejected/.motifs/` : ne plante pas, retourne 0.
    Retourne le nombre de sidecars purgés (informatif, utilisé par les tests)."""
    dossier_motifs = cfg.rejected_dir / DOSSIER_MOTIFS
    if not dossier_motifs.is_dir():
        return 0
    nb_purges = 0
    for chemin_motif in dossier_motifs.glob(f"*{SUFFIXE_MOTIF}"):
        nom_rejete = chemin_motif.name[:-len(SUFFIXE_MOTIF)]
        if (cfg.rejected_dir / nom_rejete).exists():
            continue
        try:
            chemin_motif.unlink()
            nb_purges += 1
        except OSError as e:
            log.warning(f"Purge du sidecar orphelin {chemin_motif.name} échouée : {e}")
    return nb_purges


def _deplacer_vers_rejected(cfg: ConfigInbox, chemin: Path, detail: str) -> Path | None:
    """Déplace seul, sans journaliser (issue #508) : un lot dont TOUS les blocs
    ont échoué a déjà journalisé chaque motif individuellement (une ligne par
    bloc, cf. _traiter_lot) — une ligne de log supplémentaire ici ferait
    doublon. `_rejeter` ci-dessous journalise en plus, pour le cas mono-issue
    où aucune autre ligne n'a été écrite."""
    cfg.rejected_dir.mkdir(parents=True, exist_ok=True)
    nom_cible = f"{chemin.stem}__REJETE-{_slug(detail)}{chemin.suffix}"
    cible = cfg.rejected_dir / nom_cible
    i = 1
    while cible.exists():
        cible = cfg.rejected_dir / f"{chemin.stem}__REJETE-{_slug(detail)}-{i}{chemin.suffix}"
        i += 1
    try:
        chemin.rename(cible)
    except OSError as e:
        log.error(f"Impossible de déplacer {chemin.name} vers rejected/ : {e}")
        return None
    _ecrire_motif_rejet(cible, detail)
    log.warning(f"Rejeté : {chemin.name} → {cible.name} ({detail})")
    return cible


def _rejeter(cfg: ConfigInbox, chemin: Path, titre: str, projet: str, detail: str) -> None:
    nom_avant_deplacement = chemin.name
    cible = _deplacer_vers_rejected(cfg, chemin, detail)
    if cible is None:
        return
    texte = f"{titre} — {detail}" if titre else detail
    _ecrire_ligne_log(cfg, projet or "(unknown)", "REJECTED", texte)
    _notifier_fichier_refuse(nom_avant_deplacement, titre or None, detail)


# ─── Champ ATTENTE — mise de côté avant création (issue #713) ─────────────
# Un bloc (fichier mono-issue entier, ou un bloc d'un lot) portant un champ
# ATTENTE non vide n'est NI validé NI créé : il est mis de côté dans
# en_attente/, tel quel, en attendant qu'Alain juge la condition remplie et
# le relance via `POST /issues-attente/lancer` (app/issues_inbox.py). AUCUNE
# vérification automatique de la condition — c'est tout le sens de ce champ.

def _chemin_disponible(dossier: Path, nom: str) -> Path:
    """Chemin libre dans `dossier` pour `nom` — suffixe numérique en cas de
    collision (même principe que _deplacer_vers_rejected ci-dessus).
    Réutilisé par app/issues_inbox.py au lancement d'un élément en attente,
    pour ne jamais écraser un fichier homonyme déjà présent dans le dossier
    d'entrée."""
    cible = dossier / nom
    if not cible.exists():
        return cible
    stem, suffixe = Path(nom).stem, Path(nom).suffix
    i = 1
    while True:
        cible = dossier / f"{stem}-{i}{suffixe}"
        if not cible.exists():
            return cible
        i += 1


def _mettre_fichier_en_attente(cfg: ConfigInbox, chemin: Path, contenu: str, condition: str) -> None:
    """Fichier mono-issue entier portant le champ ATTENTE : déplacé TEL QUEL
    vers en_attente/ (suffixe en cas de collision de nom), sans validation ni
    création d'issue."""
    cfg.en_attente_dir.mkdir(parents=True, exist_ok=True)
    nom_avant_deplacement = chemin.name
    cible = _chemin_disponible(cfg.en_attente_dir, chemin.name)
    try:
        chemin.rename(cible)
    except OSError as e:
        log.error(f"Impossible de mettre {chemin.name} en attente : {e}")
        return
    projet = lire_champ_entete(contenu, "PROJET") or "(unknown)"
    _ecrire_ligne_log(cfg, projet, "EN_ATTENTE", f"{nom_avant_deplacement} — {condition}")
    log.info(f"Mis en attente : {nom_avant_deplacement} → {cible.name} ({condition}).")


def _ecrire_bloc_en_attente(cfg: ConfigInbox, chemin_origine: Path, index: int,
                             bloc: str, condition: str) -> Path | None:
    """Bloc d'un lot portant le champ ATTENTE : écrit comme fichier séparé
    dans en_attente/ AVANT tout traitement des autres blocs du lot (rien ne
    doit pouvoir se perdre si le reste du lot échoue ensuite, cf.
    traiter_fichier). Retourne le chemin écrit, ou None si l'écriture a
    échoué (le bloc reste alors uniquement dans le fichier d'origine, traité
    normalement comme les autres — pas de perte silencieuse)."""
    cfg.en_attente_dir.mkdir(parents=True, exist_ok=True)
    nom = f"{chemin_origine.stem}__bloc{index}{chemin_origine.suffix}"
    cible = _chemin_disponible(cfg.en_attente_dir, nom)
    try:
        cible.write_text(bloc, encoding="utf-8")
    except OSError as e:
        log.error(f"Impossible d'écrire le bloc en attente {nom} : {e}")
        return None
    projet = lire_champ_entete(bloc, "PROJET") or "(unknown)"
    _ecrire_ligne_log(cfg, projet, "EN_ATTENTE", f"{cible.name} — {condition}")
    log.info(f"Bloc mis en attente : {cible.name} ({condition}).")
    return cible


# ─── Découpage d'un lot déposé DIRECTEMENT dans en_attente/ (issue #855) ───
# Un lot (§3.13, ≥ 2 blocs #Titre:) qui arrive par le circuit normal
# (issues_inbox/ → traiter_fichier) est déjà découpé un bloc à la fois AVANT
# sa mise en attente (_ecrire_bloc_en_attente ci-dessus). Mais Alain dépose
# souvent un fichier à plusieurs blocs À LA MAIN directement dans en_attente/
# (pour reporter leur lancement sans jamais passer par ce circuit) — un tel
# fichier n'est JAMAIS vu par traiter_dossier (qui ne scrute que inbox_dir,
# pas son sous-dossier en_attente/) ni par aucun autre découpage : l'onglet
# « En attente » (app/issues_inbox.py::_lire_item_attente/extraire_champs) ne
# lit alors que le PREMIER #Titre: du fichier, avec une condition « non
# précisée » — un lot de 7 blocs n'y apparaît que comme UNE ligne.
#
# Plutôt que de dupliquer la logique de scrutation du watcher (nouveau
# dossier à surveiller, nouveau délai de détection), la solution retenue est
# un découpage « auto-guérison » appelé depuis app/issues_inbox.py à chaque
# lecture de l'onglet (même principe que fusionner_ordre_attente, #819) :
# immédiat, sans dépendre d'un cycle du watcher spool ni de son état
# démarré/arrêté. Même nommage que _ecrire_bloc_en_attente ci-dessus
# (<stem>__bloc<N><suffixe>) pour que Lancer/Supprimer/la remontée/la
# descente (app/issues_inbox.py) agissent ensuite sur un bloc unique,
# indiscernable d'un lot découpé par le watcher lui-même.
def decouper_fichiers_lot_attente(cfg: ConfigInbox) -> int:
    """Découpe en un fichier par bloc tout fichier à ≥ 2 blocs #Titre: trouvé
    directement dans en_attente/ (jamais le sous-dossier DOSSIER_ORDRE_ATTENTE,
    déjà exclu par `is_file()` comme ailleurs). Retourne le nombre de fichiers
    découpés. Idempotent : un fichier à un seul bloc — y compris un bloc déjà
    écrit par _ecrire_bloc_en_attente, qui n'en contient jamais plus d'un —
    n'est jamais concerné (`decouper_corps_en_blocs` renvoie alors 0 ou 1
    élément, seuil inchangé par rapport à traiter_fichier).

    Aucun bloc créé ni perdu : le nombre de blocs lus dans le fichier
    d'origine (`decouper_corps_en_blocs`, même fonction que le circuit normal
    — le contenu avant le premier #Titre: est ignoré de la même façon) est
    exactement celui des fichiers écrits. Si l'écriture d'un bloc échoue
    (disque plein, permissions...), les blocs déjà écrits pour CE fichier
    sont retirés et l'original reste intact — retenté à la prochaine lecture,
    plutôt qu'un découpage partiel qui perdrait des blocs."""
    if not cfg.en_attente_dir.is_dir():
        return 0

    nb_decoupes = 0
    for chemin in list(cfg.en_attente_dir.iterdir()):
        if not chemin.is_file():
            continue
        try:
            contenu = chemin.read_text(encoding="utf-8")
        except OSError:
            continue
        blocs = decouper_corps_en_blocs(contenu)
        if len(blocs) < 2:
            continue

        try:
            mtime_origine = chemin.stat().st_mtime
        except OSError:
            mtime_origine = None

        chemins_ecrits = []
        echec = False
        for i, bloc in enumerate(blocs, start=1):
            nom = f"{chemin.stem}__bloc{i}{chemin.suffix}"
            cible = _chemin_disponible(cfg.en_attente_dir, nom)
            try:
                cible.write_text(bloc, encoding="utf-8")
                if mtime_origine is not None:
                    # Conserve la date d'arrivée du LOT (plus un décalage
                    # infime entre blocs, pour que leur ordre entre eux
                    # reflète celui du fichier) plutôt que « maintenant » —
                    # l'instant de CE découpage, sans rapport avec le dépôt
                    # manuel d'origine, fausserait sinon la place de chaque
                    # bloc dans l'onglet (tri plus ancien → plus récent).
                    horodatage = mtime_origine + i * 0.001
                    os.utime(cible, (horodatage, horodatage))
            except OSError as e:
                log.error(f"Découpage du lot {chemin.name} (en_attente/) : "
                          f"échec d'écriture du bloc {i}/{len(blocs)} : {e}")
                echec = True
                break
            chemins_ecrits.append(cible)

        if echec:
            for ecrit in chemins_ecrits:
                ecrit.unlink(missing_ok=True)
            continue

        try:
            chemin.unlink()
        except OSError as e:
            log.warning(f"Lot {chemin.name} (en_attente/) découpé en {len(blocs)} blocs "
                        f"mais suppression de l'original échouée : {e}")

        nb_decoupes += 1
        log.info(f"Lot {chemin.name} (déposé directement dans en_attente/) découpé en "
                 f"{len(blocs)} blocs : " + ", ".join(c.name for c in chemins_ecrits))
    return nb_decoupes


# ─── Ordre manuel de l'onglet « En attente » (issue #819) ──────────────────
# Logique PURE + persistance disque déplacées ici depuis app/issues_inbox.py
# à l'occasion de l'issue #822 : le watcher doit pouvoir figer l'ordre
# affiché AVANT un remplacement de contenu (voir _remplacer_item_en_attente
# plus bas), ce qui aurait exigé d'importer app.issues_inbox depuis ce
# module — impossible, app.issues_inbox importe déjà plusieurs noms d'ICI
# (import circulaire). app/issues_inbox.py réimporte ces noms depuis ce
# module, exactement comme pour lire_condition_attente/retirer_champ_attente
# ci-dessus ; son comportement/API ne change pas. Persisté à part du CONTENU
# des fichiers d'en_attente/ (jamais modifié par un déplacement ni par un
# remplacement) et rangé dans un SOUS-DOSSIER caché (même principe que
# rejected/.motifs, issue #631) : un sous-dossier n'est jamais un
# `chemin.is_file()`, donc jamais compté/affiché/lancé/supprimé comme une
# issue.
DOSSIER_ORDRE_ATTENTE = ".ordre"
FICHIER_ORDRE_ATTENTE = "ordre.json"


def _chemin_ordre_attente(cfg: ConfigInbox) -> Path:
    return cfg.en_attente_dir / DOSSIER_ORDRE_ATTENTE / FICHIER_ORDRE_ATTENTE


def _lire_ordre_attente_persiste(cfg: ConfigInbox) -> list[str]:
    """Liste d'identifiants dans l'ordre choisi par Alain (le plus récent
    déplacement gagnant), ou [] si jamais encore mémorisé ou fichier
    corrompu — ne doit jamais empêcher l'affichage de la liste."""
    try:
        brut = json.loads(_chemin_ordre_attente(cfg).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    return [nom for nom in brut if isinstance(nom, str)]


def _ecrire_ordre_attente(cfg: ConfigInbox, ordre: list[str]) -> None:
    """Écriture atomique (fichier temporaire + renommage, même dossier donc
    même système de fichiers) — même précaution que issues_attente_lancer()
    (app/issues_inbox.py) pour ne jamais laisser un ordre à moitié écrit sur
    disque."""
    chemin = _chemin_ordre_attente(cfg)
    chemin.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_nom = tempfile.mkstemp(dir=str(chemin.parent), suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(ordre, f)
        os.replace(tmp_nom, chemin)
    except OSError:
        Path(tmp_nom).unlink(missing_ok=True)
        raise


def fusionner_ordre_attente(ordre_persiste: list[str], items: list[dict]) -> list[str]:
    """Logique PURE (aucun accès disque) — calcule l'ordre final d'affichage :
    les identifiants d'`ordre_persiste` encore présents dans `items` (ordre
    choisi par Alain, survit tel quel), suivis des éléments d'`items` absents
    de l'ordre mémorisé (dépôt manuel, ancienne installation, ou tout
    nouveau fichier jamais encore vu), eux-mêmes triés du plus ancien au plus
    récent (`date`) — comportement historique de issues_attente_liste()
    avant l'issue #819, conservé comme repli pour ces seuls nouveaux venus.
    Un identifiant d'`ordre_persiste` disparu d'`items` (élément lancé,
    supprimé ou disparu du dossier) est simplement abandonné : aucune trace
    dans le résultat. `items` = [{"id": ..., "date": ...}, ...]."""
    presents = {it["id"] for it in items}
    ordre_filtre = [nom for nom in ordre_persiste if nom in presents]
    connus = set(ordre_filtre)
    nouveaux = sorted((it for it in items if it["id"] not in connus), key=lambda it: it["date"])
    return ordre_filtre + [it["id"] for it in nouveaux]


def _dates_items_en_attente(cfg: ConfigInbox) -> list[dict]:
    """[{"id": ..., "date": ...}] de chaque fichier d'en_attente/ (jamais le
    sous-dossier DOSSIER_ORDRE_ATTENTE) — version allégée de
    app.issues_inbox._items_attente (titre/projet/condition inutiles ici),
    suffisante pour fusionner_ordre_attente. Utilisée par
    _remplacer_item_en_attente (issue #822) pour figer la place d'un élément
    AVANT de toucher à sa date de dépôt."""
    items = []
    if cfg.en_attente_dir.is_dir():
        for chemin in cfg.en_attente_dir.iterdir():
            if not chemin.is_file():
                continue
            try:
                date = chemin.stat().st_mtime
            except OSError:
                continue
            items.append({"id": chemin.name, "date": date})
    return items


def _figer_place_avant_remplacement(cfg: ConfigInbox) -> None:
    """Persiste l'ordre d'affichage COURANT (ordre mémorisé #819 fusionné
    avec l'état réel du dossier, dates actuelles comprises) avant qu'un
    remplacement ne change la date de dépôt de l'élément ciblé (issue #822).
    Une fois cet ordre écrit, la place de CHAQUE élément d'en_attente/ —
    y compris celui jamais encore affiché/déplacé, donc absent de l'ordre
    mémorisé jusqu'ici — ne dépend plus de sa date : _remplacer_item_en_attente
    peut ensuite laisser la nouvelle date s'appliquer normalement sans
    perturber aucune position."""
    items = _dates_items_en_attente(cfg)
    ordre = fusionner_ordre_attente(_lire_ordre_attente_persiste(cfg), items)
    _ecrire_ordre_attente(cfg, ordre)


# ─── Remplacement d'un élément en attente (issue #820) ─────────────────────
# Correction d'une issue déjà mise de côté : plutôt que de supprimer
# l'élément dans l'onglet « En attente » puis redéposer le fichier corrigé
# (qui se retrouvait en bout de file), Alain redépose directement le fichier
# corrigé — même #Titre: ET même PROJET que l'élément visé. Décision de
# conception (actée avec Alain, ne pas la rediscuter) : pas de nouveau champ
# d'en-tête de type MOD, la règle est implicite (même titre + même PROJET).
# Vérifié EN PREMIER, avant toute autre validation du bloc, et UNIQUEMENT
# contre en_attente/ (l'anti-doublon contre les issues GitHub ouvertes,
# _issue_ouverte_meme_titre, reste inchangé — il ne s'applique qu'au circuit
# de création normal, plus bas).

STATUT_REMPLACE = "REMPLACE"


def _identifier_bloc(bloc: str) -> tuple[str, str, str | None]:
    """(titre, projet, condition_attente) d'un bloc BRUT — même lecture que
    extraire_champs (titre/projet) et lire_condition_attente (ATTENTE),
    factorisés ici pour la recherche d'un remplacement sans dupliquer le
    parsing ni risquer de diverger entre les deux."""
    champs = extraire_champs(bloc)
    return champs["titre"], champs["projet"], champs["attente_brut"]


def _item_en_attente_correspondant(cfg: ConfigInbox, titre: str, projet: str) -> Path | None:
    """Premier élément de en_attente/ dont le #Titre: ET le PROJET
    correspondent EXACTEMENT à ceux du bloc déposé, dans le MÊME ORDRE que
    l'onglet « En attente » (tri par date de dépôt croissante, cf.
    app.issues_inbox._lire_item_attente/issues_attente_liste) — « si
    plusieurs éléments correspondent, le premier de la liste est remplacé ».
    None si titre/projet vides (jamais de correspondance sur un champ vide)
    ou si aucun élément ne correspond. Un même titre mais un projet
    différent (ou l'inverse) ne compte PAS : les deux doivent correspondre à
    la fois."""
    if not titre or not projet or not cfg.en_attente_dir.is_dir():
        return None
    candidats = []
    for chemin in cfg.en_attente_dir.iterdir():
        if not chemin.is_file():
            continue
        try:
            contenu = chemin.read_text(encoding="utf-8")
        except OSError:
            continue
        t, p, _ = _identifier_bloc(contenu)
        if t == titre and p == projet:
            try:
                date = chemin.stat().st_mtime
            except OSError:
                date = 0.0
            candidats.append((date, chemin))
    if not candidats:
        return None
    candidats.sort(key=lambda c: c[0])
    return candidats[0][1]


def _remplacer_item_en_attente(cfg: ConfigInbox, cible: Path, nouveau_contenu: str,
                                titre: str, projet: str) -> None:
    """Remplace le CONTENU de l'élément `cible` d'en_attente/ par celui du
    bloc nouvellement déposé (même titre/projet — nouvelle condition
    ATTENTE comprise, toujours présente dans `nouveau_contenu`).

    Depuis l'issue #822, la date affichée dans l'onglet suit le DERNIER
    dépôt (celui-ci) : le mtime de `cible`, auparavant restauré à sa valeur
    d'origine, est désormais laissé tel que l'écriture l'a naturellement
    posé — c'est à dire « maintenant ». La PLACE de `cible` dans la liste
    de l'onglet reste pourtant inchangée : _figer_place_avant_remplacement
    (issue #819) persiste l'ordre d'affichage courant AVANT cette écriture,
    y compris pour un élément jamais encore affiché/déplacé (donc absent de
    l'ordre mémorisé) — sa place, calculée une dernière fois à partir de
    son ANCIENNE date, devient alors un fait acquis, indépendant de toute
    date future. Écriture atomique (tempfile + os.replace, même dossier
    donc même système de fichiers) : jamais de fichier à moitié écrit, même
    principe que app.issues_inbox.issues_attente_lancer."""
    if cfg.en_attente_dir.is_dir():
        _figer_place_avant_remplacement(cfg)

    fd, tmp_nom = tempfile.mkstemp(dir=str(cible.parent), suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(nouveau_contenu)
        os.replace(tmp_nom, cible)
    except OSError:
        Path(tmp_nom).unlink(missing_ok=True)
        raise

    _ecrire_ligne_log(cfg, projet, STATUT_REMPLACE,
                       f"{cible.name} — contenu remplacé ({titre})")
    log.info(f"Remplacement en attente : {cible.name} ({titre} / {projet}) — contenu mis à jour.")


def _supprimer_item_en_attente_remplace(cfg: ConfigInbox, cible: Path, titre: str, projet: str) -> None:
    """Supprime l'élément `cible` d'en_attente/ qu'une création a RÉELLEMENT
    remplacée — appelé UNIQUEMENT après le succès réel de `gh issue create`
    (jamais avant : un fichier rejeté laisse l'élément en attente intact,
    cf. traiter_fichier/_traiter_lot)."""
    try:
        cible.unlink()
    except OSError as e:
        log.warning(f"Issue créée en remplacement de « {titre} », mais suppression de "
                    f"l'ancien élément en attente {cible.name} échouée : {e}")
        return
    _ecrire_ligne_log(cfg, projet, STATUT_REMPLACE,
                       f"{cible.name} — supprimé après création de « {titre} »")
    log.info(f"Remplacement en attente : {cible.name} supprimé après création de « {titre} ».")


# ─── Création de l'issue via gh (miroir de app/issues.py::envoyer) ─────────

def _creer_issue(cfg: ConfigInbox, cfg_projet, titre: str, labels: str, body: str):
    # GH_TOKEN n'est surchargé que si explicitement fourni dans le .conf — sinon
    # `gh` utilise son authentification habituelle (session `gh auth login` ou
    # GH_TOKEN déjà exporté dans l'environnement du process, comme new_issue.py).
    env = dict(os.environ, GH_TOKEN=cfg.gh_token) if cfg.gh_token else None
    with tempfile.NamedTemporaryFile(mode="w", suffix=".md", delete=False, encoding="utf-8") as f:
        f.write(body)
        chemin_body = f.name
    try:
        # gh issue create robuste à un label de CONFORT manquant sur le dépôt
        # (issue #648, régression #647) : creer_issue_gh() retire de lui-même
        # un tel label et journalise l'anomalie (log.warning ci-dessous ET
        # côté app.issues), au lieu de faire échouer — et rejeter — toute la
        # création pour un label secondaire oublié lors du provisionnement
        # d'un dépôt. Un label CRITIQUE absent (mode ou destination, voir
        # app.issues.LABELS_CRITIQUES) fait au contraire échouer `succes`
        # avec la cause et le correctif dans `resultat` (issue #786) —
        # `labels_omis` reste alors vide, remonté tel quel par l'appelant.
        succes, resultat, _labels_effectifs, labels_omis = creer_issue_gh(
            cfg_projet.depot, titre, labels, chemin_body, env=env
        )
        if labels_omis:
            log.warning(f"Issue « {titre} » créée sans le(s) label(s) "
                        f"{', '.join(labels_omis)} (absent(s) du dépôt "
                        f"{cfg_projet.depot}).")
        return succes, resultat, labels_omis
    finally:
        Path(chemin_body).unlink(missing_ok=True)


# ─── Traitement d'un fichier ────────────────────────────────────────────────

def _fichier_pret(chemin: Path) -> bool:
    """Faux si le fichier a été modifié il y a moins d'1s (encore en cours
    d'écriture) — repris au cycle de polling suivant."""
    try:
        return (time.time() - chemin.stat().st_mtime) >= 1.0
    except OSError:
        return False


# ─── Réclamation atomique avant traitement (issue #881) ────────────────────
# Même si, par accident, deux instances coexistaient malgré
# acquerir_verrou_instance_unique() (plateforme sans fcntl/msvcrt, bug futur),
# un fichier déposé ne doit être traité que par UNE SEULE d'entre elles —
# belt-and-suspenders explicitement demandé par l'issue #881. `chemin.rename`
# est une opération atomique UNIQUE (jamais d'état intermédiaire observable
# en cas d'arrêt brutal, contrairement à un couple lien-dur+suppression) :
# soit elle a eu lieu entièrement, soit pas du tout. Le nom du fichier n'est
# JAMAIS modifié par cette réclamation (`en_cours_dir / chemin.name`, pas de
# suffixe) : tout le reste du traitement (logs, notifications SSE, nom dans
# rejected/) continue d'afficher le nom DÉPOSÉ, comportement strictement
# inchangé pour un fichier traité par une instance unique.
DOSSIER_PROPRIETAIRES = ".proprietaires"  # sidecar PID, même principe que DOSSIER_MOTIFS ci-dessus
SUFFIXE_PROPRIETAIRE = ".pid"


def _chemin_proprietaire(cfg: ConfigInbox, nom_fichier: str) -> Path:
    return cfg.en_cours_dir / DOSSIER_PROPRIETAIRES / f"{nom_fichier}{SUFFIXE_PROPRIETAIRE}"


def _ecrire_proprietaire(cfg: ConfigInbox, nom_fichier: str) -> bool:
    """Crée le sidecar de façon EXCLUSIVE (`O_CREAT | O_EXCL`, échoue si le
    fichier existe déjà) — c'est CETTE création, pas le renommage qui suit
    dans `_reclamer_fichier`, qui constitue la réclamation elle-même (issue
    #974). Avant #974, deux traitements visant le MÊME `nom_fichier` au même
    instant écrivaient tous les deux ce sidecar sans condition (le second
    écrasait le premier) : celui qui perdait ensuite le renommage supprimait
    alors ce marqueur partagé, qui pouvait être celui du gagnant — le
    gagnant se retrouvait avec son fichier dans `en_cours/` mais sans
    marqueur lisible, repris à tort comme orphelin. Avec la création
    exclusive, au plus UN appel peut réussir pour un `nom_fichier` donné :
    celui qui échoue (renvoie False) doit renoncer immédiatement, sans
    toucher ni au fichier ni au marqueur de l'autre.

    Une panne d'écriture SANS RAPPORT avec cette course (disque plein,
    droits) ne doit toujours pas faire échouer la réclamation elle-même
    (comportement hérité de #972) : renvoie True malgré tout dans ce cas, au
    pire avec un sidecar absent ou tronqué — traité comme « propriétaire
    mort » par _proprietaire_vivant ci-dessous (reprise immédiate plutôt que
    blocage, cf. recuperer_fichiers_en_cours_orphelins)."""
    chemin = _chemin_proprietaire(cfg, nom_fichier)
    try:
        chemin.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(chemin, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError:
        return False
    except OSError as e:
        log.warning(f"Sidecar de propriétaire non créé pour {nom_fichier} : {e}")
        return True
    try:
        os.write(fd, str(os.getpid()).encode("utf-8"))
    except OSError as e:
        log.warning(f"Sidecar de propriétaire non écrit pour {nom_fichier} : {e}")
    finally:
        os.close(fd)
    return True


def _supprimer_proprietaire(cfg: ConfigInbox, nom_fichier: str) -> None:
    _chemin_proprietaire(cfg, nom_fichier).unlink(missing_ok=True)


def _proprietaire_vivant(cfg: ConfigInbox, nom_fichier: str) -> bool:
    """Faux si le sidecar est absent/illisible/invalide — un claim sans
    propriétaire identifiable ne doit jamais bloquer indéfiniment une
    reprise (voir recuperer_fichiers_en_cours_orphelins)."""
    try:
        pid = int(_chemin_proprietaire(cfg, nom_fichier).read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        return False
    return _pid_vivant(pid)


def _reclamer_fichier(cfg: ConfigInbox, chemin: Path) -> Path | None:
    """Déplace `chemin` (dans issues_inbox/) vers issues_inbox/en_cours/ sous
    son nom INCHANGÉ. Retourne le nouveau chemin si la réclamation réussit,
    None si le nom est déjà occupé dans en_cours/ (réclamé par ailleurs —
    `recuperer_fichiers_en_cours_orphelins`, appelée en tête de chaque cycle
    par traiter_dossier, libère déjà les claims orphelins avant d'en arriver
    là) : dans ce cas `chemin` reste INTACT dans issues_inbox/, retenté au
    prochain cycle — jamais d'écrasement, sur aucune des deux plateformes
    (`cible.exists()` vérifié explicitement, plutôt que de compter sur le
    comportement de `os.rename` qui diverge entre POSIX — écrase
    silencieusement une cible existante — et Windows — lève une exception).

    Marqueur de propriétaire écrit AVANT le renommage (issue #972) : avec
    l'ordre inverse (renommage puis marqueur), un second traitement appelant
    `recuperer_fichiers_en_cours_orphelins` juste après le renommage pouvait
    voir le fichier déjà dans en_cours/ mais son sidecar `.proprietaires/
    *.pid` pas encore écrit — `_proprietaire_vivant` renvoie alors False
    (sidecar absent traité comme propriétaire mort, voir sa docstring), et le
    fichier était repris à tort comme orphelin pendant que cette instance le
    traitait encore. En écrivant le marqueur avant que le fichier soit
    seulement visible dans en_cours/ (renommage atomique), aucune fenêtre
    n'existe plus où le fichier y est présent sans marqueur lisible.

    Création du marqueur EXCLUSIVE (issue #974) : si deux traitements visent
    le même `chemin.name` au même instant, un seul des deux appels à
    `_ecrire_proprietaire` peut réussir — celui qui échoue renonce ICI,
    avant même de toucher au fichier, plutôt que d'écrire un marqueur
    partagé que l'autre pourrait ensuite supprimer par erreur (voir la
    docstring de `_ecrire_proprietaire`). Un échec du renommage après la
    création réussie du marqueur (nom disparu entre-temps, erreur disque)
    retire UNIQUEMENT le marqueur que CET appel vient de créer avant de
    renoncer — jamais celui d'un autre, puisque la création exclusive
    garantit qu'aucun autre appel n'a pu réussir pour ce même nom tant que
    celui-ci le détient."""
    cfg.en_cours_dir.mkdir(parents=True, exist_ok=True)
    cible = cfg.en_cours_dir / chemin.name
    if cible.exists():
        return None
    if not _ecrire_proprietaire(cfg, cible.name):
        return None  # un autre traitement a gagné la course sur ce nom — renoncer sans rien toucher
    try:
        chemin.rename(cible)
    except OSError:
        _supprimer_proprietaire(cfg, cible.name)
        return None
    return cible


def recuperer_fichiers_en_cours_orphelins(cfg: ConfigInbox) -> int:
    """Reprise après arrêt brutal (issue #881) : un fichier resté dans
    issues_inbox/en_cours/ dont le propriétaire (sidecar .proprietaires/
    <nom>.pid) n'est plus un process vivant a survécu à un arrêt brutal
    (kill -9, coupure électrique) AVANT la fin de son traitement — remis dans
    issues_inbox/ (nom disponible via _chemin_disponible — jamais sous le
    même nom si une resoumission entre-temps l'occupe déjà) pour un
    traitement normal au prochain passage de CETTE MÊME boucle, juste après
    cet appel (voir traiter_dossier). Un fichier dont le propriétaire est
    encore vivant n'est JAMAIS touché ici : traitement légitimement en cours,
    que ce soit par cette instance (fenêtre normale entre la réclamation et
    la fin du traitement) ou — cas accidentel que ce mécanisme couvre aussi —
    par une autre. Retourne le nombre de fichiers récupérés (informatif,
    utilisé par les tests)."""
    if not cfg.en_cours_dir.is_dir():
        return 0
    nb = 0
    for chemin in list(cfg.en_cours_dir.iterdir()):
        if not chemin.is_file():
            continue
        if _proprietaire_vivant(cfg, chemin.name):
            continue
        cible = _chemin_disponible(cfg.inbox_dir, chemin.name)
        try:
            chemin.rename(cible)
        except OSError as e:
            log.warning(f"Reprise après arrêt brutal : déplacement de {chemin.name} impossible : {e}")
            continue
        _supprimer_proprietaire(cfg, chemin.name)
        nb += 1
        log.warning(f"Reprise après arrêt brutal (issue #881) : {chemin.name} (resté en cours "
                    f"sans propriétaire vivant) remis dans issues_inbox/ sous le nom {cible.name}.")
    return nb


# ─── Anti-doublon — créations en cours dans CETTE instance (issue #881) ────
# _issue_ouverte_meme_titre (import ci-dessus) interroge GitHub (`gh issue
# list`) : fiable pour une issue déjà créée, mais aveugle à une création que
# CETTE MÊME instance vient tout juste de lancer si `gh issue list` ne la
# voit pas encore (latence de propagation côté GitHub). Registre en mémoire,
# par dépôt, des titres dont la création est EN COURS dans ce process —
# vérifié EN PLUS de _issue_ouverte_meme_titre (jamais à sa place : ce
# registre ne couvre que la fenêtre de création elle-même, pas les issues
# déjà créées par le passé, voir _demarquer_creation_en_cours). Protège deux
# FICHIERS DISTINCTS partageant le même titre, traités l'un après l'autre
# (lot, ou deux fichiers séparés) voire concurremment par cette instance.
_titres_en_cours_creation: dict[str, set] = {}


def _marquer_creation_en_cours(depot: str, titre: str) -> None:
    _titres_en_cours_creation.setdefault(depot, set()).add(titre)


def _demarquer_creation_en_cours(depot: str, titre: str) -> None:
    """Retiré dès la FIN de la tentative de création (succès ou échec) —
    jamais conservé plus longtemps : une fois l'appel `gh issue create`
    terminé, soit l'issue existe réellement (une requête `gh issue list`
    ultérieure la verra, _issue_ouverte_meme_titre reprend le relais), soit
    il n'y a rien à protéger (échec, aucune issue créée). Conserver cette
    marque indéfiniment bloquerait à tort une recréation légitime du même
    titre après la fermeture de l'issue créée ici — hors de portée de ce
    registre, qui ne concerne que les créations EN COURS."""
    ensemble = _titres_en_cours_creation.get(depot)
    if ensemble:
        ensemble.discard(titre)


def _creation_en_cours(depot: str, titre: str) -> bool:
    return titre in _titres_en_cours_creation.get(depot, ())


def _traiter_bloc(cfg: ConfigInbox, contenu_bloc: str):
    """Traite UN bloc — fichier mono-issue entier, ou un des blocs d'un lot
    multi-issues (issue #508) : validation, anti-doublon, création via `gh`,
    démarrage auto du watcher CCL du projet concerné. Exactement le même
    traitement qu'avant l'ajout du multi-blocs, mais sans toucher au fichier
    source ni au log — laissé à l'appelant (mono-issue ou lot), qui décide
    différemment de la disposition finale du fichier selon le cas.

    Retourne (succes, titre, projet, texte, resultat_gh, labels, donnees_temps) :
    - échec (ou RELANCE, qui n'en crée aucune) → `texte` est le détail
      d'erreur (nom du fichier rejeté + ligne de log) ; `labels`/`donnees_temps`
      toujours None (rien n'a été créé, aucun événement creation_issue) ;
    - succès (création réelle) → `texte` est le(s) suffixe(s) optionnel(s)
      (« — TIMEOUT absent : défaut de 900s appliqué » et/ou « — watcher CCL
      démarré (pid N) », issue #752), à ajouter au titre dans la ligne de log ;
      `resultat_gh` est la sortie de `gh issue create` (URL), pour le seul log
      console ; `labels` (liste) et `donnees_temps` (dict, voir
      app.issues.donnees_temps_creation — issue #634 — enrichi de `modele`/
      `modele_defaut` depuis l'issue #640) sont l'enrichissement de
      l'événement SSE creation_issue, calculés ici pour éviter tout nouvel
      appel GitHub côté notification.
    """
    champs = extraire_champs(contenu_bloc)

    # RELANCE (issue #516) : détourne ce bloc vers une issue EXISTANTE avant
    # toute validation/anti-doublon de création — les deux chemins n'ont rien
    # en commun (cf. _traiter_relance).
    if champs["relance_brut"]:
        return _traiter_relance(cfg, champs)

    ok, detail, cfg_projet = valider(champs)
    if not ok:
        return False, champs["titre"], champs["projet"], detail, "", None, None

    # Anti-doublon (issue #491) : réutilise telle quelle la garde du formulaire
    # web (_issue_ouverte_meme_titre, app/issues.py — issue #189) pour refuser
    # une issue dont le titre correspond exactement à une issue déjà OUVERTE du
    # même dépôt. Best-effort par construction (cf. docstring de la fonction) :
    # si `gh issue list` échoue, elle retourne None et la création se poursuit.
    doublon = _issue_ouverte_meme_titre(cfg_projet, champs["titre"])
    if doublon is not None:
        return (False, champs["titre"], champs["projet"],
                f"doublon : une issue #{doublon} portant ce titre est déjà ouverte", "",
                None, None)

    # Complément en mémoire (issue #881) : voir le commentaire de
    # _titres_en_cours_creation plus haut — couvre la fenêtre où _creer_issue
    # est en train de créer CETTE MÊME issue (depuis cette même instance),
    # avant qu'une requête gh issue list ultérieure ne puisse la voir.
    if _creation_en_cours(cfg_projet.depot, champs["titre"]):
        return (False, champs["titre"], champs["projet"],
                "doublon : une création est déjà en cours pour ce titre dans cette même instance",
                "", None, None)

    labels = construire_labels(champs)
    body, info_timeout = construire_body(champs, cfg_projet)
    _marquer_creation_en_cours(cfg_projet.depot, champs["titre"])
    try:
        succes, resultat, labels_omis = _creer_issue(cfg, cfg_projet, champs["titre"], labels, body)
    finally:
        _demarquer_creation_en_cours(cfg_projet.depot, champs["titre"])
    if not succes:
        return (False, champs["titre"], champs["projet"],
                f"gh issue create a échoué : {resultat}", "", None, None)

    # Ajout immédiat à la liste surveillée par le poller de notifications
    # (issue #624), pour les issues for-windows : sans ce POST, l'issue ne
    # serait détectée qu'au prochain démarrage de new_issue.py.
    if "for-windows" in labels.split(","):
        numero_cree = numero_depuis_url(resultat)
        if numero_cree is not None:
            _notifier_issue_a_surveiller(cfg_projet.depot, numero_cree, labels)

    # Démarrage auto du watcher CCL du projet concerné (issue #486) — sans quoi
    # l'issue fraîchement créée resterait en attente indéfiniment si Alain
    # n'a pas déjà lancé ce watcher depuis le panneau Infrastructure. Réutilise
    # redemarrer_si_eteint() de app/watchers.py (issue #600, mêmes modalités
    # que le bouton « Lancer ») : ne fait rien si le watcher tourne déjà (pas
    # question d'interrompre un traitement d'issue potentiellement en cours
    # sur ce projet), le démarre sinon.
    #
    # Garde sur les labels (issue #711, étape D du retrofit CCW) : for-linux
    # inchangé (comportement ci-dessus, issue #486) ; for-windows démarre à la
    # place le service CCW délégué (PC fixe, SSH) via
    # demarrer_service_ccw_arriere_plan (issue #709, étape C) — symétrique du
    # chemin déjà en place dans app.issues.envoyer() pour le formulaire web.
    # Non bloquant (thread démon) et n'échoue jamais : un hôte SSH non
    # configuré ou un projet sans service CCW sont ignorés silencieusement
    # (journal de app.ccw seul) — jamais de rejet du fichier déposé.
    # Signalement du défaut TIMEOUT appliqué faute de ligne dans le fichier
    # déposé (issue #752, §4) — préfixe la ligne de log (OK) avant tout autre
    # suffixe (démarrage watcher/CCW), concaténés par l'appelant (titre + texte).
    suffixe = f" — {info_timeout}" if info_timeout else ""
    # Trace visible (issue #786, point 2) d'un label de CONFORT omis faute
    # d'exister sur le dépôt : log.warning seul (déjà émis dans _creer_issue)
    # ne remonte pas jusqu'à logs/issues_inbox.log, lu par l'onglet web
    # (app.issues_inbox.etat_inbox) — sans ce suffixe, le retrait restait
    # invisible hors du journal watcher_issues_inbox, jamais consulté.
    if labels_omis:
        suffixe += f" — label(s) absent(s) du dépôt omis : {', '.join(labels_omis)}"
    if "for-linux" in labels.split(","):
        demarre, pid, _trace = redemarrer_si_eteint(cfg_projet)
        if demarre:
            suffixe += f" — watcher CCL démarré (pid {pid})"
            log.info(f"Watcher CCL démarré pour le projet « {champs['projet']} » (pid {pid}).")
    elif "for-windows" in labels.split(","):
        log.info(f"Démarrage CCW à la demande tenté pour « {champs['projet']} » "
                 f"(issue for-windows créée depuis issues_inbox/).")
        demarrer_service_ccw_arriere_plan(cfg_projet.nom)

    # Enrichissement de l'événement SSE creation_issue (issue #634) : mêmes
    # données que /issues-en-attente calculerait pour cette issue, à partir de
    # ce qui est déjà connu ici (labels tout juste posés, body tout juste
    # construit) — aucun appel GitHub de plus. Modèle effectif/défaut (issue
    # #640) ajoutés à la même volée, mêmes primitives que /issues-en-attente
    # (issue #638) — sans quoi le badge « modèle forcé » restait absent d'une
    # issue créée via issues_inbox jusqu'au prochain rechargement complet.
    donnees_temps = donnees_temps_creation(cfg_projet, champs["titre"], body, labels.split(","))
    donnees_temps["modele"] = extraire_modele_entete(body)
    donnees_temps["modele_defaut"] = modele_defaut_projet(cfg_projet)
    return True, champs["titre"], champs["projet"], suffixe, resultat, labels.split(","), donnees_temps


def _traiter_lot(cfg: ConfigInbox, chemin: Path, blocs_a_traiter: list) -> None:
    """Traite un fichier multi-blocs (issue #508) : chaque bloc est traité
    séquentiellement par `_traiter_bloc` — JAMAIS en parallèle, cohérent avec
    `envoyerLot` côté formulaire web (pas de conflit `gh`). Chaque résultat
    (succès ou échec) est journalisé individuellement, une ligne par bloc. Le
    fichier n'est supprimé qu'une fois tous les blocs traités : normalement si
    au moins un bloc a réussi (un échec partiel ne doit pas re-proposer
    indéfiniment les blocs déjà réussis au prochain cycle) ; déplacé vers
    `rejected/` seulement si TOUS ont échoué.

    `blocs_a_traiter` : liste de `(bloc, item_a_remplacer)` — `item_a_remplacer`
    (issue #820) est le `Path` d'un élément d'en_attente/ à supprimer UNIQUEMENT
    si CE bloc crée réellement une issue (resultat_gh non vide — jamais pour
    une RELANCE, qui réussit sans rien créer), ou None si ce bloc n'a aucun
    élément correspondant à remplacer."""
    nb_total = len(blocs_a_traiter)
    nb_ok = 0
    for i, (bloc, item_a_remplacer) in enumerate(blocs_a_traiter, start=1):
        succes, titre, projet, texte, resultat_gh, labels_creation, donnees_temps = _traiter_bloc(cfg, bloc)
        if succes:
            nb_ok += 1
            if item_a_remplacer is not None and resultat_gh:
                _supprimer_item_en_attente_remplace(cfg, item_a_remplacer, titre, projet)
            _ecrire_ligne_log(cfg, projet, "OK", titre + texte)
            log.info(f"Lot {chemin.name} [{i}/{nb_total}] créée : {titre} → {resultat_gh}")
            # SSE creation_issue (issue #631) : jamais pour un bloc RELANCE
            # (resultat_gh vide dans ce cas, cf. _traiter_relance — aucune
            # issue n'est créée), voir numero_depuis_url. Enrichi (issue #634)
            # des labels/données de temps calculés par _traiter_bloc.
            numero = numero_depuis_url(resultat_gh)
            if numero is not None:
                _notifier_creation_issue(projet, numero, titre, fichier=chemin.name,
                                          labels=labels_creation, timing=donnees_temps)
        else:
            _ecrire_ligne_log(cfg, projet or "(unknown)", "REJECTED",
                               f"{titre} — {texte}" if titre else texte)
            log.warning(f"Lot {chemin.name} [{i}/{nb_total}] rejeté : "
                        f"{titre or '(sans titre)'} — {texte}")
            _notifier_fichier_refuse(chemin.name, titre or None, texte)

    if nb_ok == 0:
        _deplacer_vers_rejected(cfg, chemin, f"lot : {nb_total} bloc(s) échoué(s)")
        return

    try:
        chemin.unlink()
    except OSError as e:
        log.warning(f"Lot traité ({nb_ok}/{nb_total} OK) mais suppression de "
                    f"{chemin.name} échouée : {e}")

    log.info(f"Lot {chemin.name} terminé : {nb_ok}/{nb_total} issue(s) créée(s).")


def traiter_fichier(cfg: ConfigInbox, chemin: Path) -> None:
    # SSE fichier_recu (issue #631) : émis dès la prise en charge, AVANT toute
    # validation de fond — le fichier peut malgré tout finir refusé, mais son
    # apparition dans l'interface doit être immédiate. EXCEPTIONS :
    # - issue #716 : un fichier (ou lot) ENTIÈREMENT mis en attente (champ
    #   ATTENTE, #713) ne doit produire aucune ligne « fichier reçu » dans
    #   Résultats — rien ne viendrait jamais la remplacer ni l'enlever
    #   puisqu'aucune issue n'est créée. L'émission est donc retardée après
    #   la détection ATTENTE ci-dessous (qui ne lit/découpe que le contenu,
    #   sans appel réseau), et sautée entièrement sur les chemins où tout
    #   finit en_attente/.
    # - issue #719 : même raisonnement pour un fichier (ou lot) dont tous les
    #   blocs restants sont des RELANCE (champ RELANCE, #516) — ce chemin ne
    #   crée jamais d'issue non plus (voir relance_demandee ci-dessous, et
    #   les deux points d'appel plus bas).
    if chemin.suffix.lower() != ".txt":
        _notifier_fichier_recu(chemin.name)
        _rejeter(cfg, chemin, "", "", "extension invalide : attendu .txt")
        return

    try:
        contenu = chemin.read_text(encoding="utf-8")
    except OSError as e:
        _notifier_fichier_recu(chemin.name)
        _rejeter(cfg, chemin, "", "", f"lecture impossible : {e}")
        return

    # Lot multi-issues (issue #508) : ≥ 2 blocs « #Titre: » dans le fichier —
    # même seuil que enModeLot() côté formulaire web. En-dessous (0 ou 1), le
    # fichier reste traité comme avant sur son contenu ENTIER (pas sur un
    # bloc découpé), pour ne pas casser la convention mono-issue existante
    # (en-tête possiblement placé AVANT #Titre:, cf. decouper_corps_en_blocs).
    blocs = decouper_corps_en_blocs(contenu)
    if len(blocs) >= 2:
        # Champ ATTENTE (issue #713) : AVANT tout traitement du lot, chaque
        # bloc concerné est écrit à part dans en_attente/ — rien ne doit
        # pouvoir se perdre si le reste du lot échoue ensuite (cf. le cas
        # limite documenté plus bas). Un bloc dont l'écriture en attente
        # échouerait (disque plein, permissions...) retombe sur le
        # traitement normal plutôt que d'être perdu silencieusement.
        #
        # Snapshot AVANT la boucle (issue #854) : _item_en_attente_correspondant
        # relit le contenu LIVE de en_attente/, qui reçoit justement un
        # nouveau fichier à chaque itération ci-dessous. Sans ce snapshot, un
        # bloc du lot partageant le même #Titre: ET le même PROJET qu'un bloc
        # FRÈRE déjà écrit par une itération précédente de CETTE MÊME boucle
        # serait pris pour une correspondance et le remplacerait (§3.16/#820)
        # au lieu de devenir sa propre ligne — deux blocs distincts du lot
        # fusionneraient alors en une seule entrée dans l'onglet « En
        # attente ». Le remplacement §3.16 ne doit viser qu'un élément
        # DÉJÀ présent avant ce dépôt, jamais un frère du même lot.
        items_preexistants = (
            {p for p in cfg.en_attente_dir.iterdir() if p.is_file()}
            if cfg.en_attente_dir.is_dir() else set()
        )
        blocs_a_traiter = []
        for i, bloc in enumerate(blocs, start=1):
            titre_bloc, projet_bloc, condition = _identifier_bloc(bloc)
            item_correspondant = _item_en_attente_correspondant(cfg, titre_bloc, projet_bloc)
            if item_correspondant is not None and item_correspondant not in items_preexistants:
                item_correspondant = None

            # Remplacement d'un élément en attente (issue #820) : vérifié EN
            # PREMIER, avant la mise en attente habituelle ci-dessous — même
            # titre ET même projet qu'un élément déjà présent dans en_attente/.
            if item_correspondant is not None and condition:
                _remplacer_item_en_attente(cfg, item_correspondant, bloc, titre_bloc, projet_bloc)
                continue

            if item_correspondant is None and condition:
                if _ecrire_bloc_en_attente(cfg, chemin, i, bloc, condition) is not None:
                    continue
                # échec d'écriture (disque plein...) : retombe sur le
                # traitement normal ci-dessous plutôt que d'être perdu.

            # Bloc normal, ou bloc correspondant à un élément en attente mais
            # SANS ATTENTE (Alain veut le lancer maintenant) : circuit normal
            # de création — l'ancien élément n'est supprimé qu'après un succès
            # RÉEL (voir _traiter_lot, issue #820), jamais avant.
            blocs_a_traiter.append((bloc, item_correspondant))

        if not blocs_a_traiter:
            # Lot ENTIÈREMENT mis en attente (issue #716) : aucune ligne
            # « fichier reçu » — _notifier_fichier_recu n'a jamais été
            # appelé pour ce fichier, rien ne doit la remplacer/l'enlever
            # puisqu'aucune issue n'est créée. Seul le badge de l'onglet
            # « En attente » signale son arrivée.
            try:
                chemin.unlink()
            except OSError as e:
                log.warning(f"Lot entièrement mis en attente mais suppression "
                            f"de {chemin.name} échouée : {e}")
            return

        # Lot mixte : au moins un bloc rejoint le circuit normal (création ou
        # refus) — la ligne « fichier reçu » apparaît donc bien, comme avant
        # #716 (elle sera remplacée par la première issue créée, cf.
        # resultats.js). EXCEPTION (issue #719) : si TOUS les blocs restants
        # sont des RELANCE, aucun ne créera jamais d'issue (même raisonnement
        # que #716 ci-dessus, via relance_demandee) — la ligne est sautée ;
        # un bloc RELANCE refusé garde sa propre ligne fichier_refuse (émise
        # par _traiter_lot plus bas), inchangé.
        if not all(relance_demandee(bloc) for bloc, _ in blocs_a_traiter):
            _notifier_fichier_recu(chemin.name)

        # Cas limite : si TOUS les blocs restants (non mis en attente)
        # échouent ensuite, _traiter_lot déplace le fichier D'ORIGINE entier
        # vers rejected/ (comportement #508 inchangé) — qui contient alors
        # AUSSI les blocs déjà mis en attente ci-dessus. Doublon sans
        # conséquence : ces blocs existent déjà, intacts, dans en_attente/ ;
        # le fichier rejeté n'est qu'une copie figée de l'état d'origine,
        # jamais retraité automatiquement (§3.2 du DOC).
        _traiter_lot(cfg, chemin, blocs_a_traiter)
        return

    # Remplacement d'un élément en attente (issue #820) : vérifié EN PREMIER,
    # avant toute autre validation (y compris la mise en attente habituelle
    # ci-dessous) — même #Titre: ET même PROJET qu'un élément déjà présent
    # dans en_attente/ (anti-doublon GitHub inchangé, il reste réservé au
    # circuit de création normal, plus bas).
    titre_mono, projet_mono, condition = _identifier_bloc(contenu)
    item_correspondant = _item_en_attente_correspondant(cfg, titre_mono, projet_mono)

    if item_correspondant is not None and condition:
        # Le nouveau fichier porte lui-même une condition ATTENTE : elle
        # devient celle de l'élément, qui reste en attente (contenu remplacé,
        # place conservée).
        _remplacer_item_en_attente(cfg, item_correspondant, contenu, titre_mono, projet_mono)
        try:
            chemin.unlink()
        except OSError as e:
            log.warning(f"Remplacement effectué mais suppression de {chemin.name} échouée : {e}")
        return

    # Champ ATTENTE (issue #713) : fichier mono-issue entier mis de côté tel
    # quel, sans validation ni création — voir _mettre_fichier_en_attente.
    # Aucune ligne « fichier reçu » dans ce cas (issue #716) : _notifier_
    # fichier_recu n'est appelé que plus bas, sur le seul circuit normal.
    if item_correspondant is None and condition:
        _mettre_fichier_en_attente(cfg, chemin, contenu, condition)
        return

    # Bloc normal, ou correspondant à un élément en attente mais SANS
    # ATTENTE : Alain veut le lancer maintenant — circuit normal de création
    # ci-dessous ; l'ancien élément n'est supprimé qu'après un succès RÉEL
    # (jamais avant un rejet, issue #820).

    # Champ RELANCE (issue #719) : un bloc RELANCE ne crée jamais d'issue
    # (donc jamais de creation_issue, cf. _traiter_relance) — en cas de
    # succès, rien ne remplacerait/n'enlèverait alors une ligne « fichier
    # reçu » émise pour lui ; elle resterait affichée indéfiniment, comme la
    # ligne ATTENTE corrigée par #716. Une RELANCE refusée garde sa propre
    # ligne fichier_refuse (émise par _rejeter ci-dessous), inchangé.
    if not relance_demandee(contenu):
        _notifier_fichier_recu(chemin.name)
    succes, titre, projet, texte, resultat_gh, labels_creation, donnees_temps = _traiter_bloc(cfg, contenu)
    if not succes:
        _rejeter(cfg, chemin, titre, projet, texte)
        return

    try:
        chemin.unlink()
    except OSError as e:
        log.warning(f"Issue créée ({resultat_gh}) mais suppression de {chemin.name} échouée : {e}")

    if item_correspondant is not None and resultat_gh:
        _supprimer_item_en_attente_remplace(cfg, item_correspondant, titre, projet)

    _ecrire_ligne_log(cfg, projet, "OK", titre + texte)
    log.info(f"Créée : {chemin.name} → {resultat_gh}")
    # SSE creation_issue (issue #631) : jamais pour un bloc RELANCE
    # (resultat_gh vide dans ce cas, cf. _traiter_relance). Enrichi (issue
    # #634) des labels/données de temps calculés par _traiter_bloc.
    numero = numero_depuis_url(resultat_gh)
    if numero is not None:
        _notifier_creation_issue(projet, numero, titre, fichier=chemin.name,
                                  labels=labels_creation, timing=donnees_temps)


def traiter_dossier(cfg: ConfigInbox) -> None:
    if not cfg.inbox_dir.is_dir():
        return
    # Reprise après arrêt brutal (issue #881) : AVANT tout nouveau claim, pour
    # libérer les noms orphelins de en_cours/ — sinon une resoumission sous le
    # même nom qu'un orphelin pourrait rester bloquée jusqu'au cycle suivant
    # (_reclamer_fichier refuse déjà d'écraser un nom occupé, cf. sa docstring).
    recuperer_fichiers_en_cours_orphelins(cfg)
    for chemin in sorted(cfg.inbox_dir.glob("*")):
        if chemin == cfg.rejected_dir:
            continue
        if not chemin.is_file() or not _fichier_pret(chemin):
            continue
        # Réclamation atomique (issue #881) : seule l'instance dont ce
        # déplacement réussit poursuit — None = réclamé par ailleurs (ou nom
        # provisoirement occupé), retenté au prochain cycle, fichier intact.
        chemin_reclame = _reclamer_fichier(cfg, chemin)
        if chemin_reclame is None:
            continue
        try:
            traiter_fichier(cfg, chemin_reclame)
        except Exception as e:
            log.error(f"Erreur inattendue en traitant {chemin_reclame.name} : {e}")
            # Remis dans issues_inbox/ pour un nouvel essai au prochain cycle —
            # comportement inchangé par rapport à avant la réclamation atomique
            # (le fichier restait alors sur place dans issues_inbox/ après une
            # exception), plutôt que de le laisser bloqué dans en_cours/.
            try:
                chemin_reclame.rename(_chemin_disponible(cfg.inbox_dir, chemin_reclame.name))
            except OSError as e2:
                log.error(f"Remise en file de {chemin_reclame.name} après erreur impossible : {e2}")
        finally:
            _supprimer_proprietaire(cfg, chemin_reclame.name)


# ─── Boucle principale ──────────────────────────────────────────────────────

def configurer_logs() -> None:
    # Ce watcher n'écrit QUE sur stdout (pas de fichier applicatif propre,
    # voir en-tête du module) — sous le superviseur de session Windows
    # (surveiller_processus_session.ps1), ce stdout est redirigé vers
    # watcher_issues_inbox-session.log. Sans ce forçage, une ligne de log
    # contenant une flèche/un symbole (ex. "Créée : ... → ..." plus bas, ou
    # "⏻ Auto-extinction") fait planter StreamHandler.emit() avec une
    # UnicodeEncodeError dès la console cp1252 par défaut de Windows (issue
    # #875, même famille que #698 pour watcher.py). Inoffensif sous Linux.
    forcer_utf8(sys.stdout)
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(message)s",
        handlers=[logging.StreamHandler(sys.stdout)],
    )


def boucle(cfg: ConfigInbox, once: bool = False, duree_min: int = 0) -> None:
    cfg.inbox_dir.mkdir(parents=True, exist_ok=True)
    cfg.rejected_dir.mkdir(parents=True, exist_ok=True)
    log.info(f"watcher_issues_inbox démarré — {cfg.inbox_dir} "
              f"(intervalle {cfg.polling_interval}s, log max {cfg.max_log_lines} lignes)")

    # Auto-extinction interne sur une durée fixe (issue #485), même principe
    # que l'auto-extinction par inactivité de watcher.py (§20 du DOC) : à
    # l'écoulement du délai, arrêt propre (sys.exit(0)) et suppression du
    # fichier PID (+ échéance) pour que l'interface ne montre pas un PID
    # orphelin. Horloge MONOTONE (comme watcher.py) : insensible à un
    # changement d'heure système pendant que le watcher tourne.
    if duree_min > 0:
        log.info(f"Auto-extinction activée : arrêt après {duree_min} min (issue #485).")
        echeance_monotone = time.monotonic() + duree_min * 60
    else:
        log.info("Auto-extinction désactivée (durée non fixée) — watcher permanent.")
        echeance_monotone = None

    while True:
        traiter_dossier(cfg)
        purger_motifs_orphelins(cfg)
        if once:
            return
        if echeance_monotone is not None and time.monotonic() >= echeance_monotone:
            log.info(f"⏻ Auto-extinction : durée de {duree_min} min écoulée — "
                      f"arrêt propre du watcher.")
            CHEMIN_PID.unlink(missing_ok=True)
            CHEMIN_ECHEANCE.unlink(missing_ok=True)
            sys.exit(0)
        time.sleep(cfg.polling_interval)


def main() -> None:
    parser = argparse.ArgumentParser(description="Watcher issues_inbox — bridge_agent (issue #483)")
    parser.add_argument("--config", default=str(DEFAUT_CHEMIN_CONFIG),
                        help="Chemin du .conf (optionnel — défauts sensés sinon)")
    parser.add_argument("--once", action="store_true",
                        help="Un seul cycle de traitement puis quitte (tests)")
    parser.add_argument("--duree-min", type=int, default=0,
                        help="Auto-extinction après ce délai en minutes (0/absent = désactivé, tourne indéfiniment ; issue #485)")
    parser.add_argument("--attendre-si-occupe", action="store_true",
                        help="Si le verrou d'instance unique est déjà tenu, attendre en veille "
                             "(nouvelle tentative toutes les quelques secondes) au lieu de "
                             "quitter immédiatement — pour la tâche planifiée Windows, afin "
                             "qu'elle prenne le relais dès que l'instance lancée par "
                             "l'interface s'arrête (issue #883). Comportement par défaut "
                             "(absent) inchangé : arrêt immédiat (#881).")
    args = parser.parse_args()

    configurer_logs()

    # Instance unique (issue #881) : AVANT toute autre chose — un second
    # lancement (tâche planifiée Windows démarrée en parallèle du lancement
    # par new_issue.py, double-clic manuel, etc.) s'arrête ici proprement,
    # sans jamais ouvrir issues_inbox/ ni traiter quoi que ce soit. sys.exit(0)
    # (arrêt « propre ») plutôt qu'un code d'erreur : un superviseur qui ne
    # redémarre que sur arrêt INATTENDU (ex. surveiller_processus_session.ps1,
    # codes 0/42) ne doit pas boucler à relancer un process qui se refuse
    # légitimement — voir docstring de module pour le détail complet.
    #
    # --attendre-si-occupe (issue #883) : plutôt que de quitter, se met en
    # veille et retente — voir attendre_prise_de_relais(). Comportement par
    # défaut (flag absent) STRICTEMENT inchangé par rapport à #881 : seule la
    # tâche planifiée Windows (installer_demarrage_session.ps1) passe ce
    # flag ; le lancement par l'interface (app.issues_inbox.
    # demarrer_watcher_inbox) et le cas Linux à instance unique (aucun appel
    # concurrent, systemd ne lance jamais ce script) gardent l'arrêt immédiat.
    verrou_instance = acquerir_verrou_instance_unique()
    if verrou_instance is None:
        if not args.attendre_si_occupe:
            log.warning(f"Une autre instance de watcher_issues_inbox.py est déjà active "
                        f"(verrou {CHEMIN_VERROU_INSTANCE} détenu par un autre process) — "
                        f"arrêt immédiat de CETTE instance, aucun fichier ne sera traité "
                        f"par elle (issue #881).")
            sys.exit(0)
        verrou_instance = attendre_prise_de_relais()

    # Publication du PID par CE script lui-même (issue #881) — voir le
    # commentaire de CHEMIN_PID plus haut : seul le process qui a réellement
    # gagné le verrou ci-dessus la publie, jamais un second lancement refusé.
    CHEMIN_PID.parent.mkdir(parents=True, exist_ok=True)
    CHEMIN_PID.write_text(str(os.getpid()))

    cfg = charger_config_inbox(Path(args.config))
    boucle(cfg, once=args.once, duree_min=args.duree_min)


if __name__ == "__main__":
    main()
