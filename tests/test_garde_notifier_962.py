#!/usr/bin/env python3
"""Tests de la garde commune des routes `/notifier-*` + secret partagé +
validation des entrées (issue #962, suite au premier audit de Bridge_Agent
— #113 de Diagnostique_Programme, règles SEC-015 « authentification exigée
dès que la surface exposée peut écrire » et SEC-029 « garde couvrant tous
les chemins ») et de `/heartbeat` sous `login_requis`.

Couvre :
- `app/garde_notifier.py` : refus (403, message générique) si l'adresse
  source n'est pas la boucle locale, si un en-tête `Cf-*`/`X-Forwarded-*`
  (famille posée par le tunnel cloudflared) est présent, si `Origin` est
  présent, si le secret est absent/faux ; refus de TOUTES les routes
  `/notifier-*` quand le secret serveur lui-même est absent (jamais
  d'acceptation par défaut) ; acceptation quand les quatre conditions sont
  réunies ;
- SEC-029 : un test parcourt `app.url_map` et échoue si une route
  `/notifier-*` n'est pas couverte par la garde ;
- `app/validation_notifier.py` + validations par route (`app/fin_issue.py`,
  `app/cases_cochees.py`, `app/notifications_poller.py`) : chaque route
  refuse (400) une entrée invalide, même avec un secret correct ;
- `/heartbeat` : sous `login_requis` — redirigé sans session en mode
  réseau, accepté avec session, accepté sans session en mode local.

Aucun accès réseau réel : requêtes via test_client() de Flask (pile WSGI
in-process). Le secret serveur est simulé en monkeypatchant
`app.garde_notifier.lire_secret_notifications` — jamais un vrai fichier
`configs/secret_notifications.bin` n'est lu ni écrit par ce test.

Exécution :  python3 -m pytest tests/test_garde_notifier_962.py
"""

import hashlib
import secrets
import sys
from pathlib import Path

RACINE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(RACINE))

from app import create_app  # noqa: E402
from app import garde_csrf  # noqa: E402
from app import garde_notifier as gn  # noqa: E402
from app import cases_cochees as route_cc  # noqa: E402
from app import fin_issue as fi  # noqa: E402
from app import notifications_poller as poller  # noqa: E402
from app import validation_notifier as vn  # noqa: E402

PORT = 5100
HEADER = gn.HEADER_SECRET
SECRET = secrets.token_bytes(32)
SECRET_HEX = SECRET.hex()

MOT_DE_PASSE_CLAIR = "test-mdp-962"
HASH_MOT_DE_PASSE = hashlib.sha256(MOT_DE_PASSE_CLAIR.encode("utf-8")).hexdigest()

ROUTES_NOTIFIER = (
    "/notifier-fin-issue", "/notifier-debut-issue", "/notifier-fichier-recu",
    "/notifier-creation-issue", "/notifier-fichier-refuse",
    "/notifier-case-decochee", "/notifier-issue-a-surveiller",
)


def _app(mode_reseau="local", acces_reseau=False, mot_de_passe=""):
    app = create_app()
    app.config["TESTING"] = True
    app.config["ACCES_RESEAU"] = acces_reseau
    app.config["MOT_DE_PASSE"] = mot_de_passe
    garde_csrf.configurer_reseau(app, mode_reseau, PORT)
    return app


def _patcher_secret(monkeypatch, valeur: bytes | None):
    """`valeur=None` simule un secret serveur absent/illisible — la garde
    doit alors refuser TOUTES les requêtes /notifier-*, quel que soit le
    secret fourni par l'appelant."""
    monkeypatch.setattr(gn, "lire_secret_notifications", lambda: valeur)


def _poster(app, chemin, json_corps=None, secret_hex=SECRET_HEX, origin=None,
            remote_addr="127.0.0.1", en_tetes_supp=None):
    overrides = {"HTTP_HOST": f"localhost:{PORT}", "REMOTE_ADDR": remote_addr}
    en_tetes = {}
    if secret_hex is not None:
        en_tetes[HEADER] = secret_hex
    if origin is not None:
        en_tetes["Origin"] = origin
    if en_tetes_supp:
        en_tetes.update(en_tetes_supp)
    with app.test_client() as client:
        return client.post(chemin, json=json_corps if json_corps is not None else {},
                            environ_overrides=overrides, headers=en_tetes)


# ─── 1. Secret absent/faux, adresse non locale, en-têtes du tunnel, Origin ──

def test_refus_adresse_non_locale(monkeypatch):
    _patcher_secret(monkeypatch, SECRET)
    rep = _poster(_app(), "/notifier-fichier-recu", {"fichier": "x.txt"},
                  remote_addr="203.0.113.5")
    assert rep.status_code == 403, rep.status_code
    assert "quelle condition" not in rep.get_json()["erreur"].lower()


def test_refus_en_tete_tunnel_cf(monkeypatch):
    _patcher_secret(monkeypatch, SECRET)
    rep = _poster(_app(), "/notifier-fichier-recu", {"fichier": "x.txt"},
                  en_tetes_supp={"Cf-Connecting-Ip": "198.51.100.9"})
    assert rep.status_code == 403, rep.status_code


def test_refus_en_tete_tunnel_x_forwarded(monkeypatch):
    _patcher_secret(monkeypatch, SECRET)
    rep = _poster(_app(), "/notifier-fichier-recu", {"fichier": "x.txt"},
                  en_tetes_supp={"X-Forwarded-For": "198.51.100.9"})
    assert rep.status_code == 403, rep.status_code


def test_refus_origin_present(monkeypatch):
    _patcher_secret(monkeypatch, SECRET)
    rep = _poster(_app(), "/notifier-fichier-recu", {"fichier": "x.txt"},
                  origin=f"http://localhost:{PORT}")
    assert rep.status_code == 403, rep.status_code


def test_refus_secret_manquant(monkeypatch):
    _patcher_secret(monkeypatch, SECRET)
    rep = _poster(_app(), "/notifier-fichier-recu", {"fichier": "x.txt"}, secret_hex=None)
    assert rep.status_code == 403, rep.status_code


def test_refus_secret_faux(monkeypatch):
    _patcher_secret(monkeypatch, SECRET)
    rep = _poster(_app(), "/notifier-fichier-recu", {"fichier": "x.txt"},
                  secret_hex="00" * 32)
    assert rep.status_code == 403, rep.status_code


def test_refus_toutes_les_routes_quand_secret_serveur_absent(monkeypatch):
    """Secret serveur absent/illisible (fichier introuvable) : TOUTES les
    routes /notifier-* refusent, même avec un secret fourni par ailleurs
    correctement formé — jamais d'acceptation par défaut."""
    _patcher_secret(monkeypatch, None)
    for chemin in ROUTES_NOTIFIER:
        rep = _poster(_app(), chemin, {}, secret_hex=SECRET_HEX)
        assert rep.status_code == 403, (chemin, rep.status_code)


# ─── 2. Acceptation quand les quatre conditions sont réunies ──────────────

def test_accepte_avec_bon_secret_et_entree_valide(monkeypatch):
    _patcher_secret(monkeypatch, SECRET)
    rep = _poster(_app(), "/notifier-fichier-recu", {"fichier": "lot.txt"})
    assert rep.status_code == 200, (rep.status_code, rep.get_data(as_text=True))
    assert rep.get_json()["ok"] is True


# ─── 3. SEC-029 : couverture sans oubli de toute route /notifier-* ─────────

def test_couverture_sans_oubli_de_toute_route_notifier(monkeypatch):
    """Parcourt la liste RÉELLE des routes de l'application
    (app.url_map.iter_rules()) : toute route dont le chemin commence par
    `/notifier-` doit être refusée par la garde dès qu'une condition manque
    (ici : secret faux) — sans qu'il faille l'avoir énumérée à la main.
    Échoue si une future route /notifier-* oubliait d'être couverte."""
    _patcher_secret(monkeypatch, SECRET)
    app = _app()
    routes_notifier_trouvees = [
        regle.rule for regle in app.url_map.iter_rules()
        if regle.rule.startswith("/notifier-")
    ]
    assert set(routes_notifier_trouvees) == set(ROUTES_NOTIFIER), routes_notifier_trouvees
    for chemin in routes_notifier_trouvees:
        rep = _poster(app, chemin, {}, secret_hex="ff" * 32)
        assert rep.status_code == 403, (chemin, rep.status_code)


# ─── 4. Validation des entrées, par route (secret correct) ────────────────

def test_notifier_fin_issue_numero_invalide_400(monkeypatch):
    _patcher_secret(monkeypatch, SECRET)
    monkeypatch.setattr(fi, "projet_par_nom", lambda nom: object())
    rep = _poster(_app(), "/notifier-fin-issue", {"projet": "bridge_agent", "numero": 0})
    assert rep.status_code == 400, rep.status_code


def test_notifier_fin_issue_projet_inconnu_400(monkeypatch):
    _patcher_secret(monkeypatch, SECRET)
    monkeypatch.setattr(fi, "projet_par_nom", lambda nom: None)
    rep = _poster(_app(), "/notifier-fin-issue", {"projet": "inconnu", "numero": 1})
    assert rep.status_code == 400, rep.status_code


def test_notifier_fin_issue_entree_valide_200(monkeypatch):
    _patcher_secret(monkeypatch, SECRET)
    monkeypatch.setattr(fi, "projet_par_nom", lambda nom: object())
    rep = _poster(_app(), "/notifier-fin-issue", {"projet": "bridge_agent", "numero": 1})
    assert rep.status_code == 200, (rep.status_code, rep.get_data(as_text=True))


def test_notifier_fichier_recu_chemin_invalide_400(monkeypatch):
    _patcher_secret(monkeypatch, SECRET)
    rep = _poster(_app(), "/notifier-fichier-recu", {"fichier": "../secret.txt"})
    assert rep.status_code == 400, rep.status_code


def test_notifier_creation_issue_titre_trop_long_400(monkeypatch):
    _patcher_secret(monkeypatch, SECRET)
    monkeypatch.setattr(fi, "projet_par_nom", lambda nom: object())
    rep = _poster(_app(), "/notifier-creation-issue", {
        "projet": "bridge_agent", "numero": 1, "titre": "x" * (vn.MAX_TITRE + 1),
    })
    assert rep.status_code == 400, rep.status_code


def test_notifier_creation_issue_trop_de_labels_400(monkeypatch):
    _patcher_secret(monkeypatch, SECRET)
    monkeypatch.setattr(fi, "projet_par_nom", lambda nom: object())
    rep = _poster(_app(), "/notifier-creation-issue", {
        "projet": "bridge_agent", "numero": 1, "titre": "Titre",
        "labels": [f"l{i}" for i in range(vn.MAX_LISTE_LABELS + 1)],
    })
    assert rep.status_code == 400, rep.status_code


def test_notifier_fichier_refuse_motif_trop_long_400(monkeypatch):
    _patcher_secret(monkeypatch, SECRET)
    rep = _poster(_app(), "/notifier-fichier-refuse", {
        "fichier": "x.txt", "motif": "m" * (vn.MAX_MOTIF + 1),
    })
    assert rep.status_code == 400, rep.status_code


def test_notifier_case_decochee_numero_negatif_400(monkeypatch):
    _patcher_secret(monkeypatch, SECRET)
    monkeypatch.setattr(route_cc, "projet_par_nom", lambda nom: object())
    rep = _poster(_app(), "/notifier-case-decochee", {"projet": "bridge_agent", "numero": -1})
    assert rep.status_code == 400, rep.status_code


def test_notifier_issue_a_surveiller_depot_inconnu_400(monkeypatch):
    _patcher_secret(monkeypatch, SECRET)
    monkeypatch.setattr(poller, "projet_par_depot", lambda depot: None)
    rep = _poster(_app(), "/notifier-issue-a-surveiller",
                  {"depot": "Quelqu/Un", "numero": 1, "labels": []})
    assert rep.status_code == 400, rep.status_code


def test_notifier_issue_a_surveiller_entree_valide_200(monkeypatch):
    _patcher_secret(monkeypatch, SECRET)
    monkeypatch.setattr(poller, "projet_par_depot", lambda depot: object())
    rep = _poster(_app(), "/notifier-issue-a-surveiller",
                  {"depot": "AlainDelree/Bridge_Agent", "numero": 1, "labels": ["bridge"]})
    assert rep.status_code == 200, (rep.status_code, rep.get_data(as_text=True))


# ─── 5. /heartbeat sous login_requis ───────────────────────────────────────

def test_heartbeat_sans_session_en_mode_reseau_redirige():
    app = _app(mode_reseau="lan", acces_reseau=True, mot_de_passe=HASH_MOT_DE_PASSE)
    with app.test_client() as client:
        rep = client.post("/heartbeat",
                           environ_overrides={"HTTP_HOST": f"localhost:{PORT}"})
    assert rep.status_code == 302, rep.status_code
    assert "/login" in rep.headers.get("Location", "")


def test_heartbeat_avec_session_accepte():
    app = _app(mode_reseau="lan", acces_reseau=True, mot_de_passe=HASH_MOT_DE_PASSE)
    with app.test_client() as client:
        client.post("/login", data={"mot_de_passe": MOT_DE_PASSE_CLAIR},
                     environ_overrides={"HTTP_HOST": f"localhost:{PORT}"})
        rep = client.post("/heartbeat",
                           environ_overrides={"HTTP_HOST": f"localhost:{PORT}"})
    assert rep.status_code == 200, rep.status_code
    assert rep.get_json()["ok"] is True


def test_heartbeat_mode_local_accepte_sans_session():
    app = _app(mode_reseau="local", acces_reseau=False, mot_de_passe="")
    with app.test_client() as client:
        rep = client.post("/heartbeat",
                           environ_overrides={"HTTP_HOST": f"localhost:{PORT}"})
    assert rep.status_code == 200, rep.status_code
    assert rep.get_json()["ok"] is True
