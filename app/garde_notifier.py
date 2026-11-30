"""Garde commune des sept routes `/notifier-*` (issue #962, suite au premier
audit de Bridge_Agent — #113 de Diagnostique_Programme, règles SEC-015
« authentification exigée dès que la surface exposée peut écrire » et
SEC-029 « garde couvrant tous les chemins »).

Ces routes (`/notifier-fin-issue`, `/notifier-debut-issue`,
`/notifier-fichier-recu`, `/notifier-creation-issue`,
`/notifier-fichier-refuse`, `/notifier-case-decochee`,
`/notifier-issue-a-surveiller`) ne sont appelées QUE par des scripts locaux
(`scripts/traitement_fin.py`, `scripts/watcher_issues_inbox.py`, et
`watcher.py`), jamais par le navigateur — mais n'avaient jusqu'ici AUCUNE
authentification : n'importe quel processus de la machine, ou (en
`--externe`/`--lan`) une requête relayée par le tunnel ou envoyée par un
site ouvert dans le navigateur contre `127.0.0.1:5100`, pouvait les
appeler. Deux d'entre elles ont un effet réel sur l'état persistant
(`/notifier-case-decochee`, `/notifier-issue-a-surveiller`) ; les autres
diffusent de faux événements SSE à tous les onglets ouverts.

`garde_notifier` (crochet `before_request`, posé dans `create_app()` comme
`app/garde_csrf.py::garde_csrf_origine`, dont il est INDÉPENDANT — les deux
s'appliquent, y compris sur `/notifier-*`) refuse (403, message générique
qui ne révèle PAS laquelle des conditions a échoué) toute requête dont le
chemin commence par `/notifier-` et qui ne remplit pas TOUTES les
conditions suivantes :

  1. Adresse source = boucle locale (`remote_addr` 127.0.0.1/::1 — jamais
     via l'exception `Cf-Connecting-Ip` de `app/auth.py::_adresse_cliente`,
     qui existe justement pour un AUTRE usage : ici on veut au contraire
     détecter et refuser toute requête relayée par le tunnel).
  2. Aucun en-tête posé par le tunnel cloudflared — familles `Cf-*` et
     `X-Forwarded-*` (confirmé en lisant `app/tunnel.py`, qui ne pose rien
     lui-même côté Flask mais laisse cloudflared poser ces en-têtes
     standard en amont, et le commentaire de `_adresse_cliente` dans
     `app/auth.py`, qui documente `Cf-Connecting-Ip` : en `--externe`, le
     tunnel tourne SUR cette machine, donc ses requêtes relayées arrivent
     elles aussi depuis la boucle locale — « boucle locale seulement » ne
     suffit donc pas, d'où ce deuxième contrôle).
  3. Aucun en-tête `Origin` — un script n'en envoie jamais, un navigateur
     en envoie toujours un pour une requête POST cross-origin ou same-origin
     fetch/XHR : son absence stricte ferme la porte à tout site ouvert dans
     un navigateur, en plus du contrôle (1).
  4. Secret partagé présent (en-tête `HEADER_SECRET`) et correct —
     comparaison à temps constant (`hmac.compare_digest`), sans sortie
     anticipée selon le contenu fourni. Si le secret serveur est absent,
     illisible ou vide (`app.secret_notifications.lire_secret_notifications`
     renvoie None), la garde refuse TOUTES les requêtes `/notifier-*` :
     jamais d'acceptation par défaut.

Une fois ces quatre conditions passées, la taille du corps de la requête
est bornée (`MAX_CORPS_OCTETS`) — 400, pas 403 : ce n'est plus une question
d'authentification mais de validation d'entrée (issue #962, point 5),
appliquée ici UNE FOIS pour toute la famille `/notifier-*` plutôt que
dupliquée dans chaque route.

Couverture sans oubli (SEC-029) : le test sur le PRÉFIXE du chemin
(`request.path.startswith("/notifier-")`) couvre par construction toute
future route de cette famille, sans qu'il faille penser à l'ajouter ici
(voir tests/test_garde_notifier_962.py, qui parcourt app.url_map).
"""

import hmac

from flask import jsonify, request

from app.secret_notifications import lire_secret_notifications

HEADER_SECRET = "X-Secret-Notifications"
MAX_CORPS_OCTETS = 8192

_PREFIXES_TUNNEL = ("cf-", "x-forwarded-")


def _concerne_notifier() -> bool:
    return (request.path or "").startswith("/notifier-")


def _a_un_en_tete_tunnel() -> bool:
    """True si une requête porte un en-tête des familles `Cf-*` ou
    `X-Forwarded-*` — posés par cloudflared (mode --externe), jamais par un
    script local ni par Flask lui-même."""
    for nom in request.headers.keys():
        bas = nom.lower()
        if bas.startswith(_PREFIXES_TUNNEL[0]) or bas.startswith(_PREFIXES_TUNNEL[1]):
            return True
    return False


def _secret_fourni_correct() -> bool:
    """Comparaison à temps constant du secret fourni (en-tête, encodé en
    hexadécimal par l'appelant) contre le secret serveur (relu depuis
    disque à chaque appel, jamais mis en cache). Un secret serveur absent
    ou vide fait toujours échouer la comparaison — jamais d'acceptation par
    défaut — mais passe quand même par `hmac.compare_digest` (sur une
    valeur de secours de même longueur qu'un secret hexadécimal réel) pour
    ne jamais sortir plus vite selon le contenu fourni."""
    secret_serveur = lire_secret_notifications()
    fourni = request.headers.get(HEADER_SECRET, "")
    if secret_serveur is None:
        hmac.compare_digest(fourni, "0" * 64)
        return False
    return hmac.compare_digest(fourni, secret_serveur.hex())


def _refus_generique():
    return jsonify(succes=False, erreur="Accès refusé."), 403


def garde_notifier():
    """Crochet `before_request` — voir le docstring du module. Ignore
    immédiatement toute requête hors de la famille `/notifier-*` (None :
    laisse continuer le dispatch Flask normal, comme
    `garde_csrf.garde_csrf_origine`)."""
    if not _concerne_notifier():
        return None

    if (request.remote_addr not in ("127.0.0.1", "::1")
            or _a_un_en_tete_tunnel()
            or request.headers.get("Origin") is not None
            or not _secret_fourni_correct()):
        return _refus_generique()

    longueur = request.content_length
    if longueur is None:
        longueur = len(request.get_data(cache=True))
    if longueur > MAX_CORPS_OCTETS:
        return jsonify(succes=False, erreur="Corps de requête trop volumineux."), 400

    return None


def enregistrer_garde_notifier(app) -> None:
    """Installe `garde_notifier` comme crochet `before_request` sur `app` —
    appelée depuis `app.create_app()`, indépendamment de
    `garde_csrf.enregistrer_garde` (les deux s'appliquent)."""
    app.before_request(garde_notifier)
