"""Validation des entrées des routes `/notifier-*` (issue #962, suite au
premier audit de Bridge_Agent — #113 de Diagnostique_Programme, règle
SEC-029 §validation) — appliquée PAR ROUTE, avant tout effet (écriture
disque, diffusion SSE), en complément de la garde commune
(`app/garde_notifier.py`, qui ne couvre que l'authentification et la taille
globale du corps).

Fonctions pures, sans état ni accès disque. La validation de
projet/dépôt (contre la liste des projets RÉELLEMENT configurés) reste
dans chaque module de route, qui importe directement
`projet_par_nom`/`projet_par_depot` de `app.projets` (même convention que
le reste de `app/`, ex. `app/notifications_poller.py` déjà) plutôt que de
passer par un intermédiaire ici — ça garde patchables, dans les tests, les
seuls symboles que chaque module utilise réellement."""

import json

MAX_TITRE = 500
MAX_MOTIF = 500
MAX_NOM_FICHIER = 255
MAX_LISTE_LABELS = 50
MAX_LONGUEUR_LABEL = 100
MAX_TIMING_JSON_OCTETS = 2000


def numero_valide(numero) -> bool:
    """Entier strictement positif — exclut explicitement les booléens
    (`isinstance(True, int)` vaut True en Python)."""
    return isinstance(numero, int) and not isinstance(numero, bool) and numero > 0


def nom_fichier_valide(nom) -> bool:
    """Un simple nom de fichier : ni séparateur de chemin ('/', '\\'), ni
    '.'/'..', longueur raisonnable."""
    return (isinstance(nom, str) and nom not in ("", ".", "..")
            and len(nom) <= MAX_NOM_FICHIER
            and "/" not in nom and "\\" not in nom)


def texte_valide(texte, max_len: int, requis: bool = True) -> bool:
    """Chaîne de longueur bornée. `requis=False` accepte aussi None/absent
    (champs optionnels, ex. le `titre` de `notifier_fichier_refuse`)."""
    if texte is None:
        return not requis
    return isinstance(texte, str) and len(texte) <= max_len


def liste_labels_valide(valeur) -> bool:
    """Liste de chaînes, taille et longueur par élément bornées."""
    return (isinstance(valeur, list) and len(valeur) <= MAX_LISTE_LABELS
            and all(isinstance(x, str) and len(x) <= MAX_LONGUEUR_LABEL for x in valeur))


def timing_valide(valeur) -> bool:
    """Dict JSON-sérialisable de taille bornée (issue #634 — timeout,
    max_essais, backoff, priorite, sans_limite, debut, estimation,
    modele...)."""
    if not isinstance(valeur, dict):
        return False
    try:
        return len(json.dumps(valeur)) <= MAX_TIMING_JSON_OCTETS
    except (TypeError, ValueError):
        return False
