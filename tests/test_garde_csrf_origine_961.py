#!/usr/bin/env python3
"""Tests de la garde CSRF (contrôle d'origine) + liste d'hôtes acceptés de
l'interface web (issue #961, app/garde_csrf.py), suite au premier audit de
Bridge_Agent (#113 de Diagnostique_Programme, règle SEC-018) :

  a. Contrôle d'origine — requêtes POST/PUT/PATCH/DELETE avec un en-tête
     Origin présent dont l'hôte diffère de l'hôte de la requête (403) ;
     Origin absent laisse passer ; Origin: null toujours refusée ; GET
     jamais refusé pour une raison d'origine.
  b. Liste d'hôtes acceptés — TOUTE requête (GET compris) dont l'hôte (Host,
     port compris) n'appartient pas à la liste dynamique du mode courant,
     y compris le cas du rebinding DNS (Origin == Host, tous deux étrangers).
  c. Cookie de session : SameSite=Lax + HttpOnly dans les trois modes,
     Secure UNIQUEMENT en --externe.
  d. La page de connexion (POST /login) est couverte comme le reste.

Aucun accès réseau réel : requêtes via test_client() de Flask (pile WSGI
in-process), hôte simulé par environ_overrides (jamais une vraie connexion
TCP vers un port donné).

Exécution :  python3 tests/test_garde_csrf_origine_961.py
Sortie      :  code 0 si tous les scénarios passent, 1 sinon.
"""

import hashlib
import socket
import sys
from pathlib import Path

RACINE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(RACINE))

from app import create_app  # noqa: E402
from app import garde_csrf  # noqa: E402

PORT = 5100
HOTE_LOCAL = f"localhost:{PORT}"
HOTE_LOCAL_IP = f"127.0.0.1:{PORT}"
HOTE_ETRANGER = f"evil.example:{PORT}"

MOT_DE_PASSE_CLAIR = "test-mdp-961"
HASH_MOT_DE_PASSE = hashlib.sha256(MOT_DE_PASSE_CLAIR.encode("utf-8")).hexdigest()


def _app(mode_reseau="local", acces_reseau=False, mot_de_passe=""):
    """Application Flask configurée comme le serait new_issue.py (sans
    passer par main() : pas de tunnel, pas de thread, pas de .conf lu)."""
    app = create_app()
    app.config["TESTING"] = True
    app.config["ACCES_RESEAU"] = acces_reseau
    app.config["MOT_DE_PASSE"] = mot_de_passe
    garde_csrf.configurer_reseau(app, mode_reseau, PORT)
    return app


def _requete(app, methode, chemin, hote=HOTE_LOCAL, origine=None, **kwargs):
    """Émet une requête via le client de test, avec Host et Origin
    explicitement maîtrisés (jamais les valeurs par défaut du client de
    test, qui ne reflètent aucun hôte réel)."""
    overrides = {"HTTP_HOST": hote}
    if origine is not None:
        overrides["HTTP_ORIGIN"] = origine
    with app.test_client() as client:
        return getattr(client, methode)(chemin, environ_overrides=overrides, **kwargs)


# ─── a. Contrôle d'origine (requêtes modifiantes) ──────────────────────────

def scenario_post_origine_etrangere_refusee():
    app = _app()
    for methode in ("post", "put", "delete"):
        rep = _requete(app, methode, "/n-importe-quoi", origine="http://evil.example:5100")
        assert rep.status_code == 403, (methode, rep.status_code)
        assert "Origine refusée" in rep.get_data(as_text=True) or "CSRF" in rep.get_data(as_text=True), (
            methode, rep.get_data(as_text=True))


def scenario_origine_de_l_hote_acceptee():
    """Même hôte en Origin et en Host : la requête passe le contrôle
    d'origine (elle peut ensuite échouer plus loin — 404, 405... — mais
    jamais à cause de l'origine : la route de test n'existe pas, donc 404)."""
    app = _app()
    for methode in ("post", "put", "delete"):
        rep = _requete(app, methode, "/n-importe-quoi", origine=f"http://{HOTE_LOCAL}")
        assert rep.status_code == 404, (methode, rep.status_code, rep.get_data(as_text=True))


def scenario_sans_origine_acceptee():
    """Origin absent (scripts/outils locaux) : laisse passer le contrôle
    d'origine — protection distincte, traitée dans une issue séparée."""
    app = _app()
    for methode in ("post", "put", "delete"):
        rep = _requete(app, methode, "/n-importe-quoi")
        assert rep.status_code == 404, (methode, rep.status_code)


def scenario_origine_null_refusee():
    app = _app()
    rep = _requete(app, "post", "/n-importe-quoi", origine="null")
    assert rep.status_code == 403, rep.status_code


def scenario_get_jamais_refuse_pour_origine():
    """GET n'est jamais refusé pour une raison d'ORIGINE (le contrôle
    d'origine ne porte que sur les requêtes modifiantes) — ici l'hôte est
    valide, donc le GET atteint la route (404, chemin inexistant)."""
    app = _app()
    rep = _requete(app, "get", "/n-importe-quoi", origine="http://evil.example:5100")
    assert rep.status_code == 404, rep.status_code


# ─── b. Liste d'hôtes acceptés (toute requête, lecture comprise) ──────────

def scenario_hote_etranger_refuse_get_et_post():
    app = _app()
    for methode in ("get", "post"):
        rep = _requete(app, methode, "/n-importe-quoi", hote=HOTE_ETRANGER)
        assert rep.status_code == 403, (methode, rep.status_code)
        assert "autoris" in rep.get_json().get("erreur", ""), rep.get_data(as_text=True)


def scenario_rebinding_dns_refuse_meme_origine_egale_host():
    """Cas du rebinding DNS : un site hostile dont le nom pointe vers
    127.0.0.1 envoie Origin ET Host identiques (son propre nom) — le
    contrôle d'origine seul laisserait passer (ils sont égaux), mais la
    liste d'hôtes acceptés doit refuser."""
    app = _app()
    for methode in ("get", "post"):
        rep = _requete(app, methode, "/n-importe-quoi", hote=HOTE_ETRANGER,
                        origine=f"http://{HOTE_ETRANGER}")
        assert rep.status_code == 403, (methode, rep.status_code, rep.get_data(as_text=True))
        assert "autoris" in rep.get_json().get("erreur", "")


def scenario_hotes_locaux_acceptes_dans_les_trois_modes():
    """127.0.0.1 et localhost restent acceptés en local, --lan et --externe
    (les scripts de Bridge_Agent appellent toujours http://localhost:<port>)."""
    for mode in ("local", "lan", "externe"):
        app = _app(mode_reseau=mode)
        for hote in (HOTE_LOCAL, HOTE_LOCAL_IP):
            rep = _requete(app, "get", "/n-importe-quoi", hote=hote)
            assert rep.status_code == 404, (mode, hote, rep.status_code)


def scenario_mode_local_hote_etranger_refuse():
    app = _app(mode_reseau="local")
    rep = _requete(app, "get", "/n-importe-quoi", hote=HOTE_ETRANGER)
    assert rep.status_code == 403, rep.status_code


def scenario_mode_lan_adresse_machine_acceptee():
    """En --lan, l'adresse IP de la machine sur le réseau local (déterminée
    par garde_csrf._ip_locale(), même technique que la garde) est acceptée
    en plus des hôtes locaux ; une IP distincte reste refusée."""
    app = _app(mode_reseau="lan")
    ip = garde_csrf._ip_locale()
    if ip is None:
        print("    (ignoré : aucune IP locale déterminable dans cet environnement)")
        return
    rep = _requete(app, "get", "/n-importe-quoi", hote=f"{ip}:{PORT}")
    assert rep.status_code == 404, (ip, rep.status_code)

    nom_hote = socket.gethostname()
    if nom_hote:
        rep = _requete(app, "get", "/n-importe-quoi", hote=f"{nom_hote}:{PORT}")
        assert rep.status_code == 404, (nom_hote, rep.status_code)

    rep = _requete(app, "get", "/n-importe-quoi", hote="203.0.113.254:" + str(PORT))
    assert rep.status_code == 403, rep.status_code


def scenario_mode_externe_avant_tunnel_seuls_les_hotes_locaux():
    """En --externe, avant que le tunnel ne soit levé (TUNNEL_HOTE absent
    de app.config), seuls les hôtes locaux sont acceptés — l'hôte public du
    tunnel n'est connu qu'une fois celui-ci démarré (app/tunnel.py)."""
    app = _app(mode_reseau="externe")
    assert "TUNNEL_HOTE" not in app.config
    rep = _requete(app, "get", "/n-importe-quoi", hote="bridge-agent.exemple.com")
    assert rep.status_code == 403, rep.status_code
    rep = _requete(app, "get", "/n-importe-quoi", hote=HOTE_LOCAL)
    assert rep.status_code == 404, rep.status_code


def scenario_mode_externe_hote_tunnel_accepte_une_fois_connu():
    """Une fois le tunnel démarré, app.tunnel.demarrer_tunnel() pose
    app.config['TUNNEL_HOTE'] (ici simulé directement, sans lancer
    cloudflared) — cet hôte devient accepté, relu dynamiquement à chaque
    requête (jamais figé avant le démarrage du tunnel)."""
    app = _app(mode_reseau="externe")
    app.config["TUNNEL_HOTE"] = "bridge-agent.exemple.com"
    rep = _requete(app, "get", "/n-importe-quoi", hote="bridge-agent.exemple.com")
    assert rep.status_code == 404, rep.status_code
    # Un autre hôte public, même ressemblant, reste refusé.
    rep = _requete(app, "get", "/n-importe-quoi", hote="autre-hote.exemple.com")
    assert rep.status_code == 403, rep.status_code


# ─── c. Cookie de session (SameSite/HttpOnly/Secure) ──────────────────────

def _connecter(app):
    """Connexion réussie (POST /login, même hôte) — renvoie la réponse pour
    en inspecter les en-têtes Set-Cookie."""
    return _requete(app, "post", "/login", hote=HOTE_LOCAL,
                     data={"mot_de_passe": MOT_DE_PASSE_CLAIR})


def scenario_cookie_samesite_lax_et_httponly_dans_les_trois_modes():
    for mode in ("local", "lan", "externe"):
        app = _app(mode_reseau=mode, acces_reseau=True, mot_de_passe=HASH_MOT_DE_PASSE)
        rep = _connecter(app)
        assert rep.status_code == 302, (mode, rep.status_code)
        cookies = rep.headers.getlist("Set-Cookie")
        assert cookies, (mode, "aucun Set-Cookie")
        cookie_session = next((c for c in cookies if c.startswith("session=")), None)
        assert cookie_session is not None, (mode, cookies)
        assert "SameSite=Lax" in cookie_session, (mode, cookie_session)
        assert "HttpOnly" in cookie_session, (mode, cookie_session)


def scenario_cookie_secure_uniquement_en_externe():
    for mode, attendu_secure in (("local", False), ("lan", False), ("externe", True)):
        app = _app(mode_reseau=mode, acces_reseau=True, mot_de_passe=HASH_MOT_DE_PASSE)
        rep = _connecter(app)
        cookie_session = next(c for c in rep.headers.getlist("Set-Cookie") if c.startswith("session="))
        a_secure = "Secure" in cookie_session
        assert a_secure == attendu_secure, (mode, cookie_session)


# ─── d. La page de connexion elle-même est couverte ────────────────────────

def scenario_login_post_origine_etrangere_refusee():
    app = _app(acces_reseau=True, mot_de_passe=HASH_MOT_DE_PASSE)
    rep = _requete(app, "post", "/login", origine="http://evil.example:5100",
                   data={"mot_de_passe": MOT_DE_PASSE_CLAIR})
    assert rep.status_code == 403, rep.status_code


def scenario_login_post_hote_etranger_refuse():
    app = _app(acces_reseau=True, mot_de_passe=HASH_MOT_DE_PASSE)
    rep = _requete(app, "post", "/login", hote=HOTE_ETRANGER,
                   data={"mot_de_passe": MOT_DE_PASSE_CLAIR})
    assert rep.status_code == 403, rep.status_code


def scenario_login_post_meme_origine_acceptee():
    app = _app(acces_reseau=True, mot_de_passe=HASH_MOT_DE_PASSE)
    rep = _requete(app, "post", "/login", origine=f"http://{HOTE_LOCAL}",
                   data={"mot_de_passe": MOT_DE_PASSE_CLAIR})
    assert rep.status_code == 302, (rep.status_code, rep.get_data(as_text=True)[:200])


def main():
    tests = [
        ("POST/PUT/DELETE avec origine étrangère refusées", scenario_post_origine_etrangere_refusee),
        ("origine de l'hôte acceptée", scenario_origine_de_l_hote_acceptee),
        ("sans Origin : acceptée", scenario_sans_origine_acceptee),
        ("Origin: null refusée", scenario_origine_null_refusee),
        ("GET jamais refusé pour origine", scenario_get_jamais_refuse_pour_origine),
        ("hôte étranger refusé (GET et POST)", scenario_hote_etranger_refuse_get_et_post),
        ("rebinding DNS refusé (Origin == Host, tous deux étrangers)",
         scenario_rebinding_dns_refuse_meme_origine_egale_host),
        ("127.0.0.1/localhost acceptés dans les trois modes",
         scenario_hotes_locaux_acceptes_dans_les_trois_modes),
        ("mode local : hôte étranger refusé", scenario_mode_local_hote_etranger_refuse),
        ("mode --lan : adresse de la machine acceptée", scenario_mode_lan_adresse_machine_acceptee),
        ("mode --externe : avant le tunnel, seuls les hôtes locaux",
         scenario_mode_externe_avant_tunnel_seuls_les_hotes_locaux),
        ("mode --externe : hôte du tunnel accepté une fois connu",
         scenario_mode_externe_hote_tunnel_accepte_une_fois_connu),
        ("cookie SameSite=Lax + HttpOnly dans les trois modes",
         scenario_cookie_samesite_lax_et_httponly_dans_les_trois_modes),
        ("cookie Secure uniquement en --externe", scenario_cookie_secure_uniquement_en_externe),
        ("POST /login : origine étrangère refusée", scenario_login_post_origine_etrangere_refusee),
        ("POST /login : hôte étranger refusé", scenario_login_post_hote_etranger_refuse),
        ("POST /login : même origine acceptée", scenario_login_post_meme_origine_acceptee),
    ]
    echecs = 0
    for nom, fn in tests:
        try:
            fn()
            print(f"  ✓ {nom}")
        except AssertionError as e:
            echecs += 1
            print(f"  ✗ {nom}\n      {e}")
        except Exception as e:  # noqa: BLE001
            echecs += 1
            print(f"  ✗ {nom} — erreur inattendue : {type(e).__name__}: {e}")

    if echecs:
        print(f"\n❌ {echecs} scénario(s) en échec.")
        return 1
    print("\n✅ Tous les scénarios passent.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
