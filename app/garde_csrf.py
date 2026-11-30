"""Garde CSRF (contrôle d'origine) + liste d'hôtes acceptés de l'interface
web (issue #961, suite au premier audit de Bridge_Agent — #113 de
Diagnostique_Programme, règle SEC-018).

Un seul crochet before_request, branché dans app.create_app() comme les
crochets de mesure de charge (app/charge_interface.py) : garde_csrf_origine()
pose DEUX contrôles indépendants, sans jeton CSRF dans chaque requête et sans
changement du JavaScript (décision d'Alain) :

  a. Contrôle d'ORIGINE — sur toute requête modifiante (POST/PUT/PATCH/
     DELETE) : si l'en-tête Origin est PRÉSENT et que son hôte (hôte:port,
     insensible à la casse) diffère de l'hôte de la requête, refus (403).
     Origin ABSENT laisse passer — ce sont les scripts et outils en ligne de
     commande (watcher.py, scripts/traitement_fin.py...), dont la protection
     relève d'une issue séparée (garde propre aux routes /notifier-*).
     Origin: null compte comme « présent et différent » (contextes sans
     origine fiable : iframe sandbox, fichier local, extension).

  b. Liste d'HÔTES ACCEPTÉS — sur TOUTE requête, lecture (GET) comprise : le
     rebinding DNS permet aussi de LIRE les réponses, et un site hostile dont
     le nom pointe vers 127.0.0.1 envoie des requêtes dont Origin ET Host
     sont son propre nom (donc identiques) — le contrôle (a) seul les
     laisserait passer. L'hôte de la requête (Host, port compris) doit
     appartenir à la liste DYNAMIQUE du mode réseau courant (_hotes_acceptes
     ci-dessous) : la liste change entre le démarrage de new_issue.py (où le
     tunnel --externe n'est pas encore levé) et la suite du fonctionnement.
     127.0.0.1 et localhost restent acceptés dans les trois modes : les
     scripts de Bridge_Agent appellent toujours http://localhost:<port>,
     quel que soit le mode d'écoute du serveur.

Aucune route n'est exemptée (y compris /login, /heartbeat, /notifier-*) :
ces deux dernières familles ont leur propre garde complémentaire, traitée
dans une issue séparée — elles restent soumises aux deux contrôles ci-dessus.
"""

import socket
from urllib.parse import urlsplit

from flask import current_app, jsonify, request

_METHODES_MODIFIANTES = frozenset({"POST", "PUT", "PATCH", "DELETE"})

_IP_LOCALE_CACHE: str | None = None


def _ip_locale() -> str | None:
    """Adresse IP de cette machine sur le réseau local, déterminée une seule
    fois par connexion UDP factice (aucun paquet n'est réellement envoyé :
    le noyau choisit juste l'interface de sortie pour cette destination,
    technique standard pour obtenir l'adresse de sortie sans dépendance
    externe). None si indéterminable (ex. aucune interface réseau active) —
    dans ce cas, --lan n'accepte que les hôtes locaux (127.0.0.1/localhost)
    en plus du nom de machine s'il est résolvable."""
    global _IP_LOCALE_CACHE
    if _IP_LOCALE_CACHE is None:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            s.connect(("8.8.8.8", 80))
            _IP_LOCALE_CACHE = s.getsockname()[0]
        except OSError:
            _IP_LOCALE_CACHE = ""
        finally:
            s.close()
    return _IP_LOCALE_CACHE or None


def _hotes_acceptes() -> set[str]:
    """Liste dynamique des hôtes (hôte:port, en minuscules) acceptés pour la
    requête COURANTE, relue à chaque appel depuis app.config (posé par
    new_issue.py — PORT, MODE_RESEAU — et par app/tunnel.py — TUNNEL_HOTE,
    connu seulement une fois le tunnel --externe levé) : jamais figée au
    démarrage de l'application."""
    cfg = current_app.config
    port = cfg.get("PORT", 5100)
    hotes = {f"127.0.0.1:{port}", f"localhost:{port}"}

    mode = cfg.get("MODE_RESEAU", "local")
    if mode == "lan":
        ip = _ip_locale()
        if ip:
            hotes.add(f"{ip}:{port}")
        nom_hote = socket.gethostname()
        if nom_hote:
            hotes.add(f"{nom_hote}:{port}")
            hotes.add(f"{nom_hote}.local:{port}")
    elif mode == "externe":
        # Connu seulement une fois le tunnel démarré (demarrer_tunnel(),
        # app/tunnel.py) — avant, seuls les hôtes locaux ci-dessus sont
        # acceptés, relu DYNAMIQUEMENT ici (pas de valeur figée au
        # démarrage, puisque create_app() précède le lancement du tunnel).
        hote_tunnel = cfg.get("TUNNEL_HOTE")
        if hote_tunnel:
            hotes.add(hote_tunnel)

    return {h.lower() for h in hotes}


def _hote_origine(valeur_origin: str) -> str | None:
    """Hôte:port (minuscules) extrait d'un en-tête Origin, ou None pour
    'null' (contextes sans origine fiable — traité comme « différent » par
    l'appelant, jamais comme une absence d'en-tête)."""
    if valeur_origin == "null":
        return None
    return urlsplit(valeur_origin).netloc.lower()


def _refus(message: str):
    return jsonify(succes=False, erreur=message), 403


def garde_csrf_origine():
    """Crochet before_request — voir le docstring du module pour le détail
    des deux contrôles (a. origine, b. liste d'hôtes acceptés). Renvoie une
    réponse 403 JSON pour couper la requête, ou None pour la laisser
    continuer son chemin normal (dispatch Flask habituel)."""
    hote_requete = (request.host or "").lower()

    # b. Liste d'hôtes acceptés — TOUTE requête, lecture (GET) comprise.
    if hote_requete not in _hotes_acceptes():
        return _refus("Hôte non autorisé.")

    # a. Contrôle d'origine (CSRF) — uniquement les requêtes modifiantes.
    if request.method in _METHODES_MODIFIANTES:
        origine = request.headers.get("Origin")
        if origine is not None and _hote_origine(origine) != hote_requete:
            return _refus("Origine refusée (protection CSRF).")

    return None


def enregistrer_garde(app) -> None:
    """Installe garde_csrf_origine() comme crochet before_request sur `app` —
    appelée depuis app.create_app(), avant les crochets de mesure de charge
    (app/charge_interface.py) : une requête refusée ici ne doit déclencher
    aucun des traitements suivants."""
    app.before_request(garde_csrf_origine)


def configurer_reseau(app, mode_reseau: str, port: int) -> None:
    """Pose le mode réseau courant ('local'|'lan'|'externe') et le port
    d'écoute dans app.config, lus dynamiquement par _hotes_acceptes()
    ci-dessus — appelée par new_issue.py une fois les arguments CLI connus
    (après create_app(), qui pose les valeurs par défaut du mode local).
    Pose aussi SESSION_COOKIE_SECURE : True UNIQUEMENT en --externe, où le
    serveur Flask lui-même n'accepte que des connexions HTTPS dès que
    ssl_context est fourni à app.run() (new_issue.py) — aucun accès en HTTP
    simple n'est alors possible sur ce port, donc Secure ne peut pas casser
    de connexion existante. Jamais posé en local ni en --lan (HTTP simple :
    Secure y interdirait tout cookie)."""
    app.config["MODE_RESEAU"] = mode_reseau
    app.config["PORT"] = port
    app.config["SESSION_COOKIE_SECURE"] = (mode_reseau == "externe")
