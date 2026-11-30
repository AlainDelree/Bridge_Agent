"""Package application du bridge inter-agents.

Fabrique create_app() : instancie Flask et pose l'état partagé dans app.config
(lu à la requête, jamais figé à l'import). Voir app/etat.py pour les accesseurs.
"""

import os
from datetime import timedelta
from pathlib import Path

from flask import Flask

# Racine du projet (dossier parent du package app/). Les gabarits et fichiers
# statiques (extraits à l'étape 1 du refactoring) vivent à la racine, pas dans
# app/ : on pointe Flask explicitement vers ces dossiers.
RACINE = Path(__file__).resolve().parent.parent

# Fichier de persistance de SECRET_KEY (gitignoré, cf. .gitignore) — issue #676 :
# une clé régénérée à chaque lancement de new_issue.py invalidait tous les
# cookies de session existants à chaque redémarrage.
FICHIER_SECRET_KEY = RACINE / "configs" / "secret_key.bin"


def _cle_secrete_persistante() -> bytes:
    """Relit la clé de signature des cookies de session dans configs/secret_key.bin
    si elle existe déjà, sinon la génère une seule fois et l'y écrit (permissions
    restreintes au propriétaire). Une clé stable entre redémarrages permet aux
    sessions de survivre aux relances fréquentes de l'interface (issue #676)."""
    if FICHIER_SECRET_KEY.exists():
        return FICHIER_SECRET_KEY.read_bytes()
    FICHIER_SECRET_KEY.parent.mkdir(parents=True, exist_ok=True)
    cle = os.urandom(32)
    FICHIER_SECRET_KEY.write_bytes(cle)
    os.chmod(FICHIER_SECRET_KEY, 0o600)
    return cle


def create_app() -> Flask:
    """Instancie l'application Flask, initialise l'état partagé et enregistre
    toutes les routes. Retourne l'application complètement configurée.

    L'état partagé mutable est stocké dans app.config et lu à la requête via
    app/etat.py — jamais figé à l'import sous forme de variable globale de
    module. Les routes sont enregistrées via app.add_url_rule() ci-dessous :
    les décorateurs @login_requis sont appliqués aux routes protégées.
    """
    app = Flask(
        __name__,
        template_folder=str(RACINE / "templates"),
        static_folder=str(RACINE / "static"),
    )

    # Clé de signature des cookies de session persistée dans configs/secret_key.bin
    # (gitignoré) : stable entre redémarrages de new_issue.py, jamais figée dans le
    # code source — un cookie session['authentifie'] ne peut donc pas être forgé à
    # partir du dépôt (issue #676).
    app.config["SECRET_KEY"] = _cle_secrete_persistante()
    # Session valable 30 jours au maximum (posée session.permanent = True à
    # l'authentification, app/auth.py login_post()) : compromis entre la
    # friction de reconnexion en mode --externe et l'exposition réseau réelle
    # de ce mode (issue #676).
    app.config["PERMANENT_SESSION_LIFETIME"] = timedelta(days=30)
    # Cookie de session SameSite=Lax (issue #961, suite au premier audit de
    # Bridge_Agent, règle SEC-018) : un site tiers ne peut plus faire porter
    # le cookie de session par une requête modifiante qu'il déclenche (POST
    # notamment) ; une navigation normale (clic sur un lien, saisie d'URL)
    # continue de l'envoyer, comme avant. HttpOnly est déjà actif par défaut
    # dans Flask (non modifié ici, juste confirmé par le rapport de
    # clôture). SESSION_COOKIE_SECURE reste à son défaut (False, valable en
    # local/--lan, HTTP simple) : posé à True uniquement en --externe par
    # app.garde_csrf.configurer_reseau(), appelée par new_issue.py une fois
    # le mode CLI connu (après create_app()).
    app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
    # Port d'écoute et mode réseau par défaut (mode local) — new_issue.py
    # les met à jour via app.garde_csrf.configurer_reseau() une fois les
    # arguments CLI connus ; lus dynamiquement à chaque requête par
    # app.garde_csrf._hotes_acceptes(), jamais figés ici pour de bon.
    app.config["PORT"] = 5100
    app.config["MODE_RESEAU"] = "local"

    # État partagé (anciennes variables globales de new_issue.py).
    app.config["ACCES_RESEAU"]   = False   # login exigé dès que l'écoute dépasse 127.0.0.1 (--lan/--externe, issue #831)
    app.config["MOT_DE_PASSE"]   = ""      # hash sha256 chargé au démarrage
    app.config["ARRET_DEMANDE"]  = False   # positionné par un signal / le bouton Quitter
    app.config["LAST_HEARTBEAT"] = 0.0     # horodatage du dernier heartbeat reçu
    app.config["HEARTBEAT_RECU"] = False   # aucune surveillance tant qu'aucun heartbeat
    app.config["SSE_CONNEXIONS_ACTIVES"] = 0     # nb de connexions /events ouvertes (issue #157)
    app.config["LAST_SSE_ACTIVITE"]      = 0.0   # horodatage de la dernière activité SSE (issue #157)
    app.config["SSE_DEJA_VU"]            = False # au moins une connexion SSE a-t-elle eu lieu (issue #157)
    app.config["PROC_TUNNEL"]    = None    # processus cloudflared (mode --externe)
    app.config["FIN_ISSUE_ABONNES"] = []   # files SSE actives /stream, une par onglet Résultats (issue #350)
    app.config["MAJ_AUTO_DEPOT"] = None    # résultat affichable de la mise à jour auto du dépôt au démarrage (issue #868)

    # Garde CSRF (contrôle d'origine) + liste d'hôtes acceptés (issue #961) :
    # avant tout autre crochet — une requête refusée ici ne doit déclencher
    # aucun des traitements suivants (mesure de charge comprise).
    from app.garde_csrf import enregistrer_garde
    enregistrer_garde(app)

    # Garde commune des routes /notifier-* (issue #962, suite au premier
    # audit de Bridge_Agent, règles SEC-015/SEC-029) : secret partagé,
    # propre à cette machine — créé automatiquement (droits 600, création
    # exclusive) s'il est absent, jamais committé (voir .gitignore et
    # app/secret_notifications.py). Indépendante de la garde CSRF
    # ci-dessus, posée en plus (pas à la place).
    from app.secret_notifications import assurer_secret_notifications
    assurer_secret_notifications()
    from app.garde_notifier import enregistrer_garde_notifier
    enregistrer_garde_notifier(app)

    # Versionnage des fichiers statiques (cache-busting) : url_statique() et
    # importmap_socle() disponibles dans les gabarits (issue #625, étape 1).
    from app.statique import enregistrer_aides_statiques
    enregistrer_aides_statiques(app)

    # Mesure continue de la charge de l'interface (issue #835 point 3) :
    # crochets before_request/after_request légers, compteurs protégés par un
    # verrou. Le thread d'échantillonnage lui-même N'EST PAS démarré ici
    # (voir app/charge_interface.py) — explicitement par new_issue.py.
    from app.charge_interface import enregistrer_hooks as _enregistrer_hooks_charge
    _enregistrer_hooks_charge(app)

    _enregistrer_routes(app)
    return app


def _enregistrer_routes(app: Flask) -> None:
    """Importe les modules de routes et les enregistre sur l'application.

    Les imports sont différés ici (plutôt qu'en tête de module) pour éviter les
    imports circulaires : ces modules font « from app import etat / create_app »,
    ce qui ne fonctionne qu'une fois le package app initialisé.
    """
    from app.auth import login_requis, login, login_post, logout
    from app.projets import get_config, post_config
    from app.nouveau_projet import verifier_nouveau_projet, creer_nouveau_projet
    from app.supprimer_projet import verifier_supprimer_projet, executer_supprimer_projet
    from app.projet_ccw import (etat_cle_publique, rafraichir_cle_publique,
                                bootstrap_projet_ccw)
    from app.watchers import (watchers, lancer_watcher,
                              arreter_watcher_route, statut, issues_en_cours,
                              purger_issues_a_relancer_route)
    from app.issues import (apercu, envoyer, issues_liste, issue_detail,
                            diff_commit, inventaire_commit, issues_en_attente,
                            annuler_issue, fermer_issue, joindre_image,
                            recherche_issues, modifier_label_notif)
    from app.templates import (templates_liste, templates_sauvegarder,
                               templates_supprimer)
    from app.audit import audit_lire, audit_importer, audit_supprimer
    from app.journal import journal
    from app.ccw import (ccw_projets,
                         ccw_ajouter_projet, ccw_finaliser_projet,
                         ccw_redemarrer_projet, ccw_demarrer_projet,
                         ccw_arreter_projet, ccw_nettoyer_verrous)
    from app.interruption import route_interrompre, route_relancer, route_demander_interruption
    from app.avancement import avancement_issue
    from app.cycle_vie import heartbeat, events, quitter
    from app.fin_issue import (notifier_fin_issue, notifier_debut_issue, stream_fin_issue,
                               notifier_fichier_recu, notifier_creation_issue, notifier_fichier_refuse)
    from app.notifications_poller import route_surveiller_issue
    from app.issues_inbox import (etat_inbox, demarrer_watcher_inbox_route,
                                  arreter_watcher_inbox_route,
                                  issues_attente_liste, issues_attente_lancer,
                                  issues_attente_supprimer, issues_attente_deplacer,
                                  relancer_avec_consigne)
    from app.son import get_son_actif, post_son_actif, tester_son
    from app.son_issue import get_son_issue, post_son_issue, get_sons_projet
    from app.rate_limit import rate_limit
    from app.cases_cochees import (lire_cases, cocher_case, decocher_case,
                                   importer_cases_route, notifier_case_decochee)
    from app.github_status import route_statut_github
    from app.vibe_modele import (etat_vibe_modele, activer_vibe_modele,
                                 ajouter_vibe_modele, retirer_vibe_modele)
    from app.charge_interface import route_resume_precharge, route_reouverture_stream, route_rendu_differe
    from app.diagnostic_copie import route_diagnostic_copie
    from app.vues import index

    app.add_url_rule("/login", "login", login, methods=["GET"])
    app.add_url_rule("/login", "login_post", login_post, methods=["POST"])
    app.add_url_rule("/logout", "logout", logout)
    app.add_url_rule("/", "index", login_requis(index))
    app.add_url_rule("/apercu", "apercu", login_requis(apercu), methods=["POST"])
    app.add_url_rule("/envoyer", "envoyer", login_requis(envoyer), methods=["POST"])
    app.add_url_rule("/joindre-image", "joindre_image", login_requis(joindre_image), methods=["POST"])
    # ─── Bibliothèque de templates d'issues récurrentes (issue #284) ──────────
    app.add_url_rule("/templates/<nom_projet>", "templates_liste", login_requis(templates_liste), methods=["GET"])
    app.add_url_rule("/templates", "templates_sauvegarder", login_requis(templates_sauvegarder), methods=["POST"])
    app.add_url_rule("/templates/<nom_projet>/<template_id>", "templates_supprimer", login_requis(templates_supprimer), methods=["DELETE"])
    # ─── Template d'audit par projet + « Préparer l'audit » (issue #848) ──────
    app.add_url_rule("/audit/<nom_projet>", "audit_lire", login_requis(audit_lire), methods=["GET"])
    app.add_url_rule("/audit/<nom_projet>/importer", "audit_importer", login_requis(audit_importer), methods=["POST"])
    app.add_url_rule("/audit/<nom_projet>", "audit_supprimer", login_requis(audit_supprimer), methods=["DELETE"])
    app.add_url_rule("/journal/<nom_projet>", "journal", login_requis(journal))
    app.add_url_rule("/issues-liste/<nom_projet>", "issues_liste", login_requis(issues_liste))
    app.add_url_rule("/recherche-issues/<nom_projet>", "recherche_issues", login_requis(recherche_issues))
    app.add_url_rule("/issue/<nom_projet>/<numero>", "issue_detail", login_requis(issue_detail))
    app.add_url_rule("/diff/<nom_projet>/<hash_commit>", "diff_commit", login_requis(diff_commit))
    app.add_url_rule("/inventaire-commit/<nom_projet>/<hash_commit>", "inventaire_commit", login_requis(inventaire_commit))
    app.add_url_rule("/issues-en-attente/<nom_projet>", "issues_en_attente", login_requis(issues_en_attente))
    app.add_url_rule("/annuler-issue/<nom_projet>/<numero>", "annuler_issue", login_requis(annuler_issue), methods=["POST"])
    app.add_url_rule("/fermer-issue/<nom_projet>/<numero>", "fermer_issue", login_requis(fermer_issue), methods=["POST"])
    app.add_url_rule("/modifier-label-notif", "modifier_label_notif", login_requis(modifier_label_notif), methods=["POST"])
    app.add_url_rule("/config/<nom_projet>", "get_config", login_requis(get_config), methods=["GET"])
    app.add_url_rule("/config/<nom_projet>", "post_config", login_requis(post_config), methods=["POST"])
    app.add_url_rule("/nouveau-projet/verifier", "verifier_nouveau_projet", login_requis(verifier_nouveau_projet), methods=["GET"])
    app.add_url_rule("/nouveau-projet", "creer_nouveau_projet", login_requis(creer_nouveau_projet), methods=["POST"])
    # ─── Suppression de projet, côté CCL/local (issue #587) — symétrique à
    # /nouveau-projet ci-dessus ; hors scope volontaire : dépôt GitHub + CCW.
    app.add_url_rule("/supprimer-projet/verifier/<nom_projet>", "verifier_supprimer_projet", login_requis(verifier_supprimer_projet), methods=["GET"])
    app.add_url_rule("/supprimer-projet", "executer_supprimer_projet", login_requis(executer_supprimer_projet), methods=["POST"])
    # ─── Case « Projet CCW » (issue #559, 3/3) : chiffrement + 2 issues croisées ─
    app.add_url_rule("/projet-ccw/cle-publique/etat", "etat_cle_publique", login_requis(etat_cle_publique), methods=["GET"])
    app.add_url_rule("/projet-ccw/rafraichir-cle", "rafraichir_cle_publique", login_requis(rafraichir_cle_publique), methods=["POST"])
    app.add_url_rule("/projet-ccw/bootstrap", "bootstrap_projet_ccw", login_requis(bootstrap_projet_ccw), methods=["POST"])
    app.add_url_rule("/watchers", "watchers", login_requis(watchers))
    app.add_url_rule("/lancer-watcher", "lancer_watcher", login_requis(lancer_watcher), methods=["POST"])
    app.add_url_rule("/arreter-watcher", "arreter_watcher_route", login_requis(arreter_watcher_route), methods=["POST"])
    app.add_url_rule("/statut/<nom_projet>", "statut", login_requis(statut))
    # ─── Issues réellement en cours d'UN projet, d'après les verrous (issue
    # #947, prépare la fenêtre de fermeture propre de #939) — paramètre de
    # requête optionnel ?exclure=<numero> pour obtenir « les autres ».
    app.add_url_rule("/issues-en-cours/<nom_projet>", "issues_en_cours", login_requis(issues_en_cours))
    # ─── Séquence « redémarrer le watcher avec relance automatique » (issue
    # #954) : mémorisation/purge de la liste des issues à relancer, voir
    # app/watchers.py — lancer_watcher ci-dessus accepte déjà issues_a_relancer.
    app.add_url_rule("/purger-issues-a-relancer", "purger_issues_a_relancer_route",
                     login_requis(purger_issues_a_relancer_route), methods=["POST"])
    # ─── Onglet CCW (issue #174, SSH depuis #447) : pilotage du PC fixe Windows et de ses projets ─
    app.add_url_rule("/ccw/projets", "ccw_projets", login_requis(ccw_projets), methods=["GET"])
    app.add_url_rule("/ccw/ajouter-projet", "ccw_ajouter_projet", login_requis(ccw_ajouter_projet), methods=["POST"])
    app.add_url_rule("/ccw/finaliser-projet", "ccw_finaliser_projet", login_requis(ccw_finaliser_projet), methods=["POST"])
    app.add_url_rule("/ccw/redemarrer-projet", "ccw_redemarrer_projet", login_requis(ccw_redemarrer_projet), methods=["POST"])
    app.add_url_rule("/ccw/demarrer-projet", "ccw_demarrer_projet", login_requis(ccw_demarrer_projet), methods=["POST"])
    app.add_url_rule("/ccw/arreter-projet", "ccw_arreter_projet", login_requis(ccw_arreter_projet), methods=["POST"])
    # Nettoyage des verrous CCW orphelins (issue #431, prévu par #378).
    app.add_url_rule("/ccw/nettoyer-verrous", "ccw_nettoyer_verrous", login_requis(ccw_nettoyer_verrous), methods=["POST"])
    # ─── Interruption ciblée d'une issue en cours (issue #323, suite #320) ────
    app.add_url_rule("/interrompre", "route_interrompre", login_requis(route_interrompre), methods=["POST"])
    app.add_url_rule("/relancer-issue", "route_relancer", login_requis(route_relancer), methods=["POST"])
    app.add_url_rule("/demander-interruption-issue", "route_demander_interruption",
                     login_requis(route_demander_interruption), methods=["POST"])
    # ─── Avancement d'une issue en cours (issue #887) : commits + fichiers du
    # worktree dédié, strictement en lecture ────────────────────────────────
    app.add_url_rule("/avancement/<nom_projet>/<numero>", "avancement_issue", login_requis(avancement_issue), methods=["GET"])
    # /heartbeat (issue #962) : sous login_requis comme le reste de
    # l'interface — vérifié dans le code (pas seulement supposé) : il n'est
    # appelé que par static/js/app.js (chargé par la page principale,
    # elle-même derrière login_requis) et jamais par templates/login.html.
    # PAS la garde du secret (app/garde_notifier.py) : le navigateur ne peut
    # pas la porter, ce n'est pas un script local.
    app.add_url_rule("/heartbeat", "heartbeat", login_requis(heartbeat), methods=["POST"])
    app.add_url_rule("/events", "events", login_requis(events))
    app.add_url_rule("/quitter", "quitter", login_requis(quitter), methods=["POST"])
    # ─── SSE de début/fin d'issue (issues #350, #515) : rafraîchissement quasi
    # instantané de l'onglet Résultats, déclenché par scripts/traitement_fin.py
    # (fin) et watcher.py::notifier_debut_sse (début, ACK). Ces deux routes
    # sont appelées par un script/process local (pas par un navigateur) : pas
    # de login_requis, comme /heartbeat.
    app.add_url_rule("/notifier-fin-issue", "notifier_fin_issue", notifier_fin_issue, methods=["POST"])
    app.add_url_rule("/notifier-debut-issue", "notifier_debut_issue", notifier_debut_issue, methods=["POST"])
    app.add_url_rule("/stream", "stream_fin_issue", login_requis(stream_fin_issue))
    # ─── Événements issues_inbox/ (issue #631, backend seul) : même famille
    # que les deux routes ci-dessus (script local, pas de login_requis).
    app.add_url_rule("/notifier-fichier-recu", "notifier_fichier_recu", notifier_fichier_recu, methods=["POST"])
    app.add_url_rule("/notifier-creation-issue", "notifier_creation_issue", notifier_creation_issue, methods=["POST"])
    app.add_url_rule("/notifier-fichier-refuse", "notifier_fichier_refuse", notifier_fichier_refuse, methods=["POST"])
    # ─── Décoche automatique après une RELANCE réussie (issue #720) : même
    # famille que les trois routes ci-dessus (script local, pas de login_requis).
    app.add_url_rule("/notifier-case-decochee", "notifier_case_decochee", notifier_case_decochee, methods=["POST"])
    # ─── Liste des issues surveillées par le poller de notifications (issue
    # #624) : ajout en direct depuis scripts/watcher_issues_inbox.py (process
    # séparé, ne peut pas muter app.notifications_poller._ISSUES_SURVEILLEES
    # directement) — même famille que les deux routes ci-dessus (script local,
    # pas de login_requis).
    app.add_url_rule("/notifier-issue-a-surveiller", "route_surveiller_issue", route_surveiller_issue, methods=["POST"])
    # ─── Onglet « Résultats inbox » (issue #483) : état du watcher_issues_inbox ─
    app.add_url_rule("/issues-inbox/etat", "etat_inbox", login_requis(etat_inbox))
    # ─── Pilotage du watcher spool depuis #pl-zone-extras (issue #485) ────────
    app.add_url_rule("/issues-inbox/demarrer-watcher", "demarrer_watcher_inbox_route", login_requis(demarrer_watcher_inbox_route), methods=["POST"])
    app.add_url_rule("/issues-inbox/arreter-watcher", "arreter_watcher_inbox_route", login_requis(arreter_watcher_inbox_route), methods=["POST"])
    # ─── Issues en attente — champ ATTENTE (issue #713) ────────────────────
    app.add_url_rule("/issues-attente", "issues_attente_liste", login_requis(issues_attente_liste), methods=["GET"])
    app.add_url_rule("/issues-attente/lancer", "issues_attente_lancer", login_requis(issues_attente_lancer), methods=["POST"])
    app.add_url_rule("/issues-attente/supprimer", "issues_attente_supprimer", login_requis(issues_attente_supprimer), methods=["POST"])
    app.add_url_rule("/issues-attente/deplacer", "issues_attente_deplacer", login_requis(issues_attente_deplacer), methods=["POST"])
    # ─── Relance avec consigne corrigée, depuis le bouton ⛔ Interrompre
    # (champ RELANCE d'issues_inbox/, §3.14 BRIDGE_AGENT_DOC.md — issue #896) ─
    app.add_url_rule("/issues-inbox/relancer-avec-consigne", "relancer_avec_consigne", login_requis(relancer_avec_consigne), methods=["POST"])
    # ─── Interrupteur global plat/cloche du bip (issue #527) — la tonalité par
    # projet (issue #526, /tester-bip/<nom_projet>) a été abandonnée et
    # retirée à l'issue #643 ────────────────────────────────────────────────
    app.add_url_rule("/son-actif", "get_son_actif", login_requis(get_son_actif), methods=["GET"])
    app.add_url_rule("/son-actif", "post_son_actif", login_requis(post_son_actif), methods=["POST"])
    app.add_url_rule("/tester-son", "tester_son", login_requis(tester_son), methods=["POST"])
    # ─── Choix du son PAR ISSUE (issue #630), backend seul — pas encore de
    # bouton dans l'interface (prévu #7b/#8). Sans choix propre, l'issue suit
    # l'interrupteur global ci-dessus.
    app.add_url_rule("/son-issue/<nom_projet>/<numero>", "get_son_issue", login_requis(get_son_issue), methods=["GET"])
    app.add_url_rule("/son-issue/<nom_projet>/<numero>", "post_son_issue", login_requis(post_son_issue), methods=["POST"])
    app.add_url_rule("/son-issue/<nom_projet>", "get_sons_projet", login_requis(get_sons_projet), methods=["GET"])
    # ─── Indicateur de rate limit GitHub GraphQL, bandeau supérieur (issue #607) ─
    app.add_url_rule("/rate-limit", "rate_limit", login_requis(rate_limit), methods=["GET"])
    # ─── État serveur des cases « traité/lu » de l'onglet Résultats, backend
    # seul (issue #629, étape 5a) : aucun front ne les appelle encore.
    app.add_url_rule("/cases-cochees/importer", "importer_cases_route", login_requis(importer_cases_route), methods=["POST"])
    app.add_url_rule("/cases-cochees/<nom_projet>", "lire_cases", login_requis(lire_cases), methods=["GET"])
    app.add_url_rule("/cases-cochees/<nom_projet>/<int:numero>", "cocher_case", login_requis(cocher_case), methods=["POST"])
    app.add_url_rule("/cases-cochees/<nom_projet>/<int:numero>", "decocher_case", login_requis(decocher_case), methods=["DELETE"])
    # ─── Alerte explicite de panne GitHub (issue #732) : statut courant
    # (incident/ok/injoignable, cache serveur ~60s) + épisode de panne en
    # cours, interrogé par le JS après un échec gh classé « panne probable ».
    app.add_url_rule("/github-statut", "route_statut_github", login_requis(route_statut_github), methods=["GET"])
    # ─── Modèle de l'agent Vibe (issue #766) : réglage de compte, PAS un
    # `.conf` de projet — s'applique à tous les projets utilisant cet agent,
    # d'où l'absence de <nom_projet> (même famille que /son-actif).
    app.add_url_rule("/vibe-modele/etat", "etat_vibe_modele", login_requis(etat_vibe_modele), methods=["GET"])
    app.add_url_rule("/vibe-modele/activer", "activer_vibe_modele", login_requis(activer_vibe_modele), methods=["POST"])
    app.add_url_rule("/vibe-modele/ajouter", "ajouter_vibe_modele", login_requis(ajouter_vibe_modele), methods=["POST"])
    app.add_url_rule("/vibe-modele/retirer", "retirer_vibe_modele", login_requis(retirer_vibe_modele), methods=["POST"])
    # ─── Mesure de charge de l'interface, résumé envoyé par la page (issue
    # #835 point 4) : à la fin de chaque série de préparations de la précharge
    # (file vide) — mêmes règles de connexion que le reste de l'interface.
    app.add_url_rule("/mesure-precharge", "route_resume_precharge", login_requis(route_resume_precharge), methods=["POST"])
    # ─── Journal de diagnostic de la surveillance du flux /stream (issue
    # #937 point 4) : une ligne à chaque réouverture décidée par
    # static/js/veille.js (ancienneté du dernier message au moment de la
    # décision) — mêmes règles de connexion que le reste de l'interface.
    app.add_url_rule("/journal-reouverture-stream", "route_reouverture_stream", login_requis(route_reouverture_stream), methods=["POST"])
    # ─── Journal de diagnostic du report de rendu par la garde du focus
    # (issues #878/#940) : une ligne à chaque rendu différé puis exécuté
    # (type de rendu, durée réelle du report) — mêmes règles de connexion que
    # le reste de l'interface.
    app.add_url_rule("/journal-rendu-differe", "route_rendu_differe", login_requis(route_rendu_differe), methods=["POST"])
    # ─── Journal de diagnostic de la copie presse-papier (issue #878), envoyé
    # par la page à chaque clic sur une case de copie — DÉSACTIVÉ par défaut
    # (voir identite.diagnostic_copie()/DIAGNOSTIC_COPIE de identite_locale.conf),
    # n'écrit rien sur le disque tant que ce réglage n'est pas activé.
    app.add_url_rule("/diagnostic-copie", "route_diagnostic_copie", login_requis(route_diagnostic_copie), methods=["POST"])
