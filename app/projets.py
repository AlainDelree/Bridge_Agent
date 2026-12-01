"""Fonctions liées aux projets du bridge (un fichier .conf = un projet).

Extraites de new_issue.py à l'étape 3 du refactoring modulaire. Regroupe la
liste des projets, la recherche par nom et l'écriture des clés éditables du
.conf. Le lecteur de config est partagé avec watcher.py, à la racine du projet.
"""

import os
import sys
from pathlib import Path

from flask import jsonify, request

# Racine du projet (dossier parent du package app/) : watcher.py et le dossier
# configs/ y vivent. On l'ajoute au sys.path pour que « from watcher import »
# fonctionne même si ce module est importé isolément.
DOSSIER_SCRIPT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(DOSSIER_SCRIPT))

import etat_configs_legitimes  # noqa: E402
from permissions_conf import ecrire_conf_600  # noqa: E402
from watcher import AGENT_PAR_DEFAUT, AGENTS_CONNUS, Config, charger_config  # noqa: E402


# Source UNIQUE des modèles CCL reconnus (issue #656 — auparavant dupliquée à
# l'identique dans app/issues.py et scripts/watcher_issues_inbox.py, qui
# l'importent désormais d'ici ; définie dans ce module plutôt que dans
# app/issues.py pour éviter un import circulaire, celui-ci important déjà
# projet_par_nom depuis ici). Reprise par la liste §3 du DOC, par la
# validation du champ MODELE d'en-tête (app/issues.py) et par la route
# GET /config/<projet> ci-dessous, pour la liste déroulante MODELE_CCL de
# l'onglet Configuration. Défaut global aligné sur MODELE_CCL_DEFAUT de
# nouveau_projet.py.
MODELES_VALIDES = {"claude-sonnet-5", "claude-opus-4-8", "claude-haiku-4-5", "claude-fable-5"}
MODELE_DEFAUT_GLOBAL = "claude-sonnet-5"


# Clés modifiables via l'interface (les autres : NOM, DEPOT, REP_TRAVAIL,
# PERIMETRE, CMD_BACKUP se changent à la main dans le .conf).
CLES_EDITABLES = {
    "TOPIC_NTFY", "LABEL", "INTERVALLE", "MAX_ESSAIS",
    "TIMEOUT_CLAUDE", "LOG_TAILLE_MAX_MO", "LOG_ARCHIVES",
    "MODELE_CCL", "MOT_DE_PASSE", "FICHIER_CONTEXTE", "COULEUR",
    "DELAI_INACTIVITE_MIN", "MAX_WRITE_PARALLELE", "AGENT",
}


def sauvegarder_conf(nom_projet: str, nouvelles_valeurs: dict) -> tuple[bool, str]:
    """Met à jour les clés éditables du .conf en préservant commentaires et
    structure. Les lignes commentées correspondant à une clé éditée sont
    décommentées au passage. Les clés absentes du fichier sont ajoutées à la fin.

    Enregistre aussi cet enregistrement dans `etat_configs_legitimes` (issue
    #724) : si une issue mode_write tourne en ce moment dans un AUTRE projet,
    le garde-fou #318 de watcher.py ne doit pas annuler cette modification
    volontaire en fin de traitement.

    Droits 600 conservés après réécriture (issue #967) : voir
    permissions_conf.ecrire_conf_600.

    AGENT (issue #771) : contrairement aux autres clés éditables, une valeur
    inconnue n'est PAS écrite — rejetée avant toute écriture disque, avec le
    même message d'erreur que charger_config() au démarrage. watcher.py
    refuse de démarrer sur un AGENT qu'il ne connaît pas (AGENTS_CONNUS) ; le
    laisser passer ici rendrait le projet inutilisable jusqu'à correction
    manuelle du .conf."""
    chemin = DOSSIER_SCRIPT / "configs" / f"{nom_projet}.conf"
    if not chemin.exists():
        return False, f"Fichier introuvable : {chemin.name}"

    a_ecrire = {k.upper(): v for k, v in nouvelles_valeurs.items()
                if k.upper() in CLES_EDITABLES}

    if "AGENT" in a_ecrire:
        agent = str(a_ecrire["AGENT"]).strip().lower()
        if agent and agent not in AGENTS_CONNUS:
            return False, (
                f"Agent inconnu : « {a_ecrire['AGENT']} » "
                f"(valeurs supportées : {', '.join(sorted(AGENTS_CONNUS))})."
            )
        a_ecrire["AGENT"] = agent

    lignes          = chemin.read_text(encoding="utf-8").splitlines()
    nouvelles_lignes = []
    mises_a_jour    = set()

    for ligne in lignes:
        stripped = ligne.strip()
        # Ligne commentée : on regarde si elle cache une clé éditable.
        if stripped.startswith("#"):
            reste = stripped[1:].strip()
            cle, sep, _ = reste.partition("=")
            cle_norm = cle.strip().upper()
            if sep and cle_norm in a_ecrire:
                nouvelles_lignes.append(f"{cle.strip()} = {a_ecrire[cle_norm]}")
                mises_a_jour.add(cle_norm)
                continue
        elif stripped:
            cle, sep, _ = ligne.partition("=")
            cle_norm = cle.strip().upper()
            if sep and cle_norm in a_ecrire:
                nouvelles_lignes.append(f"{cle.strip()} = {a_ecrire[cle_norm]}")
                mises_a_jour.add(cle_norm)
                continue
        nouvelles_lignes.append(ligne)

    # Clés absentes du fichier → on les ajoute à la fin.
    manquantes = set(a_ecrire.keys()) - mises_a_jour
    if manquantes:
        nouvelles_lignes.append("")
        for cle in sorted(manquantes):
            nouvelles_lignes.append(f"{cle} = {a_ecrire[cle]}")

    ecrire_conf_600(chemin, "\n".join(nouvelles_lignes) + "\n")
    etat_configs_legitimes.enregistrer(chemin.name)
    return True, "Configuration enregistrée."


def lister_projets() -> list[Config]:
    """Retourne la liste des projets disponibles (un .conf = un projet).

    charger_config() ne sort (SystemExit) que si un champ REQUIS manque ou qu'un
    entier est mal formé — il ne vérifie JAMAIS que REP_TRAVAIL pointe vers un
    dossier existant. Un projet à périmètre dynamique (PERIMETRE_DYNAMIQUE = true,
    issue #125), dont le REP_TRAVAIL n'est qu'un placeholder remplacé à
    l'exécution par le REPO_CIBLE de l'issue, est donc chargé normalement et ne
    tombe pas à tort dans le `except SystemExit` ci-dessous (réservé aux configs
    réellement invalides)."""
    projets = []
    for chemin in sorted(DOSSIER_SCRIPT.glob("configs/*.conf")):
        try:
            projets.append(charger_config(chemin))
        except SystemExit:
            pass  # config incomplète ou invalide — ignorée silencieusement
    return projets


def projet_par_nom(nom: str) -> Config | None:
    return next((p for p in lister_projets() if p.nom == nom), None)


def projet_par_depot(depot: str) -> Config | None:
    """Retrouve le projet dont le champ DEPOT du .conf correspond EXACTEMENT
    (issue #323) — jamais déduit du nom projet ni du basename de REP_TRAVAIL,
    qui peuvent diverger du dépôt GitHub (ex. projet « echecs », dépôt
    <compte-github>/AlChess, REP_TRAVAIL ~/NicLink : trois chaînes
    distinctes)."""
    depot = (depot or "").strip()
    return next((p for p in lister_projets() if p.depot == depot), None)


# ─── Routes Flask : consultation/écriture du .conf d'un projet ─────────────────

def get_config(nom_projet):
    """Retourne les valeurs actuelles du .conf, relues depuis le disque à
    chaque appel (via charger_config) plutôt que depuis l'objet Config en
    mémoire. Ainsi l'onglet Configuration reflète toujours l'état réel du
    fichier, même s'il a été modifié à la main après le démarrage.

    agents_valides (issue #771) vient de watcher.AGENTS_CONNUS — SOURCE
    UNIQUE des agents d'exécution réellement reconnus par le watcher, jamais
    dupliquée en dur ici ni côté frontend : un agent ajouté plus tard à
    AGENTS_CONNUS apparaît dans la liste déroulante sans y retoucher.
    cfg.agent est toujours l'une de ces valeurs (charger_config rejette tout
    AGENT inconnu au chargement), donc toujours sélectionnable."""
    chemin = DOSSIER_SCRIPT / "configs" / f"{nom_projet}.conf"
    if not chemin.exists():
        return jsonify(erreur="Projet introuvable."), 404
    try:
        cfg = charger_config(chemin)
    except SystemExit as e:
        # charger_config quitte (sys.exit) si un champ requis manque ou
        # qu'un entier est mal formé : on le rattrape pour ne pas tuer
        # le serveur et renvoyer une erreur exploitable côté onglet.
        return jsonify(erreur=f"Config invalide : {e}"), 400
    return jsonify(
        nom            = cfg.nom,
        depot          = cfg.depot,
        rep_travail    = str(cfg.rep_travail),
        perimetre      = cfg.perimetre,
        cmd_backup     = cfg.cmd_backup,
        topic_ntfy     = cfg.topic_ntfy,
        label          = cfg.label,
        intervalle     = cfg.intervalle,
        max_essais     = cfg.max_essais,
        timeout_claude = cfg.timeout_claude,
        fichier_contexte = cfg.fichier_contexte,
        log_taille_max_mo = cfg.log_taille_max_mo,
        log_archives   = cfg.log_archives,
        modele_ccl     = cfg.modele_ccl,
        modeles_valides = sorted(MODELES_VALIDES),
        modele_defaut_global = MODELE_DEFAUT_GLOBAL,
        agent          = cfg.agent,
        agents_valides = sorted(AGENTS_CONNUS),
        agent_defaut_global = AGENT_PAR_DEFAUT,
        couleur        = cfg.couleur,
        delai_inactivite_min = cfg.delai_inactivite_min,
        max_write_parallele = cfg.max_write_parallele,
        # Périmètre dynamique (issue #125, exposé ici pour le formulaire web
        # issue #829) : pilote l'affichage du champ obligatoire « Dépôt
        # cible » de l'onglet Nouvelle issue — cfg.perimetre_dynamique est lu
        # tel quel depuis le .conf (PERIMETRE_DYNAMIQUE), jamais recalculé ici.
        perimetre_dynamique = cfg.perimetre_dynamique,
    )


def post_config(nom_projet):
    """Enregistre les clés éditables dans le .conf."""
    data = request.json or {}
    ok, msg = sauvegarder_conf(nom_projet, data)
    return jsonify(succes=ok, message=msg)
