#!/usr/bin/env python3
"""
watcher.py — Bridge inter-agents (multi-projets)
Surveille les GitHub Issues labelisées 'for-linux' d'un dépôt et les délègue à
Claude Code. Chaque projet est décrit par un fichier de config (--config).

Usage :
    python3 watcher.py --config configs/bridge_agent.conf
    python3 watcher.py --config configs/bridge_agent.conf --dry-run
    python3 watcher.py --config configs/bridge_agent.conf --interval 30

Lancement de plusieurs projets en parallèle :
    python3 watcher.py --config configs/bridge_agent.conf &
    python3 watcher.py --config configs/alchess.conf &
"""

import subprocess
import json
import time
import logging
import argparse
import sys
import os
import glob
import re
import hashlib
import tempfile
import platform
import signal
import shutil
import threading
import ctypes
import ctypes.wintypes
import base64
import binascii
import unicodedata
import shlex
import socket
# Verrouillage système cross-plateforme (issue #908, verrou d'instance unique
# par projet — voir acquerir_verrou_processus/DOSSIER_VERROUS plus bas) : même
# précaution que scripts/watcher_issues_inbox.py (issue #881) — fcntl n'existe
# que sous POSIX, msvcrt que sous Windows, jamais les deux à la fois.
try:
    import fcntl
except ImportError:
    fcntl = None
try:
    import msvcrt
except ImportError:
    msvcrt = None
from logging.handlers import RotatingFileHandler
from dataclasses import dataclass, field
from pathlib import Path
from datetime import datetime, timezone

# Canaux de notification factorisés (issue #187) : partagés avec new_issue.py
# via notifications.py, à la racine du projet. watcher.py tourne toujours avec
# WorkingDirectory = racine du dépôt (voir systemd/watcher@.service), donc
# l'import direct fonctionne. Les enveloppes bip()/notifier*() ci-dessous
# délèguent à ce module en passant les valeurs du CFG courant.
import notifications
# Identifiant GitHub autorisé et autres valeurs propres à l'installation en
# cours (issue #859) — plus de compte codé en dur ici, voir identite.py.
import identite
# Labels GitHub requis par le bridge (LABELS, creer_labels) — module dédié
# plutôt qu'un import de nouveau_projet.py, qui importe regenerer_tableaux_
# projets, qui importe lui-même `from watcher import lire_conf` : un cycle
# (issue #816, voir labels_github.py).
from labels_github import creer_labels as _creer_labels_gh
# État partagé du quota GraphQL (issue #615) : rafraîchi après chaque appel gh
# SIGNIFICATIF (fermer_issue ci-dessous), lu par la route Flask /rate-limit.
import etat_rate_limit
# Trace des actions légitimes sur configs/*.conf faites depuis new_issue.py
# (issue #724) : consultée en LECTURE SEULE par le garde-fou #318 ci-dessous
# (_restaurer_configs_modifies) — ce module n'appelle jamais sa fonction
# d'écriture, réservée à nouveau_projet.py/supprimer_projet.py/app/projets.py.
import etat_configs_legitimes
# Droits 600 sur configs/*.conf / identite_locale.conf (issue #967, suite au
# premier audit #113 de Diagnostique_Programme) : voir permissions_conf.py.
import permissions_conf

# ─── Emplacements fixes (relatifs au script, PAS au cwd du projet) ─────────────
# Les journaux vivent à côté du watcher, quel que soit le projet piloté. Ils ne
# doivent surtout pas atterrir dans le répertoire de travail du projet (il change).
DOSSIER_SCRIPT = Path(__file__).resolve().parent
DOSSIER_LOGS   = DOSSIER_SCRIPT / "logs"

# Script bip PARTAGÉ (issue #630) : chemin utilisé par bip()/notifier()
# ci-dessous QUEL QUE SOIT `SCRIPT_BIP` du `.conf` — réglage par projet
# abandonné au profit du choix par issue (voir traitement_fin.py::son_a_jouer).
SCRIPT_BIP_PARTAGE = DOSSIER_SCRIPT / "scripts" / "traitement_fin.py"

# Code de sortie dédié à l'auto-extinction pour inactivité (issues #199/#200,
# service systemd #596). Distinct de 0 (arrêt normal/interruption manuelle,
# `sys.exit(0)` sur `KeyboardInterrupt`) pour que `systemd/watcher@.service`
# puisse le déclarer en `SuccessExitStatus` sous `Restart=on-failure` : un
# watcher qui s'éteint proprement pour inactivité n'est alors PAS relancé,
# alors qu'un crash (tout autre code de sortie non nul, ou terminaison par
# signal) l'est.
EXIT_INACTIVITE = 42

# Code de sortie dédié au refus de démarrage pour cause de verrou de
# processus déjà tenu par un autre watcher du MÊME projet (issue #908, voir
# acquerir_verrou_processus plus bas). Même logique que EXIT_INACTIVITE
# ci-dessus : distinct de 0 pour rester identifiable dans les journaux/codes
# de sortie, et déclaré dans `SuccessExitStatus` de `systemd/watcher@.service`
# pour qu'un watcher ainsi refusé — lancé par erreur en double, via l'unité
# systemd ou l'interface, peu importe lequel des deux arrive en second — ne
# déclenche PAS la boucle de redémarrage de `Restart=on-failure` : ce n'est
# pas un crash, c'est le fonctionnement voulu (un seul watcher actif par
# projet, quel que soit qui l'a lancé).
EXIT_VERROU_DEJA_PRIS = 43

# Bootstrap automatique d'un service CCW dédié (issue #556, 2/3, champ
# d'en-tête CREATION — voir plus bas et BRIDGE_AGENT_DOC.md §16). Scripts
# PowerShell déjà en place (issue #170/#173/#174) : watcher.py les APPELLE,
# il ne réimplémente rien. DOSSIER_SCRIPT pointe TOUJOURS vers le clone
# Bridge_Agent (un seul watcher.py partagé par tous les services CCW, cf.
# §16 du DOC) : ce chemin résout correctement quel que soit le projet piloté
# par CETTE instance.
DOSSIER_PROVISIONING_WINDOWS = DOSSIER_SCRIPT / "provisioning" / "windows"
# Clé privée de bootstrap (issue #554) : dossier FRÈRE de Bridge_Agent
# (généré par provisionner.ps1 dans <RepCCW>\cles_bootstrap, jamais dans un
# clone git). DOSSIER_SCRIPT.parent == RepCCW, quel que soit son nom réel.
CHEMIN_CLE_PRIVEE_BOOTSTRAP = DOSSIER_SCRIPT.parent / "cles_bootstrap" / "bootstrap_privee.pem"
# Installation manuelle d'OpenSSL sur CCW (point d'attention #557, repris ici
# faute d'avoir #558 déjà mergé) : PAS sur le PATH par défaut, distincte de
# l'openssl embarqué par Git pour Windows utilisé par provisionner.ps1 pour
# la GÉNÉRATION de la paire de clés (Resoudre-OpenSSL côté PowerShell).
CHEMIN_OPENSSL_WIN64 = Path(r"C:\Program Files\OpenSSL-Win64\bin\openssl.exe")
TIMEOUT_CREATION_CLONE    = 600  # ajouter_projet_ccw.ps1 : clone git, potentiellement long
TIMEOUT_CREATION_FINALISE = 60   # finaliser_projet_ccw_auto.ps1 : pas de réseau (NSSM + tokens)

# scripts/traitement_fin.py (issue #352) : notifier_fin_issue()/notifier_debut_
# issue() (#515) y sont importées directement (pas via subprocess comme le bip)
# pour pouvoir les déclencher à chaque fin/début d'issue indépendamment des
# labels notif_* — voir notifier_fin_sse/notifier_debut_sse ci-dessous.
# scripts/ n'est pas un package : on l'ajoute au sys.path.
sys.path.insert(0, str(DOSSIER_SCRIPT / "scripts"))
import traitement_fin
from utils import ecrire_json_atomique as _ecrire_json_atomique

# Consignes injectées dans le PROMPT donné à CCL (architecture à trois couches,
# issues #209 puis #211). Vivent à côté du watcher (racine du dépôt), PAS dans le
# rep_travail du projet piloté : elles sont communes à tous les projets. Trois
# couches, de la plus générale à la plus spécifique (§12.1 de BRIDGE_AGENT_DOC.md) :
#   - consignes/globales.md          : NON-optionnel, injecté pour TOUTE issue
#                                       (rappels de sécurité transversaux) ;
#   - consignes/type_<type>.md       : optionnel, selon le TYPE déduit de l'issue
#                                       (ex. type_chef.md) ;
#   - consignes/projet_<projet>.md   : optionnel, selon le projet piloté.
# Depuis #211 l'injection se fait dans le prompt CCL (via lancer_claude), et NON
# plus dans le corps de l'issue GitHub : couverture universelle quel que soit le
# chemin de création (formulaire web, `gh issue create` d'un chef, création
# manuelle GitHub) — même modèle que FICHIER_CONTEXTE/CONTEXTE.md.
DOSSIER_CONSIGNES = DOSSIER_SCRIPT / "consignes"

# Historique des durées réelles de traitement (issue #108) : un fichier commun,
# une entrée par issue fermée {projet, type, mode, duree, date}. Vit dans logs/
# (déjà gitignoré, cohérent avec les .conf) : donnée de télémétrie locale, pas de
# source à versionner. Lu par app/issues.py pour estimer la durée d'une issue en
# cours (médiane du même projet+type+mode).
FICHIER_HISTORIQUE = DOSSIER_LOGS / "historique_durees.json"

# Seuils de fiabilité de l'estimation (issue #108), exprimés en NOMBRE
# D'ÉCHANTILLONS de la catégorie précise (projet+type+mode) :
#   n < 5   → estimation incertaine (rouge)
#   5 ≤ n ≤ 15 → estimation correcte (noir)
#   n > 15  → estimation fiable (vert)
# Définis ICI (pas dans app/issues.py) depuis l'issue #845 : estimer_duree()
# vit désormais dans watcher.py (seule source, voir son docstring) pour que le
# watcher puisse figer, AU LANCEMENT d'une issue, l'EXACTE même estimation que
# celle affichée dans l'interface, sans dupliquer le calcul.
SEUIL_ESTIM_CORRECT = 5    # en dessous : « incertain » (rouge)
SEUIL_ESTIM_SUR     = 15   # au-dessus : « sûr » (vert) ; entre les deux : « correct » (noir)

# Traçabilité des écritures sur historique_durees.json / etat_timeout.json
# (issue #521) : une coupure nette de historique_durees.json (perte de données,
# 2026-09-07) n'avait laissé AUCUNE trace exploitable — fichier gitignoré comme
# tout logs/, donc ni diff ni commit ni horodatage pour dater ou expliquer
# l'événement après coup. Plutôt qu'une exception ciblée au .gitignore (le
# fichier grossit à chaque issue close, cf. scripts/archiver_historique.py —
# le suivre en git alourdirait chaque commit de sauvegarde CCL sans rapport
# avec la tâche en cours), un journal séparé append-only (JSON Lines), déjà
# couvert par le .gitignore existant de logs/ : une ligne par écriture
# significative, avec le nombre d'entrées/taille en octets AVANT et APRÈS.
# Une chute anormale (nb_avant très inférieur au nb_apres de la ligne
# précédente) devient visible et datable au moment où elle se produit, plutôt
# que constatée sans preuve après coup. Cf. _journaliser_ecriture.
FICHIER_JOURNAL_ECRITURES = DOSSIER_LOGS / "journal_ecritures_historique.jsonl"

# ─── Calibration automatique du TIMEOUT (issue #221) ───────────────────────────
# Deux fichiers d'état JSON, tous deux sous DOSSIER_LOGS (donc déjà gitignorés,
# et déjà PARTAGÉS entre tous les process watcher — DOSSIER_LOGS est fixe,
# relatif au script, pas au projet piloté, cf. commentaire en tête de fichier) :
#   - etat_timeout.json  : par combinaison (projet, TYPE, mode), l'EWMA de la
#     durée typique et de sa variabilité (issues réussies uniquement), plus le
#     multiplicateur de backoff (issues en timeout) — cf. maj_calibration_timeout.
#   - etat_ambiance.json : facteur d'ambiance F (F_reseau/F_local), EWMA à
#     demi-vie TEMPORELLE, GLOBAL à tous les projets — cf. _maj_ambiance.
# Formule (inspirée de l'algorithme RTO TCP, Jacobson/Karels), validée avec
# Alain :  TIMEOUT_suggéré = (duree_typique + k × variabilite) × F × backoff.
# Cette issue calcule et journalise TIMEOUT_suggéré à chaque clôture d'issue,
# mais NE modifie PAS le TIMEOUT réellement appliqué (celui de l'en-tête de
# l'issue reste seul décisif) — l'exposition/consultation est une 3e issue.
FICHIER_ETAT_TIMEOUT   = DOSSIER_LOGS / "etat_timeout.json"
FICHIER_ETAT_AMBIANCE  = DOSSIER_LOGS / "etat_ambiance.json"

K_VARIABILITE               = 3     # issue #475 : backtest sur 1070 observations (96% couverture, -20% de gaspillage vs K=4)
DEMI_VIE_ISSUES             = 15    # demi-vie de l'EWMA duree_typique/variabilite, EN NOMBRE D'ISSUES
ALPHA_EWMA_ISSUES           = 1 - 0.5 ** (1 / DEMI_VIE_ISSUES)
DEMI_VIE_AMBIANCE_HEURES    = 4.0   # demi-vie de l'EWMA F_reseau/F_local, TEMPORELLE (pas en nb d'issues)
SEUIL_SUCCES_RAPIDE         = 0.7   # succès compté « rapide » si duree_reelle < SEUIL × (duree_typique + k×variabilite)
                                     # — ancré sur le repère historique de la combinaison, PAS sur le TIMEOUT courant
                                     # (issue #590 : ce dernier inclut déjà le backoff, un backoff emballé rendrait
                                     # ce seuil inatteignable et empêcherait toute décroissance).
SUCCES_RAPIDES_POUR_RESET   = 3     # nb de succès rapides consécutifs pour réinitialiser le backoff
FACTEUR_BACKOFF             = 1.5   # multiplicateur appliqué à chaque timeout de la combinaison
# Plancher minimum du TIMEOUT_suggéré (secondes). Proposition à valider avec
# Alain : dans historique_durees.json actuel (546 issues réussies, aucun
# timeout encore enregistré au 2026-07-25), le 5e percentile des durées
# réelles est ~32s — 30s reste juste sous ce seuil, assez bas pour ne jamais
# gêner une issue légitimement courte, assez haut pour éviter qu'une suite de
# quelques échantillons atypiques (issues de 1-3s, probablement des échecs
# immédiats) ne fasse suggérer un TIMEOUT dérisoire pour une combinaison encore
# peu observée.
TIMEOUT_SUGGERE_PLANCHER    = 30
# Plafond absolu du TIMEOUT_suggéré (secondes), appliqué en DERNIER sur le
# résultat final du calcul (filet de sécurité, issue #590). Constaté sur
# relecture_bridge|normal|write|normal : un backoff resté emballé (succès
# rapide jamais atteignable, cf. SEUIL_SUCCES_RAPIDE ci-dessus) a produit un
# TIMEOUT_suggéré ~2 062 012s (~23 jours). Même après le correctif d'ancrage
# sur duree_typique, ce plafond reste une seconde ligne de défense contre tout
# scénario non anticipé qui ferait s'emballer le backoff à nouveau. 3600s (1h)
# reste largement au-dessus des complexités `lourd` observées à ce jour (cf.
# §19.4 du DOC) sans jamais retomber dans l'ordre de grandeur « des millions
# de secondes » d'origine.
TIMEOUT_SUGGERE_PLAFOND     = 3600

# Verrous anti-collision inter-process (issue #189). Chaque traitement pose un
# fichier de verrou associé au répertoire de travail EFFECTIF avant de lancer
# claude, et le libère à la fin (y compris en cas d'échec). But : garantir que
# JAMAIS deux process claude ne travaillent simultanément sur le MÊME dossier —
# là où l'ensemble en mémoire `issues_en_cours` ne protège qu'au sein d'un seul
# process watcher, pas entre deux instances/relances. Le verrou vit sous logs/
# (gitignoré), et NON dans le rep_travail lui-même : un fichier déposé dans le
# dossier de travail serait happé par le `git add -A` de la sauvegarde que CCL
# effectue à chaque tâche en mode écriture, puis committé par erreur.
DOSSIER_VERROUS = DOSSIER_LOGS / "verrous"

# ─── Demandes d'interruption PAR ISSUE (issue #949, étude #939) ───────────
# Fichier-sentinelle déposé par l'interface (ou à la main) pour demander
# l'arrêt propre d'UNE SEULE issue — lu par CE watcher à chaque tour de sa
# boucle d'attente de claude (issue #948, voir _verifier_demande_interruption
# et _attendre_fin_claude), SANS jamais toucher aux autres issues en cours ou
# en file pour le même projet. Distinct des verrous ci-dessus : ceux-ci
# protègent un rep_travail contre un double traitement, celui-ci ne fait que
# porter un ordre d'arrêt, relu activement. Vit sous logs/ (gitignoré), comme
# les verrous — jamais dans rep_travail (même raison : échapperait au
# `git add -A` de sauvegarde).
DOSSIER_DEMANDES_INTERRUPTION = DOSSIER_LOGS / "demandes_interruption"


def _chemin_demande_interruption(nom_projet: str, numero: int) -> Path:
    """Chemin du fichier de demande d'interruption de l'issue `numero` du
    projet `nom_projet` — nom `<projet>-issue<numero>.demande`, même
    convention que le préfixe des worktrees dédiés (`<cfg.nom>-issue<N>`,
    voir app.interruption._lister_worktrees_actifs) : lisible, non ambigu
    entre deux projets ou deux issues, et facile à taper à la main (essai
    manuel de l'issue #949). Seule l'EXISTENCE du fichier compte — son
    contenu (heure, origine) n'est qu'informatif, jamais relu par le
    watcher."""
    return DOSSIER_DEMANDES_INTERRUPTION / f"{nom_projet}-issue{numero}.demande"


def _purger_demande_interruption(nom_projet: str, numero: int) -> None:
    """Supprime (best-effort) la demande d'interruption de l'issue `numero`
    du projet `nom_projet`, si elle existe — jamais d'erreur sur absence.

    Appelée à deux moments, pour qu'une demande non traitée à temps
    n'interrompe JAMAIS un traitement ultérieur distinct (issue #949, point
    « pas de demande périmée ») :
    - au tout début de `_traiter_issue_synchrone`, avant toute tentative ;
    - à la relance d'une issue bloquée (app.interruption.relancer_issue).

    Également appelée une fois la demande traitée (voir
    `_gerer_interruption_demandee`), pour qu'elle ne reste pas en place après
    avoir produit son effet."""
    try:
        _chemin_demande_interruption(nom_projet, numero).unlink()
    except FileNotFoundError:
        pass
    except OSError as e:
        log.warning(f"Suppression de la demande d'interruption {nom_projet}#{numero} impossible : {e}")


# ─── Conservation intégrale de la sortie de l'agent (issue #1002) ─────────
# Diagnostic #1000 (incident alchess #416) : seule la sortie TRONQUÉE (voir
# LIMITE_STDERR_LOG, garde-fous #581/#757 dans `_executer_une_tentative`) ou
# celle affichée dans le commentaire GitHub (également plafonnée) survivait
# à une tentative — sur un rapport de 4448 caractères, les 2448 premiers
# avaient disparu, rendant tout diagnostic ultérieur impossible (nombre de
# lancements de pytest, résultat...). Conservée ici hors de tout worktree —
# jamais effacée par une fusion ou une suppression de worktree, jamais
# happée par un commit — et AVANT toute analyse de `sortie` (détection du
# verdict comprise, inchangée par ailleurs).
DOSSIER_SORTIES_AGENT = DOSSIER_LOGS / "sorties_agent"

RETENTION_SORTIES_AGENT_JOURS_DEFAUT = 30  # réglable par projet, clé
# RETENTION_SORTIES_AGENT_JOURS du .conf — voir Config.retention_sorties_
# agent_jours. Aucun mécanisme de rotation AUTOMATIQUE par ÂGE n'existait
# déjà dans le dépôt pour s'y greffer (JournalRotatifDate, plus bas, fait
# tourner watcher-<nom>.log par TAILLE/COMPTE ; scripts/archiver_historique.py
# est un archivage par âge mais à lancement MANUEL uniquement) — 30 jours
# choisi par cohérence avec la durée de session web (app/__init__.py) et
# comme compromis entre un historique exploitable pour un diagnostic différé
# et une occupation disque bornée.

NICE_PRIORITE_BASSE_DEFAUT = 15  # réglable par projet, clé NICE_PRIORITE_BASSE
# du .conf — voir Config.nice_priorite_basse et _cmd_avec_priorite_basse
# (issue #1004, champ d'en-tête PRIORITE_CPU). Échelle `nice` : 0 = priorité
# normale (défaut système), 19 = la plus basse possible. 15 choisi comme
# compromis — nettement en dessous de toute tâche normale du poste (dont une
# partie d'échecs Stockfish, prioritaire), mais pas la valeur extrême (19) :
# sur une machine saturée, une issue à ce niveau continue d'obtenir un peu de
# temps CPU plutôt que de risquer la famine complète et un dépassement du
# TIMEOUT.


def _chemin_sortie_tentative(nom_projet: str, numero: int, tentative: int) -> Path:
    """Chemin FIXE du fichier conservant le texte intégral de la sortie
    d'UNE tentative (issue #1002) : `logs/sorties_agent/<projet>-issue
    <numero>-tentative<N>.txt` — même convention de nom assaini que
    `_chemin_rapport_interactif` (projet, numéro d'issue et numéro de
    tentative tous identifiables sans ambiguïté, portable Linux/Windows :
    seuls lettres/chiffres/tiret/underscore). Un fichier par TENTATIVE
    (jamais écrasé entre deux tentatives d'une même issue) : une relance
    (nouveau traitement) repart à `tentative=1`, ce qui peut écraser un
    fichier d'une relance précédente du même numéro — comportement voulu,
    au même titre que le rapport interactif réutilise le même chemin d'une
    relance à l'autre."""
    return DOSSIER_SORTIES_AGENT / f"{_nom_projet_assaini(nom_projet)}-issue{numero}-tentative{tentative}.txt"


def _purger_sorties_agent_perimees(nom_projet: str, retention_jours: int) -> None:
    """Supprime automatiquement les fichiers de sortie conservée (ci-dessus)
    de CE projet plus anciens que `retention_jours` (`st_mtime`) — best-
    effort pur, jamais levé, quel que soit le type d'erreur (issue #1002,
    durci #1003 : capter uniquement `OSError` laissait passer un
    `retention_jours` invalide, ex. `Mock` non numérique dans un test — ce
    mécanisme est censé ne JAMAIS faire échouer le traitement d'une issue) :
    Alain ne doit jamais avoir besoin d'un nettoyage manuel (point 5, issue
    #1002). `retention_jours` absent/non entier retombe silencieusement sur
    `RETENTION_SORTIES_AGENT_JOURS_DEFAUT` (30 jours) ; `retention_jours <=
    0` (une fois résolu) désarme la purge (aucun fichier supprimé). Scoping
    par projet (préfixe du nom de fichier) : chaque watcher ne touche qu'à
    SES propres fichiers, jamais à ceux d'un autre projet qui écrirait en
    parallèle dans le même dossier partagé `logs/sorties_agent/`."""
    try:
        if not isinstance(retention_jours, int):
            retention_jours = RETENTION_SORTIES_AGENT_JOURS_DEFAUT
        if retention_jours <= 0:
            return
        if not DOSSIER_SORTIES_AGENT.is_dir():
            return
        limite = time.time() - retention_jours * 86400
        prefixe = _nom_projet_assaini(nom_projet)
        for fichier in DOSSIER_SORTIES_AGENT.glob(f"{prefixe}-issue*-tentative*.txt"):
            try:
                if fichier.stat().st_mtime < limite:
                    fichier.unlink()
            except OSError:
                continue  # fichier disparu/illisible entre le glob et le stat/unlink : tant pis, prudence
    except Exception as e:  # noqa: BLE001 — best-effort pur (issue #1002/#1003) : jamais remonté à l'appelant
        log.warning(f"Purge de {DOSSIER_SORTIES_AGENT} impossible : {e}")


def _conserver_sortie_tentative(numero: int, tentative: int, sortie: str) -> Path | None:
    """Écrit le texte INTÉGRAL (non tronqué) de `sortie` — telle que renvoyée
    par `lancer_claude`, AVANT toute reclassification/troncature (#581/#757)
    — dans son fichier dédié (voir `_chemin_sortie_tentative`), puis purge
    best-effort les fichiers périmés de ce même projet (issue #1002).

    Sécurité de fonctionnement (point 3, durci #1003) : AUCUNE erreur de ce
    mécanisme — qu'elle vienne de l'écriture disque (plein, droits) ou
    d'ailleurs (ex. un réglage de configuration mocké/invalide dans un test)
    — ne doit JAMAIS faire échouer ni retarder l'issue : simple avertissement
    journalisé, et None retourné (l'appelant n'émet alors aucune ligne de
    trace « chemin conservé »). Retourne le chemin écrit en cas de succès."""
    try:
        chemin = _chemin_sortie_tentative(CFG.nom, numero, tentative)
        chemin.parent.mkdir(parents=True, exist_ok=True)
        chemin.write_text(sortie, encoding="utf-8")
    except Exception as e:  # noqa: BLE001 — best-effort pur (issue #1002/#1003) : jamais remonté à l'appelant
        log.warning(
            f"  ⚠ Issue #{numero} tentative {tentative} : écriture de la sortie "
            f"complète impossible ({e}) — texte intégral non conservé sur disque "
            f"(issue #1002)."
        )
        return None
    _purger_sorties_agent_perimees(CFG.nom, CFG.retention_sorties_agent_jours)
    return chemin


# ─── Résistance à une coupure réseau (issue #952) ──────────────────────────
# Constat du 24/11/2026 (coupure internet ~14:10-14:35) : trois issues
# laissées dans un état bancal sur trois projets différents, le travail
# pourtant fait ou presque — voir ARCHITECTURE.md (nouvelle sous-section
# « panne réseau ») pour le détail des trois mécanismes introduits ici :
# 1. distinguer l'échec de `gh issue list` d'une liste réellement vide
#    (voir lister_issues, et la boucle principale dans main()) ;
# 2. ne jamais perdre une publication GitHub (commentaire, label, fermeture)
#    qui échoue après ses tentatives immédiates déjà existantes — mise en
#    attente durable ci-dessous, rejouée dans l'ordre dès que `gh` répond à
#    nouveau ;
# 3. ne pas consommer une tentative `claude` quand son échec coïncide avec
#    une coupure réseau détectée (voir le point d'insertion dans la boucle
#    de tentatives, `_traiter_issue_synchrone`).
#
# Fichiers vivant sous logs/ (gitignoré), comme les verrous et demandes
# d'interruption ci-dessus — jamais dans rep_travail.

# ─── 2. Publications GitHub en attente ─────────────────────────────────────
# Un dossier PAR PROJET (plusieurs watchers partagent ce fichier watcher.py
# mais jamais le même CFG.nom en même temps) : chaque publication qui a
# épuisé ses tentatives immédiates existantes (voir commenter_issue,
# ajouter_label, fermer_issue, commenter_resultat_avec_retry ci-dessous) y
# dépose un fichier JSON plutôt que de perdre son texte. Nom de fichier =
# préfixe en nanosecondes (ordre FIFO garanti par simple tri lexicographique
# du dossier, y compris entre deux issues différentes) + numéro d'issue +
# action, purement informatif pour un humain qui listerait le dossier.
DOSSIER_PUBLICATIONS_EN_ATTENTE = DOSSIER_LOGS / "publications_en_attente"


def _dossier_publications_en_attente(nom_projet: str | None = None) -> Path:
    return DOSSIER_PUBLICATIONS_EN_ATTENTE / (nom_projet or CFG.nom)


def _mettre_en_attente(numero: int, action: str, payload: dict) -> None:
    """Persiste durablement une publication GitHub qui a épuisé ses
    tentatives immédiates déjà existantes — jamais appelée directement par
    le code métier, seulement par les primitives de publication elles-mêmes
    (commenter_issue, ajouter_label, fermer_issue,
    commenter_resultat_avec_retry) au moment où elles renoncent.

    `action` ∈ {"commentaire", "commentaire_resultat", "label", "fermeture"}
    — voir `_rejouer_une_publication` pour ce que chacune refait. `payload`
    porte le texte complet ou le nom du label, selon l'action — jamais
    tronqué, pour ne jamais perdre un rapport (incident rummikub #265).

    Best-effort complet (toute exception journalisée, jamais levée — y
    compris une erreur de TYPE, pas seulement `OSError` disque : un appelant
    qui n'a renseigné qu'un `CFG` partiel, ex. dans un test, ne doit jamais
    faire planter le traitement de l'issue à cause de CE filet best-effort) :
    une panne disque concomitante à la panne réseau reste un cas non
    couvert, assumé (hors périmètre de l'issue #952)."""
    try:
        dossier = _dossier_publications_en_attente()
        dossier.mkdir(parents=True, exist_ok=True)
        nom = f"{time.time_ns():020d}-issue{numero}-{action}.json"
        contenu = {
            "projet": CFG.nom,
            "numero": numero,
            "action": action,
            "horodatage": datetime.now().isoformat(timespec="seconds"),
            **payload,
        }
        (dossier / nom).write_text(json.dumps(contenu, ensure_ascii=False, indent=2), encoding="utf-8")
        log.warning(
            f"  ⏳ Issue #{numero} : publication « {action} » mise en attente "
            f"durable après échec réseau ({dossier / nom}) — rejouée dès le "
            f"retour du réseau, jamais perdue (issue #952)."
        )
    except Exception as e:
        log.error(
            f"  ✗ Issue #{numero} : impossible d'écrire la publication « {action} » "
            f"en attente ({e}) — texte perdu malgré tout (panne disque "
            f"concomitante, hors périmètre de l'issue #952)."
        )


def _lister_publications_en_attente(nom_projet: str | None = None) -> list[Path]:
    """Fichiers en attente du projet, triés dans l'ORDRE D'ORIGINE (tri
    lexicographique = tri chronologique, préfixe en nanosecondes)."""
    dossier = _dossier_publications_en_attente(nom_projet)
    if not dossier.is_dir():
        return []
    return sorted(dossier.glob("*.json"))


def nb_publications_en_attente(nom_projet: str | None = None) -> int:
    """Nombre de publications en attente de ce projet — lecture locale pure,
    AUCUN appel GitHub (issue #952, point visibilité). Sert à l'auto-
    extinction ci-dessous et, côté interface, à app.watchers.watchers()."""
    return len(_lister_publications_en_attente(nom_projet))


def _publication_en_attente_pour(numero: int, action: str) -> bool:
    """True si au moins une publication de cette ACTION est en attente pour
    CETTE issue — sert de garde en tête de `_guards_precoces_et_bootstrap`
    (ne jamais relancer `claude` tant que son rapport de résultat n'a pas
    fini d'être publié)."""
    prefixe = f"-issue{numero}-{action}.json"
    return any(f.name.endswith(prefixe) for f in _lister_publications_en_attente())


def _rejouer_une_publication(fichier: Path) -> bool:
    """Refait l'action portée par ce fichier. Retourne True si elle a
    réussi (l'appelant supprime alors le fichier) — False sinon (laissé en
    place, retenté au prochain passage).

    `commentaire_resultat` (issue #195/#952) : au succès de la republication
    du commentaire, l'issue peut ENFIN être fermée (elle était restée
    ouverte depuis l'échec initial, voir `commenter_resultat_avec_retry`) —
    `fermer_issue` se remet elle-même en attente si elle échoue à son tour,
    exactement comme un premier passage réussi."""
    try:
        item = json.loads(fichier.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as e:
        log.error(f"Publication en attente illisible ({fichier}) : {e} — ignorée, pas de retraitement en boucle.")
        return True  # on ne bloque pas indéfiniment la file sur un fichier corrompu
    numero = item.get("numero")
    action = item.get("action")
    if action == "commentaire" or action == "commentaire_resultat":
        ok = _commenter_issue_brut(numero, item.get("texte", ""))
        if ok and action == "commentaire_resultat":
            if not _commentaire_marque_present(numero):
                return False
            log.info(f"  ✓ Issue #{numero} : commentaire de résultat enfin publié après coupure réseau — fermeture.")
            fermer_issue(numero)
            _issues_en_cours_retirer(numero)
            _issue_write_bloquee_retirer(numero)
        return ok
    if action == "label":
        return _ajouter_label_brut(numero, item.get("label", ""))
    if action == "fermeture":
        return _fermer_issue_brut(numero)
    log.error(f"Publication en attente d'action inconnue « {action} » ({fichier}) — ignorée.")
    return True


def rejouer_publications_en_attente(nom_projet: str | None = None) -> None:
    """Rejoue, DANS L'ORDRE D'ORIGINE, les publications en attente de ce
    projet — s'arrête au premier échec (le réseau n'est probablement pas
    réellement revenu, ou la panne touche spécifiquement ce dépôt) plutôt
    que de sauter des éléments et d'inverser l'ordre. Appelée après chaque
    `lister_issues()` réussi (preuve fraîche que GitHub répond, sans appel
    réseau supplémentaire) ET une fois au démarrage (issue #952, point
    « s'il a été arrêté malgré tout, il les rejoue à son prochain
    démarrage »)."""
    for fichier in _lister_publications_en_attente(nom_projet):
        if not _rejouer_une_publication(fichier):
            break
        fichier.unlink(missing_ok=True)


# ─── 1./3. Détection de panne réseau ────────────────────────────────────────
# Sonde de JOIGNABILITÉ, pas d'appel d'API : une simple connexion TCP, qui ne
# consomme aucun quota (ni GitHub ni le service d'IA). LIMITE assumée et
# documentée (demandée par l'issue #952) : un hôte joignable au niveau TCP ne
# prouve pas que l'API qu'il sert répond réellement (authentification,
# quota, panne applicative isolée) — seule une vraie tentative `claude`/`gh`
# le dirait avec certitude, ce qui coûterait justement ce qu'on veut éviter
# de consommer pendant une panne.
HOTE_GITHUB = "github.com"
# Meilleur effort par agent (issue #759) : "claude" interroge l'API
# Anthropic, "vibe" l'API Mistral — non confirmé officiellement pour "vibe"
# (absence de constante équivalente ailleurs dans ce fichier), à corriger si
# un jour démenti par l'observation. Un agent absent de cette table retombe
# sur l'hôte Anthropic plutôt que de ne vérifier que GitHub.
HOTES_SERVICE_IA = {
    "claude": "api.anthropic.com",
    "vibe":   "api.mistral.ai",
}


def _hote_joignable(hote: str, port: int = 443, timeout: float = 5.0) -> bool:
    """Connexion TCP nue, sans TLS ni requête HTTP — la négociation TLS
    n'ajoute rien d'utile ici (on ne veut savoir que si le réseau porte
    jusqu'à cet hôte, pas valider son certificat) et coûterait plus de
    temps."""
    try:
        with socket.create_connection((hote, port), timeout=timeout):
            return True
    except OSError:
        return False


def _reseau_disponible() -> bool:
    """GitHub ET le service d'IA de l'agent courant, tous les deux joignables.
    Voir la limite documentée ci-dessus : ne garantit pas que les API
    elles-mêmes fonctionnent, seulement que le réseau porte jusqu'à elles."""
    hote_ia = HOTES_SERVICE_IA.get(CFG.agent, "api.anthropic.com")
    return _hote_joignable(HOTE_GITHUB) and _hote_joignable(hote_ia)


# Durée maximale d'attente du retour du réseau avant d'abandonner normalement
# une tentative (issue #952, point 3 : "de l'ordre de 30 minutes").
DUREE_MAX_ATTENTE_RESEAU_S = 30 * 60
# Intervalle entre deux sondages pendant l'attente — espacé pour ne pas
# marteler les deux hôtes pendant une panne qui peut durer longtemps.
INTERVALLE_SONDAGE_RESEAU_S = 30

# Compteur des causes de panne réseau ACTIVES, partagé entre le thread
# principal (liste des issues) et les threads mode_write (une tentative par
# issue, issue #337) : plusieurs peuvent être en panne en même temps, le
# marqueur de fichier ci-dessous (visibilité interface, issue #952 point 4)
# ne doit disparaître qu'quand TOUTES ont cessé.
_verrou_panne_reseau: threading.Lock = threading.Lock()
_raisons_panne_reseau: set[str] = set()


def _chemin_marqueur_panne_reseau() -> Path:
    return DOSSIER_LOGS / f"watcher-{CFG.nom}.reseau_panne"


def _signaler_entree_panne_reseau(raison: str) -> None:
    with _verrou_panne_reseau:
        etait_vide = not _raisons_panne_reseau
        _raisons_panne_reseau.add(raison)
        if etait_vide:
            try:
                _chemin_marqueur_panne_reseau().write_text(
                    datetime.now().isoformat(timespec="seconds"), encoding="utf-8")
            except OSError:
                pass


def _signaler_sortie_panne_reseau(raison: str) -> None:
    with _verrou_panne_reseau:
        _raisons_panne_reseau.discard(raison)
        if not _raisons_panne_reseau:
            _chemin_marqueur_panne_reseau().unlink(missing_ok=True)


def _reinitialiser_panne_reseau_a_la_sortie(contexte: str) -> None:
    """Retire INCONDITIONNELLEMENT toute raison de panne réseau encore
    active et le marqueur qui en découle, à un point de sortie du watcher
    (arrêt demandé, extinction pour inactivité, erreur non interceptée —
    issue #1005). Complète `nettoyer_marqueur_panne_reseau_perime` (appelée
    au DÉMARRAGE suivant) plutôt que de la remplacer : les threads mode_write
    qui tiennent une raison (`_attendre_retour_reseau`, raison
    `tentative_issue_<N>`) sont des threads DÉMONS (issue #337) — à la sortie
    du thread principal, l'interpréteur les tue immédiatement, SANS exécuter
    leur bloc `finally` (qui retire sinon proprement leur propre raison en
    temps normal). Sans cet appel ICI, un arrêt demandé (bouton « Arrêter »,
    SIGTERM/SIGINT) ou une extinction pour inactivité survenant PENDANT
    qu'un tel thread attend le retour du réseau laisserait le marqueur posé
    jusqu'au redémarrage suivant — best-effort, jamais bloquant. `contexte`
    : identifie la sortie dans le journal (seulement si une raison était
    réellement active, jamais une ligne par sortie propre sans rapport).
    Tolère un `CFG` encore absent (`None`, exception levée avant son
    chargement) : rien à retirer sur disque dans ce cas, seul l'état en
    mémoire (toujours vide à ce stade) l'est trivialement."""
    with _verrou_panne_reseau:
        raisons_actives = bool(_raisons_panne_reseau)
        _raisons_panne_reseau.clear()
        if CFG is not None:
            try:
                _chemin_marqueur_panne_reseau().unlink(missing_ok=True)
            except OSError:
                pass
    if raisons_actives:
        log.warning(
            f"⚠ Panne réseau encore active à la sortie ({contexte}) — "
            f"raison(s) effacée(s), marqueur retiré (issue #1005)."
        )


def _attendre_retour_reseau(numero: int) -> bool:
    """Sonde `_reseau_disponible()` à intervalles espacés (une seule ligne de
    journal au début et à la fin de l'attente, jamais une par sondage —
    issue #952 point 1) jusqu'à son retour ou `DUREE_MAX_ATTENTE_RESEAU_S`.

    Retourne True si le réseau est revenu (l'appelant refait alors la MÊME
    tentative, sans la compter), False si le délai maximal est atteint
    (l'appelant abandonne alors normalement, voir _gerer_abandon_max_essais,
    et la publication en attente qui en découle n'est jamais perdue)."""
    raison = f"tentative_issue_{numero}"
    debut = time.monotonic()
    _signaler_entree_panne_reseau(raison)
    log.warning(
        f"  ⚠ Issue #{numero} : tentative échouée pendant une coupure réseau "
        f"apparente (GitHub et/ou service d'IA injoignables) — attente du "
        f"retour (max {DUREE_MAX_ATTENTE_RESEAU_S // 60} min) avant de refaire "
        f"la MÊME tentative, sans la compter (issue #952)."
    )
    try:
        while time.monotonic() - debut < DUREE_MAX_ATTENTE_RESEAU_S:
            time.sleep(INTERVALLE_SONDAGE_RESEAU_S)
            if _reseau_disponible():
                log.info(
                    f"  ✓ Issue #{numero} : réseau de retour après "
                    f"{time.monotonic() - debut:.0f}s — reprise de la tentative."
                )
                return True
        log.error(
            f"  ✗ Issue #{numero} : réseau toujours indisponible après "
            f"{DUREE_MAX_ATTENTE_RESEAU_S // 60} min — abandon normal de "
            f"cette tentative (publication en attente si le commentaire "
            f"d'échec échoue aussi)."
        )
        return False
    finally:
        _signaler_sortie_panne_reseau(raison)


# ─── Verrou d'instance unique PAR PROJET (issue #908) ──────────────────────
# Distinct des verrous ci-dessus (qui protègent un rep_travail pendant UN
# traitement d'issue) : celui-ci protège le PROCESS watcher lui-même, posé
# une seule fois au démarrage et tenu pendant toute sa durée de vie. But :
# garantir qu'un seul watcher tourne par projet quel que soit qui l'a lancé
# (interface new_issue.py via app.watchers.demarrer_watcher, unité systemd
# `watcher@<projet>`, terminal manuel) — incident réel du 18/11/2026 : l'unité
# systemd démarrée à la main alors que le watcher de l'interface tournait
# déjà, deux process actifs en parallèle sur le même projet, chacun avec son
# propre compteur de parallélisme, ont pris deux fois la même issue (#903).
#
# Verrou SYSTÈME (flock POSIX non bloquant / verrouillage de plage Windows
# via msvcrt, voir acquerir_verrou_processus ci-dessous) sur un descripteur
# gardé OUVERT tout le cycle de vie du process — PAS un simple fichier PID
# (déjà utilisé ailleurs, logs/watcher-<nom>.pid, mais réécrit sans
# concertation par n'importe quel lancement, donc impuissant à empêcher un
# second démarrage) : l'OS libère ce verrou lui-même, immédiatement, dès que
# le descripteur se ferme (fin propre OU brutale — kill -9, crash, coupure),
# sans dépendre d'un nettoyage applicatif. Nom distinct des verrous par issue
# ci-dessus (`{nom_rep}-{empreinte}.lock`) pour ne jamais les confondre :
# préfixe fixe « watcher-processus- » suivi du NOM du projet (pas un chemin
# de rep_travail) — voir _chemin_verrou_processus. Vit dans le MÊME dossier
# qu'eux (logs/verrous/, déjà gitignoré), comme demandé par l'issue #908.

def _chemin_verrou_processus(nom_projet: str) -> Path:
    """Chemin du verrou d'instance unique du projet `nom_projet` — une seule
    entrée par projet, quel que soit le nombre de .conf qui le désignent
    (rep_travail n'entre pas en jeu ici, contrairement à _chemin_verrou)."""
    return DOSSIER_VERROUS / f"watcher-processus-{nom_projet}.lock"


# Descripteur du verrou de CE process, gardé référencé pour toute sa durée de
# vie (issue #908) — ne JAMAIS le fermer avant la fin du process, sous peine
# de libérer le verrou prématurément et de permettre un second démarrage.
_verrou_processus_fd: int | None = None


def acquerir_verrou_processus(nom_projet: str) -> bool:
    """Tente de poser le verrou d'instance unique du projet `nom_projet`.
    Retourne True si acquis (le descripteur reste ouvert dans
    _verrou_processus_fd pour toute la vie du process — aucun appel à
    liberer n'est nécessaire, l'OS s'en charge à la fermeture du process),
    False si un AUTRE process vivant le détient déjà.

    Jamais hérité par un enfant (issue #908, point 3 — sessions tmux du mode
    interactif, `claude`, scripts lancés par ce watcher) : le descripteur est
    ouvert avec `O_CLOEXEC` sous POSIX et explicitement rendu non héritable
    via `os.set_inheritable` sous les deux plateformes (ceinture ET
    bretelles — `subprocess.Popen` ferme déjà par défaut tous les
    descripteurs sauf stdin/stdout/stderr avant d'exécuter un enfant,
    `close_fds=True` étant le défaut Python 3 partout dans ce fichier,
    jamais désactivé). Le serveur tmux d'une session interactive n'est de
    toute façon jamais un enfant DIRECT de ce process : il est forké par le
    CLIENT tmux (lui-même lancé via subprocess, donc déjà sans ce
    descripteur) — voir docs/contexte/mode_interactif.md.

    `fcntl.flock(..., LOCK_EX | LOCK_NB)` (POSIX) et `msvcrt.locking(...,
    LK_NBLCK, 1)` (Windows) sont non bloquants : un appel échoue
    immédiatement si un autre process tient déjà le verrou, plutôt que
    d'attendre — comportement voulu (refuser le second lancement). Aucun des
    deux mécanismes disponible (plateforme exotique) → dégradé (verrou
    désactivé, instance unique NON garantie, journalisé) plutôt que de
    refuser de démarrer."""
    global _verrou_processus_fd
    chemin = _chemin_verrou_processus(nom_projet)
    chemin.parent.mkdir(parents=True, exist_ok=True)

    flags = os.O_CREAT | os.O_RDWR
    if hasattr(os, "O_CLOEXEC"):
        flags |= os.O_CLOEXEC
    fd = os.open(str(chemin), flags, 0o644)
    try:
        os.set_inheritable(fd, False)
    except OSError:
        pass

    try:
        if os.fstat(fd).st_size == 0:
            # Au moins un octet, requis par msvcrt.locking pour verrouiller
            # la plage [0, 1) — sans effet côté flock (verrou de fichier
            # entier, taille indifférente).
            os.write(fd, b"0")
    except OSError:
        pass

    try:
        if fcntl is not None:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        elif msvcrt is not None:
            os.lseek(fd, 0, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
        else:
            log.warning("Aucun mécanisme de verrouillage de fichier disponible sur cette "
                        "plateforme (ni fcntl ni msvcrt) — instance unique du watcher NON "
                        "garantie pour le projet « %s » (issue #908).", nom_projet)
    except OSError:
        os.close(fd)
        return False

    try:
        os.lseek(fd, 0, os.SEEK_SET)
        os.ftruncate(fd, 0)
        os.write(fd, f"pid={os.getpid()}\n".encode("utf-8"))
    except OSError:
        pass  # best-effort : le verrou lui-même est déjà acquis, le contenu n'est qu'informatif

    _verrou_processus_fd = fd
    return True


# Scripts de lancement des sessions tmux interactives (étude #888, étape 2 —
# issue #901). Même logique d'emplacement que DOSSIER_VERROUS ci-dessus : sous
# logs/ (gitignoré), jamais dans rep_travail (échapperait au périmètre et
# serait happé par le commit de sauvegarde mode écriture).
DOSSIER_TMUX = DOSSIER_LOGS / "tmux"

# Rapports de clôture des issues interactives (étude #888, étape 3 — issue
# #903). Même logique d'emplacement que DOSSIER_VERROUS/DOSSIER_TMUX
# ci-dessus — sous logs/ (gitignoré), JAMAIS dans le worktree/REP_TRAVAIL de
# la tâche : ce chemin doit rester hors du périmètre suivi par git pour ne
# jamais être happé par le commit de sauvegarde/fix d'une tâche en mode
# écriture. Voir _chemin_rapport_interactif.
DOSSIER_RAPPORTS_INTERACTIFS = DOSSIER_LOGS / "interactif"

# Marge (secondes) ajoutée à la durée de traitement plausible d'une issue pour
# décider qu'un verrou est PÉRIMÉ (orphelin d'un watcher tué brutalement sans
# passer par le finally). Au-delà de cette péremption, aucun claude légitime ne
# peut encore tourner (chaque subprocess a son propre timeout) : le verrou est
# réputé abandonné et peut être repris.
PEREMPTION_MARGE_VERROU = 120

# ─── Protocole partagé (identique pour TOUS les projets) ───────────────────────
# Ces noms de labels sont la logique commune du bridge. Les mettre en config
# permettrait à un projet de diverger et de casser le protocole — c'est
# exactement la dérive qu'on veut éviter. Ils restent donc en dur.
# Le NOM des constantes est en français ; la VALEUR (entre guillemets) est le
# label réel sur GitHub, un contrat qu'on ne touche pas.

LABEL_ECRITURE  = "mode_write"    # ARME le mode écriture (--dangerously-skip-permissions)
LABEL_SCRATCH   = "mode_scratch"  # ARME la lecture active (écriture confinée au scratch, issue #327)
LABEL_ECHEC     = "needs-human"   # posé après échec définitif : stoppe le retraitement auto
LABEL_FAIT      = "done"          # posé au succès

# Marqueur « interactif » (étude #888, étape 1 — issue #900) : label
# ORTHOGONAL aux labels de mode ci-dessus (une issue peut être mode_write ET
# mode_interactif à la fois) — la déduction du MODE (_deduire_mode) reste
# inchangée, à trois valeurs. Ne change RIEN au lancement de CCL à cette
# étape (une issue marquée reste traitée comme une issue automatique
# ordinaire) : sert uniquement à exclure l'issue de la calibration
# automatique du TIMEOUT (sa durée dépend d'Alain, pas de la tâche) — voir
# est_interactif() ci-dessous pour les cas de repli.
LABEL_INTERACTIF = "mode_interactif"

# Posé à la création (issue #647) quand l'en-tête ne porte pas le champ
# optionnel REDACTEUR (issue #599) — signal purement informatif pour l'onglet
# Résultats (badge « Créée sans REDACTEUR »), jamais un rejet : REDACTEUR
# absent reste une création normale (voir valider_redacteur, scripts/
# watcher_issues_inbox.py). Ne bloque jamais rien.
LABEL_SANS_REDACTEUR = "sans-redacteur"

# Posé à la création (issue #844) quand l'en-tête ne porte pas de ligne
# COMPLEXITE reconnue (absente, ou valeur hors NIVEAUX_COMPLEXITE) — même
# patron que LABEL_SANS_REDACTEUR ci-dessus : purement informatif pour
# l'onglet Résultats (badge dédié), jamais un rejet. Voir complexite_reconnue()
# plus bas, qui réutilise EXACTEMENT la reconnaissance d'extraire_complexite()
# (calibration TIMEOUT) pour que les deux restent alignés.
LABEL_SANS_COMPLEXITE = "sans-complexite"

# Garde-fou explicite sur l'AUTEUR de l'issue (issue #563), en complément du
# filtre par labels (#477 ci-dessous dans lister_issues). Jusqu'ici, la seule
# protection contre une issue créée par un tiers était INDIRECTE : poser un
# label exige les droits d'écriture sur le dépôt GitHub, donc un inconnu sur un
# dépôt public ne peut pas rendre sa propre issue éligible. Cette protection
# cesse d'être suffisante dès qu'un collaborateur existe sur le dépôt (droits
# d'écriture, donc capable de labelliser N'IMPORTE QUELLE issue — y compris une
# qu'il n'a pas écrite lui-même) : elle pourrait alors être traitée en
# mode_write, voire déclencher CREATION (bootstrap automatique d'un service
# CCW, #556). En dur plutôt qu'en config (comme LABEL_* ci-dessus) : c'est un
# contrat de sécurité du protocole commun, pas un réglage qui doit pouvoir
# diverger d'un projet à l'autre par erreur.
#
# Le ou les comptes autorisés ne sont plus codés en dur ici depuis l'issue
# #859 (Bridge_Agent installable par quelqu'un d'autre qu'Alain, compte
# GitHub différent) : auteurs_autorises() ci-dessous construit cet ensemble
# à partir de identite.compte_github() — jamais en dur, jamais vide par
# défaut ni "tout le monde" en intention. Si l'identifiant ne peut être
# déterminé (voir identite.py), auteurs_autorises() renvoie un ensemble VIDE
# (et non une exception) : aucun auteur ne peut alors matcher dans la boucle
# de lister_issues() ci-dessous, donc AUCUNE issue n'est traitée — refuser de
# traiter plutôt qu'ouvrir l'accès. verifier_identite_demarrage() (voir
# main()) rend ce cas bruyant immédiatement (sys.exit) plutôt que de laisser
# le watcher boucler indéfiniment en rejetant chaque issue sans explication
# claire.
def auteurs_autorises() -> frozenset:
    compte = identite.compte_github()
    return frozenset({compte}) if compte else frozenset()


def verifier_identite_demarrage() -> None:
    """Résout l'identifiant GitHub autorisé une seule fois au démarrage
    (issue #859) et arrête le watcher si indéterminable, plutôt que de le
    laisser démarrer et rejeter silencieusement (hors log.warning répété)
    toute issue cycle après cycle sans que la cause ne soit visible
    immédiatement."""
    compte = identite.compte_github()
    if not compte:
        sys.exit(
            "[identite] Impossible de déterminer le compte GitHub autorisé à "
            "faire traiter des issues : ni identite_locale.conf "
            "(COMPTE_GITHUB=...), ni compte `gh` connecté (gh auth login). "
            "Le watcher refuse de démarrer plutôt que d'ouvrir le traitement "
            "des issues à tout le monde (§8 de BRIDGE_AGENT_DOC.md)."
        )
    log.info(f"Identifiant GitHub autorisé (garde-fou §8, issue #859) : {compte}")

# ─── Mode de traitement à trois valeurs (issue #327) ───────────────────────────
# Remplace l'ancien booléen `autoriser_ecriture`, qui ne pouvait piloter que
# DEUX états — insuffisant depuis que #326 introduit un 3e mode, la « lecture
# active » (mode_scratch) : écriture confinée à un dossier scratch, pour les
# outils d'analyse (linters, eslint flat config ≥ 9, ...) qui exigent un vrai
# fichier de config sur disque, jamais dans le projet lui-même.
#
# Cinq points de décision lisent ce MODE unique (au lieu de tester chacun un
# booléen puis, à côté, un `if mode_scratch` empilé) : le flag
# --dangerously-skip-permissions, le bloc de garde-fou du prompt (lancer_claude),
# le backup projet (traiter_issue), le garde-fou technique configs/*.conf niveau
# 2 (#318), et l'étiquette de calibration TIMEOUT (§19). Un futur 4e mode
# n'ajoutera qu'une valeur ici plutôt que de retoucher cinq endroits épars.
MODE_LECTURE        = "lecture"         # défaut : diagnostic, aucune écriture
MODE_LECTURE_ACTIVE = "lecture_active"  # écriture confinée au scratch (label mode_scratch)
MODE_ECRITURE       = "ecriture"        # écriture libre dans REP_TRAVAIL (label mode_write)

# ─── Allowlist fine pour MODE_LECTURE (issue #542, révisé #546) ────────────────
# Confirmé par test direct du CLI `claude` (sans flag) : `git fetch`/`git pull`
# sont bloqués par le système de permissions interactif de Claude Code, qui
# demande une approbation — impossible à satisfaire en session non-interactive
# (`--print`, lancée par watcher.py). MODE_LECTURE n'a jamais eu
# --dangerously-skip-permissions (ce flag est réservé à
# MODE_ECRITURE/MODE_LECTURE_ACTIVE, cf. lancer_claude) : le désarmer entièrement
# pour débloquer ces commandes désarmerait TOUTES les protections en lecture
# seule, sans le filet de sécurité technique (empreinte avant/après) dont
# bénéficie la lecture active — inacceptable.
#
# Solution retenue : --allowedTools, mécanisme de Claude Code qui autorise des
# commandes précises SANS désarmer le reste (toute commande hors de cette liste
# continue de demander une approbation, donc reste bloquée en session
# non-interactive — comportement inchangé, fail-safe). Chaque entrée est un
# préfixe exact de ligne de commande (pas un motif large type "git *") :
#   - `git fetch`           : ne touche jamais l'arbre de travail (met seulement
#                              à jour les refs distantes) — read-only par nature.
#   - `git pull --ff-only`  : échoue si un fast-forward est impossible (jamais de
#                              merge, jamais de perte de travail local) — même
#                              opération que le `git pull --ff-only` que
#                              watcher.py effectue déjà lui-même en début de
#                              cycle sur REP_TRAVAIL (cf. CONTEXTE.md). `git pull`
#                              SANS --ff-only reste bloqué (merge/rebase = écriture
#                              non garantie sans risque).
#
# `Add-Type -AssemblyName` RETIRÉ (issue #546) : ce n'était pas un problème de
# préfixe ou de transmission de la liste, mais un plafond du CLI lui-même —
# confirmé en désassemblant le binaire `claude` installé (recherche de chaînes
# dans node_modules/@anthropic-ai/claude-code-linux-x64/claude) : toute commande
# PowerShell contenant "Add-Type" déclenche un classifieur codé en dur
# (fonction minifiée du type `function Ezp(e){if(fvo(e,"Add-Type"))return
# {behavior:"ask", message:"Command compiles and loads .NET code"}...}`) qui
# force la réponse "ask" — message identique, au mot près, à celui observé sur
# CCW dans l'issue de test. Un "ask" côté CLI exige une confirmation interactive
# et N'EST PAS pilotable par --allowedTools/settings.json : aucune entrée de
# cette liste n'aurait jamais pu débloquer cette commande. Il existe plusieurs
# classifieurs de ce genre, tous spécifiques à l'analyse statique PowerShell
# (Invoke-Expression, New-Object -ComObject, Start-Process -Verb runas, etc.) —
# un futur besoin similaire sur CCW doit d'abord être vérifié contre cette liste
# de classifieurs figés avant de supposer qu'une entrée --allowedTools suffira.
#
# git status/log/diff/show ne sont volontairement PAS dans cette liste : déjà
# testés non bloqués par défaut (heuristique interne de Claude Code), donc rien
# à y ajouter.
#
# Remarque #546 (non totalement élucidée) : sur CCW, un `git pull --ff-only`
# seul — préfixe pourtant exact — a malgré tout été bloqué ("This command
# requires approval", message générique de non-correspondance, PAS un
# classifieur dédié comme ci-dessus). Reproduction impossible depuis CCL : même
# construction de `cmd`, même liste, même ordre d'arguments → succès systématique
# en local (Linux, CLI 2.1.199). Cause plausible mais NON confirmée (accès à
# CCW hors du périmètre de cette tâche) : le passage de plusieurs éléments
# séparés après --allowedTools (option variadique `<tools...>` du CLI) traverse
# deux ré-encodages successifs de la ligne de commande sous Windows
# (list2cmdline de Python, puis le décodeur argv du binaire `claude.exe`) —
# absents côté Linux où execve reçoit l'argv tel quel, sans ré-échappement.
# Plusieurs entrées de cette liste contiennent un espace interne
# ("git pull --ff-only"), donc nécessitent un ré-échappement des guillemets à
# la traversée Windows, contrairement aux entrées sans espace. Correctif
# défensif appliqué : un seul argument, valeurs jointes par virgule (format
# alternatif documenté par `claude --help` : "Comma or space-separated list"),
# ce qui réduit la liste à transmettre à UN SEUL token au lieu de N — supprime
# le risque lié à la reségmentation variadique et minimise la surface exposée
# au ré-échappement Windows. À reconfirmer sur CCW par une nouvelle issue de
# test après ce correctif.
OUTILS_LECTURE_AUTORISES = [
    "Bash(git fetch:*)",
    "Bash(git pull --ff-only:*)",
]


# ─── Environnement sans accès GitHub pour l'agent, en écriture/lecture
# active (issue #981, SEC-026) ──────────────────────────────────────────────
# Contexte complet : docs/contexte/lancement_agent.md. Résumé : l'agent
# tournait jusqu'ici avec une copie INTÉGRALE de l'environnement du watcher
# (os.environ), donc avec les mêmes identifiants GitHub personnels qu'Alain
# (gh connecté par trousseau, aide d'identification git) — l'interdiction de
# `git push` ne reposait que sur une consigne de prompt. Ce bloc rend
# l'identification GitHub TECHNIQUEMENT indisponible pour l'agent (au lieu
# de seulement interdite) en MODE_ECRITURE/MODE_LECTURE_ACTIVE, les deux
# seuls modes qui désarment les permissions de Claude Code
# (--dangerously-skip-permissions). MODE_LECTURE n'est jamais concerné :
# son allowlist (--allowedTools, OUTILS_LECTURE_AUTORISES ci-dessus) a besoin
# de l'identification GitHub normale pour `git fetch`/`git pull --ff-only` sur
# un dépôt privé.
#
# Exception volontaire : le TYPE « chef » (consignes/type_chef.md, §14) garde
# l'environnement normal — son fonctionnement dépend de `gh issue view` en
# boucle pour attendre la fermeture des issues ouvrières qu'il crée
# lui-même ; sans gh, ce rôle ne pourrait plus fonctionner du tout. Pattern
# reconnu comme peu utilisé en pratique (issue #981), gardé tel quel plutôt
# que supprimé — voir le garde-fou explicite dans lancer_claude.
DOSSIER_GH_VIDE = DOSSIER_LOGS / "gh_vide"  # GH_CONFIG_DIR dédié, gitignoré (logs/), toujours vide en pratique.
DOSSIER_GIT_WRAPPER_SANS_PUSH = Path(__file__).resolve().parent / "scripts" / "git_wrapper_sans_push"


def _env_github_neutralise(env_base: dict) -> dict:
    """Retourne une COPIE de `env_base` avec l'identification GitHub de la
    machine rendue indisponible, sur les trois points constatés sur
    l'installation d'Alain (issue #981) :
      1. GH_TOKEN/GITHUB_TOKEN : retirés s'ils étaient présents (absents en
         pratique sur cette machine — gh/git s'authentifient par trousseau —
         mais une installation différente pourrait les exporter).
      2. Configuration `gh` (~/.config/gh : hosts.yml + jeton de trousseau
         référencé depuis ce fichier) : GH_CONFIG_DIR redirigé vers
         DOSSIER_GH_VIDE, toujours vide → `gh`/`gh auth git-credential` se
         comportent comme non authentifiés.
      3. Aide d'identification git (credential.helper = store, et la
         surcharge "https://github.com" -> `!gh auth git-credential` du
         ~/.gitconfig d'Alain) : réinitialisée via GIT_CONFIG_COUNT/KEY/VALUE
         (config "cmdline", appliquée après tous les fichiers — y compris
         les surcharges par URL) SANS toucher au ~/.gitconfig réel, partagé
         avec les push manuels d'Alain. Vérifié par essai direct (`git
         credential fill` échoue avec ce réglage, réussit sans).
    Ajoute aussi en tête de PATH le dossier du wrapper `git` qui refuse
    `git push` (piste retenue pour le refus technique du push, voir
    lancer_claude) — absent du PATH d'Alain, qui n'est jamais modifié."""
    env = dict(env_base)
    for cle in ("GH_TOKEN", "GITHUB_TOKEN"):
        env.pop(cle, None)
    try:
        DOSSIER_GH_VIDE.mkdir(parents=True, exist_ok=True)
    except OSError as e:
        log.warning(
            f"Dossier {DOSSIER_GH_VIDE} incréable ({e}) — configuration `gh` "
            f"NON neutralisée pour ce lancement (GH_CONFIG_DIR laissé tel quel)."
        )
    else:
        env["GH_CONFIG_DIR"] = str(DOSSIER_GH_VIDE)
    env["GIT_CONFIG_COUNT"] = "1"
    env["GIT_CONFIG_KEY_0"] = "credential.helper"
    env["GIT_CONFIG_VALUE_0"] = ""
    if DOSSIER_GIT_WRAPPER_SANS_PUSH.is_dir():
        env["PATH"] = f"{DOSSIER_GIT_WRAPPER_SANS_PUSH}{os.pathsep}{env.get('PATH', '')}"
    else:
        log.warning(
            f"Wrapper {DOSSIER_GIT_WRAPPER_SANS_PUSH} introuvable — refus "
            f"technique de `git push` NON appliqué pour ce lancement."
        )
    return env


# ─── Priorité CPU basse à la demande (issue #1004, champ d'en-tête
# PRIORITE_CPU) ──────────────────────────────────────────────────────────────
# Besoin : une partie d'échecs (Stockfish, très gourmand en CPU) tournant sur
# le même poste que le watcher ne doit pas être ralentie par une issue en
# cours (et surtout par les suites de tests qu'elle lance, plusieurs minutes
# de calcul) quand Alain le demande explicitement, issue par issue — jamais
# par défaut (comportement normal inchangé, priorité système standard).
#
# Piste retenue, la plus simple après lecture de lancer_claude : préfixer la
# commande RÉELLE lancée (`cmd`, construite par AGENTS_CONNUS[...]["construire_
# cmd"] ou _construire_cmd_claude_interactif, selon le chemin) par `nice -n
# <niveau>`. `nice` règle SA PROPRE priorité (toujours permis pour un
# utilisateur normal quand on l'ABAISSE, comme ici) puis fait un exec() du
# programme demandé : l'image mémoire est remplacée, mais la priorité déjà
# réglée est conservée — CCL tourne alors directement sous cette priorité,
# et tout ce qu'il lance ensuite (pytest, builds...) en hérite par
# fork/exec, sans aucune autre modification de lancer_claude (cmd, Popen,
# gestion du code retour/sortie/TIMEOUT strictement inchangés par ailleurs).
def _priorite_cpu_basse_demandee(body: str) -> bool:
    """True si l'en-tête de l'issue porte `| PRIORITE_CPU | basse |`
    (insensible à la casse/aux espaces) — toute autre valeur, champ vide ou
    absent : False (priorité normale, comportement par défaut inchangé).
    Nom DISTINCT du champ `PRIORITE` déjà existant (valeurs haute/critique,
    §6 du DOC) : aucun rapport entre les deux. Comparaison EXACTE du nom de
    champ (`parts[1].strip().upper() == "PRIORITE_CPU"`, pas un simple
    `in`) — même précaution que extraire_priorite ci-dessus, pour la raison
    symétrique : un simple test de sous-chaîne sur "PRIORITE_CPU" matcherait
    aussi une ligne PRIORITE normale si elle était cherchée naïvement par
    préfixe inverse ; exact des deux côtés, aucune ambiguïté possible."""
    for ligne in (body or "").splitlines():
        parts = ligne.split("|")
        if len(parts) >= 3 and parts[1].strip().upper() == "PRIORITE_CPU":
            return parts[2].strip().lower() == "basse"
    return False


def _cmd_avec_priorite_basse(cmd: list[str], numero: int) -> list[str]:
    """Préfixe `cmd` par `nice -n CFG.nice_priorite_basse` (chemin résolu du
    binaire, jamais le seul nom nu — indépendant d'un PATH différent au
    moment de l'exécution réelle, notamment pour la session tmux du mode
    interactif). Repli SANS modification si `nice` est introuvable dans le
    PATH de ce watcher — un simple avertissement journalisé, jamais un
    blocage du lancement (issue #1004, point de robustesse)."""
    chemin_nice = shutil.which("nice")
    if chemin_nice is None:
        log.warning(
            f"  ⚠️  Issue #{numero} : priorité CPU basse demandée (PRIORITE_CPU) "
            f"mais la commande 'nice' est introuvable dans le PATH de ce watcher "
            f"— lancement à priorité normale malgré tout."
        )
        return cmd
    return [chemin_nice, "-n", str(CFG.nice_priorite_basse)] + cmd


def _deduire_mode(labels: list[str]) -> str:
    """Déduit le MODE de traitement (issue #327) des labels GitHub d'une issue.
    Priorité : mode_write (écriture) > mode_scratch (lecture active) > lecture
    seule par défaut — si les deux labels sont posés par erreur, l'écriture
    l'emporte, cohérent avec l'ancien comportement où seul LABEL_ECRITURE
    testait autoriser_ecriture."""
    if LABEL_ECRITURE in labels:
        return MODE_ECRITURE
    if LABEL_SCRATCH in labels:
        return MODE_LECTURE_ACTIVE
    return MODE_LECTURE


# ─── Écart entre le MODE déclaré dans l'en-tête et le MODE réellement retenu
# (issue #785) ────────────────────────────────────────────────────────────
# Le MODE réel reste EXCLUSIVEMENT armé par les labels GitHub (_deduire_mode
# ci-dessus) — jamais par ce texte, qui ne transite par aucun contrôle
# d'accès (même principe que le refus symétrique côté RELANCE, voir
# scripts/watcher_issues_inbox.py §"MODE reste exclu"). `extraire_mode_entete`
# ne sert donc PAS à déterminer le mode d'exécution, seulement à détecter un
# écart avec `_deduire_mode(labels)` — révélateur d'un label de mode attendu
# resté absent à la création. Cause concrète trouvée par #785 : `mode_scratch`
# manquait de `nouveau_projet.LABELS`, si bien que `creer_issue_gh`
# (app/issues.py) l'omettait silencieusement faute d'exister sur le dépôt
# (même repli que #648) — une issue en « lecture active » s'exécutait alors
# en lecture seule sans qu'aucune anomalie ne soit journalisée ni commentée,
# jusqu'à ce que l'agent le découvre lui-même, une heure plus tard, en tentant
# d'écrire. Reconnaissance tolérante, calquée sur reconnaitre_mode
# (scripts/watcher_issues_inbox.py) et reconnaitreModeTexte
# (static/js/creation.js) — l'ordre du tuple est significatif : « lecture
# active » doit être testé avant « lecture » seul, sous peine d'être absorbé
# par ce dernier.
MODE_SYNONYMES_ENTETE = (
    (MODE_ECRITURE,       ("écriture", "ecriture", "write", "mode_write")),
    (MODE_LECTURE_ACTIVE, ("lecture active", "scratch", "mode_scratch")),
    (MODE_LECTURE,        ("lecture seule", "lecture", "read", "mode_read")),
)


def _sans_accents(texte: str) -> str:
    decompose = unicodedata.normalize("NFKD", texte or "")
    return "".join(c for c in decompose if not unicodedata.combining(c))


def extraire_mode_entete(body: str) -> str | None:
    """Mode DÉCLARÉ par le champ d'en-tête `| MODE | ... |` du body (lecture
    tolérante, accents/casse ignorés), ou None si le champ est absent ou non
    reconnu. `parts[1].strip().upper() == "MODE"` (plutôt qu'un simple « in »)
    pour ne jamais confondre avec le champ voisin `MODELE`."""
    for ligne in (body or "").splitlines():
        parts = ligne.split("|")
        if len(parts) >= 3 and parts[1].strip().upper() == "MODE":
            brut = _sans_accents(parts[2].strip().lower())
            for valeur, motifs in MODE_SYNONYMES_ENTETE:
                if any(_sans_accents(motif) in brut for motif in motifs):
                    return valeur
    return None


_LIBELLES_MODE = {MODE_ECRITURE: "écriture", MODE_LECTURE_ACTIVE: "lecture active", MODE_LECTURE: "lecture seule"}


def _texte_ecart_mode(body: str, mode: str) -> str:
    """Compare le MODE déclaré dans l'en-tête à `mode` (déjà déduit des
    labels par l'appelant) — retourne un avertissement à insérer dans un
    commentaire GitHub en cas d'écart, chaîne vide sinon. Fonction PURE (pas
    de log, pas d'effet de bord) : réutilisée aussi bien par
    `_avertissement_ecart_mode` ci-dessous (qui journalise en plus, une
    seule fois, au moment de la déduction du mode) que par chacun des
    gestionnaires d'échec (`_gerer_erreur_bloquante` et consorts, issue
    #785), qui recalculent ce même texte à partir des `body`/`mode` qu'ils
    reçoivent déjà en paramètre — pas de tuyauterie supplémentaire. Ne
    change jamais `mode` lui-même : un écart est signalé, jamais corrigé à
    la volée (le mode réel reste celui des labels, seul mécanisme sous
    contrôle d'accès)."""
    mode_declare = extraire_mode_entete(body)
    if mode_declare is None or mode_declare == mode:
        return ""
    return (
        f"\n⚠️ **Écart de MODE détecté** : l'en-tête de cette issue déclarait "
        f"« {_LIBELLES_MODE[mode_declare]} », mais le label GitHub effectivement posé "
        f"correspond à « {_LIBELLES_MODE[mode]} » — c'est ce dernier qui a piloté "
        f"l'exécution (le mode réel est toujours armé par le label, jamais par "
        f"ce texte). Vérifier que le label attendu existe sur ce dépôt et qu'il "
        f"a bien été posé à la création (cf. issue #785).\n"
    )


def _avertissement_ecart_mode(numero: int, body: str, mode: str) -> str:
    """Comme `_texte_ecart_mode`, mais journalise aussi l'écart (une seule
    fois — appelée uniquement depuis `_deduire_mode_et_logguer`, au moment
    de la déduction du mode) : c'est cette ligne de log qui rend l'écart
    visible dans le journal du watcher, indépendamment du commentaire
    GitHub (issue #785 — point 3 : l'un ne doit jamais se substituer à
    l'autre)."""
    texte = _texte_ecart_mode(body, mode)
    if texte:
        mode_declare = extraire_mode_entete(body)
        log.warning(
            f"  ⚠️  Issue #{numero} : écart MODE — en-tête déclare « {_LIBELLES_MODE[mode_declare]} » "
            f"mais le label GitHub retient « {_LIBELLES_MODE[mode]} » (label de mode absent ou "
            f"mal posé à la création — cf. issue #785, nouveau_projet.LABELS/gh label create)."
        )
    return texte


# ─── Mode interactif (étude #888, étape 1 — issue #900) ───────────────────
# Marqueur posé par le label `mode_interactif` (LABEL_INTERACTIF), exclu de
# la calibration automatique du TIMEOUT (sa durée dépend d'Alain, pas de la
# tâche — voir les deux appels à enregistrer_duree/maj_calibration_timeout
# dans _finaliser_succes et _tracer_tentative_expiree). Deux cas de repli
# décidés avec Alain, jamais un rejet bloquant (même esprit que
# sans-redacteur/sans-complexite) :
#   1. La lecture seule n'est JAMAIS interactive (une tâche de lecture seule
#      a une durée qui dépend d'elle, pas d'Alain).
#   2. Le mode interactif ne concerne que le ThinkPad (CCL) — une issue
#      destinée à Windows (label `for-windows`) reste automatique même
#      marquée (watcher.py tourne tel quel sur les deux plateformes).
def est_interactif(labels: list[str], mode: str) -> tuple[bool, str]:
    """Indique si le marqueur `mode_interactif` est EFFECTIVEMENT retenu pour
    cette issue. Renvoie (interactif_effectif, avertissement) : avertissement
    vide si le label est absent ou retenu sans repli, sinon un texte
    informatif décrivant le repli appliqué — jamais un rejet. Ne lève
    jamais."""
    if LABEL_INTERACTIF not in labels:
        return False, ""
    if mode == MODE_LECTURE:
        return False, (
            f"Label `{LABEL_INTERACTIF}` posé sur une issue en lecture seule — "
            f"le mode interactif ne s'applique jamais à la lecture seule, "
            f"comportement automatique appliqué (étude #888)."
        )
    if "for-windows" in labels:
        return False, (
            f"Label `{LABEL_INTERACTIF}` posé sur une issue destinée à la "
            f"machine Windows — le mode interactif ne concerne que le "
            f"ThinkPad (CCL), comportement automatique appliqué (étude #888)."
        )
    return True, ""


# ─── Mode interactif, étape 2 (étude #888 — issue #901) : session tmux ─────
# persistante, surveillée de façon non bloquante, au lieu du couple
# Popen/communicate() bloquant du chemin automatique (lancer_claude). Tout ce
# qui suit n'est utilisé QUE quand est_interactif() ci-dessus a retenu
# l'issue comme effectivement interactive — le chemin automatique
# (_construire_cmd_claude, Popen/communicate dans lancer_claude) reste
# strictement inchangé, voir le paramètre `mode_tmux` plus bas.

PREFIXE_SESSION_TMUX = "bridge"

# Intervalle de sondage de la surveillance non bloquante (issue #901, point
# 2) — volontairement indépendant de CFG.intervalle (le polling GitHub du
# projet, qui peut être réglé bien plus large) : une session interactive
# reste ouverte longtemps (TIMEOUT délibérément fixé long par Alain), un
# sondage toutes les 15s reste négligeable en coût (un simple `tmux
# has-session`) tout en détectant une fin de session ou un TIMEOUT dépassé
# avec une granularité raisonnable.
INTERVALLE_SURVEILLANCE_TMUX_S = 15

# Mode interactif, étape 4 (étude #888 — issue #909) : suspension du TIMEOUT
# pendant que CCL attend Alain. Script de hook appelé par les réglages écrits
# par _ecrire_reglages_hooks_interactif (CHEMIN unique, même emplacement que
# SCRIPT_BIP_PARTAGE ci-dessus — un petit script du dépôt Bridge_Agent par
# chemin absolu, jamais par nom nu).
CHEMIN_HOOK_PAUSE_INTERACTIF = DOSSIER_SCRIPT / "scripts" / "hook_pause_interactif.py"

# Durée maximale absolue d'une pause (constante nommée, facile à changer) :
# au-delà, une session oubliée en pause ne doit pas garder indéfiniment le
# verrou et la place de parallélisme — traitée comme un TIMEOUT dépassé (voir
# _surveiller_session_tmux, "pause_trop_longue").
DUREE_MAX_PAUSE_INTERACTIVE_S = 12 * 3600


def _nom_projet_assaini(nom_projet: str) -> str:
    """Nom de projet assaini pour un usage en identifiant système (nom de
    session tmux, nom de fichier) — seuls lettres/chiffres/tiret/underscore
    sont conservés, le reste remplacé par `_`. Factorisé de `_nom_session_tmux`
    (issue #901) pour être réutilisé à l'identique par
    `_chemin_rapport_interactif` (issue #903) : les deux doivent rester
    dérivables du même nom de projet, de la même façon."""
    return re.sub(r"[^A-Za-z0-9_-]", "_", nom_projet)


def _nom_session_tmux(nom_projet: str, numero: int) -> str:
    """Nom de session tmux conventionnel et stable (issue #901) :
    `bridge-<projet>-issue<numero>` — retrouvable à l'identique d'un cycle à
    l'autre et après un redémarrage du watcher (voir _tmux_session_existe,
    point 5). Le nom du projet est assaini (_nom_projet_assaini) : tmux
    n'accepte pas `:` comme séparateur de nom de session et certains autres
    caractères sont source d'ambiguïté en ligne de commande."""
    return f"{PREFIXE_SESSION_TMUX}-{_nom_projet_assaini(nom_projet)}-issue{numero}"


def _chemin_rapport_interactif(nom_projet: str, numero: int) -> Path:
    """Chemin FIXE et stable du rapport de clôture d'une issue interactive
    (étude #888, étape 3 — issue #903) : `logs/interactif/<projet>-issue
    <numero>.md`, HORS de tout worktree/REP_TRAVAIL (DOSSIER_RAPPORTS_
    INTERACTIFS, gitignoré) — pour ne jamais être happé par un commit (ni
    celui de sauvegarde, ni un `git add -A` de la tâche elle-même), et pour
    rester trouvable à l'identique d'un sondage à l'autre ainsi qu'après un
    redémarrage du watcher (même esprit que `_nom_session_tmux`). C'est
    l'agent qui écrit ce fichier, UNIQUEMENT quand Alain confirme que la
    tâche est terminée (voir le bloc de prompt dédié dans `lancer_claude`) —
    jamais le watcher, qui ne fait que le lire et le conserver comme trace
    une fois la clôture faite."""
    return DOSSIER_RAPPORTS_INTERACTIFS / f"{_nom_projet_assaini(nom_projet)}-issue{numero}.md"


def _chemin_pause_interactif(nom_projet: str, numero: int) -> Path:
    """Chemin FIXE de la sentinelle de pause (étude #888, étape 4 — issue
    #909) : `logs/interactif/<projet>-issue<numero>.pause` — même dossier et
    même convention de nom que `_chemin_rapport_interactif` (suffixe
    `.pause` au lieu de `.md`), pour la même raison (hors worktree, jamais
    happée par un commit, retrouvable à l'identique après un redémarrage du
    watcher). Posée par `scripts/hook_pause_interactif.py` (hooks `Stop`/
    `Notification`), retirée par lui (`UserPromptSubmit`/`SessionEnd`) — et
    par watcher.py lui-même à CHAQUE fin de session, quelle que soit la
    cause (point 6 : jamais de sentinelle orpheline qui fausserait une
    session ultérieure du même numéro)."""
    return DOSSIER_RAPPORTS_INTERACTIFS / f"{_nom_projet_assaini(nom_projet)}-issue{numero}.pause"


def _chemin_etat_initial_interactif(nom_projet: str, numero: int) -> Path:
    """Chemin FIXE de l'état initial d'une session interactive (issue #914) :
    `logs/interactif/<projet>-issue<numero>.etat.json` — même dossier et même
    convention de nom que `_chemin_rapport_interactif`/`_chemin_pause_interactif`
    (hors worktree, jamais happé par un commit, retrouvable à l'identique
    après un redémarrage du watcher). Capture, au tout premier lancement
    RÉEL de la session tmux (jamais à une reprise), `tete_avant_traitement`
    et `commit_sauvegarde_watcher` : un redémarrage du watcher pendant que la
    session est vivante ne doit JAMAIS refaire de commit de sauvegarde ni
    déplacer la référence « depuis la sauvegarde » — elle doit rester celle
    de la sauvegarde ORIGINALE, quel que soit le nombre de redémarrages
    intervenus depuis. Voir `_ecrire_etat_initial_interactif`/
    `_lire_etat_initial_interactif` et `_interactif_deja_amorce`."""
    return DOSSIER_RAPPORTS_INTERACTIFS / f"{_nom_projet_assaini(nom_projet)}-issue{numero}.etat.json"


def _ecrire_etat_initial_interactif(nom_projet: str, numero: int,
                                     tete_avant_traitement: str | None,
                                     commit_sauvegarde_watcher: str | None,
                                     backup_watcher_nouveaux_suivis: tuple[str, ...]) -> None:
    """Persiste l'état initial d'une session interactive (issue #914) — voir
    `_chemin_etat_initial_interactif`. Best-effort pur, comme le reste de
    l'écriture de fichiers hors worktree pour le mode interactif : une
    écriture ratée (disque plein...) ne doit jamais faire échouer le
    lancement de la session, juste priver une reprise ultérieure de cette
    référence (repli alors sur l'ancien comportement, voir
    `_lire_etat_initial_interactif`)."""
    try:
        DOSSIER_RAPPORTS_INTERACTIFS.mkdir(parents=True, exist_ok=True)
        _ecrire_json_atomique(
            _chemin_etat_initial_interactif(nom_projet, numero),
            {
                "tete_avant_traitement": tete_avant_traitement,
                "commit_sauvegarde_watcher": commit_sauvegarde_watcher,
                "backup_watcher_nouveaux_suivis": list(backup_watcher_nouveaux_suivis),
            },
        )
    except OSError as e:
        log.warning(
            f"  ⚠ Issue #{numero} : écriture de l'état initial interactif "
            f"impossible ({e}) — une reprise après redémarrage du watcher ne "
            f"retrouvera pas la référence de sauvegarde d'origine (issue #914)."
        )


def _lire_etat_initial_interactif(nom_projet: str, numero: int
                                   ) -> tuple[str | None, str | None, tuple[str, ...]] | None:
    """Relit l'état initial écrit par `_ecrire_etat_initial_interactif` — ou
    `None` si le fichier est absent ou illisible (fichier antérieur à l'issue
    #914, disque corrompu...), auquel cas l'appelant (`_demarrer_traitement`)
    doit replier sur l'ancien comportement plutôt que d'inventer une
    référence : pas de nouveau commit de sauvegarde quand même (la reprise
    est déjà, par ailleurs, reconnue comme telle), mais sans pouvoir situer
    « depuis la sauvegarde » avec certitude."""
    chemin = _chemin_etat_initial_interactif(nom_projet, numero)
    try:
        donnees = json.loads(chemin.read_text(encoding="utf-8"))
        return (
            donnees.get("tete_avant_traitement"),
            donnees.get("commit_sauvegarde_watcher"),
            tuple(donnees.get("backup_watcher_nouveaux_suivis") or ()),
        )
    except (OSError, ValueError):
        return None


def _heure_debut_pause(chemin_pause: Path) -> float | None:
    """Lit l'heure de début de pause (horloge murale, epoch — écrite par
    `scripts/hook_pause_interactif.py`) depuis le contenu de la sentinelle.
    Contenu illisible ou corrompu : repli sur la date de modification du
    fichier lui-même (`st_mtime`, également une horloge murale persistée sur
    disque, donc tout aussi insensible à un redémarrage du watcher) plutôt
    que de renoncer purement et simplement — un contenu corrompu ne doit
    jamais permettre à une pause de suspendre le TIMEOUT indéfiniment sans
    jamais pouvoir être reconnue comme « trop longue » (point 4). Ne retourne
    None que si le fichier a disparu entre les deux lectures (course bénigne
    avec la fin de la pause) : l'appelant ne doit alors jamais en déduire une
    pause trop longue, voir _surveiller_session_tmux."""
    try:
        return float(chemin_pause.read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        pass
    try:
        return chemin_pause.stat().st_mtime
    except OSError:
        return None


def _tmux_disponible() -> bool:
    """`tmux` est-il installé et accessible depuis le PATH de ce watcher ?
    Best-effort pur, ne lève jamais — son absence doit déclencher le repli
    automatique (issue #901, point 6), jamais un crash."""
    return shutil.which("tmux") is not None


def _tmux_session_existe(nom_session: str) -> bool:
    """Vrai si une session tmux nommée `nom_session` existe déjà. Sert à la
    fois à éviter un double lancement (reprise après redémarrage du watcher,
    point 5) et à la surveillance non bloquante elle-même (une session
    disparue = fin de la session, volontaire ou non — voir
    _surveiller_session_tmux)."""
    try:
        resultat = subprocess.run(
            ["tmux", "has-session", "-t", nom_session],
            capture_output=True, text=True, timeout=10,
        )
        return resultat.returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def _interactif_deja_amorce(nom_projet: str, numero: int) -> bool:
    """True si une session interactive a déjà été amorcée pour cette issue
    AVANT cet appel — rapport de clôture déjà écrit, session tmux encore
    vivante, ou script de lancement encore présent sans session ni rapport
    (session terminée pendant qu'aucun watcher n'a pu traiter sa fin) :
    exactement les trois conditions testées par `_traiter_issue_interactive`
    pour décider de REPRENDRE plutôt que de relancer CCL (issue #901, point
    5 ; #903, point 5).

    Issue #914 : utilisé plus tôt, par `_traiter_issue_synchrone` AVANT
    `_demarrer_traitement`, pour éviter EN PLUS un second commentaire d'ACK
    et un second commit de sauvegarde à chaque redémarrage du watcher pendant
    qu'une telle session est vivante ou en attente de traitement de sa fin —
    ces deux effets de bord n'étaient jusqu'ici empêchés par aucun garde-fou,
    `_demarrer_traitement` étant appelée INCONDITIONNELLEMENT avant même de
    savoir si l'issue est interactive. Jamais vrai pour une issue automatique
    (son comportement, y compris la reprise de worktree d'une relance #725
    avec son propre commit de sauvegarde, reste strictement inchangé — seul
    l'appelant, qui ne consulte ce prédicat que pour une issue interactive
    effective, en décide)."""
    nom_session = _nom_session_tmux(nom_projet, numero)
    chemin_script = DOSSIER_TMUX / f"{nom_session}.sh"
    return (
        _chemin_rapport_interactif(nom_projet, numero).exists()
        or _tmux_session_existe(nom_session)
        or chemin_script.exists()
    )


def _ecrire_script_lancement_tmux(nom_session: str, cmd: list[str], cwd: Path,
                                   env_extra: dict[str, str]) -> Path:
    """Écrit un petit script shell qui exporte `env_extra` (projet/numéro
    d'issue, utiles aux hooks des étapes suivantes de l'étude #888), se place
    dans `cwd` puis `exec` `cmd` — et retourne son chemin.

    Pourquoi un script plutôt que de confier `cmd` directement à `tmux
    new-session` : le "shell-command" de tmux rejoint tous les arguments
    restants de la ligne de commande par de simples espaces avant de les
    passer au shell par défaut de la session, SANS ré-échapper quoi que ce
    soit — un `cmd` ici contient le prompt complet (CONTEXTE + CONSIGNES +
    corps d'issue, potentiellement plusieurs milliers de caractères, avec
    guillemets et retours à la ligne), que cette simple concaténation
    casserait presque certainement. Passer un seul argument (le chemin de ce
    script) à tmux élimine le problème : aucune re-segmentation, aucun
    ré-échappement, un seul mot sans espace."""
    DOSSIER_TMUX.mkdir(parents=True, exist_ok=True)
    chemin_script = DOSSIER_TMUX / f"{nom_session}.sh"
    lignes = ["#!/bin/sh"]
    for cle, valeur in env_extra.items():
        lignes.append(f"export {cle}={shlex.quote(valeur)}")
    lignes.append(f"cd {shlex.quote(str(cwd))}")
    lignes.append("exec " + shlex.join(cmd))
    chemin_script.write_text("\n".join(lignes) + "\n", encoding="utf-8")
    chemin_script.chmod(0o700)
    return chemin_script


def _ecrire_reglages_hooks_interactif(nom_session: str) -> Path:
    """Écrit le fichier de réglages de hooks Claude Code (étude #888, étape 4
    — issue #909) passé à `claude --settings <chemin>` pour UNE session
    interactive tmux — HORS du worktree du projet piloté (même emplacement
    que le script de lancement, DOSSIER_TMUX, gitignoré : ni ajouté au dépôt
    du projet, ni capté par un commit), et jamais pour le chemin automatique
    (`claude --print`, qui ne reçoit jamais `--settings`) ni pour un autre
    projet (fichier propre à CETTE session, passé en argument CLI explicite
    de CETTE seule invocation de `claude`).

    Quatre hooks, tous le même petit script du dépôt Bridge_Agent
    (CHEMIN_HOOK_PAUSE_INTERACTIF), appelé via `sys.executable` (chemin
    absolu de l'interpréteur qui fait tourner CE watcher) + le chemin absolu
    du script — jamais par un nom nu : indépendant du PATH et d'un shell
    interactif de la session tmux. `Stop`/`Notification` (CCL a fini son
    tour ou demande quelque chose = il attend Alain) posent la sentinelle de
    pause (argument "debut") ; `UserPromptSubmit`/`SessionEnd` (Alain a
    répondu / la session se termine) la retirent (argument "fin") — voir
    scripts/hook_pause_interactif.py et _chemin_pause_interactif/
    _surveiller_session_tmux pour la suite (suspension du TIMEOUT)."""
    DOSSIER_TMUX.mkdir(parents=True, exist_ok=True)
    chemin = DOSSIER_TMUX / f"{nom_session}.settings.json"
    interpreteur = shlex.quote(sys.executable)
    script = shlex.quote(str(CHEMIN_HOOK_PAUSE_INTERACTIF))
    commande_debut = f"{interpreteur} {script} debut"
    commande_fin = f"{interpreteur} {script} fin"
    reglages = {
        "hooks": {
            "Stop": [{"hooks": [{"type": "command", "command": commande_debut}]}],
            "Notification": [{"hooks": [{"type": "command", "command": commande_debut}]}],
            "UserPromptSubmit": [{"hooks": [{"type": "command", "command": commande_fin}]}],
            "SessionEnd": [{"hooks": [{"type": "command", "command": commande_fin}]}],
        }
    }
    _ecrire_json_atomique(chemin, reglages)
    return chemin


def _lancer_session_tmux(nom_session: str, cmd: list[str], cwd: Path,
                          env_extra: dict[str, str]) -> tuple[bool, str]:
    """Lance CCL dans une session tmux détachée nommée `nom_session` (issue
    #901, point 1). Retourne (succès, message) :
    - succès : message vaut "hors_groupe" si le lancement a pu passer par
      `systemd-run --user --scope` (voir ci-dessous, point 5), "meme_groupe"
      sinon (systemd-run absent ou en échec — repli direct, survie à un
      redémarrage du watcher NON garantie) ;
    - échec : message = raison concrète (tmux absent, écriture du script ou
      lancement impossible...), jamais une exception.

    Point 5 de l'issue #901 — survie à un redémarrage du service
    watcher@<projet> : par défaut, systemd (KillMode=control-group, valeur
    implicite de watcher@.service — aucune autre valeur n'y est déclarée)
    tue TOUS les descendants du watcher à l'arrêt/redémarrage du service, y
    compris un serveur tmux lancé comme simple sous-process. `systemd-run
    --user --scope` fait sortir la commande lancée de CE groupe : le process
    (ici le client tmux, qui démarre le serveur tmux puis rend la main
    immédiatement grâce à `-d`) est inscrit dans un scope systemd INDÉPENDANT
    (`bridge-tmux-<session>.scope`), que `systemctl --user restart
    watcher@<projet>` ne touche pas — seul le cgroup du service lui-même est
    tué. Le serveur tmux, démarré DANS ce scope, y reste avec la session.
    Repli silencieux (log.warning, pas un échec de tâche) sur un lancement
    tmux direct si `systemd-run` est absent du PATH ou échoue (ex. bus
    D-Bus de session introuvable) — mieux vaut une session qui ne survivrait
    pas à un redémarrage qu'aucune session du tout."""
    if not _tmux_disponible():
        return False, "tmux introuvable dans le PATH de ce watcher."
    try:
        chemin_script = _ecrire_script_lancement_tmux(nom_session, cmd, cwd, env_extra)
    except OSError as e:
        return False, f"Écriture du script de lancement tmux impossible : {e}"

    base = ["tmux", "new-session", "-d", "-s", nom_session, "-c", str(cwd), str(chemin_script)]
    hors_groupe = shutil.which("systemd-run") is not None
    argv = (
        ["systemd-run", "--user", "--scope", "--collect",
         f"--unit=bridge-tmux-{nom_session}", "--"] + base
        if hors_groupe else base
    )
    try:
        resultat = subprocess.run(argv, capture_output=True, text=True, timeout=15)
    except (OSError, subprocess.TimeoutExpired) as e:
        return False, f"Lancement de la session tmux '{nom_session}' impossible : {e}"

    if resultat.returncode != 0 and hors_groupe:
        log.warning(
            f"systemd-run --scope a échoué pour la session tmux {nom_session} "
            f"(code {resultat.returncode}) : {resultat.stderr.strip()} — repli sur un "
            f"lancement direct (survie à un redémarrage du watcher NON garantie, issue #901)."
        )
        try:
            resultat = subprocess.run(base, capture_output=True, text=True, timeout=15)
        except (OSError, subprocess.TimeoutExpired) as e:
            return False, f"Lancement de la session tmux '{nom_session}' impossible : {e}"
        hors_groupe = False

    if resultat.returncode != 0:
        return False, f"tmux new-session a échoué (code {resultat.returncode}) : {resultat.stderr.strip()}"
    return True, ("hors_groupe" if hors_groupe else "meme_groupe")


def _tuer_session_tmux(nom_session: str) -> None:
    """Nettoyage best-effort d'une session tmux (issue #901, point 2 — même
    esprit que _nettoyer_arbre_claude pour le chemin automatique) : appelée
    au dépassement du TIMEOUT pour une issue interactive, ou quand un rapport
    de clôture est trouvé alors que la session est encore ouverte (issue
    #903, point 2) — jamais pour une fin de session déjà normale (la session
    a alors déjà disparu d'elle-même, rien à nettoyer)."""
    try:
        subprocess.run(["tmux", "kill-session", "-t", nom_session],
                        capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired) as e:
        log.warning(f"Nettoyage de la session tmux '{nom_session}' impossible : {e}")


def _taille_fichier_rapport_interactif(chemin_rapport: Path) -> int | None:
    """Taille en octets de `chemin_rapport`, ou None s'il n'existe pas encore
    (best-effort pur, issue #903 — ne lève jamais : une erreur de lecture
    d'attribut ne doit jamais faire planter la surveillance d'une session
    interactive, juste retarder la détection de stabilité d'un sondage)."""
    try:
        return chemin_rapport.stat().st_size
    except OSError:
        return None


def _surveiller_session_tmux(nom_session: str, echeance: float, chemin_rapport: Path,
                              chemin_pause: Path | None = None) -> str:
    """Surveillance NON BLOQUANTE (issue #901, point 2 — étendue #903, étape
    3, puis #909, étape 4) — remplace, pour les issues interactives,
    l'attente bloquante `proc.communicate(timeout=...)` du chemin automatique
    par un sondage périodique, toutes les INTERVALLE_SURVEILLANCE_TMUX_S, qui
    teste À CHAQUE FOIS la taille de `chemin_rapport` (voir
    _chemin_rapport_interactif) AVANT l'existence de la session tmux : c'est
    Alain qui décide de la fin d'une issue interactive en lui faisant écrire
    ce rapport (voir le bloc de prompt dédié dans lancer_claude), donc sa
    présence prime sur tout — qu'elle soit détectée alors que la session
    tourne encore (Alain resté dedans après l'avoir fait écrire) ou après
    qu'elle a disparu.

    Un rapport n'est considéré au complet ET lu que lorsque sa taille est
    IDENTIQUE à deux sondages consécutifs (jamais au premier sondage où il
    apparaît, qui peut tomber pendant son écriture) — c'est l'APPELANT qui le
    lit réellement (jamais cette fonction, simple sondage d'attributs de
    fichier). EXCEPTION : dès que la session a disparu, plus personne ne peut
    plus écrire dans ce fichier — sa seule PRÉSENCE (jamais sa stabilité sur
    deux sondages, qui n'a alors plus de sens) suffit à le considérer complet,
    y compris s'il vient d'apparaître au sondage même où la disparition de la
    session est constatée (écriture du rapport puis sortie de la session dans
    le même intervalle).

    `chemin_pause` (étude #888, étape 4 — issue #909 ; None par défaut, pour
    un appelant qui ne connaît pas encore de sentinelle de pause) : chemin de
    la sentinelle posée par scripts/hook_pause_interactif.py pendant que CCL
    attend Alain (`Stop`/`Notification`) et retirée quand il reprend ou que
    la session se termine (`UserPromptSubmit`/`SessionEnd`). Tant qu'elle
    existe, un sondage ne compte JAMAIS contre `echeance` : elle est repoussée
    d'exactement la durée dormie à ce sondage — aucune pause de réflexion ni
    absence d'Alain ne peut donc faire dépasser le TIMEOUT. Une ligne de log
    est écrite au début et à la fin de chaque pause, avec sa durée. Si la
    pause dépasse DUREE_MAX_PAUSE_INTERACTIVE_S (lue depuis le contenu de la
    sentinelle — horloge murale, jamais remise à zéro par un redémarrage du
    watcher, voir _heure_debut_pause), retourne "pause_trop_longue" :
    l'appelant doit alors traiter cette session comme un TIMEOUT dépassé
    (needs-human, jamais une relance), avec un message distinct précisant
    qu'il s'agit d'une pause trop longue et non d'un dépassement du délai de
    travail.

    Retourne "rapport" (prioritaire sur tout le reste), "terminee" (session
    disparue avant l'échéance SANS aucun rapport), "timeout" (encore présente
    à l'échéance, toujours sans rapport stable — l'appelant doit alors la
    nettoyer, voir _tuer_session_tmux) ou "pause_trop_longue" (voir
    ci-dessus)."""
    taille_precedente = _taille_fichier_rapport_interactif(chemin_rapport)
    en_pause = False
    heure_debut_pause_connue: float | None = None
    while True:
        maintenant = time.monotonic()
        pause_active = chemin_pause is not None and chemin_pause.exists()

        if pause_active:
            debut = _heure_debut_pause(chemin_pause)
            if debut is not None:
                heure_debut_pause_connue = debut
            if not en_pause:
                en_pause = True
                if heure_debut_pause_connue is not None:
                    deja = max(0.0, time.time() - heure_debut_pause_connue)
                    log.info(
                        f"  Session tmux interactive '{nom_session}' : pause en cours "
                        f"(CCL attend Alain depuis {deja:.0f}s — étude #888, étape 4 ; "
                        f"TIMEOUT suspendu)."
                    )
                else:
                    log.info(
                        f"  Session tmux interactive '{nom_session}' : pause en cours "
                        f"(CCL attend Alain — étude #888, étape 4 ; TIMEOUT suspendu, "
                        f"heure de début illisible)."
                    )
            if heure_debut_pause_connue is not None and (
                time.time() - heure_debut_pause_connue > DUREE_MAX_PAUSE_INTERACTIVE_S
            ):
                return "pause_trop_longue"
        elif en_pause:
            en_pause = False
            duree = (
                f"{max(0.0, time.time() - heure_debut_pause_connue):.0f}s"
                if heure_debut_pause_connue is not None else "durée inconnue"
            )
            log.info(
                f"  Session tmux interactive '{nom_session}' : pause terminée ({duree}) "
                f"— reprise du décompte du TIMEOUT (issue #909)."
            )
            heure_debut_pause_connue = None

        if maintenant >= echeance and not pause_active:
            break

        attente = (
            INTERVALLE_SURVEILLANCE_TMUX_S if pause_active
            else max(0.0, min(INTERVALLE_SURVEILLANCE_TMUX_S, echeance - maintenant))
        )
        time.sleep(attente)
        if pause_active:
            # Ce sondage ne compte pas contre le TIMEOUT (issue #909) :
            # l'échéance est repoussée d'exactement la durée dormie.
            echeance += attente

        taille_courante = _taille_fichier_rapport_interactif(chemin_rapport)
        if taille_courante is not None and taille_courante == taille_precedente:
            return "rapport"
        taille_precedente = taille_courante
        if not _tmux_session_existe(nom_session):
            # Un dernier sondage du fichier : la disparition de la session
            # peut avoir eu lieu APRÈS que le rapport ait fini d'être écrit
            # mais avant le sondage ci-dessus (ordre des deux lectures) —
            # cette relecture immédiate ne perd jamais ce cas.
            taille_apres_mort = _taille_fichier_rapport_interactif(chemin_rapport)
            return "rapport" if taille_apres_mort is not None else "terminee"
    # Échéance dépassée (et aucune pause en cours) : un dernier sondage avant
    # de conclure "timeout" — un rapport déjà stable à cet instant précis ne
    # doit jamais être perdu au profit d'un TIMEOUT (même priorité que
    # ci-dessus).
    taille_finale = _taille_fichier_rapport_interactif(chemin_rapport)
    if taille_finale is not None and taille_finale == taille_precedente:
        return "rapport"
    return "terminee" if not _tmux_session_existe(nom_session) else "timeout"


def _construire_cmd_claude_interactif(mode: str, modele: str, prompt: str,
                                       chemin_reglages: Path | None = None) -> list[str]:
    """Même construction que `_construire_cmd_claude` (--model,
    --dangerously-skip-permissions selon le mode, prompt positionnel), SANS
    `--print` : lancée dans une session tmux interactive (issue #901) plutôt
    qu'en mode non-interactif. `--allowedTools` (branche MODE_LECTURE de
    `_construire_cmd_claude`) est délibérément absent : une issue interactive
    n'est jamais en lecture seule (voir est_interactif), ce cas ne se
    présente donc jamais en pratique — gardé absent plutôt que dupliqué sans
    pouvoir être exercé, pour que cette fonction reste un vrai sous-ensemble
    évident de `_construire_cmd_claude`.

    `chemin_reglages` (étude #888, étape 4 — issue #909 ; None par défaut,
    jamais fourni par le chemin automatique) : fichier de réglages de hooks
    écrit par `_ecrire_reglages_hooks_interactif`, passé via `--settings` —
    seul moyen, pour une session interactive, de suspendre le TIMEOUT pendant
    que CCL attend Alain (voir _surveiller_session_tmux)."""
    cmd = ["claude"]
    if chemin_reglages is not None:
        cmd += ["--settings", str(chemin_reglages)]
    if modele:
        cmd += ["--model", modele]
    if mode != MODE_LECTURE:
        cmd.append("--dangerously-skip-permissions")
    cmd.append(prompt)
    return cmd


def _etiquette_calibration(mode: str) -> str:
    """Étiquette de calibration TIMEOUT (§19, clé projet|TYPE|mode) associée à
    un MODE de traitement (issue #327) : "write"/"read" existaient déjà,
    "scratch" est ajouté pour que la lecture active ait sa PROPRE population de
    durées — sinon on mélange des profils de durée hétérogènes (mêmes
    conséquences que le problème de mélange de populations corrigé côté UI par
    #326). Ces trois valeurs alimentent aussi bien etat_timeout.json
    (maj_calibration_timeout) que historique_durees.json (enregistrer_duree)."""
    return {MODE_ECRITURE: "write", MODE_LECTURE_ACTIVE: "scratch"}.get(mode, "read")

# Label de notification (opt-in, cumulatif avec le bip). Depuis l'issue #187,
# le dispatch concret selon ce label vit dans notifications.py (module partagé
# avec new_issue.py) ; cette constante reste ici comme contrat documentaire du
# protocole bridge (valeur miroir de notifications.LABEL_NOTIF_PC).
LABEL_NOTIF_PC   = "notif_pc"     # bip + notify-send (bulle bureau locale)

PRIORITES_CRITIQUES = {"haute", "critique"}

# Pause (secondes) entre deux tentatives d'une même issue (backoff). Sert aussi
# à calculer, côté navigateur, le budget total de retry du badge (issue #106).
PAUSE_ENTRE_TENTATIVES = 5

# Backoff (secondes) entre les tentatives du COMMENTAIRE DE RÉSULTAT (issue #195).
# Contrairement à l'ACK et au message d'échec (best-effort), la trace du résultat
# est critique : sans elle, fermer l'issue effacerait silencieusement le travail.
# 1 tentative initiale + 3 tentatives espacées de 5, 10 puis 20 s.
DELAIS_RETRY_RESULTAT = (5, 10, 20)

# Marqueur non ambigu identifiant un commentaire de RÉSULTAT posté par le
# watcher (issue #237). Ligne HTML invisible sur GitHub, placée en tête du
# commentaire. Remplace le repérage par sous-chaîne "## Résultat", qui matchait
# aussi "## Résultat attendu" (titre de section présent dans quasi toutes les
# issues) — un faux positif aurait fermé une issue sans rien traiter si ce
# texte apparaissait un jour dans un commentaire.
MARQUEUR_RESULTAT = "<!-- bridge:resultat -->"

# Lignes de verdict du gabarit de prompt (issue #764, remplace le marqueur
# ✅/❌ en tête de ligne introduit par #757 — étude #762). Même convention que
# MARQUEUR_RESULTAT ci-dessus : commentaire HTML invisible à l'affichage
# GitHub mais présent tel quel dans la sortie capturée, sur une ligne
# AUTONOME qu'un rapport rédigé librement ne peut pas produire par accident
# (contrairement à un simple caractère ✅/❌ en tête de ligne, qui a déjà
# produit un faux positif). Voir `_RE_LIGNE_VERDICT`/`_verdict_final` plus
# bas pour la détection.
MARQUEUR_VERDICT_SUCCES = "<!-- bridge:verdict:succes -->"
MARQUEUR_VERDICT_ECHEC  = "<!-- bridge:verdict:echec -->"

# Préfixe du message d'échec définitif posté par watcher.py juste avant de
# poser needs-human (voir plus bas, "❌ Échec après {N} tentatives."). Sert à
# détecter une RELANCE (champ RELANCE, issue #516) : sa présence dans
# l'historique de l'issue AVANT l'ACK courante signale que le worktree peut
# contenir du travail déjà fait par la tentative précédente — la durée
# mesurée serait alors artificiellement courte (issue #592).
MARQUEUR_ECHEC_TENTATIVES = "❌ Échec après"

# Abréviations du dictionnaire bridge
SOURCES = {"CC": "Claude Chat", "CCL": "Claude Code Linux", "CCW": "Claude Code Windows"}

# ─── Configuration par projet (ce qui CHANGE d'un projet à l'autre) ────────────

@dataclass
class Config:
    """Tout ce qui distingue un projet d'un autre. Rempli une fois au démarrage
    depuis le fichier --config, puis lu partout via l'objet global CFG."""
    # Requis
    nom: str             # identifiant court sans espaces (journal, préfixe notif, prompt)
    depot: str           # ex. "AlainDelree/Bridge_Agent"
    rep_travail: Path    # répertoire de travail de Claude Code pour CE projet

    # Optionnels (défauts sensés)
    label: str            = "for-linux"
    intervalle: int       = 10
    max_essais: int       = 3
    timeout_claude: int   = 300
    timeout_chef: int     = 1200   # défaut plus généreux pour les issues « Chef : » sans TIMEOUT explicite (issue #106)
    timeout_diagnostic: int = 90   # timeout court et fixe de la passe diagnostique avant abandon non-critique (issue #124)
    script_bip: Path      = field(default_factory=lambda: DOSSIER_SCRIPT / "scripts" / "traitement_fin.py")
    tonalite_bip: int      = 0     # décalage de tonalité du bip en demi-tons, propre au projet (issue #526) ; 0 = tonalité normale
    log_taille_max_mo: int = 1     # rotation quand le journal dépasse cette taille (Mo)
    log_archives: int      = 5     # nombre d'archives datées conservées
    retention_sorties_agent_jours: int = RETENTION_SORTIES_AGENT_JOURS_DEFAUT  # issue #1002 — effacement auto des fichiers de sortie conservée (logs/sorties_agent/) plus anciens que cette durée ; <= 0 = purge désarmée
    cmd_backup: str        = ""    # commande de sauvegarde avant modif (mode écriture)
    perimetre: str         = ""    # dossier(s) autorisés pour CCL (vide = pas de restriction)
    agent: str             = "claude"  # agent d'exécution CLI du projet (clé AGENT, issue #759) — "claude" par défaut ; une clé absente donne exactement le comportement historique. Voir AGENTS_CONNUS plus bas pour ce que cette valeur pilote (commande, pré-vol d'auth, reconnaissance de process, gabarit de prompt).
    modele_ccl: str        = ""    # modèle CCL à utiliser (vide = défaut Claude Code)
    mot_de_passe: str      = ""    # hash sha256 du mot de passe d'accès web (vide = pas d'authentification)
    fichier_contexte: str  = ""    # fichier de contexte projet injecté dans le prompt (chemin relatif au rep_travail ou absolu ; vide = aucun)
    couleur: str           = ""    # couleur d'accent du projet dans l'interface (hex #RRGGBB ; vide = repli map fixe/hash côté frontend)
    perimetre_dynamique: bool = False  # périmètre fourni par l'issue (REPO_CIBLE) plutôt que figé dans le .conf — outil d'audit multi-dépôts (issue #125)
    notifier_local: bool   = True  # ce watcher émet-il lui-même bip/notify-send à la fin d'une issue (issue #187) ? True = comportement historique. Mettre à False sur le PC CCW (et éventuellement CCL) pour laisser new_issue.py notifier de façon centralisée sur le ThinkPad, sans doublon.
    delai_inactivite_min: int = 20  # auto-extinction : minutes sans aucune issue traitable avant que le watcher ne s'arrête proprement (issue #200). 0 = désactivé (le watcher tourne indéfiniment, comportement historique).
    libelle_agent: str     = ""    # libellé de l'agent affiché dans l'ACK (ex. "agent Linux", "agent Windows") — vide = déduit automatiquement de la plateforme (issue #239)
    max_write_parallele: int = 2   # parallélisation mode_write via git worktrees (issue #337) : nombre max de tâches mode_write concurrentes, effectivement appliqué (déjà plafonné à 4, issue #568). 1 = comportement séquentiel historique (aucun worktree, aucun thread). 0 = désactivé (identique à 1).
    max_write_parallele_brut: int = 2  # valeur MAX_WRITE_PARALLELE telle que lue dans le .conf, AVANT plafonnement (issue #568) — sert uniquement à détecter et signaler un dépassement manuel à chaque cycle ; ne jamais l'utiliser pour piloter la parallélisation elle-même (voir max_write_parallele).
    seuil_alerte_worktrees: int = 3  # alerte accumulation de worktrees (issue #432) : au-delà de ce nombre de worktrees secondaires actifs (hors REP_TRAVAIL), un log.warning est émis à chaque cycle — le nettoyage (merge + git worktree remove + git branch -d) reste manuel, cf. WORKTREES.md.
    nice_priorite_basse: int = NICE_PRIORITE_BASSE_DEFAUT  # niveau `nice` (10-19) appliqué au lancement de CCL quand l'issue porte `| PRIORITE_CPU | basse |` (issue #1004) — clé NICE_PRIORITE_BASSE du .conf, défaut 15. Sans effet si aucune issue ne demande cette priorité.

    @property
    def fichier_log(self) -> Path:
        return DOSSIER_LOGS / f"watcher-{self.nom}.log"

    @property
    def libelle_agent_effectif(self) -> str:
        """Libellé d'agent à afficher dans l'ACK. Priorité : LIBELLE_AGENT du
        .conf s'il est déclaré, sinon détection de plateforme (issue #239) —
        un même watcher.py tourne sur CCL (Linux) et CCW (Windows), et le
        libellé doit refléter la machine qui a réellement traité l'issue plutôt
        qu'un texte figé "agent Linux" trompeur côté Windows."""
        if self.libelle_agent:
            return self.libelle_agent
        return "agent Windows" if platform.system() == "Windows" else "agent Linux"

    @property
    def label_agent(self) -> str:
        """Label GitHub identifiant l'AGENT D'EXÉCUTION (CFG.agent — "claude"
        ou "vibe", clé AGENT du .conf) qui a traité l'issue (issue #768).

        Distinct de libelle_agent_effectif ci-dessus (qui reflète la
        PLATEFORME — Linux/Windows — et pas le programme exécuté dessus) et
        des labels for-linux/for-windows (qui désignent la destination visée
        par l'issue, pas l'agent qui l'a réellement traitée) : un deuxième
        agent sur une même plateforme était jusqu'ici indiscernable du
        premier. Posé par fermer_issue() en même temps que LABEL_FAIT, et
        filtrable nativement sur GitHub — contrairement à une ligne de
        commentaire, qu'il faut ouvrir une à une pour la relire.

        Le label doit exister sur le dépôt avant d'être posé (voir
        nouveau_projet.LABELS) ; ajouter_label() reste best-effort (jamais
        bloquant) si ce n'est pas encore le cas sur un dépôt donné."""
        return f"agent-{self.agent}"


CHAMPS_REQUIS = ("NOM", "DEPOT", "REP_TRAVAIL")


def lire_conf(chemin: Path) -> dict:
    """Lecteur 'CLÉ = valeur' minimal, zéro dépendance.
    Ignore les lignes vides et les lignes commentées (#). Les clés sont
    normalisées en MAJUSCULES pour tolérer la casse."""
    donnees: dict[str, str] = {}
    for brut in chemin.read_text(encoding="utf-8").splitlines():
        ligne = brut.strip()
        if not ligne or ligne.startswith("#"):
            continue
        cle, sep, valeur = ligne.partition("=")
        if not sep:                       # ligne sans '=' → ignorée
            continue
        donnees[cle.strip().upper()] = valeur.strip()
    return donnees


def charger_config(chemin: Path) -> Config:
    """Charge et valide un fichier de config. Échoue proprement (message clair +
    sortie) si un champ requis manque ou si un entier est mal formé — mieux vaut
    refuser de démarrer que tourner avec une config bancale."""
    if not chemin.exists():
        sys.exit(f"[config] Fichier introuvable : {chemin}")

    brut = lire_conf(chemin)

    manquants = [c for c in CHAMPS_REQUIS if not brut.get(c)]
    if manquants:
        sys.exit(f"[config] Champs requis manquants dans {chemin.name} : {', '.join(manquants)}")

    # AGENT (issue #759) : clé absente ou vide → AGENT_PAR_DEFAUT ("claude"),
    # comportement historique inchangé. Valeur présente mais non supportée →
    # échec propre au démarrage, même esprit que les autres validations de ce
    # fichier (mieux vaut refuser de démarrer qu'avec une config bancale).
    agent = (brut.get("AGENT") or AGENT_PAR_DEFAUT).strip().lower()
    if agent not in AGENTS_CONNUS:
        sys.exit(
            f"[config] AGENT inconnu dans {chemin.name} : '{agent}' "
            f"(valeurs supportées : {', '.join(sorted(AGENTS_CONNUS))})"
        )

    def entier(cle: str, defaut: int) -> int:
        val = brut.get(cle)
        if val is None or val == "":
            return defaut
        if not val.lstrip("-").isdigit():
            sys.exit(f"[config] {cle} doit être un entier (lu : '{val}')")
        return int(val)

    def booleen(cle: str, defaut: bool) -> bool:
        val = brut.get(cle)
        if val is None or val == "":
            return defaut
        return val.strip().lower() in ("true", "1", "oui", "yes", "vrai")

    return Config(
        nom         = brut["NOM"],
        depot       = brut["DEPOT"],
        rep_travail = Path(brut["REP_TRAVAIL"]).expanduser(),
        label       = brut.get("LABEL") or "for-linux",
        intervalle     = entier("INTERVALLE", 10),
        max_essais     = entier("MAX_ESSAIS", 3),
        timeout_claude = entier("TIMEOUT_CLAUDE", 300),
        timeout_chef   = entier("TIMEOUT_CHEF", 1200),
        timeout_diagnostic = entier("TIMEOUT_DIAGNOSTIC", 90),
        script_bip  = Path(brut["SCRIPT_BIP"]).expanduser() if brut.get("SCRIPT_BIP")
                      else DOSSIER_SCRIPT / "scripts" / "traitement_fin.py",
        tonalite_bip = entier("TONALITE_BIP", 0),
        log_taille_max_mo = entier("LOG_TAILLE_MAX_MO", 1),
        log_archives      = entier("LOG_ARCHIVES", 5),
        retention_sorties_agent_jours = entier("RETENTION_SORTIES_AGENT_JOURS", RETENTION_SORTIES_AGENT_JOURS_DEFAUT),
        cmd_backup        = brut.get("CMD_BACKUP", ""),
        perimetre         = brut.get("PERIMETRE", ""),
        agent             = agent,
        modele_ccl        = brut.get("MODELE_CCL", ""),
        mot_de_passe      = brut.get("MOT_DE_PASSE", ""),
        fichier_contexte  = brut.get("FICHIER_CONTEXTE", ""),
        couleur           = brut.get("COULEUR", ""),
        perimetre_dynamique = booleen("PERIMETRE_DYNAMIQUE", False),
        notifier_local      = booleen("NOTIFIER_LOCAL", True),
        delai_inactivite_min = entier("DELAI_INACTIVITE_MIN", 20),
        libelle_agent       = brut.get("LIBELLE_AGENT", ""),
        max_write_parallele = min(entier("MAX_WRITE_PARALLELE", 2), 4),
        max_write_parallele_brut = entier("MAX_WRITE_PARALLELE", 2),
        seuil_alerte_worktrees = entier("SEUIL_ALERTE_WORKTREES", 3),
        nice_priorite_basse = entier("NICE_PRIORITE_BASSE", NICE_PRIORITE_BASSE_DEFAUT),
    )


# Config globale, remplie dans main() avant toute utilisation.
CFG: Config = None  # type: ignore[assignment]

# ─── Journalisation ───────────────────────────────────────────────────────────
# Le logger existe dès l'import ; ses gestionnaires (fichier + console) sont
# ajoutés dans configurer_logs(), une fois qu'on connaît le nom du projet.
log = logging.getLogger("watcher")


class JournalRotatifDate(RotatingFileHandler):
    """Rotation déclenchée par la TAILLE (héritée de RotatingFileHandler), mais
    l'archive est nommée avec la date/heure de rotation plutôt que .1/.2 :
        watcher-<nom>.log.2026_07_11_08_02
    Le fichier actif garde son nom sans suffixe. Au-delà de backupCount archives,
    les plus anciennes sont supprimées."""

    def doRollover(self):
        if self.stream:
            self.stream.close()
            self.stream = None

        horodatage = datetime.now().strftime("%Y_%m_%d_%H_%M")
        cible = f"{self.baseFilename}.{horodatage}"
        # Deux rotations dans la même minute : on évite l'écrasement.
        if os.path.exists(cible):
            i = 1
            while os.path.exists(f"{cible}_{i}"):
                i += 1
            cible = f"{cible}_{i}"

        if os.path.exists(self.baseFilename):
            os.rename(self.baseFilename, cible)

        self._purger_archives()

        if not self.delay:
            self.stream = self._open()

    def _purger_archives(self):
        """Ne garde que les backupCount archives les plus récentes."""
        if self.backupCount <= 0:
            return
        archives = sorted(glob.glob(f"{self.baseFilename}.*"), key=os.path.getmtime)
        for vieux in archives[:-self.backupCount]:
            try:
                os.remove(vieux)
            except OSError:
                pass


def forcer_utf8(flux):
    """Reconfigure un flux texte (stdout/stderr) en UTF-8 si possible.

    Sous Windows la console encode par défaut en cp1252 : les messages de log
    contenant de l'Unicode (→ ⚠️ ✗ …) déclenchent alors des UnicodeEncodeError
    répétées (« --- Logging error --- ») qui polluent ccw-service.log (le flux
    stdout est repris par NSSM). reconfigure() existe depuis Python 3.7 ; on le
    garde défensif (getattr) car certains flux redirigés ne l'exposent pas.
    Sous Linux, stdout est déjà en UTF-8 : l'appel est inoffensif (pas de
    régression).

    Fonction PUBLIQUE (issue #698, étendue #875) : réutilisée telle quelle par
    new_issue.py et scripts/watcher_issues_inbox.py — mêmes symptômes
    (UnicodeEncodeError sur un print()/log destiné à un stdout redirigé vers
    un fichier sous le superviseur de session Windows, provisioning/windows/
    surveiller_processus_session.ps1) que le cas CCW/NSSM traité ici à
    l'origine. errors="replace" : un caractère malgré tout non encodable
    (cas limite, improbable une fois le flux en UTF-8) devient '?' plutôt que
    de faire planter l'appelant — jamais d'exception remontée."""
    reconfigure = getattr(flux, "reconfigure", None)
    if reconfigure is not None:
        try:
            reconfigure(encoding="utf-8", errors="replace")
        except (ValueError, OSError):
            pass


def configurer_logs(cfg: Config):
    cfg.fichier_log.parent.mkdir(parents=True, exist_ok=True)
    # Portabilité Windows : force l'UTF-8 sur stdout/stderr, repris tels quels
    # par le filet de sécurité de app/watchers.py::demarrer_watcher() (avant
    # ce point) et par NSSM côté CCW. Le FileHandler, lui, reçoit déjà
    # encoding="utf-8" à sa construction. Pas de StreamHandler ici (#698) :
    # il ferait doublon avec le FileHandler puisque stdout/stderr sont déjà
    # redirigés vers cfg.fichier_log par le process parent.
    forcer_utf8(sys.stdout)
    forcer_utf8(sys.stderr)
    handler_fichier = JournalRotatifDate(
        cfg.fichier_log,
        maxBytes=cfg.log_taille_max_mo * 1024 * 1024,
        backupCount=cfg.log_archives,
        encoding="utf-8",
    )
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(message)s",
        handlers=[
            handler_fichier,
        ],
    )

def verifier_labels_demarrage(cfg: Config):
    """Vérifie les labels GitHub requis sur le dépôt du projet, une seule
    fois au démarrage du watcher (issue #816), et crée les seuls manquants
    via labels_github.creer_labels (idempotent — jamais de modification ni
    de suppression d'un label existant). Avant cette vérification, un label
    nouvellement ajouté au code restait absent de tout dépôt déjà provisionné
    jusqu'à un `gh label create` manuel — quatre incidents (sans-redacteur
    #647/#648, agent-claude/agent-vibe #768, mode_scratch #785), dont un sans
    la moindre erreur visible (une issue de lecture active exécutée en
    lecture seule).

    Jamais bloquant : toute exception (réseau, `gh` absent, droits, dépôt
    inaccessible) est rattrapée ici et journalisée en avertissement — le
    watcher démarre normalement dans tous les cas, y compris sur échec
    total de cette vérification.

    Si la liste des labels du dépôt n'a pas pu être lue (voir
    labels_github.creer_labels), un seul avertissement est journalisé (pas de
    ligne par label : un label absent de la liste illisible peut très bien
    exister, c'est la lecture qui a échoué, et aucune création n'a été
    tentée)."""
    try:
        resultats = _creer_labels_gh(cfg.depot)
    except Exception as e:
        log.warning(f"Vérification des labels GitHub ignorée pour '{cfg.depot}' : {e}")
        return
    if resultats and resultats[0][1] == "illisible":
        raison = resultats[0][2]
        log.warning(f"Labels GitHub de '{cfg.depot}' non vérifiés (liste illisible : "
                    f"{raison}) — rien n'a été créé.")
        return
    deja = [n for n, s, _d in resultats if s == "deja"]
    crees = [n for n, s, _d in resultats if s == "cree"]
    echecs = [(n, d) for n, s, d in resultats if s == "echec"]
    log.info(f"Labels GitHub ({cfg.depot}) : {len(deja)} présent(s), "
             f"{len(crees)} créé(s), {len(echecs)} en échec.")
    for nom in crees:
        log.info(f"Label GitHub '{nom}' créé sur '{cfg.depot}' (manquant).")
    for nom, detail in echecs:
        log.warning(f"Label GitHub '{nom}' absent de '{cfg.depot}' et sa "
                     f"création a échoué : {detail or 'raison inconnue'}.")

# ─── Utilitaires ──────────────────────────────────────────────────────────────

# ─── Notifications ─────────────────────────────────────────────────────────────
# Depuis l'issue #187, la logique concrète des canaux (bip, notify-send) vit
# dans notifications.py, partagé avec new_issue.py. Les fonctions ci-dessous
# sont des ENVELOPPES minces qui délèguent à ce module en injectant les valeurs
# du CFG courant (nom, script_bip) et le logger du watcher. Les sites d'appel
# existants (succès/échec/alerte critique) restent inchangés.

def bip(fois=1, numero=None):
    """Bip sonore via le script PARTAGÉ (scripts/traitement_fin.py) — depuis
    l'issue #630, toujours ce script et une tonalité neutre, quels que soient
    `SCRIPT_BIP`/`TONALITE_BIP` du `.conf` (réglage par projet abandonné au
    profit du choix par issue, résolu par `traitement_fin.py::son_a_jouer()`
    à partir de `--projet`/`--numero` transmis ci-dessous). `CFG.script_bip`/
    `CFG.tonalite_bip` restent lus (tolérance d'un `.conf` existant qui porte
    encore ces clés) mais ne sont plus exposés à l'onglet Configuration ni
    n'influencent ce chemin (retrait de l'interface à l'issue #643)."""
    notifications.bip(SCRIPT_BIP_PARTAGE, fois, projet=CFG.nom, numero=numero)

def notifier_fin_sse(numero):
    """POST direct vers /notifier-fin-issue (issue #352), appelé à CHAQUE fin
    d'issue (succès ou échec définitif), DÉCOUPLÉ des labels notif_* : à la
    différence de notifier() ci-dessous (bip/notify-send, opt-in par label),
    le rafraîchissement SSE de l'onglet Résultats doit être universel.
    Best-effort, timeout court, échec silencieux — voir
    traitement_fin.notifier_fin_issue."""
    traitement_fin.notifier_fin_issue(CFG.nom, numero)

def notifier_debut_sse(numero):
    """POST direct vers /notifier-debut-issue (issue #515), appelé une seule
    fois par traitement, juste après l'ACK — pendant côté DÉBUT de
    notifier_fin_sse : sans cet événement, une issue créée (ex. via
    issues_inbox) pendant qu'aucun onglet Résultats n'est ouvert ne
    déclencherait de rafraîchissement qu'à sa CLÔTURE, or `fin_issue` ne fait
    que mettre à jour une ligne déjà connue du navigateur — jamais en ajouter
    une nouvelle. Best-effort, timeout court, échec silencieux — voir
    traitement_fin.notifier_debut_issue."""
    traitement_fin.notifier_debut_issue(CFG.nom, numero)

def notifier_bureau(titre: str, message: str, urgence: str = "normal"):
    """Bulle de notification bureau via notify-send (voir notifications.py)."""
    notifications.notifier_bureau(CFG.nom, titre, message, urgence, log=log)

def notifier(labels: list[str], titre: str, message: str,
             urgence_bureau: str = "normal",
             fois_bip: int = 1, numero=None):
    """Dispatch de notification selon les labels de l'issue.

    Garde issue #187 : si `NOTIFIER_LOCAL = false` dans le .conf, ce watcher
    n'émet AUCUN signal lui-même — la notification est laissée à new_issue.py,
    qui détecte la transition par polling GitHub et notifie de façon centralisée
    sur le ThinkPad d'Alain (évite les doublons, et fait remonter les transitions
    CCW dont le bip/notify-send tomberaient sinon sur le PC CCW). Par défaut True :
    comportement historique préservé (notamment CCL, déjà fonctionnel).

    `numero`, si fourni, permet au bip de notifier new_issue.py de la fin de
    CETTE issue précise pour un rafraîchissement SSE instantané (issue #350).
    Script bip et tonalité : voir bip() ci-dessus (issue #630, toujours le
    script partagé, tonalité neutre — `CFG.script_bip`/`CFG.tonalite_bip` ne
    sont plus utilisés sur ce chemin)."""
    if not CFG.notifier_local:
        return
    notifications.notifier(
        labels, CFG.nom, SCRIPT_BIP_PARTAGE,
        titre, message,
        urgence_bureau=urgence_bureau,
        fois_bip=fois_bip, numero=numero, log=log,
    )

def alerte_critique(numero, titre, tentative, labels: list[str]):
    """Alerte pour les issues haute/critique après échec."""
    msg = f"⚠️  ALERTE — Issue #{numero} '{titre}' — tentative {tentative} échouée — nouvelle tentative dans {CFG.intervalle}s"
    log.warning(msg)
    notifier(
        labels,
        titre=f"⚠️ {CFG.nom} #{numero} — alerte critique",
        message=f"Tentative {tentative} échouée : {titre}\nNouvelle tentative dans {CFG.intervalle}s.",
        urgence_bureau="critical",
        fois_bip=3,  # 3 bips pour l'alerte critique (au lieu du bip simple par défaut)
        numero=numero,
    )

def gh(*args) -> dict | list | None:
    """Lance une commande gh et retourne le JSON parsé."""
    cmd = ["gh", *args, "--json"]
    try:
        res = subprocess.run(cmd, capture_output=True, text=True,
                             encoding="utf-8", errors="replace", timeout=30)
        if res.returncode != 0:
            log.error(f"gh erreur : {res.stderr.strip()}")
            return None
        return json.loads(res.stdout)
    except Exception as e:
        log.error(f"gh exception : {e}")
        return None

def _est_depot_git(rep: Path) -> bool:
    """Vrai si `rep` est situé dans un arbre de travail git valide (garde-fou du
    rafraîchissement automatique, issue #185). On sonde via
    `git rev-parse --is-inside-work-tree` plutôt qu'en testant l'existence d'un
    `.git` : robuste aux sous-répertoires et aux worktrees. Toute erreur (dossier
    absent, git introuvable) est traitée comme « pas un dépôt »."""
    try:
        res = subprocess.run(
            ["git", "rev-parse", "--is-inside-work-tree"],
            cwd=rep, capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=10,
        )
        return res.returncode == 0 and res.stdout.strip() == "true"
    except (OSError, subprocess.SubprocessError):
        return False


def _tete_git(rep: Path) -> str | None:
    """SHA de HEAD dans `rep`, ou None si indéterminé. Sert à détecter si un
    `git pull` a réellement avancé l'historique, indépendamment de la locale du
    message git (le fast-forward français « Mise à jour … » contient « à jour »,
    ce qui rend toute détection par chaîne peu fiable — issue #185)."""
    try:
        res = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=rep, capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=10,
        )
        return res.stdout.strip() if res.returncode == 0 else None
    except (OSError, subprocess.SubprocessError):
        return None


# Reconnaissance de la commande STANDARD écrite par défaut dans CMD_BACKUP à
# la création d'un projet (issue #847, gabarit `GABARIT_CONF` de
# nouveau_projet.py) : un commit git de tout le dossier, `--allow-empty`,
# quel que soit le contenu du message `-m`. Constat de l'issue : 12 projets
# sur 13 ont exactement cette valeur (seul alchess s'en écarte, avec un
# gestionnaire de sauvegarde Python sans commit git) — la sauvegarde #846
# par le watcher ne s'appliquait donc en pratique à aucun projet git tant
# que CMD_BACKUP suffisait à l'exclure. Critère volontairement étroit :
# tolère les espaces (normalisés avant comparaison) et les deux types de
# guillemets autour du message, mais rien d'autre (ordre des éléments,
# drapeaux exacts) — dans le doute, ne jamais reconnaître à tort une
# commande personnalisée comme standard, ce qui committerait à la place de
# l'agent sans qu'il l'ait demandé.
_RE_CMD_BACKUP_STANDARD = re.compile(
    r'^git\s+add\s+-A\s+&&\s+git\s+commit\s+-m\s+(["\']).*?\1\s+--allow-empty$'
)


def _cmd_backup_est_standard(cmd_backup: str) -> bool:
    """True si `cmd_backup` (valeur brute du champ CMD_BACKUP d'un `.conf`)
    est la commande standard de sauvegarde écrite par défaut par
    `nouveau_projet.py` — voir `_RE_CMD_BACKUP_STANDARD` ci-dessus pour le
    critère exact et sa justification. Chaîne vide : False (cas déjà
    distingué par l'appelant, comportement #846 inchangé). N'importe quelle
    autre valeur, y compris une variante que ce critère ne reconnaît pas
    avec certitude : False — le watcher ne doit jamais se substituer à
    l'agent par excès de confiance dans la reconnaissance."""
    normalise = re.sub(r'\s+', ' ', cmd_backup.strip())
    return bool(_RE_CMD_BACKUP_STANDARD.match(normalise))


def _commit_sauvegarde_watcher(numero: int, titre: str, cwd_effectif: Path) -> tuple[str | None, tuple[str, ...]]:
    """Commit de sauvegarde fait par le WATCHER lui-même, juste avant de
    lancer la première tentative d'une issue mode écriture (issue #846,
    incident Relecture_Bridge #121 : l'agent oubliait régulièrement de le
    faire en tout premier geste, malgré la consigne de prompt — ce qui
    mélangeait son travail de correction avec la sauvegarde). Appelé UNE
    SEULE fois par traitement, par `_demarrer_traitement`, immédiatement
    après avoir relevé `tete_avant_traitement` : ce commit en devient donc
    TOUJOURS le premier après cette référence, y compris lors des tentatives
    2/3 d'un même traitement (pas de nouveau commit à chaque tentative —
    seulement avant la première, puisque `_demarrer_traitement` n'est
    appelée qu'une fois) et lors d'une RELANCE sur un worktree repris (le
    commit sépare alors le travail déjà présent dans le worktree de celui
    de CE nouveau traitement, plutôt que de l'engloutir).

    N'est PAS appelée du tout si `CFG.cmd_backup` est renseigné avec une
    commande de sauvegarde PERSONNALISÉE — c'est-à-dire non reconnue par
    `_cmd_backup_est_standard` (issue #847 : projet à convention de
    sauvegarde propre, ex. alchess — comportement conservé à l'identique,
    voir l'appelant) ni si `tete_avant_traitement` est None (hors dépôt git
    ou essai à blanc — comportement conservé à l'identique).

    Garde-fou backup/reset (même précaution que celle documentée côté agent
    dans consignes/globales.md) : relève, par simple comparaison des
    fichiers non suivis avant/après ce commit, les chemins qu'il vient de
    faire passer sous suivi git — jamais détrackés automatiquement ICI (seul
    l'agent, au fait du script qu'il va ensuite éventuellement lancer, sait
    s'il doit le faire) : seulement remontés en log et à l'agent via le
    bloc de prompt (`lancer_claude`), pour qu'il reste vigilant avant un
    script qui se terminerait par une opération git destructrice.

    Best-effort, comme `_avertissement_succes_sans_commit`/
    `_commits_au_dela_sauvegarde` plus bas dans ce fichier : toute erreur à
    n'importe quelle étape (dépôt inaccessible, `git add`/`commit` en
    échec...) retourne (None, ()) sans jamais lever — l'appelant retombe
    alors sur la consigne de prompt historique qui demande à l'agent de
    faire lui-même cette sauvegarde (point 3 de l'issue #846), journalisée
    ici en `log.warning` pour que l'échec reste visible sans jamais bloquer
    l'issue.

    Retourne (sha du commit créé ou None, tuple des chemins auparavant non
    suivis que ce commit a mis sous suivi — vide si aucun ou si non
    déterminable)."""
    try:
        avant = subprocess.run(
            ["git", "status", "--porcelain"],
            cwd=cwd_effectif, capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=30,
        )
        non_suivis_avant = {
            ligne[3:] for ligne in avant.stdout.splitlines() if ligne.startswith("??")
        } if avant.returncode == 0 else set()

        ajout = subprocess.run(
            ["git", "add", "-A"], cwd=cwd_effectif, capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=120,
        )
        if ajout.returncode != 0:
            log.warning(
                f"  ⚠ Issue #{numero} : commit de sauvegarde par le watcher — "
                f"'git add -A' en échec ({ajout.stderr.strip()}) — repli sur la "
                f"consigne de prompt habituelle (issue #846)."
            )
            return None, ()

        slug = re.sub(r'[^a-z0-9]+', '-', titre.lower()).strip('-')[:50].strip('-') or "sans-titre"
        commit = subprocess.run(
            ["git", "commit", "--allow-empty", "-m", f"avant-{numero}-{slug}"],
            cwd=cwd_effectif, capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=30,
        )
        if commit.returncode != 0:
            log.warning(
                f"  ⚠ Issue #{numero} : commit de sauvegarde par le watcher — "
                f"'git commit' en échec ({commit.stderr.strip()}) — repli sur la "
                f"consigne de prompt habituelle (issue #846)."
            )
            return None, ()

        sha = _tete_git(cwd_effectif)
        if sha is None:
            log.warning(
                f"  ⚠ Issue #{numero} : commit de sauvegarde par le watcher — "
                f"SHA introuvable juste après le commit — repli sur la consigne "
                f"de prompt habituelle (issue #846)."
            )
            return None, ()

        apres = subprocess.run(
            ["git", "status", "--porcelain"],
            cwd=cwd_effectif, capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=30,
        )
        non_suivis_apres = {
            ligne[3:] for ligne in apres.stdout.splitlines() if ligne.startswith("??")
        } if apres.returncode == 0 else set()
        nouveaux_suivis = tuple(sorted(non_suivis_avant - non_suivis_apres))

        log.info(
            f"  ✓ Issue #{numero} : commit de sauvegarde watcher {sha[:12]}."
            + (f" Met sous suivi des chemins auparavant non suivis : "
               f"{', '.join(nouveaux_suivis)} — garde-fou backup/reset, voir "
               f"consignes/globales.md." if nouveaux_suivis else "")
        )
        return sha, nouveaux_suivis
    except (OSError, subprocess.SubprocessError) as e:
        log.warning(
            f"  ⚠ Issue #{numero} : commit de sauvegarde par le watcher — "
            f"exception ({e}) — repli sur la consigne de prompt habituelle "
            f"(issue #846)."
        )
        return None, ()


def _depot_est_propre(rep: Path, timeout: int = 10) -> tuple[bool, str]:
    """Vrai si `rep` n'a aucune modification non enregistrée (`git status
    --porcelain` vide) — garde-fou supplémentaire utilisé par le
    rafraîchissement automatique FACULTATIF au démarrage de new_issue.py
    (issue #868, `exiger_propre` de rafraichir_depot ci-dessous) : une copie
    personnalisée par un tiers ne doit jamais être touchée, même dans les cas
    où `git pull --ff-only` resterait lui-même sans danger (fichiers modifiés
    non concernés par la mise à jour). Toute impossibilité de vérifier
    (erreur, délai dépassé) est traitée par prudence comme « pas propre »."""
    try:
        res = subprocess.run(
            ["git", "status", "--porcelain"],
            cwd=rep, capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=timeout,
        )
    except (OSError, subprocess.SubprocessError) as e:
        return False, f"impossible de vérifier l'état du dépôt ({e})"
    if res.returncode != 0:
        return False, "impossible de vérifier l'état du dépôt (git status en échec)"
    if res.stdout.strip():
        return False, "modifications locales non enregistrées"
    return True, ""


def _fichiers_modifies_par_pull(rep: Path, sha_avant: str, sha_apres: str, timeout: int = 10) -> list[str]:
    """Liste des fichiers changés par un rafraîchissement réel (`git diff
    --name-only` entre les deux SHA) — best-effort, pour affichage seulement
    (issue #868) : liste vide si la commande échoue, jamais d'exception."""
    try:
        res = subprocess.run(
            ["git", "diff", "--name-only", sha_avant, sha_apres],
            cwd=rep, capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=timeout,
        )
    except (OSError, subprocess.SubprocessError):
        return []
    if res.returncode != 0:
        return []
    return [l for l in res.stdout.splitlines() if l.strip()]


def _chemin_verrou_index_git(rep: Path) -> Path:
    """Chemin réel du verrou d'index git (`index.lock`) pour `rep` — résolu
    via `git rev-parse --git-dir` plutôt que `rep/.git/index.lock` en dur,
    pour rester correct si `rep` est un worktree lié (l'index y vit sous
    `.git/worktrees/<nom>/`, pas sous `.git/` directement). Repli best-effort
    sur `rep/.git/index.lock` si la commande échoue (issue #872) — ne lève
    jamais."""
    try:
        res = subprocess.run(
            ["git", "rev-parse", "--git-dir"],
            cwd=rep, capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=10,
        )
        if res.returncode == 0 and res.stdout.strip():
            git_dir = Path(res.stdout.strip())
            if not git_dir.is_absolute():
                git_dir = rep / git_dir
            return git_dir / "index.lock"
    except (OSError, subprocess.SubprocessError):
        pass
    return rep / ".git" / "index.lock"


def _arreter_arbre_pull(proc: subprocess.Popen) -> bool:
    """Arrête PROPREMENT tout l'arbre de process d'un `git pull` ayant dépassé
    son délai (issue #872), plutôt que son seul process de tête : d'après la
    documentation Python (établi), `subprocess.run(..., timeout=…)` ne tue
    QUE le process qu'il a lui-même lancé via `Popen.kill()` — tout
    sous-process que `git pull` aurait engendré (assistant d'identification,
    transport HTTPS/SSH séparé) n'est PAS visé et peut continuer à tourner,
    voire terminer le fetch/fast-forward après coup. C'est l'explication la
    plus plausible du faux « échec » constaté sur un PC Windows alors que le
    dépôt avait bien avancé (SUPPOSÉ : jamais confirmé faute de pouvoir
    reproduire ce cas depuis cet environnement Linux). `_lancer_git_pull`
    ci-dessous lance donc `git` dans un groupe de process dédié
    (`start_new_session` POSIX / `CREATE_NEW_PROCESS_GROUP` Windows), pour
    que cette fonction puisse cibler tout le groupe et pas seulement son PID
    de tête.

    Retourne True si l'arrêt du groupe est CONFIRMÉ (tué avec succès, ou déjà
    mort au moment de l'appel) — seul cas où l'appelant peut ensuite
    considérer un `index.lock` laissé par CETTE tentative comme périmé avec
    certitude plutôt que par simple supposition d'ancienneté. False si
    l'arrêt n'a pas pu être confirmé (droits refusés, `taskkill` en échec) :
    l'appelant doit alors s'abstenir de toucher à un verrou résiduel."""
    pid = proc.pid
    confirme = False
    try:
        if os.name == "nt":
            res = subprocess.run(
                ["taskkill", "/PID", str(pid), "/T", "/F"],
                capture_output=True, text=True, timeout=10,
            )
            confirme = res.returncode == 0
        else:
            try:
                os.killpg(pid, signal.SIGKILL)
                confirme = True
            except ProcessLookupError:
                confirme = True  # déjà mort entre le TimeoutExpired et cet appel
            except PermissionError as e:
                log.warning(f"  [pull] os.killpg refusé pour l'arbre du pull (PID {pid}) : {e}")
    except (OSError, subprocess.SubprocessError) as e:
        log.warning(f"  [pull] arrêt de l'arbre du pull (PID {pid}) : exception inattendue ({e}).")
    try:
        proc.wait(timeout=5)
    except Exception:
        try:
            proc.kill()
            proc.wait(timeout=5)
        except Exception:
            pass
    return confirme


def _lancer_git_pull(cmd: list[str], rep: Path, timeout: int) -> tuple[subprocess.CompletedProcess, bool, bool]:
    """Lance `cmd` (`git pull …`) dans `rep` via `Popen` plutôt que
    `subprocess.run(timeout=…)`, pour garder la main sur le process en cas de
    dépassement de délai et pouvoir arrêter tout son arbre proprement (issue
    #872, voir `_arreter_arbre_pull`). Retourne (résultat, délai_dépassé,
    arret_confirme) : `arret_confirme` vaut toujours True si `délai_dépassé`
    est False (aucun arrêt forcé n'a eu lieu)."""
    kwargs = dict(cwd=rep, text=True, encoding="utf-8", errors="replace",
                  stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if os.name == "nt":
        kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
    else:
        kwargs["start_new_session"] = True
    proc = subprocess.Popen(cmd, **kwargs)
    try:
        stdout, stderr = proc.communicate(timeout=timeout)
        return subprocess.CompletedProcess(cmd, proc.returncode, stdout, stderr), False, True
    except subprocess.TimeoutExpired:
        arret_confirme = _arreter_arbre_pull(proc)
        try:
            stdout, stderr = proc.communicate(timeout=5)
        except Exception:
            stdout, stderr = "", ""
        code = proc.returncode if proc.returncode is not None else -1
        return subprocess.CompletedProcess(cmd, code, stdout, stderr), True, arret_confirme


def rafraichir_depot(rep: Path, dry_run: bool = False, remote: str | None = None,
                      branche: str | None = None, timeout: int = 60,
                      exiger_propre: bool = False,
                      avec_liste_fichiers: bool = False) -> dict:
    """Best-effort : rafraîchit le clone local via `git pull --ff-only` en début
    de cycle, pour qu'un watcher (CCL/CCW) travaille automatiquement sur le code
    le plus récent poussé sur origin, sans git pull manuel (issue #185).

    Sécurité par construction — `--ff-only` ne peut RIEN écraser :
      • historique local et distant non divergés → avance en fast-forward ;
      • déjà à jour ou local en avance (commits locaux poussables) → « Already up
        to date », aucune action ;
      • historique DIVERGÉ (backup+fix commité localement par CCL/CCW, en attente
        de push/revue par Alain) → le pull échoue proprement, RIEN n'est écrasé
        ni perdu ; on poursuit simplement sur le code local existant.

    Jamais bloquant : divergence, réseau indisponible ou dossier hors dépôt git
    sont journalisés (message distinct selon la cause) sans faire échouer le
    cycle — le pull est un confort de fraîcheur, pas une précondition.

    En dry-run, on n'altère pas l'arbre de travail local : on se contente de
    signaler ce qui serait fait (cohérent avec le reste du mode simulation).

    Paramètres ajoutés par l'issue #868 (réutilisation par
    `tenter_maj_auto_demarrage()` ci-dessous, pour new_issue.py) — tous
    facultatifs, défauts strictement inchangés pour l'appel historique
    (watcher.py, cycle de watcher) :
      • `remote`/`branche` : si renseignés, suivis au lieu du remote/branche
        par défaut du dépôt (`git pull --ff-only <remote> <branche>` plutôt
        que `git pull --ff-only`) — utile si l'installation locale a sa
        propre branche mais veut malgré tout suivre celle d'Alain ;
      • `timeout` : délai maximum (s) du `git pull`, 60 par défaut (comme
        avant) ;
      • `exiger_propre` : si True, vérifie D'ABORD l'absence de modifications
        non enregistrées (`_depot_est_propre`) et renonce sans même tenter le
        pull si le dépôt n'est pas propre — par défaut False (comportement
        historique inchangé : git pull --ff-only gère déjà seul les cas où
        une modification locale serait écrasée) ;
      • `avec_liste_fichiers` : si True, calcule la liste des fichiers changés
        par un rafraîchissement réel (git diff --name-only) — coût
        supplémentaire négligeable, seulement payé quand demandé.

    Comportement revu par l'issue #872 (faux « échec » constaté sur un PC
    Windows au démarrage de session alors que le dépôt avait bien avancé) :
      • un `index.lock` déjà présent AVANT la tentative (opération git
        concurrente, ou résidu non nettoyé d'un lancement précédent) fait
        renoncer sans tenter le pull — comme `exiger_propre` ci-dessus,
        jamais de nettoyage de ce qu'on n'a pas soi-même posé ;
      • si le délai est dépassé mais que HEAD a malgré tout avancé (constaté
        possible, voir `_arreter_arbre_pull`), le statut renvoyé est "maj",
        pas "echec" — plus de fausse alarme pour une mise à jour réussie ;
      • si le délai est dépassé SANS avancée et qu'un `index.lock` subsiste,
        il n'est supprimé QUE si `_arreter_arbre_pull` a confirmé l'arrêt du
        process qui l'a posé (donc forcément CETTE tentative, puisqu'aucun
        verrou ne préexistait) — jamais par simple ancienneté supposée ;
      • le dict retourné porte désormais toujours une clé "cause" (None si
        sans objet) parmi "propre"/"divergence"/"verrou"/"reseau"/
        "verrou_incertain"/"etat_incertain"/"autre" — "reseau" signale aux
        appelants (`tenter_maj_auto_demarrage`) un échec jugé transitoire,
        qui vaut la peine d'être retenté.

    Retourne désormais toujours un dict structuré — {"statut": …, "message":
    …, "cause": …} au minimum, "fichiers"/"sha_avant"/"sha_apres" en plus pour
    "maj" — ignoré par l'appel historique (watcher.py) mais exploité par
    `tenter_maj_auto_demarrage()` pour l'affichage dans l'interface."""
    if not rep.is_dir():
        return {"statut": "echec", "message": f"{rep} n'existe pas.", "cause": "chemin"}
    if not _est_depot_git(rep):
        log.debug(f"  [pull] {rep} n'est pas un dépôt git — rafraîchissement ignoré.")
        return {"statut": "ignore", "message": f"{rep} n'est pas un dépôt git.", "cause": None}

    if dry_run:
        log.info(f"  [DRY-RUN] [pull] git pull --ff-only serait lancé dans {rep}.")
        return {"statut": "ignore", "message": "dry-run : aucune action.", "cause": None}

    if exiger_propre:
        propre, raison = _depot_est_propre(rep)
        if not propre:
            log.info(f"  [pull] {rep} : ignoré — {raison}. Poursuite sur le code local.")
            return {"statut": "ignore", "message": raison, "cause": "propre"}

    verrou = _chemin_verrou_index_git(rep)
    if verrou.exists():
        message = (f"verrou git ({verrou.name}) déjà présent dans {rep} — opération git "
                    "concurrente ou précédente non terminée, aucune tentative.")
        log.info(f"  [pull] {rep} : ignoré — {message} Poursuite sur le code local.")
        return {"statut": "ignore", "message": message, "cause": "verrou"}

    tete_avant = _tete_git(rep)

    cmd = ["git", "pull", "--ff-only"]
    if remote or branche:
        cmd.append(remote or "origin")
        if branche:
            cmd.append(branche)

    try:
        res, delai_depasse, arret_confirme = _lancer_git_pull(cmd, rep, timeout)
    except Exception as e:
        log.warning(f"  [pull] échoué : {e} — poursuite sur le code local.")
        return {"statut": "echec", "message": str(e), "cause": "autre"}

    if delai_depasse:
        # Délai dépassé : comparer HEAD avant/après plutôt que de conclure
        # trop vite à un échec — le process arrêté a pu laisser le dépôt
        # avancé malgré tout (issue #872, voir _arreter_arbre_pull).
        tete_apres = _tete_git(rep)
        if tete_avant and tete_apres and tete_avant != tete_apres:
            log.info(f"  [pull] {rep} mis à jour malgré le délai dépassé ({timeout}s) : "
                     f"{tete_avant[:7]} → {tete_apres[:7]}.")
            fichiers = (_fichiers_modifies_par_pull(rep, tete_avant, tete_apres)
                        if avec_liste_fichiers else [])
            return {"statut": "maj",
                    "message": f"{tete_avant[:7]} → {tete_apres[:7]}, malgré un délai de {timeout}s dépassé",
                    "fichiers": fichiers, "sha_avant": tete_avant, "sha_apres": tete_apres, "cause": None}

        if verrou.exists():
            if not arret_confirme:
                log.warning(f"  [pull] {rep} : verrou {verrou.name} résiduel après délai dépassé, "
                            "arrêt du process NON confirmé — laissé en l'état.")
                return {"statut": "echec",
                        "message": (f"délai dépassé ({timeout}s) sur git pull, verrou {verrou.name} résiduel "
                                    "sans confirmation que le process git est bien arrêté — vérifier "
                                    "manuellement avant de retenter."),
                        "cause": "verrou_incertain"}
            try:
                verrou.unlink()
                log.warning(f"  [pull] {rep} : verrou {verrou.name} résiduel de cette tentative "
                            "supprimé — arrêt du process confirmé, aucun verrou ne préexistait.")
            except OSError as e:
                log.warning(f"  [pull] {rep} : suppression du verrou {verrou.name} résiduel impossible ({e}).")
                return {"statut": "echec",
                        "message": (f"délai dépassé ({timeout}s) sur git pull, verrou {verrou.name} résiduel "
                                    f"non supprimable ({e}) — vérifier/nettoyer à la main avant de retenter."),
                        "cause": "verrou_incertain"}
            propre_apres, raison_sale = _depot_est_propre(rep)
            if not propre_apres:
                log.warning(f"  [pull] {rep} : état incertain après arrêt du pull en délai dépassé "
                            f"({raison_sale}).")
                return {"statut": "echec",
                        "message": (f"délai dépassé ({timeout}s) sur git pull, arbre de travail modifié de "
                                    f"façon incertaine après l'arrêt ({raison_sale}) — vérifier à la main "
                                    "avant de retenter."),
                        "cause": "etat_incertain"}

        message = f"délai dépassé ({timeout}s) sur git pull dans {rep} (réseau lent ?), aucune avancée, dépôt resté propre."
        log.warning(f"  [pull] {rep} : délai dépassé sans avancée (réseau lent ?) — dépôt resté propre, "
                    "poursuite sur le code local.")
        return {"statut": "ignore", "message": message, "cause": "reseau"}

    if res.returncode == 0:
        # Détection avancement locale-indépendante : comparer HEAD avant/après
        # plutôt que le message git (« Mise à jour … » contient « à jour »).
        tete_apres = _tete_git(rep)
        if tete_avant and tete_apres and tete_avant != tete_apres:
            log.info(f"  [pull] {rep} mis à jour ({tete_avant[:7]} → {tete_apres[:7]}).")
            fichiers = (_fichiers_modifies_par_pull(rep, tete_avant, tete_apres)
                        if avec_liste_fichiers else [])
            return {"statut": "maj", "message": f"{tete_avant[:7]} → {tete_apres[:7]}",
                    "fichiers": fichiers, "sha_avant": tete_avant, "sha_apres": tete_apres, "cause": None}
        else:
            log.debug(f"  [pull] {rep} déjà à jour.")
            return {"statut": "a_jour", "message": "déjà à jour.", "cause": None}

    # Échec : distinguer la cause pour un message clair et actionnable.
    err = (res.stderr + "\n" + res.stdout).strip()
    err_bas = err.lower()
    if "fast-forward" in err_bas or "diverg" in err_bas:
        message = ("commits locaux non poussés (fast-forward impossible — "
                    "backup/fix en attente de revue ?)")
        log.info("  [pull] ignoré : commits locaux non poussés (fast-forward impossible — "
                 "backup/fix en attente de revue ?) — pensez à git push. Poursuite sur le code local.")
        return {"statut": "ignore", "message": message, "cause": "divergence"}
    elif ("could not resolve host" in err_bas or "connection" in err_bas
          or "unable to access" in err_bas or "timed out" in err_bas
          or "network is unreachable" in err_bas):
        # Rien n'a avancé mais rien n'a été touché non plus (échec immédiat,
        # avant toute écriture) : état sûr, donc "ignore" plutôt que "echec"
        # (issue #872) — et cause "reseau", pour que tenter_maj_auto_demarrage
        # retente après une courte pause plutôt que de l'enterrer.
        premiere = err.splitlines()[0] if err else "réseau indisponible"
        log.warning(f"  [pull] ignoré : réseau indisponible ({premiere}) — poursuite sur le code local.")
        return {"statut": "ignore", "message": f"réseau indisponible ({premiere})", "cause": "reseau"}
    else:
        premiere = err.splitlines()[0] if err else "erreur inconnue"
        log.warning(f"  [pull] échoué : {premiere} — poursuite sur le code local.")
        return {"statut": "echec", "message": premiere, "cause": "autre"}


TIMEOUT_MAJ_AUTO_DEMARRAGE = 30  # secondes — défaut si MAJ_AUTO_DEPOT_DELAI
# est absent/invalide dans identite_locale.conf (issue #872). Remplace
# l'ancien délai fixe de 8s (issue #868), bien trop court : constaté sur un
# PC Windows, à l'ouverture de session, un délai de 8s déclenchait un faux
# « échec » alors que git pull avait le temps de terminer juste après —
# réseau, antivirus et autres tâches de démarrage ralentissent probablement
# git à ce moment précis (SUPPOSÉ, cohérent avec l'observation mais non
# vérifié directement). Reste réglable (MAJ_AUTO_DEPOT_DELAI) pour qui a
# besoin d'un délai différent.

TENTATIVES_MAJ_AUTO_DEMARRAGE = 2  # une nouvelle tentative après la première
# (issue #872), uniquement si l'échec est jugé transitoire (cause "reseau" —
# délai dépassé ou réseau indisponible) : au démarrage de session, le réseau
# peut devenir disponible quelques secondes après le premier essai.

PAUSE_RETENTATIVE_MAJ_AUTO_DEMARRAGE = 5  # secondes d'attente avant de retenter.


def _delai_maj_auto_demarrage() -> int:
    """Délai (s) du `git pull` de `tenter_maj_auto_demarrage`, lu dans
    `MAJ_AUTO_DEPOT_DELAI` de `identite_locale.conf` (issue #872) — à défaut,
    ou si la valeur n'est pas un entier strictement positif, repli sur
    `TIMEOUT_MAJ_AUTO_DEMARRAGE` (30s), journalisé en warning dans ce dernier
    cas pour signaler un réglage mal formé plutôt que de l'ignorer en
    silence."""
    brut = identite.valeur_locale("MAJ_AUTO_DEPOT_DELAI", "").strip()
    if not brut:
        return TIMEOUT_MAJ_AUTO_DEMARRAGE
    try:
        valeur = int(brut)
    except ValueError:
        log.warning(f"MAJ_AUTO_DEPOT_DELAI={brut!r} dans identite_locale.conf n'est pas un entier — "
                    f"{TIMEOUT_MAJ_AUTO_DEMARRAGE}s (défaut) utilisé.")
        return TIMEOUT_MAJ_AUTO_DEMARRAGE
    if valeur <= 0:
        log.warning(f"MAJ_AUTO_DEPOT_DELAI={valeur} dans identite_locale.conf doit être positif — "
                    f"{TIMEOUT_MAJ_AUTO_DEMARRAGE}s (défaut) utilisé.")
        return TIMEOUT_MAJ_AUTO_DEMARRAGE
    return valeur


def tenter_maj_auto_demarrage(rep: Path | None = None) -> dict:
    """Tentative de mise à jour automatique du dépôt de l'outil au lancement
    de new_issue.py (issue #868) — équivalent, pour une installation locale
    sans service CCW, du rafraîchissement que le watcher fait déjà lui-même en
    début de cycle (`rafraichir_depot` ci-dessus). Réglage FACULTATIF,
    désactivé par défaut : aucun changement de comportement pour les
    installations existantes d'Alain (ThinkPad, PC fixe) tant que rien n'est
    ajouté dans `identite_locale.conf`.

    Réglages lus dans `identite_locale.conf` (racine du dépôt, gitignoré,
    hors de configs/*.conf — voir identite.py, issue #859) :
      • `MAJ_AUTO_DEPOT = oui` : active la fonctionnalité (toute autre valeur,
        ou absence de la clé, la laisse désactivée) ;
      • `MAJ_AUTO_DEPOT_REMOTE` / `MAJ_AUTO_DEPOT_BRANCHE` (facultatifs) :
        dépôt distant et branche à suivre, si différents de ceux déjà
        configurés dans le dépôt — pensé pour un ami qui personnalise sa
        propre copie sur sa propre branche mais veut malgré tout pouvoir
        suivre les mises à jour d'Alain sans y toucher. Forme choisie la plus
        simple : si l'une des deux clés est renseignée, la commande devient
        `git pull --ff-only <remote ou "origin"> <branche>` (branche omise si
        seule MAJ_AUTO_DEPOT_REMOTE est renseignée) plutôt que le `git pull
        --ff-only` sans argument utilisé par défaut ;
      • `MAJ_AUTO_DEPOT_DELAI` (facultatif, issue #872) : délai (s) du `git
        pull`, 30 par défaut (`TIMEOUT_MAJ_AUTO_DEMARRAGE`) — voir
        `_delai_maj_auto_demarrage`.

    Réutilise rafraichir_depot() ci-dessus sans dupliquer sa logique, avec
    des réglages supplémentaires propres à ce contexte de démarrage
    d'interface (plutôt qu'à un cycle de watcher) : `exiger_propre=True` (une
    copie personnalisée ne doit JAMAIS être altérée, y compris dans les cas
    où le pull resterait lui-même sans danger) et le délai de
    `_delai_maj_auto_demarrage` ci-dessus.

    Nouveau en #872 : jusqu'à `TENTATIVES_MAJ_AUTO_DEMARRAGE` essais, avec une
    pause de `PAUSE_RETENTATIVE_MAJ_AUTO_DEMARRAGE` entre deux, mais
    UNIQUEMENT quand le résultat porte la cause "reseau" (délai dépassé ou
    réseau indisponible, jugés transitoires au démarrage de session) — jamais
    retenté pour une modification locale, une divergence ou un verrou, qui ne
    changeront pas d'un essai à l'autre.

    Retourne toujours un dict (jamais d'exception) — {"statut": "desactive",
    "message": None} si le réglage est absent/désactivé, sinon le dict
    structuré de rafraichir_depot (statut parmi "a_jour"/"maj"/"ignore"/
    "echec"), "fichiers" renseigné pour "maj"."""
    if rep is None:
        rep = DOSSIER_SCRIPT

    actif = identite.valeur_locale("MAJ_AUTO_DEPOT", "").strip().lower()
    if actif not in ("true", "1", "oui", "yes", "vrai"):
        return {"statut": "desactive", "message": None}

    remote = identite.valeur_locale("MAJ_AUTO_DEPOT_REMOTE").strip() or None
    branche = identite.valeur_locale("MAJ_AUTO_DEPOT_BRANCHE").strip() or None
    delai = _delai_maj_auto_demarrage()

    resultat = {}
    for tentative in range(1, TENTATIVES_MAJ_AUTO_DEMARRAGE + 1):
        resultat = rafraichir_depot(
            rep, remote=remote, branche=branche,
            timeout=delai, exiger_propre=True,
            avec_liste_fichiers=True,
        )
        if resultat.get("cause") != "reseau" or tentative == TENTATIVES_MAJ_AUTO_DEMARRAGE:
            break
        log.info(f"  [maj auto démarrage] tentative {tentative}/{TENTATIVES_MAJ_AUTO_DEMARRAGE} "
                 f"ignorée ({resultat.get('message')}) — nouvel essai dans "
                 f"{PAUSE_RETENTATIVE_MAJ_AUTO_DEMARRAGE}s (réseau pas encore prêt ?).")
        time.sleep(PAUSE_RETENTATIVE_MAJ_AUTO_DEMARRAGE)
    return resultat


def _lister_worktrees_secondaires(rep_travail: Path = None) -> list[dict]:
    """Liste les worktrees git du projet AUTRES que le worktree principal
    (`rep_travail`, par défaut `CFG.rep_travail`) — les répertoires frères
    créés pour la parallélisation mode_write (issue #337), via `git worktree
    list --porcelain`. Chaque entrée : {"chemin": str, "branche": str}.

    Paramètre explicite (plutôt que le seul `CFG` global) depuis l'issue
    #569 : permet à l'interface web (app/git_etat.py) de réutiliser cette
    fonction pour lister les worktrees de N'IMPORTE QUEL projet, pas
    seulement celui du watcher courant.

    Best-effort : dossier absent ou pas un dépôt git, ou toute erreur
    d'exécution git → liste vide, jamais d'exception propagée."""
    if rep_travail is None:
        rep_travail = CFG.rep_travail
    if not rep_travail.is_dir() or not _est_depot_git(rep_travail):
        return []
    try:
        res = subprocess.run(
            ["git", "-C", str(rep_travail), "worktree", "list", "--porcelain"],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=15,
        )
    except (OSError, subprocess.SubprocessError):
        return []
    if res.returncode != 0:
        return []

    worktrees: list[dict] = []
    courant: dict = {}
    for ligne in res.stdout.splitlines():
        if not ligne.strip():
            if courant:
                worktrees.append(courant)
                courant = {}
            continue
        cle, sep, valeur = ligne.partition(" ")
        if cle == "worktree":
            courant = {"chemin": valeur}
        elif cle == "branch":
            courant["branche"] = valeur.removeprefix("refs/heads/")
    if courant:
        worktrees.append(courant)

    principal = str(rep_travail.resolve())
    return [
        w for w in worktrees
        if w.get("chemin") and str(Path(w["chemin"]).resolve()) != principal
    ]


def verifier_accumulation_worktrees() -> None:
    """Alerte accumulation de worktrees (issue #432) : appelée en début de
    cycle, juste après `rafraichir_depot()`. Les worktrees créés pour la
    parallélisation mode_write (issue #337) ne sont jamais supprimés
    automatiquement — Alain merge et nettoie manuellement (`git worktree
    remove` + `git branch -d`, cf. WORKTREES.md §3). Sans signal, ils
    peuvent s'accumuler silencieusement.

    Au-delà de `CFG.seuil_alerte_worktrees` worktrees secondaires actifs
    (défaut 3), émet un log.warning listant chemin + branche de chacun, à
    CHAQUE cycle tant que le nombre reste au-dessus du seuil. En dessous,
    silence total — pas de log superflu. Pas de notification bureau,
    volontairement : un WARNING dans le journal watcher suffit, visible
    depuis l'onglet Journal de l'interface web."""
    secondaires = _lister_worktrees_secondaires()
    if len(secondaires) <= CFG.seuil_alerte_worktrees:
        return
    detail = "; ".join(
        f"{w['chemin']} (branche {w.get('branche', '?')})" for w in secondaires
    )
    log.warning(
        f"⚠️  {len(secondaires)} worktrees git actifs pour {CFG.nom} "
        f"(seuil {CFG.seuil_alerte_worktrees}) — pensez à merger/nettoyer "
        f"(git worktree remove + git branch -d) : {detail}"
    )


def verifier_plafond_max_write_parallele() -> None:
    """Plafonnement défensif de MAX_WRITE_PARALLELE (issue #568) : le slider de
    l'onglet Configuration ne peut produire qu'une valeur entre 1 et 4, mais
    rien n'empêche Alain (ou un futur oubli) d'écrire directement une valeur
    ≥ 5 dans le .conf. `charger_config` a déjà plafonné `CFG.max_write_parallele`
    à 4 pour l'exécution en cours — le .conf lui-même n'est JAMAIS modifié
    (règle absolue du projet). Cette fonction, appelée en début de cycle,
    se contente de signaler l'écart tant qu'il persiste : un log.warning à
    CHAQUE cycle plutôt qu'une fois puis silence, cohérent avec
    `verifier_accumulation_worktrees` ci-dessus."""
    if CFG.max_write_parallele_brut <= 4:
        return
    log.warning(
        f"⚠️  MAX_WRITE_PARALLELE={CFG.max_write_parallele_brut} dans le .conf de {CFG.nom} "
        f"dépasse le plafond de 4 — 4 utilisé pour cette exécution (le .conf n'est jamais "
        f"modifié automatiquement ; corrigez-le à la main ou via le slider de l'onglet "
        f"Configuration)."
    )


# Limite explicite du nombre d'issues ouvertes lues par `gh issue list`
# (issue #971) : sans `--limit`, la CLI tronque silencieusement à 30
# résultats. Comme le filtre `--label` côté GitHub a été retiré ci-dessous
# (voir lister_issues), cette limite s'applique désormais à TOUTES les
# issues ouvertes du dépôt, tous labels confondus — largement au-dessus de
# ce qu'un seul dépôt du bridge accumule en pratique.
LIMITE_ISSUES_LISTE = 500


def lister_issues():
    """Retourne la liste des issues (label du projet) ouvertes, ou None si
    l'appel `gh` lui-même a échoué (issue #952) — DISTINCT d'une liste VIDE
    (`[]`, appel réussi, aucune issue trouvée). Avant cette distinction, un
    simple échec réseau/GitHub (code de retour non nul, exception) rendait
    `[]`, indiscernable d'une vraie liste vide pour l'appelant (`main()`) :
    une issue en needs-human se voyait alors déclarée disparue (fermeture
    manuelle supposée, à tort) et l'auto-extinction comptait la panne comme
    de l'inactivité — vécu le 24/11/2026 (coupure internet ~14:10-14:35) sur
    alchess et rummikub. Voir ARCHITECTURE.md pour le détail complet du
    traitement de ce None par `main()`.

    Depuis l'issue #971, l'appel `gh` ci-dessous NE filtre PLUS par
    `--label` côté GitHub : le 02/12/2026, cette recherche filtrée s'est
    révélée parfois incomplète ou vide côté serveur, sans la moindre erreur
    (issues #968, #970, #513), alors que la liste SANS filtre de label
    renvoyait bien tout. On lit donc ICI toutes les issues ouvertes (tous
    labels, limite explicite `LIMITE_ISSUES_LISTE`), et le filtre sur
    `CFG.label` est fait juste en dessous, côté watcher, en Python — voir
    ARCHITECTURE.md §17.7 pour le détail et le contrôle de comparaison
    associé (`verifier_filtre_label_github`)."""
    try:
        res = subprocess.run(
            ["gh", "issue", "list",
             "--repo", CFG.depot,
             "--state", "open",
             "--limit", str(LIMITE_ISSUES_LISTE),
             "--json", "number,title,body,labels,createdAt,author"],
            capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=30
        )
        if res.returncode != 0:
            log.error(f"Erreur gh issue list : {res.stderr.strip()}")
            return None
        issues = json.loads(res.stdout)
        # Filtre sur le label du watcher (issue #971) : remplace le
        # `--label CFG.label` retiré de l'appel `gh` ci-dessus — fait ici,
        # côté Python, sur la liste COMPLÈTE (non filtrée par GitHub).
        issues_label = [
            i for i in issues
            if any(l.get("name", "") == CFG.label for l in i.get("labels", []))
        ]
        # Contrôle de comparaison, best-effort et espacé (issue #971) : ne
        # modifie jamais `issues_label` ni le comportement qui suit — voir
        # verifier_filtre_label_github() pour le détail (silencieux en cas
        # d'erreur, appelé au plus une fois toutes les ~5 minutes).
        verifier_filtre_label_github(issues_label)
        issues = issues_label
        # Garde-fou supplémentaire, en amont (issue #477) : ignore
        # silencieusement (pas de log, pas de tentative de traitement) toute
        # issue ne portant ni 'for-linux' ni 'for-windows'. Certains dépôts
        # (ex. FF_Galerie) génèrent leurs propres issues applicatives
        # (alertes, bugs détectés en production) qui ne sont pas destinées au
        # bridge. Le filtre existant sur CFG.label (juste au-dessus) reste
        # inchangé — celui-ci est un filet de sécurité additionnel.
        issues = [
            i for i in issues
            if any(l.get("name", "") in ("for-linux", "for-windows")
                   for l in i.get("labels", []))
        ]
        # Garde-fou explicite sur l'AUTEUR (issue #563, cf. auteurs_autorises()
        # en tête de fichier — issue #859). Contrairement au filtre #477
        # ci-dessus, une issue rejetée ici N'EST PAS un simple non-match
        # anodin : elle porte les BONS labels (donc a été labellisée par
        # quelqu'un ayant les droits d'écriture sur le dépôt) mais ne vient
        # pas d'un auteur autorisé — un événement digne d'attention, d'où le
        # log.warning explicite plutôt qu'un filtrage silencieux.
        autorises = auteurs_autorises()
        issues_autorisees = []
        for i in issues:
            auteur = (i.get("author") or {}).get("login", "")
            if auteur and auteur in autorises:
                issues_autorisees.append(i)
            else:
                log.warning(
                    f"Issue #{i.get('number')} ignorée : auteur '{auteur}' non "
                    f"autorisé (labels valides mais hors {sorted(autorises)}) — "
                    f"issue #563."
                )
        issues = issues_autorisees
        # Tri FIFO explicite : la plus ancienne issue en premier (issue #134).
        # createdAt est un timestamp ISO 8601 UTC (…Z), donc l'ordre
        # lexicographique croissant équivaut à l'ordre chronologique croissant.
        # On trie côté Python plutôt que via --order/--sort de gh pour rester
        # robuste aux différences de version de la CLI.
        issues.sort(key=lambda i: i.get("createdAt", ""))
        return issues
    except Exception as e:
        log.error(f"Exception lister_issues : {e}")
        return None


# ─── Contrôle de la recherche filtrée par label GitHub (issue #971) ───────────
# Incidents du 02/12/2026 : `gh issue list --label <label> --state open`
# (l'ANCIENNE requête, retirée de lister_issues() ci-dessus) a renvoyé une
# liste incomplète ou vide à deux reprises, sans la moindre erreur — alors
# que `gh issue list --state open` (sans filtre de label) renvoyait bien
# toutes les issues, avec leur label correct. lister_issues() se fie
# désormais à cette seconde requête (voir plus haut) ; ce qui suit est un
# simple CONTRÔLE qui reproduit l'ancienne requête à intervalle espacé pour
# détecter et signaler le défaut, SANS jamais influencer ce que le watcher
# traite. Voir ARCHITECTURE.md §17.7.

# « De l'ordre de cinq minutes » (demande de l'issue #971) — jamais à chaque
# cycle de 10s.
INTERVALLE_CONTROLE_FILTRE_LABEL_S = 300

# Délai de grâce (issue #975) : une issue plus récente que ce délai est
# ignorée par la comparaison ci-dessous, même si elle manque de la liste
# filtrée. Cause observée les 02 et 03/12/2026 : la recherche filtrée de
# GitHub met quelques secondes à quelques dizaines de secondes à indexer une
# issue toute neuve (délai normal), ce qui déclenchait un avertissement et
# une notification à presque chaque dépôt d'issue — trompeur, car le watcher
# traite déjà correctement ces issues via la liste complète (seule l'alerte
# était en cause). Le vrai défaut visé par #971 (incident GitHub du
# 02/12/2026) durait plus de vingt minutes ; trois minutes laisse une large
# marge sur le délai d'indexation sans masquer un défaut durable.
DELAI_GRACE_NOUVELLE_ISSUE_S = 180

# Instant (time.monotonic) du dernier contrôle effectué — 0.0 au chargement
# du module : le tout premier cycle du watcher déclenche donc un contrôle
# immédiat, puis au plus un toutes les INTERVALLE_CONTROLE_FILTRE_LABEL_S.
_dernier_controle_filtre_label: float = 0.0
# Vrai entre le cycle où le défaut a été détecté et celui où les deux listes
# redeviennent identiques — gouverne le « une seule fois » de l'avertissement
# et de la ligne de retour à la normale (jamais une par contrôle).
_defaut_filtre_label_actif: bool = False


def _lister_issues_filtre_label_brut() -> set[int] | None:
    """Reproduit EXACTEMENT l'ancienne requête `gh issue list --label
    CFG.label` (celle utilisée avant l'issue #971), uniquement pour la
    comparer à la liste complète dans verifier_filtre_label_github()
    ci-dessous — jamais pour décider quoi traiter. Retourne l'ensemble des
    numéros d'issues renvoyés, ou None si cet appel de CONTRÔLE échoue (code
    de retour non nul, JSON illisible, exception quelconque) : ce None est
    ignoré en silence par l'appelant, conformément à la consigne de l'issue
    #971 (« toute erreur de la requête de contrôle est ignorée »)."""
    try:
        res = subprocess.run(
            ["gh", "issue", "list",
             "--repo", CFG.depot,
             "--label", CFG.label,
             "--state", "open",
             "--limit", str(LIMITE_ISSUES_LISTE),
             "--json", "number"],
            capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=30
        )
        if res.returncode != 0:
            return None
        return {i["number"] for i in json.loads(res.stdout)}
    except Exception:
        return None


def _issue_assez_ancienne(issue: dict) -> bool:
    """Vrai si `issue` a été créée il y a au moins DELAI_GRACE_NOUVELLE_ISSUE_S
    secondes, d'après son `createdAt` (issue #975) — ou si cette date est
    absente ou illisible : par prudence, une date manquante ne doit JAMAIS
    masquer un vrai défaut, donc elle compte comme « ancienne » (jamais
    écartée de la comparaison)."""
    brut = issue.get("createdAt")
    if not brut:
        return True
    try:
        creation = datetime.fromisoformat(brut)
    except (ValueError, TypeError):
        return True
    if creation.tzinfo is None:
        creation = creation.replace(tzinfo=timezone.utc)
    age_s = (datetime.now(timezone.utc) - creation).total_seconds()
    return age_s >= DELAI_GRACE_NOUVELLE_ISSUE_S


def _comparer_listes_label(issues_completes: list[dict]) -> None:
    """Logique pure de comparaison (sans l'espacement dans le temps, géré par
    verifier_filtre_label_github() ci-dessous) — séparée pour pouvoir être
    testée directement et déterministement. `issues_completes` : les issues
    déjà filtrées sur CFG.label depuis la liste COMPLÈTE (lister_issues,
    avant le filet #477 et le garde-fou auteur #563 — purement une question
    de recherche GitHub, indépendante de ces deux filtres).

    Issue #975 : une issue absente de la liste filtrée mais créée depuis
    moins de DELAI_GRACE_NOUVELLE_ISSUE_S secondes n'est ni comptée ni citée
    — simple délai d'indexation normal de la recherche filtrée, pas un vrai
    défaut. Elle continue malgré tout d'être vue et traitée normalement via
    la liste complète (inchangé, en dehors de ce contrôle)."""
    global _defaut_filtre_label_actif
    nombres_filtres = _lister_issues_filtre_label_brut()
    if nombres_filtres is None:
        # Requête de contrôle illisible/en échec : ignorée en silence,
        # aucun impact sur l'état `_defaut_filtre_label_actif` (on ne sait
        # rien de plus qu'avant ce contrôle).
        return
    manquantes = [
        i for i in issues_completes
        if i.get("number") not in nombres_filtres and _issue_assez_ancienne(i)
    ]
    if manquantes:
        if not _defaut_filtre_label_actif:
            exemples = ", ".join(f"#{i.get('number')}" for i in manquantes[:3])
            msg = (
                f"La recherche filtrée de GitHub oublie des issues (ex. {exemples}) : "
                f"le watcher les voit quand même grâce à la liste complète."
            )
            log.warning(f"⚠️  {msg} (issue #971)")
            exemple = manquantes[0]
            notifier(
                [l.get("name", "") for l in exemple.get("labels", [])],
                titre=f"⚠️ {CFG.nom} — recherche filtrée GitHub incomplète",
                message=msg,
                urgence_bureau="normal",
            )
        _defaut_filtre_label_actif = True
    else:
        if _defaut_filtre_label_actif:
            log.info(
                "✓ La recherche filtrée de GitHub (--label) est redevenue "
                "cohérente avec la liste complète (issue #971)."
            )
        _defaut_filtre_label_actif = False


def verifier_filtre_label_github(issues_completes: list[dict]) -> None:
    """Contrôle best-effort du défaut constaté le 02/12/2026 (issue #971) :
    appelé depuis lister_issues() à CHAQUE cycle, mais n'effectue la requête
    de contrôle elle-même qu'au plus une fois toutes les
    INTERVALLE_CONTROLE_FILTRE_LABEL_S secondes (~5 min). Enveloppe
    supplémentaire de silence autour de _comparer_listes_label : une
    exception ici ne doit JAMAIS interrompre le cycle appelant (même garantie
    que verifier_accumulation_worktrees/verifier_plafond_max_write_parallele
    ci-dessus, pour un même genre de contrôle non bloquant)."""
    global _dernier_controle_filtre_label
    try:
        maintenant = time.monotonic()
        if maintenant - _dernier_controle_filtre_label < INTERVALLE_CONTROLE_FILTRE_LABEL_S:
            return
        _dernier_controle_filtre_label = maintenant
        _comparer_listes_label(issues_completes)
    except Exception:
        pass


def issue_traitable(issue: dict) -> bool:
    """Vrai si l'issue déclenchera un vrai travail ce cycle : ni déjà 'done'
    (finalisation de fermeture seulement, issue #195), ni 'needs-human' (échec
    définitif, ignorée jusqu'à intervention humaine). Sert de définition de
    l'« activité » pour l'auto-extinction (issue #200) : une issue bloquée en
    needs-human ne doit jamais empêcher l'extinction de se déclencher. On se
    fonde uniquement sur les labels (pas d'appel réseau supplémentaire par
    issue) ; le cas 'résultat déjà posté sans label done' reste rare et sera de
    toute façon traité idempotemment par traiter_issue()."""
    labels = [l.get("name", "") for l in issue.get("labels", [])]
    return LABEL_ECHEC not in labels and LABEL_FAIT not in labels

def extraire_priorite(body: str) -> str:
    """Extrait la priorité depuis le body de l'issue (en-tête bridge).

    Comparaison EXACTE du nom de champ (`parts[1].strip().upper() ==
    "PRIORITE"`, pas un simple `in`, issue #1004) : depuis l'ajout du champ
    distinct `PRIORITE_CPU` (priorité PROCESSUS, sans rapport avec celui-ci,
    §6 du DOC), un simple test de sous-chaîne confondrait les deux lignes
    (« PRIORITE » est un préfixe de « PRIORITE_CPU »)."""
    for ligne in body.splitlines():
        parts = ligne.split("|")
        if len(parts) >= 3 and parts[1].strip().upper() == "PRIORITE":
            return parts[2].strip().lower()
    return "normale"

def est_titre_chef(titre: str) -> bool:
    """Vrai si le titre désigne une tâche « Chef » (pattern chef/ouvriers, §14).
    Cohérent avec la détection côté navigateur (app.js) : titre commençant par
    « Chef », insensible à la casse (ex. « Chef : orchestrer … »)."""
    return bool(re.match(r"chef\b", (titre or "").strip(), re.IGNORECASE))


# Types d'issue reconnus pour l'historique des durées (issue #108). L'ordre du
# tuple n'a pas d'importance ; « normal » est le repli.
TYPES_ISSUE = ("chef", "ouvrier", "normal")


def _classer_valeur_type(valeur: str) -> str | None:
    """Normalise une valeur brute (champ TYPE) vers un type canonique, ou None si
    elle ne correspond à rien de connu."""
    v = (valeur or "").strip().lower()
    if not v:
        return None
    if "ouvrier" in v:
        return "ouvrier"
    if "chef" in v:
        return "chef"
    return None


def deduire_type_issue(titre: str, body: str) -> str:
    """Déduit le TYPE d'une issue pour l'historique des durées (issue #108).
    Renvoie l'un de TYPES_ISSUE. Priorité : champ « | TYPE | … | » de l'en-tête
    bridge, puis préfixe du titre (Chef/Ouvrier, cohérent avec est_titre_chef et
    app.js), sinon « normal »."""
    for ligne in (body or "").splitlines():
        if "| TYPE" in ligne.upper():
            parts = ligne.split("|")
            if len(parts) >= 3:
                t = _classer_valeur_type(parts[2])
                if t:
                    return t
    # Repli sur le préfixe du titre : on n'y accepte QUE chef/ouvrier.
    prefixe = _classer_valeur_type((titre or "").strip().split(":")[0])
    if prefixe in ("chef", "ouvrier"):
        return prefixe
    return "normal"


# ─── Consignes à trois couches injectées dans le prompt CCL (issues #209/#211) ──
# Auparavant (#209) ces consignes étaient injectées dans le CORPS de l'issue par
# app/issues.py::_consignes_injectees, uniquement pour les issues créées via le
# formulaire web. #211 déplace la logique ICI, dans le point d'assemblage unique
# du prompt CCL (lancer_claude), pour couvrir AUSSI les issues créées hors
# formulaire (`gh issue create` par un chef §14, création manuelle GitHub §3).

def _lire_consigne(chemin: Path) -> str | None:
    """Contenu texte d'un fichier de consignes (strippé), ou None s'il est absent
    ou illisible. Best-effort : un fichier manquant n'est pas une erreur ici (les
    couches type/projet sont facultatives), c'est l'appelant qui décide s'il faut
    logger l'absence (cas de globales.md uniquement)."""
    try:
        if chemin.is_file():
            texte = chemin.read_text(encoding="utf-8").strip()
            return texte or None
    except OSError:
        pass
    return None


def _consignes_injectees(nom_projet: str, titre: str, corps: str) -> str:
    """Bloc de consignes à trois couches à injecter dans le prompt CCL (issue #211,
    logique reprise de #209).

    Ordre : globales → type (si présent) → projet (si présent). Chaîne vide si
    aucune couche n'a de contenu. Garde-fous (identiques à #209) :
      - globales.md manquant → log.warning clair, mais on N'échoue PAS (le reste
        de l'injection et le traitement de l'issue se poursuivent) ;
      - type_<type>.md / projet_<projet>.md absents → comportement NORMAL, aucune
        injection pour cette couche, sans log ni avertissement bruyant.

    Le TYPE est déduit via deduire_type_issue sur le titre ET le corps RÉELS de
    l'issue traitée — peu importe qui l'a créée (formulaire, chef en CLI, GitHub) —
    donc le nom de fichier attendu est consignes/type_<type>.md (ex. type_chef.md).
    Le projet est celui piloté par ce watcher (CFG.nom)."""
    blocs = []

    # 1. Couche globale — NON-optionnelle (rappels de sécurité transversaux).
    globales = _lire_consigne(DOSSIER_CONSIGNES / "globales.md")
    if globales:
        blocs.append(globales)
    else:
        log.warning(
            "consignes/globales.md introuvable (%s) : consignes globales non "
            "injectées dans le prompt CCL — traitement poursuivi malgré tout.",
            DOSSIER_CONSIGNES / "globales.md",
        )

    # 2. Couche par TYPE — facultative. deduire_type_issue renvoie toujours une
    # valeur (repli « normal ») ; on n'injecte que si le fichier correspondant
    # existe réellement, donc « normal » (sans type_normal.md) n'injecte rien.
    type_issue = deduire_type_issue(titre, corps)
    if type_issue:
        consigne_type = _lire_consigne(DOSSIER_CONSIGNES / f"type_{type_issue}.md")
        if consigne_type:
            blocs.append(consigne_type)

    # 3. Couche par projet — facultative (aucun fichier créé par défaut, #209).
    if nom_projet:
        consigne_projet = _lire_consigne(DOSSIER_CONSIGNES / f"projet_{nom_projet}.md")
        if consigne_projet:
            blocs.append(consigne_projet)

    return "\n\n".join(blocs)


def _compter_etapes_checklist(body: str) -> int | None:
    """Nombre d'items de checklist Markdown (`- [ ]` / `- [x]`) dans le corps de
    l'issue (issue #220, champ nb_etapes_checklist), ou None si aucune checklist
    n'est présente — valeur brute, aucune interprétation de ce que représentent
    ces items."""
    n = sum(1 for ligne in (body or "").splitlines()
            if re.match(r"\s*[-*]\s*\[[ xX]\]", ligne))
    return n or None


def _detecter_tag_reseau(body: str) -> bool | None:
    """Extrait tag_reseau depuis le champ d'en-tête RESEAU (issue #220, implémenté
    #435) — « | RESEAU | oui | » / « | RESEAU | non | », calqué sur
    extraire_complexite. Insensible à la casse. 'oui' → True, 'non' → False,
    champ absent ou valeur non reconnue → None (aucun mot-clé deviné dans le
    corps). enregistrer_duree omet la clé tag_reseau de l'entrée tant que
    cette fonction renvoie None."""
    for ligne in (body or "").splitlines():
        if "| RESEAU" in ligne.upper():
            parts = ligne.split("|")
            if len(parts) >= 3:
                valeur = parts[2].strip().lower()
                if valeur == "oui":
                    return True
                if valeur == "non":
                    return False
    return None


def _journaliser_ecriture(fichier: str, date_iso: str, *, operation: str,
                          nb_avant: int | None, nb_apres: int | None,
                          taille_avant_octets: int | None,
                          taille_apres_octets: int | None,
                          reinitialise_corruption: bool = False):
    """Ajoute une ligne au journal JSONL des écritures significatives sur
    historique_durees.json / etat_timeout.json (issue #521). Append-only, une
    ligne par écriture : nombre d'entrées et taille en octets AVANT/APRÈS,
    plus reinitialise_corruption=True si cette écriture est repartie d'un
    fichier illisible (le nombre d'entrées AVANT retombe alors à 0/None — la
    signature exacte d'une perte de données comme celle du 2026-09-07). Une
    chute de nb_avant par rapport au nb_apres de la ligne précédente, pour le
    même fichier, permet de dater l'incident — `operation` distingue une
    chute LÉGITIME (ex. "archivage_manuel", scripts/archiver_historique.py,
    qui réduit délibérément le fichier) d'une chute inexpliquée. Best-effort
    strict : ne doit jamais faire échouer l'écriture qu'elle journalise."""
    try:
        DOSSIER_LOGS.mkdir(parents=True, exist_ok=True)
        ligne = {
            "date": date_iso,
            "fichier": fichier,
            "operation": operation,
            "nb_avant": nb_avant,
            "nb_apres": nb_apres,
            "taille_avant_octets": taille_avant_octets,
            "taille_apres_octets": taille_apres_octets,
            "reinitialise_corruption": reinitialise_corruption,
            "pid": os.getpid(),
        }
        with open(FICHIER_JOURNAL_ECRITURES, "a", encoding="utf-8") as f:
            f.write(json.dumps(ligne, ensure_ascii=False) + "\n")
    except Exception as e:
        log.error(f"Erreur journalisation écriture ({fichier}) : {e}")


def enregistrer_duree(projet: str, type_issue: str, mode: str,
                      duree_s: float | None, date_iso: str, *,
                      body: str = "", nb_projets_actifs: int = 0,
                      expiree: bool = False,
                      numero_issue: int | None = None,
                      tentative: int | None = None,
                      timeout_applique: int | None = None,
                      complexite_valeur: str | None = None,
                      complexite_statut: str | None = None,
                      complexite_brute: str | None = None,
                      timeout_suggere_lancement: float | None = None,
                      estimation_lancement: dict | None = None):
    """Ajoute une mesure de durée réelle (ACK → fermeture, ou ACK → timeout si
    expiree=True) à l'historique commun (issue #108, étendu #220). Best-effort :
    toute erreur est journalisée sans jamais interrompre le traitement de
    l'issue. Le fichier est une liste JSON d'objets ; issue #220 étend chaque
    entrée avec des champs BRUTS (aucune tranche/catégorisation) en préparation
    d'une future calibration automatique du TIMEOUT : longueur_corps_issue,
    nb_etapes_checklist, nb_fichiers_cibles (toujours None ici — pas de
    convention fiable pour lister les fichiers cibles dans un corps libre,
    mieux vaut None qu'une extraction fragile par regex), nb_projets_actifs_au_
    lancement, expiree, et tag_reseau (omis tant qu'aucun marqueur explicite
    n'existe, cf. _detecter_tag_reseau). Journalise aussi chaque écriture dans
    FICHIER_JOURNAL_ECRITURES (issue #521, cf. _journaliser_ecriture).

    Nouveaux paramètres (issue #845), tous optionnels (None/non fourni →
    champ absent de l'entrée, comme avant — RÉTROCOMPATIBILITÉ : les anciennes
    lignes et tout appelant qui ne les fournit pas restent valides) :
      - numero_issue / tentative / timeout_applique : contexte de décision de
        CETTE tentative précise.
      - complexite_valeur / complexite_statut / complexite_brute : la
        COMPLEXITE retenue pour la calibration (identique à
        extraire_complexite()), avec un statut ('valide' / 'absente' /
        'non_reconnue') et, seulement si 'non_reconnue', la valeur
        d'origine — voir extraire_complexite_pour_historique().
      - timeout_suggere_lancement / estimation_lancement : valeurs FIGÉES AU
        LANCEMENT de l'issue (avant toute mise à jour de la calibration par
        CE traitement), jamais recalculées à la clôture — sinon la mesure de
        fiabilité de l'estimation/suggestion serait faussée par les
        observations de l'issue elle-même. `estimation_lancement` a le même
        format que le retour de estimer_duree() (mediane/n/fiabilite).

    Une entrée `expiree=True` (tentative expirée) n'est PAS une durée réelle
    de traitement : `duree` y vaut le plafond TIMEOUT atteint, pas le temps
    qu'aurait pris l'issue pour aboutir — voir §19 de BRIDGE_AGENT_DOC.md."""
    try:
        DOSSIER_LOGS.mkdir(parents=True, exist_ok=True)
        historique = []
        taille_avant = FICHIER_HISTORIQUE.stat().st_size if FICHIER_HISTORIQUE.exists() else None
        fichier_corrompu = False
        if FICHIER_HISTORIQUE.exists():
            try:
                historique = json.loads(FICHIER_HISTORIQUE.read_text(encoding="utf-8")) or []
            except (json.JSONDecodeError, OSError):
                historique = []   # fichier corrompu : on repart d'une liste vide
                fichier_corrompu = True
        nb_avant = len(historique)
        entree = {
            "projet": projet,
            "type":   type_issue,
            "mode":   mode,
            "duree":  round(duree_s) if duree_s is not None else None,   # secondes
            "date":   date_iso,
            "longueur_corps_issue": len(body or ""),
            "nb_etapes_checklist": _compter_etapes_checklist(body),
            "nb_fichiers_cibles": None,
            "nb_projets_actifs_au_lancement": nb_projets_actifs,
            "expiree": expiree,
            "k_utilise": K_VARIABILITE,
        }
        tag_reseau = _detecter_tag_reseau(body)
        if tag_reseau is not None:
            entree["tag_reseau"] = tag_reseau
        if numero_issue is not None:
            entree["numero_issue"] = numero_issue
        if tentative is not None:
            entree["tentative"] = tentative
        if timeout_applique is not None:
            entree["timeout_applique"] = timeout_applique
        if complexite_valeur is not None:
            entree["complexite"] = complexite_valeur
            entree["complexite_statut"] = complexite_statut
            if complexite_statut == "non_reconnue" and complexite_brute is not None:
                entree["complexite_brute"] = complexite_brute
        if timeout_suggere_lancement is not None:
            entree["timeout_suggere_lancement"] = round(timeout_suggere_lancement)
        if estimation_lancement is not None:
            entree["estimation_lancement"] = estimation_lancement
        historique.append(entree)
        FICHIER_HISTORIQUE.write_text(
            json.dumps(historique, ensure_ascii=False, indent=2), encoding="utf-8")
        _journaliser_ecriture(
            FICHIER_HISTORIQUE.name, date_iso, operation="cloture_issue",
            nb_avant=nb_avant, nb_apres=len(historique),
            taille_avant_octets=taille_avant,
            taille_apres_octets=FICHIER_HISTORIQUE.stat().st_size,
            reinitialise_corruption=fichier_corrompu,
        )
    except Exception as e:
        log.error(f"Erreur enregistrement historique durée : {e}")


# ─── Estimation prédictive de durée (issue #108) ──────────────────────────────
# Déplacée depuis app/issues.py (issue #845) : le watcher a besoin de figer,
# AU LANCEMENT d'une issue, l'EXACTE même estimation que celle affichée dans
# l'interface (badge de fiabilité), pour l'enregistrer ensuite dans
# l'historique des durées — sans dupliquer ce calcul. app/issues.py ne peut
# pas être importé ICI (il importe déjà watcher — cycle), alors que l'inverse
# (watcher comme source unique, importé par app/issues.py) ne pose aucun
# problème : c'était déjà le sens de toutes les autres primitives partagées
# (extraire_complexite, deduire_type_issue...). app/issues.py réimporte donc
# désormais `estimer_duree`/`_charger_historique`/`FICHIER_HISTORIQUE`/
# `FICHIER_ETAT_TIMEOUT`/`SEUIL_ESTIM_CORRECT`/`SEUIL_ESTIM_SUR` d'ici, avec
# EXACTEMENT le même comportement qu'avant ce déplacement.

def _charger_historique() -> list:
    """Charge la liste des durées historiques (logs/historique_durees.json).
    Liste vide si le fichier n'existe pas encore ou est illisible/corrompu —
    dans ce cas toutes les catégories seront « pas encore de données »."""
    try:
        if FICHIER_HISTORIQUE.exists():
            return json.loads(FICHIER_HISTORIQUE.read_text(encoding="utf-8")) or []
    except (json.JSONDecodeError, OSError):
        pass
    return []


def _mediane(valeurs: list) -> float:
    """Médiane d'une liste non vide (moyenne des deux centraux si pair)."""
    s = sorted(valeurs)
    n = len(s)
    mid = n // 2
    if n % 2:
        return s[mid]
    return (s[mid - 1] + s[mid]) / 2


def _duree_typique_calibration(projet: str, type_issue: str, mode: str,
                                complexite: str) -> tuple[float, int] | None:
    """Lit (best-effort, sans verrou) duree_typique + n_observations pour la
    combinaison projet+type+mode+complexite dans logs/etat_timeout.json — EWMA
    maintenue en continu par la calibration automatique du TIMEOUT (issue
    #221), avec une bien meilleure profondeur d'historique que
    historique_durees.json puisqu'elle n'est jamais réinitialisée par une perte
    partielle ou totale de ce dernier (issue #520).

    Retourne None si le fichier est absent/corrompu, ou si la combinaison n'a
    encore jamais été calibrée (aucun succès enregistré)."""
    try:
        if not FICHIER_ETAT_TIMEOUT.exists():
            return None
        donnees = json.loads(FICHIER_ETAT_TIMEOUT.read_text(encoding="utf-8")) or {}
    except (json.JSONDecodeError, OSError):
        return None
    cle = f"{projet}|{type_issue}|{mode}|{complexite}"
    combo = (donnees.get("combinaisons") or {}).get(cle)
    if not combo:
        return None
    duree_typique = combo.get("duree_typique")
    if duree_typique is None:
        return None
    return duree_typique, combo.get("n_observations") or 0


def estimer_duree(historique: list, projet: str, type_issue: str, mode: str,
                   complexite: str = "normal") -> dict:
    """Estimation prédictive (médiane des durées) + niveau de fiabilité pour une
    catégorie projet+type+mode+complexite (issue #108, affinée par COMPLEXITE
    à l'issue #1007).

    Retourne un dict prêt pour le navigateur :
      - mediane   : durée médiane en secondes (int), ou None si aucune donnée
      - n         : nombre d'échantillons de l'échantillon RÉELLEMENT utilisé
                    (celui qui a servi au calcul ci-dessous)
      - fiabilite : 'aucune' (pas encore de données) | 'incertain' (rouge) |
                    'correct' (noir) | 'sur' (vert)

    Filtrage par COMPLEXITE (issue #1007) : une issue « lourd » durant
    nettement plus longtemps qu'une issue « rapide » du même projet/type/mode
    (étude #1006), l'historique est d'abord filtré sur la COMPLEXITE exacte de
    l'issue à estimer — seules les lignes qui PORTENT une COMPLEXITE
    (`r.get("complexite")`) peuvent matcher ce premier filtre ; les lignes
    anciennes sans ce champ n'y comptent jamais. Si cet échantillon précis est
    trop pauvre (< SEUIL_ESTIM_CORRECT), repli sur le comportement d'avant
    #1007 : mélange de toutes les COMPLEXITE de la catégorie (y compris les
    lignes sans COMPLEXITE), qui inclut forcément l'échantillon précis ci-
    dessus.

    Repli calibration (issue #520) : si le mélange ne fournit lui non plus
    aucun échantillon récent, ou trop peu pour être significatif, on se rabat
    sur duree_typique de la combinaison correspondante dans
    logs/etat_timeout.json plutôt que d'afficher une absence d'estimation —
    utile après une perte partielle ou totale, accidentelle ou non, de
    historique_durees.json (fichier gitignoré, non versionné)."""
    def _filtrer(*, exiger_complexite: bool) -> list:
        return [
            r.get("duree") for r in historique
            if r.get("projet") == projet
            and r.get("type") == type_issue
            and r.get("mode") == mode
            and isinstance(r.get("duree"), (int, float))
            and r.get("expiree") is not True
            and (not exiger_complexite or r.get("complexite") == complexite)
        ]

    durees_complexite = _filtrer(exiger_complexite=True)
    n_complexite = len(durees_complexite)
    if n_complexite >= SEUIL_ESTIM_CORRECT:
        fiabilite = "correct" if n_complexite <= SEUIL_ESTIM_SUR else "sur"
        return {"mediane": round(_mediane(durees_complexite)), "n": n_complexite,
                "fiabilite": fiabilite}

    durees = _filtrer(exiger_complexite=False)
    n = len(durees)
    if n >= SEUIL_ESTIM_CORRECT:
        fiabilite = "correct" if n <= SEUIL_ESTIM_SUR else "sur"
        return {"mediane": round(_mediane(durees)), "n": n, "fiabilite": fiabilite}

    calibration = _duree_typique_calibration(projet, type_issue, mode, complexite)
    if calibration is not None:
        duree_typique, n_calibration = calibration
        n_effectif = max(n, n_calibration)
        if n_effectif < SEUIL_ESTIM_CORRECT:
            fiabilite = "incertain"
        elif n_effectif <= SEUIL_ESTIM_SUR:
            fiabilite = "correct"
        else:
            fiabilite = "sur"
        return {"mediane": round(duree_typique), "n": n_effectif, "fiabilite": fiabilite}

    if n == 0:
        return {"mediane": None, "n": 0, "fiabilite": "aucune"}
    return {"mediane": round(_mediane(durees)), "n": n, "fiabilite": "incertain"}


# ─── Calibration automatique du TIMEOUT — mécanique EWMA (issue #221) ──────────
# Fichiers d'état partagés par tous les process watcher (voir constantes en tête
# de fichier). Deux garde-fous communs :
#   - lecture/écriture protégées par un verrou fichier court + écriture atomique
#     (tempfile + os.replace) : plusieurs watchers de projets différents peuvent
#     clore une issue quasi simultanément, AUCUN écrasement concurrent ne doit
#     corrompre l'état ;
#   - best-effort intégral : toute erreur est journalisée sans jamais faire
#     échouer le traitement de l'issue (même contrat que enregistrer_duree).

VERROU_ETAT_PEREMPTION = 30  # secondes — la section critique (lecture JSON + calcul + écriture) dure quelques ms ; au-delà, verrou orphelin (process tué)


def _verrou_etat(chemin_etat: Path) -> Path:
    return chemin_etat.with_name(chemin_etat.name + ".lock")


def _acquerir_verrou_etat(chemin_etat: Path, essais: int = 50, attente_s: float = 0.1) -> bool:
    """Verrou court par création atomique O_CREAT|O_EXCL (portable, même
    mécanisme que acquerir_verrou pour les répertoires de travail — mais durée
    de rétention bien plus courte, cf. VERROU_ETAT_PEREMPTION). Attente active
    bornée (5s max par défaut) : la section critique est toujours brève, pas de
    raison de faire attendre le cycle du watcher longtemps."""
    verrou = _verrou_etat(chemin_etat)
    for _ in range(essais):
        try:
            chemin_etat.parent.mkdir(parents=True, exist_ok=True)
            fd = os.open(str(verrou), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644)
            os.close(fd)
            return True
        except FileExistsError:
            try:
                age = time.time() - verrou.stat().st_mtime
            except OSError:
                age = None
            if age is not None and age > VERROU_ETAT_PEREMPTION:
                try:
                    verrou.unlink()
                except OSError:
                    pass
                continue
            time.sleep(attente_s)
        except OSError as e:
            log.warning(f"Verrou d'état {verrou} inobtenable ({e}).")
            return False
    return False


def _liberer_verrou_etat(chemin_etat: Path):
    try:
        _verrou_etat(chemin_etat).unlink()
    except FileNotFoundError:
        pass
    except OSError as e:
        log.warning(f"Libération du verrou d'état {chemin_etat} impossible ({e}).")


def _lire_json_best_effort(chemin: Path) -> dict:
    if not chemin.exists():
        return {}
    try:
        return json.loads(chemin.read_text(encoding="utf-8")) or {}
    except (json.JSONDecodeError, OSError):
        return {}   # fichier absent/corrompu : on repart d'un état vide


def _maj_etat_json(chemin: Path, fonction_maj, *, date_iso: str | None = None):
    """Lecture-modification-écriture protégée d'un fichier d'état JSON partagé.
    `fonction_maj(donnees)` reçoit le dict courant (vide si absent/corrompu) et
    le modifie en place ; sa valeur de retour, si non None, remplace `donnees`
    avant l'écriture atomique. Verrou non obtenu ou exception : la mise à jour
    est abandonnée pour ce cycle (journalisée), jamais propagée à l'appelant.
    Si `date_iso` est fourni, journalise aussi cette écriture (issue #521, cf.
    _journaliser_ecriture) : nombre d'entrées de premier niveau (ou de
    `donnees["combinaisons"]` s'il existe, cas d'etat_timeout.json) et taille
    en octets, avant/après — même logique de traçabilité que pour
    historique_durees.json, pour repérer une chute anormale au moment où elle
    se produit."""
    if not _acquerir_verrou_etat(chemin):
        log.warning(f"Verrou d'état {chemin.name} non obtenu — mise à jour ignorée pour ce cycle.")
        return
    try:
        taille_avant = chemin.stat().st_size if chemin.exists() else None
        corrompu = False
        if chemin.exists():
            try:
                json.loads(chemin.read_text(encoding="utf-8"))
            except (json.JSONDecodeError, OSError):
                corrompu = True
        donnees = _lire_json_best_effort(chemin)
        nb_avant = len(donnees.get("combinaisons", donnees))
        resultat = fonction_maj(donnees)
        donnees_finales = resultat if resultat is not None else donnees
        _ecrire_json_atomique(chemin, donnees_finales)
        if date_iso is not None:
            nb_apres = len(donnees_finales.get("combinaisons", donnees_finales))
            _journaliser_ecriture(
                chemin.name, date_iso, operation="calibration_timeout",
                nb_avant=nb_avant, nb_apres=nb_apres,
                taille_avant_octets=taille_avant,
                taille_apres_octets=chemin.stat().st_size,
                reinitialise_corruption=corrompu,
            )
    except Exception as e:
        log.error(f"Erreur mise à jour état {chemin.name} : {e}")
    finally:
        _liberer_verrou_etat(chemin)


def _ewma_maj(valeur_precedente: float | None, nouvelle_valeur: float, alpha: float) -> float:
    """EWMA classique à alpha fixe (mise à jour PAR ISSUE, pas temporelle).
    Sans valeur précédente, la série démarre à la première observation."""
    if valeur_precedente is None:
        return nouvelle_valeur
    return alpha * nouvelle_valeur + (1 - alpha) * valeur_precedente


def _alpha_temporel(delta_heures: float, demi_vie_heures: float) -> float:
    """Poids de la nouvelle observation pour une EWMA à demi-vie TEMPORELLE
    (issue #221, F_reseau/F_local) : plus l'écart depuis la dernière mise à
    jour est grand, plus l'ancienne valeur est oubliée. delta_heures <= 0
    (observations quasi simultanées, ou horloge en recul) : traité comme une
    observation fraîche (alpha = 1), plutôt que de produire un poids négatif
    ou nul incohérent."""
    if delta_heures <= 0:
        return 1.0
    return 1 - 0.5 ** (delta_heures / demi_vie_heures)


def _cle_combinaison(projet: str, type_issue: str, mode: str, complexite: str) -> str:
    return f"{projet}|{type_issue}|{mode}|{complexite}"


def _timeout_suggere_borne(duree_typique: float, variabilite: float,
                           f_pertinent: float, backoff: float) -> float:
    """Calcule TIMEOUT_suggéré (formule §19.2 du DOC) et le borne entre
    TIMEOUT_SUGGERE_PLANCHER et TIMEOUT_SUGGERE_PLAFOND — ce dernier (issue
    #590) protège contre tout emballement futur du backoff, même après le
    correctif d'ancrage de SEUIL_SUCCES_RAPIDE sur duree_typique."""
    brut = (duree_typique + K_VARIABILITE * variabilite) * f_pertinent * backoff
    return min(max(brut, TIMEOUT_SUGGERE_PLANCHER), TIMEOUT_SUGGERE_PLAFOND)


def _maj_combinaison_timeout(donnees: dict, cle: str, *, duree_s: float,
                              expiree: bool, relance: bool = False) -> tuple[float | None, dict]:
    """Met à jour, DANS `donnees` (le dict complet d'etat_timeout.json), l'entrée
    de la combinaison `cle`. Retourne (duree_typique_AVANT_maj, etat_APRES_maj).

    Sur timeout (expiree=True) : multiplicateur_backoff *= FACTEUR_BACKOFF
    immédiatement, compteur de succès rapides consécutifs remis à zéro. AUCUNE
    mise à jour de duree_typique/variabilite (ces EWMA ne portent que sur les
    issues RÉUSSIES, cf. §1 de l'issue #221 — un timeout ne mesure pas une
    durée réelle de traitement, seulement le plafond atteint).

    Sur succès d'une RELANCE (expiree=False, relance=True, issue #592) : durée
    traitée comme CENSURÉE, même principe que le timeout ci-dessus — le
    worktree d'une RELANCE (champ RELANCE, #516) peut contenir du travail déjà
    fait par la tentative précédente, la durée mesurée (nouvelle ACK →
    clôture) serait alors artificiellement courte et biaiserait duree_typique/
    variabilite vers le bas. AUCUNE mise à jour de duree_typique/variabilite/
    succès rapides/backoff ; seul n_relances_exclues est incrémenté (traçabilité).

    Sur succès normal (expiree=False, relance=False) : variabilite d'abord (écart absolu à
    duree_typique AVANT cette observation, sinon la mise à jour de
    duree_typique fausserait l'écart mesuré), puis duree_typique. Si la durée
    réelle est < SEUIL_SUCCES_RAPIDE × (duree_typique + K_VARIABILITE×variabilite)
    — le repère historique de LA COMBINAISON elle-même, PAS le TIMEOUT courant
    de cette exécution (issue #590 : ce dernier inclut le backoff courant: un
    backoff déjà emballé rendrait la barre inatteignable et le système ne
    pourrait plus jamais en sortir seul) — incrémente le compteur de succès
    rapides consécutifs ; au bout de SUCCES_RAPIDES_POUR_RESET, réinitialise le
    backoff à 1.0. Un succès non « rapide » remet le compteur à zéro sans
    toucher au backoff lui-même."""
    combinaisons = donnees.setdefault("combinaisons", {})
    etat = combinaisons.setdefault(cle, {
        "duree_typique": None,
        "variabilite": None,
        "multiplicateur_backoff": 1.0,
        "succes_rapides_consecutifs": 0,
        "n_observations": 0,
    })

    duree_typique_avant = etat.get("duree_typique")

    if expiree:
        etat["multiplicateur_backoff"] = etat.get("multiplicateur_backoff", 1.0) * FACTEUR_BACKOFF
        etat["succes_rapides_consecutifs"] = 0
    elif relance:
        etat["n_relances_exclues"] = etat.get("n_relances_exclues", 0) + 1
    else:
        ecart = abs(duree_s - duree_typique_avant) if duree_typique_avant is not None else 0.0
        etat["variabilite"] = _ewma_maj(etat.get("variabilite"), ecart, ALPHA_EWMA_ISSUES)
        etat["duree_typique"] = _ewma_maj(duree_typique_avant, duree_s, ALPHA_EWMA_ISSUES)
        etat["n_observations"] = etat.get("n_observations", 0) + 1

        repere_rapide = etat["duree_typique"] + K_VARIABILITE * (etat.get("variabilite") or 0.0)
        if duree_s < SEUIL_SUCCES_RAPIDE * repere_rapide:
            etat["succes_rapides_consecutifs"] = etat.get("succes_rapides_consecutifs", 0) + 1
            if etat["succes_rapides_consecutifs"] >= SUCCES_RAPIDES_POUR_RESET:
                etat["multiplicateur_backoff"] = 1.0
                etat["succes_rapides_consecutifs"] = 0
        else:
            etat["succes_rapides_consecutifs"] = 0

    return duree_typique_avant, etat


def _maj_ambiance(donnees: dict, cle_f: str, ratio: float, date_iso: str):
    """Met à jour (dans `donnees`, le dict complet d'etat_ambiance.json) l'EWMA
    à demi-vie temporelle de `cle_f` ('F_reseau' ou 'F_local') avec la nouvelle
    observation `ratio`. Sans horodatage précédent exploitable, la série
    démarre à `ratio` (alpha effectif = 1)."""
    bloc = donnees.setdefault(cle_f, {"valeur_ewma": None, "derniere_maj": None})
    delta_h = None
    if bloc.get("valeur_ewma") is not None and bloc.get("derniere_maj"):
        try:
            avant = datetime.fromisoformat(bloc["derniere_maj"])
            maintenant = datetime.fromisoformat(date_iso)
            delta_h = (maintenant - avant).total_seconds() / 3600
        except (ValueError, TypeError):
            delta_h = None
    if delta_h is None:
        bloc["valeur_ewma"] = ratio
    else:
        alpha = _alpha_temporel(delta_h, DEMI_VIE_AMBIANCE_HEURES)
        bloc["valeur_ewma"] = alpha * ratio + (1 - alpha) * bloc["valeur_ewma"]
    bloc["derniere_maj"] = date_iso


def maj_calibration_timeout(*, projet: str, type_issue: str, mode: str,
                            duree_s: float, expiree: bool,
                            body: str, date_iso: str, complexite: str = "normal",
                            relance: bool = False) -> float | None:
    """Point d'entrée de la calibration automatique du TIMEOUT (issue #221),
    appelé après CHAQUE clôture d'issue (succès ou timeout), au même site que
    enregistrer_duree. Met à jour etat_timeout.json (combinaison projet/TYPE/
    mode/complexite, issue #434) et, sur succès avec tag_reseau connu,
    etat_ambiance.json (F_reseau/F_local, global à tous les projets).
    Journalise et retourne le TIMEOUT_suggéré (secondes, plancher/plafond
    appliqués) pour cette combinaison, ou None si le calcul n'a pas pu aboutir (verrou
    d'état non obtenu, ou aucune observation de succès encore enregistrée
    pour cette combinaison).

    `relance` (issue #592) : True quand l'appelant a détecté un commentaire
    d'échec (`_issue_est_relance`) antérieur à l'ACK courante — la durée n'est
    alors pas une mesure fiable (voir `_maj_combinaison_timeout`) et est
    exclue à la fois de duree_typique/variabilite ET de F_reseau/F_local
    ci-dessous (même biais : durée artificiellement courte).

    N'APPLIQUE RIEN au comportement d'exécution actuel : le TIMEOUT réellement
    utilisé pour lancer claude reste exclusivement celui de extraire_timeout()
    — cette fonction ne fait que calculer et journaliser."""
    cle = _cle_combinaison(projet, type_issue, mode, complexite)
    capture = {}

    def _maj_timeout(donnees):
        duree_typique_avant, etat = _maj_combinaison_timeout(
            donnees, cle, duree_s=duree_s, expiree=expiree, relance=relance)
        capture["duree_typique_avant"] = duree_typique_avant
        capture["etat"] = dict(etat)
        return donnees

    _maj_etat_json(FICHIER_ETAT_TIMEOUT, _maj_timeout, date_iso=date_iso)

    etat = capture.get("etat")
    if etat is None:
        log.warning(f"Calibration TIMEOUT [{cle}] : état inobtenable ce cycle — TIMEOUT_suggéré non calculé.")
        return None

    # F n'est alimenté QUE par les succès (comme duree_typique, §1 de l'issue) :
    # un timeout est plafonné à la valeur configurée, pas une mesure de la durée
    # réelle nécessaire — l'inclure biaiserait F vers le haut artificiellement.
    # Et seulement si tag_reseau est explicitement connu (jamais deviné, §2).
    # Une RELANCE (#592) est exclue au même titre — durée elle aussi biaisée.
    tag_reseau = _detecter_tag_reseau(body)
    duree_typique_avant = capture.get("duree_typique_avant")
    if not expiree and not relance and tag_reseau is not None and duree_typique_avant:
        ratio = duree_s / duree_typique_avant
        cle_f = "F_reseau" if tag_reseau else "F_local"

        def _maj_f(donnees, cle_f=cle_f, ratio=ratio):
            _maj_ambiance(donnees, cle_f, ratio, date_iso)
            return donnees

        _maj_etat_json(FICHIER_ETAT_AMBIANCE, _maj_f)

    duree_typique = etat.get("duree_typique")
    if duree_typique is None:
        log.info(f"Calibration TIMEOUT [{cle}] : aucun succès encore enregistré — TIMEOUT_suggéré non calculable.")
        return None

    # F_pertinent pour la SUGGESTION : F_reseau si CETTE issue est taguée réseau,
    # F_local sinon (par défaut en l'absence de tag — hypothèse la moins
    # généreuse). Lecture indépendante de la mise à jour ci-dessus : même une
    # observation qui n'a pas pu alimenter F (tag inconnu) doit pouvoir lire le
    # F déjà établi par d'autres observations.
    ambiance = _lire_json_best_effort(FICHIER_ETAT_AMBIANCE)
    cle_f_lecture = "F_reseau" if tag_reseau else "F_local"
    f_brut = (ambiance.get(cle_f_lecture) or {}).get("valeur_ewma")
    f_pertinent = max(1.0, f_brut) if f_brut is not None else 1.0   # plancher F >= 1.0 : n'allonge jamais, ne raccourcit jamais

    variabilite = etat.get("variabilite") or 0.0
    backoff = etat.get("multiplicateur_backoff", 1.0)
    suggere = _timeout_suggere_borne(duree_typique, variabilite, f_pertinent, backoff)

    log.info(
        f"Calibration TIMEOUT [{cle}] : duree_typique={duree_typique:.1f}s "
        f"variabilite={variabilite:.1f}s F({cle_f_lecture})={f_pertinent:.3f} "
        f"backoff={backoff:.3f} → TIMEOUT_suggéré={suggere:.0f}s"
        + (" [issue expirée]" if expiree else "")
        + (" [RELANCE — durée exclue de la calibration]" if relance else "")
    )
    return suggere


def lire_timeout_suggere(projet: str, type_issue: str, mode: str, complexite: str = "normal",
                         body: str = "") -> float | None:
    """Lit (sans écrire ni verrouiller) le TIMEOUT_suggéré actuellement en
    vigueur pour la combinaison (projet, TYPE, mode, complexite — issue
    #434), à partir de l'état déjà persisté par maj_calibration_timeout
    (issue #221).

    Sert au commentaire de clôture d'une issue en ÉCHEC définitif (issue
    #222) : contrairement au cas succès, l'appel à maj_calibration_timeout
    pour CET échec a déjà eu lieu (une fois par tentative expirée, dans la
    boucle de retry) — le rappeler ici biaiserait l'EWMA en comptant deux
    fois la même observation. Une simple lecture de l'état déjà à jour suffit.
    Best-effort : retourne None si l'état est illisible ou si aucun succès n'a
    encore été enregistré pour cette combinaison (mêmes conditions que
    maj_calibration_timeout).

    body (issue #435) : corps de l'issue échouée, pour lire le tag_reseau via
    _detecter_tag_reseau — même logique que maj_calibration_timeout. Absent
    (chaîne vide) ou tag non trouvé → repli sur F_local, comme avant."""
    try:
        cle = _cle_combinaison(projet, type_issue, mode, complexite)
        combo = _lire_json_best_effort(FICHIER_ETAT_TIMEOUT).get(cle)
        if not combo:
            return None
        duree_typique = combo.get("duree_typique")
        if duree_typique is None:
            return None
        variabilite = combo.get("variabilite") or 0.0
        backoff = combo.get("multiplicateur_backoff", 1.0)

        # F_reseau si le tag RESEAU de cette issue est explicitement connu et
        # positif, F_local sinon (hypothèse la moins généreuse par défaut) —
        # même choix que maj_calibration_timeout.
        tag_reseau = _detecter_tag_reseau(body)
        cle_f = "F_reseau" if tag_reseau else "F_local"
        f_brut = (_lire_json_best_effort(FICHIER_ETAT_AMBIANCE).get(cle_f) or {}).get("valeur_ewma")
        f_pertinent = max(1.0, f_brut) if f_brut is not None else 1.0

        return _timeout_suggere_borne(duree_typique, variabilite, f_pertinent, backoff)
    except Exception as e:
        log.warning(f"Lecture TIMEOUT_suggéré [{projet}/{type_issue}/{mode}] impossible : {e}")
        return None


def formater_bloc_calibration(duree_s: float, timeout_courant: int, suggere: float | None) -> str:
    """Bloc lisible à ajouter au commentaire de clôture GitHub d'une issue
    (issue #222) : durée réelle de traitement et TIMEOUT_suggéré calculé par
    la calibration automatique (issue #221).

    Seul canal fiable pour transmettre cette information calculée localement
    à Claude Chat, qui n'a pas accès direct aux fichiers d'état du ThinkPad
    (etat_timeout.json, etat_ambiance.json, historique_durees.json — tous
    gitignorés).

    Inclut aussi la PLATEFORME qui a traité l'issue (CFG.libelle_agent_effectif,
    issue #767) : connu du watcher par la configuration du projet (clé
    LIBELLE_AGENT si renseignée, sinon déduction de la plateforme locale —
    platform.system() —, jamais déclaré par l'agent lui-même, qui pourrait se
    tromper sur sa propre identité). Nommé « Plateforme » et non « Agent »
    (issue #768, correction du commentaire erroné introduit par #767 qui
    prétendait lire une clé AGENT inexistante ici) : cette valeur ne distingue
    PAS quel agent d'exécution (CFG.agent, ex. claude/vibe) a traité l'issue —
    ce rôle est couvert par CFG.label_agent (voir fermer_issue), un label
    GitHub filtrable plutôt qu'une ligne de commentaire."""
    bloc = f"\n\n---\n🤖 Plateforme : {CFG.libelle_agent_effectif}"
    bloc += f"\n⏱️ Durée réelle : {duree_s:.0f}s (TIMEOUT courant : {timeout_courant}s)"
    if suggere is not None:
        bloc += f"\n📊 TIMEOUT_suggéré (calibration automatique, issue #221) : {suggere:.0f}s"
    return bloc


# Plancher TIMEOUT pour une issue en écriture SANS aucune ligne TIMEOUT dans son
# body (issue #752) : filet de sécurité pour une issue créée à la main sur
# GitHub (donc jamais passée par construire_body de scripts/watcher_issues_inbox.py
# ni d'app/issues.py, qui appliquent déjà ce même plancher AU DÉPÔT). Une issue
# en écriture dure le plus souvent de 300 à 1100s — largement au-delà du défaut
# TIMEOUT_CLAUDE historique (300s) de la plupart des projets (11/14 configs).
# Constante nommée unique, importée par scripts/watcher_issues_inbox.py et
# app/issues.py pour ne jamais diverger.
PLANCHER_TIMEOUT_ECRITURE = 900


def extraire_timeout(body: str, titre: str = "", mode: str | None = None) -> int:
    """Extrait le TIMEOUT (en secondes) depuis le body de l'issue (en-tête bridge).
    Si absent ou mal formé, retombe sur le défaut du projet — mais un défaut plus
    généreux (CFG.timeout_chef) pour les issues « Chef : » (tâches monolithiques
    plus longues), afin d'éviter un dépassement du seul cycle standard (issue #106).

    Filet de sécurité (issue #111) : pour une tâche « Chef : », on applique
    max(valeur_trouvée, CFG.timeout_chef) au lieu de la première valeur telle
    quelle. L'interface place son tableau d'en-tête (TIMEOUT du formulaire, souvent
    le défaut 300s) AVANT le corps collé ; comme on retient la PREMIÈRE occurrence,
    ce défaut pouvait écraser un « | TIMEOUT | 1200s | » collé plus bas et faire
    échouer une tâche Chef sur un dépassement (cause de #108). Le plancher garantit
    qu'une tâche Chef ne tourne jamais sous son budget dédié, même si une valeur
    plus basse est trouvée en premier.

    Filet de sécurité #752 : `mode` (MODE_ECRITURE/MODE_LECTURE_ACTIVE/MODE_LECTURE,
    déduit des labels GitHub par l'appelant — jamais du texte du body) ne joue un
    rôle QUE quand AUCUNE ligne TIMEOUT n'est trouvée ci-dessous : une issue en
    écriture reçoit alors au moins PLANCHER_TIMEOUT_ECRITURE. Une valeur TROUVÉE
    dans le body n'est jamais relevée par ce plancher (seul le défaut chef l'est,
    règle #111 ci-dessus, inchangée) — couvre le cas d'une issue mode_write créée
    à la main sur GitHub sans ligne TIMEOUT du tout."""
    chef = est_titre_chef(titre)
    for ligne in body.splitlines():
        if "TIMEOUT" in ligne.upper():
            parts = ligne.split("|")
            if len(parts) >= 3:
                valeur = parts[2].strip().lower().rstrip("s")
                if valeur.isdigit():
                    trouve = int(valeur)
                    return max(trouve, CFG.timeout_chef) if chef else trouve
    defaut = CFG.timeout_chef if chef else CFG.timeout_claude
    if mode == MODE_ECRITURE:
        defaut = max(defaut, PLANCHER_TIMEOUT_ECRITURE)
    return defaut

def extraire_modele(body: str) -> str:
    """Extrait le MODELE depuis le body de l'issue (en-tête bridge).
    Retombe sur CFG.modele_ccl (lui-même vide = défaut Claude Code) si absent."""
    for ligne in body.splitlines():
        if "| MODELE" in ligne.upper():
            parts = ligne.split("|")
            if len(parts) >= 3:
                valeur = parts[2].strip()
                if valeur and valeur.lower() not in ("", "-", "défaut", "defaut"):
                    return valeur
    return CFG.modele_ccl

# Quatre niveaux reconnus par COMPLEXITE (issue #434), insensible à la casse —
# source unique partagée par extraire_complexite() (calibration TIMEOUT) et
# complexite_reconnue() (détection de LABEL_SANS_COMPLEXITE, issue #844) : les
# deux DOIVENT rester alignés, sous peine qu'une issue acceptée par la
# calibration reçoive quand même le label.
NIVEAUX_COMPLEXITE = ("rapide", "court", "normal", "lourd")


def _complexite_depuis_entete(body: str) -> str | None:
    """Cherche une ligne `| COMPLEXITE | <valeur> |` dans `body` (insensible à
    la casse/aux espaces) et renvoie la valeur en minuscules si elle
    appartient à NIVEAUX_COMPLEXITE, sinon None — ligne absente ou valeur non
    reconnue ne sont PAS distinguées ici (voir extraire_complexite et
    complexite_reconnue, qui en font chacune un usage différent)."""
    for ligne in body.splitlines():
        if "| COMPLEXITE" in ligne.upper():
            parts = ligne.split("|")
            if len(parts) >= 3:
                valeur = parts[2].strip().lower()
                if valeur in NIVEAUX_COMPLEXITE:
                    return valeur
    return None


def extraire_complexite(body: str) -> str:
    """Extrait la COMPLEXITE depuis le body de l'issue (en-tête bridge, issue
    #434) — 4e dimension de la clé EWMA de calibration TIMEOUT, aux côtés de
    projet/TYPE/mode : sépare les populations « issue de doc de 250s » et
    « refonte de 1800s » que la clé à 3 dimensions mélangeait.

    Calquée sur extraire_timeout/extraire_modele. Quatre niveaux reconnus
    (insensible à la casse) : rapide / court / normal / lourd. Champ absent
    ou valeur non reconnue → 'normal' (défaut, ~300s = TIMEOUT standard) —
    n'affecte pas l'historique des issues déjà closes, qui n'ont pas ce
    champ (nouvelles clés, recalibration progressive)."""
    return _complexite_depuis_entete(body) or "normal"


def complexite_reconnue(body: str) -> bool:
    """Vrai si `body` porte une ligne COMPLEXITE dont la valeur est l'une des
    NIVEAUX_COMPLEXITE reconnues par extraire_complexite (même reconnaissance,
    insensible à la casse) — Faux si la ligne est absente ou si sa valeur ne
    correspond à aucun niveau. Utilisé pour poser LABEL_SANS_COMPLEXITE
    (issue #844), construire_labels() côté scripts/watcher_issues_inbox.py et
    app/issues.py."""
    return _complexite_depuis_entete(body) is not None


def _complexite_brute_depuis_entete(body: str) -> str | None:
    """Valeur BRUTE de la ligne `| COMPLEXITE | <valeur> |` dans `body`, telle
    qu'écrite (casse/espaces d'origine), qu'elle soit reconnue ou non — None
    si aucune ligne COMPLEXITE n'est présente. Distincte de
    `_complexite_depuis_entete` (qui ne renvoie QUE les valeurs reconnues) :
    sert à journaliser, dans l'historique des durées (issue #845), la valeur
    d'origine d'une COMPLEXITE non reconnue plutôt que de la perdre."""
    for ligne in body.splitlines():
        if "| COMPLEXITE" in ligne.upper():
            parts = ligne.split("|")
            if len(parts) >= 3:
                return parts[2].strip()
    return None


def extraire_complexite_pour_historique(body: str) -> tuple[str, str, str | None]:
    """Reconstitue la COMPLEXITE retenue pour cette issue — valeur IDENTIQUE à
    extraire_complexite(body), même repli 'normal' si absente ou non reconnue
    (issue #845 : AUCUN changement du comportement de calibration) — avec en
    plus un statut qui permet de distinguer, dans l'historique des durées,
    POURQUOI ce repli a eu lieu :
      - (valeur, 'valide', None)           : ligne COMPLEXITE reconnue
      - ('normal', 'absente', None)        : aucune ligne COMPLEXITE
      - ('normal', 'non_reconnue', brute)  : ligne présente, valeur hors des
        quatre niveaux (`brute` = valeur d'origine, telle qu'écrite dans le
        body, pour investigation ultérieure)."""
    brute = _complexite_brute_depuis_entete(body)
    if brute is None:
        return "normal", "absente", None
    valeur = brute.lower()
    if valeur in NIVEAUX_COMPLEXITE:
        return valeur, "valide", None
    return "normal", "non_reconnue", brute


def extraire_repo_cible(body: str) -> str:
    """Extrait le REPO_CIBLE depuis le body de l'issue (en-tête bridge).
    Calqué sur extraire_timeout/extraire_modele : cherche une ligne
    « | REPO_CIBLE | <chemin absolu> | » et retourne le chemin tel quel (str),
    ou "" si le champ est absent ou vide.

    Ne concerne que les projets à périmètre dynamique (issue #125) : le chemin
    renvoyé sert de périmètre effectif ET de cwd pour cette exécution, après
    validation par valider_repo_cible()."""
    for ligne in body.splitlines():
        if "| REPO_CIBLE" in ligne.upper():
            parts = ligne.split("|")
            if len(parts) >= 3:
                valeur = parts[2].strip()
                if valeur and valeur.lower() not in ("", "-"):
                    return valeur
    return ""

def valider_repo_cible(chemin: str) -> tuple[bool, str]:
    """Valide un REPO_CIBLE avant tout lancement de CCL (issue #125).

    Vérifie, dans cet ordre :
      1. le chemin est absolu et ne contient aucune séquence de traversée '..'
         (Path.resolve() puis comparaison stricte au chemin fourni : toute
         normalisation — '..' ou lien symbolique — le fait diverger et donc
         refuser) ;
      2. le chemin existe et est un dossier ;
      3. (hors Windows uniquement — os.getuid() indisponible sous Windows,
         voir valider_sous_dossier) le dossier appartient au même utilisateur
         système que le process watcher (st_uid == os.getuid()).

    Retourne (True, "") si tout passe, sinon (False, raison explicite). L'échec
    d'une seule vérification suffit à refuser — c'est une erreur de
    configuration/issue, pas un échec transitoire : aucun retry côté appelant."""
    if not chemin:
        return False, "chemin vide"
    p = Path(chemin)
    if not p.is_absolute():
        return False, "le chemin doit être absolu"
    resolu = p.resolve()
    if resolu != p:
        return False, ("le chemin contient une séquence de traversée '..' ou n'est "
                       "pas canonique (lien symbolique) — fournir un chemin absolu direct")
    if not resolu.is_dir():
        return False, "le chemin n'existe pas ou n'est pas un dossier"
    if os.name == "nt":
        # os.getuid() n'existe pas sous Windows — pas d'équivalent st_uid
        # fiable, vérification de propriétaire ignorée (issue #706).
        return True, ""
    try:
        proprietaire = resolu.stat().st_uid
    except OSError as e:
        return False, f"impossible de lire les métadonnées du dossier ({e})"
    if proprietaire != os.getuid():
        return False, (f"le dossier n'appartient pas à l'utilisateur du watcher "
                       f"(uid propriétaire {proprietaire} ≠ uid watcher {os.getuid()})")
    return True, ""

def extraire_sous_dossier(body: str) -> str:
    """Extrait le SOUS_DOSSIER depuis le body de l'issue (en-tête bridge, issue
    #550). Calqué sur extraire_repo_cible/extraire_timeout : cherche une ligne
    « | SOUS_DOSSIER | <chemin relatif> | » et retourne le chemin tel quel
    (str), ou "" si le champ est absent ou vide.

    Distinct de REPO_CIBLE (#125, chemin ABSOLU, réservé aux projets
    PERIMETRE_DYNAMIQUE) : SOUS_DOSSIER est un chemin RELATIF, résolu sous
    CFG.rep_travail par valider_sous_dossier(), utilisable sur N'IMPORTE QUEL
    projet sans réglage préalable dans le .conf. Pensé pour le canal unifié
    for-windows (REP_TRAVAIL = dossier PARENT partagé, ex. C:\\CCW_Share,
    contenant plusieurs sous-projets dans CCW\\<projet>\\) — voir le
    commentaire de valider_sous_dossier pour la cause racine que ce champ
    corrige."""
    for ligne in body.splitlines():
        if "| SOUS_DOSSIER" in ligne.upper():
            parts = ligne.split("|")
            if len(parts) >= 3:
                valeur = parts[2].strip()
                if valeur and valeur.lower() not in ("", "-"):
                    return valeur
    return ""

def valider_sous_dossier(rep_travail: Path, sous_dossier: str) -> tuple[bool, str, Path]:
    """Valide un SOUS_DOSSIER avant tout lancement de Claude Code (issue #550).

    Contexte : sur le canal unifié for-windows (service NSSM `CCW-Watcher` de
    base, REP_TRAVAIL = C:\\CCW_Share), le process `claude` démarrait
    jusqu'ici TOUJOURS avec pour cwd REP_TRAVAIL tout entier, même quand
    l'issue ne visait qu'un sous-projet précis (ex. `C:\\CCW_Share\\CCW\\
    gestionmail\\`) — confirmé empiriquement (reproduction locale Linux,
    issue #550) : quand le cwd réel du process diverge du dossier où une
    commande git opère effectivement (atteint via `git -C <chemin>` ou
    `cd <chemin> &&`), Claude Code bloque la commande par une demande
    d'approbation interactive, MÊME si son préfixe correspond exactement à
    une entrée de OUTILS_LECTURE_AUTORISES — `--allowedTools` ne pilote pas
    ce garde-fou-là. `git pull --ff-only` bare (sans -C ni cd), lancé avec un
    cwd déjà positionné sur le bon dossier, n'est en revanche PAS bloqué.
    SOUS_DOSSIER permet de démarrer directement claude avec le bon cwd,
    plutôt que de compter sur l'agent pour naviguer lui-même en cours de
    tâche (ce que la commande git elle-même ne peut pas faire de façon fiable
    sans -C/cd, précisément ce qui déclenche le blocage).

    Vérifie, dans cet ordre :
      1. `sous_dossier` n'est pas un chemin absolu (ni racine POSIX '/...' ni
         lecteur Windows 'C:\\...') — un chemin absolu n'a pas sa place ici,
         c'est REPO_CIBLE (#125) qu'il faut utiliser dans ce cas ;
      2. une fois joint à `rep_travail` et résolu, le résultat reste bien
         SOUS `rep_travail` (Path.relative_to — une séquence '..' ou un lien
         symbolique qui en sortirait est refusé) ;
      3. le chemin résolu existe et est un dossier.

    Retourne (True, "", chemin_résolu) si tout passe, sinon (False, raison
    explicite, Path()) — même logique de refus définitif (pas de retry) que
    valider_repo_cible. Pas de vérification st_uid ici (indisponible sous
    Windows, contrairement à valider_repo_cible) : le chemin reste confiné
    sous rep_travail, qui appartient déjà à l'utilisateur du watcher."""
    if not sous_dossier:
        return False, "chemin vide", Path()
    p = Path(sous_dossier)
    if p.is_absolute():
        return False, ("le chemin doit être RELATIF à REP_TRAVAIL — utiliser REPO_CIBLE "
                       "(projet à PERIMETRE_DYNAMIQUE) pour un chemin absolu"), Path()
    rep_travail_resolu = rep_travail.resolve()
    resolu = (rep_travail_resolu / p).resolve()
    try:
        resolu.relative_to(rep_travail_resolu)
    except ValueError:
        return False, ("le chemin sort de REP_TRAVAIL une fois résolu (séquence '..' ou "
                       "lien symbolique) — fournir un sous-dossier direct"), Path()
    if not resolu.is_dir():
        return False, f"'{resolu}' n'existe pas ou n'est pas un dossier", Path()
    return True, "", resolu

# ─── Bootstrap automatique d'un service CCW dédié (issue #556, 2/3) ────────────
# Champ d'en-tête optionnel CREATION : déclenche, en Python déterministe et
# SANS jamais invoquer `claude` (décision #554 §2.5), la création complète
# d'un service CCW dédié pour un nouveau projet. Convention détaillée dans
# BRIDGE_AGENT_DOC.md §16 (pour le formulaire web à venir, 3/3, #559+) :
#   | CREATION | oui |                — déclencheur (toute autre valeur/absence ignore ce champ)
#   | CREATION_NOM_PROJET | <nom> |   — passé tel quel à ajouter_projet_ccw.ps1 -NomProjet
#   | CREATION_DEPOT | owner/repo |   — passé tel quel à ajouter_projet_ccw.ps1 -Depot
#   | CREATION_GH_TOKEN | <base64> |        — token GH_TOKEN chiffré (voir dechiffrer_token_bootstrap)
#   | CREATION_OAUTH_TOKEN | <base64> |     — token CLAUDE_CODE_OAUTH_TOKEN chiffré (idem)
# CREATION_TOPIC_NTFY (issue #989, retrait de ntfy étape C) : plus lu ici —
# une ancienne issue qui porte encore ce champ reste traitable, il est
# simplement ignoré (absent de CHAMPS_CREATION).
CHAMPS_CREATION = (
    "CREATION_NOM_PROJET",
    "CREATION_DEPOT",
    "CREATION_GH_TOKEN",
    "CREATION_OAUTH_TOKEN",
)

def _extraire_champ_entete(body: str, nom_champ: str) -> str:
    """Extrait la valeur d'un champ `| NOM_CHAMP | valeur |` de l'en-tête
    bridge (issue #556). Comparaison EXACTE (pas une sous-chaîne comme
    extraire_sous_dossier/extraire_repo_cible) sur le premier segment trimé
    et mis en majuscules : nécessaire ici parce que CREATION est le préfixe
    littéral de CREATION_NOM_PROJET/CREATION_DEPOT/…, une simple recherche
    de sous-chaîne `"| CREATION" in ligne.upper()` matcherait ces AUTRES
    champs par erreur (ex. sur la ligne CREATION_NOM_PROJET). Retourne "" si
    le champ est absent ou vide."""
    for ligne in body.splitlines():
        parts = ligne.split("|")
        if len(parts) >= 3 and parts[1].strip().upper() == nom_champ:
            valeur = parts[2].strip()
            if valeur and valeur.lower() not in ("", "-"):
                return valeur
    return ""

# ─── Champ d'en-tête optionnel DOMAINES (issue #892) ───────────────────────
# `| DOMAINES | nom1, nom2 |` — noms séparés par des virgules, chacun
# candidat à un fichier `docs/contexte/<nom>.md` (index de CONTEXTE.md,
# issues #889/#890) : rend fiable la lecture de ces fichiers par CCL (ligne
# « Lis d'abord » injectée dans le prompt, voir lancer_claude) plutôt que de
# dépendre uniquement de l'attention de l'agent sur une ligne de texte libre
# écrite par Claude Chat dans le corps. Champ absent ou vide : comportement
# strictement inchangé (rien injecté, rien vérifié à la clôture).
#
# Validation TOLÉRANTE (jamais une cause de rejet de l'issue) : un nom qui ne
# respecte pas la convention des fichiers de domaine (minuscules sans
# accent, chiffres, '_' — même règle que CONTEXTE.md/BRIDGE_AGENT_DOC.md
# §12.2) est ignoré avec un avertissement journalisé, et n'est JAMAIS
# interprété comme un chemin : MOTIF_NOM_DOMAINE n'autorise ni '/' ni '..'
# (ni aucun autre caractère hors [a-z0-9_]), donc aucune valeur invalide ne
# peut atteindre une opération sur le système de fichiers.
MOTIF_NOM_DOMAINE = re.compile(r"^[a-z0-9_]+$")


def _extraire_domaines_entete(body: str) -> list[str]:
    """Jetons BRUTS (non validés, non dédupliqués) du champ `| DOMAINES |
    nom1, nom2 |` (issue #892), séparés par des virgules, espaces superflus
    retirés — [] si le champ est absent ou vide. Réutilise
    `_extraire_champ_entete` (comparaison exacte du nom de champ, même
    convention que CREATION_* ci-dessus)."""
    brut = _extraire_champ_entete(body, "DOMAINES")
    if not brut:
        return []
    return [jeton.strip() for jeton in brut.split(",") if jeton.strip()]


def _nom_domaine_valide(nom: str) -> bool:
    """Convention des fichiers de domaine (BRIDGE_AGENT_DOC.md §12.2) :
    minuscules, chiffres, '_' uniquement — rejette explicitement tout nom
    contenant '/' ou '..' (ou toute autre majuscule/accent/caractère hors
    convention), qui ne doit jamais être interprété comme un chemin."""
    return bool(MOTIF_NOM_DOMAINE.fullmatch(nom))


def domaines_demandes(body: str) -> tuple[list[str], list[str]]:
    """Noms de domaine demandés par le champ DOMAINES (issue #892) :
    (valides, invalides) — `valides` dans l'ordre d'apparition et
    dédupliqués, conformes à `_nom_domaine_valide` ; `invalides` les jetons
    bruts qui ne le sont pas (jamais interprétés comme un chemin, voir
    ci-dessus). ([], []) si le champ est absent ou vide."""
    valides: list[str] = []
    invalides: list[str] = []
    for jeton in _extraire_domaines_entete(body):
        if _nom_domaine_valide(jeton):
            if jeton not in valides:
                valides.append(jeton)
        else:
            invalides.append(jeton)
    return valides, invalides


def _bloc_domaines(numero: int, body: str, cwd_effectif: Path) -> str:
    """Bloc de prompt « Lis d'abord : ... » (issue #892), injecté par
    `lancer_claude` juste après le bloc CONTEXTE.md. Cherche chaque
    `docs/contexte/<nom>.md` SOUS `cwd_effectif` — déjà le répertoire de
    travail EFFECTIF de cette exécution (worktree en écriture, ou
    REPO_CIBLE résolu pour un projet à périmètre dynamique quand il est
    fourni : ces deux résolutions ont lieu avant l'appel, cf. `cwd` de
    `lancer_claude`), donc rien de plus à résoudre ici.

    Un nom invalide (convention non respectée) est journalisé en
    avertissement et simplement omis de la ligne — jamais une cause de rejet
    de la tâche. Un fichier introuvable reste cité, avec une mention
    explicite : CCL doit le créer si l'issue le demande, sinon le signaler
    dans son rapport (vérifié de nouveau à la clôture, voir
    `_avertissement_domaines`). "" si DOMAINES est absent/vide ou si tous
    les noms sont invalides — comportement strictement inchangé."""
    valides, invalides = domaines_demandes(body)
    for nom in invalides:
        log.warning(
            f"  ⚠ Issue #{numero} : DOMAINES contient un nom invalide "
            f"« {nom} » (convention : minuscules/chiffres/'_') — ignoré."
        )
    if not valides:
        return ""
    dossier = cwd_effectif / "docs" / "contexte"
    morceaux = []
    for nom in valides:
        rel = f"docs/contexte/{nom}.md"
        if (dossier / f"{nom}.md").exists():
            morceaux.append(rel)
        else:
            log.warning(
                f"  ⚠ Issue #{numero} : fichier de domaine « {rel} » cité "
                f"par DOMAINES introuvable sous {cwd_effectif}."
            )
            morceaux.append(
                f"{rel} (introuvable : crée-le si l'issue te le demande, "
                f"sinon signale-le dans ton rapport)"
            )
    return f"\nLis d'abord : {', '.join(morceaux)}\n"


def _avertissement_domaines(numero: int, body: str, mode: str, cwd_effectif: Path,
                             tete_avant_traitement: str | None) -> str:
    """Avertissements de clôture liés au champ DOMAINES (issue #892) — non
    bloquants, ton neutre, même esprit que `_avertissement_succes_sans_
    commit` : un échec de CETTE vérification (dépôt inaccessible, commande
    `git` indisponible...) est seulement journalisé, jamais une cause
    d'échec de la tâche par ailleurs réussie.

    Portée stricte MODE_ECRITURE (comme (a)-(d) ci-dessous ne concernent que
    l'écriture — lecture/lecture active n'attendent aucune création) :
      (a) liste les fichiers créés sous `docs/contexte/` par CETTE issue
          (même sans champ DOMAINES — une création demandée dans le corps
          seul reste normale, voir (d)) ;
      (b) avertit si un fichier cité par DOMAINES n'existe TOUJOURS pas une
          fois la tâche terminée ;
      (c) avertit si un fichier créé porte, une fois mis en minuscules et
          débarrassé de '_'/'-', le même nom qu'un autre fichier déjà
          existant ou créé sous `docs/contexte/` (ex. `onglet_parametre.md`
          vs `OngletParametre.md`) ;
      (d) si DOMAINES est présent (même avec des jetons tous invalides),
          avertit d'un fichier créé non cité — SANS ce champ, (d) ne
          s'applique pas : une création demandée dans le corps seul reste
          normale.
    "" si rien à signaler."""
    if mode != MODE_ECRITURE or tete_avant_traitement is None:
        return ""
    dossier = cwd_effectif / "docs" / "contexte"
    try:
        resultat = subprocess.run(
            ["git", "diff", "--name-only", "--diff-filter=A",
             f"{tete_avant_traitement}..HEAD", "--", "docs/contexte"],
            cwd=cwd_effectif, capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=30,
        )
        if resultat.returncode != 0:
            return ""
        crees = sorted({Path(l).name for l in resultat.stdout.splitlines() if l.strip()})
    except (OSError, subprocess.SubprocessError) as e:
        log.warning(f"  ⚠ Issue #{numero} : vérification DOMAINES de clôture impossible ({e}).")
        return ""

    lignes = []
    if crees:
        lignes.append(
            "fichiers créés sous `docs/contexte/` par cette issue : "
            + ", ".join(f"`{c}`" for c in crees) + "."
        )

    valides, _invalides = domaines_demandes(body)
    if valides:
        manquants = [n for n in valides if not (dossier / f"{n}.md").exists()]
        if manquants:
            lignes.append(
                "toujours introuvable après traitement : "
                + ", ".join(f"`docs/contexte/{n}.md`" for n in manquants)
                + " (cité par DOMAINES)."
            )

    try:
        existants = sorted(p.name for p in dossier.glob("*.md")) if dossier.is_dir() else []
    except OSError:
        existants = []

    def _cle(nom: str) -> str:
        return nom.lower().replace("_", "").replace("-", "")

    for c in crees:
        autres = sorted({n for n in existants + crees if n != c and _cle(n) == _cle(c)})
        if autres:
            lignes.append(
                f"`{c}` a un nom quasi identique à {', '.join(f'`{a}`' for a in autres)} "
                "une fois mis en minuscules sans '_'/'-' — vérifier qu'il ne s'agit pas "
                "d'un doublon créé sous un nom légèrement différent."
            )

    if _extraire_domaines_entete(body):
        non_cites = [c for c in crees if Path(c).stem not in valides]
        if non_cites:
            lignes.append(
                "fichier créé non cité par DOMAINES : "
                + ", ".join(f"`{c}`" for c in non_cites)
                + " — vérifier si l'index de CONTEXTE.md doit en recevoir la ligne."
            )

    if not lignes:
        return ""
    return "\n\n**Vérification DOMAINES (`docs/contexte/`)** — " + " ".join(lignes) + "\n"


def creation_demandee(body: str) -> bool:
    """Indique si l'issue porte `| CREATION | oui |` (issue #556) — déclencheur
    du bootstrap automatique d'un service CCW dédié, détecté tôt dans le
    dispatch, AVANT tout lancement de claude. Valeurs actives reconnues :
    oui/true/vrai (insensible à la casse). Absent ou toute autre valeur :
    dispatch normal inchangé (lancement de claude comme avant #556)."""
    return _extraire_champ_entete(body, "CREATION").strip().lower() in ("oui", "true", "vrai")

def extraire_champs_creation(body: str) -> dict[str, str]:
    """Extrait les 5 champs CREATION_* du corps de l'issue (issue #556).
    Chaque valeur manquante reste "" — la validation (champs requis tous
    présents) est faite par l'appelant, pas ici."""
    return {champ: _extraire_champ_entete(body, champ) for champ in CHAMPS_CREATION}

def _corps_avec_tokens_retires(body: str) -> str:
    """Retourne `body` avec les valeurs de CREATION_GH_TOKEN/CREATION_OAUTH_TOKEN
    remplacées par un placeholder (issue #556, §2.4 de #554) — limite le temps
    d'exposition résiduel des tokens chiffrés sur GitHub. Sans effet sur le
    reste du corps. Appelée dès que les valeurs sont extraites en mémoire :
    la suite du traitement ne relit plus jamais le corps de l'issue."""
    placeholder = "<retiré après application>"
    lignes = body.splitlines(keepends=True)
    for i, ligne in enumerate(lignes):
        parts = ligne.split("|")
        if len(parts) >= 3 and parts[1].strip().upper() in ("CREATION_GH_TOKEN", "CREATION_OAUTH_TOKEN"):
            parts[2] = f" {placeholder} "
            lignes[i] = "|".join(parts)
    return "".join(lignes)

def _editer_corps_issue(numero: int, nouveau_corps: str) -> bool:
    """Remplace le corps d'une issue (`gh issue edit --body-file`, même
    protection --body-file que commenter_issue contre la limite argv Windows,
    issue #237). Réservé au retrait des tokens chiffrés (issue #556, §2.4)."""
    fichier_tmp = None
    try:
        with tempfile.NamedTemporaryFile(
                mode="w", suffix=".md", delete=False,
                encoding="utf-8") as f:
            f.write(nouveau_corps)
            fichier_tmp = f.name
        res = subprocess.run(
            ["gh", "issue", "edit", str(numero),
             "--repo", CFG.depot,
             "--body-file", fichier_tmp],
            capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=30
        )
        if res.returncode != 0:
            log.error(f"Erreur édition du corps de l'issue #{numero} (code {res.returncode}) : {res.stderr.strip()}")
            return False
        return True
    except Exception as e:
        log.error(f"Erreur édition du corps de l'issue #{numero} : {e}")
        return False
    finally:
        if fichier_tmp:
            try:
                Path(fichier_tmp).unlink(missing_ok=True)
            except OSError:
                pass

def _resoudre_openssl() -> str:
    """Résout le chemin de l'exécutable openssl (issue #556), robuste au
    point d'attention découvert en #557 : sur CCW, openssl n'est disponible
    qu'après une installation manuelle séparée
    (C:\\Program Files\\OpenSSL-Win64\\bin\\openssl.exe — CHEMIN_OPENSSL_WIN64),
    PAS sur le PATH par défaut. Distinct de l'openssl embarqué par Git pour
    Windows (usr\\bin) qu'utilise provisionner.ps1 pour la GÉNÉRATION de la
    paire de clés (Resoudre-OpenSSL côté PowerShell, issue #554) — dupliqué
    ici plutôt que réutilisé : pas de dot-sourcing PowerShell depuis Python,
    et cette fonction n'a besoin que d'un CHEMIN, pas d'exécuter du PowerShell.

    Ordre de résolution :
      1. `openssl` sur le PATH (shutil.which — couvre Linux/CCL, où openssl
         est quasi toujours présent, et un CCW où l'installeur l'aurait
         ajouté au PATH) ;
      2. l'installation manuelle documentée (#557) ;
      3. le sous-dossier usr\\bin de Git pour Windows, en repli ultime (même
         binaire que celui utilisé à la génération des clés).

    Lève RuntimeError si aucune des trois ne mène à un fichier présent —
    erreur de configuration machine, traitée par l'appelant comme définitive
    (needs-human, aucun retry), jamais comme un échec transitoire."""
    depuis_path = shutil.which("openssl")
    if depuis_path:
        return depuis_path

    candidats = [CHEMIN_OPENSSL_WIN64]
    git_exe = shutil.which("git")
    if git_exe:
        # <GitRoot>\{bin,cmd}\git.exe → deux parents → <GitRoot> → usr\bin
        # (sibling de mingw64/bin/cmd dans une installation Git pour Windows
        # standard), PAS un sous-dossier de mingw64.
        racine_git = Path(git_exe).resolve().parent.parent
        candidats.append(racine_git / "usr" / "bin" / "openssl.exe")

    for candidat in candidats:
        if candidat.is_file():
            return str(candidat)

    raise RuntimeError(
        "openssl introuvable (ni sur le PATH, ni dans l'installation manuelle "
        f"{CHEMIN_OPENSSL_WIN64}, ni dans le usr\\bin de Git) — impossible de "
        "déchiffrer les tokens de bootstrap (issue #556)."
    )

def dechiffrer_token_bootstrap(valeur_base64: str, chemin_cle_privee: Path) -> str:
    """Déchiffre un token de bootstrap encodé en base64 (issue #556).

    Convention (documentée en détail dans BRIDGE_AGENT_DOC.md §16, à
    l'intention du formulaire à venir en 3/3) : le token en clair (UTF-8) est
    chiffré côté formulaire avec la clé PUBLIQUE de bootstrap via
    `openssl pkeyutl -encrypt -pubin -inkey bootstrap_publique.pem
     -pkeyopt rsa_padding_mode:oaep -pkeyopt rsa_oaep_md:sha256`, puis le
    résultat binaire est encodé en base64 SANS retour à la ligne (`base64
    -w0` ou équivalent) pour tenir dans une cellule de tableau markdown.
    Cette fonction inverse exactement cette chaîne : décodage base64 →
    `openssl pkeyutl -decrypt` avec le MÊME padding OAEP/SHA-256 (impératif —
    un mauvais padding fait ÉCHOUER le déchiffrement plutôt que de réussir
    silencieusement avec un résultat corrompu, propriété du padding OAEP) et
    la clé PRIVÉE locale.

    Lève ValueError (base64 invalide) ou RuntimeError (openssl absent ou en
    échec) — toutes deux traitées par l'appelant comme une erreur de
    configuration/issue définitive (needs-human, aucun retry)."""
    try:
        chiffre = base64.b64decode(valeur_base64, validate=True)
    except (binascii.Error, ValueError) as e:
        raise ValueError(f"base64 invalide : {e}") from e

    openssl = _resoudre_openssl()
    fichier_tmp = None
    try:
        with tempfile.NamedTemporaryFile(
                mode="wb", suffix=".bin", delete=False) as f:
            f.write(chiffre)
            fichier_tmp = f.name
        res = subprocess.run(
            [openssl, "pkeyutl", "-decrypt",
             "-inkey", str(chemin_cle_privee),
             "-pkeyopt", "rsa_padding_mode:oaep",
             "-pkeyopt", "rsa_oaep_md:sha256",
             "-in", fichier_tmp],
            capture_output=True, timeout=30
        )
        if res.returncode != 0:
            raise RuntimeError(
                f"openssl pkeyutl -decrypt a échoué (code {res.returncode}) : "
                f"{res.stderr.decode('utf-8', errors='replace').strip()}"
            )
        return res.stdout.decode("utf-8").strip()
    finally:
        if fichier_tmp:
            try:
                Path(fichier_tmp).unlink(missing_ok=True)
            except OSError:
                pass

def _ecrire_fichier_valeurs_creation(gh_token: str, oauth_token: str) -> Path:
    """Écrit le fichier temporaire « clé=valeur » consommé par
    `finaliser_projet_ccw_auto.ps1 -FichierValeurs` (issue #556) — MÊME
    format, vérifié par lecture du script avant d'écrire ce code, que celui
    déjà produit par `app/ccw.py` (`ccw_finaliser_projet`) : deux lignes
    `GH_TOKEN=`/`CLAUDE_CODE_OAUTH_TOKEN=` (plus de `TOPIC_NTFY=`, retiré en
    #989 étape C — le script PowerShell, rendu tolérant à son absence dès
    l'étape B, ne la lit de toute façon pas), UTF-8, AUCUN espace autour du
    `=` (`Lire-ValeurFichier` côté PowerShell ne rogne que la CLÉ, pas la
    valeur — un espace après `=` finirait dans le token). Permissions
    restreintes en best-effort (0600 ; sans effet réel sous NTFS/Windows,
    seulement sous POSIX — CCW reste protégé par les ACL du dossier temp
    utilisateur). Suppression laissée à l'appelant (finally, comme ccw.py)."""
    fd, chemin = tempfile.mkstemp(prefix="ccw-creation-vals-", suffix=".txt")
    try:
        os.chmod(chemin, 0o600)
    except OSError:
        pass
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(f"GH_TOKEN={gh_token}\n")
        f.write(f"CLAUDE_CODE_OAUTH_TOKEN={oauth_token}\n")
    return Path(chemin)

def _traiter_creation_projet_ccw(numero: int, body: str, labels: list[str], dry_run: bool) -> None:
    """Bootstrap automatique d'un service CCW dédié (issue #556, 2/3),
    déclenché par `| CREATION | oui |`. ENTIÈREMENT déterministe — n'invoque
    JAMAIS `claude` (décision #554 §2.5) : appelle directement les 2 scripts
    PowerShell déjà testés, EXACTEMENT comme le fait déjà l'onglet CCW de
    l'interface web (`app/ccw.py`, `ccw_ajouter_projet`/`ccw_finaliser_projet`)
    — à la différence près que watcher.py tourne DÉJÀ sur la machine CCW
    cible (appel PowerShell local, pas de couche SSH).

    Prend en charge la TOTALITÉ du cycle de vie de cette issue — pas d'ACK
    séparé (traitement synchrone, une seule tentative, contrairement au
    pipeline lancer_claude) : extraction, retrait immédiat des tokens
    chiffrés du corps GitHub (§2.4 de #554, avant même la tentative de
    déchiffrement), déchiffrement, écriture du fichier de valeurs, appel
    séquentiel des 2 scripts PowerShell, compte-rendu, puis fermeture ou
    `needs-human` selon le résultat. Retire `numero` de `issues_en_cours`
    (appelée avec l'entrée déjà ajoutée par l'appelant) SAUF en cas d'échec
    définitif (`needs-human` posé, cf. `_echec` ci-dessous) : l'issue reste
    alors suivie tant que le label n'est pas retiré manuellement (issue
    #576, même principe que le reste du fichier)."""
    log.info(f"→ Issue #{numero} : champ CREATION détecté — bootstrap automatique d'un service CCW dédié (#556).")

    def _echec(message: str) -> None:
        log.error(f"  ✗ Issue #{numero} (CREATION) : {message}")
        commenter_issue(
            numero,
            f"❌ Bootstrap automatique du service CCW échoué : {message}\n\n"
            f"Label `{LABEL_ECHEC}` posé — corrigez puis retirez-le pour relancer."
        )
        ajouter_label(numero, LABEL_ECHEC)
        notifier(
            labels,
            titre=f"❌ {CFG.nom} #{numero} — bootstrap CCW échoué",
            message=message,
            urgence_bureau="critical",
            numero=numero,
        )
        notifier_fin_sse(numero)
        # PAS de _issues_en_cours_retirer ici (issue #576) : `needs-human`
        # vient d'être posé — l'issue reste suivie tant que le label n'est
        # pas retiré manuellement (voir la réconciliation dans traiter_issue
        # et en tête de boucle principale). Les issues CREATION portent
        # toujours le label mode_write (seul émetteur : _creer_issue_gh dans
        # app/projet_ccw.py) — occupe donc aussi une place de
        # MAX_WRITE_PARALLELE, comme les autres échecs définitifs mode_write.
        if _deduire_mode(labels) == MODE_ECRITURE:
            _issue_write_bloquee_ajouter(numero)

    champs = extraire_champs_creation(body)
    nom_projet    = champs["CREATION_NOM_PROJET"]
    depot         = champs["CREATION_DEPOT"]
    gh_chiffre    = champs["CREATION_GH_TOKEN"]
    oauth_chiffre = champs["CREATION_OAUTH_TOKEN"]

    manquants = [nom for nom, valeur in champs.items() if not valeur]
    if manquants:
        _echec(f"champ(s) manquant(s) dans le corps de l'issue : {', '.join(manquants)}.")
        return

    if dry_run:
        log.info(f"[DRY-RUN] Issue #{numero} : bootstrap CCW simulé pour le projet '{nom_projet}' (dépôt {depot}) — aucun script exécuté, aucun token déchiffré.")
        commenter_resultat_avec_retry(
            numero,
            f"{MARQUEUR_RESULTAT}\n## Résultat\n\n"
            f"[DRY-RUN] Bootstrap CCW simulé pour le projet **{nom_projet}** — aucune "
            f"action réelle (ni décryptage, ni script PowerShell exécuté)."
        )
        fermer_issue(numero)
        _issues_en_cours_retirer(numero)
        return

    # §2.4 (#554) : retrait immédiat des tokens du corps GitHub — les valeurs
    # nécessaires sont déjà en mémoire ci-dessus, la suite ne relit plus
    # jamais le corps de l'issue. Best-effort : un échec ici est journalisé
    # mais NE bloque PAS le bootstrap (l'exposition résiduelle est fâcheuse,
    # pas bloquante en soi).
    if not _editer_corps_issue(numero, _corps_avec_tokens_retires(body)):
        log.warning(f"  Issue #{numero} : retrait des tokens du corps GitHub échoué (best-effort, traitement poursuivi).")

    if platform.system() != "Windows":
        _echec("cette opération nécessite les scripts PowerShell CCW — non exécutable sur cette plateforme (agent Linux, hors périmètre CCW).")
        return

    try:
        _resoudre_openssl()
    except RuntimeError as e:
        _echec(str(e))
        return

    if not CHEMIN_CLE_PRIVEE_BOOTSTRAP.is_file():
        _echec(f"clé privée de bootstrap introuvable ({CHEMIN_CLE_PRIVEE_BOOTSTRAP}) — provisionner.ps1 a-t-il été rejoué depuis la dernière réinstallation (issue #554) ?")
        return

    try:
        gh_token    = dechiffrer_token_bootstrap(gh_chiffre, CHEMIN_CLE_PRIVEE_BOOTSTRAP)
        oauth_token = dechiffrer_token_bootstrap(oauth_chiffre, CHEMIN_CLE_PRIVEE_BOOTSTRAP)
    except (ValueError, RuntimeError) as e:
        _echec(f"déchiffrement des tokens impossible ({e}).")
        return
    if not gh_token or not oauth_token:
        _echec("un des deux tokens déchiffrés est vide — chiffrement source probablement invalide.")
        return

    script_ajouter   = DOSSIER_PROVISIONING_WINDOWS / "ajouter_projet_ccw.ps1"
    script_finaliser = DOSSIER_PROVISIONING_WINDOWS / "finaliser_projet_ccw_auto.ps1"
    script_tokens    = DOSSIER_PROVISIONING_WINDOWS / "mettre_a_jour_tokens_ccw.ps1"
    for s in (script_ajouter, script_finaliser, script_tokens):
        if not s.is_file():
            _echec(f"script attendu introuvable : {s} — clone Bridge_Agent incomplet ou en retard ?")
            return

    # -ConserverLocalSystem (issue #860) : ce bootstrap tourne SANS console
    # interactive (service CCW-Watcher natif, subprocess sans stdin connecté)
    # — il ne peut pas répondre à l'invite de mot de passe masqué que le
    # script demanderait par défaut pour poser le compte de service, ce qui
    # bloquerait jusqu'à TIMEOUT_CREATION_CLONE. Ce flux (tokens GH_TOKEN +
    # CLAUDE_CODE_OAUTH_TOKEN déchiffrés ci-dessus) ne crée que des projets
    # Claude Code ; un projet nécessitant un compte de service nommé (ex.
    # Vibe, trousseau Windows) se crée en lançant ajouter_projet_ccw.ps1
    # -CompteService à la main sur le PC CCW.
    log.info(f"  Issue #{numero} : ajouter_projet_ccw.ps1 -NomProjet {nom_projet} -Depot {depot}…")
    try:
        res_ajouter = subprocess.run(
            ["powershell", "-ExecutionPolicy", "Bypass", "-File", str(script_ajouter),
             "-NomProjet", nom_projet, "-Depot", depot, "-ConserverLocalSystem"],
            capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=TIMEOUT_CREATION_CLONE,
        )
    except subprocess.TimeoutExpired:
        _echec(f"ajouter_projet_ccw.ps1 a dépassé le délai ({TIMEOUT_CREATION_CLONE}s — clone trop long ?).")
        return
    except Exception as e:
        _echec(f"erreur d'exécution de ajouter_projet_ccw.ps1 : {e}")
        return
    sortie_ajouter = (res_ajouter.stdout or "") + (res_ajouter.stderr or "")
    if res_ajouter.returncode != 0:
        _echec(
            f"ajouter_projet_ccw.ps1 a échoué (code {res_ajouter.returncode}).\n\n"
            f"<details><summary>Log complet</summary>\n\n```\n{sortie_ajouter}\n```\n</details>"
        )
        return

    log.info(f"  Issue #{numero} : finaliser_projet_ccw_auto.ps1 -NomProjet {nom_projet}…")
    chemin_valeurs = _ecrire_fichier_valeurs_creation(gh_token, oauth_token)
    try:
        res_finaliser = subprocess.run(
            ["powershell", "-ExecutionPolicy", "Bypass", "-File", str(script_finaliser),
             "-NomProjet", nom_projet, "-FichierValeurs", str(chemin_valeurs)],
            capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=TIMEOUT_CREATION_FINALISE,
        )
    except subprocess.TimeoutExpired:
        _echec(f"finaliser_projet_ccw_auto.ps1 a dépassé le délai ({TIMEOUT_CREATION_FINALISE}s).")
        return
    except Exception as e:
        _echec(f"erreur d'exécution de finaliser_projet_ccw_auto.ps1 : {e}")
        return
    finally:
        # finaliser_projet_ccw_auto.ps1 supprime déjà ce fichier dans son
        # propre finally PowerShell — nettoyage Python en DEUXIÈME ligne de
        # défense (même pattern que app/ccw.py, issue #174) : couvre le cas
        # où le script n'a jamais démarré ou a planté avant son propre finally.
        if chemin_valeurs.exists():
            try:
                chemin_valeurs.unlink()
            except OSError:
                pass

    sortie_finaliser = (res_finaliser.stdout or "") + (res_finaliser.stderr or "")
    # Codes de mettre_a_jour_tokens_ccw.ps1, relayés par finaliser_projet_ccw_auto.ps1 :
    # 0 = OK, 2 = à vérifier (avertissement, pas un échec), 1/autre = échec.
    if res_finaliser.returncode not in (0, 2):
        _echec(
            f"finaliser_projet_ccw_auto.ps1 a échoué (code {res_finaliser.returncode}).\n\n"
            f"<details><summary>Log complet</summary>\n\n```\n{sortie_ajouter}\n\n{sortie_finaliser}\n```\n</details>"
        )
        return

    avertissement = ("" if res_finaliser.returncode == 0 else
                      "\n\n⚠️ Tokens appliqués mais vérification finale non concluante (code 2) — relisez le log ci-dessous.")
    message_resultat = (
        f"{MARQUEUR_RESULTAT}\n## Résultat\n\n"
        f"✅ Service CCW dédié « CCW-Watcher-{nom_projet} » créé et finalisé pour le projet "
        f"**{nom_projet}** (dépôt `{depot}`).{avertissement}\n\n"
        f"<details><summary>Log complet</summary>\n\n```\n{sortie_ajouter}\n\n{sortie_finaliser}\n```\n</details>"
    )
    if not commenter_resultat_avec_retry(numero, message_resultat):
        log.error(f"  ✗ Commentaire de résultat #{numero} (CREATION) impossible après retries — issue laissée OUVERTE pour reprise.")
        notifier(
            labels,
            titre=f"⚠️ {CFG.nom} #{numero} — bootstrap CCW résultat non posté",
            message=f"Service CCW « {nom_projet} » créé, mais le commentaire de résultat a échoué (réseau).",
            urgence_bureau="critical",
            numero=numero,
        )
        _issues_en_cours_retirer(numero)
        return
    if not fermer_issue(numero):
        log.warning(f"  Fermeture de l'issue #{numero} (CREATION) incomplète — sera retentée au prochain cycle (garde d'idempotence).")
    log.info(f"  ✓ Issue #{numero} (CREATION) : service CCW « {nom_projet} » bootstrappé avec succès.")
    notifier(
        labels,
        titre=f"✅ {CFG.nom} #{numero} — service CCW « {nom_projet} » créé",
        message=f"Bootstrap automatique terminé pour le projet {nom_projet}.",
        urgence_bureau="normal",
        numero=numero,
    )
    notifier_fin_sse(numero)
    _issues_en_cours_retirer(numero)

# ─── Détection de conflit avec un watcher actif (issue #125) ───────────────────
# Variantes LOCALES de app.projets.lister_projets() et app.watchers.watcher_actif() :
# app.projets importe watcher — réutiliser ces fonctions ici créerait un import
# circulaire. On réplique donc la même logique (glob des .conf, sonde du fichier
# PID) plutôt que d'importer le package app depuis le watcher.

def _lister_projets_connus() -> list[Config]:
    """Charge tous les projets (un configs/*.conf = un projet). Équivalent local
    de app.projets.lister_projets() ; ignore silencieusement les configs
    invalides (même contrat : except SystemExit)."""
    projets = []
    for chemin in sorted(DOSSIER_SCRIPT.glob("configs/*.conf")):
        try:
            projets.append(charger_config(chemin))
        except SystemExit:
            pass
    return projets

def _watcher_actif(cfg: Config) -> bool:
    """Vrai si un watcher tourne pour ce projet. Équivalent local de
    app.watchers.watcher_actif() : lit le fichier PID et sonde le processus
    via _pid_vivant (issue #673 — cross-plateforme, os.kill(pid, 0) seul
    n'est pas portable Windows : le signal 0 y vaut CTRL_C_EVENT)."""
    pid_file = DOSSIER_LOGS / f"watcher-{cfg.nom}.pid"
    if not pid_file.exists():
        return False
    try:
        pid = int(pid_file.read_text().strip())
    except (OSError, ValueError):
        return False
    return _pid_vivant(pid)


def _compter_watchers_actifs() -> int:
    """Nombre de watchers actuellement en cours d'exécution, tous projets
    confondus (issue #220, champ nb_projets_actifs_au_lancement de l'historique
    des durées). Réutilise les mêmes fichiers PID (logs/watcher-<nom>.pid)
    que detecter_conflit_watcher, plutôt qu'un scan brut du dossier logs/."""
    return sum(1 for cfg in _lister_projets_connus() if _watcher_actif(cfg))


def detecter_conflit_watcher(repo_cible_resolu: Path, projet_courant: str) -> str | None:
    """Cherche un projet connu, watcher actif, dont le rep_travail ou le
    périmètre chevauche repo_cible_resolu (chemins résolus, égalité ou relation
    parent/enfant). Retourne le nom du projet en conflit, ou None.

    Approche pragmatique (issue #125) : pas de verrou distribué, juste de la
    transparence. Le projet courant est exclu (son propre watcher est forcément
    actif puisqu'il traite l'issue en cours)."""
    for cfg in _lister_projets_connus():
        if cfg.nom == projet_courant:
            continue
        if not _watcher_actif(cfg):
            continue
        candidats = [cfg.rep_travail]
        if cfg.perimetre:
            candidats += [Path(part.strip()) for part in cfg.perimetre.split(",")
                          if part.strip()]
        for candidat in candidats:
            try:
                cr = candidat.expanduser().resolve()
            except (OSError, RuntimeError):
                continue
            if (cr == repo_cible_resolu
                    or cr in repo_cible_resolu.parents
                    or repo_cible_resolu in cr.parents):
                return cfg.nom
    return None

def _ajouter_label_brut(numero: int, label: str) -> bool:
    """Un seul essai `gh issue edit --add-label`, sans mise en attente — voir
    `ajouter_label` ci-dessous (wrapper public) et `_rejouer_une_publication`
    (issue #952, qui rejoue cette primitive directement, sans jamais
    ré-enqueuer une publication déjà en attente)."""
    try:
        res = subprocess.run(
            ["gh", "issue", "edit", str(numero),
             "--repo", CFG.depot,
             "--add-label", label],
            capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=30
        )
        if res.returncode != 0:
            log.error(f"Erreur ajout label '{label}' sur issue #{numero} (code {res.returncode}) : {res.stderr.strip()}")
            return False
        return True
    except Exception as e:
        log.error(f"Erreur ajout label '{label}' sur issue #{numero} : {e}")
        return False


def ajouter_label(numero: int, label: str):
    """Ajoute un label à une issue sans la fermer.

    Best-effort strict côté APPELANT : un échec (notamment un label absent
    du dépôt — ce qui fait échouer `--add-label` sans lever d'exception côté
    subprocess) est journalisé pour diagnostic mais n'est jamais remonté à
    l'appelant (issue #768) — ajouter_label() ne retourne rien et ne lève
    jamais, par conception : un label manquant ou un échec gh ne doit jamais
    faire échouer le traitement ou la clôture de l'issue en cours.

    Depuis l'issue #952 : un échec N'EST PLUS seulement journalisé — le
    changement de label est mis en attente durable (`_mettre_en_attente`,
    action "label") et sera rejoué dès que `gh` répondra de nouveau (en
    particulier le label `needs-human` de l'abandon définitif : sans cette
    mise en attente, une panne réseau concomitante à l'abandon laissait
    l'issue ouverte SANS AUCUN label, cf. incident alchess/diagnostique_
    programme du 24/11/2026)."""
    if not _ajouter_label_brut(numero, label):
        _mettre_en_attente(numero, "label", {"label": label})

def _commenter_issue_brut(numero: int, message: str) -> bool:
    """Un seul essai `gh issue comment`, sans mise en attente — voir
    `commenter_issue` ci-dessous (wrapper public, utilisé par tout le reste
    du fichier) et `commenter_resultat_avec_retry`/`_rejouer_une_publication`
    (issue #952), qui appellent CETTE primitive directement pour ne jamais
    enqueuer la même publication plusieurs fois (une fois par tentative
    interne de retry, plutôt qu'une fois pour l'échec final).

    Retourne True si `gh` a réussi (returncode 0), False sinon. Avant issue #195
    le code de retour n'était jamais inspecté : `subprocess.run` retourne
    normalement même sur exit non-zéro, donc un échec réseau intermittent de
    `gh issue comment` restait silencieux côté Python.

    Passe le message via `--body-file` (fichier temporaire UTF-8) plutôt que
    `--body <message>` (issue #237) : sous Windows la ligne de commande est
    plafonnée à 32767 caractères, dépassés par un rapport de build
    multi-étapes — `gh` retournait alors un exit code 0 sans avoir rien posté
    (troncature silencieuse en amont). `--body-file` supprime aussi tout
    problème d'échappement de shell."""
    fichier_tmp = None
    try:
        with tempfile.NamedTemporaryFile(
                mode="w", suffix=".md", delete=False,
                encoding="utf-8") as f:
            f.write(message)
            fichier_tmp = f.name
        res = subprocess.run(
            ["gh", "issue", "comment", str(numero),
             "--repo", CFG.depot,
             "--body-file", fichier_tmp],
            capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=30
        )
        if res.returncode != 0:
            log.error(f"Erreur commentaire issue #{numero} (code {res.returncode}) : {res.stderr.strip()}")
            return False
        return True
    except Exception as e:
        log.error(f"Erreur commentaire issue #{numero} : {e}")
        return False
    finally:
        if fichier_tmp:
            try:
                Path(fichier_tmp).unlink(missing_ok=True)
            except OSError:
                pass

def commenter_issue(numero: int, message: str) -> bool:
    """Poste un commentaire sur une issue (ACK, échec, diagnostic,
    interruption — tout commentaire NON critique au sens de l'issue #195,
    voir `commenter_resultat_avec_retry` pour le commentaire de résultat).

    Retourne True si `gh` a réussi, False sinon (comportement inchangé pour
    l'appelant). Depuis l'issue #952 : un échec met désormais le texte
    COMPLET en attente durable (`_mettre_en_attente`, action "commentaire")
    plutôt que de simplement le journaliser et le perdre — rejoué dans
    l'ordre dès que `gh` répond de nouveau."""
    ok = _commenter_issue_brut(numero, message)
    if not ok:
        _mettre_en_attente(numero, "commentaire", {"texte": message})
    return ok

def editer_dernier_commentaire(numero: int, message: str) -> bool:
    """Édite le dernier commentaire posté par le watcher sur l'issue
    (`gh issue comment --edit-last`), au lieu d'en poster un nouveau.

    Sert à enrichir le commentaire de résultat déjà posté avec le bloc de
    calibration TIMEOUT (issue #222) : la durée réelle et le TIMEOUT_suggéré
    ne sont connus qu'APRÈS la fermeture de l'issue (maj_calibration_timeout
    a besoin de duree_reelle), donc après le premier `commenter_resultat_avec_
    retry`. Best-effort : un échec ici n'affecte ni la clôture déjà effectuée
    ni le commentaire déjà en place (juste privé de son bloc calibration).

    Passe le message via `--body-file` pour la même raison que
    `commenter_issue` (issue #237)."""
    fichier_tmp = None
    try:
        with tempfile.NamedTemporaryFile(
                mode="w", suffix=".md", delete=False,
                encoding="utf-8") as f:
            f.write(message)
            fichier_tmp = f.name
        res = subprocess.run(
            ["gh", "issue", "comment", str(numero),
             "--repo", CFG.depot,
             "--edit-last",
             "--body-file", fichier_tmp],
            capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=30
        )
        if res.returncode != 0:
            log.error(f"Erreur édition dernier commentaire issue #{numero} (code {res.returncode}) : {res.stderr.strip()}")
            return False
        return True
    except Exception as e:
        log.error(f"Erreur édition dernier commentaire issue #{numero} : {e}")
        return False
    finally:
        if fichier_tmp:
            try:
                Path(fichier_tmp).unlink(missing_ok=True)
            except OSError:
                pass

def _commentaire_marque_present(numero: int, marqueur: str = MARQUEUR_RESULTAT) -> bool:
    """Relit l'issue et indique si un commentaire portant `marqueur` est bien
    présent (issue #237). Sert à VÉRIFIER qu'un commentaire a réellement été
    créé plutôt que de faire confiance au seul code de retour de `gh` (celui-ci
    peut rendre 0 sans qu'aucun commentaire n'existe, cf. issue #236).

    En cas d'erreur de lecture, retourne False (on ne peut pas confirmer la
    présence => la tentative est traitée comme un échec, quitte à reposter)."""
    try:
        res = subprocess.run(
            ["gh", "issue", "view", str(numero),
             "--repo", CFG.depot,
             "--json", "comments"],
            capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=30
        )
        if res.returncode != 0:
            log.error(f"Erreur lecture commentaires issue #{numero} (code {res.returncode}) : {res.stderr.strip()}")
            return False
        data = json.loads(res.stdout or "{}")
        return any(marqueur in (c.get("body") or "")
                   for c in data.get("comments", []))
    except Exception as e:
        log.error(f"Erreur vérification présence commentaire issue #{numero} : {e}")
        return False

def _lister_commentaires(numero: int) -> list[str]:
    """Récupère les corps de tous les commentaires actuels de l'issue, dans
    l'ordre chronologique renvoyé par `gh` — sert à détecter une RELANCE
    (issue #592, voir `_issue_est_relance`). Best-effort : liste vide en cas
    d'erreur de lecture (aucune RELANCE détectée plutôt qu'une exception qui
    interromprait le traitement)."""
    try:
        res = subprocess.run(
            ["gh", "issue", "view", str(numero),
             "--repo", CFG.depot,
             "--json", "comments"],
            capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=30
        )
        if res.returncode != 0:
            log.error(f"Erreur lecture commentaires issue #{numero} (code {res.returncode}) : {res.stderr.strip()}")
            return []
        data = json.loads(res.stdout or "{}")
        return [c.get("body") or "" for c in data.get("comments", [])]
    except Exception as e:
        log.error(f"Erreur lecture commentaires issue #{numero} : {e}")
        return []

def _issue_est_relance(commentaires: list[str]) -> bool:
    """True si `commentaires` (historique de l'issue AVANT l'ACK courante)
    contient déjà un message d'échec définitif du watcher (préfixe
    `MARQUEUR_ECHEC_TENTATIVES`, posté avant needs-human) — signe d'une
    RELANCE (champ RELANCE, issue #516) plutôt que d'un premier traitement.
    Voir `maj_calibration_timeout` (issue #592) pour l'usage : la durée
    mesurée pour une RELANCE est alors exclue de la calibration TIMEOUT."""
    return any(MARQUEUR_ECHEC_TENTATIVES in c for c in commentaires)

def commenter_resultat_avec_retry(numero: int, message: str) -> bool:
    """Poste le commentaire de RÉSULTAT avec retry/backoff (issue #195).

    1 tentative initiale, puis jusqu'à 3 tentatives espacées de 5, 10 puis 20 s
    (DELAIS_RETRY_RESULTAT). Retourne True dès qu'une tentative réussit, False si
    toutes échouent. Réservé au commentaire de résultat : l'ACK et le message
    d'échec restent best-effort sans retry.

    VÉRIFICATION post-publication (issue #236/#237) : un exit code 0 de `gh`
    ne suffit plus à conclure au succès — l'incident #236 a montré un
    commentaire jamais créé malgré un code de retour 0 (dépassement de la
    limite argv Windows, cf. `commenter_issue`). Après chaque tentative
    rendant 0, on relit l'issue et on exige la présence effective du
    commentaire (marqueur `MARQUEUR_RESULTAT`, ajouté par l'appelant en tête
    de `message`) avant de retourner True. Si la relecture ne le trouve pas,
    la tentative est traitée comme un échec et on enchaîne sur la suivante.

    Mise en attente durable (issue #952) : utilise `_commenter_issue_brut`
    (jamais le wrapper public `commenter_issue`) pour ses tentatives
    INTERNES — sans ça, chacun des 4 essais mettrait le MÊME message en
    attente séparément. Seul l'échec FINAL (les 4 tentatives épuisées)
    enqueue, une seule fois, action "commentaire_resultat" (rejouée par
    `_rejouer_une_publication`, qui ferme l'issue dès que cette
    republication réussit — incident rummikub #265 du 24/11/2026 : texte du
    rapport perdu, issue restée ouverte sans label)."""
    def _tentative() -> bool:
        if not _commenter_issue_brut(numero, message):
            return False
        if not _commentaire_marque_present(numero):
            log.error(
                f"  Commentaire de résultat #{numero} : `gh` a rendu 0 mais aucun "
                f"commentaire correspondant n'a été retrouvé à la relecture — "
                f"traité comme un échec (issue #236)."
            )
            return False
        return True

    if _tentative():
        return True
    for delai in DELAIS_RETRY_RESULTAT:
        log.warning(f"  Commentaire de résultat #{numero} échoué — nouvelle tentative dans {delai}s.")
        time.sleep(delai)
        if _tentative():
            return True
    log.error(f"  Commentaire de résultat #{numero} échoué après {1 + len(DELAIS_RETRY_RESULTAT)} tentatives.")
    _mettre_en_attente(numero, "commentaire_resultat", {"texte": message})
    return False

def resultat_deja_poste(numero: int) -> bool:
    """Garde d'idempotence (issue #195) : indique si l'issue porte déjà un
    commentaire de résultat posté par le watcher.

    Repère le commentaire par `MARQUEUR_RESULTAT` (issue #237), une ligne HTML
    invisible ajoutée en tête du message de résultat — et non plus par la
    sous-chaîne "## Résultat", qui matchait aussi "## Résultat attendu" (titre
    de section présent dans quasi toutes nos issues) : si ce texte atterrissait
    un jour dans un commentaire, l'ancienne garde fermait l'issue sans rien
    traiter.

    Sert à éviter un retraitement complet à tort si l'issue est reprise alors
    qu'un cycle précédent avait réussi le commentaire mais échoué la fermeture
    (coupure réseau entre `comment` et `close`). En cas d'erreur de lecture, on
    retourne False (comportement historique : on retraite) plutôt que de risquer
    de sauter à tort une issue réellement non traitée."""
    return _commentaire_marque_present(numero)

def _fermer_issue_brut(numero: int) -> bool:
    """Un seul essai `gh issue close`, sans mise en attente ni label — voir
    `fermer_issue` ci-dessous (wrapper public) et `_rejouer_une_publication`
    (issue #952, qui rejoue cette primitive directement pour l'action
    "fermeture")."""
    try:
        res_close = subprocess.run(
            ["gh", "issue", "close", str(numero), "--repo", CFG.depot],
            capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=30
        )
        if res_close.returncode != 0:
            log.error(f"Erreur fermeture issue #{numero} (code {res_close.returncode}) : {res_close.stderr.strip()}")
            return False
        return True
    except Exception as e:
        log.error(f"Erreur fermeture issue #{numero} : {e}")
        return False


def fermer_issue(numero: int) -> bool:
    """Ferme une issue, ajoute le label 'done' puis le label d'agent
    d'exécution (CFG.label_agent, issue #768, best-effort — voir plus bas).

    Retourne True seulement si les DEUX sous-commandes (`close` puis
    `add-label`) ont réussi (issue #238, sur le modèle de `commenter_issue`
    depuis #195) : avant #238 aucun des deux codes de retour n'était
    inspecté, si bien qu'une issue pouvait être fermée sans recevoir le
    label 'done', ou le recevoir sans être fermée, en silence complet — deux
    états incohérents ensuite mal interprétés par la garde d'idempotence
    (LABEL_FAIT / resultat_deja_poste en tête de `traiter_issue`) et par
    l'interface web.

    Les deux sous-commandes sont tentées inconditionnellement (comme avant
    #238), pour ne pas transformer un échec de `close` en un label manquant
    évitable. Aucune compensation automatique IMMÉDIATE en cas d'échec
    partiel : on se contente de journaliser l'état incohérent obtenu, pour
    diagnostic — la compensation DIFFÉRÉE passe désormais par la mise en
    attente durable ci-dessous (issue #952, action "fermeture" pour `close`,
    "label" pour le label 'done' via `ajouter_label`, déjà auto-enqueueuse)."""
    try:
        close_ok = _fermer_issue_brut(numero)
        if not close_ok:
            _mettre_en_attente(numero, "fermeture", {})

        label_ok = _ajouter_label_brut(numero, LABEL_FAIT)
        if not label_ok:
            log.error(f"Erreur ajout label '{LABEL_FAIT}' sur issue #{numero}.")
            _mettre_en_attente(numero, "label", {"label": LABEL_FAIT})

        if close_ok and not label_ok:
            log.error(f"  État incohérent issue #{numero} : FERMÉE mais SANS le label '{LABEL_FAIT}' (compensation différée via publication en attente).")
        elif label_ok and not close_ok:
            log.error(f"  État incohérent issue #{numero} : label '{LABEL_FAIT}' posé mais issue NON fermée (compensation différée via publication en attente).")

        # Label identifiant l'AGENT D'EXÉCUTION qui a traité l'issue
        # (CFG.label_agent, issue #768) — posé en même temps que LABEL_FAIT,
        # mais via ajouter_label() plutôt qu'en inspectant le résultat comme
        # ci-dessus : purement best-effort, il ne doit JAMAIS influer sur
        # close_ok/label_ok ni sur la valeur retournée par fermer_issue(). Un
        # label absent du dépôt (pas encore provisionné, voir
        # nouveau_projet.LABELS) échoue silencieusement côté `gh` — journalisé
        # par ajouter_label(), sans conséquence ici.
        ajouter_label(numero, CFG.label_agent)

        # Checkpoint de fin de traitement (issue #615) : rafraîchit le quota
        # GraphQL partagé pour que le widget /rate-limit reflète l'activité de
        # CE watcher dans les secondes qui suivent, sans attendre le prochain
        # polling à intervalle fixe du widget.
        etat_rate_limit.maj_rate_limit("watcher.fermer_issue")

        return close_ok and label_ok
    except Exception as e:
        log.error(f"Erreur fermeture issue #{numero} : {e}")
        return False


def _fermer_issue_sans_done(numero: int) -> bool:
    """Ferme une issue SANS poser le label 'done' (issue #903, repli
    « fin de session interactive sans rapport », étude #888 étape 3) — à la
    différence de `fermer_issue` ci-dessus, dont c'est précisément le but.
    Une issue fermée SANS ce label signale ainsi, par construction, une fin
    de session sans rapport — distincte d'une clôture normale. Pose malgré
    tout CFG.label_agent (best-effort, même esprit que `fermer_issue`),
    purement informatif sur l'agent qui a traité l'issue.

    Retourne True seulement si la fermeture elle-même (`gh issue close`) a
    réussi — l'appelant (`_finaliser_session_interactive_sans_rapport`) s'en
    sert pour décider s'il peut considérer cette fin de session comme
    entièrement traitée (jamais sur la base du seul label CFG.label_agent,
    purement informatif). Depuis l'issue #952 : un échec de la fermeture
    elle-même est mis en attente durable (action "fermeture", même mécanisme
    que `fermer_issue`)."""
    close_ok = _fermer_issue_brut(numero)
    if not close_ok:
        _mettre_en_attente(numero, "fermeture", {})
    ajouter_label(numero, CFG.label_agent)
    etat_rate_limit.maj_rate_limit("watcher.fermer_issue_sans_done")
    return close_ok


def _lister_processus_pgid(pgid: int, exclure_pid: int | None = None) -> list[tuple[int, str]]:
    """POSIX uniquement. Liste (pid, ligne de commande) des process actuellement
    vivants dont le pgid vaut exactement pgid, hors exclure_pid. Lecture directe
    de /proc, sans dépendance externe (psutil). Best-effort : un process qui
    disparaît pendant l'énumération (race normale) est simplement ignoré."""
    resultat = []
    proc_dir = Path("/proc")
    if not proc_dir.is_dir():
        return resultat
    for entree in proc_dir.iterdir():
        if not entree.name.isdigit():
            continue
        pid = int(entree.name)
        if pid == exclure_pid:
            continue
        try:
            if os.getpgid(pid) != pgid:
                continue
            cmdline = entree.joinpath("cmdline").read_bytes().replace(b"\0", b" ").decode("utf-8", "replace").strip()
        except (ProcessLookupError, FileNotFoundError, PermissionError):
            continue
        resultat.append((pid, cmdline or "(cmdline indisponible)"))
    return resultat


_JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000
_JobObjectExtendedLimitInformation = 9
# Seuls droits requis par AssignProcessToJobObject (documentation Microsoft) :
# PROCESS_SET_QUOTA + PROCESS_TERMINATE — plutôt que l'ancien
# _PROCESS_ALL_ACCESS = 0x1F0FFF (valeur pré-Vista, toujours fonctionnelle
# mais bien plus large que nécessaire ; issue #251).
_PROCESS_SET_QUOTA = 0x0100
_PROCESS_TERMINATE = 0x0001
_PROCESS_ACCES_JOB = _PROCESS_SET_QUOTA | _PROCESS_TERMINATE
# Droit minimal (Vista+) pour sonder l'existence d'un process via OpenProcess
# SANS pouvoir agir dessus — utilisé par _pid_vivant (issue #584), même esprit
# de moindre privilège que _PROCESS_ACCES_JOB ci-dessus.
_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
# Droit supplémentaire requis pour attendre le signal de terminaison d'un
# process via WaitForSingleObject (issue #886, _attendre_signal_windows) —
# PROCESS_QUERY_LIMITED_INFORMATION seul ne suffit pas à l'obtenir.
_SYNCHRONIZE = 0x00100000
_WAIT_OBJECT_0 = 0x00000000
# Valeur documentée (winbase.h) du code de sortie d'un process Windows qui
# n'a PAS encore appelé ExitProcess — toute autre valeur lue par
# GetExitCodeProcess est un FAIT CERTAIN de terminaison (issue #886, voir
# _etat_processus_windows).
_STILL_ACTIVE = 259

# ─── Job Object PERSISTANT (issue #695) ─────────────────────────────────────
# Distinct du job transitoire ci-dessus (créé/fermé à chaque tâche claude,
# jamais nommé) : celui-ci est créé UNE FOIS au démarrage du watcher
# (_preparer_job_persistant_windows, appelée depuis main()), nommé de façon
# déterministe (nom_job_watcher_windows) et jamais fermé explicitement — il
# doit rester ouvrable PAR NOM depuis un AUTRE process (new_issue.py /
# app/interruption.py) tout au long de la vie du watcher, pour lister et
# tuer l'arbre complet (lui + toute sa descendance, claude compris par
# héritage de Job) au moment d'un « Interrompre », sans dépendre de /proc
# (absent sous Windows) ni de CreateToolhelp32Snapshot.
_JOB_OBJECT_ASSIGN_PROCESS = 0x0001
_JOB_OBJECT_QUERY          = 0x0004
_JOB_OBJECT_TERMINATE      = 0x0008
_JobObjectBasicProcessIdList = 3
# Marge large : arbre watcher + claude + descendance de claude — bien
# au-delà de ce qu'une seule tâche peut réalistement engendrer.
_CAPACITE_PID_JOB_PERSISTANT = 512


class _JOBOBJECT_BASIC_PROCESS_ID_LIST(ctypes.Structure):
    _fields_ = [
        ("NumberOfAssignedProcesses", ctypes.wintypes.DWORD),
        ("NumberOfProcessIdsInList", ctypes.wintypes.DWORD),
        ("ProcessIdList", ctypes.c_size_t * _CAPACITE_PID_JOB_PERSISTANT),
    ]


class _JOBOBJECT_BASIC_LIMIT_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("PerProcessUserTimeLimit", ctypes.c_int64),
        ("PerJobUserTimeLimit", ctypes.c_int64),
        ("LimitFlags", ctypes.wintypes.DWORD),
        ("MinimumWorkingSetSize", ctypes.c_size_t),
        ("MaximumWorkingSetSize", ctypes.c_size_t),
        ("ActiveProcessLimit", ctypes.wintypes.DWORD),
        ("Affinity", ctypes.c_size_t),
        ("PriorityClass", ctypes.wintypes.DWORD),
        ("SchedulingClass", ctypes.wintypes.DWORD),
    ]


class _IO_COUNTERS(ctypes.Structure):
    _fields_ = [
        ("ReadOperationCount", ctypes.c_uint64),
        ("WriteOperationCount", ctypes.c_uint64),
        ("OtherOperationCount", ctypes.c_uint64),
        ("ReadTransferCount", ctypes.c_uint64),
        ("WriteTransferCount", ctypes.c_uint64),
        ("OtherTransferCount", ctypes.c_uint64),
    ]


class _JOBOBJECT_EXTENDED_LIMIT_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("BasicLimitInformation", _JOBOBJECT_BASIC_LIMIT_INFORMATION),
        ("IoInfo", _IO_COUNTERS),
        ("ProcessMemoryLimit", ctypes.c_size_t),
        ("JobMemoryLimit", ctypes.c_size_t),
        ("PeakProcessMemoryUsed", ctypes.c_size_t),
        ("PeakJobMemoryUsed", ctypes.c_size_t),
    ]


def _declarer_prototypes_kernel32_windows():
    """Windows uniquement — appelée une seule fois, à l'import du module,
    depuis la garde `if os.name == "nt"` ci-dessous. Déclare restype/argtypes
    des fonctions kernel32 utilisées pour l'objet Job (issue #251, suite
    #249) : sans cela, ctypes suppose par défaut un retour c_int (32 bits
    signés) alors que CreateJobObjectW/OpenProcess retournent un HANDLE — 64
    bits sur Windows x64. La valeur est alors tronquée silencieusement ; ça
    fonctionne tant que le handle noyau reste une petite valeur, mais rien
    ne le garantit, et le handle tronqué est ensuite repassé en argument à
    SetInformationJobObject/AssignProcessToJobObject/CloseHandle où il subit
    une seconde troncature à l'appel. Ne pas exécuter sous Linux : accède à
    ctypes.windll, absent hors Windows."""
    wt = ctypes.wintypes
    k32 = ctypes.windll.kernel32

    k32.CreateJobObjectW.restype = wt.HANDLE
    k32.CreateJobObjectW.argtypes = (wt.LPVOID, wt.LPCWSTR)

    k32.SetInformationJobObject.restype = wt.BOOL
    k32.SetInformationJobObject.argtypes = (wt.HANDLE, ctypes.c_int, wt.LPVOID, wt.DWORD)

    k32.OpenProcess.restype = wt.HANDLE
    k32.OpenProcess.argtypes = (wt.DWORD, wt.BOOL, wt.DWORD)

    k32.AssignProcessToJobObject.restype = wt.BOOL
    k32.AssignProcessToJobObject.argtypes = (wt.HANDLE, wt.HANDLE)

    k32.CloseHandle.restype = wt.BOOL
    k32.CloseHandle.argtypes = (wt.HANDLE,)

    # Job persistant nommé (issue #695) : auto-assignation du watcher à son
    # propre démarrage (GetCurrentProcess, pseudo-handle — jamais à fermer),
    # puis ouverture PAR NOM/liste des PID/terminaison depuis un AUTRE
    # process (app/interruption.py).
    k32.GetCurrentProcess.restype = wt.HANDLE
    k32.GetCurrentProcess.argtypes = ()

    k32.OpenJobObjectW.restype = wt.HANDLE
    k32.OpenJobObjectW.argtypes = (wt.DWORD, wt.BOOL, wt.LPCWSTR)

    k32.QueryInformationJobObject.restype = wt.BOOL
    k32.QueryInformationJobObject.argtypes = (
        wt.HANDLE, ctypes.c_int, wt.LPVOID, wt.DWORD, ctypes.POINTER(wt.DWORD))

    k32.TerminateJobObject.restype = wt.BOOL
    k32.TerminateJobObject.argtypes = (wt.HANDLE, wt.UINT)

    # Chemin de l'exécutable d'un PID étranger, en repli de cmdline (absente
    # sous Windows sans CreateToolhelp32Snapshot/WMI — voir
    # app.interruption._cmdline_windows).
    k32.QueryFullProcessImageNameW.restype = wt.BOOL
    k32.QueryFullProcessImageNameW.argtypes = (
        wt.HANDLE, wt.DWORD, wt.LPWSTR, ctypes.POINTER(wt.DWORD))

    # Code de sortie réel d'un process (issue #886 — distinct de la seule
    # existence du handle, voir _etat_processus_windows) + attente passive de
    # son signal de terminaison (_attendre_signal_windows), utilisées par
    # _pid_vivant et app.interruption._arreter_arbre_windows.
    k32.GetExitCodeProcess.restype = wt.BOOL
    k32.GetExitCodeProcess.argtypes = (wt.HANDLE, ctypes.POINTER(wt.DWORD))

    k32.WaitForSingleObject.restype = wt.DWORD
    k32.WaitForSingleObject.argtypes = (wt.HANDLE, wt.DWORD)


if os.name == "nt":
    _declarer_prototypes_kernel32_windows()


def _creer_job_windows_kill_on_close():
    """Windows uniquement. Crée un objet Job noyau avec le flag
    JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE : fermer son handle (CloseHandle)
    termine immédiatement TOUT process qui y est encore assigné, sans avoir
    besoin de connaître le moindre PID à cet instant-là — à la différence de
    `taskkill /PID <pid> /T /F`, qui doit reparcourir l'arbre généalogique du
    PID au moment de l'appel et échoue donc dès que ce PID n'existe plus
    (voir _nettoyer_arbre_claude). Retourne le handle du job en cas de
    succès, sinon None (chaque échec est journalisé par l'appelant)."""
    job = ctypes.windll.kernel32.CreateJobObjectW(None, None)
    if not job:
        return None

    info = _JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
    info.BasicLimitInformation.LimitFlags = _JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    ok = ctypes.windll.kernel32.SetInformationJobObject(
        job, _JobObjectExtendedLimitInformation,
        ctypes.byref(info), ctypes.sizeof(info),
    )
    if not ok:
        ctypes.windll.kernel32.CloseHandle(job)
        return None
    return job


def _assigner_job_windows(job, pid: int) -> bool:
    """Windows uniquement. Assigne le process `pid` au job `job` — doit être
    appelé pendant que ce process est encore vivant (juste après son
    démarrage), condition nécessaire et suffisante : une fois assigné, un
    process reste dans le job jusqu'à sa mort ou la fermeture du job, qu'il
    ait ou non survécu à claude entre-temps."""
    handle = ctypes.windll.kernel32.OpenProcess(_PROCESS_ACCES_JOB, False, pid)
    if not handle:
        return False
    try:
        return bool(ctypes.windll.kernel32.AssignProcessToJobObject(job, handle))
    finally:
        ctypes.windll.kernel32.CloseHandle(handle)


def _preparer_job_windows(pid: int):
    """Windows uniquement. Crée l'objet Job et y assigne immédiatement `pid`
    (voir _creer_job_windows_kill_on_close / _assigner_job_windows). À
    appeler juste après le Popen du process claude, PENDANT qu'il est
    vivant — c'est le seul moment où l'assignation est possible. Retourne
    le handle à conserver jusqu'à _nettoyer_arbre_claude (qui le fermera),
    ou None si la préparation a échoué à une étape ou l'autre ; chaque échec
    est journalisé ici (issue #249 point 3 : ne jamais rester silencieux)."""
    job = _creer_job_windows_kill_on_close()
    if job is None:
        log.warning(
            f"Objet Job Windows non créé pour claude (PID {pid}) : le "
            f"nettoyage de fin de tâche ne pourra pas garantir la "
            f"terminaison de sa descendance si elle survit (issue #249)."
        )
        return None
    if not _assigner_job_windows(job, pid):
        log.warning(
            f"Échec d'assignation du process claude (PID {pid}) à l'objet "
            f"Job Windows : le nettoyage de fin de tâche ne pourra pas "
            f"garantir la terminaison de sa descendance si elle survit "
            f"(issue #249)."
        )
        try:
            ctypes.windll.kernel32.CloseHandle(job)
        except Exception:
            pass
        return None
    return job


def nom_job_watcher_windows(nom_projet: str) -> str:
    """Nom déterministe (namespace de session par défaut, pas de préfixe
    Local\\/Global\\ : watcher et new_issue.py tournent dans la même session
    utilisateur) de l'objet Job PERSISTANT représentant l'arbre COMPLET du
    watcher `nom_projet` — lui-même + toute sa descendance (claude, et ses
    propres enfants, par héritage de Job). Utilisé à la création
    (_preparer_job_persistant_windows, côté watcher.py) et à la réouverture
    (app/interruption.py, AUTRE process — issue #695) : DOIT rester
    identique des deux côtés."""
    return f"BridgeAgentWatcher_{nom_projet}"


def _preparer_job_persistant_windows(nom_projet: str) -> None:
    """Windows uniquement — appelée une seule fois, au démarrage du watcher
    (voir main(), garde `os.name == "nt"`), AVANT tout lancement de claude.
    Crée l'objet Job NOMMÉ de ce watcher (nom_job_watcher_windows) et s'y
    auto-assigne (GetCurrentProcess — pseudo-handle valide uniquement dans
    CE process, jamais à fermer).

    Toute la descendance ultérieure du watcher (claude, et sa propre
    descendance) en hérite AUTOMATIQUEMENT dès sa création (héritage de Job
    Windows — aucun code supplémentaire requis), y compris les process
    séparément assignés à leur propre job transitoire pour #249
    (_preparer_job_windows) : depuis Windows 8, un process peut appartenir à
    plusieurs jobs imbriqués simultanément, celui-ci devenant alors
    l'ancêtre de la hiérarchie plutôt qu'un remplaçant.

    Différence structurante avec _preparer_job_windows (par tâche claude,
    kill-on-close, anonyme, fermé par _nettoyer_arbre_claude) : celui-ci est
    NOMMÉ et n'est JAMAIS fermé explicitement — il doit rester ouvrable par
    son nom depuis app/interruption.py (AUTRE process, new_issue.py) tout au
    long de la vie du watcher, pour lister (QueryInformationJobObject) puis
    tuer (TerminateJobObject) l'arbre complet au moment d'un « Interrompre »
    (issue #695). Pas de flag KILL_ON_JOB_CLOSE ici : la terminaison passe
    par TerminateJobObject (agit immédiatement sur tous les membres, sans
    devoir fermer/dupliquer de handle entre processus), jamais par une
    fermeture de handle.

    Best-effort, comme le reste de l'infra Job (#249/#251) : un échec est
    journalisé mais ne bloque JAMAIS le démarrage du watcher — seul le
    bouton Interrompre en pâtirait (repli documenté dans
    app.interruption : au minimum le PID du watcher, lu depuis son fichier
    PID, reste arrêtable directement)."""
    nom = nom_job_watcher_windows(nom_projet)
    job = ctypes.windll.kernel32.CreateJobObjectW(None, nom)
    if not job:
        log.warning(
            f"Objet Job Windows persistant « {nom} » non créé pour le "
            f"watcher « {nom_projet} » : le bouton Interrompre ne pourra "
            f"lister/tuer que le process watcher lui-même, pas sa "
            f"descendance (issue #695)."
        )
        return
    soi = ctypes.windll.kernel32.GetCurrentProcess()
    if not ctypes.windll.kernel32.AssignProcessToJobObject(job, soi):
        log.warning(
            f"Échec d'auto-assignation du watcher « {nom_projet} » à son "
            f"objet Job Windows persistant « {nom} » : le bouton Interrompre "
            f"ne pourra lister/tuer que le process watcher lui-même, pas sa "
            f"descendance (issue #695)."
        )


def _nettoyer_arbre_claude(proc: subprocess.Popen, job_windows=None) -> None:
    """Garantit qu'aucun process de l'arbre engendré par CE claude (proc.pid) ne
    survive au retour de lancer_claude (issue #247, révisé #249). Appelée
    depuis un `finally` : couvre indifféremment succès, échec, TimeoutExpired
    et exception.

    Cas réel à l'origine de l'issue : un `cmd.exe` lancé par un script de build
    Windows (pushd + .bat) survivait à la fermeture de l'issue et gardait un
    verrou sur le partage réseau utilisé comme répertoire courant, rendant
    l'exécutable produit injouable jusqu'à un `taskkill` manuel — sans le
    moindre signal dans le journal.

    Pourquoi `taskkill /PID <pid> /T /F` NE SUFFIT PAS (issue #249) : cette
    fonction s'exécute dans le `finally` de lancer_claude, donc APRÈS le
    retour de `proc.communicate()` — à cet instant le process claude est déjà
    terminé et réapé par l'OS. Or taskkill a besoin que le PID cible EXISTE
    ENCORE pour remonter son arbre généalogique ; sur un PID mort, il échoue
    immédiatement (« process not found ») sans toucher un seul descendant.
    C'est exactement le scénario d'origine : le `cmd.exe` orphelin survit à
    `claude`, donc au moment du nettoyage son PID parent n'est plus
    traçable. `CREATE_NEW_PROCESS_GROUP` ne comble pas l'écart : sous
    Windows les groupes de process ne servent qu'au routage de
    Ctrl+C/Ctrl+Break, pas à la terminaison d'une arborescence. Seul un objet
    Job — assigné AVANT que le process ne meure, voir _preparer_job_windows,
    appelé juste après le Popen dans lancer_claude — garantit la terminaison
    de toute la descendance, PID vivant ou non au moment de l'appel.

    Ne cible QUE la descendance du PID claude de CETTE tâche, jamais par nom
    d'exécutable — point critique (#247 point 4) : une erreur ici tuerait le
    watcher lui-même ou un watcher frère sur la même machine.
    - POSIX : proc a été lancé avec start_new_session=True, donc son pgid ==
      son propre pid — un groupe forcément neuf et distinct de celui du
      watcher (et de tout autre watcher). os.killpg cible ce seul groupe.
      Inchangé par #249 : correct et déjà couvert par
      tests/test_nettoyage_arbre_247.py.
    - Windows : fermeture du handle de l'objet Job créé/assigné par
      _preparer_job_windows au démarrage de claude (voir lancer_claude).

    Point 4 (#249) : l'intégralité du corps est enveloppée dans un
    garde-fou — _lister_processus_pgid peut lever une OSError (iterdir sur
    /proc), os.killpg une PermissionError, et l'appel ctypes Windows
    n'importe quelle exception. Aucune de ces exceptions ne doit s'échapper
    de cette fonction : elle est appelée depuis un `finally`, et une
    exception à cet endroit remonterait à travers lancer_claude et
    masquerait sa valeur de retour.
    """
    pid = getattr(proc, "pid", None)
    try:
        if os.name == "nt":
            if job_windows is None:
                log.warning(
                    f"Nettoyage de l'arbre claude (PID {pid}) impossible : "
                    f"aucun objet Job disponible (échec de préparation "
                    f"journalisé au démarrage — voir _preparer_job_windows). "
                    f"Un taskkill de repli n'aurait de toute façon pas pu "
                    f"aider : le PID {pid} est déjà mort à ce stade."
                )
            else:
                ok = False
                try:
                    ok = bool(ctypes.windll.kernel32.CloseHandle(job_windows))
                except Exception as e:
                    log.warning(
                        f"Exception lors de la fermeture de l'objet Job "
                        f"Windows pour le nettoyage de l'arbre claude "
                        f"(PID {pid}) : {e}"
                    )
                if ok:
                    log.warning(
                        f"Arbre de process claude (PID {pid}) nettoyé via "
                        f"fermeture de l'objet Job Windows : tout process "
                        f"encore assigné (y compris ceux ayant survécu à "
                        f"claude) a été terminé."
                    )
                else:
                    log.warning(
                        f"Échec de fermeture de l'objet Job Windows pour le "
                        f"nettoyage de l'arbre claude (PID {pid}) : "
                        f"CloseHandle a échoué — la descendance a pu "
                        f"survivre."
                    )
        else:
            orphelins = _lister_processus_pgid(pid, exclure_pid=pid)
            encore_vivant = proc.poll() is None
            for pid_orphelin, cmdline in orphelins:
                log.warning(
                    f"Descendant orphelin de claude (PID {pid}) tué : PID {pid_orphelin} — {cmdline}"
                )
            if orphelins or encore_vivant:
                try:
                    os.killpg(pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass  # déjà mort entre l'énumération et le kill : rien à faire
                except PermissionError as e:
                    log.warning(f"os.killpg refusé pour l'arbre claude (PID {pid}) : {e}")

        try:
            proc.wait(timeout=5)
        except Exception:
            pass  # best-effort : ne jamais faire échouer lancer_claude sur ce nettoyage
    except Exception as e:
        log.warning(
            f"Nettoyage de l'arbre de process claude (PID {pid}) a levé une "
            f"exception inattendue et a été abandonné : {e}"
        )


# Diagnostic CCL amélioré (issue #309) — incident #279 : plusieurs issues
# avaient échoué en ~1,2s avec "Erreur inconnue" (token CCL expiré), sans
# aucune indication exploitable dans le log faute de capture du stderr et de
# vérification préalable de l'authentification.

# Limite de caractères de stderr journalisés en cas d'échec du process claude
# (issue #309) — assez pour un diagnostic d'authentification/réseau, sans
# risquer un dump de plusieurs Mo dans le log.
LIMITE_STDERR_LOG = 2000

# Signatures (recherche insensible à la casse dans stdout+stderr) évoquant un
# token d'authentification CCL manquant ou expiré (issue #309). Liste
# best-effort et non exhaustive : le message exact dépend de la version du
# CLI claude, d'où plusieurs variantes plutôt qu'une correspondance unique —
# ces formulations VIEILLISSENT avec les versions de l'outil (constaté sur
# #762 : aucune ne correspondait plus à la version alors installée, le
# pré-vol n'a donc rien détecté). "no messages returned" ajoutée ici (#763) :
# message RÉELLEMENT constaté (`claude --print` + stdin vide, sans aucune
# authentification sur la machine) avec le CLI en production au moment de
# l'issue — "Error: No messages returned from query", qui ne mentionne
# l'authentification à aucun mot-clé évident, d'où son absence des variantes
# précédentes. Cette liste reste un simple best-effort qui se périme avec le
# CLI : c'est l'arrêt sur durée anormale (SEUIL_DUREE_TENTATIVE_ANORMALE_S,
# #763) qui sert de filet, lui, indépendant de tout vocabulaire.
SIGNATURES_TOKEN_EXPIRE = (
    "not logged in",
    "please run",
    "/login",
    "invalid api key",
    "authentication_error",
    "unauthorized",
    "please authenticate",
    "oauth token",
    "no messages returned",
)

# Signatures d'erreur BLOQUANTE reconnues dans le flux d'erreur RÉEL du
# process (stderr du subprocess, jamais le rapport rédigé par l'agent — voir
# _detecter_erreur_bloquante et le commentaire de _executer_une_tentative sur
# `stderr_brut`, issue #761 : la version #760 cherchait ces signatures dans
# la sortie capturée en général, qui pouvait contenir le rapport de l'agent
# après reclassification #581/#757 — un rapport parlant d'authentification,
# de quotas ou de codes HTTP déclenchait alors une détection à tort).
# Distinct de SIGNATURES_TOKEN_EXPIRE ci-dessus (pré-vol best-effort AVANT la
# première tentative, simple avertissement journalisé, jamais un arrêt).
# Une clé révoquée ou un quota/crédit épuisé ne se résorbent pas en
# retentant : voir _gerer_erreur_bloquante, qui arrête le traitement dès
# qu'une de ces signatures apparaît, au lieu de consommer les tentatives
# restantes — d'où une liste volontairement RESTREINTE à des formulations
# qu'un message d'erreur réel du CLI contient et qu'un texte ordinaire ne
# contient normalement pas (issue #761 : mieux vaut rater une erreur
# bloquante, traitée alors comme un échec ordinaire avec ses tentatives, que
# d'arrêter à tort une issue valide). Exclus par rapport à SIGNATURES_TOKEN_EXPIRE :
# "not logged in" et "please run" (formulations génériques, plausibles dans un
# message sans rapport avec l'authentification) et "unauthorized" seul (trop
# ordinaire isolément, voir la variante qualifiée ci-dessous).
SIGNATURES_ERREUR_BLOQUANTE_CLAUDE = (
    "invalid api key",
    "authentication_error",
    "please authenticate",
    "oauth token",
    "credit balance is too low",
)

# Signatures d'erreur bloquante pour Mistral Vibe (issue #760, resserré #761) :
# liste BEST-EFFORT, jamais vérifiée en conditions réelles (consigne
# explicite des issues #760/#761 : ne pas lancer de session vibe réelle, qui
# consommerait un quota facturé) — à affiner lors de la première bascule
# réelle d'un projet sur cet agent. "unauthorized" seul et "quota" seul
# retirés (issue #761 : trop ordinaires pour être propres à une vraie
# erreur — un "quota" isolé matcherait un message anodin sur un quota disque)
# au profit de formulations qualifiées, plus proches d'un message d'erreur
# réel d'API REST. "rate limit" volontairement exclu : trop souvent
# transitoire (throttling par minute) pour justifier un arrêt définitif, à la
# différence d'un quota/crédit de compte épuisé.
SIGNATURES_ERREUR_BLOQUANTE_VIBE = (
    "invalid api key",
    "401 unauthorized",
    "quota exceeded",
    "insufficient quota",
)

# Clause « sous-agents » du gabarit de prompt standard (issue #581/#757) :
# propre à Claude Code (outil Task/Agent, sous-agents lancés en arrière-plan
# susceptibles de répondre après le rapport final — voir le garde-fou de
# format dans traiter_une_tentative). Extraite ici pour être pilotée par
# AGENTS_CONNUS plutôt qu'en dur dans le gabarit (voir lancer_claude).
_CLAUSE_SOUS_AGENTS_CLAUDE = """4. Si tu délègues une partie du travail à des sous-agents (outil Task/Agent),
   ATTENDS la fin de TOUS les sous-agents lancés et intègre leurs résultats
   AVANT de produire ta réponse finale ci-dessous — ne la considère jamais
   émise tant qu'un sous-agent reste en cours. Cette invocation est unique et
   non interactive : seule ta toute DERNIÈRE prise de parole est capturée et
   postée telle quelle sur l'issue. Si un sous-agent te notifie qu'il a
   terminé APRÈS que tu aies déjà produit cette réponse finale, n'émets
   AUCUNE nouvelle prise de parole (elle écraserait le rapport déjà produit
   et serait postée à sa place) — ignore silencieusement cette notification
   tardive, ton rapport final reste celui déjà émis.
"""

# Même esprit que _CLAUSE_SOUS_AGENTS_CLAUDE ci-dessus, mais pour Mistral
# Vibe (issue #760) : cet agent dispose bien d'un mécanisme de délégation à
# des sous-agents, mais pas sous le nom « Task/Agent tool » propre à Claude
# Code — nom exact non confirmé ici (consigne de l'issue #760 : pas de
# session vibe réelle pendant cette tâche), d'où une formulation
# volontairement générique plutôt qu'un nom d'outil inventé.
_CLAUSE_SOUS_AGENTS_VIBE = """4. Si tu délègues une partie du travail à un sous-agent (mécanisme de
   délégation propre à Vibe, distinct du Task/Agent tool de Claude Code),
   ATTENDS la fin de TOUS les sous-agents lancés et intègre leurs résultats
   AVANT de produire ta réponse finale ci-dessous — ne la considère jamais
   émise tant qu'un sous-agent reste en cours. Cette invocation est unique et
   non interactive : seule ta toute DERNIÈRE prise de parole est capturée et
   postée telle quelle sur l'issue. Si un sous-agent te notifie qu'il a
   terminé APRÈS que tu aies déjà produit cette réponse finale, n'émets
   AUCUNE nouvelle prise de parole (elle écraserait le rapport déjà produit
   et serait postée à sa place) — ignore silencieusement cette notification
   tardive, ton rapport final reste celui déjà émis.
"""

# Clause « bash refusé » propre à Vibe (issue #873) : un essai réel (Vibe
# 3.1.1, Windows, --agent bridge_ecriture donc approbation automatique non
# utilisée) a montré deux commandes bash refusées faute de quelqu'un pour les
# approuver en session non interactive — une substitution de commande
# ($(date ...)) combinée à une redirection (>), et un `date /T` final pris à
# tort pour un chemin de disque ("outside workdir: T:\\"). bridge_ecriture.toml
# déclare bash en permission "always" (débloque l'OUTIL), mais cela ne couvre
# pas ces SYNTAXES jugées risquées par Vibe lui-même (confirmé par la
# documentation Mistral citée dans l'issue #873) — la seule protection fiable
# est donc de ne jamais produire ces syntaxes, d'où cette clause de prompt
# plutôt qu'un réglage de profil (voir provisioning/vibe/README.md pour
# l'examen de pistes côté profil, non appliquées). Après le premier refus, le
# modèle avait retenté la même commande telle quelle : la clause le proscrit
# explicitement.
_CLAUSE_BASH_VIBE = """5. Crée ou modifie des fichiers avec tes outils de fichiers (`write_file`,
   `edit`) plutôt que par une commande bash (`echo`, heredoc, `cat >
   fichier`...) — ton profil non interactif refuse toute commande bash jugée
   risquée, sans personne pour l'approuver. Dans les commandes bash que tu
   lances malgré tout (git, listing...) : N'UTILISE JAMAIS de substitution de
   commande (`$(...)`, accents graves) ni de redirection (`>`, `>>`, `<`,
   `|`) — ce sont des motifs de refus systématique. Ne fais JAMAIS précéder
   une commande d'un `cd` vers ton dossier de travail : tu y es déjà
   (`--workdir`). Préfère des commandes simples et littérales (`git add
   <fichier>`, `git commit -m "message littéral, sans substitution"`...). Si
   une commande est refusée, NE LA RETENTE PAS sous la même forme : change
   d'approche (un outil de fichier, une commande plus simple) ou signale ce
   refus dans ton rapport final plutôt que d'insister.
"""


class ModeAgentIndisponible(Exception):
    """Levée par un callable `construire_cmd` (issue #761) quand le MODE
    demandé n'a pas d'équivalent sûr pour cet agent — voir
    `_construire_cmd_vibe`/MODE_LECTURE_ACTIVE pour le cas d'usage actuel.
    Capturée dans `lancer_claude`, juste après l'appel à `construire_cmd`,
    et convertie en échec ordinaire de la tentative (comme
    FileNotFoundError ci-dessous) plutôt que de laisser l'exception remonter
    et interrompre le traitement de l'issue."""


class PromptTropLong(Exception):
    """Levée par un callable `construire_cmd` (issue #873) quand le prompt
    construit dépasse la limite de ligne de commande Windows, marge de
    sécurité incluse — voir `LIMITE_CAR_PROMPT_VIBE_WINDOWS` dans
    `_construire_cmd_vibe`. Même esprit que `ModeAgentIndisponible` ci-dessus
    (capturée dans `lancer_claude`, convertie en échec ordinaire de la
    tentative) : mieux vaut un message clair dans le rapport de clôture
    qu'un échec obscur côté `vibe` (troncature silencieuse ou erreur
    d'encodage de la ligne de commande, jamais observé directement — cette
    issue n'a lancé aucune session vibe réelle — mais le même plafond de
    32767 caractères est déjà documenté pour `gh issue comment --body`, voir
    `commenter_issue`, issue #237)."""


def _construire_cmd_claude(mode: str, modele: str, prompt: str, cwd: Path) -> list[str]:
    """Construit l'argv de `claude --print ...` — comportement historique,
    inchangé par l'introduction de AGENTS_CONNUS (issue #759).

    Issue #542, révisé #546 : en MODE_LECTURE, allowlist fine
    (`--allowedTools`) plutôt que `--dangerously-skip-permissions` — débloque
    git fetch/pull --ff-only sans désarmer le reste des protections de Claude
    Code en lecture seule. Un seul argument joint par virgules (et non un
    token par entrée, voir OUTILS_LECTURE_AUTORISES) : évite une
    reségmentation variadique sujette à un ré-échappement Windows (remarque
    #546, non totalement élucidée).

    `cwd` (issue #761) : ajouté à la signature commune de `construire_cmd`
    (partagée avec `_construire_cmd_vibe`, qui en a besoin pour `--workdir`),
    mais délibérément IGNORÉ ici — Claude Code n'a pas d'option de ligne de
    commande équivalente, et n'en a jamais eu besoin : son répertoire de
    travail réel est déjà fixé par `cwd=cwd_effectif` du Popen (voir plus
    bas dans `lancer_claude`), qui suffit à lui seul à le confiner. Ajouter
    un flag ici n'apporterait rien d'observable et changerait la commande
    produite pour l'agent en production — exclu par l'issue #761
    (« produire exactement la même commande qu'avant »)."""
    cmd = ["claude", "--print"]
    if modele:
        cmd += ["--model", modele]
    if mode != MODE_LECTURE:
        cmd.append("--dangerously-skip-permissions")
    cmd.append(prompt)
    if mode == MODE_LECTURE:
        cmd += ["--allowedTools", ",".join(OUTILS_LECTURE_AUTORISES)]
    return cmd


# Garde-fou de longueur de prompt pour vibe sous Windows (issue #873) — voir
# le docstring de `_construire_cmd_vibe` pour le détail du raisonnement.
# 32767 caractères de marge CreateProcess, moins ~2700 caractères de marge de
# sécurité pour le reste de l'argv transmis par `_construire_cmd_vibe`
# (`--agent bridge_ecriture --workdir <chemin> --prompt --max-turns ... etc.`,
# jamais aussi long que le prompt lui-même) et l'échappement de guillemets
# appliqué par `list2cmdline()` de Python.
LIMITE_CAR_PROMPT_VIBE_WINDOWS = 30000


def _chemin_profil_vibe_lecture() -> Path:
    """Chemin attendu du profil de lecture seule personnalisé pour Vibe
    (`bridge_lecture.toml`, issue #885 — voir
    `provisioning/vibe/agents/bridge_lecture.toml` et son déploiement,
    `provisioning/vibe/README.md` §1 bis).

    Fonction plutôt que constante précalculée : relue à CHAQUE appel de
    `_construire_cmd_vibe` (jamais mise en cache), pour refléter un
    déploiement fait APRÈS le démarrage du watcher sans nécessiter de
    redémarrage, et pour que les tests puissent rediriger `HOME` avant
    l'appel (même pattern que `_lire_cle_api_vibe` ci-dessus, qui lit
    `Path.home() / ".vibe" / ".env"` de la même façon)."""
    return Path.home() / ".vibe" / "agents" / "bridge_lecture.toml"


def _construire_cmd_vibe(mode: str, modele: str, prompt: str, cwd: Path) -> list[str]:
    """Construit l'argv de `vibe` en mode non interactif (issue #760, corrigé #761).

    Traduction des trois MODE_* (mêmes garde-fous de prompt que pour Claude
    Code — bloc `garde_fou` de `lancer_claude`, agnostique de l'agent) :
    - MODE_LECTURE : profil `bridge_lecture` SI son fichier existe déjà à
      l'emplacement attendu (`_chemin_profil_vibe_lecture()`), sinon profil
      intégré `plan` (issue #885, voir ce commentaire plus bas pour pourquoi
      ce repli). `plan` refusait par construction toute écriture de fichier
      et toute exécution de commande, expliquait le refus et se terminait
      proprement (constaté par essai manuel sur Vibe 2.26.1) — équivalent de
      l'absence de `--dangerously-skip-permissions` côté Claude Code.
    - MODE_ECRITURE : profil `bridge_ecriture`, fichier TOML versionné dans
      ce dépôt (voir provisioning/vibe/) et déployé vers
      `~/.vibe/agents/bridge_ecriture.toml`, seule façon constatée de
      débloquer l'écriture outil par outil en l'absence d'un flag global
      équivalent à `--dangerously-skip-permissions`.
    - MODE_LECTURE_ACTIVE : INDISPONIBLE pour cet agent, voir plus bas.

    `--workdir {cwd}` (issue #761, point 1) : périmètre explicitement transmis
    sur la ligne de commande — essais manuels : sans cette option, vibe se
    rabattait sur le répertoire courant du process (confinement obtenu par
    simple effet de bord, jamais demandé explicitement). `cwd` est le
    répertoire de travail déjà calculé par l'appelant (`cwd_effectif` dans
    `lancer_claude` — projet ou worktree selon le cas, issue #337), identique
    à celui passé à `cwd=` du Popen : les deux désignent donc le même
    répertoire, l'un pour le process, l'autre pour que l'outil lui-même le
    sache et refuse d'écrire ailleurs.

    MODE_LECTURE_ACTIVE indisponible (issue #761, point 2) : ce mode a
    besoin d'écrire dans le dossier scratch, situé HORS de `cwd` — mais vibe
    refuse d'écrire hors de son périmètre déclaré (`--workdir` ci-dessus),
    constaté par essai manuel. La seule option qui étend ce périmètre,
    `--add-dir`, ne distingue PAS lecture et écriture : lue dans le code
    source de l'outil (`vibe.core.workspace.Workspace` — `authorized_roots`
    est décrit littéralement comme « the whole of the write boundary »,
    `cwd` et chaque `--add-dir` y sont ajoutés à égalité, aucun n'est
    lecture seule), elle ouvrirait le projet à l'écriture tout autant que le
    scratch. Contrairement à Claude Code (`--dangerously-skip-permissions`,
    confinement par convention de prompt + garde-fou technique de rattrapage
    après coup, `_verifier_violation_scratch`), le confinement serait ici
    une façade : aucun garde-fou ne rattraperait une écriture hors scratch
    qui ne touche pas le dépôt git (le garde-fou existant ne détecte que les
    écritures visibles par `git status` dans `cwd`). Plutôt que de
    contourner avec `--add-dir` et laisser croire à un confinement réel,
    MODE_LECTURE_ACTIVE lève `ModeAgentIndisponible` pour cet agent — à
    revoir si une future version de vibe expose une distinction
    lecture/écriture par répertoire.

    Sortie en texte brut : `--output` n'est volontairement PAS positionné
    (défaut `text` du CLI, constaté dans son aide), pour conserver le même
    format que `claude --print` — seul format que le reste de watcher.py sait
    analyser (ligne de verdict de clôture, voir _verdict_final). Le format
    `json` existe côté vibe mais n'est pas utilisé ici : son schéma n'a pas
    été exploré pour cette issue (aucune session réelle lancée, consigne
    explicite de l'issue #760) et le texte brut suffit à préserver le
    comportement agent-agnostique existant.

    `modele` ignoré : vibe n'expose pas, sur cette ligne de commande, de
    sélection de modèle équivalente à `--model` côté Claude Code.

    Plafonds de session (`--max-turns`/`--max-price`/`--max-tokens`, issue
    #781) : valeurs centralisées dans `AGENTS_CONNUS["vibe"]
    ["plafonds_session"]` — voir ce dictionnaire pour la justification des
    valeurs et le choix de ne PAS dupliquer le délai (`--time-limit`), déjà
    géré par le watcher lui-même (`timeout=` de `proc.communicate`).

    Garde-fou de longueur (issue #873) : `--prompt` transmet le prompt sur la
    LIGNE DE COMMANDE (pas sur stdin) — Windows plafonne CreateProcess à
    32767 caractères au total (même plafond déjà rencontré pour
    `gh issue comment --body`, voir `commenter_issue`, issue #237), et
    `list2cmdline()` de Python reconstruit tout l'argv, prompt compris, en
    une seule ligne avant de la transmettre. Un prompt réel observé fait
    environ 12 000 caractères, mais rien ne borne aujourd'hui sa taille
    (CONTEXTE + CONSIGNES + corps d'issue injectés par l'appelant) : plutôt
    que de laisser `vibe` échouer obscurément (troncature silencieuse ou
    erreur d'encodage de ligne de commande, jamais observé directement —
    aucune session vibe réelle n'a été lancée pour cette issue), lève
    `PromptTropLong` au-delà de `LIMITE_CAR_PROMPT_VIBE_WINDOWS` ; capturée
    par `lancer_claude`, qui la convertit en échec propre de la tentative,
    avec un message exploitable dans le rapport de clôture. Posé uniquement
    sous Windows (`os.name == "nt"`) : Linux (ARG_MAX de plusieurs centaines
    de Ko) n'a pas cette contrainte, ce garde-fou ne doit jamais se déclencher
    sur CCL. Aucun autre moyen de transmission sûr établi par lecture du code
    / de la documentation installée pour cette issue (stdin notamment : non
    exploré, `--prompt` reste la seule option documentée par `vibe --help`
    pour le mode programmatique `-p` déjà utilisé ici) — à revoir si une
    future version de vibe en expose un."""
    if os.name == "nt" and len(prompt) > LIMITE_CAR_PROMPT_VIBE_WINDOWS:
        raise PromptTropLong(
            f"Mistral Vibe : prompt trop long pour la ligne de commande "
            f"Windows ({len(prompt)} caractères, limite "
            f"{LIMITE_CAR_PROMPT_VIBE_WINDOWS} caractères avec marge — "
            f"CreateProcess plafonne à 32767 caractères au total, voir "
            f"issue #237 pour le même plafond déjà rencontré côté `gh`). "
            f"Raccourcis le CONTEXTE/les CONSIGNES injectés dans le prompt, "
            f"ou confie cette issue à un autre agent (ex. claude) tant "
            f"qu'aucun moyen de transmission alternatif n'est confirmé côté "
            f"vibe."
        )
    if mode == MODE_LECTURE_ACTIVE:
        raise ModeAgentIndisponible(
            "Mistral Vibe : MODE_LECTURE_ACTIVE (lecture active/scratch) "
            "indisponible — vibe n'offre aucune option de ligne de commande "
            "distinguant un répertoire accessible en lecture seule d'un "
            "répertoire accessible en écriture (--add-dir ouvre les deux à "
            "l'écriture, voir vibe.core.workspace.Workspace). Confier cette "
            "tâche à un agent qui supporte ce mode (ex. claude), ou traiter "
            "cette issue en MODE_ECRITURE si le projet l'autorise."
        )
    # MODE_LECTURE : `plan` a été RETIRÉ des agents intégrés par Vibe 3.1.0
    # (issue #885, cause établie par lecture du code source installé du
    # paquet `mistral-vibe==3.1.0` — environnement virtuel jetable, aucune
    # installation réelle modifiée) : `vibe.core.agents.models.
    # BuiltinAgentName` ne liste plus que ask/accept-edits/smart-approve/
    # auto-approve/explore/lean. `REMOVED_BUILTIN_AGENTS = {"plan": "ask"}`
    # ne remplace `plan` par `ask` QUE quand il est la valeur du
    # `default_agent` de la config (`AgentManager.
    # _replace_removed_default_agent`) — PAS quand il est passé explicitement
    # par `--agent plan`, ce qui est exactement ce que cette fonction faisait
    # jusqu'ici : `AgentManager._profile_for` lève alors
    # `ValueError("Agent 'plan' not found.")`, message observé en production
    # (issue #885, échec en 7,8s). `ask` (seul agent restant qui refuse
    # l'écriture par défaut) demande une approbation à CHAQUE outil : inutile
    # en session non interactive (`vibe -p`, personne pour répondre).
    #
    # Correctif : profil personnalisé `bridge_lecture`, même mécanisme que
    # `bridge_ecriture` (fichier TOML versionné dans ce dépôt — voir
    # provisioning/vibe/agents/bridge_lecture.toml pour le détail des
    # permissions retenues et provisioning/vibe/README.md §1 bis pour son
    # déploiement vers ~/.vibe/agents/bridge_lecture.toml), choisi SEULEMENT
    # si ce fichier existe déjà à cet emplacement
    # (`_chemin_profil_vibe_lecture`). Sinon, repli inchangé sur `plan` :
    # comportement strictement identique à avant #885 pour une installation
    # Vibe 2.x (où `plan` existe encore, constaté sur le ThinkPad d'Alain,
    # Vibe 2.26.1) ou pour une machine Vibe 3.x où ce profil n'a pas encore
    # été déployé — dans ce dernier cas, l'échec Vibe brut reste possible
    # (`Agent 'plan' not found.`), mais `_detecter_cause_connue_echec_rapide`
    # (AGENTS_CONNUS["vibe"]["causes_connues_echec_rapide"]) reconnaît
    # désormais cette signature et affine le message de clôture plutôt que
    # de laisser l'erreur brute de Vibe seule — pas de sonde supplémentaire
    # (ex. relancer `vibe` pour vérifier que `plan` existe encore) : un appel
    # subprocess de plus par tentative pour un cas qui se résorbe une fois le
    # profil déployé n'en vaut pas le coût, même esprit que le pré-vol
    # d'authentification (verifier_preflight_cle_api_vibe) qui fait le même
    # choix pour une raison similaire.
    if mode == MODE_LECTURE:
        agent_vibe = "bridge_lecture" if _chemin_profil_vibe_lecture().is_file() else "plan"
    else:
        agent_vibe = "bridge_ecriture"
    cmd = ["vibe", "--agent", agent_vibe, "--workdir", str(cwd), "--prompt", prompt]
    plafonds = AGENTS_CONNUS["vibe"]["plafonds_session"]
    cmd += [
        "--max-turns", str(plafonds["max_turns"]),
        "--max-price", str(plafonds["max_price_dollars"]),
        "--max-tokens", str(plafonds["max_tokens"]),
    ]
    return cmd


# Pré-vol sans appel réseau pour vibe (issue #760, revu #780) : Vibe connaît
# deux modes d'authentification — une clé API statique (MISTRAL_API_KEY, par
# variable d'environnement ou ~/.vibe/.env, lu par vibe lui-même au
# démarrage) et une connexion par COMPTE (sign-in navigateur). Le second est
# devenu le mode réellement en usage (le premier facturait sur le mauvais
# forfait, épuisé — issue #780) : mais, vérifié en lisant le code source
# installé de Vibe (`vibe.setup.auth.api_key_persistence.persist_api_key`),
# les deux modes finissent persistés par le MÊME mécanisme, qui privilégie
# TOUJOURS le trousseau système (OS keyring, service "ai.mistral.vibe", via
# le paquet tiers `keyring`) et ne retombe sur ~/.vibe/.env en clair que si
# aucun trousseau n'est disponible — constaté sur cette machine : le fichier
# existe mais est vide, la clé réelle vivant dans le trousseau. Lire ce
# trousseau depuis watcher.py demanderait (a) une dépendance tierce que ce
# fichier n'a jamais eue (bibliothèque standard uniquement, cf. CONTEXTE.md
# du projet) et (b) un risque de blocage inacceptable pour un pré-vol : si le
# trousseau est verrouillé et qu'aucun agent de déverrouillage graphique
# n'est disponible (cas plausible pour le service systemd --user de ce
# watcher, démarré via enable-linger avant toute connexion graphique), la
# lecture peut rester en attente d'une interaction qui ne viendra jamais —
# précisément ce qu'un pré-vol n'a JAMAIS le droit de faire (voir
# verifier_preflight_token). Aucun autre indice local fiable trouvé :
# ~/.vibe/whoami_cache.json n'est qu'un cache d'appels réseau passés (TTL 6h,
# vibe.setup.auth.whoami), pas la preuve d'une authentification utilisable
# maintenant.
#
# Conséquence (consigne explicite de l'issue #780 : mieux vaut ne plus rien
# vérifier qu'un avertissement systématique et faux) : l'ABSENCE de clé API
# trouvable ci-dessous n'est PLUS signalée — elle ne prouve plus rien,
# l'authentification pouvant parfaitement passer par le trousseau système
# sans laisser ici la moindre trace consultable. Seule la PRÉSENCE d'une
# valeur de forme suspecte reste signalée (anomalie positive, indépendante
# du mode d'authentification réellement actif).
LONGUEUR_MIN_CLE_API_VIBE = 20  # longueur plancher générique — aucun préfixe
# de clé Mistral confirmé sans appel réseau (contrairement à "sk-ant-" pour
# Anthropic), donc vérif de forme volontairement large plutôt qu'un motif
# précis potentiellement faux.


def _lire_cle_api_vibe() -> str | None:
    """Retourne la clé API Mistral trouvée (variable d'environnement
    MISTRAL_API_KEY en priorité, sinon ~/.vibe/.env), ou None si introuvable.
    Best-effort : n'ouvre jamais rien en dehors de ~/.vibe/.env, et avale
    toute erreur de lecture."""
    cle = os.environ.get("MISTRAL_API_KEY")
    if cle:
        return cle.strip()
    chemin_env = Path.home() / ".vibe" / ".env"
    try:
        for ligne in chemin_env.read_text(encoding="utf-8", errors="replace").splitlines():
            ligne = ligne.strip()
            if ligne.startswith("MISTRAL_API_KEY="):
                return ligne.split("=", 1)[1].strip().strip('"').strip("'")
    except OSError:
        pass
    return None


def verifier_preflight_cle_api_vibe() -> None:
    """Vérification locale, sans appel réseau (issue #760, revu #780) : SI
    une clé API Mistral est trouvée (MISTRAL_API_KEY ou ~/.vibe/.env),
    est-elle d'une forme plausible ? Ne signale plus rien quand elle est
    absente — ce n'est plus la preuve d'une authentification manquante
    depuis la bascule sur la connexion par compte, qui ne laisse ici aucune
    trace consultable (voir le commentaire au-dessus de
    LONGUEUR_MIN_CLE_API_VIBE pour le détail). Appelée depuis
    verifier_preflight_token via AGENTS_CONNUS['vibe']['verifier_preflight']."""
    cle = _lire_cle_api_vibe()
    if not cle:
        return
    if " " in cle or len(cle) < LONGUEUR_MIN_CLE_API_VIBE:
        log.warning(
            "  ⚠️  Pre-flight : clé API Mistral présente mais de forme "
            "suspecte (longueur ou espaces) — vérifier MISTRAL_API_KEY / "
            "~/.vibe/.env."
        )


# ─── Agent d'exécution par projet (issue #759) ─────────────────────────────────
# Recensement #756 : une dizaine d'endroits de ce fichier supposaient Claude
# Code (construction de la commande et de ses options par MODE, pré-vol
# d'authentification, reconnaissance des process par leur nom, message
# d'erreur si le binaire est introuvable, mention d'un outil propre à Claude
# Code dans le gabarit de prompt). Ce dictionnaire centralise, PAR AGENT (clé
# AGENT du .conf, lue par charger_config), tout ce qui varie en un point
# unique : ajouter un agent se limite à y ajouter une entrée, sans retraverser
# le fichier. Introduit sans ajouter de second agent (#759, qui préparait
# seulement le terrain). Issue #760 : deuxième entrée "vibe" (Mistral Vibe),
# AUCUN projet ne bascule dessus par cette issue — l'agent devient seulement
# disponible, le basculement reste manuel, projet par projet (clé AGENT du
# .conf). "claude" reste AGENT_PAR_DEFAUT : une clé AGENT absente ou valant
# "claude" produit donc exactement le même comportement qu'avant #759/#760.
AGENT_PAR_DEFAUT = "claude"

AGENTS_CONNUS = {
    "claude": {
        "binaire": "claude",
        "construire_cmd": _construire_cmd_claude,
        # Sonde de pré-vol (issue #309) : `claude --print` + stdin vide (voir
        # verifier_preflight_token pour pourquoi pas un argument positionnel
        # vide). None désactiverait la sonde pour un agent qui n'en a pas besoin.
        "cmd_preflight": ["claude", "--print"],
        "signatures_auth_expiree": SIGNATURES_TOKEN_EXPIRE,
        "msg_preflight_token_expire": (
            "  ⚠️  Pre-flight : token CCL expiré ou absent — relancer `claude` "
            "interactivement et taper `/login`."
        ),
        "msg_binaire_introuvable": "Claude Code introuvable (claude non trouvé dans PATH)",
        "clause_sous_agents": _CLAUSE_SOUS_AGENTS_CLAUDE,
        # Erreurs bloquantes en cours d'exécution (issue #760) : voir
        # _detecter_erreur_bloquante / _gerer_erreur_bloquante.
        "signatures_erreur_bloquante": SIGNATURES_ERREUR_BLOQUANTE_CLAUDE,
    },
    "vibe": {
        "binaire": "vibe",
        "construire_cmd": _construire_cmd_vibe,
        # Pas de sonde réseau équivalente à celle de claude (issue #760,
        # voir verifier_preflight_cle_api_vibe) : "cmd_preflight" reste donc
        # absent/None ici, et c'est "verifier_preflight" ci-dessous qui porte
        # la vérification locale, sans appel réseau, propre à cet agent.
        "cmd_preflight": None,
        "verifier_preflight": verifier_preflight_cle_api_vibe,
        "msg_binaire_introuvable": "Mistral Vibe introuvable (vibe non trouvé dans PATH)",
        "clause_sous_agents": _CLAUSE_SOUS_AGENTS_VIBE,
        # Issue #873 : consigne de prompt contre les commandes bash refusées
        # en session non interactive (substitution de commande, redirection,
        # `cd` superflu) — voir _CLAUSE_BASH_VIBE et
        # provisioning/vibe/README.md pour le contexte complet. Absente pour
        # "claude" (clé non définie, .get() renvoie "" dans lancer_claude) :
        # ce défaut n'a aucun équivalent connu côté Claude Code.
        "clause_bash": _CLAUSE_BASH_VIBE,
        "signatures_erreur_bloquante": SIGNATURES_ERREUR_BLOQUANTE_VIBE,
        # Issue #779 (incident chesscoach #126) : Vibe choisit son interface
        # par défaut (CLI Python historique vs nouvelle TUI Rust, encore en
        # préversion) selon une bascule distante (cache GrowthBook
        # `vibe_cli_rust_tui_rollout`), rechargée à chaque lancement — donc
        # susceptible de changer SILENCIEUSEMENT d'un jour à l'autre, sans la
        # moindre mise à jour de paquet. Seule la TUI Python expose les
        # options construites par `_construire_cmd_vibe` (--agent, --workdir,
        # --prompt) ; forcer `VIBE_CLI=python` fige ce choix côté watcher,
        # indépendamment de cette bascule distante. Voir
        # provisioning/vibe/README.md §6 pour la décision complète (et son
        # complément : figer la VERSION du paquet installé).
        "env": {"VIBE_CLI": "python"},
        # Signatures diagnostiques best-effort (issue #779) : affinent
        # seulement le MESSAGE de `_gerer_tentative_anormalement_rapide`
        # (jamais utilisées pour décider d'un arrêt, à la différence de
        # "signatures_erreur_bloquante" ci-dessus) quand la cause réelle
        # n'est pas un problème d'authentification, contrairement à ce que
        # suggère aujourd'hui le texte générique de ce garde-fou. Vieillira
        # avec les versions de l'outil (même mise en garde que pour
        # SIGNATURES_ERREUR_BLOQUANTE_VIBE) : conservée uniquement comme
        # confort de diagnostic, le texte générique restant le repli.
        "causes_connues_echec_rapide": (
            (
                "vibe_cli=python",
                "nouvelle interface Vibe (TUI Rust en préversion) utilisée "
                "malgré la variable d'environnement VIBE_CLI=python posée "
                "par ce watcher (issue #779) — texte rapporté tel quel par "
                "l'outil lui-même.",
                "vérifier que rien n'écrase VIBE_CLI entre ce watcher et le "
                "process vibe (voir AGENTS_CONNUS['vibe']['env']), et que "
                "la version de vibe installée honore encore cette variable.",
            ),
            (
                "agent 'plan' not found",
                "agent intégré `plan` supprimé par cette version de Vibe "
                "(≥ 3.1.0, issue #885) ET profil de lecture `bridge_lecture` "
                "absent de ~/.vibe/agents/ sur cette machine — "
                "`_construire_cmd_vibe` s'est donc rabattu sur `plan`, qui "
                "n'existe plus, texte rapporté tel quel par l'outil lui-même.",
                "déployer provisioning/vibe/agents/bridge_lecture.toml vers "
                "~/.vibe/agents/bridge_lecture.toml (voir "
                "provisioning/vibe/README.md §1 bis), puis relancer cette "
                "issue.",
            ),
        ),
        # Plafonds de session explicites (issue #781, incident chesscoach
        # #127) : `vibe -p` (mode programmatique, seul utilisé par ce
        # watcher) accepte --max-turns/--max-price/--max-tokens — non
        # positionnés, vibe retombe sur ses propres valeurs par défaut,
        # jamais documentées ici, qui peuvent interrompre une session
        # longue SANS qu'aucune erreur ne le signale au watcher (constaté
        # sur `vibe --help` : confirmé par l'outil lui-même, "Session will
        # be interrupted if ... exceeds this limit"). Valeurs ci-dessous
        # délibérément TRÈS larges — but : savoir ce qui contraint l'agent,
        # pas le contraindre pour une tâche normale. Le projet chesscoach
        # comporte des fichiers de plusieurs centaines de ko ; les relire en
        # contexte à chaque tour peut représenter plusieurs dizaines de
        # milliers de jetons, d'où la marge large sur max_turns/max_tokens.
        # Un dépassement se manifeste de façon reconnaissable : code de
        # retour 3 ("stopped by a limit", documenté par `vibe --help`),
        # désormais visible dans le journal grâce au code de retour tracé à
        # chaque tentative (voir lancer_claude).
        #
        # --time-limit délibérément ABSENT de ces plafonds : le délai de la
        # tentative est déjà géré par le watcher lui-même (`timeout=` de
        # `proc.communicate`, voir lancer_claude) — le dupliquer ici
        # introduirait une seconde valeur à maintenir en cohérence avec la
        # première sans aucun bénéfice, le watcher tuant déjà le process au
        # même instant (issue #781 : "ne pas le dupliquer").
        "plafonds_session": {
            "max_turns": 500,
            "max_price_dollars": 25,
            "max_tokens": 10_000_000,
        },
    },
}


def _extrait_stderr(stderr: str | None, limite: int = LIMITE_STDERR_LOG) -> str:
    """Tronque le stderr capturé du process claude à `limite` caractères, pour
    journalisation en cas d'échec (issue #309)."""
    if not stderr:
        return ""
    stderr = stderr.strip()
    if len(stderr) > limite:
        return stderr[:limite] + f"... [tronqué, {len(stderr)} caractères au total]"
    return stderr


def verifier_preflight_token(cwd: Path = None) -> None:
    """
    Sonde rapide d'authentification CCL (issue #309), à lancer UNE FOIS avant
    les tentatives sur une issue — pas à chaque tentative. But : éviter de
    découvrir un token expiré seulement après plusieurs tentatives ratées avec
    leur timeout complet (incident #279).

    N'appelle PAS `claude --print ""` (argument positionnel vide) : ce dernier
    est rejeté immédiatement par la validation d'arguments du CLI ("Input must
    be provided...") AVANT toute vérification d'authentification, quel que
    soit l'état du token — inutile comme sonde. Une entrée vide est passée via
    stdin à la place, qui atteint bien le contrôle d'authentification.

    Ne bloque JAMAIS le traitement de l'issue : toute exception (timeout,
    claude introuvable, etc.) est avalée silencieusement — le pre-flight
    n'enrichit le log que s'il détecte positivement un problème, il ne fait
    jamais échouer ni retarder le traitement normal.

    Commande de sonde, signatures et message : pilotés par AGENTS_CONNUS
    selon CFG.agent (issue #759) — `cmd_preflight` absent/None désactive la
    sonde pour un agent qui n'en a pas besoin.

    Issue #760 : certains agents n'ont pas de sonde réseau utile (clé API
    statique plutôt que session expirable — voir verifier_preflight_cle_api_vibe)
    et fournissent à la place un callable `verifier_preflight` (sans argument),
    appelé ICI en premier et qui court-circuite la sonde réseau ci-dessous.
    Claude Code ne définit pas cette clé : cette branche n'a donc strictement
    aucun effet sur son comportement, inchangé par cette issue.
    """
    agent = AGENTS_CONNUS[CFG.agent]
    preflight_local = agent.get("verifier_preflight")
    if preflight_local is not None:
        try:
            preflight_local()
        except Exception:
            pass
        return
    cmd_preflight = agent.get("cmd_preflight")
    if not cmd_preflight:
        return
    try:
        cwd_effectif = CFG.rep_travail if cwd is None else cwd
        resultat = subprocess.run(
            cmd_preflight,
            input="",
            cwd=cwd_effectif,
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=5,
        )
        sortie = f"{resultat.stdout or ''}\n{resultat.stderr or ''}".lower()
        if any(signature in sortie for signature in agent["signatures_auth_expiree"]):
            log.warning(agent["msg_preflight_token_expire"])
    except Exception:
        pass


# Durée d'un tour de la boucle d'attente de `claude` (issue #948, préparation
# de l'étude #939) — remplace l'ancien `proc.communicate(timeout=timeout)`
# bloquant par une boucle de sondage courte, afin qu'une future issue
# (#939) puisse y brancher une vérification d'interruption propre à l'issue
# SANS retoucher la structure de la boucle. Voir _attendre_fin_claude.
INTERVALLE_SONDAGE_CLAUDE_S = 3


def _verifier_demande_interruption(numero: int) -> bool:
    """Point d'extension (issue #948, branché par l'issue #949) : appelé à
    chaque tour de `_attendre_fin_claude`, pendant l'attente de `claude` pour
    l'issue `numero`. Détecte une demande d'interruption PROPRE à CETTE
    issue de CE projet (CFG.nom) — une demande visant une autre issue ou un
    autre projet a un chemin de fichier différent (voir
    `_chemin_demande_interruption`) et n'est donc jamais vue ici : aucun
    filtrage supplémentaire n'est nécessaire, la portée est déjà la bonne
    par construction du nom de fichier."""
    return _chemin_demande_interruption(CFG.nom, numero).exists()


class InterruptionIssueDemandee(Exception):
    """Levée par `_attendre_fin_claude` quand une demande d'interruption
    (issue #949) vise précisément l'issue en cours de traitement par CE
    watcher. Rattrapée dans `lancer_claude`, au même niveau que
    `subprocess.TimeoutExpired` : le `finally` de `lancer_claude` nettoie
    l'arbre de process (`_nettoyer_arbre_claude`, inchangé, appelé une seule
    fois comme pour tout autre mode de sortie) — cette exception ne fait que
    distinguer ce cas d'un timeout ordinaire pour l'appelant (pas de
    retentative, pas de diagnostic, pas de comptage d'échec)."""


# Sortie distinctive de `lancer_claude` quand `_attendre_fin_claude` a levé
# `InterruptionIssueDemandee` ci-dessus — comparée par égalité stricte dans
# la boucle de tentatives (`_traiter_issue_synchrone`), jamais par préfixe ni
# recherche de sous-chaîne (à la différence de "Timeout après...") : ne doit
# jamais être confondue avec un message d'erreur réel rédigé par le process
# ou par l'agent.
MARQUEUR_INTERRUPTION_DEMANDEE = "⛔ Interruption demandée pour cette issue (#949)"


# ─── Revérification de l'état réel avant chaque (re)lancement (issue #973) ──
# Incident #969 (02/12/2026, voir docs/contexte/interruption_issue.md) :
# l'issue avait été fermée proprement depuis l'interface (needs-human posé,
# fermeture GitHub, needs-human retiré) mais `lister_issues()` (recherche
# GitHub, pas une lecture directe) était en retard ce jour-là — le watcher a
# continué à voir #969 comme ouverte et sans needs-human, et l'a relancée à
# plusieurs reprises. La lecture directe d'une issue par son numéro
# (`gh issue view`), elle, est restée fiable pendant cet incident. Les deux
# fonctions ci-dessous revérifient donc l'état réel juste avant de lancer ou
# de relancer une tentative — jamais à chaque tour de la boucle principale.

def _etat_reel_issue(numero: int) -> tuple[bool, list[str]] | None:
    """Lecture DIRECTE de l'état réel d'une issue par son numéro (`gh issue
    view`), jamais par une liste. Retourne `(fermee, labels)` si la lecture
    réussit, ou None si elle échoue (commande `gh` en erreur, réponse
    illisible) : dans ce cas, l'appelant doit garder le comportement actuel
    et ne jamais bloquer le traitement sur un échec de cette lecture
    (issue #973, point 2)."""
    try:
        res = subprocess.run(
            ["gh", "issue", "view", str(numero),
             "--repo", CFG.depot,
             "--json", "state,labels"],
            capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=30
        )
        if res.returncode != 0:
            log.warning(
                f"  Lecture directe de l'état de l'issue #{numero} impossible "
                f"(code {res.returncode}) : {res.stderr.strip()} — contrôle "
                f"ignoré pour cette tentative (issue #973)."
            )
            return None
        data = json.loads(res.stdout or "{}")
        labels = [l.get("name", "") for l in data.get("labels", [])]
        return data.get("state") == "CLOSED", labels
    except Exception as e:
        log.warning(
            f"  Lecture directe de l'état de l'issue #{numero} impossible : {e} "
            f"— contrôle ignoré pour cette tentative (issue #973)."
        )
        return None


def _raison_ignorer_avant_tentative(numero: int) -> str | None:
    """Décide, juste avant de lancer ou de relancer une tentative sur
    `numero`, si elle doit être ignorée d'après son état réel (issue #973) :
    fermée, ou marquée `needs-human` (apparue entre deux tentatives — ex.
    fermeture ou interruption décidée depuis l'interface pendant que ce
    traitement tournait déjà). Retourne la raison (texte court, en
    français) si c'est le cas, sinon None — y compris quand la lecture
    directe elle-même a échoué, auquel cas on ne bloque jamais le
    traitement (point 2 ci-dessus)."""
    etat = _etat_reel_issue(numero)
    if etat is None:
        return None
    fermee, labels = etat
    if fermee:
        return "issue fermée"
    if LABEL_ECHEC in labels:
        return "issue marquée needs-human"
    return None


def _gerer_issue_ignoree_lecture_directe(numero: int, raison: str) -> None:
    """La lecture directe ci-dessus vient de montrer que cette issue ne doit
    plus être (re)lancée (issue #973). Traitée comme un traitement
    normalement terminé — verrou et dossier scratch libérés par le `finally`
    déjà en place dans `_traiter_issue_synchrone`, place dans
    `issues_en_cours` libérée ici — SANS poster le moindre commentaire ni
    poser le moindre label sur GitHub : ce n'est pas ce watcher qui décide de
    fermer ou de marquer l'issue, seulement d'arrêter de s'en occuper."""
    log.info(f"  #{numero} ignorée : {raison} (lecture directe).")
    _issues_en_cours_retirer(numero)
    _issue_write_bloquee_retirer(numero)


def _lire_flux_jusqu_a_fermeture(flux, resultat: list) -> None:
    """Lit `flux` (stdout ou stderr du `claude` lancé par `lancer_claude`) en
    continu jusqu'à sa fermeture, et place son contenu intégral dans
    `resultat` (liste à un seul élément, servant de case mutable partagée
    avec le thread appelant). Tourne dans un thread démon pendant toute la
    boucle d'attente (issue #948) : `claude` ne doit jamais se retrouver
    bloqué en écriture faute de lecteur côté watcher, même pour un très gros
    volume de sortie — c'est exactement ce que faisait `proc.communicate()`
    en une seule fois ; ceci reproduit le même effet pendant que le thread
    principal sonde `proc` par tours plutôt que de lire lui-même."""
    try:
        resultat.append(flux.read())
    except Exception:
        resultat.append("")


def _attendre_fin_claude(proc: subprocess.Popen, timeout: int, numero: int) -> tuple[str, str]:
    """Remplace l'ancien `proc.communicate(timeout=timeout)` bloquant par une
    boucle de sondage courte (issue #948, branchée par l'issue #949), SANS
    changer le résultat observable pour le cas normal : retourne (stdout,
    stderr) si `claude` termine avant `timeout` secondes, lève
    `subprocess.TimeoutExpired` sinon — exactement comme `communicate()`,
    donc sans toucher à la gestion de ce cas côté appelant (message
    journalisé, nettoyage de l'arbre via `_nettoyer_arbre_claude`, nombre de
    tentatives qui s'ensuit). Lève `InterruptionIssueDemandee` si une
    demande d'interruption PROPRE à `numero` est détectée pendant l'attente
    (issue #949) — l'appelant (`lancer_claude`) la distingue de
    `TimeoutExpired` pour ne jamais retenter ni diagnostiquer. Ne tue PAS
    elle-même le process : le `finally` de `lancer_claude` s'en charge via
    `_nettoyer_arbre_claude`, inchangé et appelé une seule fois quel que soit
    le mode de sortie — ajouter un second appel ici aurait risqué un double
    nettoyage (notamment la fermeture en double du handle de Job sous
    Windows).

    Pourquoi une boucle et pas un `communicate()` unique : l'étude #939
    (interruption d'UNE SEULE issue, sans toucher aux autres) a besoin que le
    watcher puisse regarder régulièrement une demande d'interruption pendant
    l'attente, ce qu'un appel bloquant unique interdit. Chaque tour dure au
    plus `INTERVALLE_SONDAGE_CLAUDE_S` (~3s) — voir
    `_verifier_demande_interruption`, appelé à chaque tour : la détection
    (et donc l'arrêt du process dans le `finally` de `lancer_claude`) survient
    au plus tard ~3s après la pose de la demande. `proc.wait(timeout=...)`
    retourne dès que `claude` termine, sans attendre la fin du tour en
    cours : la fin normale d'une issue n'est donc pas retardée par cette
    boucle.

    Deux threads démons (`_lire_flux_jusqu_a_fermeture`) lisent stdout/stderr
    en continu dès le lancement, indépendamment du rythme des tours :
    `proc.wait()` ne lit aucun tube, donc rien d'autre ici ne doit se
    retrouver à drainer un gros volume de sortie en une seule fois.
    """
    sortie_stdout: list = []
    sortie_stderr: list = []
    thread_stdout = threading.Thread(
        target=_lire_flux_jusqu_a_fermeture, args=(proc.stdout, sortie_stdout), daemon=True)
    thread_stderr = threading.Thread(
        target=_lire_flux_jusqu_a_fermeture, args=(proc.stderr, sortie_stderr), daemon=True)
    thread_stdout.start()
    thread_stderr.start()

    debut = time.monotonic()
    while True:
        restant = timeout - (time.monotonic() - debut)
        if restant <= 0:
            raise subprocess.TimeoutExpired(proc.args, timeout)
        try:
            proc.wait(timeout=min(INTERVALLE_SONDAGE_CLAUDE_S, restant))
            break  # processus terminé
        except subprocess.TimeoutExpired:
            if _verifier_demande_interruption(numero):
                log.warning(
                    f"  Issue #{numero} : demande d'interruption détectée "
                    f"pendant l'attente de claude (issue #949) — arrêt de "
                    f"cette seule issue."
                )
                raise InterruptionIssueDemandee()
            continue

    thread_stdout.join()
    thread_stderr.join()
    stdout = sortie_stdout[0] if sortie_stdout else ""
    stderr = sortie_stderr[0] if sortie_stderr else ""
    return stdout, stderr


def lancer_claude(numero: int, titre: str, body: str, dry_run: bool,
                  mode: str = MODE_LECTURE,
                  timeout: int = None,
                  modele: str = "",
                  prompt_perso: str = None,
                  perimetre: str = None,
                  cwd: Path = None,
                  verrou: Path = None,
                  chemin_scratch: Path = None,
                  chemin_worktree: Path = None,
                  tentative: int = 1,
                  max_tentatives: int = None,
                  tete_avant_traitement: str = None,
                  worktree_repris: bool = False,
                  commits_ecart_worktree: int = 0,
                  chemin_outil_lecture_exec: Path = None,
                  commit_sauvegarde_watcher: str = None,
                  backup_watcher_nouveaux_suivis: tuple[str, ...] = (),
                  mode_tmux: bool = False) -> tuple[bool, str]:
    """
    Lance Claude Code en mode non-interactif sur une issue.

    mode_tmux (issue #901, étude #888 étape 2) : False par défaut partout —
    chemin AUTOMATIQUE strictement inchangé (`claude --print`,
    Popen/communicate bloquant ci-dessous). True UNIQUEMENT pour une issue
    `mode_interactif` effective (voir est_interactif), appelée depuis
    `_traiter_issue_interactive`, jamais depuis `_executer_une_tentative` —
    le gabarit de prompt (identique dans les deux cas, construit une seule
    fois plus bas) reste le même, mais tout ce qui suit la construction de
    `prompt` change : au lieu du Popen/communicate(timeout=...) bloquant,
    CCL est lancé dans une session tmux détachée et nommée de façon
    conventionnelle (_nom_session_tmux), surveillée ENSUITE de façon non
    bloquante par l'appelant (_surveiller_session_tmux) — cette fonction ne
    fait que lancer, jamais attendre la fin. Retourne (True, "hors_groupe"
    ou "meme_groupe") si la session a bien été lancée (voir
    _lancer_session_tmux pour la signification de ces deux valeurs), ou
    (False, raison) si le lancement est impossible (tmux absent, agent/OS
    non pris en charge, échec de `tmux new-session`) — l'appelant doit alors
    replier sur le chemin automatique (issue #901, point 6), jamais
    considérer cela comme un échec de la tâche elle-même.

    `mode` (issue #327, remplace l'ancien booléen autoriser_ecriture) : un des
    trois MODE_* — par défaut MODE_LECTURE (diagnostic, aucune écriture). En
    MODE_ECRITURE (label 'mode_write' posé sciemment) comme en
    MODE_LECTURE_ACTIVE (label 'mode_scratch'), --dangerously-skip-permissions
    est ajouté : la lecture active a besoin d'écrire dans le scratch, ce qui
    désarme les mêmes protections claude que l'écriture libre — d'où le
    garde-fou niveau 2 (empreinte REP_TRAVAIL, voir traiter_issue). Le
    garde-fou anti-push/anti-écriture-projet reste dans le prompt (niveau 1).

    chemin_scratch : requis si mode == MODE_LECTURE_ACTIVE — chemin exact du
    dossier scratch (créé par l'appelant, voir _chemin_scratch), inséré tel
    quel dans le bloc de garde-fou du prompt. Ignoré pour les deux autres modes.

    prompt_perso : si fourni, remplace intégralement le prompt standard (titre/body
    + garde-fou + format de réponse imposé). Sert aux passes qui ont besoin d'un
    prompt sur mesure — ex. la passe diagnostique (issue #124), qui ne doit PAS
    demander de résoudre la tâche. Le reste de la machinerie (dry-run, cwd, timeout,
    modèle, --dangerously-skip-permissions selon le mode) est inchangé.

    perimetre / cwd : surchargent respectivement CFG.perimetre (clause de prompt) et
    CFG.rep_travail (répertoire réel du subprocess). None = valeur du .conf. Servent
    au périmètre dynamique (issue #125) : pour un projet à périmètre dynamique, ces
    deux valeurs viennent du champ REPO_CIBLE de l'issue, pas de la config.

    chemin_outil_lecture_exec (issue #833) : chemin RÉSOLU de REP_TRAVAIL (le
    dossier du projet lui-même, où vit le code de l'outil) quand ce projet est
    à périmètre dynamique ET que REP_TRAVAIL est DISJOINT de REPO_CIBLE — voir
    ContexteExecution/_resoudre_contexte_execution. N'affecte NI `perimetre`
    NI `cwd` ci-dessus : ajoute seulement une phrase à la clause de périmètre
    du prompt, indiquant que ce dossier est lisible et exécutable (import ou
    lancement de son propre code), mais jamais accessible en écriture. None
    (défaut) : comportement inchangé, aucune phrase ajoutée.

    verrou : chemin du fichier verrou posé par acquerir_verrou pour cette tâche
    (issue #322), si fourni. Sert uniquement à y consigner le pgid du claude
    tout juste lancé (_maj_verrou_pgid), une fois le Popen réussi — permet à un
    watcher suivant de cibler et tuer cet éventuel orphelin si CE watcher meurt
    brutalement avant la fin du traitement. None = pas de verrou associé (ex.
    passe diagnostique) : aucun pgid n'est consigné, comportement inchangé.

    chemin_worktree : chemin du worktree git isolé de cette tâche (issue #337),
    si la parallélisation mode_write y a placé CCL. Sert uniquement à injecter
    dans le prompt un bloc d'avertissement dédié (worktree/branche/consigne
    CHANGELOG-<N>.md) — `cwd` porte déjà le répertoire RÉEL du subprocess
    (worktree ou REP_TRAVAIL). None = traitement hors worktree (comportement
    inchangé, aucun bloc injecté).

    tentative / max_tentatives / tete_avant_traitement (issue #689) : numéro
    de la tentative en cours (1 = première), nombre max d'essais prévu (None
    si critique = illimité) et SHA de HEAD dans `cwd`/`chemin_worktree` capturé
    AVANT la toute première tentative de ce traitement. À partir de la
    tentative 2, ces trois valeurs permettent d'injecter dans le prompt une
    clause qui explique à CCL qu'il n'est pas le premier passage sur cette
    issue et que des commits déjà présents (absents de `tete_avant_traitement`)
    proviennent très probablement de sa propre tentative précédente, tuée par
    le TIMEOUT juste après avoir fini — à vérifier plutôt qu'à refaire, et à
    signaler comme telle dans le rapport final plutôt que comme une
    « exécution antérieure » non identifiée. Valeurs par défaut (tentative=1,
    reste à None) : aucun bloc injecté, comportement inchangé.

    worktree_repris / commits_ecart_worktree (issue #725) : renseignés par
    `_preparer_worktree_ecriture` quand `chemin_worktree` désigne un worktree
    REPRIS d'une tentative précédente de cette même issue — une RELANCE
    (nouveau traitement), pas une nouvelle tentative DANS le même traitement
    (ce cas-là reste couvert par tentative/max_tentatives ci-dessus).
    Injecte dans le prompt un bloc dans le même esprit que bloc_tentative :
    le répertoire contient probablement le travail de la tentative
    précédente de cette même issue, à vérifier/compléter plutôt qu'à
    refaire, et à signaler explicitement comme telle dans le rapport final.
    `commits_ecart_worktree` (0 = aucun écart détecté) ajoute la mention du
    nombre de commits dont master a avancé depuis la création de ce
    worktree, repris SANS rebase automatique (intention #725).

    commit_sauvegarde_watcher / backup_watcher_nouveaux_suivis (issue #846) :
    renseignés par `_demarrer_traitement` quand le watcher a lui-même fait
    le commit de sauvegarde juste avant ce lancement (voir
    `_commit_sauvegarde_watcher`) — remplace la consigne qui demandait à
    l'agent de le faire en tout premier geste, trop régulièrement oubliée
    (incident Relecture_Bridge #121). Décide, dans le bloc MODE_ECRITURE
    ci-dessous, lequel des trois textes de consigne de sauvegarde est
    injecté : `CFG.cmd_backup` si c'est une commande PERSONNALISÉE —
    renseignée ET non reconnue comme la commande standard de
    `nouveau_projet.py` par `_cmd_backup_est_standard` (issue #847, ex.
    alchess ; comportement inchangé pour ce cas) ; sinon, si
    `commit_sauvegarde_watcher` est renseigné (valeur vide ou commande
    standard — watcher déjà passé par `_commit_sauvegarde_watcher`),
    consigne « déjà fait, ne refais rien » rappelant ce hash (complétée
    d'un rappel du garde-fou backup/reset si
    `backup_watcher_nouveaux_suivis` n'est pas vide) ; sinon (commit watcher
    non tenté ou en échec — hors dépôt git, essai à blanc, ou repli #846
    point 3) la consigne historique demandant à l'agent de le faire
    lui-même, inchangée caractère pour caractère.

    Priorité CPU basse (issue #1004) : lue directement dans `body` (champ
    d'en-tête `PRIORITE_CPU`, voir `_priorite_cpu_basse_demandee`) — AUCUN
    paramètre dédié, aucun changement de signature. Linux (CCL) uniquement,
    chemin automatique ET tmux (mode_tmux) tous deux concernés ; absent ou
    toute valeur autre que `basse` : comportement strictement inchangé.

    Retourne (succès, sortie).
    """
    if mode == MODE_LECTURE_ACTIVE and chemin_scratch is None:
        raise ValueError("lancer_claude : chemin_scratch requis en MODE_LECTURE_ACTIVE.")

    if timeout is None:
        timeout = CFG.timeout_claude

    perimetre_effectif = CFG.perimetre if perimetre is None else perimetre
    cwd_effectif = CFG.rep_travail if cwd is None else cwd

    if mode == MODE_ECRITURE:
        if CFG.cmd_backup and not _cmd_backup_est_standard(CFG.cmd_backup):
            consigne_backup = (
                "- Fais TOUJOURS une sauvegarde avant toute modification, en lançant "
                f"cette commande depuis le répertoire du projet :\n  {CFG.cmd_backup}"
            )
        elif commit_sauvegarde_watcher:
            # Issue #846 (étendu #847 à CMD_BACKUP vide OU reconnu comme la
            # commande standard) : le watcher a déjà fait ce commit lui-même,
            # juste avant ce lancement — l'agent n'a plus à le refaire
            # (c'était la source de l'oubli régulier, incident
            # Relecture_Bridge #121).
            note_garde_fou_backup_reset = (
                " Ce commit a mis sous suivi des chemins auparavant non suivis "
                f"({', '.join(backup_watcher_nouveaux_suivis)}) — reste vigilant "
                "au garde-fou backup/reset (consignes/globales.md) avant tout "
                "script qui se terminerait par une opération git destructrice."
                if backup_watcher_nouveaux_suivis else ""
            )
            consigne_backup = (
                "- Le commit de sauvegarde a DÉJÀ été fait par le watcher, juste "
                f"avant ce lancement : commit {commit_sauvegarde_watcher[:12]}. NE REFAIS "
                "PAS de commit de sauvegarde toi-même — commence directement ton "
                "travail. Reprends ce hash tel quel pour « [hash backup] » dans la "
                f"ligne « Commits » de ton rapport de clôture.{note_garde_fou_backup_reset}"
            )
        else:
            consigne_backup = (
                "- Fais TOUJOURS une sauvegarde de l'état courant avant toute modification "
                "(par exemple un commit git de tout le dossier), afin de permettre un retour arrière."
            )
        garde_fou = f"""
MODE ÉCRITURE ACTIVÉ — tu es autorisé à modifier des fichiers, exécuter des
commandes et faire des commits git si la tâche le demande.
RÈGLES DE SÉCURITÉ IMPÉRATIVES :
{consigne_backup}
- Ne fais JAMAIS 'git push' ni 'git push --force' : Alain pousse lui-même,
  manuellement, après avoir vérifié tes commits.
- N'exécute aucune commande destructrice (rm -rf large, git reset --hard sur du
  travail non sauvegardé, git filter-repo, force-push) sans que la tâche le
  demande EXPLICITEMENT.
- En cas de doute, préfère t'arrêter et décrire ce que tu ferais plutôt que d'agir.
"""
    elif mode == MODE_LECTURE_ACTIVE:
        # Défense en profondeur niveau 1 (issue #327, même esprit que le
        # garde-fou configs #318) : cette consigne réduit le risque au cas
        # normal, mais ne suffit pas seule (non-déterminisme du prompt, cf.
        # #290/#291) — le niveau 2 (empreinte REP_TRAVAIL avant/après, dans
        # traiter_issue) reste le filet déterministe qui restaure et signale
        # un échec si elle n'est pas respectée.
        garde_fou = f"""
MODE LECTURE ACTIVE (scratch confiné) ACTIVÉ — tu peux écrire des fichiers,
mais UNIQUEMENT dans le dossier scratch suivant, jamais ailleurs :
  {chemin_scratch}
RÈGLES DE SÉCURITÉ IMPÉRATIVES :
- N'écris JAMAIS dans le répertoire de travail du projet ni nulle part hors de
  {chemin_scratch} — ce dossier scratch sert uniquement aux fichiers qu'un
  outil d'analyse (linter, config générée) exige sur disque pour tourner, par
  exemple {chemin_scratch}/eslint.config.js.
- Ne fais JAMAIS 'git commit', 'git push' ni aucune autre commande modifiant
  l'état du dépôt du projet.
- N'exécute aucune commande destructrice (rm -rf large, git reset --hard, git
  clean, git filter-repo, force-push).
- Ce dossier scratch est ÉPHÉMÈRE : il est supprimé automatiquement à la fin
  de cette tâche, quel qu'en soit le résultat — n'y stocke rien qui doive
  survivre.
- Le livrable attendu reste un RAPPORT de lecture (comme en lecture seule) :
  analyse et constats sur le projet, PAS une modification du projet lui-même.
- Une vérification technique automatique compare l'état du projet avant/après
  cette tâche et annule/restaure toute écriture détectée hors scratch : respecte
  donc strictement cette consigne dès le départ plutôt que de t'y fier.
"""
    else:
        garde_fou = """
MODE LECTURE SEULE — tu ne dois que lire, analyser et rapporter. N'écris aucun
fichier, n'exécute aucune commande modifiant l'état du système ou du dépôt.
"""

    # Contexte projet optionnel : fichier décrivant l'architecture, les
    # conventions, l'historique. Injecté tel quel dans le prompt pour donner à
    # CCL une connaissance du projet sans alourdir chaque issue.
    bloc_contexte = ""
    if CFG.fichier_contexte:
        chemin_ctx = Path(CFG.fichier_contexte).expanduser()
        if not chemin_ctx.is_absolute():
            # cwd_effectif (pas CFG.rep_travail) : en worktree (issue #337), le
            # fichier de contexte relatif doit être lu depuis le worktree — un
            # `git worktree` contient une copie complète des fichiers suivis,
            # CONTEXTE.md y est donc présent au même chemin relatif.
            chemin_ctx = cwd_effectif / chemin_ctx
        if chemin_ctx.exists():
            try:
                contenu = chemin_ctx.read_text(encoding="utf-8", errors="replace")
                LIMITE = 4000
                if len(contenu) > LIMITE:
                    contenu = contenu[:LIMITE] + (
                        "\n[...contexte tronqué à 4000 caractères — la suite "
                        "n'est pas injectée mais reste lisible en entier dans "
                        "le dépôt ; aide-toi de l'index des fichiers de "
                        "domaine...]"
                    )
                bloc_contexte = (
                    f"\nCONTEXTE DU PROJET (lu depuis {chemin_ctx}) :\n"
                    f"---\n{contenu}\n---\n"
                )
            except Exception as e:
                log.warning(f"Lecture du fichier de contexte '{chemin_ctx}' impossible : {e}")
        else:
            log.warning(f"Fichier de contexte '{chemin_ctx}' introuvable — rien injecté.")

    # Bloc « Lis d'abord : ... » (issue #892) : fichiers de domaine cités par
    # le champ d'en-tête optionnel DOMAINES, injecté juste après le bloc
    # CONTEXTE.md ci-dessus. "" si le champ est absent/vide — comportement
    # strictement inchangé dans ce cas (voir _bloc_domaines).
    bloc_domaines = _bloc_domaines(numero, body, cwd_effectif)

    # Consignes à trois couches (globales/type/projet) injectées dans le prompt
    # CCL (issue #211). Placées APRÈS le bloc CONTEXTE et AVANT la clause de
    # périmètre / le garde-fou : choix assumé de regrouper toutes les « règles »
    # (consignes de sécurité globales, spécificités de type/projet, périmètre,
    # garde-fou mode écriture) en fin de prompt, zone la mieux suivie par le
    # modèle. Couverture universelle : quel que soit le chemin de création de
    # l'issue (formulaire web, `gh issue create` d'un chef, création manuelle
    # GitHub), le point de passage unique reste ce prompt. Mêmes garde-fous que
    # #209 (globales.md manquant → warning sans bloquer ; type/projet absents →
    # silencieux) — voir _consignes_injectees.
    bloc_consignes = ""
    consignes = _consignes_injectees(CFG.nom, titre, body)
    if consignes:
        bloc_consignes = f"\nCONSIGNES (injectées automatiquement) :\n---\n{consignes}\n---\n"

    # TYPE de cette issue (issue #981, SEC-026) : calculé ici une fois, réutilisé
    # plus bas pour la clause for-windows (instruction 3 du gabarit) ET, côté
    # Popen, pour l'exception « chef » de l'environnement sans accès GitHub —
    # voir _env_github_neutralise.
    type_issue_lancement = deduire_type_issue(titre, body)

    if perimetre_effectif:
        clause_perimetre = (
            f"\nPÉRIMÈTRE STRICT — tu ne dois lire, modifier ou exécuter des commandes "
            f"que dans les répertoires suivants : {perimetre_effectif}\n"
            f"Toute action en dehors de ce périmètre est interdite, même si la tâche "
            f"le demande explicitement. En cas de doute, arrête-toi et signale-le.\n"
        )
        # Dossier du projet lui-même, en plus de REPO_CIBLE (issue #833) :
        # ajouté uniquement quand _resoudre_contexte_execution a détecté un
        # REP_TRAVAIL disjoint de REPO_CIBLE pour ce projet à périmètre
        # dynamique — None dans tous les autres cas (projet à périmètre fixe,
        # REP_TRAVAIL identique/imbriqué, agent vibe), où `clause_perimetre`
        # reste donc identique, caractère pour caractère, au texte ci-dessus.
        if chemin_outil_lecture_exec is not None:
            complement_ecriture = (
                " et au dossier scratch" if mode == MODE_LECTURE_ACTIVE else ""
            )
            clause_perimetre += (
                f"\nLe dossier du projet lui-même ({chemin_outil_lecture_exec}) est EN PLUS "
                f"accessible, mais en LECTURE ET EXÉCUTION SEULEMENT : tu peux l'importer ou "
                f"lancer son propre code (par exemple via PYTHONPATH), mais toute ÉCRITURE y "
                f"est interdite — l'écriture reste réservée à {perimetre_effectif}"
                f"{complement_ecriture}. N'y laisse pas l'interpréteur Python écrire de "
                f"fichiers de bytecode : exporte PYTHONDONTWRITEBYTECODE=1 avant toute "
                f"invocation de Python dans ce dossier.\n"
            )
    else:
        clause_perimetre = ""

    # Bloc d'avertissement worktree (issue #337) : injecté UNIQUEMENT quand
    # cette tâche mode_write tourne dans un worktree git isolé (parallélisation
    # active), pour que CCL sache où il se trouve réellement et respecte la
    # convention CHANGELOG-<N>.md (fusionnée plus tard par
    # scripts/fusionner_changelog.py, avant le push d'Alain — jamais dans
    # CHANGELOG.md directement, qui provoquerait un conflit avec les autres
    # worktrees actifs en parallèle).
    bloc_worktree = ""
    if chemin_worktree is not None:
        bloc_worktree = (
            f"\n⚠️ Tu travailles dans un worktree isolé : {chemin_worktree}\n"
            f"Branche : worktree-issue-{numero}\n"
            f"CHANGELOG : écris ton entrée dans CHANGELOG-{numero}.md à la racine de ce "
            f"worktree, PAS dans CHANGELOG.md. Le script fusionner_changelog.py "
            f"intégrera CHANGELOG-{numero}.md dans CHANGELOG.md avant le push.\n"
        )

    # Bloc rang de tentative (issue #689) : injecté à partir de la 2e tentative
    # pour ce même traitement (une tentative 1 tuée par le TIMEOUT juste après
    # avoir fini laisse ses commits dans le worktree/REP_TRAVAIL — confirmé sur
    # #687). Sans ce bloc, la tentative suivante découvre ce travail déjà fait
    # mais ne peut pas l'attribuer avec certitude à sa propre tentative
    # précédente : elle le décrit alors comme une « exécution antérieure »
    # ambiguë. Le rappeler explicitement ici lève l'ambiguïté.
    bloc_tentative = ""
    if tentative >= 2:
        rang_txt = f"{tentative}/{max_tentatives}" if max_tentatives else f"{tentative}"
        clause_head = (
            f" (absents du commit {tete_avant_traitement[:12]}, HEAD d'avant traitement)"
            if tete_avant_traitement else ""
        )
        bloc_tentative = f"""
⚠️ CECI EST LA TENTATIVE {rang_txt} SUR CETTE MÊME ISSUE #{numero}.
Une ou plusieurs tentatives précédentes ont déjà tourné sur ce même
traitement, dans ce même répertoire ({cwd_effectif}). Si tu trouves ici des
commits déjà présents et en rapport avec cette issue{clause_head}, il s'agit
très probablement de TA PROPRE tentative précédente : elle a fini son travail
(commit inclus) mais a dépassé le TIMEOUT de peu et a été tuée avant de
pouvoir le rapporter — PAS une exécution sans rapport ni un travail d'un tiers.
Dans ce cas :
- VÉRIFIE ce travail déjà fait (qualité, complétude par rapport à la tâche
  demandée) plutôt que de le refaire depuis zéro ;
- complète-le seulement si nécessaire (ex. rapport de clôture manquant) ;
- dans ton rapport final, dis EXPLICITEMENT qu'il s'agit très probablement de
  ta tentative précédente pour cette même issue (dépassement du TIMEOUT après
  succès), pas d'une « exécution antérieure » non identifiée.
"""

    # Bloc worktree REPRIS (issue #725, même esprit que bloc_tentative
    # ci-dessus) : injecté quand `_preparer_worktree_ecriture` a choisi de
    # reprendre un worktree déjà existant pour cette même issue au lieu d'en
    # créer un nouveau — cas d'une RELANCE (nouveau traitement, après un
    # échec/timeout/needs-human de la tentative précédente), à distinguer de
    # bloc_tentative qui couvre les tentatives successives à l'intérieur d'un
    # MÊME traitement. Sans ce bloc, CCL découvre un répertoire déjà occupé
    # par du travail sans pouvoir l'attribuer avec certitude à une tentative
    # antérieure sur cette même issue (cause du problème constaté sur
    # Rummikub #146 : travail refait depuis zéro après chaque relance).
    bloc_reprise_worktree = ""
    if worktree_repris:
        clause_ecart = (
            f"\nmaster a avancé de {commits_ecart_worktree} commit(s) depuis la "
            f"création de ce worktree — AUCUN rebase automatique n'a été fait "
            f"(choix assumé) : signale cet écart dans ton rapport final, le merge "
            f"manuel se fera en connaissance de cause."
            if commits_ecart_worktree else ""
        )
        bloc_reprise_worktree = f"""
⚠️ CE WORKTREE EST REPRIS D'UNE TENTATIVE PRÉCÉDENTE DE CETTE MÊME ISSUE #{numero}
(relance après un échec — timeout ou needs-human — de ce même traitement,
dans ce même répertoire {cwd_effectif}). Ce répertoire contient probablement
le travail déjà fait par cette tentative précédente. Dans ce cas :
- VÉRIFIE ce travail déjà fait (qualité, complétude par rapport à la tâche
  demandée et, si disponible, au commentaire d'échec de la tentative
  précédente) plutôt que de le refaire depuis zéro ;
- complète-le seulement si nécessaire ;
- dans ton rapport final, dis EXPLICITEMENT qu'il s'agit d'une reprise de
  worktree d'une tentative précédente de cette même issue, pas d'un travail
  fait de zéro.{clause_ecart}
"""

    # Bloc rapport de fin de session interactive (issue #903, étude #888,
    # étape 3) : injecté UNIQUEMENT quand `mode_tmux` est vrai, c'est-à-dire
    # UNIQUEMENT pour une issue mode_interactif effective (voir
    # est_interactif) — ne touche JAMAIS au prompt du chemin automatique
    # (mode_tmux reste False partout ailleurs, cf. docstring plus haut).
    # Indique le chemin EXACT (fixe, hors du worktree/projet — voir
    # _chemin_rapport_interactif) où écrire le rapport de clôture, dans le
    # MÊME format que le rapport de fin de tâche imposé plus bas (ligne de
    # verdict seule en première ligne, puis résumé et détails) — mais à
    # écrire SEULEMENT quand Alain confirme que la tâche est terminée : la
    # fin de cette session dépend de lui, jamais d'un critère automatique
    # (durée, nombre de tours, estimation de complétude par l'agent...).
    bloc_interactif = ""
    if mode_tmux:
        chemin_rapport = _chemin_rapport_interactif(CFG.nom, numero)
        precision_scratch = (
            f"\nCette issue est en LECTURE ACTIVE (écriture confinée au "
            f"scratch {chemin_scratch}) : ce fichier de rapport, à ce chemin "
            f"précis hors du projet, est la SEULE écriture autorisée en plus "
            f"du scratch — le garde-fou technique qui restaure toute "
            f"écriture détectée hors scratch ne porte que sur le projet lui-"
            f"même, jamais sur ce chemin.\n"
            if mode == MODE_LECTURE_ACTIVE else ""
        )
        bloc_interactif = f"""
SESSION INTERACTIVE (étude #888, étape 3) — Alain peut intervenir dans cette
session à tout moment (relecture de ton travail en cours, consignes
complémentaires, discussion). N'écris le FICHIER DE RAPPORT DE FIN décrit
ci-dessous QUE lorsqu'Alain te dit explicitement que cette issue est
terminée, ou confirme ta proposition de clôture — JAMAIS de ta propre
initiative (ni après un certain temps, ni parce que tu estimes la tâche
achevée) : c'est Alain qui décide de la fin de cette session, pas toi.
Une fois cette confirmation obtenue, écris le rapport de clôture — EXACTEMENT
le même format que le rapport de fin de tâche demandé plus bas (ligne de
verdict seule en première ligne, puis résumé et détails ci-dessous) — dans ce
fichier, à ce chemin exact (hors du worktree, ne le crée nulle part ailleurs) :
  {chemin_rapport}
Le watcher détecte ce fichier à son prochain sondage et s'en sert comme
clôture de l'issue (commentaire, fermeture, label) dès qu'il le trouve
stable (plus de changement entre deux sondages) — n'y touche plus une fois
écrit.{precision_scratch}
"""

    if prompt_perso is not None:
        prompt = prompt_perso
    else:
        # Clause « sous-agents » (point 4 des instructions) : propre à Claude
        # Code (outil Task/Agent) — pilotée par AGENTS_CONNUS[CFG.agent] plutôt
        # qu'en dur (issue #759). Vide pour un agent sans cette notion.
        clause_sous_agents = AGENTS_CONNUS[CFG.agent].get("clause_sous_agents", "")
        # Clause « bash refusé » (issue #873) — même mécanisme par agent que
        # clause_sous_agents ci-dessus, voir _CLAUSE_BASH_VIBE.
        clause_bash = AGENTS_CONNUS[CFG.agent].get("clause_bash", "")
        # Ligne des commits du gabarit de rapport (issue #767) : la décision
        # entre "vrais hash" et "aucun" dépend uniquement du MODE, déjà connu
        # ICI par le watcher — donc résolue une fois pour toutes à la
        # construction du prompt plutôt que laissée au choix de l'agent.
        # Avant #767, la consigne de choix ("ou \"aucun\" si lecture seule")
        # restait accolée au modèle à remplir ; copiée telle quelle au lieu
        # d'être appliquée sur quatre issues consécutives d'un même projet.
        # ATTENTION (issue #784) : cette ligne est reconnue côté web par
        # hashesDeCommit() (static/js/app.js) pour extraire les hash du bouton
        # de copie du diff — un test (static/js/tests/hashes_commit.test.js)
        # lit CETTE f-string et casse si la forme change sans que la
        # reconnaissance suive. Ne change pas le texte ci-dessous sans
        # relancer ce test.
        #
        # Cas CMD_BACKUP personnalisée (issue #856, ex. alchess) : pas de
        # commit de sauvegarde git pour ce projet (voir commit_sauvegarde_watcher
        # ci-dessus et _cmd_backup_est_standard) — demander « [hash backup] »
        # produirait un hash inventé, et les fichiers du dernier commit déjà
        # présent avant la tâche (souvent sans rapport avec elle) se
        # retrouvaient listés à tort dans « Fichiers modifiés ».
        if mode == MODE_ECRITURE:
            if CFG.cmd_backup and not _cmd_backup_est_standard(CFG.cmd_backup):
                ligne_commits = f"Commits (dans {cwd_effectif}) : [hash fix] (fix) — ce projet n'a pas de commit de sauvegarde git (sauvegarde personnalisée) : ne cite que les commits réellement créés par la tâche, ajoute « + [hash] » pour chacun des suivants s'il y en a plusieurs"
            else:
                ligne_commits = f"Commits (dans {cwd_effectif}) : [hash backup] (backup) + [hash fix] (fix)"
        else:
            ligne_commits = f"Commits (dans {cwd_effectif}) : aucun (lecture seule)"
        # Instruction 3 (issue #981, SEC-026) : `gh issue create` n'est plus
        # possible pour l'agent, sauf TYPE « chef » (seule exception à
        # l'environnement sans accès GitHub — voir _env_github_neutralise).
        # Pour tous les autres, dire explicitement que gh est indisponible
        # plutôt que de laisser une instruction qui échouerait en silence.
        if type_issue_lancement == "chef":
            instruction_3 = (
                f'3. Si tu dois créer une issue for-windows, utilise : '
                f'gh issue create --repo {CFG.depot} --label "bridge,for-windows" ...'
            )
        else:
            instruction_3 = (
                "3. Tu n'as plus accès à `gh` ni à GitHub depuis cet agent (issue "
                "#981, SEC-026) : si une issue for-windows est nécessaire, décris-la "
                "intégralement (titre + corps proposés) dans ton rapport de clôture — "
                "elle devra être créée par Alain ou par Claude Chat, pas par toi."
            )
        prompt = f"""Tu es l'agent Linux (CCL) du bridge inter-agents, projet « {CFG.nom} ».
Traite la tâche suivante issue du GitHub Issue #{numero} :

TITRE : {titre}

BODY :
{body}
{bloc_contexte}{bloc_domaines}{bloc_consignes}{clause_perimetre}{bloc_worktree}{bloc_reprise_worktree}{bloc_tentative}{garde_fou}{bloc_interactif}
Instructions :
1. Lis attentivement la tâche demandée
2. Effectue le travail demandé (dans les limites du mode ci-dessus)
{instruction_3}
{clause_sous_agents}{clause_bash}
Réponds avec ce format exact, sans rien ajouter avant ni après — remplis
"py_compile" avec le résultat réel (OK, ou le message d'échec) si tu as
modifié au moins un fichier Python, "N/A" sinon :

{MARQUEUR_VERDICT_SUCCES}
✅ Tâche terminée — [résumé en une ligne de ce qui a été fait]
{ligne_commits}
py_compile : [résultat] — push : aucun

<details>
<summary>Détails complets</summary>

[Ici : description complète de chaque modification, fichiers touchés,
 lignes ajoutées/supprimées, décisions prises, points d'attention.]

</details>

Le bloc <details> est rendu par GitHub comme un accordéon dépliable —
les informations sont là mais n'encombrent pas la lecture rapide.

Si la tâche échoue, remplace la toute première ligne par {MARQUEUR_VERDICT_ECHEC} (et ✅ par ❌ sur la ligne suivante), et explique la cause en une ligne.
"""

    if dry_run:
        mode_txt = {
            MODE_ECRITURE:       "ÉCRITURE",
            MODE_LECTURE_ACTIVE: "LECTURE ACTIVE (scratch)",
            MODE_LECTURE:        "lecture seule",
        }[mode]
        log.info(f"[DRY-RUN] Claude Code serait lancé pour issue #{numero} (mode {mode_txt}, cwd {cwd_effectif})")
        return True, f"[DRY-RUN] Tâche simulée avec succès (mode {mode_txt})."

    # Priorité CPU basse à la demande (issue #1004, champ PRIORITE_CPU) —
    # calculée UNE SEULE FOIS ici, réutilisée par les deux chemins (tmux et
    # automatique) ci-dessous. Linux (CCL) UNIQUEMENT : même périmètre que le
    # refus technique du push (os.name != "nt", voir nettoyer_github plus
    # bas) — l'équivalent Windows n'est pas traité par cette issue (voir
    # rapport de clôture #1004).
    priorite_cpu_basse = os.name != "nt" and _priorite_cpu_basse_demandee(body)

    # Construction de la commande et de ses options par MODE : déléguée à
    # AGENTS_CONNUS[CFG.agent] (issue #759) — voir _construire_cmd_claude pour
    # le détail des options (--model, --dangerously-skip-permissions,
    # --allowedTools) et l'historique #542/#546. `cwd_effectif` transmis
    # explicitement (issue #761, point 1) : périmètre déjà calculé par
    # l'appelant (projet ou worktree, issue #337), identique à celui passé à
    # `cwd=` du Popen plus bas — voir _construire_cmd_vibe pour l'usage qu'en
    # fait vibe (--workdir) ; _construire_cmd_claude l'ignore délibérément.
    if mode_tmux:
        # Issue #901 — branche ENTIÈREMENT séparée du chemin automatique
        # ci-dessous (cmd/Popen/_attendre_fin_claude, inchangés) : réutilise le même
        # `prompt`, déjà construit plus haut, identique dans les deux cas.
        if os.name == "nt":
            return False, "Mode interactif tmux non disponible sous Windows (issue #901)."
        if CFG.agent != "claude":
            return False, (
                f"Mode interactif tmux non pris en charge pour l'agent "
                f"'{CFG.agent}' (seul 'claude' l'est, issue #901)."
            )
        nom_session = _nom_session_tmux(CFG.nom, numero)
        # Issue #909 (étude #888, étape 4) : réglages de hooks propres à
        # cette session, hors worktree (voir _ecrire_reglages_hooks_
        # interactif) — repli SANS hooks (session lancée normalement, mais
        # sans suspension du TIMEOUT pendant les pauses) si l'écriture
        # échoue, jamais un blocage du lancement pour autant.
        try:
            chemin_reglages = _ecrire_reglages_hooks_interactif(nom_session)
        except OSError as e:
            log.warning(
                f"Réglages de hooks de pause interactive impossibles à écrire ({e}) — "
                f"session '{nom_session}' lancée SANS suspension du TIMEOUT pendant les "
                f"pauses (issue #909)."
            )
            chemin_reglages = None
        cmd_tmux = _construire_cmd_claude_interactif(mode, modele, prompt, chemin_reglages)
        if priorite_cpu_basse:
            cmd_tmux = _cmd_avec_priorite_basse(cmd_tmux, numero)
        env_extra = {"BRIDGE_PROJET": CFG.nom, "BRIDGE_ISSUE": str(numero)}
        return _lancer_session_tmux(nom_session, cmd_tmux, cwd_effectif, env_extra)

    try:
        cmd = AGENTS_CONNUS[CFG.agent]["construire_cmd"](mode, modele, prompt, cwd_effectif)
    except (ModeAgentIndisponible, PromptTropLong) as e:
        return False, str(e)
    cmd_sans_priorite = cmd
    if priorite_cpu_basse:
        cmd = _cmd_avec_priorite_basse(cmd, numero)

    # Popen (plutôt que subprocess.run) pour garder la main sur le PID : le
    # nettoyage de l'arbre de process (issue #247, révisé #249) doit
    # s'exécuter dans un finally, quel que soit le mode de sortie (succès,
    # échec, timeout, exception), et a besoin du PID pour ne cibler QUE la
    # descendance de CE claude.
    # - POSIX : start_new_session=True donne à ce process une session/un
    #   pgid à lui, préalable nécessaire à os.killpg — voir
    #   _nettoyer_arbre_claude.
    # - Windows : CREATE_NEW_PROCESS_GROUP isole le routage Ctrl+Break de ce
    #   process de celui du watcher (sans rapport avec la terminaison de
    #   l'arbre, assurée par l'objet Job créé/assigné juste après le Popen
    #   ci-dessous — voir _preparer_job_windows).
    kwargs_popen = dict(
        stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        text=True, encoding="utf-8", errors="replace",
        cwd=cwd_effectif,
    )
    if os.name == "nt":
        kwargs_popen["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
    else:
        kwargs_popen["start_new_session"] = True

    # Variables d'environnement propres à cet agent (issue #779, incident
    # chesscoach #126 : une mise à jour silencieuse de Vibe a basculé son
    # interface par défaut vers une nouvelle TUI en préversion, qui n'accepte
    # aucune des options construites par `_construire_cmd_vibe` — seule la
    # variable d'environnement `VIBE_CLI=python`, documentée par l'outil
    # lui-même, ramène l'interface stable attendue). `AGENTS_CONNUS[agent]
    # ["env"]` centralise ce besoin au même endroit que le reste de ce qui
    # est propre à l'agent (binaire, construction de la commande...) plutôt
    # que de poser la variable ailleurs (ex. au niveau du service systemd,
    # qui affecterait alors TOUT ce que ce compte lance, pas seulement ce
    # subprocess). Fusionné sur une COPIE de `os.environ` (jamais substitué
    # intégralement) : ce process garde tout l'environnement du watcher
    # (PATH, clé API...), seule la ou les clés listées ici sont surchargées —
    # et seulement pour CE subprocess, jamais pour le watcher lui-même.
    # Absent pour "claude" : comportement inchangé (Popen hérite de
    # `os.environ` par défaut quand `env=` n'est pas fourni).
    env_agent = AGENTS_CONNUS[CFG.agent].get("env")

    # Environnement sans accès GitHub (issue #981, SEC-026) : agents Linux
    # UNIQUEMENT (os.name == "nt" exclu — le wrapper `git` est un script bash,
    # et le lancement d'agent Windows/CCW n'est pas dans le périmètre de cette
    # issue), en MODE_ECRITURE/MODE_LECTURE_ACTIVE seulement, sauf TYPE
    # « chef » (voir _env_github_neutralise et le commentaire à sa définition).
    # `type_issue_lancement` déjà calculé plus haut (clause for-windows du
    # gabarit de prompt) — réutilisé tel quel, pas recalculé.
    nettoyer_github = (
        os.name != "nt"
        and mode in (MODE_ECRITURE, MODE_LECTURE_ACTIVE)
        and type_issue_lancement != "chef"
    )
    if env_agent or nettoyer_github:
        env_resultant = {**os.environ, **(env_agent or {})}
        if nettoyer_github:
            env_resultant = _env_github_neutralise(env_resultant)
        kwargs_popen["env"] = env_resultant

    proc = None
    job_windows = None
    try:
        try:
            proc = subprocess.Popen(cmd, **kwargs_popen)
        except OSError as e:
            if cmd is cmd_sans_priorite:
                raise
            # La commande 'nice' elle-même a échoué à l'exécution (absence déjà
            # écartée par _cmd_avec_priorite_basse via shutil.which, mais un
            # autre échec reste possible) : repli sur un lancement normal,
            # jamais un blocage de la tâche pour cette seule raison (issue
            # #1004, point de robustesse).
            log.warning(
                f"  ⚠️  Issue #{numero} : lancement à priorité CPU basse en échec "
                f"({e}) — nouvelle tentative à priorité normale."
            )
            cmd = cmd_sans_priorite
            proc = subprocess.Popen(cmd, **kwargs_popen)
        if os.name == "nt":
            # Doit être fait ICI, pendant que proc est vivant : l'assignation
            # au job est la seule chose qui rend le nettoyage fiable (issue
            # #249) — un `taskkill` tenté plus tard, depuis le `finally`,
            # arrive systématiquement trop tard (PID déjà mort et réapé).
            job_windows = _preparer_job_windows(proc.pid)
        elif verrou is not None:
            # Issue #322 : pgid == pid de claude (start_new_session=True) —
            # consigné dans le verrou dès que connu, pour qu'un watcher suivant
            # puisse cibler cet orphelin précis si CE watcher meurt brutalement
            # avant la fin du traitement (voir _nettoyer_orphelin_verrou_perime).
            _maj_verrou_pgid(verrou, proc.pid)
        try:
            stdout, stderr = _attendre_fin_claude(proc, timeout, numero)
            # Code de retour et taille de la sortie capturée (issue #781,
            # incident chesscoach #127) : avant cette issue, seul l'ÉCHEC
            # loggait le code de retour, et jamais la taille de stdout/stderr
            # — perdus dès le retour de cette fonction. Ce sont pourtant les
            # deux premières choses qu'on cherche quand une tentative se
            # termine anormalement : le code distingue un plantage d'un
            # arrêt délibéré (ex. code 3 = plafond de session atteint côté
            # vibe, voir AGENTS_CONNUS["vibe"]["plafonds_session"]), la
            # taille distingue une sortie tronquée d'une sortie complète.
            # Une seule ligne, à chaque tentative (succès compris) — pas de
            # contenu, juste les deux métriques, pour ne pas alourdir le
            # journal.
            log.info(
                f"  claude (tentative {tentative}) terminé pour issue "
                f"#{numero} : code retour {proc.returncode}, stdout "
                f"{len(stdout)} car., stderr {len(stderr)} car."
            )
            if proc.returncode == 0:
                return True, stdout.strip()
            else:
                stderr_propre = stderr.strip()
                extrait = _extrait_stderr(stderr_propre)
                if extrait:
                    log.warning(
                        f"  claude a échoué (code {proc.returncode}) pour issue "
                        f"#{numero} — stderr : {extrait}"
                    )
                else:
                    log.warning(
                        f"  claude a échoué (code {proc.returncode}) pour issue "
                        f"#{numero} — stderr vide."
                    )
                return False, stderr_propre or "Erreur inconnue"
        except InterruptionIssueDemandee:
            return False, MARQUEUR_INTERRUPTION_DEMANDEE
        except subprocess.TimeoutExpired:
            return False, f"Timeout après {timeout}s"
    except FileNotFoundError:
        return False, AGENTS_CONNUS[CFG.agent]["msg_binaire_introuvable"]
    except Exception as e:
        return False, str(e)
    finally:
        if proc is not None:
            _nettoyer_arbre_claude(proc, job_windows)


# Réponse attendue de `diagnostiquer_echec` quand elle ne trouve AUCUNE cause
# concrète et vérifiable (issue #777) — préférée à une invention : un
# diagnostic affirmatif et faux (ex. incident chesscoach #123, dépassement de
# délai invoqué pour une tentative de 337s sur un délai de 1800s) oriente la
# relecture humaine dans la mauvaise direction, bien plus nuisible qu'une
# absence de diagnostic.
_REPONSE_DIAGNOSTIC_VIDE = "RAS"


def diagnostiquer_echec(numero: int, titre: str, body: str,
                        derniere_erreur: str,
                        perimetre: str = None,
                        cwd: Path = None,
                        duree_derniere_tentative: float | None = None,
                        timeout_tentative: int | None = None,
                        chemin_outil_lecture_exec: Path = None) -> str | None:
    """Passe diagnostique courte et en LECTURE SEULE, lancée juste avant de poser
    'needs-human' sur une issue non critique abandonnée (issue #124).

    But : donner à Alain quelques pistes concrètes sur la cause du timeout / de
    l'échec répété, sans qu'il ait à ouvrir lui-même une session Claude Code pour
    un diagnostic qui tient souvent en quelques dizaines de secondes de lecture.

    Ne tente JAMAIS de résoudre la tâche : mode=MODE_LECTURE (lecture seule,
    même si l'issue d'origine était en mode écriture ou lecture active) et
    prompt dédié qui demande explicitement de ne PAS corriger. Timeout court et
    fixe (CFG.timeout_diagnostic), indépendant du timeout de la tâche d'origine.

    Best-effort : retourne le texte du diagnostic, ou None si la passe elle-même
    échoue / timeout (l'appelant n'ajoute alors simplement aucune section), ou si
    cette passe répond `_REPONSE_DIAGNOSTIC_VIDE` (aucune cause concrète trouvée
    — voir ci-dessous). On ne boucle jamais dessus et on ne retente pas.

    perimetre / cwd : mêmes surcharges que lancer_claude (issue #125). Pour un
    projet à périmètre dynamique, le diagnostic doit lire dans REPO_CIBLE et y
    être lancé, pas dans le rep_travail figé du .conf (placeholder).

    chemin_outil_lecture_exec : même surcharge que lancer_claude (issue #833)
    — ajoute une phrase à la clause de périmètre quand REP_TRAVAIL est
    disjoint de REPO_CIBLE. None (défaut) : comportement inchangé.

    duree_derniere_tentative / timeout_tentative (issue #777, incident
    chesscoach #123) : la version précédente de ce prompt se contentait de
    citer « tâche simplement trop volumineuse pour le timeout configuré »
    comme EXEMPLE de cause — ce qui orientait le modèle vers un dépassement de
    délai même factuellement impossible (incident constaté : tentative de
    337s pour un délai de 1800s). Ces deux valeurs, quand disponibles,
    injectent le FAIT RÉEL dans le prompt et interdisent explicitement de le
    contredire ; l'exemple trompeur est retiré."""
    perimetre_effectif = CFG.perimetre if perimetre is None else perimetre
    if perimetre_effectif:
        clause_perimetre = (
            f"\nPÉRIMÈTRE STRICT — tu ne dois lire que dans les répertoires "
            f"suivants : {perimetre_effectif}\n"
        )
        # Même phrase complémentaire que lancer_claude (issue #833) —
        # identique, caractère pour caractère, à ce qui précède quand
        # chemin_outil_lecture_exec vaut None (cas de tout projet qui n'est
        # pas à périmètre dynamique avec REP_TRAVAIL disjoint de REPO_CIBLE).
        if chemin_outil_lecture_exec is not None:
            clause_perimetre += (
                f"\nLe dossier du projet lui-même ({chemin_outil_lecture_exec}) est "
                f"également accessible, en LECTURE ET EXÉCUTION SEULEMENT (import ou "
                f"lancement de son propre code, par exemple via PYTHONPATH) — exporte "
                f"PYTHONDONTWRITEBYTECODE=1 avant toute invocation de Python dans ce "
                f"dossier ; cette passe diagnostique n'écrit de toute façon nulle part.\n"
            )
    else:
        clause_perimetre = ""

    clause_faits = ""
    if isinstance(duree_derniere_tentative, (int, float)) and isinstance(timeout_tentative, (int, float)):
        a_depasse = duree_derniere_tentative >= timeout_tentative
        clause_faits = (
            f"\nFAIT CONNU ET VÉRIFIÉ (ne jamais le contredire) : la dernière "
            f"tentative a duré {duree_derniere_tentative:.0f}s pour un délai "
            f"(TIMEOUT) configuré de {timeout_tentative}s — "
            + ("ce délai A été dépassé.\n" if a_depasse else
               "ce délai n'a PAS été dépassé : n'évoque surtout pas un "
               "dépassement de délai comme cause possible, ce serait faux.\n")
        )

    prompt = f"""Tu es l'agent Linux (CCL) du bridge inter-agents, projet « {CFG.nom} ».
Une tâche (GitHub Issue #{numero}) a échoué de façon répétée et va être confiée à
un humain. NE tente PAS de résoudre la tâche : n'écris aucun fichier, n'exécute
aucune commande modifiant l'état du système ou du dépôt.

Ton unique rôle est un diagnostic RAPIDE et en LECTURE SEULE. À partir du titre,
du corps de la tâche, de la dernière erreur et du FAIT CONNU ci-dessous (s'il est
fourni), liste au plus 5 causes CONCRÈTES — appuyées sur un élément réel que tu as
constaté (titre, corps, dernière erreur, ou lecture effective d'un fichier du
dépôt), jamais une hypothèse générique non vérifiée. N'évoque JAMAIS une piste
contredite par le FAIT CONNU ci-dessous quand il est fourni. Si tu ne trouves
AUCUNE cause concrète et vérifiable, réponds UNIQUEMENT par le mot {_REPONSE_DIAGNOSTIC_VIDE}
(rien d'autre) — une absence de diagnostic est préférable à une cause inventée.

TITRE : {titre}

BODY :
{body}

DERNIÈRE ERREUR : {derniere_erreur}
{clause_faits}{clause_perimetre}
Réponds uniquement par une courte liste à puces (au plus 5 pistes, chacune
appuyée sur un élément concret) des causes les plus probables, sans préambule ni
conclusion, et sans tenter de corriger quoi que ce soit — ou par le seul mot
{_REPONSE_DIAGNOSTIC_VIDE} si tu n'en trouves aucune de concrète et vérifiable."""

    try:
        succes, sortie = lancer_claude(
            numero, titre, body, dry_run=False,
            mode=MODE_LECTURE,
            timeout=CFG.timeout_diagnostic,
            modele=CFG.modele_ccl,
            prompt_perso=prompt,
            perimetre=perimetre,
            cwd=cwd,
        )
    except Exception as e:
        log.warning(f"  Passe diagnostique #{numero} indisponible (exception : {e}).")
        return None

    if succes and sortie.strip():
        sortie_nettoyee = sortie.strip()
        if sortie_nettoyee.upper() == _REPONSE_DIAGNOSTIC_VIDE:
            log.info(f"  Passe diagnostique #{numero} : aucune cause concrète trouvée (réponse {_REPONSE_DIAGNOSTIC_VIDE}) — abandon sans diagnostic, par préférence (issue #777).")
            return None
        return sortie_nettoyee
    log.info(f"  Passe diagnostique #{numero} indisponible (échec/timeout) — abandon sans diagnostic.")
    return None

# ─── Traitement d'une issue ────────────────────────────────────────────────────

# Mémoire des issues en cours de traitement (évite les doublons)
issues_en_cours: set[int] = set()
# Verrou dédié (issue #433) : le pattern check-then-act (contient → ajouter)
# reposait implicitement sur le GIL de CPython plutôt que sur une garantie
# formelle. Chaque opération élémentaire (contient/ajouter/retirer) est
# désormais atomique via ce verrou — sans changer le comportement observable
# (la dédup inter-cycles réelle du mode_write parallélisé reste assurée par
# `_threads_ecriture` + `_verrou_threads_ecriture`, cf. commentaires plus bas).
_verrou_issues_en_cours = threading.Lock()


def _issues_en_cours_contient(numero: int) -> bool:
    with _verrou_issues_en_cours:
        return numero in issues_en_cours


def _issues_en_cours_ajouter(numero: int) -> None:
    with _verrou_issues_en_cours:
        issues_en_cours.add(numero)


def _issues_en_cours_retirer(numero: int) -> None:
    with _verrou_issues_en_cours:
        issues_en_cours.discard(numero)


# Issues mode_write bloquées en 'needs-human' (issue #576) : sous-ensemble de
# `issues_en_cours` qui n'ont PLUS de thread actif (l'échec est définitif,
# `_traiter_issue_synchrone` a déjà retourné) mais doivent malgré tout
# continuer à occuper une place de MAX_WRITE_PARALLELE tant qu'Alain n'a pas
# résolu le label manuellement — sans quoi la limite se dégonflerait toute
# seule dès que le thread en échec se termine. Peuplé UNIQUEMENT aux points
# d'abandon définitif qui peuvent survenir en mode_write (SOUS_DOSSIER refusé,
# abandon après épuisement des tentatives, bootstrap CREATION échoué) ; les
# autres échecs définitifs (garde-fou lecture active, REPO_CIBLE) ne
# concernent jamais le
# mode écriture parallélisé et n'y sont donc jamais ajoutés. Verrou partagé
# avec `issues_en_cours` : mêmes garanties d'atomicité, pas de raison d'en
# introduire un second.
_issues_write_bloquees_needs_human: set[int] = set()


def _issue_write_bloquee_ajouter(numero: int) -> None:
    with _verrou_issues_en_cours:
        _issues_write_bloquees_needs_human.add(numero)


def _issue_write_bloquee_retirer(numero: int) -> None:
    with _verrou_issues_en_cours:
        _issues_write_bloquees_needs_human.discard(numero)


def _nb_issues_write_bloquees() -> int:
    with _verrou_issues_en_cours:
        return len(_issues_write_bloquees_needs_human)


def _reconcilier_issues_en_cours_fermees(issues: list[dict]) -> None:
    """Libère les places occupées par des issues fermées MANUELLEMENT sur
    GitHub pendant qu'elles étaient bloquées en needs-human (issue #576, cas
    3 de la tâche demandée) — le seul cas où le retrait du label ne suffit
    pas à détecter la levée : `lister_issues()` ne renvoie que les issues
    OUVERTES (`--state open`), donc une issue fermée disparaît purement et
    simplement de `issues` sans jamais repasser par la relecture de labels
    faite dans `traiter_issue()` (qui suppose l'issue toujours présente dans
    la liste). Appelée UNE fois par cycle, juste après `lister_issues()`, sur
    la liste fraîche complète.

    Ne touche PAS aux issues avec un thread mode_write encore actif (#337) :
    une fermeture manuelle pendant qu'un thread tourne encore ne doit pas
    interrompre ce thread ni fausser son propre nettoyage en fin de
    traitement — le thread se charge lui-même de sa place le moment venu."""
    numeros_ouverts = {i["number"] for i in issues}
    actifs_threads  = {t["numero"] for t in _threads_ecriture_actifs()}
    with _verrou_issues_en_cours:
        suivies = set(issues_en_cours)
    for numero in suivies:
        if numero in numeros_ouverts or numero in actifs_threads:
            continue
        log.info(
            f"  Issue #{numero} : disparue des issues ouvertes (fermeture manuelle "
            f"probable pendant needs-human) — place libérée (issue #576)."
        )
        _issues_en_cours_retirer(numero)
        _issue_write_bloquee_retirer(numero)


# ─── Parallélisation mode_write via git worktrees (issue #337) ─────────────────
# But : permettre à plusieurs issues mode_write de tourner EN PARALLÈLE, chacune
# dans son propre worktree git (répertoire frère isolé, sur sa propre branche),
# sans conflit d'accès fichier — au lieu du traitement strictement séquentiel
# historique (un seul mode_write à la fois, dans REP_TRAVAIL).
#
# `_threads_ecriture` : liste thread-safe (protégée par `_verrou_threads_ecriture`,
# un `threading.Lock` — SANS RAPPORT avec les verrous FICHIER inter-process de
# #189/#322, cf. `acquerir_verrou`) des tâches mode_write actuellement dispatchées
# dans un thread Python. Chaque entrée : {"numero", "worktree" (None si la tâche
# tourne dans REP_TRAVAIL, cf. décision ci-dessous), "thread"}.
#
# Décision de parallélisation (voir `traiter_issue`, point d'entrée public) :
# à `MAX_WRITE_PARALLELE > 1`, TOUTE tâche mode_write d'un lot — y compris la
# PREMIÈRE — est dispatchée dans un thread ciblant un worktree dédié
# (issue #611 : l'ancienne exception qui ciblait REP_TRAVAIL pour le premier
# slot, `worktree=None`, laissait ce premier slot sans isolation — un
# redémarrage du watcher pendant son exécution tuait le processus CCL et
# laissait du travail inachevé mélangé dans REP_TRAVAIL, cf. relecture_bridge
# #73). `_creer_worktree_avec_retries` tente plusieurs noms alternatifs
# (suffixes `-bis`, `-ter`) avant d'abandonner ; ce n'est qu'en tout dernier
# recours, si AUCUNE tentative n'aboutit, que le thread cible REP_TRAVAIL
# (worktree=None) — repli signalé activement (notify-send + log.warning +
# mention dans le compte-rendu de clôture), pas un chemin normal.
#
# `MAX_WRITE_PARALLELE <= 1` désactive la parallélisation ENTRE tâches
# (aucun thread, une seule tâche mode_write à la fois, traitée directement
# dans le thread principal — comportement séquentiel historique) mais PAS
# l'isolation vis-à-vis de REP_TRAVAIL (issue #577) : la tâche reçoit malgré
# tout un worktree dédié, obtenu via `_creer_worktree_avec_retries` puis
# passé directement à `_traiter_issue_synchrone` sans thread. Alain doit
# pouvoir manipuler REP_TRAVAIL (commit, stash, navigation) à tout moment, y
# compris pendant qu'une unique tâche mode_write est en cours, sans jamais
# entrer en collision avec elle.
_verrou_threads_ecriture = threading.Lock()
_threads_ecriture: list[dict] = []


def _nettoyer_threads_ecriture_termines() -> None:
    """Purge, sous verrou, les entrées dont le thread Python est terminé."""
    with _verrou_threads_ecriture:
        _threads_ecriture[:] = [t for t in _threads_ecriture if t["thread"].is_alive()]


def _threads_ecriture_actifs() -> list[dict]:
    """Instantané des tâches mode_write actuellement en thread, APRÈS purge
    des threads terminés. Best-effort de lecture cohérente : le nettoyage et
    la copie sont deux opérations séparées (léger risque qu'un thread se
    termine entre les deux, sans conséquence — juste une entrée fantôme lue
    une fois, purgée au prochain appel)."""
    _nettoyer_threads_ecriture_termines()
    with _verrou_threads_ecriture:
        return list(_threads_ecriture)


def _nb_threads_ecriture_actifs() -> int:
    return len(_threads_ecriture_actifs())


# ─── Dossier dédié aux worktrees mode_write (issues #740 Linux, #749 Windows) ──
# Jusqu'ici (issue #337), chaque worktree était placé en répertoire FRÈRE de
# REP_TRAVAIL : avec plusieurs projets et des worktrees conservés jusqu'à leur
# fusion manuelle (aucune suppression automatique, voir
# `verifier_accumulation_worktrees` ci-dessus), le dossier parent (le dossier
# personnel d'Alain sous CCL, `C:\CCW` sous CCW) se remplissait de dossiers
# `<projet>-issue<N>` mélangés aux dossiers de projets eux-mêmes, au point de
# devenir illisible.
#
# Nouveau comportement, sur LES DEUX plateformes désormais (garde `os.name`
# dans `_chemin_worktree` ci-dessous pour choisir le bon dossier dédié) : les
# NOUVEAUX worktrees sont créés dans un dossier dédié nommé `worktrees`, créé
# au besoin, avec repli sur l'ancien emplacement frère (signalé par
# `log.warning`, pour qu'aucune issue ne soit bloquée) si ce dossier dédié ne
# peut pas être créé ou n'est pas accessible en écriture — mais l'EMPLACEMENT
# de ce dossier dédié diffère entre les deux plateformes :
# - CCL (Linux) : `DOSSIER_WORKTREES_DEDIE`, constante FIXE (par défaut
#   ~/worktrees, visible dans le gestionnaire de fichiers, pas caché).
#   Variable GLOBALE mutable (comme DOSSIER_VERROUS/DOSSIER_LOGS) plutôt
#   qu'une constante figée : modifiable par les tests, et réglage facile à
#   changer sans toucher au reste du code.
# - CCW (Windows, issue #749) : `_dossier_worktrees_dedie_windows()`,
#   recalculé à CHAQUE appel à partir de `CFG.rep_travail.parent` (le même
#   dossier parent que REP_TRAVAIL, ex. `C:\CCW\worktrees` si REP_TRAVAIL est
#   `C:\CCW\Scrabble`) — JAMAIS à partir du profil utilisateur
#   (`Path.home()`, équivalent `%USERPROFILE%`) : les services CCW tournent
#   sous NSSM, éventuellement sous un compte distinct de l'utilisateur
#   interactif, dont le profil n'a aucun rapport avec l'installation. Une
#   fonction plutôt qu'une constante globale : contrairement à CCL, cet
#   emplacement dépend de CFG (donc du projet courant), qui peut changer
#   d'un appel à l'autre dans les tests.
#
# Dans les deux cas, PAS un champ de configs/*.conf (ces fichiers restent
# hors de portée des issues, cf. garde-fou configs).
#
# Les worktrees déjà existants à l'ancien emplacement (frère du projet) ne
# sont PAS migrés, sur aucune des deux plateformes : `_trouver_worktree_reutilisable`
# les retrouve toujours, car il interroge `git worktree list` (indépendant de
# l'emplacement), jamais un chemin calculé. Le nettoyage manuel reste
# inchangé (WORKTREES.md).
NOM_DOSSIER_WORKTREES_DEDIE = "worktrees"
DOSSIER_WORKTREES_DEDIE = Path.home() / NOM_DOSSIER_WORKTREES_DEDIE  # CCL uniquement, cf. commentaire ci-dessus


def _dossier_worktrees_dedie_windows() -> Path:
    """Dossier dédié aux worktrees mode_write sous CCW (issue #749) : le
    dossier `worktrees`, dans le MÊME dossier parent que REP_TRAVAIL (ex.
    `C:\\CCW\\worktrees` si REP_TRAVAIL est `C:\\CCW\\Scrabble`) — jamais à
    partir du profil utilisateur, voir le commentaire au-dessus de
    `DOSSIER_WORKTREES_DEDIE`. Recalculé à chaque appel (dépend de
    `CFG.rep_travail`, pas une constante figée au chargement du module)."""
    return CFG.rep_travail.parent / NOM_DOSSIER_WORKTREES_DEDIE


def _chemin_worktree(numero: int, suffixe: str = "") -> Path:
    """Chemin du worktree d'une issue mode_write (issue #337), nommé d'après
    le NOM du projet (CFG.nom, pas le nom du dossier REP_TRAVAIL — ce sont
    deux choses potentiellement différentes) : `<CFG.nom>-issue<numero>`.

    Emplacement (issues #740 CCL, #749 CCW) : un dossier dédié `worktrees`,
    créé au besoin — sous CCL (Linux) `DOSSIER_WORKTREES_DEDIE` (fixe, par
    défaut ~/worktrees) ; sous CCW (Windows, `os.name == "nt"`)
    `_dossier_worktrees_dedie_windows()` (dérivé du dossier parent de
    REP_TRAVAIL). Dans les deux cas, repli sur l'ancien emplacement frère de
    REP_TRAVAIL si ce dossier dédié ne peut pas être créé ou n'est pas
    accessible en écriture, signalé par `log.warning`, pour qu'aucune issue
    ne soit bloquée.

    `suffixe` (issue #611) : `-bis`/`-ter`, utilisé par
    `_creer_worktree_avec_retries` pour les tentatives alternatives quand le
    chemin/la branche standard est déjà pris (reliquat non nettoyé)."""
    nom = f"{CFG.nom}-issue{numero}{suffixe}"
    chemin_frere = CFG.rep_travail.parent / nom
    dossier_dedie = _dossier_worktrees_dedie_windows() if os.name == "nt" else DOSSIER_WORKTREES_DEDIE
    try:
        dossier_dedie.mkdir(parents=True, exist_ok=True)
        if not os.access(dossier_dedie, os.W_OK | os.X_OK):
            raise OSError(f"{dossier_dedie} non accessible en écriture")
    except OSError as e:
        log.warning(
            f"  Worktree #{numero}{suffixe} : dossier dédié {dossier_dedie} "
            f"indisponible ({e}) — repli sur l'ancien emplacement {chemin_frere} "
            f"(frère de REP_TRAVAIL, issues #740/#749)."
        )
        return chemin_frere
    return dossier_dedie / nom


def _branche_worktree(numero: int, suffixe: str = "") -> str:
    return f"worktree-issue-{numero}{suffixe}"


def _creer_worktree(numero: int, suffixe: str = "") -> tuple[Path | None, str | None]:
    """Crée le worktree git dédié à l'issue mode_write `numero` (issue #337) :
    `git -C <REP_TRAVAIL> worktree add <chemin> -b worktree-issue-<numero>`.
    `suffixe` (issue #611) : voir `_chemin_worktree` — nom alternatif tenté
    par `_creer_worktree_avec_retries`, qui est l'appelant normal côté
    `traiter_issue` (cette fonction reste appelable directement, suffixe="",
    pour les tests et cas d'appel unique).

    Garde-fous (échec propre, jamais d'exception propagée) : chemin déjà
    existant (vérifié AVANT l'appel git, évite une tentative vouée à
    l'échec), ou `git worktree add` en échec pour toute autre raison (branche
    déjà existante, etc.) — dans les deux cas, retourne (None, ...) et
    journalise ; l'appelant retombe alors sur le traitement séquentiel dans
    REP_TRAVAIL.

    Retourne un tuple `(chemin, raison_deja_pris)`. `raison_deja_pris`
    (issue #589) est une description courte, destinée au compte-rendu de
    clôture de l'issue, UNIQUEMENT quand l'échec est attribuable à un chemin
    ou une branche déjà pris (typiquement : un worktree laissé par une
    tentative précédente non nettoyée) — None dans tous les autres cas
    (succès, ou échec pour une raison différente que l'on ne veut pas
    présumer être un repli notable).

    Les deux vérifications « déjà pris » (chemin, branche) sont faites AVANT
    l'appel à `git worktree add`, plutôt qu'en essayant de reconnaître la
    cause dans le message d'erreur de `git` en cas d'échec : ce message est
    localisé (dépend de la langue du système), une détection par mots-clés y
    serait donc muette sur une machine non-anglophone (issue #589)."""
    chemin = _chemin_worktree(numero, suffixe)
    branche = _branche_worktree(numero, suffixe)
    if chemin.exists():
        raison = f"chemin {chemin} déjà pris par un worktree existant"
        log.warning(
            f"  Worktree #{numero}{suffixe} : {raison} "
            f"(issue #589 : probable reliquat d'une tentative précédente non "
            f"nettoyée — nettoyage TOUJOURS manuel, cf. WORKTREES.md)."
        )
        return None, raison
    verif_branche = subprocess.run(
        ["git", "-C", str(CFG.rep_travail), "rev-parse", "--verify", "--quiet", f"refs/heads/{branche}"],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=15,
    )
    if verif_branche.returncode == 0:
        raison = f"branche '{branche}' déjà prise (chemin {chemin} libre, mais branche existante)"
        log.warning(
            f"  Worktree #{numero}{suffixe} : {raison} "
            f"(issue #589 : probable reliquat d'une tentative précédente non "
            f"nettoyée — nettoyage TOUJOURS manuel, cf. WORKTREES.md)."
        )
        return None, raison
    try:
        res = subprocess.run(
            ["git", "-C", str(CFG.rep_travail), "worktree", "add", str(chemin), "-b", branche],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60,
        )
    except (OSError, subprocess.SubprocessError) as e:
        log.warning(f"  Worktree #{numero}{suffixe} : exception à la création ({e}).")
        return None, None
    if res.returncode != 0:
        # Erreur git générique (chemin et branche libres au moment des
        # vérifications ci-dessus, mais `git worktree add` a quand même
        # échoué) — pas de raison_deja_pris : distinct du cas #589.
        log.warning(
            f"  Worktree #{numero}{suffixe} : échec de création — {res.stderr.strip()}."
        )
        return None, None
    log.info(f"  Worktree #{numero}{suffixe} créé : {chemin} (branche {branche}).")
    return chemin, None


def _creer_worktree_avec_retries(numero: int) -> tuple[Path | None, str | None]:
    """Enveloppe `_creer_worktree` avec plusieurs tentatives sous noms
    alternatifs (issue #611) : couvre le cas le plus fréquent d'échec — un
    worktree orphelin non nettoyé qui occupe déjà le chemin/la branche
    standard — sans jamais introduire de worktree permanent partagé.

    Tentatives : `""` (nom standard `<projet>-issue<numero>`), puis `-bis`,
    puis `-ter`, dans cet ordre, MAIS seulement tant que l'échec précédent est
    attribuable à un chemin/branche déjà pris (`raison` renseignée) — une
    erreur git générique (raison=None) n'a aucune chance d'être résolue par un
    simple changement de nom, retenter serait donc inutile : on s'arrête
    immédiatement dans ce cas.

    Retourne `(chemin, None)` dès la première réussite, ou `(None, raison)`
    (raison de la DERNIÈRE tentative) si toutes échouent — charge à
    l'appelant de décider du repli (REP_TRAVAIL en tout dernier recours,
    signalé activement)."""
    raison = None
    for suffixe in ("", "-bis", "-ter"):
        chemin, raison = _creer_worktree(numero, suffixe)
        if chemin is not None:
            return chemin, None
        if raison is None:
            break
    return None, raison


def _worktree_en_cours_de_traitement(chemin: Path) -> bool:
    """Un traitement est-il actuellement en cours sur ce worktree ? Vérifié
    via le verrou inter-process (#189/#322) posé sur ce chemin par
    `acquerir_verrou` — même mécanisme qui protège tout traitement mode_write
    contre une collision avec un autre process. Condition de réutilisation
    (issue #725) : un worktree par ailleurs valide ne doit jamais être repris
    s'il est encore occupé — cas extrême, le thread Python de CE process est
    déjà écarté plus haut dans `traiter_issue` avant d'atteindre ce point."""
    verrou = _chemin_verrou(chemin)
    if not verrou.exists():
        return False
    return _pid_vivant(_lire_pid_verrou(verrou))


def _horodatage_dernier_commit(chemin: Path) -> float:
    """Horodatage epoch (secondes) du dernier commit HEAD du worktree
    `chemin` — sert à départager plusieurs worktrees hérités pour la même
    issue (cas standard + `-bis` laissés par des tentatives antérieures à ce
    correctif, issue #725) : le plus récemment modifié est repris. Retourne
    0.0 si indéterminable (dossier absent, pas un dépôt, erreur git) — place
    ce candidat en dernier plutôt que de faire échouer la sélection."""
    try:
        res = subprocess.run(
            ["git", "-C", str(chemin), "log", "-1", "--format=%ct"],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=15,
        )
    except (OSError, subprocess.SubprocessError):
        return 0.0
    if res.returncode != 0 or not res.stdout.strip():
        return 0.0
    try:
        return float(res.stdout.strip())
    except ValueError:
        return 0.0


def _candidats_worktree_issue(cfg, numero: int) -> list[tuple[Path, str]]:
    """Candidats de worktree (chemin, branche) pour l'issue mode_write
    `numero` du projet `cfg`, identifiés par `git worktree list` (jamais par
    un chemin calculé, cf. commentaire plus haut sur `_chemin_worktree`) :
    nom `<cfg.nom>-issue<numero>` ou ses suffixes historiques `-bis`/`-ter`
    (issue #611), avec la branche attendue pour ce suffixe.

    Factorisé hors de `_trouver_worktree_reutilisable` (issue #887, bouton
    « Avancement ») : cette fonction ne fait QUE l'identification — aucun
    filtre « pas en cours de traitement », à la différence de l'appelant
    historique ci-dessous. Un appelant qui veut la lecture seule d'une
    issue ACTUELLEMENT en cours (donc verrouillée) doit pouvoir trouver son
    worktree quand même — voir `_trouver_worktree_pour_issue`."""
    prefixe = f"{cfg.nom}-issue{numero}"
    candidats: list[tuple[Path, str]] = []
    for w in _lister_worktrees_secondaires(cfg.rep_travail):
        chemin_str = w.get("chemin") or ""
        nom = Path(chemin_str).name
        if nom == prefixe:
            suffixe = ""
        elif nom in (prefixe + "-bis", prefixe + "-ter"):
            suffixe = nom[len(prefixe):]
        else:
            continue
        branche = w.get("branche", "")
        if branche != _branche_worktree(numero, suffixe):
            continue
        chemin = Path(chemin_str)
        if not chemin.is_dir():
            continue
        candidats.append((chemin, branche))
    return candidats


def _meilleur_candidat_worktree(candidats: list[tuple[Path, str]]) -> tuple[Path, str] | None:
    """Départage plusieurs candidats de worktree pour la même issue (cas
    hérité uniquement : standard + `-bis`/`-ter`, issue #611/#725) — le plus
    récemment modifié (dernier commit) est choisi. None si `candidats` est
    vide."""
    if not candidats:
        return None
    if len(candidats) == 1:
        return candidats[0]
    return max(candidats, key=lambda c: _horodatage_dernier_commit(c[0]))


def _trouver_worktree_reutilisable(numero: int) -> tuple[Path, str] | None:
    """Cherche un worktree déjà existant, valide et disponible pour l'issue
    mode_write `numero` (issue #725) — relance qui doit reprendre le travail
    déjà fait plutôt que de créer un nouveau `-bis` vierge basé sur master.

    Conditions de réutilisation (toutes requises) : le dossier existe, il
    est bien enregistré comme worktree de `CFG.rep_travail` (via `git
    worktree list`, pas seulement un dossier du même nom laissé par autre
    chose), sa branche correspond au nom attendu pour ce numéro, et aucun
    traitement de cette issue n'est actuellement en cours dessus
    (`_worktree_en_cours_de_traitement`).

    Couvre aussi bien le nom standard (`<projet>-issue<numero>`) que les
    suffixes historiques `-bis`/`-ter` (issue #611, antérieurs à ce
    correctif) : si plusieurs worktrees valides existent pour la même issue
    — cas hérité uniquement, ce correctif n'en produit plus qu'un par issue
    — le plus récemment modifié (dernier commit) est choisi.

    Retourne `(chemin, branche)`, ou None si aucun candidat valide et
    disponible n'est trouvé — l'appelant retombe alors sur le chemin
    historique (`_creer_worktree_avec_retries` : nom standard, puis -bis,
    puis -ter)."""
    candidats = [c for c in _candidats_worktree_issue(CFG, numero)
                 if not _worktree_en_cours_de_traitement(c[0])]
    return _meilleur_candidat_worktree(candidats)


def _trouver_worktree_pour_issue(cfg, numero: int) -> tuple[Path, str] | None:
    """Localise (chemin, branche) le worktree d'une issue mode_write
    `numero` du projet `cfg` — MÊME mécanisme d'identification que
    `_trouver_worktree_reutilisable` ci-dessus (issue #725 : `git worktree
    list`, nom + branche attendus), mais SANS son filtre « pas en cours de
    traitement » : destiné au bouton « Avancement » (issue #887), qui doit
    justement retrouver le worktree d'une issue ACTUELLEMENT en cours
    (donc verrouillée) pour le lire — jamais pour le reprendre.

    Lecture seule par construction : ne fait qu'interroger `git worktree
    list` (via `_candidats_worktree_issue`), n'exécute aucune commande git
    qui modifie quoi que ce soit, ne prend aucun verrou. Retourne None si
    aucun candidat (worktree absent, jamais créé, ou déjà nettoyé)."""
    return _meilleur_candidat_worktree(_candidats_worktree_issue(cfg, numero))


def _commits_ecart_depuis_creation(branche: str) -> int:
    """Nombre de commits dont `CFG.rep_travail` (typiquement master) a
    avancé depuis la création de `branche` — commits accessibles depuis son
    HEAD mais pas depuis `branche` (issue #725). Sert UNIQUEMENT à signaler
    l'écart (journal + compte-rendu de clôture) : jamais de rebase/merge
    automatique du worktree repris (intention #725 — le merge manuel se fait
    en connaissance de cause). Retourne 0 si indéterminable (branche absente,
    erreur git), traité comme « aucun écart détecté », jamais comme une
    erreur bloquante."""
    try:
        res = subprocess.run(
            ["git", "-C", str(CFG.rep_travail), "rev-list", "--count", f"{branche}..HEAD"],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=15,
        )
    except (OSError, subprocess.SubprocessError):
        return 0
    if res.returncode != 0:
        return 0
    try:
        return int(res.stdout.strip())
    except ValueError:
        return 0


@dataclass
class WorktreeResolu:
    """Résultat de `_preparer_worktree_ecriture` (issue #725) : soit un
    worktree REPRIS d'une tentative précédente de cette même issue (relance),
    soit un worktree neuf créé par le chemin historique
    (`_creer_worktree_avec_retries`), soit aucun — toutes les tentatives de
    création ont échoué, repli en tout dernier recours sur REP_TRAVAIL,
    `raison_deja_pris` renseignée (issue #611)."""
    chemin: Path | None
    raison_deja_pris: str | None
    worktree_repris: bool
    commits_ecart: int
    avertissement_worktree_repris: str


def _preparer_worktree_ecriture(numero: int) -> WorktreeResolu:
    """Point d'entrée unique de préparation du worktree d'une issue
    mode_write (issue #725) : reprend tel quel (commits et éventuelles
    modifications non commitées compris) un worktree déjà existant pour
    CETTE MÊME issue si les conditions de réutilisation sont réunies (voir
    `_trouver_worktree_reutilisable`), au lieu de créer systématiquement un
    nouveau `-bis` vierge basé sur master — cause du problème constaté sur
    Rummikub #146 (travail déjà fait abandonné à chaque relance, timeouts
    répétés, accumulation de worktrees).

    Un numéro d'issue étant unique, un worktree valide trouvé pour ce numéro
    appartient forcément à CETTE issue — aucune ambiguïté possible avec une
    autre tâche.

    Dans tous les autres cas (aucun worktree existant pour cette issue,
    dossier présent mais non enregistré comme worktree, branche absente, ou
    worktree trouvé mais actuellement verrouillé par un autre traitement) :
    comportement historique inchangé, repli sur `_creer_worktree_avec_retries`
    (nom standard, puis -bis, puis -ter, issue #611).

    Base jamais rebasée automatiquement sur master (choix assumé, cf.
    intention #725) : si master a avancé depuis la création du worktree
    repris, l'écart est journalisé ici (une ligne) et exposé via
    `avertissement_worktree_repris`, destiné au compte-rendu de clôture — le
    merge manuel se fait ensuite en connaissance de cause."""
    trouve = _trouver_worktree_reutilisable(numero)
    if trouve is None:
        chemin, raison = _creer_worktree_avec_retries(numero)
        return WorktreeResolu(chemin, raison, False, 0, "")

    chemin, branche = trouve
    ecart = _commits_ecart_depuis_creation(branche)
    if ecart:
        log.info(
            f"  Issue #{numero} : worktree repris {chemin} (branche {branche}, "
            f"issue #725) — master a avancé de {ecart} commit(s) depuis sa "
            f"création, aucun rebase automatique, merge manuel à faire en "
            f"connaissance de cause."
        )
        avertissement = (
            f"ℹ️ Worktree repris d'une tentative précédente de cette même "
            f"issue (relance, issue #725) — `master` a avancé de {ecart} "
            f"commit(s) depuis sa création ; aucun rebase automatique (choix "
            f"assumé), merge manuel à faire en connaissance de cause.\n\n"
        )
    else:
        log.info(
            f"  Issue #{numero} : worktree repris {chemin} (branche {branche}, "
            f"issue #725)."
        )
        avertissement = (
            f"ℹ️ Worktree repris d'une tentative précédente de cette même "
            f"issue (relance, issue #725).\n\n"
        )
    return WorktreeResolu(chemin, None, True, ecart, avertissement)


def _signaler_repli_worktree_echoue(numero: int, raison: str | None) -> None:
    """Signalement actif (issue #611) du repli en tout dernier recours dans
    REP_TRAVAIL, quand `_creer_worktree_avec_retries` a épuisé toutes ses
    tentatives pour l'issue mode_write `numero`. Le repli lui-même n'est PAS
    modifié par cette fonction (toujours propre, jamais d'exception) — appelée
    par `traiter_issue` juste avant de l'effectuer, sur trois canaux :
    notify-send immédiat (bulle bureau Linux, instantané et visible si Alain
    est présent), un log.warning explicite avec le chemin, et une mention
    dans le compte-rendu de clôture de l'issue (assurée séparément par l'appelant, via
    `echec_worktree_deja_pris` transmis à `_traiter_issue_synchrone` —
    mécanisme déjà en place depuis #589)."""
    log.warning(
        f"  Issue #{numero} : AUCUNE tentative de création de worktree n'a abouti "
        f"({raison}) — repli en tout dernier recours dans REP_TRAVAIL "
        f"({CFG.rep_travail}), issue #611."
    )
    notifier_bureau(
        f"Bridge {CFG.nom} — repli worktree #{numero}",
        f"Toutes les tentatives de création de worktree ont échoué pour l'issue #{numero} "
        f"({raison}) — traitement en dernier recours dans REP_TRAVAIL ({CFG.rep_travail}).",
        urgence="critical",
    )


def _chemin_verrou(rep_travail: Path) -> Path:
    """Chemin du fichier de verrou associé à un répertoire de travail donné.

    La clé est le chemin RÉSOLU du rep_travail : deux instances de watcher visant
    le même dossier (même via deux .conf différents, ou une relance) obtiennent
    le MÊME verrou, donc s'excluent mutuellement. Le nom garde un préfixe lisible
    (basename du dossier) suivi d'une empreinte du chemin complet pour rester
    unique et débuggable. Le fichier vit sous DOSSIER_VERROUS (logs/, gitignoré),
    jamais dans rep_travail (cf. commentaire de DOSSIER_VERROUS)."""
    resolu = rep_travail.expanduser().resolve()
    empreinte = hashlib.sha1(str(resolu).encode("utf-8")).hexdigest()[:12]
    return DOSSIER_VERROUS / f"{resolu.name or 'racine'}-{empreinte}.lock"


def _lire_pgid_verrou(verrou: Path) -> int | None:
    """Lit le champ `claude_pgid=<n>` du fichier verrou (issue #322), s'il est
    présent. Retourne None si absent — ancien format, ou verrou posé mais
    claude pas encore lancé au moment où le watcher précédent est mort — ou si
    la lecture échoue. Dans tous ces cas, l'appelant doit se comporter comme
    avant cette issue : reprendre le verrou sans tenter de tuer personne."""
    try:
        contenu = verrou.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    trouve = re.search(r"claude_pgid=(\d+)", contenu)
    if not trouve:
        return None
    try:
        return int(trouve.group(1))
    except ValueError:
        return None


def _maj_verrou_pgid(verrou: Path, pgid: int) -> None:
    """Complète le fichier verrou avec le PGID du claude tout juste lancé
    (issue #322), appelée juste après un Popen réussi — POSIX, pgid == pid du
    claude grâce à start_new_session, voir lancer_claude. Nécessaire car le
    verrou est posé par acquerir_verrou AVANT le lancement de claude (voir
    traiter_issue) : le pgid n'est donc pas encore connu à la pose. Préserve
    les champs existants (pid=.../projet=.../rep=...) et ajoute
    `claude_pgid=<n>` en conservant le format clé=valeur.

    Best-effort pur : ne doit jamais faire échouer lancer_claude ni le
    traitement de l'issue — une erreur ici laisse simplement le verrou sans
    pgid, traité comme l'ancien format par _lire_pgid_verrou."""
    try:
        contenu = verrou.read_text(encoding="utf-8", errors="replace").rstrip("\n")
        verrou.write_text(f"{contenu} claude_pgid={pgid}\n", encoding="utf-8")
    except OSError as e:
        log.warning(f"Mise à jour du verrou {verrou} avec le pgid claude ({pgid}) impossible : {e}")


def _lire_pid_verrou(verrou: Path) -> int | None:
    """Lit le champ `pid=<n>` du fichier verrou — le PID du watcher qui l'a
    posé (voir acquerir_verrou), écrit inconditionnellement dès la création du
    verrou, contrairement à `claude_pgid` qui n'arrive qu'après le Popen
    (voir _maj_verrou_pgid). Retourne None si absent ou lecture impossible."""
    try:
        contenu = verrou.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    trouve = re.search(r"pid=(\d+)", contenu)
    if not trouve:
        return None
    try:
        return int(trouve.group(1))
    except ValueError:
        return None


def _etat_processus_linux(pid: int) -> str | None:
    """Lit le 3ᵉ champ (état) de /proc/<pid>/stat — 'Z' pour un zombie (issue
    #748). None si /proc est absent (autre OS POSIX, ex. macOS) ou si la
    lecture échoue pour toute autre raison (process disparu entre temps,
    permissions...) : l'appelant doit alors retomber sur le comportement par
    défaut de _pid_vivant, inchangé.

    Le 2ᵉ champ (comm, nom de l'exécutable entre parenthèses) peut contenir
    n'importe quel caractère, y compris parenthèses ou espaces — on repère la
    DERNIÈRE ')' de la ligne plutôt que de découper naïvement sur l'espace."""
    try:
        contenu = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    fin_comm = contenu.rfind(")")
    if fin_comm == -1:
        return None
    champs = contenu[fin_comm + 1:].split()
    return champs[0] if champs else None


def _pid_vivant(pid: int | None) -> bool:
    """Sonde best-effort et cross-plateforme (issue #584) : `pid` désigne-t-il
    encore un process vivant ? Pure lecture, ne tue ni ne modifie rien.
    POSIX : os.kill(pid, 0). Windows : OpenProcess en droits minimaux (mêmes
    constantes que _assigner_job_windows, adaptées en lecture seule).

    Asymétrie volontaire, cruciale pour l'usage qu'en fait acquerir_verrou :
    PID introuvable ⇒ False, fait certain (aucun faux négatif possible — un
    PID qui n'existe plus n'existe plus). PID trouvé vivant, sonde en échec,
    ou plateforme non gérée ⇒ True par prudence : un PID mort peut avoir été
    RECYCLÉ par l'OS pour un process totalement différent (surtout après un
    temps long ou un redémarrage), donc « vivant » ne prouve jamais qu'il
    s'agit encore du MÊME process — dans le doute, l'appelant doit retomber
    sur le filet de sécurité existant (verrou encore considéré actif), jamais
    conclure à tort qu'il est orphelin.

    Exception à cette prudence, elle aussi un FAIT CERTAIN (issue #748) : sous
    Linux, os.kill(pid, 0) réussit pour un process ZOMBIE (entrée encore
    présente dans la table des process tant que le parent ne l'a pas réapé)
    — or un zombie n'exécute plus rien, exactement comme un PID absent. Vécu
    sur Scrabble #452 : un watcher tué devenu zombie restait considéré
    « vivant », bloquant indéfiniment la suppression du verrou côté
    interrompre_linux (app/interruption.py) et le comptage « en cours » du
    panneau Infrastructure (taches_en_cours ci-dessous). Repli sur le
    comportement ci-dessus si /proc est absent ou la lecture échoue — jamais
    de faux zombie faute de pouvoir le confirmer.

    Même exception côté Windows, FAIT CERTAIN équivalent (issue #886, voir
    _etat_processus_windows ci-dessous) : la seule réussite d'OpenProcess ne
    prouve que l'existence de l'OBJET process dans le noyau, laquelle peut
    survivre à la terminaison réelle tant qu'un AUTRE handle le référence
    encore (son parent par exemple) — l'équivalent Windows du zombie Linux
    ci-dessus. Le code de sortie (GetExitCodeProcess), lui, n'est posé par le
    noyau qu'au moment précis où le process termine — on s'y fie désormais
    avant de conclure « vivant »."""
    if not pid or pid <= 0:
        return False
    try:
        if os.name == "nt":
            vivant, _code_lu = _etat_processus_windows(pid)
            return vivant
        os.kill(pid, 0)
        if _etat_processus_linux(pid) == "Z":
            return False
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except Exception:
        return True


def _etat_processus_windows(pid: int) -> tuple[bool, bool]:
    """Windows uniquement (issue #886) : sonde `pid` via OpenProcess puis lit
    son code de sortie réel (GetExitCodeProcess). Renvoie (vivant, code_lu).

    FAITS CERTAINS (dans l'ordre où ils sont établis) :
    - OpenProcess échoue (handle nul) ⇒ (False, True) : process introuvable,
      comportement INCHANGÉ depuis #584.
    - OpenProcess réussit ET GetExitCodeProcess lit un code ⇒ code_lu=True.
      Le code vaut STILL_ACTIVE (259, winbase.h) ⇒ (True, True) : le process
      n'a pas encore appelé ExitProcess, vivant au sens plein. Toute AUTRE
      valeur ⇒ (False, True) : le process a bel et bien terminé — fait établi
      indépendamment du nombre de handles qui référencent encore son objet
      noyau (à la différence de la seule réussite d'OpenProcess, qui ne
      prouve que l'existence de cet objet, pas l'exécution — voir la
      docstring de _pid_vivant). C'est la correction centrale de l'issue
      #886 : avant elle, un watcher Windows affichait « process encore
      vivant » pour un process déjà terminé mais dont l'objet noyau restait
      référencé (par ex. le handle du subprocess.Popen qui l'a lancé, encore
      ouvert côté watcher au moment du sondage).

    SUPPOSITION (pas un fait lu dans ce code, mais documentée séparément pour
    rester honnête sur ce qui reste incertain) : rien dans ce module ne
    permet d'affirmer QUI tient ce handle superflu dans un incident donné
    (le parent via subprocess.Popen, un antivirus, l'OS pendant la fenêtre
    asynchrone de TerminateProcess/TerminateJobObject...) — seul le FAIT que
    le code de sortie est désormais lisible malgré cette incertitude compte
    ici.

    - OpenProcess réussit mais GetExitCodeProcess échoue (cas non observé en
      pratique, prévu par prudence) ⇒ (True, False) : AUCUN fait établi,
      repli sur la réponse prudente historique (asymétrie documentée sur
      _pid_vivant — jamais conclure à tort qu'un PID recyclé est mort).

    `code_lu` permet à l'appelant (voir app.interruption._arreter_arbre_
    windows) de distinguer dans son message d'échec un « vivant confirmé par
    le code de sortie » d'un « vivant faute de mieux », pour qu'un faux échec
    reste reconnaissable (issue #886, point 5)."""
    handle = ctypes.windll.kernel32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        return False, True
    try:
        code = ctypes.wintypes.DWORD(0)
        if ctypes.windll.kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
            return (code.value == _STILL_ACTIVE), True
        return True, False
    finally:
        ctypes.windll.kernel32.CloseHandle(handle)


def _attendre_signal_windows(pid: int, delai_ms: int) -> None:
    """Windows uniquement (issue #886, point 4) : attend jusqu'à `delai_ms`
    millisecondes que `pid` signale sa terminaison (WaitForSingleObject),
    plutôt qu'un simple time.sleep suivi d'un nouveau sondage à l'itération
    suivante de la boucle d'attente (app.interruption._arreter_arbre_windows).

    Choix (point 4 de l'issue) : WaitForSingleObject réveille l'appelant DÈS
    que le noyau pose l'état « signalé » du process — exactement au moment où
    ExitProcess s'exécute, un fait aussi certain que le code de sortie lu par
    _etat_processus_windows (et pour la même raison : indépendant du nombre
    de handles qui référencent encore l'objet). Utilisé ici en complément du
    sondage, PAS en remplacement : cette fonction ne renvoie qu'un simple
    réveil anticipé (aucun verdict), le verdict réel reste tranché par
    _etat_processus_windows au tour de boucle suivant — bénéfice en
    pratique : détecter une terminaison survenue après seulement quelques ms
    sans attendre la granularité fixe du sondage précédent (50ms).

    Best-effort, ne lève jamais : si le handle (ouvert avec SYNCHRONIZE, en
    plus des droits de _etat_processus_windows) ne peut être obtenu, retombe
    sur un simple sommeil — le sondage habituel tranchera comme avant cette
    issue."""
    handle = ctypes.windll.kernel32.OpenProcess(
        _PROCESS_QUERY_LIMITED_INFORMATION | _SYNCHRONIZE, False, pid)
    if not handle:
        time.sleep(delai_ms / 1000)
        return
    try:
        ctypes.windll.kernel32.WaitForSingleObject(handle, delai_ms)
    finally:
        ctypes.windll.kernel32.CloseHandle(handle)


def _nettoyer_orphelin_verrou_perime(verrou: Path) -> None:
    """Best-effort (issue #322) — au moment précis où acquerir_verrou reprend un
    verrou PÉRIMÉ, tue l'éventuel claude orphelin encore attaché à ce verrou
    AVANT de le libérer.

    Contexte : un verrou périmé signale un watcher mort BRUTALEMENT (kill -9,
    coupure de courant, plantage Python non capturé) pendant qu'un claude
    tournait — aucun `finally` n'a pu s'exécuter, ni _nettoyer_arbre_claude ni
    liberer_verrou. Sans ce nettoyage, reprendre le verrou lancerait un
    nouveau claude dans le même rep_travail pendant que l'orphelin y écrit
    encore : conflit de fichiers possible — le périmètre empêche de SORTIR du
    dossier, pas deux process d'y entrer en collision.

    Garde-fou anti-reboot (impératif) : après un redémarrage, les PID/pgid
    sont réattribués — le pgid stocké pourrait désigner un process totalement
    différent. On ne tue JAMAIS sur la seule foi du pgid stocké : il faut en
    plus qu'un process de ce pgid existe ENCORE (_lister_processus_pgid) et
    que sa ligne de commande contienne le nom de l'agent configuré (CFG.agent,
    "claude" par défaut, issue #759 — jamais déduit du nom du projet ni d'une
    autre clé) — identifier par ce que le process EST, jamais tuer aveuglément,
    même esprit que _nettoyer_arbre_claude (#247 point 4). Si l'une des
    conditions manque (pas de pgid stocké, process disparu, ou pas le bon
    agent), rien n'est tué et le verrou est repris normalement, comme avant
    cette issue.

    POSIX uniquement : os.killpg n'existe pas sous Windows (objet Job, pas de
    pgid — la question ne se pose pas dans les mêmes termes). L'appelant ne
    doit invoquer cette fonction que sous POSIX (garde os.name).

    Enveloppée dans un garde-fou total : _lister_processus_pgid peut lever une
    OSError, os.killpg une PermissionError — aucune ne doit remonter et faire
    échouer l'acquisition du verrou ni le traitement de l'issue."""
    try:
        pgid = _lire_pgid_verrou(verrou)
        if pgid is None:
            return
        processus = _lister_processus_pgid(pgid)
        nom_agent = AGENTS_CONNUS[CFG.agent]["binaire"].lower()
        processus_agent = [(pid, cmdline) for pid, cmdline in processus if nom_agent in cmdline.lower()]
        if not processus_agent:
            return   # pgid mort ou recyclé (reboot), ou vivant mais pas le bon agent : on ne touche à rien
        for pid_orphelin, cmdline in processus_agent:
            log.warning(
                f"Orphelin d'un watcher mort brutalement, nettoyé à la reprise "
                f"du verrou périmé {verrou} : PID {pid_orphelin} (pgid {pgid}) — {cmdline}"
            )
        try:
            os.killpg(pgid, signal.SIGKILL)
        except ProcessLookupError:
            return  # déjà mort entre l'énumération et le kill : rien à faire
        except PermissionError as e:
            log.warning(f"os.killpg refusé pour l'orphelin du verrou périmé {verrou} (pgid {pgid}) : {e}")
            return
        fin = time.monotonic() + 5
        while time.monotonic() < fin and _lister_processus_pgid(pgid):
            time.sleep(0.1)
    except Exception as e:
        log.warning(
            f"Nettoyage de l'orphelin du verrou périmé {verrou} a levé une "
            f"exception inattendue et a été abandonné : {e}"
        )


def acquerir_verrou(rep_travail: Path, timeout_projet: int, mode: str = "",
                     numero: int | None = None) -> Path | None:
    """Tente de poser un verrou exclusif sur `rep_travail`. Retourne le chemin du
    verrou si acquis, ou None si un AUTRE traitement le détient déjà (verrou
    vivant) — l'appelant doit alors s'abstenir de lancer claude.

    `mode` (issue #609) : consigné dans le verrou (champ `mode=`) en plus de
    `pid=`/`projet=`/`rep=` — permet à taches_en_cours() ci-dessous, et donc à
    new_issue.py (process séparé, qui n'a pas accès à `issues_en_cours` en
    mémoire), de savoir si la tâche en cours pour un projet est un mode_write
    tournant directement dans REP_TRAVAIL plutôt que dans un worktree isolé
    (repli #589) — l'information que new_issue.py doit signaler visiblement.

    `numero` (issue #946) : numéro de l'issue réellement en cours de
    traitement, consigné dans le champ `numero=`, placé comme `mode=`/
    `projet=`/`pid=` AVANT `rep=` — jamais après — pour ne jamais dépendre du
    contenu de `rep=`, seul champ dont la valeur (un chemin) peut contenir un
    espace (voir plus bas). None (appelant qui ne connaît pas de numéro,
    notamment les anciens appels directs des tests) ⇒ champ écrit vide
    (`numero=`), relu comme numéro inconnu par taches_en_cours ci-dessous —
    même traitement qu'un verrou ancien, posé avant cette issue, qui n'a pas
    du tout ce champ.

    Un verrou plus vieux que la durée de traitement plausible d'une issue est
    considéré comme PÉRIMÉ (orphelin d'un watcher tué sans passer par le finally)
    et repris. La borne tient compte des tentatives multiples : au pire un
    traitement légitime dure max_essais × (timeout + pause) ; au-delà (+ marge),
    plus aucun claude légitime ne tourne.

    Filet complémentaire (issue #584) : un verrou encore JEUNE au sens de cette
    péremption par ancienneté peut malgré tout être orphelin — watcher tué
    brutalement (crash, kill -9, redémarrage de service) alors qu'il détenait
    le verrou, sur un projet dont TIMEOUT est élevé (la péremption ci-dessus
    est calculée à partir de max_essais × timeout_projet, potentiellement des
    dizaines de minutes). Sans ce filet, tout autre traitement visant le même
    rep_travail reste bloqué jusqu'à l'écoulement complet de ce délai — vécu
    sur l'issue #583 (canal unifié for-windows, 48 minutes de blocage). Le PID
    du watcher propriétaire (champ `pid=`, écrit inconditionnellement à la
    pose, voir plus bas) est sondé via `_pid_vivant` : s'il est confirmé mort,
    le verrou est repris IMMÉDIATEMENT, sans attendre la péremption par
    ancienneté. Cette sonde ne peut jamais rendre un verrou encore valide plus
    fragile qu'avant (voir l'asymétrie volontaire documentée sur _pid_vivant).

    Création atomique via O_CREAT|O_EXCL : si un autre process gagne la course
    entre le test de péremption et la création, l'ouverture échoue proprement et
    on renvoie None (pas de double lancement).

    Best-effort sur les erreurs d'E/S annexes : si le dossier de verrous ne peut
    être créé ou le fichier posé (permissions…), on journalise et on renvoie le
    chemin quand même plutôt que de bloquer indéfiniment le traitement — la
    protection en mémoire (issues_en_cours) reste active dans ce cas dégradé."""
    verrou = _chemin_verrou(rep_travail)
    try:
        DOSSIER_VERROUS.mkdir(parents=True, exist_ok=True)
    except OSError as e:
        log.warning(f"Dossier de verrous {DOSSIER_VERROUS} incréable ({e}) — verrou désactivé pour cette issue.")
        return verrou   # dégradé : on poursuit, issues_en_cours protège encore dans ce process

    peremption = CFG.max_essais * (timeout_projet + PAUSE_ENTRE_TENTATIVES) + PEREMPTION_MARGE_VERROU

    if verrou.exists():
        try:
            age = time.time() - verrou.stat().st_mtime
        except OSError:
            age = None
        perime_par_age = age is not None and age >= peremption

        # Issue #584 : la péremption par ancienneté n'a pas encore tranché —
        # dernier recours avant de considérer le verrou vivant, sonder si le
        # watcher propriétaire existe encore.
        pid_proprietaire = None
        perime_par_pid_mort = False
        if not perime_par_age:
            pid_proprietaire = _lire_pid_verrou(verrou)
            if pid_proprietaire is not None and not _pid_vivant(pid_proprietaire):
                perime_par_pid_mort = True

        if not perime_par_age and not perime_par_pid_mort:
            return None   # verrou vivant : un autre traitement est en cours sur ce dossier

        if perime_par_pid_mort:
            log.warning(
                f"Verrou orphelin sur {rep_travail} : le watcher propriétaire "
                f"(PID {pid_proprietaire}) n'existe plus — repris immédiatement, "
                f"sans attendre la péremption par ancienneté (âge "
                f"{int(age) if age is not None else '?'}s < {int(peremption)}s, issue #584)."
            )
        else:
            # Verrou périmé par ancienneté (ou stat illisible) : on le reprend.
            log.warning(
                f"Verrou périmé sur {rep_travail} "
                f"(âge {int(age) if age is not None else '?'}s ≥ {int(peremption)}s) — repris "
                f"(watcher précédent probablement tué avant libération)."
            )
        # Issue #322 : avant de reprendre ce verrou périmé, nettoyer l'éventuel
        # claude orphelin d'un watcher mort brutalement (kill -9, coupure,
        # plantage non capturé) — sinon un nouveau claude serait lancé pendant
        # que l'orphelin écrit encore dans le même rep_travail. POSIX
        # uniquement (os.killpg absent sous Windows) ; best-effort strict, ne
        # doit jamais empêcher la reprise du verrou (voir
        # _nettoyer_orphelin_verrou_perime).
        if os.name != "nt":
            _nettoyer_orphelin_verrou_perime(verrou)
        try:
            verrou.unlink()
        except FileNotFoundError:
            pass
        except OSError as e:
            log.warning(f"Suppression du verrou périmé {verrou} impossible ({e}).")

    try:
        fd = os.open(str(verrou), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644)
    except FileExistsError:
        return None   # course perdue : un autre process vient de poser le verrou
    except OSError as e:
        log.warning(f"Pose du verrou {verrou} impossible ({e}) — on poursuit sans verrou fichier.")
        return verrou   # dégradé, comme ci-dessus
    try:
        # `rep=` reste en DERNIÈRE position (avant #609 comme après, et #946
        # pour `numero=`) : c'est le seul champ dont la valeur (un chemin)
        # pourrait en théorie contenir un caractère imprévu — le garder en fin
        # de ligne évite de perturber le parsing par regex des champs
        # mode/projet/pid/numero qui le précèdent.
        numero_champ = "" if numero is None else str(numero)
        os.write(fd, (f"pid={os.getpid()} projet={CFG.nom} mode={mode} "
                       f"numero={numero_champ} rep={rep_travail}\n").encode("utf-8"))
    finally:
        os.close(fd)
    return verrou


def liberer_verrou(verrou: Path | None):
    """Supprime le fichier de verrou (best-effort). Appelée dans un finally pour
    garantir la libération même en cas d'échec/exception du traitement."""
    if not verrou:
        return
    try:
        verrou.unlink()
    except FileNotFoundError:
        pass
    except OSError as e:
        log.warning(f"Libération du verrou {verrou} impossible ({e}).")


def taches_en_cours(nom_projet: str) -> list[dict]:
    """Tâches actuellement en traitement pour `nom_projet`, déterminées via les
    verrous fichier actifs sous DOSSIER_VERROUS (issue #609). Point d'entrée
    PUBLIC pour app/watchers.py (process new_issue.py, séparé du process
    watcher qui traite réellement les issues) : `issues_en_cours`, en mémoire,
    n'est visible que dans le process watcher lui-même — ce garde-fou fichier
    (déjà posé par acquerir_verrou pour TOUTE issue, quel que soit le mode,
    cf. #189) comble ce manque sans nouveau mécanisme dédié.

    Un verrou dont le pid propriétaire (le watcher qui l'a posé, champ `pid=`)
    n'est plus vivant est ignoré : verrou périmé (watcher mort brutalement),
    pas une tâche active — même sonde (_pid_vivant) que acquerir_verrou.

    `numero` (issue #946) : numéro de l'issue protégée par ce verrou, lu
    depuis le champ `numero=` quand présent et valide (entier), sinon None —
    verrou ancien posé avant cette issue (champ absent), ou valeur
    corrompue/vide : le numéro est alors simplement inconnu, jamais une
    erreur. Ne change rien à la décision « en cours » ci-dessus, fondée
    uniquement sur `pid=`.

    Retourne une liste de dict {"rep": str, "mode": str, "numero": int | None}
    — une entrée par verrou actif de ce projet (plusieurs si
    MAX_WRITE_PARALLELE > 1), vide si aucune tâche en cours."""
    resultat = []
    if not DOSSIER_VERROUS.is_dir():
        return resultat
    for verrou in DOSSIER_VERROUS.glob("*.lock"):
        try:
            contenu = verrou.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        champs = dict(re.findall(r"(\w+)=(\S*)", contenu))
        if champs.get("projet") != nom_projet:
            continue
        pid = champs.get("pid")
        try:
            vivant = pid is not None and _pid_vivant(int(pid))
        except ValueError:
            vivant = False
        if not vivant:
            continue
        try:
            numero = int(champs.get("numero") or "")
        except ValueError:
            numero = None
        resultat.append({"rep": champs.get("rep", ""), "mode": champs.get("mode", ""), "numero": numero})
    return resultat


AGE_MIN_NETTOYAGE_VERROUS = 120  # secondes (issue #751) — sous ce seuil, un
# watcher peut être en train de poser le verrou (fenêtre entre la création du
# fichier par O_CREAT et l'écriture complète de son contenu, voir
# acquerir_verrou) : on laisse du mou plutôt que de risquer un faux périmé.


def nettoyer_verrous_perimes() -> None:
    """Nettoyage best-effort, appelé UNE FOIS au démarrage de `new_issue.py`
    (issue #751) : purge sous DOSSIER_VERROUS (logs/verrous/) les verrous dont
    le PROCESSUS propriétaire est certainement mort — PID absent, ou zombie
    (même sonde `_pid_vivant` qu'`acquerir_verrou`, y compris sa détection de
    zombie issue de #748). Vécu le 11/10/2026 : trois verrous périmés
    (Bridge_Agent #573, Relecture_Bridge #73 et #100) désignant des process
    disparus et des worktrees supprimés depuis longtemps, retirés à la main
    faute de ce nettoyage automatique — ils encombrent logs/verrous/ et
    faussent tout décompte à la moindre faille de détection de process.

    La décision repose UNIQUEMENT sur le processus, jamais sur l'existence du
    dossier de travail (`rep=`) : un dossier disparu ne prouve rien sur l'état
    du process. Un verrou dont le process est VIVANT n'est donc JAMAIS
    supprimé ici, même si `rep` n'existe plus — ce cas suspect (issue restée
    bloquée, par exemple) est seulement journalisé en warning (nom du verrou
    + PID), pour vérification manuelle, sans rien supprimer. La péremption par
    ancienneté (verrou vivant mais trop vieux) reste seule juge d'acquerir_
    verrou ci-dessus ; ce nettoyage-ci ne rejoue pas cette logique.

    Prudence supplémentaire, best-effort : un verrou illisible, sans champ
    `pid=` exploitable, ou posé depuis moins de AGE_MIN_NETTOYAGE_VERROUS
    (course possible avec un watcher qui vient juste de le créer) est laissé
    tel quel, sans suppression ni journalisation.

    Idempotent (un second passage immédiat ne trouve plus rien à supprimer) et
    ne touche jamais à un worktree ou un dossier de travail — uniquement aux
    fichiers *.lock de DOSSIER_VERROUS. Enveloppé dans un garde-fou total :
    toute exception est journalisée et n'empêche JAMAIS le démarrage de
    new_issue.py."""
    supprimes: list[str] = []
    nb_suspects = 0
    try:
        if DOSSIER_VERROUS.is_dir():
            for verrou in DOSSIER_VERROUS.glob("*.lock"):
                try:
                    age = time.time() - verrou.stat().st_mtime
                except OSError:
                    continue   # disparu/illisible entre le glob et le stat : rien à faire

                if age < AGE_MIN_NETTOYAGE_VERROUS:
                    continue   # trop jeune : possible course avec un watcher en train de le poser

                try:
                    contenu = verrou.read_text(encoding="utf-8", errors="replace")
                except OSError:
                    continue   # illisible : prudence, on ne touche à rien

                champs = dict(re.findall(r"(\w+)=(\S*)", contenu))
                try:
                    pid = int(champs["pid"])
                except (KeyError, ValueError):
                    continue   # pas de PID exploitable : prudence, on ne touche à rien

                if _pid_vivant(pid):
                    rep = champs.get("rep")
                    if rep and not Path(rep).exists():
                        log.warning(
                            f"Verrou suspect conservé lors du nettoyage au démarrage "
                            f"de new_issue.py (issue #751) : {verrou.name} — processus "
                            f"{pid} vivant mais son dossier de travail ({rep}) n'existe "
                            f"plus. Rien n'est supprimé — vérification manuelle recommandée."
                        )
                        nb_suspects += 1
                    continue   # process vivant : on ne supprime JAMAIS

                # PID absent ou zombie (même sonde _pid_vivant que acquerir_verrou,
                # issue #748) : verrou certainement périmé.
                try:
                    verrou.unlink()
                    supprimes.append(verrou.name)
                except FileNotFoundError:
                    pass
                except OSError as e:
                    log.warning(
                        f"Suppression du verrou périmé {verrou.name} (nettoyage au "
                        f"démarrage de new_issue.py, issue #751) impossible : {e}"
                    )
    except Exception as e:
        log.warning(
            f"Nettoyage des verrous périmés (logs/verrous/) au démarrage de "
            f"new_issue.py (issue #751) interrompu par une erreur inattendue : {e}"
        )

    if supprimes or nb_suspects:
        log.warning(
            f"Nettoyage des verrous au démarrage de new_issue.py (issue #751) : "
            f"{len(supprimes)} verrou(x) périmé(s) supprimé(s)"
            + (f" ({', '.join(supprimes)})" if supprimes else "")
            + f", {nb_suspects} cas suspect(s) conservé(s)."
        )


def resserrer_permissions_configs(dossier_configs: Path = None,
                                   fichier_identite_locale: Path = None) -> list[str]:
    """Resserre à 600 les droits de configs/*.conf et identite_locale.conf
    plus ouverts que ça, UNE FOIS au démarrage de new_issue.py (issue #967,
    suite au premier audit de Bridge_Agent — #113 de Diagnostique_Programme)
    — même principe que configs/secret_notifications.bin (#962) : ces
    fichiers contiennent des réglages propres à la machine (dont les topics
    de notification) et n'ont pas à être lisibles par les autres comptes du
    poste. Un .conf déjà en 600 est laissé intact (aucun chmod inutile).

    Opération au mieux (issue #967) : une erreur sur un fichier (permission
    refusée, disparu entre le listage et le chmod) est journalisée en
    avertissement et n'empêche jamais le démarrage ni le traitement des
    fichiers suivants. Journalise une seule ligne de résumé (nombre de
    fichiers resserrés) ; rien n'est journalisé si tout est déjà conforme.

    `os.chmod` est sans effet réel sous Windows/NTFS (comme pour
    configs/secret_notifications.bin) : cette fonction s'exécute donc sans
    erreur ni effet sur CCW, sans garde `os.name` explicite — voir
    permissions_conf.restreindre_a_600.

    `dossier_configs`/`fichier_identite_locale` sont surchargeables (défaut :
    DOSSIER_SCRIPT/configs et identite.FICHIER_IDENTITE_LOCALE) pour être
    testés sur des dossiers temporaires, jamais sur les vrais fichiers."""
    if dossier_configs is None:
        dossier_configs = DOSSIER_SCRIPT / "configs"
    if fichier_identite_locale is None:
        fichier_identite_locale = identite.FICHIER_IDENTITE_LOCALE

    cibles = []
    if dossier_configs.is_dir():
        cibles.extend(sorted(dossier_configs.glob("*.conf")))
    if fichier_identite_locale.exists():
        cibles.append(fichier_identite_locale)

    resserres = []
    for chemin in cibles:
        try:
            mode_actuel = chemin.stat().st_mode
        except OSError as e:
            log.warning(
                f"Resserrement des droits à 600 au démarrage de new_issue.py "
                f"(issue #967) : lecture des droits de {chemin.name} impossible : {e}"
            )
            continue
        if not (mode_actuel & 0o077):
            continue  # déjà sans accès groupe/autres — laissé intact
        try:
            chemin.chmod(0o600)
            resserres.append(chemin.name)
        except OSError as e:
            log.warning(
                f"Resserrement des droits à 600 au démarrage de new_issue.py "
                f"(issue #967) : chmod de {chemin.name} impossible : {e}"
            )

    if resserres:
        log.info(
            f"Droits resserrés à 600 au démarrage de new_issue.py (issue #967) : "
            f"{len(resserres)} fichier(s) ({', '.join(resserres)})."
        )
    return resserres


def _empreinte_configs() -> dict[str, bytes]:
    """Instantané intégral de configs/*.conf (issue #318), pris juste avant un
    traitement en mode_write. Sert de base à `_restaurer_configs_modifies` pour
    détecter ET annuler toute modification de ce dossier par CCL/CCW — ces
    fichiers (PERIMETRE, MOT_DE_PASSE, FICHIER_CONTEXTE, ...) ne sont modifiables
    qu'à la main par Alain (ou via l'onglet Configuration de new_issue.py),
    jamais par une issue, cf. consignes/globales.md. `configs/` est commun à
    TOUS les projets (partagé par ce watcher.py, cf. DOSSIER_SCRIPT) : cette
    empreinte protège donc l'ensemble du dossier, pas seulement le `.conf` du
    projet courant."""
    dossier = DOSSIER_SCRIPT / "configs"
    empreinte = {}
    if dossier.is_dir():
        for chemin in dossier.glob("*.conf"):
            try:
                empreinte[chemin.name] = chemin.read_bytes()
            except OSError:
                pass
    return empreinte


def _detecter_demande_modif_configs(body: str) -> bool:
    """Détection best-effort (issue #318), purement informative : le corps de
    l'issue mentionne-t-il un chemin `configs/*.conf` ? Ne bloque rien —
    l'interdiction réelle vient de la consigne `globales.md` (CCL doit refuser
    lui-même) et de `_restaurer_configs_modifies` (garde-fou technique après
    coup) ; ce simple repérage sert seulement à journaliser un avertissement
    précoce, avant même le lancement de claude."""
    return bool(re.search(r"configs[/\\][\w.-]*\.conf", body or "", re.IGNORECASE))


def _action_legitime_posterieure(nom_fichier: str, instant_debut: float) -> bool:
    """True si `etat_configs_legitimes` connaît une action volontaire sur
    `nom_fichier` (création/suppression de projet, enregistrement de l'onglet
    Configuration — issue #724) postérieure à `instant_debut` (l'instant où
    `_empreinte_configs` a été prise, AVANT la première tentative de l'issue).
    Une entrée ANTÉRIEURE à `instant_debut` ne compte pas : elle daterait d'un
    geste fait avant que cette issue ne démarre, donc déjà capturé dans
    l'empreinte — seul un geste fait PENDANT le traitement justifie de ne pas
    restaurer."""
    instant = etat_configs_legitimes.instant_legitime(nom_fichier)
    return instant is not None and instant >= instant_debut


def _restaurer_configs_modifies(numero: int, empreinte_avant: tuple[dict[str, bytes], float]) -> None:
    """Garde-fou technique (issue #318, affiné #724) : après une exécution
    mode_write, compare configs/*.conf à l'instantané pris juste avant
    (`_empreinte_configs`) et annule toute modification, création ou
    suppression détectée — fichier par fichier, en journalisant un WARNING
    explicite — sans jamais faire échouer le reste du traitement de l'issue
    (best-effort, aucune exception propagée). Seul Alain modifie ces
    fichiers, à la main ou via l'onglet Configuration de new_issue.py.

    Exception (#724) : un changement reconnu par `etat_configs_legitimes`
    comme un geste volontaire d'Alain fait PENDANT ce traitement (création/
    suppression de projet, enregistrement du .conf depuis l'onglet
    Configuration) n'est PAS annulé — seul un changement sans trace de ce
    type, donc attribuable à l'issue elle-même, déclenche la restauration.

    Droits 600 réaffirmés après chaque restauration/recréation (issue #967,
    permissions_conf.restreindre_a_600) : la comparaison ci-dessus ne porte
    QUE sur le contenu (`read_bytes`), jamais sur les permissions — un simple
    `chmod` du fichier par ailleurs inchangé n'est donc jamais pris pour une
    modification à restaurer."""
    empreinte, instant_debut = empreinte_avant
    dossier = DOSSIER_SCRIPT / "configs"
    if not dossier.is_dir():
        return
    noms_apres = set()
    try:
        fichiers_apres = list(dossier.glob("*.conf"))
    except OSError:
        fichiers_apres = []
    for chemin in fichiers_apres:
        noms_apres.add(chemin.name)
        contenu_avant = empreinte.get(chemin.name)
        try:
            contenu_apres = chemin.read_bytes()
        except OSError:
            continue
        if contenu_avant is None:
            if _action_legitime_posterieure(chemin.name, instant_debut):
                log.info(
                    f"  ℹ️  Issue #{numero} : nouveau fichier 'configs/{chemin.name}' détecté "
                    f"après un traitement mode_write — reconnu comme une création de projet "
                    f"légitime depuis new_issue.py (issue #724), conservé."
                )
                continue
            log.warning(
                f"  ⚠️  Issue #{numero} : nouveau fichier 'configs/{chemin.name}' détecté "
                f"après un traitement mode_write — modification de configs/*.conf interdite "
                f"(consignes/globales.md, issue #318), suppression automatique."
            )
            try:
                chemin.unlink()
            except OSError as e:
                log.error(f"  Suppression de configs/{chemin.name} impossible : {e}")
        elif contenu_apres != contenu_avant:
            if _action_legitime_posterieure(chemin.name, instant_debut):
                log.info(
                    f"  ℹ️  Issue #{numero} : modification de 'configs/{chemin.name}' détectée "
                    f"après un traitement mode_write — reconnue comme un enregistrement "
                    f"légitime depuis l'onglet Configuration (issue #724), conservée."
                )
                continue
            log.warning(
                f"  ⚠️  Issue #{numero} : modification de 'configs/{chemin.name}' détectée "
                f"après un traitement mode_write — interdite (consignes/globales.md, issue "
                f"#318), restauration automatique de la version d'avant exécution."
            )
            try:
                chemin.write_bytes(contenu_avant)
                permissions_conf.restreindre_a_600(chemin)
            except OSError as e:
                log.error(f"  Restauration de configs/{chemin.name} impossible : {e}")
    for nom, contenu_avant in empreinte.items():
        if nom in noms_apres:
            continue
        if _action_legitime_posterieure(nom, instant_debut):
            log.info(
                f"  ℹ️  Issue #{numero} : suppression de 'configs/{nom}' détectée après un "
                f"traitement mode_write — reconnue comme une suppression de projet légitime "
                f"depuis new_issue.py (issue #724), non recréée."
            )
            continue
        log.warning(
            f"  ⚠️  Issue #{numero} : suppression de 'configs/{nom}' détectée après un "
            f"traitement mode_write — interdite (consignes/globales.md, issue #318), "
            f"restauration automatique."
        )
        try:
            chemin_restaure = dossier / nom
            chemin_restaure.write_bytes(contenu_avant)
            permissions_conf.restreindre_a_600(chemin_restaure)
        except OSError as e:
            log.error(f"  Restauration de configs/{nom} impossible : {e}")


# ─── Lecture active : scratch confiné (issue #327) ──────────────────────────────

# Nom de projet valide pour dériver un chemin scratch (voir _chemin_scratch) :
# alphanumérique/tiret/underscore uniquement — exclut par construction tout
# séparateur de chemin et tout '..', donc toute remontée hors de /tmp.
_NOM_PROJET_SCRATCH_RE = re.compile(r"^[A-Za-z0-9_-]+$")


def _chemin_scratch(nom_projet: str) -> Path:
    """Chemin du dossier scratch de lecture active (issue #327) :
    /tmp/bridge_scratch_<projet>/. Dérivé STRICTEMENT de CFG.nom (jamais d'une
    valeur fournie par l'issue — la lecture active n'accepte aucun chemin
    arbitraire) et validé strictement : lève ValueError si `nom_projet` est
    vide ou contient autre chose qu'alphanumérique/tiret/underscore (défense en
    profondeur — CFG.nom vient normalement d'un fichier .conf de confiance,
    jamais de l'issue, mais on ne présume rien)."""
    if not nom_projet or not _NOM_PROJET_SCRATCH_RE.match(nom_projet):
        raise ValueError(f"nom de projet invalide pour le chemin scratch : {nom_projet!r}")
    return Path(tempfile.gettempdir()) / f"bridge_scratch_{nom_projet}"


def _nettoyer_scratch(numero: int, chemin: Path) -> None:
    """Supprime le dossier scratch de lecture active (issue #327) en fin de
    traitement — appelée depuis le `finally` de traiter_issue, donc couvre
    indifféremment succès, échec et timeout (même esprit que
    _nettoyer_arbre_claude pour les process). Best-effort : ne lève jamais, une
    erreur ici ne doit pas faire échouer le reste du traitement de l'issue."""
    try:
        if chemin.is_dir():
            shutil.rmtree(chemin, ignore_errors=True)
    except Exception as e:
        log.warning(f"  Nettoyage du dossier scratch {chemin} (issue #{numero}) impossible : {e}")


def _statut_git_rep_travail(cwd: Path) -> dict[str, str] | None:
    """Instantané de l'état git de REP_TRAVAIL sous forme {chemin: code}
    (garde-fou niveau 2, issue #327 — même esprit que _empreinte_configs #318 :
    une empreinte avant/après pour détecter toute écriture qui aurait échappé
    au confinement scratch). `-uall` : les fichiers neufs dans un dossier non
    suivi apparaissent un par un (pas comme une seule entrée « dossier/ ») —
    nécessaire pour restaurer précisément fichier par fichier. Retourne None si
    REP_TRAVAIL n'est pas (ou plus) un dépôt git exploitable — best-effort,
    n'interrompt jamais le traitement de l'issue."""
    if not _est_depot_git(cwd):
        return None
    try:
        res = subprocess.run(
            ["git", "status", "--porcelain", "-uall"],
            cwd=cwd, capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=30,
        )
        if res.returncode != 0:
            return None
    except (OSError, subprocess.SubprocessError):
        return None
    statut: dict[str, str] = {}
    for ligne in res.stdout.splitlines():
        if len(ligne) < 4:
            continue
        code, chemin = ligne[:2], ligne[3:]
        if code[0] == "R" and " -> " in chemin:
            chemin = chemin.split(" -> ", 1)[1]
        statut[chemin] = code
    return statut


def _restaurer_rep_travail_modifie(numero: int, cwd: Path,
                                    statut_avant: dict[str, str]) -> list[str]:
    """Garde-fou technique niveau 2 (issue #327, même esprit que
    _restaurer_configs_modifies #318) : après une exécution en lecture active,
    compare l'état git de REP_TRAVAIL à l'instantané pris juste avant
    (_statut_git_rep_travail) et annule toute écriture NOUVELLE détectée. Le
    dossier scratch (/tmp, hors REP_TRAVAIL) n'apparaît jamais dans cette
    empreinte par construction : il n'est donc jamais emporté par cette
    restauration. Retourne la liste des chemins restaurés (vide = rien
    détecté). Best-effort total : aucune exception ne s'échappe, ne bloque
    jamais le reste du traitement."""
    statut_apres = _statut_git_rep_travail(cwd)
    if statut_apres is None:
        return []
    nouveaux = {chemin: code for chemin, code in statut_apres.items()
                if statut_avant.get(chemin) != code}
    if not nouveaux:
        return []
    for chemin, code in nouveaux.items():
        log.warning(
            f"  ⚠️  Issue #{numero} : lecture active — écriture détectée hors "
            f"scratch dans REP_TRAVAIL : '{chemin}' ({code.strip()}) — "
            f"restauration automatique (garde-fou niveau 2, issue #327)."
        )
    try:
        # Fichiers neufs (untracked '?' ou staged-added 'A') : `git checkout`
        # ne les toucherait pas (rien à restaurer depuis HEAD) — on les
        # désindexe puis supprime. Fichiers déjà suivis (modifiés/supprimés) :
        # `git checkout` les ramène à leur contenu HEAD d'avant exécution.
        neufs     = [c for c, code in nouveaux.items() if code[0] in ("?", "A")]
        existants = [c for c in nouveaux if c not in neufs]
        if neufs:
            subprocess.run(["git", "reset", "--"] + neufs,
                            cwd=cwd, capture_output=True, text=True, timeout=30)
            subprocess.run(["git", "clean", "-fd", "--"] + neufs,
                            cwd=cwd, capture_output=True, text=True, timeout=30)
        if existants:
            subprocess.run(["git", "checkout", "--"] + existants,
                            cwd=cwd, capture_output=True, text=True, timeout=30)
    except Exception as e:
        log.error(f"  Restauration de REP_TRAVAIL (issue #{numero}) incomplète : {e}")
    return list(nouveaux.keys())


def _guards_precoces_et_bootstrap(issue: dict, numero: int, titre: str, body: str,
                                   dry_run: bool) -> list[str] | None:
    """Guards en tête de `_traiter_issue_synchrone` (déjà en cours, déjà en
    échec définitif needs-human, déjà traitée) puis bootstrap CCW (issue
    #556, 2/3). Retourne la liste des labels si le traitement doit continuer,
    ou None si l'appelant doit retourner immédiatement — guard déclenché ou
    bootstrap CCW déjà entièrement géré ici (side effects déjà appliqués)."""
    if _issues_en_cours_contient(numero):
        return None

    labels = [l.get("name", "") for l in issue.get("labels", [])]

    # Une issue déjà 'needs-human' a échoué définitivement : on ne la retraite
    # PAS (sinon boucle infinie) tant qu'un humain n'a pas retiré le label.
    # Suivie malgré tout dans issues_en_cours (issue #576) : occupe une place
    # tant que la place n'est pas explicitement libérée (retrait du label —
    # voir la réconciliation dans traiter_issue() et en tête de boucle
    # principale). Ce chemin couvre notamment la découverte d'une issue déjà
    # 'needs-human' au redémarrage du watcher (issues_en_cours reparti à vide).
    if LABEL_ECHEC in labels:
        log.debug(f"Issue #{numero} déjà marquée '{LABEL_ECHEC}' — ignorée (intervention humaine en attente).")
        _issues_en_cours_ajouter(numero)
        if _deduire_mode(labels) == MODE_ECRITURE:
            _issue_write_bloquee_ajouter(numero)
        return None

    # Commentaire de résultat en attente de republication (issue #952,
    # incident rummikub #265 du 24/11/2026) : le travail est déjà fait, seule
    # sa publication a échoué (coupure réseau) — ne JAMAIS relancer `claude`
    # dessus, se contenter d'attendre le rejeu (`rejouer_publications_en_
    # attente`, appelé après chaque `gh issue list` réussi et une fois au
    # démarrage). Sans ce garde, un redémarrage du watcher PENDANT la panne
    # (issues_en_cours reparti à vide, aucun label puisque la fermeture n'a
    # jamais eu lieu, `resultat_deja_poste` faux puisque le commentaire n'est
    # lui non plus pas encore passé) relancerait `claude` depuis zéro sur un
    # travail déjà terminé.
    if _publication_en_attente_pour(numero, "commentaire_resultat"):
        log.debug(
            f"Issue #{numero} : commentaire de résultat déjà en attente de "
            f"republication — ignorée ce cycle, pas de nouveau traitement "
            f"(issue #952)."
        )
        _issues_en_cours_ajouter(numero)
        if _deduire_mode(labels) == MODE_ECRITURE:
            _issue_write_bloquee_ajouter(numero)
        return None

    # Garde d'idempotence (issue #195). Une issue peut revenir ici OUVERTE alors
    # que son travail est déjà fait : un cycle précédent avait réussi le
    # commentaire de résultat mais échoué la fermeture (coupure réseau entre
    # `comment` et `close`), ou posé le label `done` sans réussir le `close`. On
    # NE relance PAS claude à tort (double exécution d'une tâche d'écriture) : on
    # se contente de re-tenter la fermeture, puis on rend la main.
    if LABEL_FAIT in labels or resultat_deja_poste(numero):
        log.info(f"  Issue #{numero} déjà traitée (résultat commenté) — finalisation de la fermeture, pas de retraitement.")
        if not fermer_issue(numero):
            log.warning(f"  Finalisation de la fermeture #{numero} toujours incomplète — nouvelle tentative au prochain cycle.")
        return None

    _issues_en_cours_ajouter(numero)

    # Bootstrap automatique CCW (issue #556, 2/3) : entièrement déterministe,
    # détecté et traité AVANT tout lancement de claude — sans rapport avec le
    # pipeline habituel (mode, périmètre, verrou, lancer_claude). Sans objet
    # si le champ CREATION est absent/désactivé : dispatch normal inchangé.
    if creation_demandee(body):
        _traiter_creation_projet_ccw(numero, body, labels, dry_run)
        return None

    return labels


def _deduire_mode_et_logguer(numero: int, titre: str, body: str, labels: list[str],
                              chemin_worktree: Path | None) -> tuple[str, str, str, bool, int, str, str]:
    """Déduit priorité/critique/timeout/modèle/mode pour cette issue et
    journalise les avertissements associés (mode écriture ou lecture active
    armé, mention configs/*.conf dans le corps, écart MODE déclaré/retenu —
    issue #785). Retourne
    (mode, mode_txt, priorite, critique, timeout, modele, avertissement_mode)."""
    priorite = extraire_priorite(body)
    critique = priorite in PRIORITES_CRITIQUES
    mode     = _deduire_mode(labels)
    avertissement_mode = _avertissement_ecart_mode(numero, body, mode)
    # mode calculé AVANT timeout (issue #752) : extraire_timeout applique son
    # plancher écriture seulement si mode == MODE_ECRITURE (déduit du label
    # GitHub mode_write, jamais du texte du body — cohérent avec le principe
    # que le mode réel est armé par le label, cf. commentaires de _deduire_mode).
    timeout  = extraire_timeout(body, titre, mode)
    modele   = extraire_modele(body)

    mode_txt = {
        MODE_ECRITURE:       "ÉCRITURE ⚠️",
        MODE_LECTURE_ACTIVE: "LECTURE ACTIVE (scratch) ⚠️",
        MODE_LECTURE:        "lecture seule",
    }[mode]
    log.info(f"→ Issue #{numero} détectée : '{titre}' [priorité: {priorite}] [mode: {mode_txt}]")
    if mode == MODE_ECRITURE:
        log.warning(f"  ⚠️  MODE ÉCRITURE ARMÉ pour #{numero} (label '{LABEL_ECRITURE}') — actions permises, push interdit.")
        if chemin_worktree is not None:
            log.info(
                f"  Issue #{numero} : traitement en worktree isolé {chemin_worktree} "
                f"(branche {_branche_worktree(numero)}) — parallélisation mode_write, issue #337."
            )
    elif mode == MODE_LECTURE_ACTIVE:
        log.warning(
            f"  ⚠️  MODE LECTURE ACTIVE ARMÉ pour #{numero} (label '{LABEL_SCRATCH}') — "
            f"écriture confinée au scratch, projet protégé par garde-fou niveau 2 (issue #327)."
        )
    if mode != MODE_LECTURE and _detecter_demande_modif_configs(body):
        log.warning(
            f"  ⚠️  Issue #{numero} : le corps mentionne un chemin configs/*.conf — "
            f"rappel : CCL/CCW ne doit JAMAIS modifier ces fichiers (consignes/globales.md, "
            f"issue #318), même si l'issue le demande explicitement. Garde-fou technique actif."
        )
    # Marqueur mode_interactif (étude #888, étape 1 — issue #900) : purement
    # informatif à ce stade (rien ne change dans le lancement de CCL), mais
    # un repli (lecture seule, destination Windows) mérite un avertissement
    # visible dans le log, même esprit que l'écart MODE ci-dessus.
    _interactif, avertissement_interactif = est_interactif(labels, mode)
    if avertissement_interactif:
        log.warning(f"  ⚠️  Issue #{numero} : {avertissement_interactif}")
    # Champ PRIORITE_CPU (issue #1004) : purement informatif ici — l'effet
    # réel (préfixe `nice`) est appliqué dans lancer_claude, qui relit `body`
    # lui-même (voir _priorite_cpu_basse_demandee). Linux (CCL) uniquement,
    # comme le reste de ce mécanisme — pas de log trompeur côté Windows.
    if os.name != "nt" and _priorite_cpu_basse_demandee(body):
        log.info(
            f"  🐢 Issue #{numero} : priorité CPU basse demandée (PRIORITE_CPU) — "
            f"CCL sera lancé avec `nice -n {CFG.nice_priorite_basse}` (issue #1004)."
        )
    return mode, mode_txt, priorite, critique, timeout, modele, avertissement_mode


@dataclass
class ContexteExecution:
    """Périmètre et cwd effectifs résolus pour une exécution de
    `_traiter_issue_synchrone` (issue #619), avec les avertissements à
    reporter dans le compte-rendu de clôture.

    `chemin_outil_lecture_exec` (issue #833) : chemin RÉSOLU de REP_TRAVAIL
    quand ce projet est à périmètre dynamique ET que REP_TRAVAIL (le dossier
    du projet lui-même, où vit le code de l'outil) est DISJOINT de
    REPO_CIBLE — ajouté au contexte en LECTURE et EXÉCUTION SEULEMENT, sans
    toucher à `perimetre_effectif` (qui reste le seul REPO_CIBLE) ni à
    `cwd_effectif` (qui reste REPO_CIBLE). None dans tous les autres cas
    (projet à périmètre fixe, REP_TRAVAIL identique ou imbriqué avec
    REPO_CIBLE, ou agent `vibe` — voir _resoudre_contexte_execution)."""
    perimetre_effectif: str
    cwd_effectif: Path
    avertissement_conflit: str
    avertissement_worktree_deja_pris: str
    chemin_outil_lecture_exec: Path | None = None


def _chemins_disjoints(a: Path, b: Path) -> bool:
    """Vrai si les deux chemins RÉSOLUS `a` et `b` ne sont ni identiques, ni
    l'un contenu dans l'autre (issue #833 — relation entre REP_TRAVAIL et
    REPO_CIBLE d'un projet à périmètre dynamique, qu'aucun code existant ne
    traitait avant cette issue)."""
    return a != b and not a.is_relative_to(b) and not b.is_relative_to(a)


def _traiter_comme_perimetre_dynamique(body: str) -> bool:
    """Décide si CETTE issue doit être traitée comme un projet à périmètre
    dynamique (issue #837) — fonction PURE (aucun log, aucun I/O autre que la
    lecture de chemins déjà en mémoire), appelée à chaque test qui distinguait
    jusqu'ici dynamique/fixe pour une décision propre à une issue (dispatch
    #337, résolution du contexte d'exécution) — PAS pour les réglages lus une
    fois au démarrage (CFG.perimetre_dynamique lui-même, inchangé).

    Faux (traitement NORMAL, comme un projet à périmètre fixe — worktree
    #337, parallélisme, verrou, commit de sauvegarde habituels) :
      - le projet n'est pas en périmètre dynamique (CFG.perimetre_dynamique
        == False) ; ou
      - le projet est dynamique mais `REPO_CIBLE` (une fois résolu) désigne
        EXACTEMENT `REP_TRAVAIL` — l'issue vise le dépôt du projet lui-même
        (ex. diagnostique_programme développant son propre code), même
        comparaison de chemins résolus que `_chemins_disjoints` ci-dessus.

    Vrai (traitement DYNAMIQUE, chemin historique #125 — direct dans
    REP_TRAVAIL, sans worktree ni parallélisme) dans tous les autres cas :
    `REPO_CIBLE` absent (l'abandon sans repli existant reste inchangé),
    invalide (la validation existante — `valider_repo_cible` — s'en charge),
    différent de `REP_TRAVAIL`, ou imbriqué dans un sens ou l'autre (ni
    identique : ce n'est PAS le dépôt du projet lui-même)."""
    if not CFG.perimetre_dynamique:
        return False
    repo_cible = extraire_repo_cible(body)
    if not repo_cible:
        return True
    valide, _raison = valider_repo_cible(repo_cible)
    if not valide:
        return True
    return Path(repo_cible).resolve() != CFG.rep_travail.resolve()


def _resoudre_contexte_execution(numero: int, body: str, mode: str,
                                  chemin_worktree: Path | None,
                                  echec_worktree_deja_pris: str | None) -> ContexteExecution | None:
    """Périmètre effectif de cette exécution (issue #125). Par défaut : celui
    du .conf. Pour un projet à périmètre dynamique, il vient du champ
    REPO_CIBLE de l'issue et devient à la fois le périmètre de la clause de
    prompt ET le cwd réel du subprocess — sinon du worktree isolé (#337) ou
    de SOUS_DOSSIER (#550), même ordre de priorité qu'historiquement. Toute
    erreur de config/issue ici est définitive (pas de retry) : commentaire
    explicite + label 'needs-human' pour stopper la reprise, DÉJÀ posés avant
    de retourner None — l'appelant n'a plus qu'à retourner immédiatement.

    `chemin_outil_lecture_exec` (issue #833) : voir ContexteExecution — ajouté
    au contexte SANS modifier `perimetre_effectif` ni `cwd_effectif` ci-dessus,
    qui restent exactement ceux d'aujourd'hui.

    `dynamique` (issue #837) : calculée UNE fois ici par
    `_traiter_comme_perimetre_dynamique` (fonction pure) et réutilisée pour
    les trois tests qui distinguaient jusqu'ici dynamique/fixe ci-dessous —
    faux pour un projet à périmètre fixe ET pour un projet dynamique dont
    REPO_CIBLE désigne REP_TRAVAIL lui-même (traité comme un projet normal :
    worktree #337, SOUS_DOSSIER #550, aucun REPO_CIBLE à résoudre ici)."""
    perimetre_effectif = CFG.perimetre
    cwd_effectif       = CFG.rep_travail
    avertissement_conflit = ""
    chemin_outil_lecture_exec: Path | None = None

    dynamique = _traiter_comme_perimetre_dynamique(body)
    if CFG.perimetre_dynamique:
        if dynamique:
            log.info(f"  Issue #{numero} : REPO_CIBLE = dépôt tiers : traitement dynamique (issue #837).")
        else:
            log.info(f"  Issue #{numero} : REPO_CIBLE = dépôt du projet : traitement normal (issue #837).")

    # Repli silencieux sur REP_TRAVAIL (issue #589) : rendu visible dans le
    # compte-rendu de clôture, sur le même modèle qu'avertissement_conflit
    # ci-dessus — le repli lui-même n'est PAS modifié (toujours propre,
    # jamais d'exception), seulement signalé.
    avertissement_worktree_deja_pris = ""
    if echec_worktree_deja_pris:
        avertissement_worktree_deja_pris = (
            f"⚠️ Repli sur REP_TRAVAIL : le worktree dédié à cette issue n'a pas "
            f"pu être créé ({echec_worktree_deja_pris}). Comportement volontaire "
            f"(cf. BRIDGE_AGENT_DOC.md) — le travail ci-dessous a bien été fait "
            f"dans REP_TRAVAIL, mais un worktree orphelin est probablement resté "
            f"au chemin concerné. Nettoyage TOUJOURS manuel (jamais de `git "
            f"worktree remove` automatique) — cf. WORKTREES.md.\n\n"
        )

    # Worktree isolé (issue #337) : chemin_travail effectif de CETTE tâche —
    # remplace REP_TRAVAIL comme cwd du subprocess ET comme périmètre du
    # prompt (Claude tourne physiquement dans ce dossier frère, un périmètre
    # resté sur REP_TRAVAIL le bloquerait en pratique). Hors traitement
    # dynamique uniquement (#125, #837) : les deux mécanismes ne se combinent
    # pas, REPO_CIBLE reste seul décisif si les deux sont actifs par erreur.
    if chemin_worktree is not None and not dynamique:
        cwd_effectif       = chemin_worktree
        perimetre_effectif = str(chemin_worktree)

    if dynamique:
        repo_cible = extraire_repo_cible(body)
        if not repo_cible:
            log.error(f"  Issue #{numero} : PERIMETRE_DYNAMIQUE actif mais champ REPO_CIBLE absent — abandon (aucun repli).")
            commenter_issue(
                numero,
                f"❌ Échec de configuration — ce projet est en **périmètre dynamique** "
                f"(`PERIMETRE_DYNAMIQUE = true`) mais l'issue ne fournit pas de champ "
                f"`| REPO_CIBLE | <chemin absolu> |`. Aucun repli sur le répertoire de "
                f"travail du `.conf` n'est effectué — le périmètre doit être explicite. "
                f"Corrigez l'en-tête de l'issue puis retirez le label `{LABEL_ECHEC}` "
                f"pour relancer."
            )
            ajouter_label(numero, LABEL_ECHEC)
            # PAS de retrait de issues_en_cours (issue #576) : `needs-human`
            # posé, l'issue reste suivie tant que le label n'est pas retiré.
            return None

        valide, raison = valider_repo_cible(repo_cible)
        if not valide:
            log.error(f"  Issue #{numero} : REPO_CIBLE refusé ({raison}) — abandon, aucun lancement de CCL.")
            commenter_issue(
                numero,
                f"❌ `REPO_CIBLE` refusé — `{repo_cible}` : {raison}.\n\n"
                f"Aucun lancement de CCL (erreur de configuration/issue, pas un échec "
                f"transitoire). Corrigez le champ `REPO_CIBLE` puis retirez le label "
                f"`{LABEL_ECHEC}` pour relancer."
            )
            ajouter_label(numero, LABEL_ECHEC)
            # PAS de retrait de issues_en_cours (issue #576) : `needs-human`
            # posé, l'issue reste suivie tant que le label n'est pas retiré.
            return None

        repo_cible_resolu  = Path(repo_cible).resolve()
        perimetre_effectif = str(repo_cible_resolu)
        cwd_effectif       = repo_cible_resolu
        log.info(f"  Périmètre dynamique : REPO_CIBLE = {repo_cible_resolu} (périmètre + cwd de cette exécution).")

        # Dossier du projet lui-même en plus du périmètre (issue #833) : un
        # projet à périmètre dynamique (ex. diagnostique_programme, outil
        # d'audit multi-dépôts) a son propre code dans REP_TRAVAIL, hors de
        # REPO_CIBLE dès que l'issue vise un AUTRE dépôt — sans repli, CCL
        # refuse de lire/exécuter son propre outil (clause de périmètre).
        # Ajouté SEULEMENT si REP_TRAVAIL est DISJOINT de REPO_CIBLE (ni
        # identique, ni l'un contenu dans l'autre) : dans tous les autres cas,
        # REPO_CIBLE couvre déjà REP_TRAVAIL, rien à ajouter. Jamais pour
        # l'agent `vibe` (issue #760/#833) : son `--workdir` n'offre aucune
        # option d'ouverture en lecture seule d'un second répertoire — cette
        # issue ne tente pas de contourner cette limite technique.
        rep_travail_resolu = CFG.rep_travail.resolve()
        if CFG.agent == "vibe":
            log.info(
                f"  Périmètre dynamique : REP_TRAVAIL ({rep_travail_resolu}) non ajouté "
                f"au contexte — l'agent 'vibe' n'a aucune option de lecture seule par "
                f"répertoire (issue #833), REP_TRAVAIL reste hors périmètre pour cet agent."
            )
        elif _chemins_disjoints(rep_travail_resolu, repo_cible_resolu):
            chemin_outil_lecture_exec = rep_travail_resolu
            log.info(
                f"  Périmètre dynamique : REP_TRAVAIL ({rep_travail_resolu}) disjoint de "
                f"REPO_CIBLE — ajouté au contexte en LECTURE et EXÉCUTION SEULEMENT "
                f"(issue #833)."
            )
        else:
            log.info(
                f"  Périmètre dynamique : REP_TRAVAIL ({rep_travail_resolu}) identique ou "
                f"imbriqué avec REPO_CIBLE — rien ajouté au périmètre (issue #833)."
            )

        # Transparence (issue #125) : si un autre watcher actif partage ce dossier,
        # on ne bloque pas mais on signale le risque en tête du résultat.
        conflit = detecter_conflit_watcher(repo_cible_resolu, CFG.nom)
        if conflit:
            log.warning(f"  ⚠️  Conflit potentiel : watcher '{conflit}' actif sur {repo_cible_resolu}.")
            avertissement_conflit = (
                f"⚠️ Traitement lancé pendant qu'un watcher actif sur ce dépôt "
                f"(projet {conflit}) pouvait être en train d'écrire — certains constats "
                f"peuvent être obsolètes.\n\n"
            )

    # SOUS_DOSSIER (issue #550) : cwd du subprocess dérivé d'un sous-dossier
    # RELATIF sous REP_TRAVAIL — pour le canal unifié for-windows, où
    # REP_TRAVAIL désigne un dossier PARENT partagé (ex. C:\CCW_Share) et non
    # le sous-projet réellement visé par l'issue (ex. CCW\gestionmail). Voir
    # le commentaire de valider_sous_dossier pour la cause racine (écart
    # cwd/dossier git réel) que ce champ corrige. Sans objet si un worktree
    # isolé ou un périmètre dynamique (REPO_CIBLE) sont déjà actifs pour
    # cette tâche : ces deux mécanismes fixent déjà cwd_effectif eux-mêmes et
    # restent seuls décisifs si combinés par erreur avec SOUS_DOSSIER — même
    # esprit que la priorité worktree/REPO_CIBLE déjà en place ci-dessus.
    # Absent de l'issue (usage historique, sans sous-projet ciblé) :
    # cwd_effectif reste CFG.rep_travail, comportement strictement inchangé.
    if chemin_worktree is None and not dynamique:
        sous_dossier = extraire_sous_dossier(body)
        if sous_dossier:
            valide, raison, chemin_resolu = valider_sous_dossier(CFG.rep_travail, sous_dossier)
            if not valide:
                log.error(f"  Issue #{numero} : SOUS_DOSSIER refusé ({raison}) — abandon, aucun lancement de Claude Code.")
                commenter_issue(
                    numero,
                    f"❌ `SOUS_DOSSIER` refusé — `{sous_dossier}` : {raison}.\n\n"
                    f"Aucun lancement de Claude Code (erreur de configuration/issue, pas un "
                    f"échec transitoire). Corrigez le champ `SOUS_DOSSIER` puis retirez le "
                    f"label `{LABEL_ECHEC}` pour relancer."
                )
                ajouter_label(numero, LABEL_ECHEC)
                # PAS de retrait de issues_en_cours (issue #576) : `needs-human`
                # posé, l'issue reste suivie tant que le label n'est pas retiré.
                # En mode écriture, elle continue en plus d'occuper une place
                # de MAX_WRITE_PARALLELE (voir _issue_write_bloquee_ajouter).
                if mode == MODE_ECRITURE:
                    _issue_write_bloquee_ajouter(numero)
                return None
            cwd_effectif       = chemin_resolu
            perimetre_effectif = str(chemin_resolu)
            log.info(f"  SOUS_DOSSIER : cwd de cette exécution = {chemin_resolu} (issue #550).")

    return ContexteExecution(perimetre_effectif, cwd_effectif, avertissement_conflit,
                              avertissement_worktree_deja_pris, chemin_outil_lecture_exec)


def _acquerir_verrou_pour_issue(numero: int, cwd_effectif: Path, timeout: int, mode: str):
    """Garde-fou anti-collision inter-process (issue #189) : AVANT l'ACK et
    tout lancement de claude, pose un verrou exclusif sur le répertoire de
    travail effectif. Si un AUTRE process (autre instance/relance de watcher,
    ou un doublon d'issue traité en parallèle) détient déjà ce verrou, on NE
    lance PAS un second claude sur le même dossier : on relâche l'issue
    (retirée de issues_en_cours, sans ACK) pour qu'elle soit reprise au
    prochain cycle, une fois le verrou libéré. issues_en_cours ne protège que
    dans CE process ; le verrou fichier étend la protection entre process.
    Retourne None si le verrou n'a pas pu être acquis (issue déjà retirée de
    issues_en_cours par cette fonction)."""
    verrou = acquerir_verrou(cwd_effectif, timeout, mode, numero)
    if verrou is None:
        log.warning(
            f"  Issue #{numero} différée : un autre traitement détient déjà le verrou "
            f"sur {cwd_effectif} — collision évitée, reprise au prochain cycle."
        )
        _issues_en_cours_retirer(numero)
    return verrou


def _preparer_lecture_active(numero: int, mode: str, dry_run: bool,
                              cwd_effectif: Path) -> tuple[Path | None, dict | None, bool]:
    """Lecture active (issue #327) : dossier scratch créé AVANT tout
    lancement de claude (niveau 1), et empreinte de REP_TRAVAIL prise AVANT
    la première tentative (niveau 2 — voir _restaurer_rep_travail_modifie).
    Appelée avant l'ACK pour ne rien engager (ACK, chrono) si la préparation
    échoue. Retourne (chemin_scratch, statut_rep_travail_avant, ok). Si
    ok=False, l'abandon (commentaire + label needs-human) est déjà géré ici —
    `chemin_scratch` peut néanmoins être non-None (résolu mais `mkdir` en
    échec) et DOIT alors quand même être passé au nettoyage de l'appelant."""
    chemin_scratch = None
    statut_rep_travail_avant = None
    if mode == MODE_LECTURE_ACTIVE and not dry_run:
        try:
            chemin_scratch = _chemin_scratch(CFG.nom)
            chemin_scratch.mkdir(parents=True, exist_ok=True)
        except (ValueError, OSError) as e:
            log.error(f"  Issue #{numero} : préparation du dossier scratch impossible ({e}) — abandon.")
            commenter_issue(
                numero,
                f"❌ Échec de préparation du dossier scratch (lecture active) : {e}. "
                f"Aucun lancement de CCL (erreur de configuration, pas un échec transitoire). "
                f"Corrigez puis retirez le label `{LABEL_ECHEC}` pour relancer."
            )
            ajouter_label(numero, LABEL_ECHEC)
            # PAS de retrait de issues_en_cours (issue #576) : `needs-human`
            # posé, l'issue reste suivie tant que le label n'est pas retiré.
            return (chemin_scratch, statut_rep_travail_avant, False)
        statut_rep_travail_avant = _statut_git_rep_travail(cwd_effectif)
    return (chemin_scratch, statut_rep_travail_avant, True)


def _preparer_controle_outil(chemin_outil_lecture_exec: Path | None, dry_run: bool) -> dict | None:
    """Empreinte git AVANT la première tentative du dossier du projet ajouté
    au contexte en lecture et exécution seulement (REP_TRAVAIL disjoint de
    REPO_CIBLE pour un projet à périmètre dynamique, issue #833) —
    réutilise `_statut_git_rep_travail` (#327), dans les TROIS modes
    (contrairement au garde-fou scratch ci-dessus, réservé à la lecture
    active) : ce dossier n'est jamais censé être modifié, quel que soit le
    mode de l'issue. None si `chemin_outil_lecture_exec` est None (cas
    courant — projet à périmètre fixe, ou REP_TRAVAIL identique/imbriqué
    avec REPO_CIBLE), si `dry_run` (rien n'est réellement exécuté), ou si ce
    dossier n'est pas un dépôt git exploitable — best-effort, jamais
    bloquant, signalé une seule fois par traitement dans ce dernier cas."""
    if chemin_outil_lecture_exec is None or dry_run:
        return None
    statut = _statut_git_rep_travail(chemin_outil_lecture_exec)
    if statut is None:
        log.info(
            f"  Contrôle d'écriture impossible sur le dossier du projet "
            f"{chemin_outil_lecture_exec} (pas un dépôt git exploitable) — "
            f"aucun contrôle, best-effort (issue #833)."
        )
    return statut


def _demarrer_traitement(numero: int, titre: str, body: str, mode: str, mode_txt: str,
                          dry_run: bool, cwd_effectif: Path,
                          reprise_interactive_vivante: bool = False
                          ) -> tuple[bool, float, int, tuple[dict, float] | None, str | None,
                                     float | None, dict, str | None, tuple[str, ...]]:
    """Tout ce qui précède la première tentative `lancer_claude` : détection
    RELANCE, ACK, rafraîchissement SSE, départ du chrono, sonde pre-flight
    token, empreinte configs/*.conf, SHA de HEAD avant traitement, commit de
    sauvegarde fait par le watcher lui-même (issue #846, voir ci-dessous), et
    (issue #845) capture FIGÉE du TIMEOUT_suggéré et de l'estimation de
    durée en vigueur AU LANCEMENT. Retourne (est_relance, debut_traitement,
    nb_projets_actifs_debut, empreinte_configs_avant, tete_avant_traitement,
    timeout_suggere_lancement, estimation_lancement, commit_sauvegarde_watcher,
    backup_watcher_nouveaux_suivis) — `empreinte_configs_avant` est un couple
    (empreinte, instant_unix) depuis #724 : l'instant sert de référence au
    garde-fou pour ne reconnaître comme légitimes que les actions de
    new_issue.py faites PENDANT ce traitement (voir
    _action_legitime_posterieure).

    `timeout_suggere_lancement` / `estimation_lancement` (issue #845) : lus
    ICI, une seule fois, AVANT la première tentative — donc avant toute mise
    à jour de la calibration par CE traitement (maj_calibration_timeout,
    appelée à chaque tentative expirée et à la clôture). Transmis tels quels
    jusqu'à enregistrer_duree() (succès et tentatives expirées), JAMAIS
    recalculés en cours de route : sinon la mesure de fiabilité de ces deux
    valeurs serait faussée par les observations de l'issue elle-même.

    `commit_sauvegarde_watcher` / `backup_watcher_nouveaux_suivis` (issue
    #846) : remplace la consigne qui demandait à l'agent de faire lui-même
    ce commit en tout premier geste — oubliée trop régulièrement (incident
    Relecture_Bridge #121). Fait ICI, une seule fois par traitement, juste
    après `tete_avant_traitement` ci-dessous. Transmis tel quel (son hash,
    ou None) aux deux contrôles qui en dépendent, `_avertissement_succes_
    sans_commit` et `_commits_au_dela_sauvegarde` : depuis #856, ces deux
    fonctions excluent CE commit par son hash exact quand il est connu, plus
    jamais par position — None (projet à `CMD_BACKUP` personnalisée, ex. alchess,
    ou tentative de commit en échec) signifie qu'aucun commit n'est à
    exclure, tous ceux trouvés comptent alors pour la tâche. None/() si
    `CFG.cmd_backup` est renseigné avec une commande PERSONNALISÉE (non
    reconnue par `_cmd_backup_est_standard`, issue #847 — comportement du
    projet conservé à l'identique ; une valeur vide ou reconnue comme la
    commande standard de `nouveau_projet.py` ne compte PAS comme
    personnalisée et laisse donc le watcher committer),
    `tete_avant_traitement` est None (hors dépôt git
    ou essai à blanc, comportement conservé à l'identique), ou si la
    tentative de commit a échoué (repli sur la consigne de prompt
    historique — voir `_commit_sauvegarde_watcher`, best-effort, jamais
    bloquant).

    `reprise_interactive_vivante` (issue #914, False partout ailleurs —
    comportement automatique, y compris `RELANCE` #725, strictement
    inchangé) : True uniquement quand l'appelant (`_traiter_issue_synchrone`)
    a détecté, via `_interactif_deja_amorce`, qu'une session interactive
    avait déjà été amorcée pour cette MÊME issue AVANT cet appel — watcher
    redémarré pendant qu'elle était vivante, ou pendant l'attente de
    traitement de sa fin. Dans ce seul cas : aucun second commentaire d'ACK
    (le commentaire de reprise posté par `_traiter_issue_interactive` suffit
    déjà), et aucun second commit de sauvegarde — `tete_avant_traitement`/
    `commit_sauvegarde_watcher`/`backup_watcher_nouveaux_suivis` sont relus
    tels quels depuis `_lire_etat_initial_interactif` (état persisté au tout
    premier lancement) plutôt que recalculés, pour que « depuis la
    sauvegarde » continue de désigner la sauvegarde ORIGINALE quel que soit
    le nombre de redémarrages intervenus depuis."""
    # Détection RELANCE (champ RELANCE, issue #516) AVANT l'ACK courante
    # (issue #592) : un commentaire d'échec définitif déjà présent dans
    # l'historique de l'issue signale que le worktree peut contenir du
    # travail déjà fait par une tentative précédente — la durée mesurée
    # ci-dessous (ACK → clôture) serait alors artificiellement courte.
    # Réutilisé côté succès, plus bas, pour exclure cette durée de la
    # calibration TIMEOUT (maj_calibration_timeout).
    est_relance = _issue_est_relance(_lister_commentaires(numero))

    if reprise_interactive_vivante:
        # Issue #914 : le commentaire de reprise posté par
        # _traiter_issue_interactive (session tmux déjà en cours, ou
        # finalisation immédiate via rapport/script déjà présents) suffit —
        # un second ACK ne serait que du bruit.
        log.info(
            f"  Issue #{numero} : reprise d'une session interactive déjà "
            f"amorcée — pas de nouvel ACK (issue #914)."
        )
    else:
        commenter_issue(
            numero,
            f"✅ ACK — Issue #{numero} reçue par watcher.py ({CFG.libelle_agent_effectif}, projet {CFG.nom}). "
            f"Mode : **{mode_txt}**. Traitement en cours..."
        )
    # Rafraîchissement SSE de l'onglet Résultats dès le DÉBUT réel du
    # traitement (issue #515), pas seulement à sa fin — couvre le cas d'une
    # issue encore inconnue du navigateur (ex. créée via issues_inbox
    # pendant une absence).
    notifier_debut_sse(numero)
    # Départ du chrono de durée réelle (ACK → fermeture), pour l'historique des
    # durées (issue #108). monotonic() pour la mesure d'écoulement (insensible aux
    # changements d'heure système).
    debut_traitement = time.monotonic()
    # Nombre de watchers actifs au lancement DE CETTE ISSUE (issue #220, champ
    # nb_projets_actifs_au_lancement) — figé une fois pour toute la durée du
    # traitement (succès ou timeouts successifs), pas recalculé à chaque tentative.
    nb_projets_actifs_debut = _compter_watchers_actifs()

    # Pre-flight token (issue #309) : une seule sonde avant la première
    # tentative, pas à chaque tentative — voir verifier_preflight_token.
    # Sautée en dry-run (aucun appel claude réel dans ce mode).
    if not dry_run:
        verifier_preflight_token(cwd=cwd_effectif)

    # Garde-fou technique configs/*.conf (issue #318, étendu à la lecture
    # active par #327 : mode_scratch arme aussi --dangerously-skip-permissions,
    # donc mérite la même protection) : instantané pris une seule fois avant
    # la première tentative — chaque tentative est comparée à CE MÊME
    # instantané (l'état légitime d'origine), pas à celui de la tentative
    # précédente, pour rester la référence même après une éventuelle
    # restauration intermédiaire.
    empreinte_configs_avant = (
        (_empreinte_configs(), time.time()) if (mode != MODE_LECTURE and not dry_run) else None
    )

    # SHA de HEAD avant la toute première tentative (issue #689) : seul le
    # mode écriture produit des commits, donc seul lui a besoin de cette
    # référence pour permettre à une tentative ≥2 de reconnaître le travail
    # (commits) d'une tentative précédente tuée par le TIMEOUT — voir le bloc
    # de prompt correspondant dans lancer_claude. Best-effort : None si hors
    # dépôt git ou en dry-run (aucun lancement réel de claude).
    #
    # Issue #914 : à une reprise de session interactive déjà amorcée, HEAD
    # courant n'est PAS la référence voulue — il inclut déjà le travail fait
    # par CCL avant le redémarrage. La référence à utiliser est celle lue
    # ci-dessous depuis l'état persisté au tout premier lancement.
    tete_avant_traitement = (
        _tete_git(cwd_effectif)
        if (mode == MODE_ECRITURE and not dry_run and not reprise_interactive_vivante)
        else None
    )

    # Commit de sauvegarde fait par le watcher lui-même (issue #846) : tout
    # de suite après avoir relevé `tete_avant_traitement` ci-dessus, pour en
    # être TOUJOURS le premier commit. Sauté si le projet définit une
    # commande de sauvegarde PERSONNALISÉE (CMD_BACKUP renseigné et non
    # reconnu comme la commande standard — issue #847, voir
    # `_cmd_backup_est_standard` — conservée à l'identique, voir
    # lancer_claude), si tete_avant_traitement est None (hors dépôt git ou
    # essai à blanc), OU (issue #914) si c'est la REPRISE d'une session
    # interactive déjà amorcée — ce commit a DÉJÀ été fait au tout premier
    # lancement, le refaire mélangerait le travail de CCL fait avant le
    # redémarrage dans la « sauvegarde ».
    commit_sauvegarde_watcher: str | None = None
    backup_watcher_nouveaux_suivis: tuple[str, ...] = ()
    cmd_backup_personnalisee = bool(CFG.cmd_backup) and not _cmd_backup_est_standard(CFG.cmd_backup)
    if reprise_interactive_vivante:
        etat_initial = _lire_etat_initial_interactif(CFG.nom, numero)
        if etat_initial is not None:
            tete_avant_traitement, commit_sauvegarde_watcher, backup_watcher_nouveaux_suivis = etat_initial
        else:
            # Repli best-effort (issue #914) : état initial introuvable
            # (écriture ratée au premier lancement, ou fichier antérieur à
            # cette issue) — on ne peut pas reconstituer la référence
            # d'origine avec certitude, mais on ne refait SURTOUT PAS de
            # commit de sauvegarde pour autant (ce serait exactement l'effet
            # de bord à corriger). `tete_avant_traitement`/
            # `commit_sauvegarde_watcher` restent None : les contrôles qui
            # en dépendent s'effacent proprement plutôt que d'afficher une
            # référence fausse.
            log.warning(
                f"  ⚠ Issue #{numero} : reprise d'une session interactive sans état "
                f"initial persisté — référence « depuis la sauvegarde » indisponible "
                f"pour ce traitement (issue #914)."
            )
    elif tete_avant_traitement is not None and not cmd_backup_personnalisee:
        commit_sauvegarde_watcher, backup_watcher_nouveaux_suivis = \
            _commit_sauvegarde_watcher(numero, titre, cwd_effectif)

    # TIMEOUT_suggéré et estimation de durée en vigueur AU LANCEMENT (issue
    # #845) : figés ici, AVANT toute tentative, pour l'historique des durées —
    # voir docstring ci-dessus. `estimer_duree` est la MÊME fonction que celle
    # utilisée par l'interface (badge de fiabilité, app/issues.py), déplacée
    # dans watcher.py pour que les deux lectures restent garanties identiques.
    type_issue_lancement = deduire_type_issue(titre, body)
    mode_calib_lancement = _etiquette_calibration(mode)
    complexite_lancement = extraire_complexite(body)
    timeout_suggere_lancement = lire_timeout_suggere(
        CFG.nom, type_issue_lancement, mode_calib_lancement, complexite_lancement, body)
    estimation_lancement = estimer_duree(
        _charger_historique(), CFG.nom, type_issue_lancement, mode_calib_lancement,
        complexite_lancement)

    return (est_relance, debut_traitement, nb_projets_actifs_debut,
            empreinte_configs_avant, tete_avant_traitement,
            timeout_suggere_lancement, estimation_lancement,
            commit_sauvegarde_watcher, backup_watcher_nouveaux_suivis)


# Ligne de verdict du gabarit de prompt (issue #764, remplace la détection
# par caractère ✅/❌ en tête de ligne de #757). Constat de l'étude #762 :
# chercher un caractère en tête de ligne dans un rapport rédigé LIBREMENT
# reste ambigu — un ❌ cité dans un extrait ou une liste de cas peut, par
# accident de mise en forme, se retrouver en tête de ligne (faux positif déjà
# constaté). Le gabarit impose désormais une ligne de verdict AUTONOME, sur
# le motif MARQUEUR_VERDICT_SUCCES/ECHEC — match exigé sur la LIGNE ENTIÈRE
# (espaces de bordure tolérés), jamais un simple préfixe : une consigne de
# prompt qui CITE le motif au milieu d'une phrase (voir le gabarit) n'est
# ainsi jamais prise pour un verdict.
_RE_LIGNE_VERDICT = re.compile(
    r'^[ \t]*(' + re.escape(MARQUEUR_VERDICT_SUCCES) + '|' + re.escape(MARQUEUR_VERDICT_ECHEC) + r')[ \t]*$',
    re.MULTILINE,
)

# Assouplissement ÉTROIT (issue #777, incident chesscoach #123) : une tâche
# pourtant terminée a été classée en échec parce que l'agent a écrit une
# phrase d'introduction suivie, SUR LA MÊME LIGNE, du marqueur de clôture —
# cette ligne ne matchait alors plus `_RE_LIGNE_VERDICT` (qui exige la ligne
# ENTIÈRE). Ce motif-ci tolère du texte AVANT le marqueur, mais reste
# restreint à la toute PREMIÈRE ligne de `sortie` (celle qui, par gabarit de
# prompt, doit OUVRIR la réponse — décision #763) : jamais appliqué plus loin
# dans le texte. C'est cette restriction de PORTÉE (première ligne
# uniquement), et non une tolérance de motif plus large, qui empêche de
# retomber dans le défaut corrigé par #762/#763/#764 — un marqueur cité dans
# un exemple ou employé comme puce de liste, TOUJOURS situé après la première
# ligne dans un rapport bien formé, ne matche donc jamais ici.
_RE_PREMIERE_LIGNE_VERDICT = re.compile(
    r'^.*(' + re.escape(MARQUEUR_VERDICT_SUCCES) + '|' + re.escape(MARQUEUR_VERDICT_ECHEC) + r')[ \t]*$'
)


def _verdict_final(sortie: str) -> str | None:
    """Retourne MARQUEUR_VERDICT_SUCCES ou MARQUEUR_VERDICT_ECHEC, ou None si
    aucun verdict reconnu.

    Deux niveaux, dans cet ordre :
    1. La toute PREMIÈRE ligne de `sortie` (après suppression des blancs de
       bordure) est testée en PRIORITÉ via `_RE_PREMIERE_LIGNE_VERDICT` — motif
       assoupli (issue #777) qui tolère du texte avant le marqueur, tant que
       celui-ci clôt cette ligne précise. Couvre aussi bien le cas nominal
       (ligne entièrement dédiée, texte avant vide) que le cas assoupli (texte
       d'intro sur la même ligne, incident chesscoach #123).
    2. Seulement si cette première ligne ne contient aucun marqueur, on
       retombe sur `_RE_LIGNE_VERDICT` (issue #764) appliqué au texte entier :
       PREMIÈRE ligne AUTONOME (ligne entière, pas de préfixe) trouvée plus
       loin — cas d'un rapport dont la ligne de clôture arrive après un saut
       de ligne initial inattendu. On garde la PREMIÈRE occurrence (issue
       #764/#763, pas la dernière) : le gabarit impose que le verdict ouvre la
       réponse, une occurrence plus loin ne peut provenir que d'une citation
       ou d'un tour tardif (cas #580/#581) qui ne doit jamais l'emporter."""
    correspondance = _position_verdict(sortie)
    return correspondance[1] if correspondance else None


def _position_verdict(sortie: str) -> tuple[int, str] | None:
    """Position de début (dans `sortie`, texte BRUT non strippé) et valeur
    (MARQUEUR_VERDICT_SUCCES/ECHEC) de la ligne de verdict retenue par
    `_verdict_final` ci-dessus — même ordre de priorité, factorisé ici pour
    être réutilisé par `_isoler_rapport` (issue #957), qui a besoin de la
    POSITION (pas seulement de la valeur) pour couper `sortie` au bon
    endroit. None si aucun verdict n'est reconnu."""
    decalage = len(sortie) - len(sortie.lstrip())
    premiere_ligne = sortie[decalage:].split("\n", 1)[0]
    correspondance = _RE_PREMIERE_LIGNE_VERDICT.match(premiere_ligne)
    if correspondance:
        return decalage, correspondance.group(1)
    correspondance = _RE_LIGNE_VERDICT.search(sortie)
    return (correspondance.start(), correspondance.group(1)) if correspondance else None


# Ligne de résumé imposée par le gabarit juste après le verdict ("✅ Tâche
# terminée — ..." / "❌ ..." — voir le gabarit de prompt de `lancer_claude`) :
# l'émoji est garanti par le gabarit quelle que soit la LANGUE dans laquelle
# l'agent rédige le reste du rapport — ancre indépendante de la langue, donc
# utilisable pour repérer où le vrai rapport commence (issue #957).
_RE_LIGNE_RESUME = re.compile(r'^[ \t]*[✅❌]', re.MULTILINE)


def _isoler_rapport(sortie: str) -> str:
    """Isole le rapport de clôture réel au sein de `sortie` brute, en
    écartant les messages parasites d'arrière-plan qui peuvent l'entourer
    (issue #957, suite de #580/#581 : `claude --print` reste vivant le temps
    qu'une tâche lancée en arrière-plan — suite de tests complète, sous-agent
    — se termine et notifie CCL, qui peut alors émettre un tour
    supplémentaire). Contrairement au garde-fou #581 (`_verdict_final` seul),
    qui ne détecte que l'ABSENCE totale de ligne de verdict (parasite ayant
    ÉCRASÉ tout le rapport), cette fonction traite le cas où le vrai rapport
    est toujours présent mais ENTOURÉ de parasite :
    - AVANT la ligne de verdict (CCL a conclu un tour précédent sur une
      phrase d'attente avant que le vrai rapport ne soit prêt) ;
    - ENTRE cette ligne et le résumé ✅/❌ qui doit la suivre immédiatement
      (même cause — la phrase d'attente s'intercale) ;
    - APRÈS la fin structurelle du gabarit (dernier bloc
      `<details>...</details>`) — notification tardive reçue après le
      rapport final.
    Repli INCHANGÉ (retourne `sortie` telle quelle) si aucun verdict n'est
    reconnu — ex. rapport de diagnostic sans gabarit imposé (`prompt_perso`),
    ou cas #581 déjà traité en amont (verdict absent ⇒ jamais appelée ici,
    voir `_executer_une_tentative`)."""
    position = _position_verdict(sortie)
    if position is None:
        return sortie
    debut, _ = position
    rapport = sortie[debut:]

    fin_ligne_verdict = rapport.find("\n")
    if fin_ligne_verdict == -1:
        return rapport
    ligne_verdict = rapport[:fin_ligne_verdict + 1]
    apres_verdict = rapport[fin_ligne_verdict + 1:]

    correspondance_resume = _RE_LIGNE_RESUME.search(apres_verdict)
    if correspondance_resume:
        apres_verdict = apres_verdict[correspondance_resume.start():]

    rapport = ligne_verdict + apres_verdict
    fin_details = rapport.rfind("</details>")
    if fin_details != -1:
        fin = fin_details + len("</details>")
        if fin < len(rapport) and rapport[fin] == "\n":
            fin += 1  # garde le saut de ligne naturel qui clôt le gabarit
        rapport = rapport[:fin]
    return rapport


def _detecter_erreur_bloquante(stderr_brut: str | None) -> str | None:
    """Reconnaît une erreur BLOQUANTE (clé révoquée, quota/crédit épuisé...)
    dans le flux d'erreur RÉEL du process (issue #760, restreint #761).
    Logique commune aux deux agents : seules les signatures varient, via
    AGENTS_CONNUS[CFG.agent]['signatures_erreur_bloquante'] (absente ou vide
    pour un agent qui n'en définit aucune — retourne alors toujours None).

    `stderr_brut` : stderr effectivement émis par le process `claude`/`vibe`
    lui-même (voir `_executer_une_tentative`, qui ne le fournit QUE pour une
    tentative ayant échoué au niveau du process — code de retour non nul,
    timeout, binaire introuvable — jamais pour une tentative reclassée en
    échec après coup par les garde-fous #581/#757, où la « sortie » n'est
    alors que le rapport rédigé par l'agent, pas une erreur émise par l'outil.
    Issue #761 : une erreur d'authentification ou de quota est émise par
    l'outil lui-même, jamais rédigée par l'agent — chercher ces signatures
    dans son rapport (cas #581/#757 ci-dessus) déclenchait un arrêt définitif
    à tort dès qu'un rapport mentionnait un terme technique ordinaire
    (authentification, quota disque, code retour HTTP...). `None` ici
    signifie qu'aucun stderr réel n'est disponible pour cette tentative —
    retourne alors toujours None, sans chercher ailleurs.

    Distinct de verifier_preflight_token (sonde best-effort AVANT la
    première tentative, qui ne fait que journaliser un avertissement sans
    rien arrêter) : ce détecteur-ci tourne APRÈS chaque tentative échouée et,
    s'il reconnaît une signature, déclenche un arrêt DÉFINITIF immédiat du
    traitement (voir _gerer_erreur_bloquante) — ce type d'erreur ne se
    résorbe pas en retentant, contrairement à un timeout ou un refus
    ponctuel.

    Retourne la signature reconnue (incluse telle quelle dans le commentaire
    de clôture), ou None si aucune ne correspond."""
    if not stderr_brut:
        return None
    signatures = AGENTS_CONNUS[CFG.agent].get("signatures_erreur_bloquante") or ()
    stderr_minuscule = stderr_brut.lower()
    for signature in signatures:
        if signature in stderr_minuscule:
            return signature
    return None


# Seuil (secondes) en-dessous duquel une tentative ÉCHOUÉE est jugée
# anormalement rapide (issue #763, incident #762 : trois tentatives
# consécutives échouées en MOINS DE DIX SECONDES chacune, parce que l'agent
# n'était pas authentifié sur la machine — un problème d'environnement,
# jamais résolu en retentant, que le pré-vol de vocabulaire n'avait pas su
# reconnaître). 10s retenu directement d'après ce constat ("moins de dix
# secondes") et confirmé en conditions réelles : une sonde d'authentification
# manquante échoue en ~0,8s (voir SIGNATURES_TOKEN_EXPIRE/"no messages
# returned"), un binaire introuvable échoue quasi instantanément
# (FileNotFoundError, avant même le lancement du process) — contre largement
# plus de dix secondes pour la moindre tentative ayant réellement sollicité
# l'agent (au moins un aller-retour LLM complet, nécessaire pour produire
# jusqu'au rapport de clôture imposé par le gabarit de prompt). Aucun échec
# légitime connu ne descend sous ce seuil : les dépassements de délai
# (`Timeout après <N>s`) sont par construction aussi longs que `timeout`
# (toujours ≥ plusieurs minutes en pratique — voir PLANCHER_TIMEOUT_ECRITURE),
# et les deux autres causes rapides connues (binaire introuvable,
# authentification absente) relèvent elles aussi d'un problème
# d'environnement, donc du même traitement par ce garde-fou.
SEUIL_DUREE_TENTATIVE_ANORMALE_S = 10


def _duree_tentative_anormale(stderr_brut: str | None, sortie: str, duree_tentative: float) -> bool:
    """True si la tentative ÉCHOUÉE qui vient de se terminer l'a fait en
    moins de `SEUIL_DUREE_TENTATIVE_ANORMALE_S` (issue #763) — signe qu'aucun
    travail réel n'a pu avoir lieu (problème d'environnement : authentification
    absente, binaire introuvable ou cassé...), pas d'une tâche difficile.

    Restreint à `stderr_brut` non None, exactement comme
    `_detecter_erreur_bloquante` ci-dessus : un rapport rédigé par l'agent et
    reclassé en échec après coup par les garde-fous #581/#757 implique, lui,
    un aller-retour LLM réel (jamais anormalement rapide) — seul un échec
    constaté au niveau du PROCESS (code de retour non nul, timeout, binaire
    introuvable) peut légitimement l'être. `sortie.startswith("Timeout
    après")` est en plus exclu explicitement : un dépassement de délai est
    par nature aussi long que `timeout`, jamais anormalement rapide, mais ce
    garde-fou ne doit pas en dépendre pour rester vrai même avec un `timeout`
    configuré de façon pathologique."""
    if stderr_brut is None:
        return False
    if sortie.startswith("Timeout après"):
        return False
    return duree_tentative < SEUIL_DUREE_TENTATIVE_ANORMALE_S


def _detecter_cause_connue_echec_rapide(sortie: str) -> tuple[str, str] | None:
    """Reconnaît, best-effort, la cause d'une tentative anormalement rapide
    (issue #779, incident chesscoach #126) à partir de signatures CONNUES
    présentes dans `sortie` — contrairement à `_detecter_erreur_bloquante`,
    ne décide JAMAIS d'un arrêt (déjà acquis à ce stade par
    `_duree_tentative_anormale`) : affine seulement le message affiché par
    `_gerer_tentative_anormalement_rapide`, qui pointait jusqu'ici vers
    l'authentification quelle que soit la cause réelle.

    Retourne (cause, remède) dès la première signature reconnue, ou None si
    aucune ne correspond — l'appelant garde alors le texte générique
    existant. Deux familles de signatures, dans cet ordre :
    1. "binaire introuvable" : agnostique de l'agent, dérivée directement du
       message déjà posé par `AGENTS_CONNUS[agent]["msg_binaire_introuvable"]`
       (voir son unique point d'émission, l'except FileNotFoundError de
       `lancer_claude`) plutôt que dupliquée ici en dur.
    2. `AGENTS_CONNUS[agent]["causes_connues_echec_rapide"]` : signatures
       propres à l'agent (ex. la bascule d'interface de Vibe, issue #779).

    Comme SIGNATURES_ERREUR_BLOQUANTE_*, cette table est un CONFORT de
    diagnostic, pas un mécanisme sur lequel s'appuyer : elle vieillira avec
    les versions des outils (le pré-vol d'authentification en est déjà la
    preuve) — le texte générique reste le repli, jamais remplacé en dur."""
    agent = AGENTS_CONNUS[CFG.agent]
    sortie_minuscule = sortie.lower()
    msg_introuvable = agent.get("msg_binaire_introuvable")
    if msg_introuvable and msg_introuvable.lower() in sortie_minuscule:
        return (
            "binaire introuvable",
            f"vérifier que `{agent['binaire']}` est installé et accessible "
            f"depuis le PATH de ce watcher.",
        )
    for signature, cause, remede in agent.get("causes_connues_echec_rapide", ()):
        if signature in sortie_minuscule:
            return (cause, remede)
    return None


# Marqueur partagé (issue #781) : introduit devant la fin brute de la sortie
# capturée, à la fois dans les deux `sortie` reconstruits ci-dessous
# (garde-fous #581/#757) et dans `_gerer_verdict_illisible_avec_commits`, qui
# s'appuie sur lui pour isoler cette fin brute de l'hypothèse de texte qui la
# précède (celle-ci n'a plus sa place une fois que des commits sont déjà
# présents — voir cette fonction).
_MARQUEUR_FIN_BRUTE_SORTIE = "Fin brute de la sortie capturée (issue #777) : "


def _executer_une_tentative(numero: int, titre: str, body: str, dry_run: bool, mode: str,
                             timeout: int, modele: str, perimetre_effectif: str,
                             cwd_effectif: Path, verrou, chemin_scratch: Path | None,
                             chemin_worktree: Path | None, empreinte_configs_avant: tuple[dict, float] | None,
                             tentative: int, max_tentatives: int | None = None,
                             tete_avant_traitement: str | None = None,
                             worktree_repris: bool = False,
                             commits_ecart_worktree: int = 0,
                             chemin_outil_lecture_exec: Path | None = None,
                             commit_sauvegarde_watcher: str | None = None,
                             backup_watcher_nouveaux_suivis: tuple[str, ...] = ()
                             ) -> tuple[bool, str, str | None, float, bool]:
    """Une tentative `lancer_claude`, garde-fou de format de clôture (#581) et
    restauration best-effort des configs/*.conf modifiés (#318/#327).

    chemin_outil_lecture_exec (issue #833) : simplement transmis à
    `lancer_claude` — voir sa docstring (phrase complémentaire de la clause
    de périmètre pour le dossier du projet ajouté en lecture et exécution
    seulement).

    max_tentatives / tete_avant_traitement (issue #689) : simplement transmis
    à `lancer_claude` — voir sa docstring pour le rôle de ces deux valeurs
    (clause « tentative précédente probable » injectée dans le prompt à
    partir de la tentative 2).

    worktree_repris / commits_ecart_worktree (issue #725) : simplement
    transmis à `lancer_claude` — voir sa docstring (clause « worktree repris
    d'une relance » injectée dans le prompt).

    commit_sauvegarde_watcher / backup_watcher_nouveaux_suivis (issue #846) :
    simplement transmis à `lancer_claude` — voir sa docstring (choix du
    texte de consigne de sauvegarde selon que le watcher l'a déjà faite ou
    non). Figés une seule fois par `_demarrer_traitement`, donc identiques à
    CHAQUE tentative d'un même traitement (y compris les tentatives ≥2).

    `duree_tentative` (issue #763) : durée en secondes du seul appel à
    `lancer_claude` ci-dessous (hors reclassifications #581/#757 et
    restauration des configs, négligeables) — sert à `_duree_tentative_anormale`
    côté appelant. Mesurée même en dry-run (où elle vaut ~0, sans
    conséquence : `lancer_claude` y retourne toujours `succes=True`, qui ne
    passe jamais par ce garde-fou — voir la boucle de tentatives).

    `verdict_absent` (issue #777) : True uniquement quand le garde-fou #581
    ci-dessous a reclassé cette tentative en échec faute de LIGNE de verdict
    lisible — distinct d'un échec déjà constaté au niveau du process
    (`stderr_brut` non None) ou d'un verdict d'échec explicite (#757). Sert à
    l'appelant pour décider de ne PAS enchaîner les tentatives restantes
    quand le worktree contient déjà des commits au-delà de la sauvegarde
    (incident chesscoach #123 : travail fait, rapport illisible, 3
    tentatives identiques lancées en pure perte).

    Retourne (succes, sortie, stderr_brut, duree_tentative, verdict_absent)."""
    debut_tentative = time.monotonic()
    succes, sortie = lancer_claude(numero, titre, body, dry_run, mode,
                                   timeout, modele,
                                   perimetre=perimetre_effectif, cwd=cwd_effectif,
                                   verrou=verrou, chemin_scratch=chemin_scratch,
                                   chemin_worktree=chemin_worktree,
                                   tentative=tentative, max_tentatives=max_tentatives,
                                   tete_avant_traitement=tete_avant_traitement,
                                   worktree_repris=worktree_repris,
                                   commits_ecart_worktree=commits_ecart_worktree,
                                   chemin_outil_lecture_exec=chemin_outil_lecture_exec,
                                   commit_sauvegarde_watcher=commit_sauvegarde_watcher,
                                   backup_watcher_nouveaux_suivis=backup_watcher_nouveaux_suivis)
    duree_tentative = time.monotonic() - debut_tentative

    # Conservation intégrale de la sortie de l'agent (issue #1002, diagnostic
    # #1000, incident alchess #416) : AVANT toute analyse de `sortie` — y
    # compris les deux reclassifications #581/#757 juste en dessous, qui
    # TRONQUENT `sortie` (LIMITE_STDERR_LOG) dès qu'un verdict est absent ou
    # explicitement d'échec — pour qu'une tentative dont le rapport dépasse
    # cette limite reste intégralement relisible après coup. `dry_run` exclu
    # (comme le reste des garde-fous ci-dessous) : sa sortie fixe ne vient
    # d'aucun agent réel, rien à conserver.
    if not dry_run:
        chemin_sortie_conservee = _conserver_sortie_tentative(numero, tentative, sortie)
        if chemin_sortie_conservee is not None:
            log.info(
                f"  Sortie complète de la tentative {tentative} conservée : "
                f"{chemin_sortie_conservee}"
            )

    # `stderr_brut` (issue #761) : capturé ICI, AVANT les deux reclassifications
    # #581/#757 ci-dessous qui peuvent écraser `sortie` par un message
    # embarquant un extrait du RAPPORT de l'agent (pas une erreur du process).
    # None si `succes` est encore True à ce stade (process terminé
    # proprement, `sortie` = stdout de l'agent) — seul un `succes` déjà False
    # ICI garantit que `sortie` est le texte réellement émis par le process
    # (stderr, timeout, binaire introuvable, mode agent indisponible... voir
    # `lancer_claude`), jamais rédigé par l'agent. Transmis tel quel à
    # `_detecter_erreur_bloquante` par l'appelant, qui ne doit JAMAIS chercher
    # ses signatures dans le rapport de l'agent (issue #761, point 3).
    stderr_brut = sortie if not succes else None

    # Garde-fou de format (issue #581, mis à jour par #764) : le prompt
    # standard impose une ligne de verdict dédiée (voir `_RE_LIGNE_VERDICT`
    # — ligne HTML invisible, distincte selon succès/échec). Cause racine
    # #581 : un sous-agent d'exploration lancé en arrière-plan par claude
    # (Task/Agent tool) peut terminer APRÈS que claude ait déjà produit ce
    # rapport final conforme — `claude --print` reste alors vivant le temps
    # de traiter cette notification tardive et émet un tour supplémentaire
    # (simple note de suivi, hors format), qui ÉCRASE le rapport conforme
    # dans le stdout capturé ci-dessus : exit code 0, donc `succes=True`,
    # mais contenu hors-sujet/hors-format — cas vécu sur #580, rapport réel
    # jamais posté nulle part. Avant #764, la détection tolérait un marqueur
    # présent n'importe où dans le texte (pour laisser passer une courte
    # phrase d'intro avant le rapport) ; `_verdict_final` ne retenant
    # désormais que la PREMIÈRE ligne de verdict, cette tolérance n'a plus
    # besoin d'être gérée ici — seule l'ABSENCE totale de ligne de verdict
    # (cas #580) déclenche ce garde-fou. dry_run exclu : sa sortie fixe
    # ("[DRY-RUN] ...") ne respecte jamais ce format et ne passe de toute
    # façon jamais par `commenter_resultat_avec_retry`.
    verdict_absent = False
    if succes and not dry_run and _verdict_final(sortie) is None:
        log.warning(
            f"  ✗ Tentative {tentative} : sortie de claude sans aucune "
            f"ligne de verdict de clôture — probablement une réponse "
            f"tardive (sous-agent en arrière-plan terminé après le "
            f"rapport final, issue #581) ayant écrasé le vrai rapport. "
            f"Traitée comme un échec de cette tentative."
        )
        succes = False
        verdict_absent = True
        sortie = (
            "Sortie de claude sans aucune ligne de verdict de clôture "
            "attendue (ni succès ni échec) — probablement une réponse "
            "tardive émise après la fin réelle du traitement (ex. "
            "notification d'un sous-agent en arrière-plan terminé après le "
            "rapport final), qui a écrasé la vraie réponse dans la sortie "
            f"capturée (issue #581). {_MARQUEUR_FIN_BRUTE_SORTIE}"
            f"{sortie.strip()[-LIMITE_STDERR_LOG:]}"
        )

    # Garde-fou de VALEUR du verdict (issue #757, mis à jour par #764) :
    # #581 ci-dessus ne vérifie que la PRÉSENCE d'une ligne de verdict,
    # jamais sa valeur. Une tentative qui échoue, le rapporte fidèlement
    # (ligne d'échec en tête de son rapport de clôture), et se termine avec
    # un code de retour 0 (sortie propre après un refus de permission ou de
    # périmètre, par exemple) passait jusqu'ici le garde-fou #581 et restait
    # classée en succès. On ne retient que la ligne de verdict (voir
    # `_RE_LIGNE_VERDICT`) : un motif d'échec cité ailleurs dans le texte
    # (extrait, explication, liste de cas) ne doit pas valoir verdict. Un
    # code de retour non nul reste un échec quel que soit le verdict — ce
    # bloc ne peut donc qu'aggraver `succes` (jamais le repasser à True) et
    # n'intervient que si le garde-fou #581 ci-dessus n'a pas déjà tranché.
    if succes and not dry_run and _verdict_final(sortie) == MARQUEUR_VERDICT_ECHEC:
        log.warning(
            f"  ✗ Tentative {tentative} : code de retour 0 mais verdict "
            f"final d'échec en tête de la ligne de clôture — l'agent "
            f"rapporte lui-même un échec (issue #757). Traitée comme un "
            f"échec de cette tentative."
        )
        succes = False
        sortie = (
            "Code de retour 0 mais verdict final d'échec : l'agent a "
            "rapporté un échec explicite dans la ligne de clôture de son "
            f"rapport (issue #757). {_MARQUEUR_FIN_BRUTE_SORTIE}"
            f"{sortie.strip()[-LIMITE_STDERR_LOG:]}"
        )

    if empreinte_configs_avant is not None:
        _restaurer_configs_modifies(numero, empreinte_configs_avant)

    return succes, sortie, stderr_brut, duree_tentative, verdict_absent


def _verifier_violation_scratch(numero: int, titre: str, labels: list[str],
                                 cwd_effectif: Path, statut_rep_travail_avant: dict | None) -> bool:
    """Garde-fou technique niveau 2 (issue #327) : après une tentative en
    lecture active, vérifie qu'aucune écriture n'a eu lieu dans le projet hors
    scratch. Détecté ⇒ échec DÉFINITIF immédiat (pas de nouvelle tentative —
    contrairement aux autres échecs, retenter risquerait de répéter la même
    violation), needs-human, sur le même modèle que l'abandon REPO_CIBLE
    invalide de `_resoudre_contexte_execution`. Retourne True si une violation
    a été détectée et traitée (l'appelant doit alors retourner immédiatement),
    False sinon — y compris hors lecture active, où `statut_rep_travail_avant`
    vaut None."""
    if statut_rep_travail_avant is None:
        return False

    chemins_restaures = _restaurer_rep_travail_modifie(numero, cwd_effectif, statut_rep_travail_avant)
    if not chemins_restaures:
        return False

    log.error(
        f"  ✗ Issue #{numero} : lecture active — écriture détectée dans le "
        f"projet hors scratch ({', '.join(chemins_restaures)}) — restaurée, "
        f"échec définitif (garde-fou niveau 2, issue #327)."
    )
    commenter_issue(
        numero,
        f"❌ Lecture active : écriture détectée dans le projet hors scratch — restaurée.\n\n"
        f"Fichier(s) concerné(s) : `{', '.join(chemins_restaures)}`\n\n"
        f"Garde-fou niveau 2 (empreinte REP_TRAVAIL avant/après, issue #327) déclenché : "
        f"la consigne de confinement au dossier scratch n'a pas été respectée malgré le "
        f"garde-fou de prompt (niveau 1). Le projet a été restauré à son état d'avant "
        f"traitement. Intervention humaine requise. Label `{LABEL_ECHEC}` posé : cette "
        f"issue ne sera plus retraitée automatiquement tant que le label n'est pas retiré "
        f"manuellement."
    )
    ajouter_label(numero, LABEL_ECHEC)
    notifier(
        labels,
        titre=f"❌ {CFG.nom} #{numero} — lecture active : écriture hors scratch",
        message=f"'{titre}' : écriture détectée hors scratch en lecture active, projet restauré.",
        urgence_bureau="critical",
        numero=numero,
    )
    notifier_fin_sse(numero)
    # PAS de retrait de issues_en_cours (issue #576) : `needs-human`
    # posé, l'issue reste suivie tant que le label n'est pas
    # retiré. Mode lecture active (jamais MODE_ECRITURE ici,
    # cf. `statut_rep_travail_avant` posé uniquement pour ce
    # mode) : n'occupe donc jamais de place MAX_WRITE_PARALLELE.
    return True


def _verifier_violation_outil(numero: int, titre: str, labels: list[str], mode: str,
                               chemin_outil_lecture_exec: Path | None,
                               statut_outil_avant: dict | None) -> bool:
    """Garde-fou technique (issue #833, même esprit que `_verifier_violation_scratch`
    #327 ci-dessus, dont il réutilise la restauration) : après CHAQUE tentative,
    dans les TROIS modes, vérifie qu'aucune écriture n'a eu lieu dans le dossier
    du projet ajouté au contexte en lecture et exécution seulement (REP_TRAVAIL
    disjoint de REPO_CIBLE). Détecté ⇒ échec DÉFINITIF immédiat (pas de nouvelle
    tentative), needs-human, commentaire et notification dédiés. Retourne True
    si une violation a été détectée et traitée (l'appelant doit alors retourner
    immédiatement), False sinon — y compris quand `chemin_outil_lecture_exec`
    ou `statut_outil_avant` vaut None (rien à contrôler : projet à périmètre
    fixe, REP_TRAVAIL identique/imbriqué, dossier non-git, ou dry-run)."""
    if chemin_outil_lecture_exec is None or statut_outil_avant is None:
        return False

    chemins_restaures = _restaurer_rep_travail_modifie(numero, chemin_outil_lecture_exec, statut_outil_avant)
    if not chemins_restaures:
        return False

    log.error(
        f"  ✗ Issue #{numero} : écriture détectée dans le code de l'outil "
        f"({chemin_outil_lecture_exec}, dossier en lecture seule) : "
        f"{', '.join(chemins_restaures)} — restaurée, échec définitif "
        f"(garde-fou issue #833)."
    )
    commenter_issue(
        numero,
        f"❌ Écriture détectée dans le code de l'outil — dossier en lecture seule.\n\n"
        f"Le dossier du projet lui-même (`{chemin_outil_lecture_exec}`) est ajouté au "
        f"périmètre dynamique de cette issue en LECTURE et EXÉCUTION SEULEMENT "
        f"(REP_TRAVAIL disjoint de `REPO_CIBLE`, issue #833) — toute écriture y est "
        f"interdite.\n\n"
        f"Fichier(s) concerné(s) : `{', '.join(chemins_restaures)}`\n\n"
        f"Restauré à son état d'avant traitement. Intervention humaine requise. "
        f"Label `{LABEL_ECHEC}` posé : cette issue ne sera plus retraitée "
        f"automatiquement tant que le label n'est pas retiré manuellement."
    )
    ajouter_label(numero, LABEL_ECHEC)
    notifier(
        labels,
        titre=f"❌ {CFG.nom} #{numero} — écriture dans le code de l'outil (lecture seule)",
        message=f"'{titre}' : écriture détectée dans le dossier du projet (lecture seule), restauré.",
        urgence_bureau="critical",
        numero=numero,
    )
    notifier_fin_sse(numero)
    # PAS de retrait de issues_en_cours (issue #576) : `needs-human` posé,
    # l'issue reste suivie tant que le label n'est pas retiré. Contrairement
    # à `_verifier_violation_scratch` (jamais MODE_ECRITURE), ce garde-fou
    # s'applique aussi en mode écriture : une place MAX_WRITE_PARALLELE doit
    # alors rester occupée, même traitement que _gerer_abandon_max_essais.
    if mode == MODE_ECRITURE:
        _issue_write_bloquee_ajouter(numero)
    return True


def _avertissement_succes_sans_commit(numero: int, mode: str, dry_run: bool,
                                       cwd_effectif: Path,
                                       tete_avant_traitement: str | None,
                                       commit_sauvegarde_watcher: str | None) -> str:
    """Signalement best-effort (issue #764, étude #762 ; corrigé #856) d'un
    verdict de succès en mode écriture qui ne laisse AUCUN commit propre à
    la tâche. Jamais une décision : ce cas peut être parfaitement légitime
    (tâche n'impliquant pas d'écriture, bug non reproductible, correctif
    déjà présent) ou révéler un agent qui se déclare satisfait sans rien
    avoir produit — on ne peut pas trancher automatiquement, donc on se
    contente de le relever pour que la relecture humaine s'y arrête. Aucune
    tentative supplémentaire, aucun label, aucune incidence sur le succès.

    Portée stricte : MODE_ECRITURE hors dry-run uniquement — `None` sinon,
    y compris `tete_avant_traitement` absent (seul mode où `_demarrer_
    traitement` le renseigne). Les modes lecture seule et lecture active
    n'attendent aucun commit.

    `commit_sauvegarde_watcher` (issue #846, correction #856) : hash EXACT du
    commit de sauvegarde si le watcher en a réellement fait un pour CE
    traitement (voir `_commit_sauvegarde_watcher`/`_demarrer_traitement`),
    `None` sinon — notamment pour un projet à `CMD_BACKUP` personnalisée (ex.
    alchess, voir `_cmd_backup_est_standard`), qui ne produit aucun commit de
    sauvegarde git. Seul CE commit, identifié par son hash, est exclu du
    décompte des commits de la tâche — plus aucune hypothèse de POSITION
    (« le premier commit après `tete_avant_traitement` est forcément la
    sauvegarde ») : c'était le défaut de #764, qui faisait prendre l'unique
    commit de correctif d'alchess pour une sauvegarde et déclenchait ce
    signalement à tort sur 6 rapports sur 8 (issue #856). Si aucun commit de
    sauvegarde n'est connu, TOUS les commits trouvés comptent pour la tâche.

    Capture best-effort (`git rev-list`) : toute erreur (dépôt inaccessible,
    commande indisponible...) ne prive que de ce signalement, jamais de la
    clôture par ailleurs réussie — retourne "" dans ce cas.

    Retourne un avertissement à insérer dans le commentaire de clôture, ou
    "" si rien à signaler."""
    if mode != MODE_ECRITURE or dry_run or tete_avant_traitement is None:
        return ""
    try:
        resultat = subprocess.run(
            ["git", "rev-list", "--reverse", f"{tete_avant_traitement}..HEAD"],
            cwd=cwd_effectif, capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=30,
        )
        if resultat.returncode != 0:
            return ""
        commits = [ligne for ligne in resultat.stdout.splitlines() if ligne.strip()]
    except (OSError, subprocess.SubprocessError):
        return ""

    commits_tache = [c for c in commits if c != commit_sauvegarde_watcher]
    if commits_tache:
        return ""

    log.warning(
        f"  ⚠ Issue #{numero} : verdict de succès en mode écriture sans "
        f"aucun commit propre à la tâche (depuis {tete_avant_traitement[:12]}"
        f"{', hors commit de sauvegarde watcher ' + commit_sauvegarde_watcher[:12] if commit_sauvegarde_watcher else ''}"
        f") — peut être légitime ou révéler un agent qui se déclare "
        f"satisfait sans rien avoir produit. Signalé pour relecture humaine "
        f"(issue #764/#856), sans incidence sur le succès."
    )
    return (
        "\n\n**Aucun commit sur cette tâche** — ce traitement en mode "
        "écriture s'est conclu par un succès sans qu'aucun commit propre à "
        "la tâche n'ait été créé. C'est normal si l'agent a conclu qu'il "
        "n'y avait rien à modifier ; sinon, relire le rapport ci-dessus "
        "pour vérifier ce qui s'est passé.\n"
    )


def _commits_au_dela_sauvegarde(cwd_effectif: Path, tete_avant_traitement: str | None,
                                 commit_sauvegarde_watcher: str | None) -> list[str]:
    """Liste (`hash court` + sujet, un par ligne) des commits créés depuis
    `tete_avant_traitement`, AU-DELÀ du commit de sauvegarde — issue #777,
    corrigé #856 : exclusion par HASH EXACT (`commit_sauvegarde_watcher`, cf.
    `_avertissement_succes_sans_commit` ci-dessus), plus par position — même
    défaut corrigé pour la même raison (projet à `CMD_BACKUP` personnalisée,
    ex. alchess, sans commit de sauvegarde git : l'ancien code écartait à
    tort le commit de correctif en le prenant pour la sauvegarde).

    Sert à `_gerer_verdict_illisible_avec_commits` : un verdict illisible
    (#581) alors que le worktree contient déjà de tels commits est le signe
    qu'un travail réel a probablement eu lieu — retenter répéterait ce
    travail en pure perte (incident chesscoach #123, 3 tentatives
    identiques).

    Best-effort, comme `_avertissement_succes_sans_commit` : `[]` si
    `tete_avant_traitement` est absent, si la commande échoue (dépôt
    inaccessible, timeout...), ou s'il n'y a rien au-delà de la
    sauvegarde — ne doit jamais faire échouer l'appelant."""
    if tete_avant_traitement is None:
        return []
    try:
        resultat = subprocess.run(
            ["git", "log", "--reverse", "--format=%H %h %s", f"{tete_avant_traitement}..HEAD"],
            cwd=cwd_effectif, capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=30,
        )
        if resultat.returncode != 0:
            return []
        lignes = [ligne for ligne in resultat.stdout.splitlines() if ligne.strip()]
    except (OSError, subprocess.SubprocessError):
        return []
    commits = []
    for ligne in lignes:
        sha_complet, _, reste = ligne.partition(" ")
        if sha_complet == commit_sauvegarde_watcher:
            continue
        commits.append(reste)
    return commits


def _finaliser_succes(numero: int, titre: str, body: str, labels: list[str], mode: str,
                       timeout: int, avertissement_conflit: str,
                       avertissement_worktree_deja_pris: str,
                       avertissement_worktree_repris: str, sortie: str,
                       debut_traitement: float, nb_projets_actifs_debut: int,
                       est_relance: bool, dry_run: bool, cwd_effectif: Path,
                       tete_avant_traitement: str | None,
                       tentative: int, timeout_suggere_lancement: float | None,
                       estimation_lancement: dict,
                       commit_sauvegarde_watcher: str | None = None) -> None:
    """Traitement d'une tentative réussie : commentaire de résultat (avec
    retry), fermeture de l'issue, historique des durées, calibration
    automatique du TIMEOUT et notification. Termine toujours le traitement de
    l'issue — l'appelant doit retourner immédiatement après l'appel.

    avertissement_worktree_repris (issue #725) : même esprit
    qu'avertissement_worktree_deja_pris — rend visible dans le compte-rendu
    de clôture qu'un worktree déjà existant a été repris pour cette issue
    (relance) plutôt que créé, et l'écart de commits avec master s'il y en a.

    dry_run / cwd_effectif / tete_avant_traitement (issue #764) : simplement
    transmis à `_avertissement_succes_sans_commit` ci-dessus.

    tentative / timeout_suggere_lancement / estimation_lancement (issue
    #845) : contexte de décision à journaliser dans l'historique des durées —
    `tentative` est le rang (1 = première) auquel ce succès a été obtenu ;
    les deux derniers sont les valeurs FIGÉES AU LANCEMENT (voir
    _demarrer_traitement), jamais recalculées ici.

    commit_sauvegarde_watcher (issue #846) : hash du commit de sauvegarde
    fait par le watcher pour ce traitement (None si non applicable ou en
    échec — voir `_demarrer_traitement`/`_commit_sauvegarde_watcher`). Sert
    de filet de sécurité : si le rapport de l'agent contient encore le
    placeholder littéral « [hash backup] » du gabarit de prompt (oubli de
    le remplacer malgré la consigne), on le substitue nous-mêmes ICI par le
    vrai hash avant publication — le rapport de clôture reflète alors
    TOUJOURS ce hash quand il est connu, sans dépendre uniquement de la
    fidélité de transcription de l'agent."""
    log.info(f"  ✓ Issue #{numero} traitée avec succès.")
    # Issue #957 : écarte tout message parasite d'arrière-plan (phrase
    # d'attente avant le rapport, notification tardive après) AVANT de
    # construire le commentaire publié — voir `_isoler_rapport`.
    sortie = _isoler_rapport(sortie)
    avertissement_sans_commit = _avertissement_succes_sans_commit(
        numero, mode, dry_run, cwd_effectif, tete_avant_traitement,
        commit_sauvegarde_watcher)
    avertissement_domaines = _avertissement_domaines(
        numero, body, mode, cwd_effectif, tete_avant_traitement)
    if commit_sauvegarde_watcher:
        sortie = sortie.replace("[hash backup]", commit_sauvegarde_watcher[:12])
    message_resultat = (
        f"{MARQUEUR_RESULTAT}\n## Résultat\n\n{avertissement_conflit}"
        f"{avertissement_worktree_deja_pris}{avertissement_worktree_repris}"
        f"{sortie}{avertissement_sans_commit}{avertissement_domaines}"
    )
    # Le commentaire de résultat est critique (issue #195) : on le
    # poste avec retry/backoff et on ne ferme l'issue QUE s'il a réussi.
    if not commenter_resultat_avec_retry(numero, message_resultat):
        # Échec réseau persistant : fermer l'issue effacerait
        # silencieusement le travail. On la laisse OUVERTE (ni `close`
        # ni label `done`) pour reprise au prochain cycle.
        #
        # Issue #952 (incident rummikub #265, 24/11/2026) : `commenter_
        # resultat_avec_retry` a déjà mis le texte COMPLET en attente durable
        # ci-dessus (plus de rapport perdu) — rejoué dès que `gh` répond de
        # nouveau, fermeture comprise (voir `_rejouer_une_publication`). On
        # NE retire PLUS `numero` de `issues_en_cours` ici (contrairement au
        # comportement d'avant #952) : sans ce maintien, l'issue restait
        # ouverte SANS AUCUN label et SANS commentaire de résultat détectable
        # (`resultat_deja_poste` faux) — le prochain cycle la croyait neuve et
        # relançait `claude` depuis zéro sur un travail déjà fait. Le garde
        # d'entrée de `_guards_precoces_et_bootstrap`
        # (`_publication_en_attente_pour`, action "commentaire_resultat")
        # couvre en plus le cas d'un redémarrage du watcher (issues_en_cours
        # reparti à vide) tant que le fichier en attente existe encore.
        log.error(
            f"  ✗ Commentaire de résultat #{numero} impossible après retries — "
            f"mis en attente durable, issue laissée OUVERTE pour republication "
            f"(pas de retraitement, pas de nouvelle exécution de claude)."
        )
        notifier(
            labels,
            titre=f"⚠️ {CFG.nom} #{numero} — résultat non posté",
            message=(f"'{titre}' traitée, mais le commentaire de résultat a échoué "
                     f"(réseau) — mis en attente, sera republié dès le retour du "
                     f"réseau."),
            urgence_bureau="critical",
            numero=numero,
        )
        if mode == MODE_ECRITURE:
            _issue_write_bloquee_ajouter(numero)
        return
    if not fermer_issue(numero):
        log.warning(f"  Fermeture de l'issue #{numero} incomplète (close/label) — sera retentée au prochain cycle via la garde d'idempotence.")
    _issues_en_cours_retirer(numero)
    # Historique des durées (issue #108) : durée réelle ACK → fermeture,
    # catégorisée par projet/type/mode, pour l'estimation prédictive.
    type_issue_close = deduire_type_issue(titre, body)
    mode_close        = _etiquette_calibration(mode)
    complexite_close, complexite_statut_close, complexite_brute_close = \
        extraire_complexite_pour_historique(body)
    duree_reelle      = time.monotonic() - debut_traitement
    date_iso_close    = datetime.now().isoformat(timespec="seconds")
    # Issue interactive (étude #888, étape 1 — issue #900) : sa durée dépend
    # d'Alain, pas de la tâche — exclue de l'historique des durées ET de la
    # calibration du TIMEOUT, ni l'un ni l'autre n'étant appelés pour elle.
    # Issue à priorité CPU basse (issue #1004, champ PRIORITE_CPU) : même
    # exclusion, même raison — sa durée dépend de l'occupation du poste au
    # moment du lancement (ex. une partie d'échecs en cours), pas de la
    # tâche elle-même ; la mélanger à l'historique fausserait la
    # calibration des issues normales, PRIORITE_CPU comprise (aucune
    # distinction entre « lent car occupé » et « lent car la tâche est
    # lourde » n'étant possible après coup).
    interactif, _ = est_interactif(labels, mode)
    priorite_cpu_basse_close = os.name != "nt" and _priorite_cpu_basse_demandee(body)
    suggere = None
    if not interactif and not priorite_cpu_basse_close:
        enregistrer_duree(
            CFG.nom,
            type_issue_close,
            mode_close,
            duree_reelle,
            date_iso_close,
            body=body,
            nb_projets_actifs=nb_projets_actifs_debut,
            numero_issue=numero,
            tentative=tentative,
            timeout_applique=timeout,
            complexite_valeur=complexite_close,
            complexite_statut=complexite_statut_close,
            complexite_brute=complexite_brute_close,
            timeout_suggere_lancement=timeout_suggere_lancement,
            estimation_lancement=estimation_lancement,
        )
        # Calibration automatique du TIMEOUT (issue #221) : met à jour les
        # EWMA duree_typique/variabilite/backoff (par combinaison) et F
        # (global), puis journalise le TIMEOUT_suggéré — sans effet sur le
        # TIMEOUT réellement appliqué (extraire_timeout reste seul décisif).
        suggere = maj_calibration_timeout(
            projet=CFG.nom,
            type_issue=type_issue_close,
            mode=mode_close,
            complexite=complexite_close,
            duree_s=duree_reelle,
            expiree=False,
            body=body,
            date_iso=date_iso_close,
            relance=est_relance,
        )
    # Exposition du TIMEOUT_suggéré dans le commentaire de clôture
    # GitHub (issue #222) : seul canal fiable pour transmettre cette
    # info calculée localement à Claude Chat (pas d'accès direct aux
    # fichiers d'état gitignorés du ThinkPad). Connue seulement APRÈS
    # la fermeture (dépend de duree_reelle) : on édite le commentaire
    # de résultat déjà posté (gh --edit-last) plutôt que d'en poster
    # un second. Best-effort — n'affecte pas la clôture déjà faite.
    if not editer_dernier_commentaire(
            numero, message_resultat + formater_bloc_calibration(duree_reelle, timeout, suggere)):
        log.warning(f"  Ajout du bloc calibration au commentaire #{numero} échoué (best-effort, non bloquant).")
    notifier(
        labels,
        titre=f"✅ {CFG.nom} #{numero} — traitée",
        message=f"'{titre}' traitée avec succès.",
        urgence_bureau="normal",
        numero=numero,
    )
    notifier_fin_sse(numero)


def _tracer_tentative_expiree(numero: int, titre: str, body: str, labels: list[str],
                               mode: str,
                               debut_traitement: float, nb_projets_actifs_debut: int,
                               tentative: int, timeout: int,
                               timeout_suggere_lancement: float | None,
                               estimation_lancement: dict) -> None:
    """Trace du timeout dans l'historique des durées (issue #220) : avant ce
    correctif, une tentative expirée (subprocess.TimeoutExpired dans
    lancer_claude, message "Timeout après <N>s") ne laissait AUCUNE trace
    dans historique_durees.json — seulement dans le log texte du watcher.
    Un enregistrement minimal (expiree=True) est ajouté ICI, PAR TENTATIVE
    expirée (pas seulement à l'abandon définitif), pour permettre de
    compter la fréquence réelle des timeouts dans une future issue — y
    compris pour les issues critiques en retry infini, qui n'atteignent
    jamais la branche d'abandon.

    tentative / timeout / timeout_suggere_lancement / estimation_lancement
    (issue #845) : même contexte de décision que _finaliser_succes ci-dessus
    — `duree_expiree` ci-dessous est le PLAFOND TIMEOUT atteint, pas une
    durée réelle de traitement (voir §19 de BRIDGE_AGENT_DOC.md).

    Issue interactive (étude #888, étape 1 — issue #900) : exclue de cette
    trace comme de la calibration (ni `enregistrer_duree` ni
    `maj_calibration_timeout` ne sont appelés), même principe que
    `_finaliser_succes` — sa durée dépend d'Alain, pas de la tâche. Même
    exclusion pour une issue à priorité CPU basse (issue #1004, champ
    PRIORITE_CPU) — voir le commentaire équivalent dans `_finaliser_succes`."""
    if est_interactif(labels, mode)[0]:
        return
    if os.name != "nt" and _priorite_cpu_basse_demandee(body):
        return
    type_issue_expire = deduire_type_issue(titre, body)
    mode_expire        = _etiquette_calibration(mode)
    complexite_expire, complexite_statut_expire, complexite_brute_expire = \
        extraire_complexite_pour_historique(body)
    duree_expiree      = time.monotonic() - debut_traitement
    date_iso_expire    = datetime.now().isoformat(timespec="seconds")
    enregistrer_duree(
        CFG.nom,
        type_issue_expire,
        mode_expire,
        duree_expiree,
        date_iso_expire,
        body=body,
        nb_projets_actifs=nb_projets_actifs_debut,
        expiree=True,
        numero_issue=numero,
        tentative=tentative,
        timeout_applique=timeout,
        complexite_valeur=complexite_expire,
        complexite_statut=complexite_statut_expire,
        complexite_brute=complexite_brute_expire,
        timeout_suggere_lancement=timeout_suggere_lancement,
        estimation_lancement=estimation_lancement,
    )
    # Calibration automatique du TIMEOUT (issue #221) : sur timeout,
    # multiplicateur_backoff *= FACTEUR_BACKOFF immédiatement pour cette
    # combinaison (par tentative expirée, même logique que ci-dessus).
    maj_calibration_timeout(
        projet=CFG.nom,
        type_issue=type_issue_expire,
        mode=mode_expire,
        complexite=complexite_expire,
        duree_s=duree_expiree,
        expiree=True,
        body=body,
        date_iso=date_iso_expire,
    )


def _gerer_erreur_bloquante(numero: int, titre: str, body: str, labels: list[str],
                             mode: str, sortie: str, cause: str,
                             avertissement_worktree_deja_pris: str,
                             avertissement_worktree_repris: str) -> None:
    """Erreur bloquante reconnue en cours d'exécution (issue #760) : clé
    révoquée, quota/crédit épuisé... Contrairement à `_gerer_abandon_max_essais`,
    cette fonction s'applique dès la PREMIÈRE tentative qui déclenche
    `_detecter_erreur_bloquante` — sans attendre `CFG.max_essais` tentatives,
    SANS repasse diagnostique (la cause est déjà connue explicitement), et
    MÊME pour une issue critique (pas de retry infini ici : une clé toujours
    révoquée ou un quota dont la date de régénération n'est pas fiable ne se
    résorbent pas en retentant — voir le corps de l'issue #760). Termine
    toujours le traitement de l'issue — l'appelant doit retourner
    immédiatement après l'appel."""
    log.error(
        f"  ✗ Issue #{numero} : erreur bloquante détectée (signature "
        f"'{cause}') — arrêt immédiat, sans retenter (issue #760)."
    )
    message_echec = (
        f"❌ Erreur bloquante détectée pendant l'exécution — traitement arrêté "
        f"immédiatement, sans consommer les tentatives restantes.\n\n"
        f"{avertissement_worktree_deja_pris}"
        f"{avertissement_worktree_repris}"
        f"{_texte_ecart_mode(body, mode)}"
        f"Cause détectée (signature reconnue) : `{cause}`\n\n"
        f"Sortie : `{sortie.strip()[:LIMITE_STDERR_LOG]}`\n\n"
        f"Ce type d'erreur (clé API révoquée, quota ou crédit épuisé...) ne se "
        f"résorbe pas en retentant : aucune nouvelle tentative n'a été lancée. "
        f"Intervention humaine requise (vérifier/renouveler la clé API, ou "
        f"attendre la régénération du quota). Label `{LABEL_ECHEC}` posé : "
        f"cette issue ne sera plus retraitée automatiquement tant que le "
        f"label n'est pas retiré (ou l'issue fermée) manuellement."
    )
    commenter_issue(numero, message_echec)
    ajouter_label(numero, LABEL_ECHEC)
    notifier(
        labels,
        titre=f"❌ {CFG.nom} #{numero} — erreur bloquante ({cause})",
        message=f"'{titre}' arrêtée : erreur bloquante détectée ({cause}).",
        urgence_bureau="critical",
        numero=numero,
    )
    notifier_fin_sse(numero)
    # PAS de retrait de issues_en_cours (issue #576) : `needs-human` posé,
    # l'issue reste suivie tant que le label n'est pas retiré (ou l'issue
    # fermée) manuellement — même traitement que _gerer_abandon_max_essais
    # côté non-critique.
    if mode == MODE_ECRITURE:
        _issue_write_bloquee_ajouter(numero)


def _gerer_tentative_anormalement_rapide(numero: int, titre: str, body: str, labels: list[str],
                                          mode: str, sortie: str, duree_tentative: float,
                                          avertissement_worktree_deja_pris: str,
                                          avertissement_worktree_repris: str) -> None:
    """Tentative échouée en moins de `SEUIL_DUREE_TENTATIVE_ANORMALE_S`
    (issue #763, voir `_duree_tentative_anormale`) : incident #762, trois
    tentatives échouées en moins de dix secondes chacune parce que l'agent
    n'était pas authentifié sur la machine, sans qu'aucun garde-fou de
    vocabulaire (pré-vol, `_detecter_erreur_bloquante`) ne le détecte. Même
    mécanisme d'arrêt immédiat que `_gerer_erreur_bloquante` (issue #760,
    réutilisé tel quel ici) : s'applique dès la PREMIÈRE tentative concernée
    — un échec aussi rapide ne peut pas correspondre à un travail réel
    effectué par l'agent, donc ne se résorbe pas en retentant, MÊME pour une
    issue critique (pas de retry infini). Termine toujours le traitement de
    l'issue — l'appelant doit retourner immédiatement après l'appel.

    `diagnostic` (issue #779, incident chesscoach #126) : le paragraphe
    central du message pointait jusqu'ici inconditionnellement vers
    l'authentification, quelle que soit la cause réelle — ici affiné par
    `_detecter_cause_connue_echec_rapide` quand `sortie` en contient une
    signature reconnue (ex. bascule d'interface Vibe), le texte générique
    restant le repli dans tous les autres cas (voir cette fonction pour
    pourquoi une table de signatures ne peut être qu'un confort de
    diagnostic, jamais un mécanisme sur lequel s'appuyer)."""
    log.error(
        f"  ✗ Issue #{numero} : tentative échouée en {duree_tentative:.1f}s "
        f"(< {SEUIL_DUREE_TENTATIVE_ANORMALE_S}s) — arrêt immédiat, sans "
        f"retenter (issue #763)."
    )
    cause_connue = _detecter_cause_connue_echec_rapide(sortie)
    if cause_connue:
        cause, remede = cause_connue
        diagnostic = (
            f"Un échec aussi rapide trahit presque toujours un problème "
            f"d'ENVIRONNEMENT plutôt qu'une tâche difficile. Cause probable "
            f"reconnue dans la sortie : **{cause}**. {remede} "
        )
    else:
        diagnostic = (
            f"Un échec aussi rapide trahit presque toujours un problème "
            f"d'ENVIRONNEMENT plutôt qu'une tâche difficile. **Vérifier que "
            f"l'agent est bien authentifié sur cette machine et que son binaire "
            f"fonctionne** (le relancer interactivement une fois, par exemple) "
        )
    message_echec = (
        f"❌ Tentative échouée en {duree_tentative:.1f}s — bien trop vite pour "
        f"qu'un travail réel ait pu avoir lieu. Traitement arrêté "
        f"immédiatement, sans consommer les tentatives restantes.\n\n"
        f"{avertissement_worktree_deja_pris}"
        f"{avertissement_worktree_repris}"
        f"{_texte_ecart_mode(body, mode)}"
        f"Sortie : `{sortie.strip()[:LIMITE_STDERR_LOG]}`\n\n"
        f"{diagnostic}"
        f"avant de retirer le label `{LABEL_ECHEC}`. Intervention humaine "
        f"requise : cette issue ne sera plus retraitée automatiquement tant "
        f"que le label n'est pas retiré (ou l'issue fermée) manuellement."
    )
    commenter_issue(numero, message_echec)
    ajouter_label(numero, LABEL_ECHEC)
    notifier(
        labels,
        titre=f"❌ {CFG.nom} #{numero} — tentative anormalement rapide",
        message=f"'{titre}' arrêtée : tentative échouée en {duree_tentative:.1f}s (problème d'environnement probable).",
        urgence_bureau="critical",
        numero=numero,
    )
    notifier_fin_sse(numero)
    # PAS de retrait de issues_en_cours (issue #576) : même traitement que
    # _gerer_erreur_bloquante ci-dessus.
    if mode == MODE_ECRITURE:
        _issue_write_bloquee_ajouter(numero)


def _gerer_verdict_illisible_avec_commits(numero: int, titre: str, body: str, labels: list[str],
                                           mode: str, sortie: str, commits: list[str],
                                           avertissement_worktree_deja_pris: str,
                                           avertissement_worktree_repris: str) -> None:
    """Verdict de clôture illisible (garde-fou #581, `verdict_absent` de
    `_executer_une_tentative`) alors que le worktree contient déjà des
    commits au-delà de la sauvegarde (issue #777, incident chesscoach #123 :
    deux commits présents — backup + fix, correctif déjà fusionné — mais
    l'issue a quand même été abandonnée après TROIS tentatives identiques,
    faute de cette vérification).

    Point le plus important de l'issue #777 : la preuve qu'un travail a
    probablement eu lieu est déjà sous la main (des commits), sans aucune
    analyse de texte — retenter répéterait ce travail en pure perte. Même
    mécanisme d'arrêt immédiat que `_gerer_erreur_bloquante` / `_gerer_
    tentative_anormalement_rapide` : dès la PREMIÈRE tentative concernée,
    MÊME pour une issue critique (pas de retry infini) — un rapport
    illisible ne se corrige pas en répétant le travail qu'il décrivait déjà.
    État distinct (ni succès confirmé, ni échec confirmé) : label posé pour
    laisser la main à la relecture humaine, qui doit vérifier le travail
    trouvé avant de le considérer acquis. Termine toujours le traitement de
    l'issue — l'appelant doit retourner immédiatement après l'appel.

    Message corrigé (issue #781, incident chesscoach #127) : `sortie` est
    construite par `_executer_une_tentative` sur l'hypothèse #581 (réponse
    tardive d'un sous-agent ayant écrasé le rapport) — plausible quand AUCUN
    commit n'est présent, mais manifestement pas ici : des commits existent,
    donc l'agent a bien travaillé, et s'est arrêté avant d'écrire son
    rapport (plantage, arrêt du process...), pas APRÈS l'avoir écrit. On
    n'affiche donc plus cette hypothèse, seule la fin brute de la sortie
    capturée (après `_MARQUEUR_FIN_BRUTE_SORTIE`, si présent) reste utile au
    diagnostic."""
    log.error(
        f"  ✗ Issue #{numero} : verdict de clôture illisible mais "
        f"{len(commits)} commit(s) déjà présents au-delà de la sauvegarde — "
        f"arrêt immédiat, sans retenter (issue #777)."
    )
    liste_commits = "\n".join(f"- `{c}`" for c in commits)
    _avant, _sep, _apres = sortie.partition(_MARQUEUR_FIN_BRUTE_SORTIE)
    fin_brute_sortie = _apres if _sep else sortie.strip()[:LIMITE_STDERR_LOG]
    message_echec = (
        f"⚠️ L'agent ne s'est pas rendu jusqu'à son rapport de clôture "
        f"(aucune ligne de verdict trouvée dans sa sortie), mais le "
        f"worktree contient déjà {len(commits)} commit(s) au-delà de la "
        f"sauvegarde — le travail semble avoir eu lieu, il reste à le "
        f"vérifier. Traitement arrêté immédiatement, sans consommer les "
        f"tentatives restantes (une répétition recommencerait un travail "
        f"déjà fait).\n\n"
        f"{avertissement_worktree_deja_pris}"
        f"{avertissement_worktree_repris}"
        f"{_texte_ecart_mode(body, mode)}"
        f"Commit(s) trouvé(s) au-delà de la sauvegarde :\n{liste_commits}\n\n"
        f"Fin brute de la sortie capturée : `{fin_brute_sortie.strip()}`\n\n"
        f"**Vérifier manuellement ce travail avant de le considérer acquis** "
        f"(revue du diff, tests). Label `{LABEL_ECHEC}` posé : cette issue ne "
        f"sera plus retraitée automatiquement tant que le label n'est pas "
        f"retiré (ou l'issue fermée) manuellement."
    )
    commenter_issue(numero, message_echec)
    ajouter_label(numero, LABEL_ECHEC)
    notifier(
        labels,
        titre=f"⚠️ {CFG.nom} #{numero} — verdict illisible, travail probable",
        message=f"'{titre}' arrêtée : verdict illisible mais {len(commits)} commit(s) déjà présents au-delà de la sauvegarde.",
        urgence_bureau="critical",
        numero=numero,
    )
    notifier_fin_sse(numero)
    # PAS de retrait de issues_en_cours (issue #576) : même traitement que
    # _gerer_erreur_bloquante ci-dessus.
    if mode == MODE_ECRITURE:
        _issue_write_bloquee_ajouter(numero)


def _gerer_interruption_demandee(numero: int, labels: list[str], mode: str,
                                  avertissement_worktree_deja_pris: str,
                                  avertissement_worktree_repris: str) -> None:
    """Demande d'interruption détectée pendant l'attente de `claude` pour
    CETTE issue (issue #949, point d'extension #948) — appelée en tout
    premier, avant même le garde-fou verdict illisible (#777), dès qu'une
    tentative échoue avec `MARQUEUR_INTERRUPTION_DEMANDEE` : PRIORITÉ
    ABSOLUE sur toute autre décision de fin de traitement, y compris l'arrêt
    dit « critique » (`_gerer_abandon_max_essais`, qui ne serait atteint
    qu'après épuisement de `CFG.max_essais` et retenterait indéfiniment une
    issue critique — cette fonction-ci court-circuite tout cela).

    Ce n'est PAS un échec : aucune nouvelle tentative, aucune passe
    diagnostique (`diagnostiquer_echec`), aucun commentaire « Échec après N
    tentatives ». `needs-human` est posé uniquement pour sortir du circuit
    automatique — un commentaire dédié précise que l'issue peut être
    relancée normalement (bouton existant) sans perte du travail déjà fait
    (worktree/commits inchangés, aucun commit supplémentaire ici). Le
    verrou de cette issue est libéré par le `finally` déjà en place dans
    `_traiter_issue_synchrone` (`_nettoyer_apres_traitement`), sans action
    spéciale ici. Le fichier de demande est purgé (traité)."""
    log.warning(
        f"  ⛔ Issue #{numero} : interruption demandée — arrêt de cette "
        f"seule issue, needs-human posé (pas un échec, issue #949)."
    )
    _purger_demande_interruption(CFG.nom, numero)
    message = (
        "⛔ Interrompue sur demande (interruption ciblée de cette issue, étude #939).\n\n"
        f"{avertissement_worktree_deja_pris}"
        f"{avertissement_worktree_repris}"
        "Ce n'est **pas** un échec : aucune tentative supplémentaire n'a été lancée et "
        "aucun diagnostic automatique n'a été fait. Le travail déjà effectué (worktree, "
        "commits éventuels) est conservé tel quel.\n\n"
        f"Label `{LABEL_ECHEC}` posé uniquement pour sortir du circuit automatique — "
        "relancez cette issue avec le bouton existant pour la reprendre normalement."
    )
    commenter_issue(numero, message)
    ajouter_label(numero, LABEL_ECHEC)
    notifier_fin_sse(numero)
    # PAS de retrait de issues_en_cours (issue #576, même traitement que
    # _gerer_abandon_max_essais non critique) : `needs-human` posé, l'issue
    # reste suivie tant que le label n'est pas retiré ou qu'elle n'est pas
    # relancée.
    if mode == MODE_ECRITURE:
        _issue_write_bloquee_ajouter(numero)


def _gerer_abandon_max_essais(numero: int, titre: str, body: str, labels: list[str],
                               mode: str, critique: bool, tentative: int, sortie: str,
                               timeout: int, avertissement_worktree_deja_pris: str,
                               avertissement_worktree_repris: str,
                               perimetre_effectif: str, cwd_effectif: Path,
                               debut_traitement: float,
                               duree_derniere_tentative: float | None = None,
                               chemin_outil_lecture_exec: Path | None = None) -> None:
    """Nombre maximal de tentatives atteint (`CFG.max_essais`) : issue
    critique ⇒ nouvelle tentative au prochain cycle (retry infini, jamais de
    needs-human) ; sinon abandon définitif (passe diagnostique, label
    needs-human, notification). Termine toujours le traitement de l'issue —
    l'appelant doit retourner immédiatement après l'appel.

    avertissement_worktree_repris (issue #725) : même esprit
    qu'avertissement_worktree_deja_pris — reste visible même en cas d'échec
    définitif, pour qu'Alain sache que ce worktree venait d'une tentative
    précédente de cette même issue avant d'intervenir manuellement.

    `duree_derniere_tentative` (issue #777) : durée RÉELLE de la dernière
    tentative (`_executer_une_tentative`), transmise à `diagnostiquer_echec`
    pour qu'il ne puisse jamais suggérer un dépassement de délai contredit
    par ce fait — incident chesscoach #123 (diagnostic ayant inventé un
    dépassement alors que la tentative avait duré 337s pour un délai de
    1800s).

    `chemin_outil_lecture_exec` (issue #833) : simplement transmis à
    `diagnostiquer_echec` (phrase complémentaire de la clause de périmètre)."""
    if critique:
        alerte_critique(numero, titre, tentative, labels)
        log.warning(f"  Issue critique #{numero} — nouvelle tentative au prochain cycle.")
        _issues_en_cours_retirer(numero)  # sera reprise au prochain poll
        return

    log.error(f"  Issue #{numero} abandonnée après {CFG.max_essais} tentatives.")
    # Passe diagnostique courte, en lecture seule, avant l'abandon
    # définitif (issue #124) : quelques pistes concrètes pour éviter à
    # Alain d'ouvrir lui-même une session juste pour comprendre le
    # timeout. Best-effort — n'ajoute rien si elle échoue/timeout.
    log.info(f"  Passe diagnostique courte (lecture seule, {CFG.timeout_diagnostic}s) pour #{numero}...")
    diagnostic = diagnostiquer_echec(numero, titre, body, sortie,
                                     perimetre=perimetre_effectif,
                                     cwd=cwd_effectif,
                                     duree_derniere_tentative=duree_derniere_tentative,
                                     timeout_tentative=timeout,
                                     chemin_outil_lecture_exec=chemin_outil_lecture_exec)
    message_echec = (
        f"❌ Échec après {CFG.max_essais} tentatives.\n\n"
        f"{avertissement_worktree_deja_pris}"
        f"{avertissement_worktree_repris}"
        f"{_texte_ecart_mode(body, mode)}"
        f"Dernière erreur : `{sortie}`\n\n"
    )
    if diagnostic:
        message_echec += (
            f"🔍 Pistes probables (diagnostic automatique) :\n\n"
            f"{diagnostic}\n\n"
        )
    message_echec += (
        f"Intervention humaine requise. Label `{LABEL_ECHEC}` posé : "
        f"cette issue ne sera plus retraitée automatiquement tant que le "
        f"label n'est pas retiré (ou l'issue fermée) manuellement."
    )
    # Exposition du TIMEOUT_suggéré dans le commentaire de clôture
    # GitHub, ici aussi côté échec (issue #222). Simple LECTURE de
    # l'état (lire_timeout_suggere), pas un nouvel appel à
    # maj_calibration_timeout : chaque tentative expirée l'a déjà
    # mis à jour ci-dessus — le rappeler ici compterait deux fois la
    # même observation dans l'EWMA.
    type_issue_echec = deduire_type_issue(titre, body)
    mode_echec        = _etiquette_calibration(mode)
    complexite_echec  = extraire_complexite(body)
    duree_echec       = time.monotonic() - debut_traitement
    suggere_echec     = lire_timeout_suggere(CFG.nom, type_issue_echec, mode_echec, complexite_echec, body)
    message_echec += formater_bloc_calibration(duree_echec, timeout, suggere_echec)
    commenter_issue(numero, message_echec)
    ajouter_label(numero, LABEL_ECHEC)
    notifier(
        labels,
        titre=f"❌ {CFG.nom} #{numero} — échec définitif",
        message=f"'{titre}' abandonnée après {CFG.max_essais} tentatives.\nDernière erreur : {sortie[:200]}",
        urgence_bureau="critical",
        numero=numero,
    )
    notifier_fin_sse(numero)
    # PAS de retrait de issues_en_cours (issue #576) : `needs-human`
    # posé, l'issue reste suivie tant que le label n'est pas
    # retiré (ou l'issue fermée) manuellement. En mode
    # écriture, elle continue en plus d'occuper une place de
    # MAX_WRITE_PARALLELE (voir _issue_write_bloquee_ajouter).
    if mode == MODE_ECRITURE:
        _issue_write_bloquee_ajouter(numero)


def _nettoyer_apres_traitement(verrou, chemin_scratch: Path | None,
                                chemin_worktree: Path | None, numero: int) -> None:
    """Libération garantie du verrou (succès, échec définitif, exception,
    reprise critique) — sans elle, un crash laisserait un verrou orphelin,
    d'où aussi la péremption côté acquerir_verrou. Nettoyage garanti du
    dossier scratch de lecture active (issue #327), succès/échec/timeout/
    exception confondus — même esprit que _nettoyer_arbre_claude pour les
    process. Fin de tâche en worktree (issue #337) : PAS de `git worktree
    remove` ni de suppression de branche automatique — Alain merge et pousse
    manuellement, on se contente ici de journaliser clairement l'état final
    (numéro, chemin, branche) pour qu'il sache quoi retrouver."""
    liberer_verrou(verrou)
    if chemin_scratch is not None:
        _nettoyer_scratch(numero, chemin_scratch)
    if chemin_worktree is not None:
        log.info(
            f"  Issue #{numero} : fin de traitement en worktree {chemin_worktree} "
            f"(branche {_branche_worktree(numero)}) — worktree CONSERVÉ (aucune "
            f"suppression automatique), fusion/push manuels par Alain."
        )


def _resume_worktree_sans_rapport(cwd_effectif: Path, tete_avant_traitement: str | None,
                                   commit_sauvegarde_watcher: str | None) -> str:
    """Résumé markdown de l'état d'un worktree/répertoire de travail, pour le
    commentaire de repli « fin de session interactive sans rapport » (issue
    #903, point 3) — commits au-delà de la sauvegarde (même relevé que
    `_commits_au_dela_sauvegarde`, utilisé pour le même repli côté verdict
    illisible #777) et fichiers modifiés/non committés (même source que le
    bouton « Avancement » #887, `_statut_git_rep_travail`, app/avancement.py).
    Best-effort total, comme les deux fonctions dont il dépend : ne lève
    jamais, se contente de signaler « aucun » quand un relevé est vide ou
    indéterminable."""
    commits = _commits_au_dela_sauvegarde(cwd_effectif, tete_avant_traitement, commit_sauvegarde_watcher)
    if commits:
        section_commits = "**Commits depuis la sauvegarde :**\n" + "\n".join(f"- `{c}`" for c in commits)
    else:
        section_commits = "**Commits depuis la sauvegarde :** aucun."

    statut = _statut_git_rep_travail(cwd_effectif) or {}
    if statut:
        section_fichiers = "**Fichiers modifiés non committés :**\n" + "\n".join(
            f"- `{code.strip()}` {chemin}" for chemin, code in sorted(statut.items())
        )
    else:
        section_fichiers = "**Fichiers modifiés non committés :** aucun."

    return f"{section_commits}\n\n{section_fichiers}"


def _finaliser_session_interactive_sans_rapport(numero: int, nom_session: str,
                                                 chemin_script: Path, cwd_effectif: Path,
                                                 tete_avant_traitement: str | None,
                                                 commit_sauvegarde_watcher: str | None,
                                                 chemin_pause: Path | None = None) -> None:
    """Repli « fin de session sans rapport » (issue #903, point 3) : la
    session tmux interactive de l'issue `numero` a disparu — Alain a quitté
    Claude ou fermé la fenêtre, volontairement ou non — SANS qu'aucun
    fichier de rapport de clôture n'ait été trouvé (voir
    `_chemin_rapport_interactif`). Couvre aussi bien une disparition détectée
    EN DIRECT par `_surveiller_session_tmux` (résultat "terminee") qu'une
    disparition découverte seulement après un redémarrage du watcher
    (`chemin_script` encore présent au moment où `_traiter_issue_interactive`
    est ré-invoquée, point 5 — jamais une relance dans les deux cas).

    Poste un commentaire décrivant l'état du worktree (commits depuis la
    sauvegarde, fichiers modifiés non committés — voir
    `_resume_worktree_sans_rapport`), puis ferme l'issue SANS poser le label
    'done' (`_fermer_issue_sans_done`) : une issue fermée sans ce label
    signale ainsi, par construction, une fin de session sans rapport, à
    distinguer d'une clôture normale — et casse l'invariant « aucune
    relance » (`lister_issues()` ne renvoie que les issues OUVERTES).

    Le script de lancement (`chemin_script`) n'est supprimé QUE si la
    fermeture a réussi : s'il échoue (réseau), le script reste le marqueur
    qui permet à `_traiter_issue_interactive` de retenter cette même
    finalisation au prochain cycle plutôt que de relancer CCL à tort.

    `chemin_pause` (issue #909, point 6 — None par défaut) : sentinelle de
    pause retirée inconditionnellement, dès l'entrée dans cette fonction —
    la session est de toute façon déjà terminée (plus aucun hook ne peut
    plus la reposer), jamais laissée orpheline quelle que soit l'issue de la
    fermeture GitHub ci-dessous."""
    if chemin_pause is not None:
        chemin_pause.unlink(missing_ok=True)
    resume = _resume_worktree_sans_rapport(cwd_effectif, tete_avant_traitement, commit_sauvegarde_watcher)
    log.warning(
        f"  Issue #{numero} : session tmux interactive '{nom_session}' disparue "
        f"SANS fichier de rapport — fermeture sans label 'done' (issue #903)."
    )
    commenter_issue(
        numero,
        f"🏁 Fin de session sans rapport — la session tmux interactive "
        f"`{nom_session}` de l'issue #{numero} n'existe plus, et aucun fichier "
        f"de rapport de clôture n'a été trouvé (Alain a probablement quitté "
        f"Claude ou fermé la fenêtre sans demander/confirmer le rapport de fin "
        f"— étude #888, étape 3). État du worktree au moment de cette "
        f"détection :\n\n{resume}\n\n"
        f"Issue fermée SANS le label `{LABEL_FAIT}` — une issue fermée sans ce "
        f"label signale justement une fin de session sans rapport, à "
        f"distinguer d'une clôture normale."
    )
    if _fermer_issue_sans_done(numero):
        _issues_en_cours_retirer(numero)
        chemin_script.unlink(missing_ok=True)
        _chemin_etat_initial_interactif(CFG.nom, numero).unlink(missing_ok=True)
    else:
        log.warning(
            f"  Fermeture (sans label 'done') de l'issue #{numero} incomplète — "
            f"nouvelle tentative au prochain cycle (script de lancement conservé, issue #903)."
        )
        _issues_en_cours_retirer(numero)


def _cloturer_session_interactive_via_rapport(numero: int, nom_session: str,
                                               chemin_rapport: Path, chemin_script: Path,
                                               cwd_effectif: Path,
                                               tete_avant_traitement: str | None,
                                               commit_sauvegarde_watcher: str | None,
                                               chemin_pause: Path | None = None) -> str | None:
    """Rapport de clôture interactif trouvé et stable (issue #903, point 2) —
    qu'il vienne d'être détecté par `_surveiller_session_tmux` ou qu'il soit
    déjà présent à la reprise après un redémarrage du watcher (point 5) :
    termine la session tmux si elle est encore ouverte (Alain peut être
    resté dedans après l'avoir fait écrire), supprime le script de lancement
    (fin de session entièrement traitée — voir le même raisonnement
    d'idempotence que `_finaliser_session_interactive_sans_rapport`, mais le
    rapport lui-même, JAMAIS supprimé, suffit ici à rendre tout le reste
    idempotent) et retourne le contenu du rapport pour que l'appelant le
    transmette tel quel à `_finaliser_succes` — EXACTEMENT la chaîne de
    clôture habituelle (verdict, commentaire, fermeture, label).

    `chemin_pause` (issue #909, point 6 — None par défaut) : sentinelle de
    pause retirée inconditionnellement, comme dans
    `_finaliser_session_interactive_sans_rapport` — un rapport trouvé est
    toujours une fin définitive, jamais de sentinelle orpheline.

    Retourne None si la lecture du fichier échoue malgré sa présence : repli
    immédiat sur la fin sans rapport, déjà entièrement géré ICI dans ce cas
    — l'appelant n'a alors plus rien à faire."""
    if chemin_pause is not None:
        chemin_pause.unlink(missing_ok=True)
    if _tmux_session_existe(nom_session):
        log.info(
            f"  Issue #{numero} : rapport de clôture interactif trouvé alors que la "
            f"session tmux '{nom_session}' est encore ouverte — fermeture de la "
            f"session (issue #903)."
        )
        _tuer_session_tmux(nom_session)
    chemin_script.unlink(missing_ok=True)
    _chemin_etat_initial_interactif(CFG.nom, numero).unlink(missing_ok=True)
    try:
        return chemin_rapport.read_text(encoding="utf-8", errors="replace")
    except OSError as e:
        log.error(
            f"  Issue #{numero} : lecture du rapport interactif '{chemin_rapport}' "
            f"impossible ({e}) malgré sa présence — repli sur « fin sans rapport » (issue #903)."
        )
        _finaliser_session_interactive_sans_rapport(
            numero, nom_session, chemin_script, cwd_effectif,
            tete_avant_traitement, commit_sauvegarde_watcher, chemin_pause)
        return None


def _traiter_issue_interactive(numero: int, titre: str, body: str, mode: str,
                                timeout: int, modele: str, perimetre_effectif: str,
                                cwd_effectif: Path, chemin_scratch: Path | None,
                                chemin_worktree: Path | None,
                                chemin_outil_lecture_exec: Path | None,
                                worktree_repris: bool, commits_ecart_worktree: int,
                                tete_avant_traitement: str | None,
                                commit_sauvegarde_watcher: str | None,
                                backup_watcher_nouveaux_suivis: tuple[str, ...],
                                dry_run: bool) -> tuple[bool, str | None]:
    """Issue #901 (étude #888, étape 2, étendue #903 étape 3, puis #909 étape
    4) : lance (ou retrouve) CCL dans une session tmux détachée pour une
    issue `mode_interactif` effective (voir est_interactif), et la surveille
    de façon NON BLOQUANTE jusqu'à sa fin — rapport de clôture, TIMEOUT
    (suspendu pendant les pauses d'attente d'Alain, issue #909), pause trop
    longue, ou disparition de la session sans rapport — remplace, pour ces
    seules issues, l'attente bloquante `proc.communicate(timeout=...)` du
    chemin automatique (lancer_claude, cmd/Popen inchangés). Appelée par
    `_traiter_issue_synchrone` juste avant sa boucle de tentatives
    habituelle, à laquelle elle ne touche pas.

    Retourne (pris_en_charge, sortie_rapport) :
    - (False, None) : repli — tmux absent du PATH, ou `tmux new-session` en
      échec malgré le repli `systemd-run` (issue #901, point 6), après avoir
      posté un avertissement explicite dans l'issue et le journal. L'appelant
      doit alors poursuivre EXACTEMENT comme si cette issue n'était pas
      interactive (chemin automatique inchangé), jamais un échec silencieux.
    - (True, None) : fin de session entièrement traitée ICI (TIMEOUT ou pause
      trop longue + `needs-human` posé, ou repli « fin sans rapport » +
      fermeture sans `done`), ou dry-run. L'appelant doit `return`
      immédiatement.
    - (True, <texte>) : rapport de clôture interactif trouvé et stable — le
      texte est le contenu intégral du rapport, à transmettre tel quel à
      `_finaliser_succes` par l'appelant (réutilisation à l'identique de la
      chaîne de clôture habituelle : verdict, commentaire, fermeture, label).

    Invariant central de l'issue #903 : quelle qu'en soit la cause, AUCUNE
    fin de session ne doit laisser l'issue dans un état qui permettrait une
    relance au cycle suivant — l'issue est toujours soit fermée (avec ou
    sans `done`, selon qu'un rapport a été trouvé), soit marquée
    `needs-human` (TIMEOUT). `lister_issues()` ne renvoyant que les issues
    OUVERTES, une fermeture suffit déjà à elle seule à empêcher la relance ;
    `needs-human` s'appuie sur le garde-fou déjà existant en tête de
    `_guards_precoces_et_bootstrap`."""
    nom_session = _nom_session_tmux(CFG.nom, numero)
    chemin_rapport = _chemin_rapport_interactif(CFG.nom, numero)
    chemin_pause = _chemin_pause_interactif(CFG.nom, numero)
    chemin_script = DOSSIER_TMUX / f"{nom_session}.sh"

    if not dry_run and chemin_rapport.exists():
        # Issue #903, point 5 : un rapport déjà présent prime sur toute autre
        # décision — y compris sur la relecture de l'état de la session,
        # qu'elle soit encore ouverte (Alain y est resté après l'avoir fait
        # écrire) ou déjà refermée (watcher redémarré après la fin réelle de
        # la session). Jamais une relance dans aucun des deux cas.
        sortie_rapport = _cloturer_session_interactive_via_rapport(
            numero, nom_session, chemin_rapport, chemin_script, cwd_effectif,
            tete_avant_traitement, commit_sauvegarde_watcher, chemin_pause)
        return True, sortie_rapport

    if not dry_run and _tmux_session_existe(nom_session):
        # Issue #901, point 5 : une session de ce nom existe déjà — le
        # watcher a très probablement été redémarré (service systemd) alors
        # que cette session tournait encore. On ne relance PAS claude (un
        # second lancement dans le même répertoire serait une collision, en
        # plus de répéter le prompt initial) : on reprend simplement la
        # surveillance de la session déjà vivante.
        log.info(
            f"  Issue #{numero} : session tmux '{nom_session}' déjà existante — "
            f"reprise de la surveillance (watcher probablement redémarré pendant "
            f"la session) plutôt que relancée (issue #901, point 5)."
        )
        commenter_issue(
            numero,
            f"🖥️ Session tmux interactive déjà en cours pour l'issue #{numero} "
            f"(watcher redémarré pendant la session) — reprise de la surveillance "
            f"sur `{nom_session}`, sans relancer CCL.\n\nPour t'y attacher :\n"
            f"```\ntmux attach -t {nom_session}\n```"
        )
    elif not dry_run and chemin_script.exists():
        # Issue #903, points 3/5 : le script de lancement existe encore
        # (jamais nettoyé — voir chaque branche de fin plus bas), mais ni
        # session ni rapport : cette session s'est terminée alors qu'AUCUN
        # watcher n'a pu traiter sa fin (redémarrage pendant la surveillance,
        # ou crash) — exactement le défaut constaté manuellement par Alain
        # le 18/11/2026 sur l'issue #902. Jamais une relance : repli direct
        # sur « fin sans rapport », traité avant toute autre décision.
        log.warning(
            f"  Issue #{numero} : script de lancement tmux '{chemin_script}' encore "
            f"présent, mais ni session ni rapport — cette session s'est terminée "
            f"alors qu'aucun watcher n'a traité sa fin (issue #903, point 5)."
        )
        _finaliser_session_interactive_sans_rapport(
            numero, nom_session, chemin_script, cwd_effectif,
            tete_avant_traitement, commit_sauvegarde_watcher, chemin_pause)
        return True, None
    else:
        succes, sortie = lancer_claude(
            numero, titre, body, dry_run, mode, timeout, modele,
            perimetre=perimetre_effectif, cwd=cwd_effectif,
            chemin_scratch=chemin_scratch, chemin_worktree=chemin_worktree,
            chemin_outil_lecture_exec=chemin_outil_lecture_exec,
            worktree_repris=worktree_repris, commits_ecart_worktree=commits_ecart_worktree,
            tete_avant_traitement=tete_avant_traitement,
            commit_sauvegarde_watcher=commit_sauvegarde_watcher,
            backup_watcher_nouveaux_suivis=backup_watcher_nouveaux_suivis,
            mode_tmux=True,
        )
        if dry_run:
            log.info(f"  [DRY-RUN] Issue #{numero} (interactif) : {sortie}")
            return True, None
        if not succes:
            log.warning(
                f"  ⚠️ Issue #{numero} : lancement de la session tmux interactive "
                f"impossible ({sortie}) — repli sur le mode automatique (issue #901, point 6)."
            )
            commenter_issue(
                numero,
                f"⚠️ Label `{LABEL_INTERACTIF}` posé, mais le lancement de la session "
                f"tmux interactive a échoué ({sortie}) — repli sur le traitement "
                f"automatique habituel (`claude --print`) pour cette issue "
                f"(étude #888/#901)."
            )
            return False, None

        note_survie = (
            "Cette session est lancée **hors du groupe du service** watcher "
            "(`systemd-run --user --scope`) : un redémarrage du service watcher "
            "ne devrait pas la tuer (issue #901)."
            if sortie == "hors_groupe" else
            "⚠️ `systemd-run` indisponible ou en échec : cette session tourne "
            "**dans le même groupe** que le service watcher — un redémarrage du "
            "watcher pendant la session la tuera probablement aussi (issue #901)."
        )
        log.info(
            f"  Issue #{numero} : session tmux interactive '{nom_session}' lancée "
            f"(TIMEOUT {timeout}s) — pour s'y attacher : tmux attach -t {nom_session}"
        )
        commenter_issue(
            numero,
            f"🖥️ Session tmux interactive lancée pour l'issue #{numero} (TIMEOUT {timeout}s).\n\n"
            f"Pour t'y attacher depuis n'importe quel terminal :\n```\ntmux attach -t {nom_session}\n```\n"
            f"Pour t'en détacher sans y mettre fin : `Ctrl-b d`.\n\n{note_survie}"
        )
        # Issue #914 : capture, UNIQUEMENT à ce tout premier lancement réel
        # (jamais à une reprise — les deux branches ci-dessus retournent ou
        # tombent ici sans jamais passer par ce `else`), la référence
        # ORIGINALE « depuis la sauvegarde » — relue par `_demarrer_traitement`
        # (via `_lire_etat_initial_interactif`) à chaque reprise ultérieure de
        # cette même session après un redémarrage du watcher, plutôt que
        # recalculée (ce qui ferait glisser cette référence et refaire un
        # commit de sauvegarde à chaque redémarrage).
        _ecrire_etat_initial_interactif(
            CFG.nom, numero, tete_avant_traitement, commit_sauvegarde_watcher,
            backup_watcher_nouveaux_suivis)

    echeance = time.monotonic() + timeout
    log.info(
        f"  Issue #{numero} : surveillance non bloquante de la session tmux "
        f"'{nom_session}' (échéance {timeout}s, issue #901 point 2 — rapport "
        f"de clôture guetté à chaque sondage, issue #903 — TIMEOUT suspendu "
        f"pendant une pause, issue #909)..."
    )
    resultat = _surveiller_session_tmux(nom_session, echeance, chemin_rapport, chemin_pause)

    if resultat == "rapport":
        sortie_rapport = _cloturer_session_interactive_via_rapport(
            numero, nom_session, chemin_rapport, chemin_script, cwd_effectif,
            tete_avant_traitement, commit_sauvegarde_watcher, chemin_pause)
        return True, sortie_rapport

    if resultat == "timeout":
        log.warning(
            f"  Issue #{numero} : TIMEOUT ({timeout}s) dépassé, session tmux "
            f"'{nom_session}' encore ouverte — nettoyage (issue #901, point 2)."
        )
        _tuer_session_tmux(nom_session)
        commenter_issue(
            numero,
            f"⏱️ TIMEOUT ({timeout}s) dépassé pour la session interactive de l'issue "
            f"#{numero} — session tmux `{nom_session}` fermée automatiquement. Le "
            f"verrou et la place de parallélisme sont libérés ; label `{LABEL_ECHEC}` "
            f"posé : cette issue ne sera plus retraitée (ni relancée) automatiquement "
            f"tant que ce label n'est pas retiré manuellement par Alain (étude #888, "
            f"étape 3 — le TIMEOUT est suspendu pendant une pause d'attente d'Alain, "
            f"issue #909 ; ce délai n'a donc compté QUE du temps de travail réel)."
        )
        ajouter_label(numero, LABEL_ECHEC)
        if mode == MODE_ECRITURE:
            _issue_write_bloquee_ajouter(numero)
        chemin_script.unlink(missing_ok=True)
        chemin_pause.unlink(missing_ok=True)
        _chemin_etat_initial_interactif(CFG.nom, numero).unlink(missing_ok=True)
        return True, None

    if resultat == "pause_trop_longue":
        # Issue #909, point 4 : une pause ne dure pas indéfiniment — au-delà
        # de DUREE_MAX_PAUSE_INTERACTIVE_S, traitée comme un TIMEOUT dépassé
        # (session tuée, verrou et place libérés, needs-human, jamais une
        # relance), avec un message distinct : ce n'est PAS un dépassement du
        # délai de travail (celui-ci était suspendu), mais une pause trop
        # longue.
        heures = DUREE_MAX_PAUSE_INTERACTIVE_S // 3600
        log.warning(
            f"  Issue #{numero} : pause trop longue (> {heures}h) pendant la session "
            f"tmux interactive '{nom_session}' — nettoyage (issue #909)."
        )
        _tuer_session_tmux(nom_session)
        commenter_issue(
            numero,
            f"⏱️ Pause trop longue (> {heures}h, limite absolue — étude #888, étape 4) "
            f"pendant la session interactive de l'issue #{numero} — session tmux "
            f"`{nom_session}` fermée automatiquement. **Il ne s'agit PAS d'un "
            f"dépassement du délai de travail (TIMEOUT)** : CCL a passé trop longtemps "
            f"à attendre une réponse d'Alain, pause suspendue depuis le début mais "
            f"bornée à {heures}h pour ne pas garder indéfiniment le verrou et la place "
            f"de parallélisme. Label `{LABEL_ECHEC}` posé : cette issue ne sera plus "
            f"retraitée (ni relancée) automatiquement tant que ce label n'est pas "
            f"retiré manuellement par Alain."
        )
        ajouter_label(numero, LABEL_ECHEC)
        if mode == MODE_ECRITURE:
            _issue_write_bloquee_ajouter(numero)
        chemin_script.unlink(missing_ok=True)
        chemin_pause.unlink(missing_ok=True)
        _chemin_etat_initial_interactif(CFG.nom, numero).unlink(missing_ok=True)
        return True, None

    # resultat == "terminee" : session disparue sans rapport de clôture.
    log.info(
        f"  Issue #{numero} : session tmux '{nom_session}' terminée sans rapport de "
        f"clôture (Alain a quitté, ou le process s'est arrêté) — issue #903."
    )
    _finaliser_session_interactive_sans_rapport(
        numero, nom_session, chemin_script, cwd_effectif,
        tete_avant_traitement, commit_sauvegarde_watcher, chemin_pause)
    return True, None


def _traiter_issue_synchrone(issue: dict, dry_run: bool, chemin_worktree: Path | None = None,
                              echec_worktree_deja_pris: str | None = None,
                              worktree_repris: bool = False,
                              commits_ecart_worktree: int = 0,
                              avertissement_worktree_repris: str = ""):
    """Corps du traitement d'une issue — inchangé depuis avant #337, à
    l'exception du paramètre `chemin_worktree` (issue #337) : chemin du
    worktree git isolé où cette tâche mode_write doit tourner, ou None pour le
    traitement classique dans REP_TRAVAIL. Appelée soit directement (issues
    lecture/lecture active, ou mode_write hors parallélisation), soit depuis un
    thread dédié via `traiter_issue` (point d'entrée public, voir plus bas).

    `echec_worktree_deja_pris` (issue #589) : renseigné par l'appelant quand
    `chemin_worktree` vaut None PARCE QUE `_creer_worktree` a échoué pour
    cause de chemin ou branche déjà pris (repli volontaire sur REP_TRAVAIL,
    cf. BRIDGE_AGENT_DOC.md) — distinct d'un appel normal sans worktree
    (mode lecture, parallélisation désactivée, etc.). Rend ce repli visible
    dans le compte-rendu de clôture, en plus du log.warning déjà émis par
    `_creer_worktree` au moment de l'échec.

    `worktree_repris` / `commits_ecart_worktree` / `avertissement_worktree_repris`
    (issue #725) : renseignés par l'appelant quand `chemin_worktree` désigne
    un worktree REPRIS d'une tentative précédente de cette même issue
    (`_preparer_worktree_ecriture`) plutôt que créé — transmis à
    `lancer_claude` (bloc de prompt dédié) et au compte-rendu de clôture
    (succès comme échec définitif).

    Orchestrateur (issue #619) : chaque étape est déléguée à une sous-fonction
    privée ci-dessus (guards + bootstrap CCW, déduction du mode, résolution du
    périmètre, acquisition du verrou, préparation lecture active, démarrage,
    boucle de tentatives, succès/échec/nettoyage) — comportement inchangé."""
    numero = issue["number"]
    titre  = issue["title"]
    body   = issue.get("body") or ""

    # Purge d'une demande d'interruption PÉRIMÉE (issue #949) : posée pour
    # une exécution précédente (déjà terminée, ou watcher éteint avant de
    # l'avoir vue) de CETTE MÊME issue, elle ne doit JAMAIS interrompre le
    # traitement qui démarre ici — en tout premier, avant le moindre garde-fou
    # ou tentative. L'autre moment de purge (relance explicite) vit côté
    # app.interruption.relancer_issue, hors de ce process.
    _purger_demande_interruption(CFG.nom, numero)

    labels = _guards_precoces_et_bootstrap(issue, numero, titre, body, dry_run)
    if labels is None:
        return

    mode, mode_txt, _priorite, critique, timeout, modele, avertissement_mode = _deduire_mode_et_logguer(
        numero, titre, body, labels, chemin_worktree)

    contexte = _resoudre_contexte_execution(numero, body, mode, chemin_worktree, echec_worktree_deja_pris)
    if contexte is None:
        return
    perimetre_effectif = contexte.perimetre_effectif
    cwd_effectif        = contexte.cwd_effectif
    chemin_outil_lecture_exec = contexte.chemin_outil_lecture_exec
    # avertissement_mode (issue #785, écart MODE déclaré/retenu) concaténé ICI
    # plutôt que filé comme paramètre séparé à travers les ~8 fonctions
    # _poster_resultat_*/_traiter_echec_* : avertissement_conflit est déjà
    # transmis partout jusqu'au commentaire de clôture (issue #125), un
    # simple texte d'avertissement de plus n'a pas besoin de sa propre
    # tuyauterie.
    avertissement_conflit = contexte.avertissement_conflit + avertissement_mode
    avertissement_worktree_deja_pris = contexte.avertissement_worktree_deja_pris

    verrou = _acquerir_verrou_pour_issue(numero, cwd_effectif, timeout, mode)
    if verrou is None:
        return

    # `chemin_scratch` est référencé dans le `finally` ci-dessous (nettoyage) :
    # il DOIT rester défini (None si non applicable) même sur un retour
    # anticipé depuis le `try`.
    chemin_scratch = None
    try:
        # Revérification de l'état réel AVANT la première tentative (issue
        # #973, incident #969) : par lecture directe, jamais par la liste
        # déjà utilisée (potentiellement en retard) pour obtenir `issue` et
        # `labels` ci-dessus. Placée avant tout effet de bord GitHub
        # (`_demarrer_traitement` poste l'ACK) : une issue déjà fermée ou
        # marquée needs-human ne reçoit donc aucun commentaire.
        raison_ignoree = _raison_ignorer_avant_tentative(numero)
        if raison_ignoree is not None:
            _gerer_issue_ignoree_lecture_directe(numero, raison_ignoree)
            return

        chemin_scratch, statut_rep_travail_avant, ok = _preparer_lecture_active(numero, mode, dry_run, cwd_effectif)
        if not ok:
            return
        statut_outil_avant = _preparer_controle_outil(chemin_outil_lecture_exec, dry_run)

        # Issue #914 : détecté AVANT _demarrer_traitement (et non après, comme
        # le reste du mode interactif ci-dessous) pour lui éviter, à une
        # reprise, un second ACK et un second commit de sauvegarde — jamais
        # vrai pour une issue automatique (_interactif_deja_amorce n'est
        # consultée QUE si `est_interactif` l'est déjà, voir son propre
        # docstring), donc sans aucun effet sur ce chemin, `RELANCE` (#725)
        # compris.
        interactif_effectif = est_interactif(labels, mode)[0]
        reprise_interactive_vivante = (
            interactif_effectif and not dry_run and _interactif_deja_amorce(CFG.nom, numero)
        )

        est_relance, debut_traitement, nb_projets_actifs_debut, empreinte_configs_avant, \
            tete_avant_traitement, timeout_suggere_lancement, estimation_lancement, \
            commit_sauvegarde_watcher, backup_watcher_nouveaux_suivis = \
            _demarrer_traitement(numero, titre, body, mode, mode_txt, dry_run, cwd_effectif,
                                  reprise_interactive_vivante=reprise_interactive_vivante)

        # Mode interactif, étape 2 (étude #888 — issue #901), étendue par la
        # détection de fin par fichier de rapport (étape 3 — issue #903) :
        # branche entièrement séparée de la boucle de tentatives ci-dessous —
        # voir _traiter_issue_interactive. `est_interactif` (étape 1, #900) a
        # déjà écarté lecture seule et destination Windows. Un repli (tmux
        # absent du PATH, ou lancement échoué) fait retourner (False, None) :
        # le traitement se poursuit alors normalement, EXACTEMENT comme pour
        # une issue non interactive (aucune autre branche de code n'est
        # touchée par ce paramètre). `sortie_rapport` non None (issue #903) :
        # un rapport de clôture a été trouvé et lu — réutilise à l'identique
        # la chaîne de clôture habituelle (_finaliser_succes), EXACTEMENT
        # comme pour une tentative automatique réussie.
        if interactif_effectif:
            pris_en_charge, sortie_rapport = _traiter_issue_interactive(
                numero, titre, body, mode, timeout, modele,
                perimetre_effectif, cwd_effectif, chemin_scratch,
                chemin_worktree, chemin_outil_lecture_exec,
                worktree_repris, commits_ecart_worktree,
                tete_avant_traitement, commit_sauvegarde_watcher,
                backup_watcher_nouveaux_suivis, dry_run,
            )
            if pris_en_charge:
                if sortie_rapport is not None:
                    _finaliser_succes(numero, titre, body, labels, mode, timeout,
                                       avertissement_conflit, avertissement_worktree_deja_pris,
                                       avertissement_worktree_repris,
                                       sortie_rapport, debut_traitement, nb_projets_actifs_debut,
                                       est_relance, dry_run, cwd_effectif, tete_avant_traitement,
                                       1, timeout_suggere_lancement, estimation_lancement,
                                       commit_sauvegarde_watcher)
                return

        # None si critique (essais illimités) : voir le bloc de prompt "rang
        # de tentative" dans lancer_claude, qui affiche alors juste "N" sans
        # dénominateur.
        max_tentatives = None if critique else CFG.max_essais

        tentative = 0
        while True:
            tentative += 1
            log.info(f"  Tentative {tentative}/{CFG.max_essais if not critique else '∞'}...")

            succes, sortie, stderr_brut, duree_tentative, verdict_absent = _executer_une_tentative(
                numero, titre, body, dry_run, mode, timeout, modele,
                perimetre_effectif, cwd_effectif, verrou, chemin_scratch,
                chemin_worktree, empreinte_configs_avant, tentative,
                max_tentatives, tete_avant_traitement,
                worktree_repris, commits_ecart_worktree, chemin_outil_lecture_exec,
                commit_sauvegarde_watcher, backup_watcher_nouveaux_suivis)

            if _verifier_violation_scratch(numero, titre, labels, cwd_effectif, statut_rep_travail_avant):
                return

            if _verifier_violation_outil(numero, titre, labels, mode,
                                         chemin_outil_lecture_exec, statut_outil_avant):
                return

            if succes:
                _finaliser_succes(numero, titre, body, labels, mode, timeout,
                                   avertissement_conflit, avertissement_worktree_deja_pris,
                                   avertissement_worktree_repris,
                                   sortie, debut_traitement, nb_projets_actifs_debut, est_relance,
                                   dry_run, cwd_effectif, tete_avant_traitement,
                                   tentative, timeout_suggere_lancement, estimation_lancement,
                                   commit_sauvegarde_watcher)
                return

            # Échec
            log.warning(f"  ✗ Tentative {tentative} échouée : {sortie}")

            # Interruption demandée pour CETTE issue (#948/#949) : priorité
            # ABSOLUE sur tout le reste de la gestion d'échec ci-dessous — y
            # compris sur l'arrêt dit « critique » (_gerer_abandon_max_essais,
            # qui retenterait indéfiniment une issue critique). Vérifié en
            # tout premier, avant même le garde-fou verdict illisible (#777).
            if sortie == MARQUEUR_INTERRUPTION_DEMANDEE:
                _gerer_interruption_demandee(numero, labels, mode,
                                              avertissement_worktree_deja_pris,
                                              avertissement_worktree_repris)
                return

            # Panne réseau (issue #952, incident alchess #383 / diagnostique_
            # programme #115 du 24/11/2026) : un échec constaté au niveau du
            # PROCESS (`stderr_brut` non None — jamais un rapport d'agent
            # reclassé après coup par #581/#757, où `stderr_brut` vaut None,
            # cf. `_executer_une_tentative`) coïncidant avec une coupure
            # réseau NE DOIT PAS être classé comme une vraie erreur : sans ce
            # garde, un `claude` incapable d'atteindre son service échouait
            # en quelques secondes avec un code non nul, pris à tort pour une
            # authentification absente (#763) ou une erreur bloquante (#760)
            # — abandon définitif immédiat, needs-human, après seulement 1 ou
            # 2 tentatives sur 3. Si le réseau est bien revenu (ou n'a jamais
            # été coupé — cas très largement majoritaire), `_reseau_disponible`
            # répond immédiatement vrai et tout le reste de ce bloc d'échec
            # continue EXACTEMENT comme avant cette issue — aucun changement
            # de comportement hors panne.
            if stderr_brut is not None and not _reseau_disponible():
                if _attendre_retour_reseau(numero):
                    tentative -= 1  # cette tentative ne compte pas (issue #952)
                    continue
                # Panne plus longue que le maximum : abandon NORMAL, comme si
                # `CFG.max_essais` était atteint (la publication qui en
                # découle — commentaire d'échec + label needs-human — est de
                # toute façon mise en attente durable si `gh` échoue encore,
                # voir ajouter_label/commenter_issue).
                _gerer_abandon_max_essais(numero, titre, body, labels, mode, critique, tentative,
                                           sortie + " (après une coupure réseau prolongée)",
                                           timeout, avertissement_worktree_deja_pris,
                                           avertissement_worktree_repris,
                                           perimetre_effectif, cwd_effectif, debut_traitement,
                                           duree_tentative, chemin_outil_lecture_exec)
                return

            # Verdict illisible (#581) alors que le worktree a déjà avancé
            # (issue #777, incident chesscoach #123) : priorité la PLUS
            # HAUTE, avant même l'erreur bloquante ci-dessous — la preuve
            # qu'un travail a probablement eu lieu est déjà disponible sans
            # aucune analyse de texte, et retenter répéterait ce travail.
            # MÊME pour une issue critique (pas de retry infini ici).
            if verdict_absent:
                commits_au_dela = _commits_au_dela_sauvegarde(
                    cwd_effectif, tete_avant_traitement, commit_sauvegarde_watcher)
                if commits_au_dela:
                    _gerer_verdict_illisible_avec_commits(
                        numero, titre, body, labels, mode, sortie, commits_au_dela,
                        avertissement_worktree_deja_pris, avertissement_worktree_repris)
                    return

            # Erreur bloquante (clé révoquée, quota/crédit épuisé — issue
            # #760) : arrêt immédiat, prioritaire sur la trace de timeout et
            # sur l'abandon normal ci-dessous (et sur le retry infini des
            # issues critiques) — ce type d'erreur ne se résorbe pas en
            # retentant. Vérifié avant tout le reste du traitement de l'échec.
            # Recherche dans `stderr_brut` UNIQUEMENT (issue #761) — jamais
            # dans `sortie`, qui peut contenir le rapport rédigé par l'agent
            # après reclassification #581/#757 (voir _executer_une_tentative).
            cause_bloquante = _detecter_erreur_bloquante(stderr_brut)
            if cause_bloquante:
                _gerer_erreur_bloquante(numero, titre, body, labels, mode, sortie,
                                         cause_bloquante, avertissement_worktree_deja_pris,
                                         avertissement_worktree_repris)
                return

            # Tentative anormalement rapide (issue #763) : même priorité que
            # l'erreur bloquante ci-dessus (arrêt immédiat dès la première
            # occurrence, avant la trace de timeout et l'abandon normal) —
            # un échec de ce type n'a pas pu correspondre à un travail réel,
            # retenter ne sert à rien. Voir _duree_tentative_anormale pour la
            # restriction à `stderr_brut` non None (jamais sur un rapport
            # d'agent reclassé après coup par #581/#757).
            if _duree_tentative_anormale(stderr_brut, sortie, duree_tentative):
                _gerer_tentative_anormalement_rapide(numero, titre, body, labels, mode, sortie,
                                                      duree_tentative, avertissement_worktree_deja_pris,
                                                      avertissement_worktree_repris)
                return

            if sortie.startswith("Timeout après"):
                _tracer_tentative_expiree(numero, titre, body, labels, mode, debut_traitement, nb_projets_actifs_debut,
                                           tentative, timeout, timeout_suggere_lancement, estimation_lancement)

            if tentative >= CFG.max_essais:
                _gerer_abandon_max_essais(numero, titre, body, labels, mode, critique, tentative,
                                           sortie, timeout, avertissement_worktree_deja_pris,
                                           avertissement_worktree_repris,
                                           perimetre_effectif, cwd_effectif, debut_traitement,
                                           duree_tentative, chemin_outil_lecture_exec)
                return

            time.sleep(PAUSE_ENTRE_TENTATIVES)  # backoff entre tentatives

            # Revérification de l'état réel AVANT chaque relance après un
            # échec (issue #973, incident #969) : même lecture directe que
            # ci-dessus, juste avant que la boucle ne reparte pour une
            # nouvelle tentative — une fermeture ou un needs-human apparus
            # PENDANT les tentatives précédentes (ex. depuis l'interface)
            # empêchent désormais la tentative suivante.
            raison_ignoree = _raison_ignorer_avant_tentative(numero)
            if raison_ignoree is not None:
                _gerer_issue_ignoree_lecture_directe(numero, raison_ignoree)
                return
    finally:
        _nettoyer_apres_traitement(verrou, chemin_scratch, chemin_worktree, numero)

# ─── Point d'entrée public : dispatch séquentiel / parallèle (issue #337) ──────

def _lancer_thread_ecriture(issue: dict, dry_run: bool, chemin_worktree: Path | None,
                             echec_worktree_deja_pris: str | None = None,
                             worktree_repris: bool = False,
                             commits_ecart_worktree: int = 0,
                             avertissement_worktree_repris: str = "") -> None:
    """Cible du thread Python dédié à une tâche mode_write parallélisée (issue
    #337). Appelle simplement `_traiter_issue_synchrone` — toute la logique
    (ACK, verrou par chemin_travail, retries, fermeture, notifications) reste
    identique, seul le chemin de travail change. `_threads_ecriture` n'a PAS
    besoin d'être purgé ici explicitement : `_nettoyer_threads_ecriture_termines`
    (appelée à chaque décision de dispatch et en tête de boucle principale)
    détecte `thread.is_alive() == False` dès que cette fonction retourne.

    `echec_worktree_deja_pris` (issue #611) : transmis tel quel quand ce
    thread cible REP_TRAVAIL en tout dernier recours, après épuisement des
    tentatives de `_creer_worktree_avec_retries` — rend ce repli visible dans
    le compte-rendu de clôture (voir `_traiter_issue_synchrone`).

    `worktree_repris` / `commits_ecart_worktree` / `avertissement_worktree_repris`
    (issue #725) : transmis tel quel quand `chemin_worktree` a été REPRIS
    d'une tentative précédente de cette même issue plutôt que créé (voir
    `_preparer_worktree_ecriture`, appelée par `traiter_issue`)."""
    _traiter_issue_synchrone(issue, dry_run, chemin_worktree=chemin_worktree,
                              echec_worktree_deja_pris=echec_worktree_deja_pris,
                              worktree_repris=worktree_repris,
                              commits_ecart_worktree=commits_ecart_worktree,
                              avertissement_worktree_repris=avertissement_worktree_repris)


def traiter_issue(issue: dict, dry_run: bool) -> None:
    """Point d'entrée public, appelé par la boucle principale pour CHAQUE
    issue. Décide, pour une issue mode_write prête, entre traitement
    séquentiel classique et parallélisation via git worktree (issue #337) ;
    délègue tout le reste (lecture, lecture active, mode_write hors
    parallélisation) tel quel à `_traiter_issue_synchrone`, comportement
    inchangé depuis avant #337.

    Décision de parallélisation (voir commentaire de section au-dessus de
    `_threads_ecriture`) :
      - dry-run, ou issue traitée comme dynamique (`_traiter_comme_perimetre_
        dynamique`, issue #837 — projet à périmètre dynamique #125 dont
        REPO_CIBLE ne désigne PAS REP_TRAVAIL lui-même) → jamais de worktree,
        chemin historique intégral dans REP_TRAVAIL. Un projet dynamique
        dont REPO_CIBLE désigne REP_TRAVAIL (son propre dépôt, ex.
        diagnostique_programme développant son propre code) est traité
        comme un projet normal ci-dessous.
      - `MAX_WRITE_PARALLELE <= 1` (issue #577) → pas de thread (une seule
        tâche mode_write à la fois, thread principal), mais worktree dédié
        malgré tout : `_preparer_worktree_ecriture` puis
        `_traiter_issue_synchrone` appelée directement (bloquant) avec ce
        worktree. Échec de TOUTES les tentatives → repli direct sur
        REP_TRAVAIL, signalé activement (issue #611).
      - `MAX_WRITE_PARALLELE > 1` → TOUTE tâche mode_write du lot, y compris
        la première (issue #611 — plus d'exception REP_TRAVAIL pour le
        premier slot, cf. #577 contredit par #337), obtient un worktree dédié
        via `_preparer_worktree_ecriture` + thread. Échec de TOUTES les
        tentatives → repli en tout DERNIER recours sur REP_TRAVAIL, mais
        toujours en thread (pour que la boucle principale reste libre de
        traiter d'autres issues) : le verrou par chemin_travail (#189/#322)
        protège alors contre une collision avec un autre repli concurrent qui
        viserait lui aussi REP_TRAVAIL — simple différé au prochain cycle si
        REP_TRAVAIL est occupé. Signalé activement (notify-send + log.warning
        + mention dans le compte-rendu de clôture, issue #611/#589).
      - À `MAX_WRITE_PARALLELE` déjà atteint → différée au prochain cycle,
        sans même tenter de worktree.

    `_preparer_worktree_ecriture` (issue #725, dans les deux cas
    `MAX_WRITE_PARALLELE` ci-dessus) : reprend D'ABORD un worktree déjà
    existant et disponible pour CETTE MÊME issue (relance après un
    échec/timeout/needs-human — le travail déjà fait, commits compris, n'est
    alors PAS abandonné) ; seulement si aucun n'est trouvé, retombe sur le
    chemin historique `_creer_worktree_avec_retries` (nom standard, puis
    `-bis`/`-ter`, issue #611, pour une première exécution ou un dossier
    présent mais non enregistré comme worktree de ce dépôt).

    Issue #576 : une issue mode_write bloquée en `needs-human` (échec
    définitif, sans thread actif) continue d'occuper une place de
    `MAX_WRITE_PARALLELE` tant qu'Alain n'est pas intervenu — voir
    `_issue_write_bloquee_ajouter`/`_nb_issues_write_bloquees`. La place n'est
    libérée que lorsque le label est effectivement retiré (bouton
    « Relancer » #574, fichier RELANCE #516/#572, ou retrait manuel du label)
    ET l'issue toujours ouverte — détecté ci-dessous à la relecture des
    labels frais de CHAQUE cycle. La fermeture manuelle de l'issue (cas où
    elle disparaît purement et simplement de `lister_issues()`) est traitée
    séparément, en tête de boucle principale."""
    numero = issue["number"]
    labels = [l.get("name", "") for l in issue.get("labels", [])]

    # Déjà en cours dans un thread depuis un cycle précédent (mode_write
    # parallélisé) : ne pas re-dispatcher, laisser ce thread poursuivre.
    if any(t["numero"] == numero for t in _threads_ecriture_actifs()):
        return

    if _issues_en_cours_contient(numero):
        if LABEL_ECHEC in labels:
            # Toujours 'needs-human' : occupe sa place tant qu'Alain n'est
            # pas intervenu (issue #576).
            return
        # Le label a été retiré depuis le dernier cycle où cette issue était
        # suivie (bouton « Relancer » #574, fichier RELANCE #516/#572, ou
        # retrait manuel du label sur GitHub, issue toujours ouverte) : place
        # libérée, l'issue redevient éligible au traitement ci-dessous.
        log.info(
            f"  Issue #{numero} : label '{LABEL_ECHEC}' retiré depuis le dernier cycle — "
            f"place libérée, issue de nouveau éligible (issue #576)."
        )
        _issues_en_cours_retirer(numero)
        _issue_write_bloquee_retirer(numero)

    # Issue déjà finalisée (échec définitif ou résultat déjà posté) : chemin
    # rapide direct, pas de worktree à créer pour une issue qui ne va de toute
    # façon rien exécuter (_traiter_issue_synchrone le détecte immédiatement).
    if LABEL_ECHEC in labels or LABEL_FAIT in labels:
        _traiter_issue_synchrone(issue, dry_run)
        return

    mode = _deduire_mode(labels)
    body = issue.get("body") or ""

    if mode == MODE_ECRITURE and not dry_run and not _traiter_comme_perimetre_dynamique(body):
        actifs   = _threads_ecriture_actifs()
        bloquees = _nb_issues_write_bloquees()
        if len(actifs) + bloquees >= CFG.max_write_parallele:
            # Place(s) toutes occupées — par des threads actifs, et/ou par des
            # issues mode_write bloquées en needs-human (issue #576). Simple
            # `return` (pas de repli séquentiel direct comme auparavant dans
            # le cas plein-de-threads) : on ne sait pas ici si le verrou
            # REP_TRAVAIL est réellement libre, et le but explicite de #576
            # est justement d'empêcher ce repli tant qu'une place needs-human
            # n'est pas libérée.
            log.info(
                f"  Issue #{numero} : MAX_WRITE_PARALLELE ({CFG.max_write_parallele}) occupé "
                f"({len(actifs)} thread(s) actif(s) + {bloquees} bloquée(s) en needs-human, "
                f"issue #576) — traitement différé au prochain cycle."
            )
            return

        if CFG.max_write_parallele > 1:
            # TOUTE tâche mode_write, y compris la première du lot, obtient un
            # worktree dédié (issue #611 — corrige l'incohérence #577/#337 :
            # l'ancien premier slot visait REP_TRAVAIL sans isolation, cf.
            # commentaire de section au-dessus de `_threads_ecriture`).
            # PAS de _issues_en_cours_ajouter(numero) ICI : c'est
            # _traiter_issue_synchrone, exécutée DANS le thread, qui s'en
            # charge (comportement historique) — l'ajouter ici bloquerait le
            # thread dès sa première ligne (garde d'idempotence en tête de
            # _traiter_issue_synchrone). La déduplication inter-cycles est
            # déjà assurée par `_threads_ecriture` (vérifié plus haut).
            resultat_worktree = _preparer_worktree_ecriture(numero)
            chemin_worktree = resultat_worktree.chemin
            if chemin_worktree is not None:
                thread = threading.Thread(
                    target=_lancer_thread_ecriture, args=(issue, dry_run, chemin_worktree),
                    kwargs={
                        "worktree_repris": resultat_worktree.worktree_repris,
                        "commits_ecart_worktree": resultat_worktree.commits_ecart,
                        "avertissement_worktree_repris": resultat_worktree.avertissement_worktree_repris,
                    },
                    name=f"ecriture-issue-{numero}", daemon=True,
                )
                with _verrou_threads_ecriture:
                    _threads_ecriture.append({"numero": numero, "worktree": chemin_worktree, "thread": thread})
                if resultat_worktree.worktree_repris:
                    log.info(
                        f"  Issue #{numero} : lancement dans le worktree REPRIS {chemin_worktree} "
                        f"({len(actifs) + 1}/{CFG.max_write_parallele}) — parallélisation mode_write "
                        f"(issue #337), reprise de relance (issue #725)."
                    )
                else:
                    log.info(
                        f"  Issue #{numero} : lancement dans le worktree {chemin_worktree} "
                        f"({len(actifs) + 1}/{CFG.max_write_parallele}) — parallélisation mode_write (issue #337)."
                    )
                thread.start()
                return

            # Toutes les tentatives (nom standard + -bis + -ter) ont échoué :
            # repli en tout DERNIER recours dans REP_TRAVAIL, en tâche de fond
            # comme les autres slots — le verrou par chemin_travail (#189/#322)
            # protège contre une collision avec un autre repli concurrent qui
            # viserait lui aussi REP_TRAVAIL. Signalé activement (issue #611,
            # pas un chemin normal) : notify-send + log.warning ici,
            # + mention dans le compte-rendu de clôture assurée par
            # `_traiter_issue_synchrone` via `echec_worktree_deja_pris`
            # (transmis à travers `_lancer_thread_ecriture`, issue #589).
            _signaler_repli_worktree_echoue(numero, resultat_worktree.raison_deja_pris)
            thread = threading.Thread(
                target=_lancer_thread_ecriture,
                args=(issue, dry_run, None, resultat_worktree.raison_deja_pris),
                name=f"ecriture-issue-{numero}", daemon=True,
            )
            with _verrou_threads_ecriture:
                _threads_ecriture.append({"numero": numero, "worktree": None, "thread": thread})
            thread.start()
            return
        else:
            # MAX_WRITE_PARALLELE <= 1 (issue #577) : pas de parallélisation
            # entre tâches mode_write (une seule à la fois, thread principal —
            # PAS de threading.Thread ici), mais REP_TRAVAIL reste isolé
            # d'Alain comme au-dessus du seuil : la tâche obtient malgré tout
            # un worktree dédié, et s'exécute directement (appel bloquant,
            # sans thread) dedans. Échec de TOUTES les tentatives de création
            # du worktree (nom standard + -bis + -ter, issue #611) → repli
            # direct sur REP_TRAVAIL ci-dessous via `chemin_worktree=None`,
            # signalé activement comme pour le cas parallélisé ci-dessus.
            resultat_worktree = _preparer_worktree_ecriture(numero)
            chemin_worktree = resultat_worktree.chemin
            if chemin_worktree is not None:
                if resultat_worktree.worktree_repris:
                    log.info(
                        f"  Issue #{numero} : traitement séquentiel dans le worktree REPRIS "
                        f"{chemin_worktree} — isolation de REP_TRAVAIL systématique "
                        f"(issue #577), reprise de relance (issue #725)."
                    )
                else:
                    log.info(
                        f"  Issue #{numero} : traitement séquentiel dans le worktree "
                        f"{chemin_worktree} — isolation de REP_TRAVAIL systématique "
                        f"(issue #577)."
                    )
            else:
                _signaler_repli_worktree_echoue(numero, resultat_worktree.raison_deja_pris)
            _traiter_issue_synchrone(issue, dry_run, chemin_worktree=chemin_worktree,
                                      echec_worktree_deja_pris=resultat_worktree.raison_deja_pris,
                                      worktree_repris=resultat_worktree.worktree_repris,
                                      commits_ecart_worktree=resultat_worktree.commits_ecart,
                                      avertissement_worktree_repris=resultat_worktree.avertissement_worktree_repris)
            return

    _traiter_issue_synchrone(issue, dry_run)

# ─── Trace d'arrêt + détection d'un arrêt non propre (issue #945) ──────────────
# Contexte (étude #938) : le 23/11/2026, un watcher de projet a disparu
# brutalement (aucun signal tracé, aucune exception, aucune auto-extinction) —
# cause probable : un signal NON interceptable (SIGKILL, OOM killer), que
# Python ne peut par construction jamais journaliser lui-même. Deux volets
# complémentaires :
#  1. _gestionnaire_signal_arret ci-dessous journalise tout arrêt dont le
#     process PEUT connaître la cause (SIGTERM — seul signal qui termine un
#     process Python sans passer par KeyboardInterrupt) ; le comportement
#     d'arrêt lui-même ne change pas, il est seulement désormais tracé, exactement
#     comme le KeyboardInterrupt existant (SIGINT) l'était déjà.
#  2. detecter_arret_non_propre, appelée au démarrage SUIVANT, détecte après
#     coup un arrêt dont la cause n'a PU être tracée (le fichier PID de la
#     session précédente existe encore, alors que son process n'est plus vivant
#     — aucune des sorties propres existantes, qui retirent toutes ce fichier,
#     n'a donc eu l'occasion de s'exécuter).

def _nom_signal(numero_signal: int) -> str:
    """Nom lisible d'un numéro de signal (ex. 'SIGTERM'), replié sur le numéro
    brut si `numero_signal` ne correspond à aucun membre connu de `signal.Signals`
    (portabilité : certains numéros n'existent que sur certaines plateformes)."""
    try:
        return signal.Signals(numero_signal).name
    except ValueError:
        return str(numero_signal)


def _gestionnaire_signal_arret(numero_signal: int, frame) -> None:
    """Gestionnaire de SIGTERM (issue #945) : seul signal de terminaison qui,
    SANS gestionnaire installé, tue un process Python immédiatement et
    silencieusement (SIGINT, lui, lève déjà KeyboardInterrupt — voir son
    traitement existant dans la boucle principale ci-dessous, inchangé).
    Reproduit EXACTEMENT le même arrêt propre que ce traitement existant
    (nettoyage du fichier PID, sortie 0) : le comportement d'arrêt ne change
    pas, seule la trace — ce log.info — est ajoutée.

    Sous Windows, `os.kill(pid, signal.SIGTERM)` (app/watchers.py::_arreter_pid)
    appelle directement TerminateProcess : aucun signal n'y est réellement
    délivré, ce gestionnaire n'y est donc jamais invoqué — sans changement,
    déjà documenté dans _arreter_pid."""
    log.info(f"Watcher arrêté par signal {_nom_signal(numero_signal)} — arrêt demandé, sortie propre.")
    DOSSIER_LOGS.joinpath(f"watcher-{CFG.nom}.pid").unlink(missing_ok=True)
    _reinitialiser_panne_reseau_a_la_sortie(f"arrêt par signal {_nom_signal(numero_signal)}")
    sys.exit(0)


def _derniere_ligne_journal(fichier_log: Path) -> str:
    """Dernière ligne non vide du journal `fichier_log` tel qu'il existait
    avant ce démarrage (best-effort, pure lecture) — sert à dater la fin de la
    session précédente dans l'avertissement d'arrêt non propre ci-dessous. Lit
    seulement les derniers octets (pas tout le fichier, potentiellement
    volumineux) : une ligne de log ne dépasse jamais quelques centaines
    d'octets en pratique, 8 Kio laisse une large marge."""
    try:
        taille = fichier_log.stat().st_size
        with open(fichier_log, "rb") as f:
            f.seek(max(0, taille - 8192))
            contenu = f.read().decode("utf-8", errors="replace")
        lignes = [l for l in contenu.splitlines() if l.strip()]
        return lignes[-1] if lignes else "(journal vide)"
    except OSError:
        return "(journal introuvable)"


def formuler_avertissement_arret_non_propre(pid_ancien: int | None, derniere_ligne: str) -> str:
    """Message pur (aucune I/O, testable sans mock) de l'avertissement journalisé
    par detecter_arret_non_propre ci-dessous."""
    pid_txt = str(pid_ancien) if pid_ancien is not None else "inconnu"
    return (f"⚠️ Arrêt précédent non propre détecté : le fichier PID de la "
            f"session précédente (pid {pid_txt}) existait encore à ce "
            f"démarrage et son process n'est plus actif — aucune des sorties "
            f"propres connues (auto-extinction, arrêt demandé) ne l'a donc "
            f"retiré, cause probablement un signal non interceptable (issue "
            f"#945). Dernière ligne du journal avant ce démarrage : {derniere_ligne}")


def detecter_arret_non_propre(cfg: Config) -> None:
    """Au démarrage d'un watcher de projet (issue #945), journalise un
    avertissement net si le fichier PID laissé par le lancement précédent
    existe encore et que son process n'est plus vivant. Appelée APRÈS
    acquerir_verrou_processus (donc jamais en présence d'un watcher concurrent
    réellement vivant pour ce même projet) et AVANT toute écriture dans ce
    même fichier PID ou tout premier log.info de cette session — sans quoi la
    « dernière ligne du journal » lue ci-dessous serait déjà la nôtre."""
    pid_file = DOSSIER_LOGS / f"watcher-{cfg.nom}.pid"
    if not pid_file.exists():
        return
    try:
        pid_ancien = int(pid_file.read_text().strip())
    except (OSError, ValueError):
        pid_ancien = None
    if pid_ancien is not None and _pid_vivant(pid_ancien):
        # Prudence (voir docstring de _pid_vivant) : ne devrait pas arriver,
        # acquerir_verrou_processus a déjà écarté tout watcher concurrent
        # réellement vivant pour ce même projet — pas un arrêt non propre.
        return
    log.warning(formuler_avertissement_arret_non_propre(
        pid_ancien, _derniere_ligne_journal(cfg.fichier_log)))


def nettoyer_marqueur_panne_reseau_perime() -> None:
    """Un marqueur de panne réseau (issue #952, §17.5) ne doit jamais
    survivre à son watcher (issue #1005) : appelée au tout début de `main()`,
    AVANT le premier cycle, alors que `_raisons_panne_reseau` de CETTE
    session démarre forcément vide — si le fichier existe quand même, c'est
    forcément celui d'une session précédente, qu'un arrêt brutal (kill -9,
    coupure d'alimentation, OOM killer) a empêché de le retirer lui-même
    (`_signaler_sortie_panne_reseau`, appelé en `finally`/à la sortie de
    panne normale, jamais atteint dans ce cas). Supprimé inconditionnellement
    : le compteur de raisons actives reparts de zéro, une panne réseau
    toujours en cours sera redétectée normalement dès le prochain cycle/
    tentative — jamais perdue, seulement plus jamais figée indéfiniment."""
    marqueur = _chemin_marqueur_panne_reseau()
    if marqueur.exists():
        log.warning(
            f"⚠ Marqueur de panne réseau périmé trouvé à ce démarrage "
            f"({marqueur.name}) — supprimé (issue #1005) : il appartient "
            f"forcément à une session précédente (le compteur de raisons "
            f"actives de CETTE session démarre toujours vide)."
        )
    marqueur.unlink(missing_ok=True)


# ─── Boucle principale ─────────────────────────────────────────────────────────

def main():
    global CFG

    parser = argparse.ArgumentParser(description="Bridge watcher — agent Linux (multi-projets)")
    parser.add_argument("--config", required=True, help="Fichier de config du projet (ex. configs/bridge_agent.conf)")
    parser.add_argument("--dry-run", action="store_true", help="Simule sans lancer Claude Code")
    parser.add_argument("--interval", type=int, default=None, help="Surcharge l'intervalle de polling (secondes)")
    args = parser.parse_args()

    # Résolution tolérante du chemin de config : tel quel, sinon relatif au script.
    chemin = Path(args.config)
    if not chemin.exists():
        chemin = DOSSIER_SCRIPT / args.config

    CFG = charger_config(chemin)
    configurer_logs(CFG)

    # Verrou d'instance unique par projet (issue #908) — AVANT toute autre
    # chose, avant même le fichier PID ci-dessous : un second watcher pour ce
    # MÊME projet, lancé par erreur en parallèle (interface new_issue.py,
    # unité systemd `watcher@<projet>`, ou terminal manuel — peu importe
    # lequel des deux arrive en second), s'arrête ici, proprement, sans
    # jamais écraser le fichier PID du watcher légitime ni traiter la moindre
    # issue. Voir acquerir_verrou_processus ci-dessus pour le détail du
    # mécanisme (verrou OS, jamais hérité par un enfant, libéré
    # automatiquement par le noyau même après un `kill -9`).
    if not acquerir_verrou_processus(CFG.nom):
        log.error(f"Un autre watcher est déjà actif pour le projet « {CFG.nom} » "
                  f"(verrou {_chemin_verrou_processus(CFG.nom)} détenu par un autre "
                  f"process) — arrêt immédiat de CETTE instance, aucune issue ne sera "
                  f"traitée par elle (issue #908).")
        sys.exit(EXIT_VERROU_DEJA_PRIS)

    # Détection d'un arrêt non propre de la session précédente (issue #945) —
    # AVANT toute écriture du fichier PID ci-dessous (sinon plus rien à
    # détecter, on vient de l'écraser) et avant le premier log.info de CETTE
    # session (sinon la « dernière ligne » lue serait déjà la nôtre).
    detecter_arret_non_propre(CFG)

    # Marqueur de panne réseau périmé (issue #1005) — AVANT tout le reste,
    # pour la même raison que detecter_arret_non_propre ci-dessus : au cas où
    # la session précédente ait été tuée alors qu'elle le tenait posé.
    nettoyer_marqueur_panne_reseau_perime()

    # Trace de la cause d'un arrêt, volet signal (issue #945) : SIGTERM est le
    # seul signal de terminaison qui, sans gestionnaire installé, tuerait ce
    # process immédiatement et silencieusement — SIGINT lève déjà
    # KeyboardInterrupt, déjà tracé et géré ci-dessous. Posé ici, après le
    # verrou (jamais pour l'instance refusée ci-dessus, qui n'a pas encore de
    # fichier PID à elle) et avant le fichier PID (pour que CFG.nom, lu par le
    # gestionnaire, soit déjà celui de CETTE instance).
    signal.signal(signal.SIGTERM, _gestionnaire_signal_arret)

    # Fichier PID auto-publié (issue #596) : jusqu'ici c'était le lanceur
    # (app/watchers.py::demarrer_watcher, via subprocess.Popen) qui écrivait
    # logs/watcher-<nom>.pid après coup. Depuis #596 le watcher peut aussi être
    # lancé directement par systemd (`watcher@<nom>.service`), sans passer par
    # demarrer_watcher : le watcher publie donc lui-même son PID, quel que
    # soit son mode de lancement (terminal, Popen, systemd). Toute la
    # détection existante (app.watchers.watcher_actif, _watcher_actif/
    # detecter_conflit_watcher ci-dessous, app.interruption.interrompre_linux)
    # continue de lire ce même fichier sans autre changement.
    pid_file = DOSSIER_LOGS / f"watcher-{CFG.nom}.pid"
    pid_file.parent.mkdir(parents=True, exist_ok=True)
    pid_file.write_text(str(os.getpid()))

    # Job Object persistant (issue #695) : AVANT tout lancement de claude,
    # pour que sa descendance en hérite dès sa création — voir
    # _preparer_job_persistant_windows. Sans effet/appel sous Linux.
    if os.name == "nt":
        _preparer_job_persistant_windows(CFG.nom)

    intervalle = args.interval if args.interval is not None else CFG.intervalle

    log.info("=" * 60)
    log.info(f"Bridge watcher démarré — projet: {CFG.nom} — dépôt: {CFG.depot} — label: {CFG.label}")
    log.info(f"cwd Claude Code: {CFG.rep_travail} — journal: {CFG.fichier_log}")
    log.info(f"Polling toutes les {intervalle}s — dry-run: {args.dry_run}")
    log.info(f"contexte projet: {CFG.fichier_contexte or 'aucun'}")
    log.info("=" * 60)

    # Identifiant GitHub autorisé (issue #859, garde-fou §8) : une seule fois
    # par processus, AVANT le premier appel à lister_issues() — sys.exit
    # immédiat et explicite si indéterminable, plutôt que de démarrer et
    # rejeter silencieusement chaque issue cycle après cycle.
    verifier_identite_demarrage()

    # Vérification des labels GitHub requis (issue #816) : une seule fois par
    # processus, ici plutôt qu'en tête de boucle, APRÈS configurer_logs (pour
    # que le résultat soit journalisé) et AVANT le premier appel à
    # lister_issues() (qui filtre déjà sur CFG.label — un label manquant doit
    # être rattrapé avant que la moindre issue ne soit traitée).
    verifier_labels_demarrage(CFG)

    if not CFG.rep_travail.is_dir():
        log.warning(f"⚠️  Le répertoire de travail '{CFG.rep_travail}' n'existe pas (ou n'est pas un dossier). "
                    f"Claude Code échouera tant que ce n'est pas corrigé dans la config.")

    if args.dry_run:
        log.info("[DRY-RUN] Mode simulation activé — Claude Code ne sera pas lancé.")

    if CFG.delai_inactivite_min > 0:
        log.info(f"Auto-extinction activée : arrêt après {CFG.delai_inactivite_min} min sans issue traitable.")
    else:
        log.info("Auto-extinction désactivée (DELAI_INACTIVITE_MIN = 0) — watcher permanent.")

    if CFG.max_write_parallele > 1:
        log.info(f"Parallélisation mode_write via worktrees activée (issue #337) : MAX_WRITE_PARALLELE={CFG.max_write_parallele}.")
    else:
        log.info(f"Parallélisation mode_write désactivée (MAX_WRITE_PARALLELE={CFG.max_write_parallele}) — traitement séquentiel, mais toujours isolé dans un worktree dédié (issue #577), REP_TRAVAIL libre pour Alain.")

    # Horloge monotone d'inactivité (issue #200). Initialisée AVANT la boucle
    # pour qu'un watcher fraîchement démarré ne s'éteigne pas au premier cycle,
    # puis réarmée à chaque cycle comportant au moins une issue traitable.
    derniere_activite = time.monotonic()

    # État de panne réseau sur la LISTE des issues (issue #952, point 1) —
    # True entre le cycle où `lister_issues()` a échoué et celui où elle
    # réussit de nouveau. Gouverne : la suspension (pas la remise à zéro) du
    # compteur d'inactivité ci-dessous, et le fait qu'aucune issue needs-human
    # n'est déclarée disparue pendant la panne (voir `_reconcilier_issues_en_
    # cours_fermees`, jamais appelée tant que `issues is None`).
    en_panne_liste = False
    instant_debut_panne_liste: float | None = None

    # Rejeu au démarrage (issue #952, point 2) : si le watcher a été arrêté
    # (volontairement ou non) alors que des publications restaient en
    # attente d'un cycle précédent, on les rejoue ICI, avant le premier
    # cycle — sans attendre un premier `lister_issues()` réussi.
    if nb_publications_en_attente() > 0:
        log.info(
            f"↻ {nb_publications_en_attente()} publication(s) en attente "
            f"trouvée(s) au démarrage — rejeu dans l'ordre d'origine (issue #952)."
        )
        rejouer_publications_en_attente()

    while True:
        # Test d'inactivité en tête de cycle, AVANT lister_issues() et AVANT tout
        # traitement (issue #200). Rester dans la boucle synchrone garantit qu'un
        # cycle de retry en cours (ex. #183, jusqu'à ~20 min) n'est jamais
        # interrompu : on ne teste qu'entre deux cycles complets. delai 0 =
        # mécanisme désactivé.
        if CFG.delai_inactivite_min > 0:
            # Garde-fou parallélisation mode_write (issue #337, point 8) :
            # jamais d'extinction tant qu'un thread mode_write tourne encore,
            # même si le délai d'inactivité est dépassé — un worktree en
            # thread n'est pas nécessairement reflété par `issue_traitable`
            # au même instant (labels re-synchronisés au poll suivant).
            # `_threads_ecriture_actifs()` purge les threads terminés à
            # chaque appel : réévalué à CHAQUE cycle, donc dès qu'un thread se
            # termine, l'extinction redevient possible au cycle suivant.
            threads_ecriture_actifs = _threads_ecriture_actifs()
            nb_en_attente = nb_publications_en_attente()
            if threads_ecriture_actifs:
                log.debug(
                    f"Auto-extinction différée : {len(threads_ecriture_actifs)} "
                    f"tâche(s) mode_write encore active(s) en thread (issue #337)."
                )
            elif nb_en_attente:
                # Issue #952, point 2 : tant qu'il reste des publications en
                # attente (texte déjà produit, juste pas encore republié), le
                # watcher ne s'éteint pas — sans ça, un rapport resterait en
                # attente indéfiniment si personne ne relance le watcher.
                log.debug(
                    f"Auto-extinction différée : {nb_en_attente} publication(s) "
                    f"GitHub encore en attente de republication (issue #952)."
                )
            elif en_panne_liste:
                # Issue #952, point 1 : compteur SUSPENDU (pas remis à zéro,
                # pas testé) tant que la liste des issues ne peut pas être
                # lue — une panne ne doit jamais se faire passer pour de
                # l'inactivité réelle. Une seule ligne au début/à la fin de
                # la panne (voir plus bas), pas ici à chaque cycle.
                pass
            else:
                inactif_s = time.monotonic() - derniere_activite
                if inactif_s > CFG.delai_inactivite_min * 60:
                    log.info(f"⏻ Auto-extinction : aucune issue traitable depuis "
                             f"{CFG.delai_inactivite_min} min — arrêt propre du watcher.")
                    # Nettoyage du fichier PID, par cohérence avec arreter_watcher()
                    # (app/watchers.py) : sans ça l'interface afficherait un PID
                    # orphelin au lieu de « inactif ».
                    pid_file = DOSSIER_LOGS / f"watcher-{CFG.nom}.pid"
                    pid_file.unlink(missing_ok=True)
                    _reinitialiser_panne_reseau_a_la_sortie("auto-extinction pour inactivité")
                    sys.exit(EXIT_INACTIVITE)

        try:
            # Rafraîchissement automatique du clone local en début de cycle
            # (issue #185). Choix : au début du cycle, sur CFG.rep_travail (le
            # clone fixe du projet), plutôt qu'avant chaque issue — c'est le
            # dépôt propre du watcher, il ne change pas d'une issue à l'autre, et
            # un pull par cycle suffit à la fraîcheur voulue. Les projets à
            # périmètre dynamique (REPO_CIBLE par issue) ne sont volontairement
            # PAS rafraîchis ici : ce sont des dépôts-cibles d'audit, pas le clone
            # de travail du watcher. Best-effort, jamais bloquant.
            rafraichir_depot(CFG.rep_travail, dry_run=args.dry_run)
            # Alerte accumulation de worktrees (issue #432), best-effort et
            # silencieuse en dessous du seuil — voir verifier_accumulation_worktrees().
            verifier_accumulation_worktrees()
            # Plafonnement défensif de MAX_WRITE_PARALLELE (issue #568), best-effort et
            # silencieux sous le plafond — voir verifier_plafond_max_write_parallele().
            verifier_plafond_max_write_parallele()
            issues = lister_issues()

            if issues is None:
                # Issue #952, point 1 : panne réseau/GitHub sur la LISTE —
                # DISTINCTE d'une liste vide. Pendant ce cycle : aucune issue
                # n'est déclarée disparue (_reconcilier_issues_en_cours_
                # fermees n'est PAS appelée), aucune règle de fermeture
                # manuelle n'est appliquée, et rien n'est traité. Une seule
                # ligne au début de la panne (jamais une par cycle).
                if not en_panne_liste:
                    log.error(
                        "⚠ Panne réseau/GitHub détectée : impossible de lister "
                        "les issues (gh issue list a échoué) — en attente du "
                        "retour. Aucune issue ne sera déclarée disparue, "
                        "auto-extinction suspendue tant que la liste reste "
                        "illisible (issue #952)."
                    )
                    instant_debut_panne_liste = time.monotonic()
                    _signaler_entree_panne_reseau("liste_issues")
                en_panne_liste = True
            else:
                if en_panne_liste:
                    duree_panne = time.monotonic() - (instant_debut_panne_liste or time.monotonic())
                    # Suspendu, PAS remis à zéro (issue #952, point 1) : on
                    # décale `derniere_activite` de la durée de la panne, pour
                    # que le temps passé sans pouvoir lister les issues ne
                    # compte jamais comme de l'inactivité réelle.
                    derniere_activite += duree_panne
                    log.info(
                        f"✓ Réseau/GitHub de retour — reprise normale après "
                        f"{duree_panne:.0f}s d'impossibilité de lister les "
                        f"issues (compteur d'inactivité suspendu, pas remis à "
                        f"zéro, pendant cette durée)."
                    )
                    en_panne_liste = False
                    instant_debut_panne_liste = None
                    _signaler_sortie_panne_reseau("liste_issues")
                # Rejeu des publications en attente (issue #952, point 2) :
                # juste après un `gh issue list` réussi, preuve fraîche que
                # GitHub répond, SANS appel réseau supplémentaire pour le
                # constater. S'arrête au premier échec (ordre préservé).
                rejouer_publications_en_attente()
                # Libère les places needs-human dont l'issue a été fermée
                # manuellement sur GitHub entre deux cycles (issue #576, cas 3) —
                # AVANT le calcul de travail_a_faire/traiter_issue ci-dessous,
                # sans quoi une place ainsi libérée resterait comptée jusqu'au
                # cycle suivant.
                _reconcilier_issues_en_cours_fermees(issues)
                # Activité = présence d'au moins une issue réellement traitable (ni
                # done, ni needs-human). On réarme AVANT le traitement : le cycle qui
                # suit ne testera l'inactivité qu'une fois ce traitement terminé, donc
                # un retry long n'est jamais interrompu (issue #200).
                travail_a_faire = any(issue_traitable(i) for i in issues)
                if travail_a_faire:
                    derniere_activite = time.monotonic()
                if issues:
                    log.info(f"{len(issues)} issue(s) en attente.")
                    for issue in issues:
                        traiter_issue(issue, dry_run=args.dry_run)
                else:
                    log.debug("Aucune issue en attente.")
                # Réarmement APRÈS traitement (issue #217). Le réarme d'avant-cycle
                # (ci-dessus) date le DÉBUT du travail, pas sa fin : le traitement
                # d'une (ou plusieurs) issue(s) peut s'étirer bien au-delà du délai
                # d'inactivité — plusieurs timeouts de 300s + retries en cascade, cf.
                # log watcher-scrabble 24/07/2026 : ~23 min pour une seule issue. Sans
                # ce second réarme, l'horloge resterait « périmée » (figée au début du
                # cycle) et le test d'extinction en tête du cycle SUIVANT se
                # déclencherait immédiatement après un travail réel qui vient tout
                # juste de se terminer (extinction ~14 s après un succès). On réarme
                # donc de nouveau ICI, avec l'instant réel de fin de traitement, dès
                # qu'au moins une issue traitable a été traitée ce cycle. L'extinction
                # reste possible quand plus rien n'est traitable (le flag est faux).
                if travail_a_faire:
                    derniere_activite = time.monotonic()
        except KeyboardInterrupt:
            # SIGINT (Ctrl+C en terminal) lève directement cette exception,
            # sans passer par _gestionnaire_signal_arret — nom explicite
            # (issue #945) pour rester cohérent avec sa trace.
            log.info(f"Watcher arrêté par signal {_nom_signal(signal.SIGINT)} "
                     f"— interruption terminal, sortie propre.")
            pid_file.unlink(missing_ok=True)
            _reinitialiser_panne_reseau_a_la_sortie(f"arrêt par signal {_nom_signal(signal.SIGINT)}")
            sys.exit(0)
        except Exception as e:
            log.error(f"Erreur boucle principale : {e}")

        time.sleep(intervalle)

if __name__ == "__main__":
    try:
        main()
    except SystemExit:
        raise
    except BaseException as e:
        # Filet de sécurité (issue #945) : toute exception qui échapperait à
        # la boucle principale (laquelle attrape déjà `Exception` sans
        # jamais s'arrêter, voir ci-dessus) — par exemple une exception levée
        # AVANT la boucle (vérifications de démarrage) ou un type qui
        # n'hérite pas d'Exception — est journalisée avant de se propager
        # réellement : SystemExit (sorties propres déjà journalisées plus
        # haut, y compris via _gestionnaire_signal_arret) est seul exclu.
        log.critical(f"Watcher terminé par une exception non interceptée "
                     f"({type(e).__name__}: {e}) — la boucle principale s'arrête.")
        # Issue #1005 : cette sortie n'est jamais propre (exception non
        # interceptée) — même best-effort que les sorties propres
        # ci-dessus, sinon une panne réseau active à cet instant laisserait
        # son marqueur posé indéfiniment.
        _reinitialiser_panne_reseau_a_la_sortie(f"exception non interceptée ({type(e).__name__})")
        raise
