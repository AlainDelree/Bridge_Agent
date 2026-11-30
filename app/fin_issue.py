"""
app/fin_issue.py — SSE de fin/début d'issue pour l'onglet Résultats (issues
#350, #515) + événements du dépôt issues_inbox/ (issue #631, backend seul :
`fichier_recu`, `creation_issue`, `fichier_refuse` — préparent la fusion de
l'onglet « Résultats inbox » dans Résultats à l'étape 9b ; ignorés sans effet
par le code actuel, qui ne connaît que `fin_issue`/`debut_issue`).

Objectif : rafraîchir la liste de l'onglet Résultats en moins d'une seconde
après une transition d'issue (démarrage OU clôture), sans polling GitHub.
Deux déclencheurs :
  - `scripts/traitement_fin.py` (anciennement bip.py, invoqué par
    watcher.py/notifications.py à chaque transition terminale d'issue) POSTe
    sur /notifier-fin-issue, en best-effort, juste après avoir émis le bip ;
  - `watcher.py::notifier_debut_sse` POSTe sur /notifier-debut-issue juste
    après l'ACK d'une issue (début réel du traitement), pour couvrir le cas
    d'une issue créée (via issues_inbox par ex.) pendant qu'aucun onglet
    Résultats ne l'a encore vue apparaître (issue #515) : sans cet événement,
    seule sa CLÔTURE aurait déclenché un rafraîchissement, mais `fin_issue` ne
    fait que mettre à jour une ligne déjà connue — jamais en ajouter une
    nouvelle (voir app.js::gererEvenementIssue).

Mécanisme de diffusion : new_issue.py est mono-utilisateur mais plusieurs
onglets du navigateur peuvent être ouverts en même temps sur la même machine —
une simple variable globale ne suffirait donc pas à notifier chacun. Chaque
connexion GET /stream pose sa propre `queue.Queue`, ajoutée à la liste partagée
`FIN_ISSUE_ABONNES` (app.config) à la connexion et retirée à la déconnexion ;
POST /notifier-fin-issue et /notifier-debut-issue poussent chacun leur
événement dans TOUTES les files actives (pas de broadcast au sens réseau,
juste une boucle Python). Depuis #515, le canal est ouvert en PERMANENCE côté
navigateur (dès le chargement de la page, comme le polling du badge « Résultats
inbox », §3.8) et non plus seulement pendant que l'onglet Résultats est actif.
"""

import json
import queue
import sys
from pathlib import Path
from threading import Lock

from flask import Response, current_app, jsonify, request

from app.auth import login_requis  # noqa: F401 (exporté pour l'enregistrement des routes)
from app.projets import projet_par_nom
from app import validation_notifier as vn

DOSSIER_SCRIPT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(DOSSIER_SCRIPT))

import mesure_charge_interface as mci  # noqa: E402 — journal de l'interface (issue #917, point 9)

DELAI_PING = 30   # s — intervalle des battements /stream : garde la connexion
                  # ouverte (proxys) ET compte comme activité du flux côté
                  # navigateur (issue #937) — voir generer() ci-dessous :
                  # événement SSE NOMMÉ `battement`, pas un commentaire SSE
                  # (lignes commençant par ':'), que le navigateur n'expose à
                  # AUCUN gestionnaire JavaScript (EventSource les absorbe en
                  # silence) et qui ne comptait donc jamais comme une
                  # activité réelle avant ce correctif.

_verrou_abonnes = Lock()


def _diffuser(nom_evenement: str, payload: dict) -> None:
    """Pousse `event: <nom_evenement>\\ndata: <payload JSON>\\n\\n` à toutes
    les files SSE actuellement abonnées (app.config["FIN_ISSUE_ABONNES"]).
    Cœur commun à `_pousser_evenement` (fin/début d'issue) et aux émetteurs
    des événements issues_inbox (issue #631) — factorise la construction du
    message SSE et la copie sous verrou de la liste d'abonnés, seule partie
    qui différait déjà entre les deux avant #631.

    Journalise aussi une ligne dans logs/charge_interface.log (issue #917,
    point 9) : type d'événement, projet concerné (None si l'événement n'en
    porte pas, ex. fichier_recu) et nombre de pages abonnées au moment de la
    diffusion — JAMAIS le contenu de l'événement (titre, labels, timing,
    fichier, motif...). Best-effort strict : une erreur d'écriture du journal
    ne doit jamais empêcher la diffusion SSE elle-même."""
    evenement = f"event: {nom_evenement}\ndata: " + json.dumps(payload) + "\n\n"
    abonnes = current_app.config.setdefault("FIN_ISSUE_ABONNES", [])
    with _verrou_abonnes:
        cibles = list(abonnes)
    for file_attente in cibles:
        file_attente.put(evenement)
    try:
        mci.ecrire_ligne(mci.ligne_evenement_stream(
            mci.horodatage(), nom_evenement, payload.get("projet"), len(cibles)))
    except Exception:
        pass


def _pousser_evenement(nom_evenement: str):
    """Factorise le POST JSON {"projet":..., "numero":...} → diffusion de
    `event: <nom_evenement>` à toutes les files abonnées. Partagé par
    notifier_fin_issue et notifier_debut_issue (issue #515).

    Validation des entrées (issue #962) : `projet` doit être celui d'un
    projet RÉELLEMENT configuré (un .conf existant, relu à chaque appel via
    `projet_par_nom`) et `numero` un entier strictement positif — avant
    toute diffusion SSE."""
    corps = request.get_json(silent=True) or {}
    projet = corps.get("projet")
    numero = corps.get("numero")
    if not projet or numero is None:
        return jsonify(ok=False, erreur="projet et numero requis"), 400
    if not isinstance(projet, str) or projet_par_nom(projet) is None or not vn.numero_valide(numero):
        return jsonify(ok=False, erreur="entrée invalide"), 400

    _diffuser(nom_evenement, {"projet": projet, "numero": numero})
    return jsonify(ok=True)


def notifier_fin_issue():
    """POST /notifier-fin-issue — appelé par scripts/traitement_fin.py. Corps
    JSON {"projet": ..., "numero": ...}. Pousse un événement SSE `fin_issue` à
    tous les onglets actuellement ouverts. Pas d'authentification (appelé par
    un script local, pas par un navigateur) — cohérent avec /heartbeat, déjà
    sans login_requis."""
    return _pousser_evenement("fin_issue")


def notifier_debut_issue():
    """POST /notifier-debut-issue (issue #515) — appelé par
    watcher.py::notifier_debut_sse juste après l'ACK d'une issue. Corps JSON
    {"projet": ..., "numero": ...}. Pousse un événement SSE `debut_issue` à
    tous les onglets actuellement ouverts, pour signaler l'apparition possible
    d'une issue encore inconnue du navigateur. Pas d'authentification, même
    raison que notifier_fin_issue."""
    return _pousser_evenement("debut_issue")


# ─── Événements issues_inbox/ (issue #631, backend seul — §3, §17.3 du DOC) ──
# Même famille que /notifier-fin-issue et /notifier-debut-issue ci-dessus :
# appel best-effort par un script local (timeout court côté appelant, aucune
# authentification requise ici), échec silencieux si new_issue.py n'est pas
# lancé. Trois émetteurs :
#   - fichier_recu     : scripts/watcher_issues_inbox.py, dès qu'il prend en
#     charge un fichier déposé dans issues_inbox/ (avant même son parsing) ;
#   - creation_issue   : après CHAQUE création RÉUSSIE d'une issue (jamais
#     pour un bloc RELANCE, qui n'en crée aucune) — soit par
#     watcher_issues_inbox.py (process séparé, via la route POST ci-dessous),
#     soit par app.issues.envoyer() (formulaire web, MÊME process que
#     new_issue.py → appel direct à emettre_creation_issue(), sans HTTP) ;
#   - fichier_refuse   : pour chaque bloc refusé (fichier mono-issue entier,
#     ou un bloc d'un lot multi-issues, §3.13) — un événement par bloc, dans
#     l'ordre de traitement.
# Pour un fichier multi-blocs, watcher_issues_inbox.py émet donc : un
# fichier_recu, puis une suite de creation_issue/fichier_refuse (un par
# bloc, dans l'ordre) — jamais groupés.

def emettre_creation_issue(projet: str, numero: int, titre: str, fichier: str | None = None,
                            labels: list | None = None, timing: dict | None = None) -> None:
    """Diffuse l'événement SSE `creation_issue`. Appelée EN DIRECT (même
    process, pas de HTTP) par `app.issues.envoyer()` juste après une création
    réussie via le formulaire web ; `notifier_creation_issue()` ci-dessous
    l'appelle aussi, depuis la route POST utilisée par
    `scripts/watcher_issues_inbox.py` (process séparé). `fichier` est le nom
    du fichier d'origine dans issues_inbox/, absent (None) pour une création
    par formulaire.

    `labels`/`timing` (issue #634) : tout ce qui est déjà connu localement au
    moment de la création — labels posés, et données de temps (timeout,
    max_essais, backoff, priorite, sans_limite, debut=None, estimation), même
    forme que `app.issues.donnees_temps_creation()`/`/issues-en-attente` —
    pour que le navigateur affiche la ligne avec ses vrais labels et son
    estimation/« en file » dès l'événement, sans aucun appel GitHub
    supplémentaire. Absents (None) → diffusés comme `[]`/`{}` (les deux
    émetteurs actuels les fournissent toujours, mais un futur appelant qui les
    omettrait ne casse pas la sérialisation JSON).

    Depuis l'issue #640, `timing` porte aussi `modele`/`modele_defaut` (modèle
    effectif lu dans le corps via `app.issues.extraire_modele_entete()`, et
    défaut du projet via `app.issues.modele_defaut_projet()` — mêmes
    primitives que `/issues-en-attente` et `/issue`, issue #638) : avant ce
    correctif, ces deux champs n'étaient ajoutés qu'à ces routes, jamais à cet
    événement — le badge « modèle forcé » restait absent d'une issue tout
    juste créée jusqu'à ce que `debut_issue` ou un rechargement complet les
    apporte."""
    _diffuser("creation_issue", {
        "projet": projet, "numero": numero, "titre": titre, "fichier": fichier,
        "labels": labels if labels is not None else [],
        "timing": timing if timing is not None else {},
    })


def notifier_fichier_recu():
    """POST /notifier-fichier-recu (issue #631) — appelé par
    scripts/watcher_issues_inbox.py dès qu'il prend en charge un fichier
    déposé dans issues_inbox/ (avant tout parsing/validation). Corps JSON
    {"fichier": <nom>}. Pousse un événement SSE `fichier_recu`. Pas
    d'authentification, même raison que notifier_fin_issue.

    Validation (issue #962) : `fichier` doit être un simple nom (sans
    séparateur de chemin), de longueur raisonnable."""
    corps = request.get_json(silent=True) or {}
    fichier = corps.get("fichier")
    if not fichier:
        return jsonify(ok=False, erreur="fichier requis"), 400
    if not vn.nom_fichier_valide(fichier):
        return jsonify(ok=False, erreur="nom de fichier invalide"), 400
    _diffuser("fichier_recu", {"fichier": fichier})
    return jsonify(ok=True)


def notifier_creation_issue():
    """POST /notifier-creation-issue (issue #631) — appelé par
    scripts/watcher_issues_inbox.py après chaque création réussie d'une issue
    depuis un fichier d'issues_inbox/ (jamais pour un bloc RELANCE). Corps
    JSON {"projet", "numero", "titre", "fichier", "labels", "timing"} (fichier
    = nom du fichier d'origine ; labels/timing = enrichissement de l'issue
    #634, voir emettre_creation_issue). Pas d'authentification, même raison
    que notifier_fin_issue.

    Validation (issue #962) : `projet` configuré, `numero` entier
    strictement positif, `titre` de longueur bornée, `fichier` (optionnel)
    un simple nom de fichier, `labels`/`timing` de taille bornée — avant
    tout effet (diffusion SSE)."""
    corps = request.get_json(silent=True) or {}
    projet = corps.get("projet")
    numero = corps.get("numero")
    titre = corps.get("titre")
    if not projet or numero is None or not titre:
        return jsonify(ok=False, erreur="projet, numero et titre requis"), 400
    fichier = corps.get("fichier")
    labels = corps.get("labels") if corps.get("labels") is not None else []
    timing = corps.get("timing") if corps.get("timing") is not None else {}
    if not (isinstance(projet, str) and projet_par_nom(projet) is not None
            and vn.numero_valide(numero)
            and vn.texte_valide(titre, vn.MAX_TITRE)
            and (fichier is None or vn.nom_fichier_valide(fichier))
            and vn.liste_labels_valide(labels)
            and vn.timing_valide(timing)):
        return jsonify(ok=False, erreur="entrée invalide"), 400
    emettre_creation_issue(projet, numero, titre, fichier=fichier,
                            labels=labels, timing=timing)
    return jsonify(ok=True)


def notifier_fichier_refuse():
    """POST /notifier-fichier-refuse (issue #631) — appelé par
    scripts/watcher_issues_inbox.py pour chaque bloc refusé (fichier
    mono-issue entier, ou un bloc d'un lot multi-issues). Corps JSON
    {"fichier", "titre", "motif"} (titre absent/null si le bloc n'a même pas
    livré de #Titre: exploitable). Pas d'authentification, même raison que
    notifier_fin_issue.

    Validation (issue #962) : `fichier` un simple nom de fichier, `motif`
    de longueur bornée, `titre` (optionnel) de longueur bornée."""
    corps = request.get_json(silent=True) or {}
    fichier = corps.get("fichier")
    motif = corps.get("motif")
    if not fichier or not motif:
        return jsonify(ok=False, erreur="fichier et motif requis"), 400
    titre = corps.get("titre") or None
    if not (vn.nom_fichier_valide(fichier) and vn.texte_valide(motif, vn.MAX_MOTIF)
            and vn.texte_valide(titre, vn.MAX_TITRE, requis=False)):
        return jsonify(ok=False, erreur="entrée invalide"), 400
    _diffuser("fichier_refuse", {
        "fichier": fichier, "titre": titre, "motif": motif,
    })
    return jsonify(ok=True)


def stream_fin_issue():
    """GET /stream — SSE dédié à l'onglet Résultats (issues #350, #515) :
    un événement `fin_issue` ou `debut_issue` par transition détectée côté
    watcher. Une file dédiée par connexion (plusieurs onglets possibles),
    battement (événement SSE nommé `battement`, corps vide) toutes les
    DELAI_PING s pour maintenir la connexion ET pour que le navigateur
    compte ce battement comme une activité du flux (issue #937 — voir
    static/js/socle/sse.js, gestionnaire 'battement', et
    docs/contexte/interface_rafraichissement.md §3bis). Le try/finally
    couvre la déconnexion du navigateur (GeneratorExit levée dans le
    générateur quand Flask cesse de le consommer), pour toujours retirer la
    file de la liste des abonnés."""
    config = current_app.config   # capturé dans le contexte de requête
    file_attente = queue.Queue()
    abonnes = config.setdefault("FIN_ISSUE_ABONNES", [])
    with _verrou_abonnes:
        abonnes.append(file_attente)

    def generer():
        try:
            while True:
                try:
                    yield file_attente.get(timeout=DELAI_PING)
                except queue.Empty:
                    yield "event: battement\ndata: {}\n\n"
        finally:
            with _verrou_abonnes:
                if file_attente in abonnes:
                    abonnes.remove(file_attente)

    return Response(
        generer(),
        mimetype="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
