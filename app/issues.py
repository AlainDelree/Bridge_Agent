"""Gestion des issues du bridge (création, consultation, annulation).

Extraite de new_issue.py à l'étape 7 du refactoring modulaire. Regroupe la
construction du body markdown et des labels, ainsi que les routes Flask liées
aux issues : aperçu de la commande gh, envoi, listes et détail.
"""

import json
import logging
import os
import re
import subprocess
import sys  # noqa: F401 (conservé pour parité avec les autres modules extraits)
import tempfile
import time
import unicodedata
from datetime import datetime, timezone
from pathlib import Path

from flask import jsonify, request
from werkzeug.utils import secure_filename

from app.projets import projet_par_nom, MODELES_VALIDES, MODELE_DEFAUT_GLOBAL
from app.auth import login_requis  # noqa: F401 (exporté pour l'enregistrement des routes)
# projet_par_nom (app.projets) a déjà inséré la racine dans sys.path : l'import
# du watcher fonctionne. On réutilise ses primitives pour éviter toute dérive
# entre le calcul du watcher et celui du badge (issues #91 et #106).
from watcher import (est_titre_chef, deduire_type_issue, PAUSE_ENTRE_TENTATIVES,
                     _est_depot_git, LABEL_ECRITURE, LABEL_SCRATCH,
                     LABEL_NOTIF_PC,
                     LABEL_ECHEC, extraire_complexite,
                     LABEL_SANS_COMPLEXITE, complexite_reconnue,  # (issue #844)
                     NIVEAUX_COMPLEXITE,  # sélecteur de complexité web (issue #848)
                     PLANCHER_TIMEOUT_ECRITURE,  # (issue #752)
                     valider_repo_cible,  # (issue #829, étend #125/#567)
                     # estimer_duree et son historique (issue #845) : déplacés
                     # dans watcher.py, SEULE source désormais — le watcher a
                     # besoin d'appeler l'EXACTE même fonction pour figer, au
                     # lancement d'une issue, la même estimation que celle
                     # affichée ici. Comportement inchangé, import seulement.
                     FICHIER_HISTORIQUE, FICHIER_ETAT_TIMEOUT,
                     SEUIL_ESTIM_CORRECT, SEUIL_ESTIM_SUR,
                     _charger_historique, estimer_duree)
# État partagé du quota GraphQL (issue #615) : rafraîchi après chaque appel gh
# SIGNIFICATIF de ce module (création/fermeture d'issue).
from etat_rate_limit import maj_rate_limit
# Alerte explicite de panne GitHub (issue #732) : classification d'un échec gh
# (panne probable ou erreur normale) + suivi d'épisode, branchés sur les points
# d'appel gh principaux de ce module (listes, détail, création, labels).
from app import github_status
# Journal des rechargements de liste (issue #933 point 5) — réutilise le
# journal de charge/diagnostic de l'interface déjà existant (issue #835/#917),
# plutôt qu'un nouveau fichier : app/projets (importé plus haut) a déjà inséré
# la racine du dépôt dans sys.path.
import mesure_charge_interface as mci

log = logging.getLogger(__name__)

# Racine du projet (dossier parent du package app/).
DOSSIER_SCRIPT = Path(__file__).resolve().parent.parent

# Consignes injectées (architecture à trois couches, issues #209/#211) : depuis
# #211 la lecture des consignes (consignes/globales.md, type_<type>.md,
# projet_<projet>.md) et leur injection ont été DÉPLACÉES dans watcher.py, où
# elles sont ajoutées au prompt CCL au moment du traitement (couverture
# universelle, tous chemins de création). app/issues.py ne les réinjecte donc
# plus dans le corps de l'issue GitHub. Voir watcher.py::_consignes_injectees et
# §12.1 de BRIDGE_AGENT_DOC.md.

# FICHIER_HISTORIQUE / FICHIER_ETAT_TIMEOUT / SEUIL_ESTIM_CORRECT /
# SEUIL_ESTIM_SUR (issue #108, #221) : importés de watcher.py depuis l'issue
# #845 (voir le bloc d'import ci-dessus) — c'est désormais là leur SEULE
# définition, avec estimer_duree() lui-même.

# ─── Pièces jointes image des issues (issue #191, isolation #248) ─────────────
# Dossier (à la racine de la branche dédiée NOM_BRANCHE_PIECES_JOINTES, PAS de
# la branche de travail) où sont committées les images jointes à une issue,
# puis référencées dans son corps via une URL raw.githubusercontent.com. Voir
# joindre_image() plus bas et §18 de BRIDGE_AGENT_DOC.md pour le mécanisme
# complet et l'exception « push par Alain ».
DOSSIER_PIECES_JOINTES = "issue-attachments"
# Branche ORPHELINE (aucun ancêtre commun avec master/main) dédiée aux pièces
# jointes (issue #248) : le push de joindre_image() ne publie QUE cette
# référence, jamais la branche de travail — un push sur HEAD:<branche> aurait
# emporté avec lui tout commit local non relu par Alain (violation du
# garde-fou « CCL ne pousse jamais »). Le commit est construit par plomberie
# git (hash-object/read-tree/update-index/write-tree/commit-tree) SANS toucher
# à l'arbre de travail ni à HEAD du dépôt courant : un watcher peut être en
# train d'y exécuter une tâche mode_write au même moment.
NOM_BRANCHE_PIECES_JOINTES = "pieces-jointes"
# Types MIME acceptés → extension canonique du fichier sauvegardé. On n'accepte
# que des formats image passifs qui s'affichent nativement dans les issues GitHub
# (PNG, JPEG, GIF) — pas de code exécutable embarqué, même famille de risque
# (issue #192 pour l'ajout du GIF).
TYPES_IMAGE_ACCEPTES = {
    "image/png":  ".png",
    "image/jpeg": ".jpg",
    "image/gif":  ".gif",
}
# Signatures binaires (magic bytes) de contrôle : on ne se fie pas au seul
# Content-Type déclaré par le navigateur, on vérifie aussi les premiers octets.
# Le GIF a deux signatures historiques (GIF87a / GIF89a) — on accepte les deux.
SIGNATURES_IMAGE = {
    "image/png":  (b"\x89PNG\r\n\x1a\n",),
    "image/jpeg": (b"\xff\xd8\xff",),
    "image/gif":  (b"GIF87a", b"GIF89a"),
}
TAILLE_MAX_IMAGE = 5 * 1024 * 1024   # 5 Mo — message clair si dépassée


def formats_image_acceptes() -> dict:
    """Descriptif des formats image acceptés, DÉRIVÉ de TYPES_IMAGE_ACCEPTES et
    TAILLE_MAX_IMAGE, pour l'interface (issue #192).

    Source unique de vérité : ce helper évite de dupliquer en dur la liste des
    formats dans le gabarit et le JavaScript. index() le passe au template, qui
    l'utilise pour l'attribut `accept`, le texte « Formats acceptés : … » et la
    variable JS `window.MIMES_IMAGE_ACCEPTES` (garde-fou client). Un futur ajout
    de format dans TYPES_IMAGE_ACCEPTES se répercute donc automatiquement partout.

    Retourne :
      - mimes         : liste des types MIME acceptés (ex. ['image/png', …])
      - accept        : valeur prête pour l'attribut HTML accept (mimes joints)
      - texte         : libellés lisibles joints (ex. 'PNG, JPEG, GIF')
      - taille_max_mo : limite de taille en Mo (int)
    """
    mimes = list(TYPES_IMAGE_ACCEPTES.keys())
    # Libellé lisible dérivé du sous-type MIME : image/png → PNG, image/jpeg →
    # JPEG, image/gif → GIF.
    libelles = [m.split("/", 1)[1].upper() for m in mimes]
    return {
        "mimes":         mimes,
        "accept":        ",".join(mimes),
        "texte":         ", ".join(libelles),
        "taille_max_mo": TAILLE_MAX_IMAGE // (1024 * 1024),
    }


# ─── Construction du body et des labels ───────────────────────────────────────

# Lecture d'un champ d'en-tête « | LABELS | a,b,c | » dans le corps collé (issue
# #161). Miroir Python de lireChampEntete (static/js/app.js) : mot-clé insensible
# à la casse, ancré en début de ligne, la valeur étant la cellule entre le 2e et
# le 3e « | ». On garde la MÊME logique que le parsing d'en-tête côté formulaire
# pour éviter toute divergence de regex.
LABELS_ENTETE_RE = re.compile(r"^\s*\|\s*LABELS\s*\|([^|]*)\|", re.IGNORECASE | re.MULTILINE)

# Numéro extrait de l'URL retournée par `gh issue create`
# (https://github.com/<owner>/<repo>/issues/<numero>) — partagé avec
# scripts/watcher_issues_inbox.py (issue #624 : ajout immédiat d'une issue
# for-windows fraîchement créée à la liste surveillée par
# app.notifications_poller).
NUMERO_ISSUE_URL_RE = re.compile(r"/issues/(\d+)\s*$")


def numero_depuis_url(url: str) -> int | None:
    """Numéro d'issue extrait de l'URL de `gh issue create`/`gh issue view`,
    ou None si le format est inattendu (défensif — ne doit jamais lever)."""
    m = NUMERO_ISSUE_URL_RE.search((url or "").strip())
    return int(m.group(1)) if m else None


def _parser_labels_entete(corps: str) -> list:
    """Labels supplémentaires lus dans le champ d'en-tête optionnel
    « | LABELS | for-windows,urgent | » du corps collé (issue #161).

    Retourne la liste des labels non vides, chacun débarrassé de ses espaces
    superflus (trim) ; liste vide si le champ est absent. Validation minimale :
    les entrées vides ou uniquement espaces sont ignorées silencieusement et on
    ne vérifie PAS que le label existe sur le dépôt — gh issue create échoue de
    lui-même avec un message clair si le label n'existe pas, et on laisse cette
    erreur remonter normalement."""
    m = LABELS_ENTETE_RE.search(corps or "")
    if not m:
        return []
    return [lab.strip() for lab in m.group(1).split(",") if lab.strip()]


# Table de correspondance MODE (issue #326) : {valeur du radio formulaire →
# (libellé français écrit dans le champ d'en-tête | MODE | …, label GitHub
# posé — None si aucun)}. Le mode n'est plus un booléen en dur (autrefois
# `"ÉCRITURE" if mode == "ecriture" else "lecture seule"` + `if mode ==
# "ecriture": labels.append("mode_write")`) : construire_body et
# construire_labels lisent tous deux cette table, si bien qu'un futur 4e mode
# ne demande qu'une ligne ici.
#
# lecture_active (label mode_scratch, issue #327) : écriture confinée à
# /tmp/bridge_scratch_<projet>/ côté watcher (jamais dans le projet), utile
# aux linters/outils exigeant un vrai fichier de config sur disque. Voir
# watcher.py::_deduire_mode / MODE_LECTURE_ACTIVE pour l'implémentation
# complète (garde-fous niveau 1 prompt + niveau 2 empreinte REP_TRAVAIL).
MODES = {
    "lecture":        ("lecture", None),
    "lecture_active": ("lecture active", "mode_scratch"),
    "ecriture":       ("écriture", "mode_write"),
}


def formater_entete(mode, priorite, timeout, projet, *,
                     source="CC", dest="CCL", retour="CC",
                     modele=None, complexite=None, repo_cible=None,
                     domaines=None) -> str:
    """Construit le tableau markdown "## En-tête" commun aux issues Bridge_Agent.

    Factorisation (diagnostic #579 §3.2, issue #601) du tableau auparavant
    construit à la main dans app/issues.py, app/projet_ccw.py et
    scripts/watcher_issues_inbox.py, avec des divergences entre les trois
    (TIMEOUT/PRIORITE en dur à certains endroits, COMPLEXITE hors tableau).
    Format INCHANGÉ par rapport à l'existant : NE PAS modifier sans vérifier
    en parallèle watcher.py (parsing des champs, extraire_complexite).

    `timeout` est le nombre de secondes SANS le suffixe "s" (ajouté ici).
    `modele`, `complexite`, `repo_cible` et `domaines` sont optionnels :
    absents par défaut, chacun n'ajoute sa ligne que s'il est fourni
    (COMPLEXITE sur une ligne séparée, hors tableau principal, comme dans
    app/projet_ccw.py).
    `repo_cible` (issue #829, étend #125/#567) : chemin absolu réservé aux
    projets à PERIMETRE_DYNAMIQUE=true, relu ensuite par
    watcher.extraire_repo_cible(). `domaines` (issue #892) : noms de domaine
    séparés par des virgules, relus ensuite par watcher.domaines_demandes() —
    PAS de champ dédié dans le formulaire web (comme LABELS, il n'a de sens
    que tapé en texte libre dans le corps par Claude Chat ; ce paramètre ne
    sert qu'au chemin fichier déposé/RELANCE, scripts/watcher_issues_inbox.py,
    pour réinsérer la ligne extraite plutôt que de la perdre). Sans eux, la
    sortie de cette fonction reste identique à l'existante pour tout
    appelant qui ne les fournit pas."""
    lignes = [
        "## En-tête\n",
        "| Champ    | Valeur |",
        "|----------|--------|",
        f"| SOURCE   | {source} |",
        f"| DEST     | {dest} |",
        f"| RETOUR   | {retour} |",
        f"| MODE     | {mode} |",
        f"| PRIORITE | {priorite} |",
        f"| TIMEOUT  | {timeout}s |",
        f"| PROJET   | {projet} |",
    ]
    if modele:
        lignes.append(f"| MODELE   | {modele} |")
    if repo_cible:
        lignes.append(f"| REPO_CIBLE | {repo_cible} |")
    if domaines:
        lignes.append(f"| DOMAINES | {domaines} |")
    if complexite:
        lignes.append("")
        lignes.append(f"| COMPLEXITE | {complexite} |")
    return "\n".join(lignes)


def construire_body(data: dict) -> str:
    """Construit le body markdown depuis les champs du formulaire : tableau
    d'en-tête + corps rédigé par Claude Chat.

    Note (issue #211) : les consignes à trois couches (globales / type / projet)
    ne sont PLUS injectées dans le corps de l'issue ici. Elles le sont désormais
    dans le PROMPT donné à CCL par watcher.py::_consignes_injectees (au moment du
    traitement), sur le modèle de FICHIER_CONTEXTE/CONTEXTE.md — couverture
    universelle quel que soit le chemin de création de l'issue (formulaire web,
    `gh issue create` d'un chef, création manuelle GitHub). Source unique de
    vérité côté watcher, plus de double injection. Voir §12.1 du DOC."""
    mode, _         = MODES.get(data.get("mode"), MODES["lecture"])
    priorite        = data.get("priorite", "normale")
    timeout         = data.get("timeout", "300")
    modele_ponctuel = data.get("modele_ponctuel", "").strip()
    corps           = data.get("corps", "").strip()
    nom_projet      = data.get("projet", "").strip()
    # REPO_CIBLE (issue #829) : chemin absolu saisi dans le champ web « Dépôt
    # cible », visible seulement pour un projet à PERIMETRE_DYNAMIQUE=true
    # (voir envoyer() pour la validation, appliquée AVANT cet appel).
    repo_cible      = (data.get("repo_cible") or "").strip()
    # COMPLEXITE (issue #848) : sélecteur du formulaire web (quatre valeurs
    # exactes, watcher.NIVEAUX_COMPLEXITE) — une valeur hors de cette liste
    # (champ absent, ancien template sans ce champ) est omise comme
    # modele_ponctuel/repo_cible plutôt que d'écrire une ligne invalide.
    complexite      = (data.get("complexite") or "").strip().lower()

    entete = formater_entete(mode, priorite, timeout, nom_projet,
                              modele=modele_ponctuel or None,
                              complexite=complexite if complexite in NIVEAUX_COMPLEXITE else None,
                              repo_cible=repo_cible or None)
    # Ordre final : en-tête → corps. Les consignes ne sont plus empilées ici
    # (déplacées dans le prompt CCL, issue #211). Corps vide omis pour ne pas
    # laisser de ligne blanche superflue.
    parties = [p for p in (entete, corps) if p]
    return "\n\n".join(parties)


def construire_labels(data: dict) -> str:
    """Construit la liste de labels depuis les champs du formulaire."""
    # Labels supplémentaires du champ d'en-tête optionnel « | LABELS | … | »
    # (issue #161), lus d'abord car leur contenu conditionne la pose de
    # for-linux (voir ci-dessous).
    extras = _parser_labels_entete(data.get("corps", ""))
    labels = ["bridge"]
    # Exclusivité for-linux / for-windows (issue #164) : dans l'usage courant une
    # tâche cible CCL OU CCW, rarement les deux. On ne pose donc le label par
    # défaut for-linux QUE si l'en-tête LABELS ne demande pas for-windows —
    # sinon l'issue serait vue à la fois par le watcher CCL et par CCW. Les
    # autres labels standards (mode_write, notifs) restent posés normalement.
    if "for-windows" not in extras:
        labels.append("for-linux")
    _, label_mode = MODES.get(data.get("mode"), MODES["lecture"])
    if label_mode:
        labels.append(label_mode)
    notifs = data.get("notifs", [])
    if isinstance(notifs, str):
        notifs = [notifs]
    labels.extend(notifs)
    # Les labels de l'en-tête s'AJOUTENT aux labels standards (bridge, for-linux,
    # mode_write, notifs) — on n'en remplace aucun (hormis l'exclusion de
    # for-linux ci-dessus). Dédoublonnage léger pour ne pas répéter un label déjà
    # posé si Alain le liste aussi dans LABELS.
    for extra in extras:
        if extra not in labels:
            labels.append(extra)
    # Label « sans-complexite » (issue #844, étendu #848) : même règle que
    # côté fichier déposé (scripts/watcher_issues_inbox.py::construire_labels)
    # — posé sauf si le sélecteur de complexité du formulaire web (issue #848)
    # porte une des quatre valeurs reconnues OU si le corps rédigé porte déjà
    # sa propre ligne COMPLEXITE reconnue (corps collé directement, avant
    # l'ajout du sélecteur) — détecté par watcher.complexite_reconnue (même
    # reconnaissance EXACTE que la calibration TIMEOUT). Purement informatif,
    # ne bloque jamais la création.
    complexite = (data.get("complexite") or "").strip().lower()
    complexite_ok = complexite in NIVEAUX_COMPLEXITE or complexite_reconnue(data.get("corps", ""))
    if not complexite_ok and LABEL_SANS_COMPLEXITE not in labels:
        labels.append(LABEL_SANS_COMPLEXITE)
    return ",".join(labels)


# Message d'erreur exact de gh quand un label demandé n'existe pas sur le dépôt
# cible (vérifié par test direct, issue #648) : `gh issue create --label a,b`
# échoue de façon ATOMIQUE — aucune issue n'est créée — dès que le PREMIER
# label absent est rencontré, et ne rapporte jamais qu'un seul nom manquant à
# la fois même si plusieurs labels sont absents.
_LABEL_INTROUVABLE_RE = re.compile(r"could not add label: '([^']+)' not found")

# Labels CRITIQUES (issue #786) : labels qui PILOTENT un comportement réel de
# l'issue — par opposition aux labels de confort (notification, traçabilité,
# statut posé plus tard par le watcher), dont l'absence ne change rien au
# traitement. Liste établie à partir de ce que chaque label pilote
# RÉELLEMENT dans le code (pas d'après son nom) :
# - for-linux / for-windows : décident QUEL watcher voit l'issue (CFG.label de
#   watcher.Config, comparé aux labels de l'issue à chaque cycle) — absent, la
#   tâche n'est traitée par AUCUN agent, silencieusement.
# - mode_write / mode_scratch (LABEL_ECRITURE / LABEL_SCRATCH) : ARMENT le mode
#   d'exécution (watcher._deduire_mode) — absent, l'issue s'exécute en lecture
#   seule au lieu du mode demandé. C'est exactement la cause du dernier
#   incident (#785/#786) : `mode_scratch` manquait du dépôt, silencieusement
#   omis par cette fonction, et l'agent a travaillé une heure en lecture seule
#   sur une tâche qui exigeait d'écrire.
# Tous les autres labels posés à la création (bridge, notif_pc,
# sans-redacteur) ne pilotent qu'un affichage ou une notification — jamais
# le traitement — et restent omis en best-effort comme avant (#648).
# needs-human/done/agent-claude/agent-vibe ne sont eux jamais demandés À LA
# CRÉATION (posés plus tard par watcher.fermer_issue()) : absents de cette
# liste faute d'y transiter jamais par ce chemin.
LABELS_CRITIQUES = {"for-linux", "for-windows", LABEL_ECRITURE, LABEL_SCRATCH}


def _message_label_critique_absent(label: str, depot: str) -> str:
    """Message de refus (issue #786, points 1 et 3) : nomme la cause et la
    commande exacte pour la corriger. Un dépôt créé avant l'ajout de ce label
    à `nouveau_projet.LABELS` ne le reçoit jamais rétroactivement — situation
    normale (déjà vue pour sans-redacteur #648, agent-claude/agent-vibe #768,
    mode_scratch #785), qui se règle en une seule commande `gh label
    create`."""
    return (
        f"Label « {label} » absent du dépôt {depot} : ce label pilote le mode "
        f"ou la destination de l'issue (voir app.issues.LABELS_CRITIQUES) — "
        f"création refusée plutôt que d'exécuter l'issue avec un comportement "
        f"différent de celui demandé. Pour corriger : "
        f"gh label create \"{label}\" --repo {depot}"
    )


def creer_issue_gh(depot: str, titre: str, labels: str, chemin_body: str, *,
                    env: dict | None = None, timeout: int = 30):
    """Appelle `gh issue create`.

    Deux comportements selon la NATURE du label manquant (issue #786) :
    - label de CONFORT (notification, traçabilité…) : retiré automatiquement
      de la liste plutôt que de faire échouer toute la création (issue #648 —
      régression #647 : `sans-redacteur` n'avait été ajouté à aucun dépôt
      existant, si bien qu'une simple issue sans REDACTEUR échouait
      entièrement avec « could not add label: 'sans-redacteur' not found »).
      Toujours journalisé (log.warning), succès comme échec final.
    - label CRITIQUE (`LABELS_CRITIQUES` — pilote le mode ou la destination
      de l'issue) : la création est refusée IMMÉDIATEMENT, avec la cause et la
      commande de correction (`_message_label_critique_absent`) — mieux vaut
      refuser de créer l'issue que la créer avec un comportement différent de
      celui demandé (cause du dernier incident #785/#786 : `mode_scratch`
      manquant → issue exécutée en lecture seule une heure durant, sans
      aucune trace).

    L'échec de gh étant atomique (constaté ci-dessus), réessayer sans un label
    de confort fautif ne risque jamais de créer un doublon. gh ne signalant
    qu'un label manquant à la fois, la boucle retire les labels de confort un
    par un — plafonnée au nombre de labels de départ pour ne jamais tourner
    indéfiniment si l'échec provient d'autre chose (dépôt inconnu, réseau,
    etc.).

    Retourne (succes, resultat, labels_effectifs, labels_omis) :
    - `resultat` : URL de l'issue créée si succès, message d'erreur sinon
      (cause + correctif si le refus vient d'un label critique absent) ;
    - `labels_effectifs` : liste des labels réellement transmis à gh (donc
      réellement posés en cas de succès) ;
    - `labels_omis` : labels de CONFORT retirés faute d'exister sur le dépôt —
      à journaliser par l'appelant comme anomalie (`gh label create` manquant
      sur ce dépôt) ; toujours vide en cas de succès du premier essai ou de
      refus sur label critique."""
    labels_courants = [lab for lab in labels.split(",") if lab]
    labels_omis = []
    for _ in range(len(labels_courants) + 1):
        commande = ["gh", "issue", "create", "--repo", depot, "--title", titre]
        if labels_courants:
            commande += ["--label", ",".join(labels_courants)]
        commande += ["--body-file", chemin_body]
        try:
            res = subprocess.run(commande, capture_output=True, text=True, encoding="utf-8", errors="replace",
                                  timeout=timeout, env=env)
        except subprocess.TimeoutExpired:
            github_status.signaler_resultat_gh(False, panne_probable=True, origine="creer_issue_gh")
            return False, "Timeout (gh n'a pas répondu en 30s).", labels_courants, labels_omis
        except FileNotFoundError:
            github_status.signaler_resultat_gh(False, panne_probable=False, origine="creer_issue_gh")
            return False, "gh introuvable dans le PATH.", labels_courants, labels_omis
        except Exception as e:
            return False, str(e), labels_courants, labels_omis
        if res.returncode == 0:
            github_status.signaler_resultat_gh(True, origine="creer_issue_gh")
            return True, res.stdout.strip(), labels_courants, labels_omis
        m = _LABEL_INTROUVABLE_RE.search(res.stderr or "")
        if not m or m.group(1) not in labels_courants:
            msg = res.stderr.strip() or "Erreur inconnue de gh."
            github_status.signaler_resultat_gh(
                False, panne_probable=github_status.classer_echec_gh(msg), origine="creer_issue_gh")
            return (False, msg, labels_courants, labels_omis)
        label_absent = m.group(1)
        if label_absent in LABELS_CRITIQUES:
            msg = _message_label_critique_absent(label_absent, depot)
            log.error(msg)
            github_status.signaler_resultat_gh(False, panne_probable=False, origine="creer_issue_gh")
            return False, msg, labels_courants, labels_omis
        log.warning(f"Label « {label_absent} » absent du dépôt {depot} — omis de "
                    "cette création plutôt que de la faire échouer (gh label "
                    "create manquant sur ce dépôt, cf. issue #648).")
        labels_courants.remove(label_absent)
        labels_omis.append(label_absent)
    github_status.signaler_resultat_gh(False, panne_probable=False, origine="creer_issue_gh")
    return (False, "Trop de labels manquants successifs sur ce dépôt.",
             labels_courants, labels_omis)


# ─── Routes Flask ──────────────────────────────────────────────────────────────

def apercu():
    data   = request.json or {}
    cfg    = projet_par_nom(data.get("projet", ""))
    if not cfg:
        return jsonify(commande="Projet introuvable.")
    labels = construire_labels(data)
    titre  = data.get("titre", "")
    body   = construire_body(data)
    commande = (
        f"gh issue create \\\n"
        f"  --repo {cfg.depot} \\\n"
        f"  --title \"{titre}\" \\\n"
        f"  --label \"{labels}\" \\\n"
        f"  --body-file /tmp/issue-body.md\n"
        f"\n# ─── Body qui sera envoyé ───────────────────────────────────\n\n"
        f"{body}"
    )
    return jsonify(commande=commande)


def _issue_ouverte_meme_titre(cfg, titre: str):
    """Numéro d'une issue OUVERTE du dépôt au titre strictement identique à
    `titre` (comparaison après strip des deux côtés), ou None si aucune.

    Anti-doublon (issue #189) : un double-clic sur « Envoyer » (ou une création
    manuelle) avait produit deux issues jumelles, traitées en parallèle par deux
    claude sur le même dossier. On refuse donc de recréer une issue dont le titre
    existe DÉJÀ sur une issue ouverte du même dépôt. On ne bloque que sur les
    issues OUVERTES : un titre réutilisé plus tard, après fermeture, reste permis.

    On liste les issues ouvertes et on filtre côté Python plutôt que via l'API
    Search de gh (rate-limitée, cf. issue #188). Best-effort : si gh échoue
    (réseau, timeout…), on retourne None et on laisse la création se poursuivre —
    la garde ne doit jamais transformer une panne de vérification en blocage."""
    try:
        res = subprocess.run(
            ["gh", "issue", "list",
             "--repo",  cfg.depot,
             "--state", "open",
             "--limit", "200",
             "--json",  "number,title"],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30
        )
        if res.returncode != 0:
            return None
        for issue in json.loads(res.stdout or "[]"):
            if (issue.get("title") or "").strip() == titre.strip():
                return issue.get("number")
    except Exception:
        return None
    return None


def envoyer():
    data = request.json or {}
    cfg  = projet_par_nom(data.get("projet", ""))
    if not cfg:
        return jsonify(succes=False, erreur="Projet introuvable.")
    titre  = data.get("titre", "").strip()
    if not titre:
        return jsonify(succes=False, erreur="Le titre est obligatoire.")

    # REPO_CIBLE (issue #829, étend #125/#567) : même validation que le fichier
    # déposé dans issues_inbox/ (scripts/watcher_issues_inbox.py::valider) et
    # que le chemin RELANCE (valider_relance) — un projet à
    # PERIMETRE_DYNAMIQUE=true SANS ce champ échouerait de toute façon à
    # l'exécution (watcher.py), on refuse donc la création plutôt que de
    # produire une issue inexécutable ; à l'inverse, le champ fourni pour un
    # projet qui n'est PAS à périmètre dynamique est refusé plutôt qu'ignoré
    # en silence.
    repo_cible = (data.get("repo_cible") or "").strip()
    # getattr avec défaut (comme scripts/watcher_issues_inbox.py::valider) :
    # watcher.Config porte TOUJOURS ce champ (dataclass, défaut False), mais
    # un faux projet de test (SimpleNamespace, cf. tests/*) peut ne pas
    # l'avoir — ne doit jamais faire planter la création pour autant.
    if getattr(cfg, "perimetre_dynamique", False):
        if not repo_cible:
            return jsonify(succes=False, erreur=(
                f"Projet « {cfg.nom} » en périmètre dynamique (PERIMETRE_DYNAMIQUE=true) : "
                f"le champ « Dépôt cible » est obligatoire."))
        ok_rc, raison_rc = valider_repo_cible(repo_cible)
        if not ok_rc:
            return jsonify(succes=False, erreur=f"Dépôt cible invalide : « {repo_cible} » ({raison_rc}).")
    elif repo_cible:
        return jsonify(succes=False, erreur=(
            f"Dépôt cible fourni mais le projet « {cfg.nom} » n'a pas PERIMETRE_DYNAMIQUE=true "
            f"— ce champ n'a d'effet que pour un projet à périmètre dynamique (issue #125)."))

    # Anti-doublon (issue #189) : refuser la création si une issue OUVERTE du même
    # dépôt porte déjà exactement ce titre, plutôt que d'empiler un doublon
    # silencieux (les deux finiraient traités en parallèle sur le même dossier).
    doublon = _issue_ouverte_meme_titre(cfg, titre)
    if doublon is not None:
        return jsonify(
            succes=False,
            erreur=f"Une issue portant ce titre est déjà ouverte : #{doublon}"
        )

    labels = construire_labels(data)
    body   = construire_body(data)

    # Fichier temporaire pour le body (évite tout enfer d'échappement shell).
    with tempfile.NamedTemporaryFile(
        mode="w", suffix=".md", delete=False, encoding="utf-8"
    ) as f:
        f.write(body)
        chemin_body = f.name

    try:
        # gh issue create robuste à un label manquant sur le dépôt (issue #648) :
        # un label secondaire absent (oubli de provisionnement sur ce dépôt) est
        # omis avec une trace (log.warning) plutôt que de faire échouer toute la
        # création — voir creer_issue_gh() ci-dessus pour le détail du mécanisme.
        succes, resultat, labels_liste, labels_omis = creer_issue_gh(
            cfg.depot, titre, labels, chemin_body
        )
        if succes:
            # Démarrage automatique du watcher (issue #202). Avec l'auto-extinction
            # après inactivité (#200/#201), le watcher du projet peut être éteint au
            # moment où l'on crée une issue : on le rallume ici pour que la tâche
            # soit prise en charge sans étape manuelle. redemarrer_si_eteint()
            # (issue #600) est idempotente (no-op si le watcher tourne déjà). Import
            # différé pour éviter tout cycle d'import entre app.issues et app.watchers.
            #
            # Garde sur les labels : on ne démarre QUE pour les issues for-linux —
            # une issue for-windows est traitée par CCW, rien à lancer côté Linux.
            # watcher_demarre : True = watcher effectivement (re)démarré (il était
            # éteint), False = tournait déjà ou démarrage échoué (jamais silencieux :
            # tracé par redemarrer_si_eteint via log.warning, issue #600), None = non
            # applicable (for-windows).
            watcher_demarre = None
            if "for-linux" in labels_liste:
                from app.watchers import redemarrer_si_eteint
                watcher_demarre, _pid, _trace = redemarrer_si_eteint(cfg)

            # Pendant for-windows (issue #709, étape C du retrofit CCW) :
            # symétrique de redemarrer_si_eteint ci-dessus, mais pour le
            # service CCW délégué (PC fixe, SSH) plutôt que le watcher local.
            # AppExit 42 Exit (étape A) fait qu'un watcher CCW éteint par
            # auto-extinction n'est plus relancé par NSSM — sans ce
            # démarrage, l'issue resterait en attente jusqu'à un rallumage
            # manuel (onglet CCW). demarrer_service_ccw_arriere_plan() ne
            # bloque JAMAIS cette réponse (SSH en thread démon, borné par les
            # timeouts déjà en place) et n'échoue jamais : hôte SSH non
            # configuré (new_issue.py natif Windows) ou projet sans service
            # CCW sont ignorés silencieusement (journal seulement). Son
            # résultat réel (démarré / déjà en marche / échec) n'est donc pas
            # connu à cet instant — ccw_demarre reste à None, comme
            # watcher_demarre l'est pour for-linux ci-dessus en cas
            # d'inapplicabilité ; seul le journal serveur (app.ccw) en garde
            # trace.
            ccw_demarre = None
            if "for-windows" in labels_liste:
                from app.ccw import demarrer_service_ccw_arriere_plan
                demarrer_service_ccw_arriere_plan(cfg.nom)
            # Ajout immédiat à la liste surveillée par le poller de
            # notifications (issue #624) : sans ça, une issue for-windows
            # créée depuis le formulaire web n'aurait été détectée qu'au
            # prochain démarrage de new_issue.py (_balayage_initial). Même
            # process → appel direct, pas de HTTP (à la différence de
            # scripts/watcher_issues_inbox.py, qui tourne à part).
            numero = numero_depuis_url(resultat)
            if numero is not None:
                from app.notifications_poller import ajouter_issue_surveillee
                ajouter_issue_surveillee(cfg.depot, numero, labels_liste)
                # SSE creation_issue (issue #631, backend seul) : même process
                # que new_issue.py → appel direct, pas de HTTP (à la
                # différence de scripts/watcher_issues_inbox.py, process
                # séparé qui POSTe sur /notifier-creation-issue). Enrichi
                # (issue #634) avec les labels réels et les données de temps
                # (donnees_temps_creation, source unique partagée avec
                # /issues-en-attente) — le navigateur affiche ainsi la ligne
                # avec ses vrais labels/estimation/« en file » dès l'événement,
                # sans fetch réseau supplémentaire. Enrichi aussi (issue #640)
                # du modèle effectif/défaut — mêmes primitives que
                # issues_en_attente() (extraire_modele_entete/
                # modele_defaut_projet, issue #638) — sans quoi le badge
                # « modèle forcé » restait absent jusqu'au prochain
                # rechargement complet pour une issue créée via ce chemin.
                from app.fin_issue import emettre_creation_issue
                donnees_temps = donnees_temps_creation(cfg, titre, body, labels_liste)
                donnees_temps["modele"] = extraire_modele_entete(body)
                donnees_temps["modele_defaut"] = modele_defaut_projet(cfg)
                emettre_creation_issue(cfg.nom, numero, titre,
                                        labels=labels_liste, timing=donnees_temps)
            maj_rate_limit("app.issues.envoyer")
            return jsonify(succes=True, url=resultat, watcher_demarre=watcher_demarre,
                           ccw_demarre=ccw_demarre, labels_omis=labels_omis)
        else:
            return jsonify(succes=False, erreur=resultat,
                           panne_probable=github_status.classer_echec_gh(resultat))
    except Exception as e:
        return jsonify(succes=False, erreur=str(e))
    finally:
        os.unlink(chemin_body)


def joindre_image():
    """Reçoit une image (PNG/JPEG/GIF) et la publie sur la branche ORPHELINE
    dédiée `NOM_BRANCHE_PIECES_JOINTES` (« pieces-jointes »), sans aucun lien
    d'ancêtre avec master/main et sans jamais toucher à l'arbre de travail ni à
    HEAD du dépôt du projet cible. Retourne l'URL raw.githubusercontent.com
    correspondante à insérer dans le corps de l'issue (issues #191, #248).

    Isolation du push (issue #248) : la version initiale (#191) poussait sur
    `HEAD:<branche_courante>` — or git ne peut pas publier un commit sans ses
    ancêtres, ce qui emportait TOUS les commits locaux non encore relus par
    Alain sur la branche de travail (brèche dans « CCL ne pousse jamais »).
    Le commit est désormais construit par PLOMBERIE git (hash-object, puis
    read-tree/update-index/write-tree sur un index temporaire isolé via
    GIT_INDEX_FILE, puis commit-tree) sur une branche qui ne contient QUE
    `issue-attachments/` : aucun commit de code ne peut être emporté, par
    construction. Le fichier n'est jamais écrit dans rep_travail (le blob est
    créé directement en base git depuis un fichier temporaire hors dépôt) : un
    watcher peut être en train d'exécuter une tâche mode_write dans ce même
    clone au moment de l'upload.

    Exception « push » assumée et documentée (§18.2 de BRIDGE_AGENT_DOC.md) :
    c'est ALAIN qui agit via l'interface (upload manuel de sa part), et ce push
    ne publie plus jamais de code — seulement des images sur une branche sans
    aucun rapport avec le travail de l'agent.

    Reçue en multipart/form-data : champ fichier `image` + champ `projet`.
    En cas d'échec (type invalide, taille dépassée, pas un dépôt git, push
    refusé…) : message clair et AUCUNE URL retournée, pour ne jamais insérer une
    URL cassée dans le corps de l'issue."""
    nom_projet = (request.form.get("projet") or "").strip()
    cfg = projet_par_nom(nom_projet)
    if not cfg:
        return jsonify(succes=False, erreur="Projet introuvable."), 404

    fichier = request.files.get("image")
    if fichier is None or not fichier.filename:
        return jsonify(succes=False, erreur="Aucun fichier reçu."), 400

    # Validation du type : Content-Type déclaré ET magic bytes (on ne se fie pas
    # au seul en-tête du navigateur, trivial à falsifier).
    mimetype = (fichier.mimetype or "").lower()
    if mimetype not in TYPES_IMAGE_ACCEPTES:
        return jsonify(succes=False,
                       erreur=f"Type non supporté : seuls {formats_image_acceptes()['texte']} "
                              "sont acceptés."), 400

    # Lecture complète en mémoire pour vérifier taille et signature avant écriture
    # (les images d'interface restent petites : limite 5 Mo).
    donnees = fichier.read()
    if not donnees:
        return jsonify(succes=False, erreur="Fichier vide."), 400
    if len(donnees) > TAILLE_MAX_IMAGE:
        mo = len(donnees) / (1024 * 1024)
        return jsonify(succes=False,
                       erreur=f"Image trop lourde ({mo:.1f} Mo) — limite : 5 Mo."), 400
    if not any(donnees.startswith(sig) for sig in SIGNATURES_IMAGE[mimetype]):
        return jsonify(succes=False,
                       erreur="Le contenu du fichier ne correspond pas à une image "
                              f"{formats_image_acceptes()['texte']}."), 400

    # Le dépôt doit exister localement ET être un dépôt git (sinon commit/push
    # impossibles : message clair plutôt qu'un échec silencieux).
    rep = cfg.rep_travail
    if not rep.is_dir():
        return jsonify(succes=False,
                       erreur=f"Répertoire de travail introuvable pour « {cfg.nom} »."), 400
    if not _est_depot_git(rep):
        return jsonify(succes=False,
                       erreur=f"Le répertoire de « {cfg.nom} » n'est pas un dépôt git "
                              "(commit/push impossibles)."), 400

    # Nom de fichier horodaté (anti-collision) : 20260720-153045-<nom_original>.ext.
    # secure_filename neutralise chemins et caractères douteux ; on force
    # l'extension canonique du type MIME validé pour cohérence.
    ext = TYPES_IMAGE_ACCEPTES[mimetype]
    base = secure_filename(fichier.filename) or "image"
    base = os.path.splitext(base)[0] or "image"
    horodatage = datetime.now().strftime("%Y%m%d-%H%M%S")
    nom_fichier = f"{horodatage}-{base}{ext}"
    chemin_relatif = f"{DOSSIER_PIECES_JOINTES}/{nom_fichier}"

    # Fichier TEMPORAIRE hors du dépôt (jamais écrit dans rep_travail) : sert
    # uniquement de source à `git hash-object`, qui écrit le blob directement
    # dans la base git sans passer par l'arbre de travail.
    try:
        tmp_fd, tmp_chemin = tempfile.mkstemp(prefix="piece-jointe-", suffix=ext)
        with os.fdopen(tmp_fd, "wb") as f:
            f.write(donnees)
    except OSError as e:
        return jsonify(succes=False, erreur=f"Écriture du fichier temporaire impossible : {e}"), 500

    try:
        return _publier_piece_jointe(rep, cfg, tmp_chemin, chemin_relatif, nom_fichier)
    finally:
        _nettoyer_fichier(Path(tmp_chemin))


def _publier_piece_jointe(rep: Path, cfg, tmp_chemin: str, chemin_relatif: str,
                          nom_fichier: str):
    """Construit par plomberie git un commit contenant uniquement
    `chemin_relatif` (blob lu depuis `tmp_chemin`) sur la branche orpheline
    NOM_BRANCHE_PIECES_JOINTES, le pousse, et retourne la réponse Flask
    (URL raw si succès, erreur explicite sinon). N'écrit jamais dans l'arbre de
    travail de `rep` ni ne change HEAD (issue #248) : seuls `.git/objects` (via
    hash-object/write-tree/commit-tree) et un fichier d'index TEMPORAIRE
    (GIT_INDEX_FILE, jamais l'index réel du dépôt) sont utilisés."""
    # 1. Tip actuel de la branche pieces-jointes sur origin, si elle existe déjà
    # (fetch d'une seule réf nommée : ne touche à aucune référence locale, à
    # l'inverse d'un `git pull`). Si la branche n'existe pas encore côté
    # origin, le fetch échoue et on part d'un commit RACINE (sans parent) —
    # c'est la création de la branche à la première pièce jointe publiée.
    try:
        res_fetch = subprocess.run(
            ["git", "-C", str(rep), "fetch", "origin", NOM_BRANCHE_PIECES_JOINTES],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60
        )
    except subprocess.TimeoutExpired:
        return jsonify(succes=False, erreur="Timeout du fetch git (branche "
                       f"{NOM_BRANCHE_PIECES_JOINTES})."), 504
    except FileNotFoundError:
        return jsonify(succes=False, erreur="git introuvable dans le PATH."), 500

    parent_sha = None
    if res_fetch.returncode == 0:
        res_rev = subprocess.run(
            ["git", "-C", str(rep), "rev-parse", "FETCH_HEAD"],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=10
        )
        if res_rev.returncode == 0 and res_rev.stdout.strip():
            parent_sha = res_rev.stdout.strip()

    # 2. Blob écrit directement dans .git/objects, PAS dans l'arbre de travail.
    try:
        res_hash = subprocess.run(
            ["git", "-C", str(rep), "hash-object", "-w", "--", tmp_chemin],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30
        )
        if res_hash.returncode != 0:
            return jsonify(succes=False,
                           erreur=f"git hash-object a échoué : {res_hash.stderr.strip()}"), 500
        blob_sha = res_hash.stdout.strip()
    except subprocess.TimeoutExpired:
        return jsonify(succes=False, erreur="Timeout git (hash-object)."), 504

    # 3. Arbre construit sur un index TEMPORAIRE (GIT_INDEX_FILE) — on part du
    # tree du commit parent (read-tree) pour conserver les pièces jointes déjà
    # publiées, puis on ajoute la nouvelle sans jamais toucher à l'index réel
    # du dépôt (donc sans conflit avec un watcher qui y travaillerait).
    tmp_index_fd, tmp_index_chemin = tempfile.mkstemp(prefix="index-pieces-jointes-")
    os.close(tmp_index_fd)
    os.unlink(tmp_index_chemin)  # l'index doit être ABSENT : git le (re)crée au premier accès
    env_index = dict(os.environ, GIT_INDEX_FILE=tmp_index_chemin)
    try:
        if parent_sha:
            res_read = subprocess.run(
                ["git", "-C", str(rep), "read-tree", parent_sha],
                capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30, env=env_index
            )
            if res_read.returncode != 0:
                return jsonify(succes=False,
                               erreur=f"git read-tree a échoué : {res_read.stderr.strip()}"), 500
        res_upd = subprocess.run(
            ["git", "-C", str(rep), "update-index", "--add", "--cacheinfo",
             f"100644,{blob_sha},{chemin_relatif}"],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30, env=env_index
        )
        if res_upd.returncode != 0:
            return jsonify(succes=False,
                           erreur=f"git update-index a échoué : {res_upd.stderr.strip()}"), 500
        res_tree = subprocess.run(
            ["git", "-C", str(rep), "write-tree"],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30, env=env_index
        )
        if res_tree.returncode != 0:
            return jsonify(succes=False,
                           erreur=f"git write-tree a échoué : {res_tree.stderr.strip()}"), 500
        tree_sha = res_tree.stdout.strip()
    except subprocess.TimeoutExpired:
        return jsonify(succes=False, erreur="Timeout git (read-tree/update-index/write-tree)."), 504
    finally:
        _nettoyer_fichier(Path(tmp_index_chemin))

    # 4. Commit-tree : commit racine si première publication, sinon enfant du
    # tip actuel de la branche (parent_sha) — jamais de lien avec master/main.
    args_commit = ["git", "-C", str(rep), "commit-tree", tree_sha]
    if parent_sha:
        args_commit += ["-p", parent_sha]
    args_commit += ["-m", f"Pièce jointe issue : {nom_fichier}"]
    try:
        res_commit = subprocess.run(args_commit, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30)
        if res_commit.returncode != 0:
            return jsonify(succes=False,
                           erreur=f"git commit-tree a échoué : {res_commit.stderr.strip()}"), 500
        commit_sha = res_commit.stdout.strip()
    except subprocess.TimeoutExpired:
        return jsonify(succes=False, erreur="Timeout git (commit-tree)."), 504

    # 5. Push de CETTE SEULE référence — jamais HEAD, jamais la branche de
    # travail. Si `parent_sha` a bougé entre temps côté origin (course), ce
    # push est rejeté nativement comme non-fast-forward : aucune écrasement
    # silencieux possible.
    try:
        res_push = subprocess.run(
            ["git", "-C", str(rep), "push", "origin",
             f"{commit_sha}:refs/heads/{NOM_BRANCHE_PIECES_JOINTES}"],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120
        )
        if res_push.returncode != 0:
            return jsonify(
                succes=False,
                erreur=f"Push refusé sur la branche {NOM_BRANCHE_PIECES_JOINTES} — "
                       "aucune URL insérée (l'image ne s'afficherait pas). "
                       f"Détail git : {res_push.stderr.strip() or 'échec du push'}"
            ), 502
    except subprocess.TimeoutExpired:
        return jsonify(succes=False,
                       erreur="Timeout du push git (>120s) — aucune URL insérée."), 504
    except FileNotFoundError:
        return jsonify(succes=False, erreur="git introuvable dans le PATH."), 500

    # Push réussi : l'URL raw pointe vers la branche pieces-jointes (fixe),
    # jamais vers la branche de travail du projet.
    url = (f"https://raw.githubusercontent.com/{cfg.depot}/"
           f"{NOM_BRANCHE_PIECES_JOINTES}/{chemin_relatif}")
    return jsonify(succes=True, url=url, nom_fichier=nom_fichier)


def _nettoyer_fichier(chemin: Path) -> None:
    """Supprime best-effort un fichier qu'on renonce à committer (échec en amont),
    pour ne pas laisser de fichier non suivi dans le répertoire de travail."""
    try:
        chemin.unlink(missing_ok=True)
    except OSError:
        pass


LIMITE_ISSUES_DEFAUT = 30
LIMITE_ISSUES_MIN = 1
LIMITE_ISSUES_MAX = 50


def _filtrer_issues_bridge(issues: list) -> list:
    """Garde-fou secondaire (issue #479) : ignore silencieusement toute issue
    ne portant ni 'for-linux' ni 'for-windows' qui aurait malgré tout franchi
    le filtrage côté gh de `_lister_issues_labels`. Le filtrage primaire se
    fait désormais côté GitHub CLI (--label, avant application de la limite) ;
    cette fonction reste une seconde ligne de défense bon marché, héritée du
    filtrage 100% Python d'origine (issue #478)."""
    return [
        i for i in issues
        if any(l.get("name", "") in ("for-linux", "for-windows")
               for l in i.get("labels", []))
    ]


def _lister_issues_labels(depot: str, limite: int, state: str = "all"):
    """Interroge gh une fois par label bridge (for-linux, for-windows) puis
    fusionne les résultats (issue #479). Objectif : appliquer le filtre
    for-linux/for-windows côté GitHub CLI, AVANT que la limite ne tronque la
    liste, plutôt qu'en Python après coup (limite du filtrage a posteriori de
    #478) — sur les dépôts générant beaucoup d'issues applicatives sans label
    bridge (ex. FF_Galerie), ces dernières occupaient des slots de la limite
    et pouvaient évincer les vraies issues Bridge_Agent de la fenêtre
    Résultats.

    `--label` combine plusieurs labels en ET logique côté gh (confirmé par
    l'usage déjà en place dans issues_en_attente) ; or for-linux et
    for-windows sont mutuellement exclusifs (§16), donc un seul appel avec
    --label for-linux,for-windows ne retournerait jamais rien. D'où deux
    appels gh (un par label, chacun borné par `limite`), fusionnés,
    dédoublonnés par numéro, triés par date de création décroissante, puis
    tronqués à `limite`.

    Retourne (issues, None) en cas de succès, ou (None, (reponse, code)) en
    cas d'erreur — l'appelant renvoie alors `reponse` tel quel."""
    issues = []
    vus = set()
    for label in ("for-linux", "for-windows"):
        try:
            res = subprocess.run(
                ["gh", "issue", "list",
                 "--repo",  depot,
                 "--label", label,
                 "--state", state,
                 "--limit", str(limite),
                 "--json",  "number,title,state,labels,createdAt,body"],
                capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30
            )
        except subprocess.TimeoutExpired:
            github_status.signaler_resultat_gh(False, panne_probable=True, origine="issues_liste")
            return None, (jsonify(erreur="Timeout (gh n'a pas répondu en 30s).",
                                   panne_probable=True), 504)
        except FileNotFoundError:
            github_status.signaler_resultat_gh(False, panne_probable=False, origine="issues_liste")
            return None, (jsonify(erreur="gh introuvable dans le PATH."), 500)
        except Exception as e:
            return None, (jsonify(erreur=str(e)), 500)
        if res.returncode != 0:
            msg = res.stderr.strip() or "Erreur de gh."
            panne = github_status.classer_echec_gh(msg)
            github_status.signaler_resultat_gh(False, panne_probable=panne, origine="issues_liste")
            return None, (jsonify(erreur=msg, panne_probable=panne), 502)
        for it in json.loads(res.stdout or "[]"):
            # Dédoublonnage par numéro : une issue portant les deux labels
            # (cas rare, non nominal) ne doit apparaître qu'une fois.
            if it.get("number") in vus:
                continue
            vus.add(it.get("number"))
            issues.append(it)
    github_status.signaler_resultat_gh(True, origine="issues_liste")
    issues.sort(key=lambda i: i.get("createdAt") or "", reverse=True)
    return issues[:limite], None


def _limite_issues_requete():
    """Lit le paramètre de requête `limite` (issue #271) : entier borné entre
    LIMITE_ISSUES_MIN et LIMITE_ISSUES_MAX. Toute valeur absente ou invalide
    (non fournie, non entière, hors bornes) retombe sur LIMITE_ISSUES_DEFAUT —
    comportement strictement inchangé pour tout appelant qui ne passe pas ce
    paramètre."""
    brut = request.args.get("limite")
    if brut is None:
        return LIMITE_ISSUES_DEFAUT
    try:
        valeur = int(brut)
    except (TypeError, ValueError):
        return LIMITE_ISSUES_DEFAUT
    return max(LIMITE_ISSUES_MIN, min(LIMITE_ISSUES_MAX, valeur))


def _journaliser_rechargement_liste(nom_projet, issues, duree_gh_s, raison, numero_attendu, cree_le):
    """Best-effort strict (issue #933 point 5) : une ligne de diagnostic dans
    logs/charge_interface.log à CHAQUE appel de cette route (projet, nombre
    d'issues renvoyées, numéro de la plus récente, durée de l'appel GitHub,
    raison transmise par le client s'il y en a une), et en plus, quand le
    client signale via `raison` ('debut'/'fin') attendre une issue précise
    (`numero`) qui n'est PAS dans cette réponse, une ligne d'avertissement
    distincte — SANS rien tenter d'autre (pas de nouvel appel gh : `age_s`
    n'est calculé que si le navigateur a lui-même transmis `cree_le`, jamais
    récupéré ici). Une erreur d'écriture du journal ne doit jamais faire
    échouer la route elle-même."""
    try:
        numero_plus_recent = issues[0].get("number") if issues else None
        horodatage = mci.horodatage()
        mci.ecrire_ligne(mci.ligne_rechargement_liste(
            horodatage, nom_projet, len(issues), numero_plus_recent, duree_gh_s, raison))
    except Exception:
        return
    if raison not in ("debut", "fin") or not numero_attendu:
        return
    try:
        numeros = {str(it.get("number")) for it in issues}
        if str(numero_attendu) in numeros:
            return
        age_s = None
        if cree_le:
            try:
                cree_dt = datetime.fromisoformat(str(cree_le).replace("Z", "+00:00"))
                age_s = round((datetime.now(timezone.utc) - cree_dt).total_seconds(), 1)
            except ValueError:
                age_s = None
        mci.ecrire_ligne(mci.ligne_avertissement_issue_absente(
            horodatage, nom_projet, numero_attendu, age_s, raison))
    except Exception:
        pass


def issues_liste(nom_projet):
    """Retourne les dernières issues bridge (labels for-linux/for-windows,
    tous états) du projet via gh, jusqu'à LIMITE_ISSUES_DEFAUT (30) sauf si
    le paramètre `limite` en fournit une autre (issue #271). Filtrage
    for-linux/for-windows appliqué côté gh, avant la limite (issue #479) —
    voir `_lister_issues_labels`.

    Paramètres de requête optionnels (issue #933 point 5, journal des
    rechargements de liste — voir _journaliser_rechargement_liste) : `raison`
    (motif du rechargement transmis par le client), `numero` (issue attendue,
    pour un rechargement déclenché par un début/fin de traitement) et
    `cree_le` (createdAt ISO de cette issue, SI déjà connu du navigateur —
    jamais recalculé ici par un appel GitHub supplémentaire). Aucun effet sur
    la réponse elle-même, seulement sur ce qui est journalisé."""
    cfg = projet_par_nom(nom_projet)
    if not cfg:
        return jsonify(erreur="Projet introuvable."), 404
    limite = _limite_issues_requete()
    debut_gh = time.monotonic()
    issues, erreur = _lister_issues_labels(cfg.depot, limite)
    duree_gh_s = round(time.monotonic() - debut_gh, 3)
    if erreur:
        return erreur
    # Modèle effectif (corps de chaque issue) + défaut projet (issue #638), body
    # retiré au passage — voir _enrichir_modele.
    resultat = _enrichir_modele(_filtrer_issues_bridge(issues), cfg)
    _journaliser_rechargement_liste(
        nom_projet, resultat, duree_gh_s,
        request.args.get("raison") or None,
        request.args.get("numero") or None,
        request.args.get("cree_le") or None)
    return jsonify(resultat)


def _normaliser_recherche(texte: str) -> str:
    """Normalise un texte pour une comparaison de titre insensible à la casse
    ET aux accents (issue #321, ex. « ecran » doit trouver « Écran ») :
    décomposition Unicode (NFKD) qui sépare les diacritiques des lettres de
    base, suppression de ces diacritiques, puis casefold (plus robuste que
    .lower() pour une comparaison insensible à la casse)."""
    decompose = unicodedata.normalize('NFKD', texte or '')
    sans_accents = ''.join(c for c in decompose if not unicodedata.combining(c))
    return sans_accents.casefold()


def recherche_issues(nom_projet):
    """Recherche par TITRE (jamais le corps) dans les issues d'un projet,
    insensible à la casse et aux accents (issue #321). Réutilise la même
    logique gh que issues_liste : --state all (une issue déjà fermée/done est
    justement ce qu'on cherche à retrouver, cf. doublon #315/#316), --limit
    borné par _limite_issues_requete (portée de recherche PAR PROJET,
    INDÉPENDANTE de la limite d'affichage de l'onglet), filtrage
    for-linux/for-windows appliqué côté gh avant la limite (issue #479, voir
    `_lister_issues_labels`). Le filtrage par titre se fait ensuite côté
    serveur, sur le titre uniquement."""
    cfg = projet_par_nom(nom_projet)
    if not cfg:
        return jsonify(erreur="Projet introuvable."), 404
    limite = _limite_issues_requete()
    titre_cherche = _normaliser_recherche(request.args.get("titre", ""))
    toutes, erreur = _lister_issues_labels(cfg.depot, limite)
    if erreur:
        return erreur
    toutes = _filtrer_issues_bridge(toutes)
    if not titre_cherche:
        return jsonify(_enrichir_modele(toutes, cfg))
    filtrees = [it for it in toutes
                if titre_cherche in _normaliser_recherche(it.get("title", ""))]
    # Modèle effectif + défaut projet (issue #638) : chaque résultat de recherche
    # est une réplique exacte d'une ligne de l'onglet, badge modèle compris.
    return jsonify(_enrichir_modele(filtrees, cfg))


def issue_detail(nom_projet, numero):
    """Retourne le détail d'une issue (corps + commentaires) via gh."""
    cfg = projet_par_nom(nom_projet)
    if not cfg:
        return jsonify(erreur="Projet introuvable."), 404
    if not str(numero).isdigit():
        return jsonify(erreur="Numéro d'issue invalide."), 400
    try:
        res = subprocess.run(
            ["gh", "issue", "view", str(numero),
             "--repo", cfg.depot,
             "--json", "number,title,body,state,labels,comments,createdAt,closedAt"],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30
        )
        if res.returncode != 0:
            msg = res.stderr.strip() or "Erreur de gh."
            panne = github_status.classer_echec_gh(msg)
            github_status.signaler_resultat_gh(False, panne_probable=panne, origine="issue_detail")
            return jsonify(erreur=msg, panne_probable=panne), 502
        detail = json.loads(res.stdout or "{}")
        # Modèle effectif (corps) + défaut projet (issue #638) : le détail
        # conserve son corps (affiché tel quel), on ajoute juste les deux champs.
        detail["modele"] = extraire_modele_entete(detail.get("body") or "")
        detail["modele_defaut"] = modele_defaut_projet(cfg)
        github_status.signaler_resultat_gh(True, origine="issue_detail")
        return jsonify(detail)
    except subprocess.TimeoutExpired:
        github_status.signaler_resultat_gh(False, panne_probable=True, origine="issue_detail")
        return jsonify(erreur="Timeout (gh n'a pas répondu en 30s).", panne_probable=True), 504
    except FileNotFoundError:
        github_status.signaler_resultat_gh(False, panne_probable=False, origine="issue_detail")
        return jsonify(erreur="gh introuvable dans le PATH."), 500
    except Exception as e:
        return jsonify(erreur=str(e)), 500


# ─── Diff d'un commit (issue #114) ────────────────────────────────────────────
# L'onglet « Diff » du détail d'une issue affiche le `git show` du/des commit(s)
# détecté(s) dans la réponse CCL. Un hash arrivant depuis le navigateur est une
# entrée non fiable injectée dans une commande git : on le VALIDE strictement
# (7 à 40 caractères hexadécimaux minuscules, rien d'autre) AVANT tout usage.

# Format d'un hash de commit git : 7 à 40 chiffres hexadécimaux. La validation
# stricte (ancrée ^…$) garantit qu'aucun métacaractère shell ni option git
# (préfixe « - ») ne peut passer — l'argument est de toute façon transmis en
# liste (pas via un shell), mais on refuse net toute entrée non conforme.
HASH_COMMIT_RE = re.compile(r"^[0-9a-f]{7,40}$")


def diff_commit(nom_projet, hash_commit):
    """Retourne la sortie de `git show <hash>` exécuté dans le répertoire de
    travail du projet, pour un hash de commit détecté dans la réponse CCL.

    Le hash est validé strictement (HASH_COMMIT_RE) avant toute utilisation :
    seul un hash hexadécimal 7-40 caractères est accepté. Git est invoqué en
    liste d'arguments (jamais via un shell), avec -C pour cibler le dépôt du
    projet et -- pour éviter toute interprétation du hash comme un chemin."""
    cfg = projet_par_nom(nom_projet)
    if not cfg:
        return jsonify(erreur="Projet introuvable."), 404
    hash_commit = str(hash_commit).lower()
    if not HASH_COMMIT_RE.match(hash_commit):
        return jsonify(erreur="Hash de commit invalide."), 400
    if not cfg.rep_travail.is_dir():
        return jsonify(erreur="Répertoire de travail introuvable."), 404
    try:
        res = subprocess.run(
            ["git", "-C", str(cfg.rep_travail), "show",
             "--no-color", "--stat", "--patch", hash_commit, "--"],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30
        )
        if res.returncode != 0:
            # Commit inconnu du dépôt (ex. backup pas encore poussé/abandonné) :
            # message clair plutôt qu'erreur brute.
            return jsonify(erreur=(res.stderr.strip()
                                   or f"Commit {hash_commit} introuvable.")), 404
        return jsonify(diff=res.stdout)
    except subprocess.TimeoutExpired:
        return jsonify(erreur="Timeout (git n'a pas répondu en 30s)."), 504
    except FileNotFoundError:
        return jsonify(erreur="git introuvable dans le PATH."), 500
    except Exception as e:
        return jsonify(erreur=str(e)), 500


# ─── Inventaire des fichiers d'un commit, sans le patch (issue #788) ──────────
# La case à cocher de l'onglet Résultats copie désormais, en plus du résultat,
# une section d'inventaire (statut + lignes +/-) des fichiers touchés par les
# commits de l'issue — pour qu'un rapport d'agent inexact (ex. accents perdus
# dans un fichier réécrit) soit détectable sans dérouler le diff complet. Le
# `--stat` du bouton Diff (ci-dessus) ne convient pas : il rend mal les
# suppressions/renommages. On repart donc de `--name-status` (statut exact,
# y compris R.../C... pour un renommage/copie) et `--numstat` (lignes +/-),
# chacun en mode `-z` (séparateurs NUL) pour un parsing sans ambiguïté — et
# `--find-renames` pour que renommage et copie soient bien détectés même si
# la config locale `diff.renames` ne les activerait pas par défaut.

def _parser_name_status_z(sortie: str) -> list[dict]:
    """Parse `git show --name-status --find-renames -z --format=` : chaque
    enregistrement est `<statut>\\0<chemin>\\0` (ajout/modif/suppression), ou
    `<statut>\\0<ancien_chemin>\\0<nouveau_chemin>\\0` pour un renommage/copie
    (statut commençant par R ou C). `sortie` peut être vide (commit sans
    fichier, ex. sauvegarde `--allow-empty`) : renvoie alors une liste vide."""
    jetons = sortie.split("\0")
    i = 0
    enregistrements = []
    while i < len(jetons) - 1:  # dernier jeton = "" après le \0 final
        statut = jetons[i]
        if not statut:
            i += 1
            continue
        if statut[0] in ("R", "C"):
            enregistrements.append({"statut": statut, "chemin": jetons[i + 2],
                                     "ancien_chemin": jetons[i + 1]})
            i += 3
        else:
            enregistrements.append({"statut": statut, "chemin": jetons[i + 1],
                                     "ancien_chemin": None})
            i += 2
    return enregistrements


def _parser_numstat_z(sortie: str) -> dict:
    """Parse `git show --numstat --find-renames -z --format=` en
    { chemin_final: (ajoutees, supprimees) }. Cas courant : chemin et
    compteurs tiennent dans le MÊME jeton NUL (`<ajout>\\t<suppr>\\t<chemin>`,
    un seul jeton à consommer). Renommage : le champ chemin de ce jeton est
    vide, et le chemin — ancien PUIS nouveau — occupe à la place les DEUX
    jetons NUL suivants (trois jetons à consommer au total ; le chemin final
    retenu est le second des deux, `jetons[i + 2]`). `-` (fichier binaire,
    compte inconnu) devient None plutôt que 0, pour ne jamais affirmer
    « 0 ligne » à tort."""
    jetons = sortie.split("\0")
    i = 0
    resultat = {}
    while i < len(jetons) - 1:
        entete = jetons[i]
        if not entete:
            i += 1
            continue
        parties = entete.split("\t")
        if len(parties) < 3:
            i += 1
            continue
        ajoutees_brut, supprimees_brut, chemin = parties[0], parties[1], "\t".join(parties[2:])
        ajoutees = None if ajoutees_brut == "-" else int(ajoutees_brut)
        supprimees = None if supprimees_brut == "-" else int(supprimees_brut)
        if chemin == "":
            resultat[jetons[i + 2]] = (ajoutees, supprimees)
            i += 3
        else:
            resultat[chemin] = (ajoutees, supprimees)
            i += 1
    return resultat


_LIBELLES_STATUT = {
    "A": "ajouté", "M": "modifié", "D": "supprimé",
    "R": "renommé", "C": "copié", "T": "type modifié",
}


def _statut_libelle(statut: str) -> str:
    """Code git (A/M/D/R100/C075/T/...) → libellé français stable pour
    l'inventaire. Statut inconnu (U, X...) : le code brut, jamais masqué."""
    return _LIBELLES_STATUT.get(statut[:1], statut)


def inventaire_commit(nom_projet, hash_commit):
    """Inventaire compact (statut + lignes ajoutées/supprimées par fichier,
    JAMAIS le contenu du patch) d'un commit, pour la section ajoutée au texte
    copié par la case à cocher. Même contrat d'erreur que diff_commit (hash
    invalide, projet/dépôt introuvable, commit introuvable, timeout, git
    absent) : le client ne doit jamais lire un succès silencieux en cas
    d'échec — à la différence du bouton Diff, cette section doit SIGNALER
    tout échec plutôt que l'ignorer (voir resultats_coches.js)."""
    cfg = projet_par_nom(nom_projet)
    if not cfg:
        return jsonify(erreur="Projet introuvable."), 404
    hash_commit = str(hash_commit).lower()
    if not HASH_COMMIT_RE.match(hash_commit):
        return jsonify(erreur="Hash de commit invalide."), 400
    if not cfg.rep_travail.is_dir():
        return jsonify(erreur="Répertoire de travail introuvable."), 404
    rep = str(cfg.rep_travail)
    try:
        res_statut = subprocess.run(
            ["git", "-C", rep, "show", "--no-color", "--name-status",
             "--find-renames", "-z", "--format=", hash_commit, "--"],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30
        )
        if res_statut.returncode != 0:
            return jsonify(erreur=(res_statut.stderr.strip()
                                   or f"Commit {hash_commit} introuvable.")), 404
        res_num = subprocess.run(
            ["git", "-C", rep, "show", "--no-color", "--numstat",
             "--find-renames", "-z", "--format=", hash_commit, "--"],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30
        )
        if res_num.returncode != 0:
            return jsonify(erreur=(res_num.stderr.strip()
                                   or f"Commit {hash_commit} introuvable.")), 404
    except subprocess.TimeoutExpired:
        return jsonify(erreur="Timeout (git n'a pas répondu en 30s)."), 504
    except FileNotFoundError:
        return jsonify(erreur="git introuvable dans le PATH."), 500
    except Exception as e:
        return jsonify(erreur=str(e)), 500

    compteurs = _parser_numstat_z(res_num.stdout)
    fichiers = [
        {
            "chemin": enr["chemin"],
            "ancien_chemin": enr["ancien_chemin"],
            "statut": _statut_libelle(enr["statut"]),
            "ajoutees": compteurs.get(enr["chemin"], (None, None))[0],
            "supprimees": compteurs.get(enr["chemin"], (None, None))[1],
        }
        for enr in _parser_name_status_z(res_statut.stdout)
    ]
    return jsonify(fichiers=fichiers)


# ─── Temps restant estimé des issues ouvertes (issue #91) ─────────────────────
# L'heure de début de traitement d'une issue n'est persistée NULLE PART par le
# watcher (le set issues_en_cours est en mémoire, sans horodatage, et perdu au
# redémarrage). Elle est cependant retrouvable : au démarrage du traitement, le
# watcher poste un commentaire ACK sur l'issue (« ✅ ACK — Issue #N reçue par
# watcher.py … Traitement en cours… »). L'horodatage createdAt de ce commentaire
# EST l'heure de début — source de vérité qui survit à un redémarrage du watcher.
# On la relit ici pour calculer, côté navigateur, un temps restant estimé.

def _parser_timeout(body: str, titre: str = "", cfg=None, mode: str | None = None) -> int:
    """TIMEOUT (secondes) lu dans l'en-tête bridge du body. Miroir de
    watcher.extraire_timeout : si absent/mal formé, retombe sur le défaut projet
    (cfg.timeout_claude), ou sur le défaut Chef plus généreux (cfg.timeout_chef)
    pour les issues « Chef : » (issue #106). Filet de sécurité #111 : pour une
    tâche « Chef : », plancher à max(valeur_trouvée, cfg.timeout_chef) pour que le
    badge reflète le même budget que le watcher (voir watcher.extraire_timeout).
    Sans cfg, défaut historique 300 s.

    `mode` (issue #752) : "write"/"scratch"/"read" (voir donnees_temps_creation,
    seul appelant) — si "write" et aucun TIMEOUT trouvé dans le body, plancher
    PLANCHER_TIMEOUT_ECRITURE, même règle que watcher.extraire_timeout (mode
    ignoré si une ligne TIMEOUT a été trouvée : jamais relevée)."""
    chef = cfg is not None and est_titre_chef(titre)
    for ligne in body.splitlines():
        if "TIMEOUT" in ligne.upper():
            parts = ligne.split("|")
            if len(parts) >= 3:
                valeur = parts[2].strip().lower().rstrip("s")
                if valeur.isdigit():
                    trouve = int(valeur)
                    return max(trouve, cfg.timeout_chef) if chef else trouve
    if cfg is None:
        return 300
    defaut = cfg.timeout_chef if chef else cfg.timeout_claude
    if mode == "write":
        defaut = max(defaut, PLANCHER_TIMEOUT_ECRITURE)
    return defaut


def _parser_priorite(body: str) -> str:
    """PRIORITE lue dans l'en-tête bridge du body ; défaut 'normale'.
    Miroir de watcher.extraire_priorite — comparaison EXACTE du nom de champ
    (pas un simple `in`, issue #1004) pour ne pas confondre avec le champ
    distinct PRIORITE_CPU (priorité PROCESSUS, §6 du DOC)."""
    for ligne in body.splitlines():
        parts = ligne.split("|")
        if len(parts) >= 3 and parts[1].strip().upper() == "PRIORITE":
            return parts[2].strip().lower()
    return "normale"


# ─── Modèle effectif d'une issue (issue #638) ─────────────────────────────────
# Une issue peut forcer un modèle précis via le champ « | MODELE | … | » de son
# en-tête (§3 du DOC). L'onglet Résultats met en évidence les issues dont le
# modèle EFFECTIF diffère du modèle par défaut du projet. Deux primitives ici,
# réutilisées par les trois routes qui alimentent la liste Résultats
# (/issues-liste, /issues-en-attente, /issue) :
#   - extraire_modele_entete(body)  : modèle forcé lu DANS LE CORPS d'une issue
#     GitHub, ou None si le champ est absent/vide/inconnu. Une primitive DÉDIÉE
#     à la lecture depuis un corps d'issue (à la différence de
#     watcher.extraire_modele, qui retombe sur son CFG global, et du parseur de
#     scripts/watcher_issues_inbox.py, qui lit un fichier issues_inbox) — d'où
#     un unique point de lecture partagé par les trois routes.
#   - modele_defaut_projet(cfg)     : modèle par défaut RÉEL du projet.
#
# MODELES_VALIDES/MODELE_DEFAUT_GLOBAL : importés depuis app.projets (issue
# #656, source unique — voir le commentaire à leur définition), plutôt que
# redéfinis ici. Utilisés ci-dessous pour valider le champ MODELE d'en-tête.


def extraire_modele_entete(body: str):
    """Modèle forcé lu dans le champ « | MODELE | … | » de l'en-tête bridge du
    corps d'une issue GitHub (issue #638).

    Retourne le nom canonique (minuscules) du modèle s'il est présent ET reconnu
    (parmi MODELES_VALIDES), sinon None : champ absent, cellule vide, ou valeur
    invalide/inconnue → None (l'appelant n'affiche alors rien de plus). Défensif :
    ne lève jamais, quel que soit le corps reçu. Calquée sur _parser_timeout /
    _parser_priorite (mot-clé insensible à la casse, valeur entre le 2e et le 3e
    « | »)."""
    for ligne in (body or "").splitlines():
        if "| MODELE" in ligne.upper():
            parts = ligne.split("|")
            if len(parts) >= 3:
                valeur = parts[2].strip().lower()
                if valeur in MODELES_VALIDES:
                    return valeur
    return None


def modele_defaut_projet(cfg) -> str:
    """Modèle par défaut RÉEL d'un projet (issue #638) : celui configuré dans son
    .conf (MODELE_CCL) s'il en fixe un, sinon le défaut global MODELE_DEFAUT_GLOBAL
    (« claude-sonnet-5 »). Une valeur par projet, pas par issue."""
    return (getattr(cfg, "modele_ccl", "") or "").strip().lower() or MODELE_DEFAUT_GLOBAL


def _enrichir_modele(issues: list, cfg) -> list:
    """Ajoute à chaque issue de `issues` les champs `modele` (modèle effectif lu
    dans son corps, None si absent/inconnu) et `modele_defaut` (défaut du projet),
    puis retire le corps volumineux — inutile au navigateur (issue #638). Le
    corps doit avoir été demandé à `gh` (champ json `body`). Mute et retourne la
    liste pour l'usage chaîné des routes."""
    defaut = modele_defaut_projet(cfg)
    for it in issues:
        it["modele"] = extraire_modele_entete(it.get("body") or "")
        it["modele_defaut"] = defaut
        it.pop("body", None)
    return issues


# Fenêtre transitoire (issue #588) : côté watcher.py, le commentaire "Échec
# après N tentatives" et la pose du label needs-human sont deux appels gh
# séquentiels non atomiques (chacun avec son propre timeout de 30s côté
# subprocess) — jusqu'à ~60s peuvent séparer les deux dans le pire cas. Marge
# de sécurité large pour ne considérer "en cours de pose" que ce court délai,
# sans empiéter sur le scénario #525 où ce même marqueur date d'un cycle
# antérieur (minutes/heures avant un retrait manuel du label).
FENETRE_TRANSITOIRE_ECHEC_S = 120


def _echec_recent(horodatage: str | None) -> bool:
    """Vrai si l'horodatage ISO 8601 (…Z) remonte à moins de
    FENETRE_TRANSITOIRE_ECHEC_S secondes (issue #588)."""
    if not horodatage:
        return False
    try:
        dt = datetime.fromisoformat(horodatage.replace("Z", "+00:00"))
    except ValueError:
        return False
    age_s = (datetime.now(timezone.utc) - dt).total_seconds()
    return 0 <= age_s <= FENETRE_TRANSITOIRE_ECHEC_S


def _debut_traitement(commentaires: list) -> str | None:
    """createdAt (ISO) du commentaire ACK que le watcher poste au démarrage du
    traitement, ou None si aucun (issue pas encore prise en charge). gh renvoie
    les commentaires par ordre chronologique : la DERNIÈRE ACK fait foi (issue
    #145). En déroulement normal une seule ACK existe (premier = dernier) ; en
    cas de reprise après interruption du watcher (crash, reset, Éteindre/
    Relancer), plusieurs ACK coexistent et seule la plus récente reflète le
    vrai début de la tentative en cours — sinon le badge inclurait à tort le
    temps mort de l'interruption.

    Issue #525 : une issue relancée après un échec définitif (label
    needs-human retiré) conserve dans son historique les ACK du cycle
    précédent. watcher.py poste, juste avant de poser needs-human, un
    commentaire d'échec définitif ("Échec après N tentatives" —
    watcher.py:4374) : on borne donc la recherche d'ACK aux commentaires
    postés APRÈS ce marqueur. Si aucun ACK ne suit ce marqueur, le
    traitement actuel n'a pas encore repris (issue "en file") → None.

    Issue #588 : ce même marqueur "Échec après N tentatives" apparaît aussi
    quand le cycle ACTUEL vient tout juste d'épuiser ses tentatives, needs-
    human n'étant pas encore posé côté GitHub (fenêtre transitoire entre les
    deux appels gh de watcher.py — voir FENETRE_TRANSITOIRE_ECHEC_S). Dans ce
    cas précis, réinitialiser debut afficherait à tort "en file" avec une
    estimation fraîche pour une issue qui vient de tourner plusieurs minutes.
    On ne réinitialise donc debut que si ce marqueur n'est PAS récent — sinon
    on le laisse tel quel (ACK du cycle en cours, déjà trouvée plus haut dans
    la boucle puisque les commentaires sont chronologiques)."""
    debut = None
    for c in commentaires:
        corps = c.get("body") or ""
        if "Échec après" in corps and "tentatives" in corps:
            if not _echec_recent(c.get("createdAt")):
                debut = None
        elif "ACK —" in corps and "watcher.py" in corps:
            debut = c.get("createdAt")
    return debut


def _commentaires_issue(cfg, numero) -> list:
    """Récupère les commentaires d'une issue via gh (liste vide sur erreur)."""
    try:
        res = subprocess.run(
            ["gh", "issue", "view", str(numero),
             "--repo", cfg.depot,
             "--json", "comments"],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30
        )
        if res.returncode != 0:
            return []
        return (json.loads(res.stdout or "{}") or {}).get("comments") or []
    except Exception:
        return []


# ─── Estimation prédictive de durée (issue #108) ──────────────────────────────
# Le badge de décompte (issues #91/#106) mesure le TEMPS RESTANT avant l'échéance
# du TIMEOUT configuré — pas une durée réaliste. `estimer_duree`/`_charger_
# historique` (médiane de l'historique réel du même projet+type+mode, avec
# repli sur la calibration EWMA, issue #520) vivent désormais dans watcher.py
# (issue #845, voir son docstring) — importés ci-dessus, comportement inchangé.


# ─── Données de temps connues DÈS LA CRÉATION d'une issue (issue #634) ────────
# Avant #634, une issue tout juste créée (formulaire web ou issues_inbox)
# n'apportait aucune donnée de temps à l'événement SSE `creation_issue` : la
# ligne côté navigateur devait attendre le prochain fetch réussi de
# /issues-en-attente pour afficher labels/estimation, fetch qui pouvait
# échouer (issue absente de la réponse `gh issue list`, pas encore indexée —
# décalage de quelques secondes) et faisait alors DISPARAÎTRE le badge « en
# file » déjà affiché (chargerTimingProjet purgeait puis réinjectait). Tout ce
# qui suit est pourtant déjà connu localement au moment même de la création,
# sans le moindre appel GitHub supplémentaire : c'est la fonction ci-dessous.

def donnees_temps_creation(cfg, titre: str, body: str, labels: list,
                            historique: list | None = None) -> dict:
    """Données de temps d'une issue, calculées à partir de ce qui est déjà
    connu localement (en-tête du body + labels posés à la création + historique/
    calibration locale) — mêmes champs et mêmes sources que ceux que
    `issues_en_attente()` calcule pour /issues-en-attente, SEULE différence :
    `debut` vaut toujours `None` ici (une issue qui vient d'être créée n'a par
    construction jamais été prise en charge par le watcher — elle est « en
    file »). Source UNIQUE de ce calcul, réutilisée par `issues_en_attente()`
    (issue déjà connue de `gh`) ET par les deux chemins de création —
    `app.issues.envoyer()` (formulaire web) et `scripts/watcher_issues_inbox.py`
    (dépôt via `issues_inbox/`) — juste après un `gh issue create` réussi,
    sans attendre que `gh issue list` ait indexé la nouvelle issue.

    `labels` : liste de labels posés à la création (casse quelconque, comparés
    en minuscules comme dans `issues_en_attente`). `historique` : passé par
    l'appelant s'il l'a déjà chargé (évite une relecture disque par issue dans
    la boucle de `issues_en_attente`), sinon rechargé ici."""
    labels_min = [(lab or "").lower() for lab in labels]
    priorite = _parser_priorite(body)
    type_issue = deduire_type_issue(titre, body)
    if LABEL_ECRITURE in labels_min:
        mode = "write"
    elif LABEL_SCRATCH in labels_min:
        mode = "scratch"
    else:
        mode = "read"
    complexite = extraire_complexite(body)
    if historique is None:
        historique = _charger_historique()
    return {
        "timeout":     _parser_timeout(body, titre, cfg, mode),
        "max_essais":  cfg.max_essais,
        "backoff":     PAUSE_ENTRE_TENTATIVES,
        "priorite":    priorite,
        "sans_limite": priorite in ("haute", "critique"),
        "debut":       None,
        "estimation":  estimer_duree(historique, cfg.nom, type_issue, mode, complexite),
    }


def issues_en_attente(nom_projet):
    """Retourne les issues ouvertes destinées à un agent (labels for-linux OU
    for-windows), en attente de traitement par le watcher. La liste peut être
    vide.

    Note (issue #183) : on inclut aussi for-windows (CCW), pas seulement
    for-linux (CCL), afin que les badges de décompte et d'estimation prédictive
    s'affichent aussi pour les issues CCW. `gh issue list --label` combine
    plusieurs --label en ET logique ; or for-linux et for-windows sont
    mutuellement exclusifs (§16), donc un seul appel ne peut jamais les
    retourner ensemble. On fait donc DEUX appels gh (un par label) puis on
    fusionne — approche simple et fiable, indépendante de la syntaxe de
    recherche gh.

    Chaque issue est enrichie des champs nécessaires au calcul, côté navigateur,
    d'un temps restant estimé (issue #91), conscient du budget de retry (#106) :
      - timeout      : TIMEOUT par tentative en secondes (défaut projet, ou
                       défaut Chef plus généreux pour les issues « Chef : »)
      - max_essais   : nombre de tentatives du watcher (budget = timeout × ce
                       nombre + backoffs) — le badge ne signale « dépassement »
                       qu'une fois ce budget total épuisé, pas au 1er cycle
      - backoff      : pause (s) entre deux tentatives
      - priorite     : PRIORITE de l'issue
      - sans_limite  : True si priorité haute/critique (retry infini, §6) → pas
                       de deadline, afficher « en cours (pas de limite) »
      - debut        : horodatage ISO du début de traitement (commentaire ACK),
                       ou null si l'issue n'est pas encore prise en charge.
      - estimation   : estimation prédictive de durée (issue #108) — dict
                       {mediane (s|null), n, fiabilite} basé sur la médiane des
                       durées historiques du même projet+type+mode. fiabilite
                       'aucune' → « pas encore de données »."""
    cfg = projet_par_nom(nom_projet)
    if not cfg:
        return jsonify(erreur="Projet introuvable."), 404
    # Un appel gh par label (for-linux, for-windows) puis fusion : voir docstring.
    issues = []
    vus = set()
    try:
        for label in ("for-linux", "for-windows"):
            res = subprocess.run(
                ["gh", "issue", "list",
                 "--repo",  cfg.depot,
                 "--label", label,
                 "--state", "open",
                 "--json",  "number,title,labels,body"],
                capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30
            )
            if res.returncode != 0:
                return jsonify(erreur=res.stderr.strip() or "Erreur de gh."), 502
            for it in json.loads(res.stdout or "[]"):
                # Dédoublonnage par numéro : une issue portant les deux labels
                # (cas rare, non nominal) ne doit apparaître qu'une fois.
                if it.get("number") in vus:
                    continue
                # needs-human est un état terminal côté décompte (issue #523) :
                # le label ne ferme jamais l'issue (relance possible sans
                # recréer), donc `--state open` la retourne encore ici — sans
                # cette exclusion, chargerTimingIssues() réinjecterait une
                # entrée stale à chaque rafraîchissement, avec le même `debut`
                # figé, ce qui relance indéfiniment le décompte côté front.
                noms_labels = [(l.get("name") or "").lower() for l in it.get("labels", [])]
                if LABEL_ECHEC in noms_labels:
                    continue
                vus.add(it.get("number"))
                issues.append(it)
    except subprocess.TimeoutExpired:
        return jsonify(erreur="Timeout (gh n'a pas répondu en 30s)."), 504
    except FileNotFoundError:
        return jsonify(erreur="gh introuvable dans le PATH."), 500
    except Exception as e:
        return jsonify(erreur=str(e)), 500

    # Historique des durées chargé une seule fois pour toutes les issues (issue
    # #108) : sert au calcul de l'estimation prédictive par catégorie.
    historique = _charger_historique()

    # Vérité locale pour le CCL (issue #955) : `debut` ci-dessous ne provient
    # QUE des commentaires GitHub (ACK), une heuristique qui peut rester figée
    # sur un ancien ACK quand le cycle s'est terminé par un chemin qui ne
    # pose ni « Échec après N tentatives » ni une nouvelle ACK — notamment
    # l'interruption CIBLÉE d'une issue (#949, commentaire « Interrompue sur
    # demande », jamais reconnu par `_debut_traitement`) : un « Arrêter » du
    # watcher pendant qu'elle tournait, puis un « Relancer » SANS que le
    # watcher ne reparte entre les deux (voir `redemarrer_si_eteint` côté
    # `route_relancer`), laissait réapparaître l'ancien décompte pour une
    # issue qui ne tournait plus du tout. On ne fait donc jamais confiance à
    # `debut` seul pour une issue for-linux : il ne vaut comme « en cours »
    # que si un verrou fichier LOCAL (`app.watchers.tache_en_cours`, posé par
    # CE watcher CCL pour CETTE issue, toujours créé avant la moindre ACK,
    # cf. watcher.py::_traiter_issue_synchrone) le confirme. Calculé UNE
    # fois pour tout le projet (pas par issue) — un seul passage sur les
    # verrous fichier, aucun appel gh supplémentaire. Ne s'applique PAS aux
    # issues for-windows : le watcher CCW (délégué, autre machine physique)
    # n'a aucun verrou fichier visible ici — une absence dans
    # `tache_en_cours` n'y est jamais une preuve d'arrêt, seulement une
    # absence de visibilité locale (cf. docs/contexte/interruption_issue.md,
    # « ces boutons portent tous sur CCL »).
    from app.watchers import tache_en_cours
    numeros_verrouilles_localement = {
        t["numero"] for t in tache_en_cours(cfg) if t.get("numero") is not None
    }

    # Enrichissement : une passe gh view par issue ouverte (nécessaire pour lire
    # les commentaires — gh issue list ne les expose pas). Les issues ouvertes
    # for-linux/for-windows sont rares (souvent 0-3), le surcoût reste modéré.
    for it in issues:
        body = it.get("body") or ""
        titre = it.get("title") or ""
        labels = [(l.get("name") or "") for l in it.get("labels", [])]
        labels_min = [lab.lower() for lab in labels]
        # Source unique du calcul timeout/max_essais/backoff/priorite/
        # sans_limite/estimation (issue #634) : donnees_temps_creation(), aussi
        # réutilisée à la CRÉATION d'une issue (app.issues.envoyer(),
        # scripts/watcher_issues_inbox.py) pour enrichir l'événement SSE
        # creation_issue sans attendre ce point d'entrée.
        it.update(donnees_temps_creation(cfg, titre, body, labels, historique))
        # Modèle effectif (corps) + défaut projet (issue #638), lus avant le pop
        # du corps ci-dessous.
        it["modele"] = extraire_modele_entete(body)
        it["modele_defaut"] = modele_defaut_projet(cfg)
        # debut (issue #91) : contrairement à donnees_temps_creation() (toujours
        # None), ici l'issue est déjà connue de gh — on relit son éventuel ACK.
        debut = _debut_traitement(_commentaires_issue(cfg, it["number"]))
        if debut and "for-linux" in labels_min and it["number"] not in numeros_verrouilles_localement:
            debut = None
        it["debut"] = debut
        it.pop("body", None)   # body volumineux : inutile au navigateur
    return jsonify(issues)


def annuler_issue(nom_projet, numero):
    """Ferme une issue créée sur GitHub mais pas encore traitée par le watcher.

    Appelée depuis le bouton « Annuler l'issue » de la ligne (issue #950,
    affiché uniquement pour une issue encore « en file » côté client) — mais
    le client est indicatif seulement : revérifie ICI, juste avant le `gh
    issue close`, que l'issue n'a pas démarré entre-temps (même source que la
    route #947, `app.watchers.tache_en_cours` — verrous de traitement) plutôt
    que de se fier à la liste affichée. Si elle tourne déjà, refuse de fermer
    et invite à utiliser « Interrompre » à la place — jamais de fermeture
    d'un worktree en cours de traitement. Petite course résiduelle (issue
    #950, rapport de clôture) : une issue qui démarre dans la fenêtre entre
    CETTE vérification et l'appel `gh issue close` lui-même (quelques
    millisecondes, aucun appel réseau entre les deux) n'est pas couverte —
    jugée négligeable, même principe que la garde anti-concurrence #748."""
    cfg = projet_par_nom(nom_projet)
    if not cfg:
        return jsonify(succes=False, message="Projet introuvable."), 404
    if not str(numero).isdigit():
        return jsonify(succes=False, message="Numéro d'issue invalide."), 400
    numero_int = int(numero)

    from app.watchers import tache_en_cours
    if any(t.get("numero") == numero_int for t in tache_en_cours(cfg)):
        return jsonify(succes=False,
                       message=f"Issue #{numero} déjà prise en charge par le watcher — "
                               "utilisez « Interrompre » plutôt qu'« Annuler l'issue ».")

    commentaire = ("Issue annulée manuellement depuis new_issue.py "
                   "avant traitement par le watcher.")
    try:
        res = subprocess.run(
            ["gh", "issue", "close", str(numero),
             "--repo",    cfg.depot,
             "--comment", commentaire],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30
        )
        if res.returncode == 0:
            maj_rate_limit("app.issues.annuler_issue")
            return jsonify(succes=True, message=f"Issue #{numero} annulée.")
        return jsonify(succes=False,
                       message=res.stderr.strip() or "Erreur inconnue de gh.")
    except subprocess.TimeoutExpired:
        return jsonify(succes=False, message="Timeout (gh n'a pas répondu en 30s).")
    except FileNotFoundError:
        return jsonify(succes=False, message="gh introuvable dans le PATH.")
    except Exception as e:
        return jsonify(succes=False, message=str(e))


# ─── Toggle du label de notification depuis le panneau flottant (issue #384) ─
# Le label notif_pc peut être modifié en cours de traitement — le watcher le
# relit au moment de la clôture (voir LABEL_NOTIF_PC dans watcher.py). Cette
# route permet de le basculer sans passer par GitHub.
# Whitelist STRICTE : aucun autre label ne peut être posé/retiré via cette route.
LABELS_NOTIF_AUTORISES = {LABEL_NOTIF_PC}


def modifier_label_notif():
    """Pose ou retire le label de notification (notif_pc)
    sur une issue GitHub, depuis le panneau flottant d'actions.

    Paramètres JSON : projet, numero, label, actif (bool). Retourne
    {succes: true} ou {succes: false, erreur: ...}."""
    data       = request.json or {}
    nom_projet = (data.get("projet") or "").strip()
    numero     = data.get("numero")
    label      = (data.get("label") or "").strip()
    actif      = bool(data.get("actif"))

    cfg = projet_par_nom(nom_projet)
    if not cfg:
        return jsonify(succes=False, erreur="Projet introuvable.")
    if not str(numero).isdigit():
        return jsonify(succes=False, erreur="Numéro d'issue invalide.")
    if label not in LABELS_NOTIF_AUTORISES:
        return jsonify(succes=False, erreur=f"Label non autorisé : « {label} ».")

    option = "--add-label" if actif else "--remove-label"
    try:
        res = subprocess.run(
            ["gh", "issue", "edit", str(numero),
             "--repo", cfg.depot,
             option,   label],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30
        )
        if res.returncode == 0:
            github_status.signaler_resultat_gh(True, origine="modifier_label_notif")
            return jsonify(succes=True)
        msg = res.stderr.strip() or "Erreur inconnue de gh."
        panne = github_status.classer_echec_gh(msg)
        github_status.signaler_resultat_gh(False, panne_probable=panne, origine="modifier_label_notif")
        return jsonify(succes=False, erreur=msg, panne_probable=panne)
    except subprocess.TimeoutExpired:
        github_status.signaler_resultat_gh(False, panne_probable=True, origine="modifier_label_notif")
        return jsonify(succes=False, erreur="Timeout (gh n'a pas répondu en 30s).", panne_probable=True)
    except FileNotFoundError:
        github_status.signaler_resultat_gh(False, panne_probable=False, origine="modifier_label_notif")
        return jsonify(succes=False, erreur="gh introuvable dans le PATH.")
    except Exception as e:
        return jsonify(succes=False, erreur=str(e))


def fermer_issue(nom_projet, numero):
    """Ferme définitivement une issue — bouton « Fermer » de la ligne, pour
    deux cas distincts (issue #950, étendu #951) : une issue needs-human/
    interrompue (simple fermeture, rien d'autre à faire — l'issue est déjà
    arrêtée) OU, désormais, le dernier geste de la séquence de fermeture
    propre d'une issue ENCORE EN COURS (voir
    docs/contexte/interruption_issue.md) : dans ce second cas, c'est
    l'APPELANT (JS, static/js/app.js) qui a déjà déposé la demande
    d'interruption ciblée (#949) et attendu que l'issue ne figure plus parmi
    les issues en cours (#947) — ou, pour une issue interactive, arrêté le
    watcher — AVANT d'appeler cette route. Cette fonction elle-même ne fait
    jamais que fermer : SANS jamais arrêter le watcher ni toucher aux autres
    issues du projet, un simple `gh issue close` comme avant cette issue (le
    mécanisme n'a jamais touché le watcher, seul le COMMENTAIRE posé était
    trompeur, voir ci-dessous).

    Commentaire corrigé (issue #950, #938 point 2.1 : un commentaire
    similaire posté par l'ancien bouton « Interrompre et fermer » du détail
    prétendait à tort qu'une « intervention humaine » avait eu lieu, alors
    qu'il ne s'agissait que d'un clic) — texte désormais exact : ferme
    l'issue depuis l'interface, point.

    Retrait de `needs-human` APRÈS la fermeture (issue #951, point 4) :
    sans lui, une issue fermée manuellement en portant encore ce label
    s'affichait comme un « échec » (badge ⚠️ needs-human, `badgeLabel()`
    côté détail/recherche — ce label n'est normalement retiré qu'à la
    RELANCE, `app.interruption.relancer_issue`) alors qu'elle a simplement
    été fermée depuis l'interface, pas forcément après un vrai échec (c'est
    même le cas normal depuis #951 : la séquence de fermeture d'une issue en
    cours pose needs-human comme étape intermédiaire — voir ci-dessus —
    avant de la fermer ici). Toujours tenté (idempotent : `gh issue edit
    --remove-label` sur un label absent de l'issue n'échoue pas), jamais
    AVANT (une issue encore ouverte sans needs-human redeviendrait éligible
    au prochain cycle du watcher, voir watcher.lister_issues()) : l'ordre
    close→retrait élimine ce risque. Best-effort STRICT, isolé dans son
    propre try/except : un échec de ce second appel ne doit JAMAIS faire
    passer pour un échec une fermeture qui a par ailleurs réussi."""
    cfg = projet_par_nom(nom_projet)
    if not cfg:
        return jsonify(succes=False, message="Projet introuvable."), 404
    if not str(numero).isdigit():
        return jsonify(succes=False, message="Numéro d'issue invalide."), 400
    commentaire = "Issue fermée manuellement depuis l'interface (new_issue.py)."
    try:
        res = subprocess.run(
            ["gh", "issue", "close", str(numero),
             "--repo",    cfg.depot,
             "--comment", commentaire],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30
        )
        if res.returncode == 0:
            maj_rate_limit("app.issues.fermer_issue")
            try:
                subprocess.run(
                    ["gh", "issue", "edit", str(numero),
                     "--repo", cfg.depot,
                     "--remove-label", LABEL_ECHEC],
                    capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30
                )
            except Exception:
                pass   # best-effort (issue #951) : la fermeture a déjà réussi
            return jsonify(succes=True, message=f"Issue #{numero} fermée définitivement.")
        return jsonify(succes=False,
                       message=res.stderr.strip() or "Erreur inconnue de gh.")
    except subprocess.TimeoutExpired:
        return jsonify(succes=False, message="Timeout (gh n'a pas répondu en 30s).")
    except FileNotFoundError:
        return jsonify(succes=False, message="gh introuvable dans le PATH.")
    except Exception as e:
        return jsonify(succes=False, message=str(e))
