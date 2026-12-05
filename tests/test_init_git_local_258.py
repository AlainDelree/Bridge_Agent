#!/usr/bin/env python3
"""Test de `initialiser_git()` (`nouveau_projet.py`) — issue #257, étendu
#258, affiné #260.

L'issue #257 avait été vérifiée manuellement sur des répertoires jetables
sous `/tmp` (deux cas : répertoire neuf, déjà-git), puis ces répertoires
supprimés — rien n'était resté sous `tests/`. L'issue #258 ajoute un
troisième cas (répertoire non versionné avec contenu préexistant → pas de
push automatique) et demande de garder trace des trois : ce fichier
persiste désormais ces scénarios. L'issue #260 corrige la façon dont ce
contenu préexistant est détecté (ce que git suivrait réellement après
`git add -A`, pas un scan brut du disque via `rglob`) et ajoute le
scénario `venv/`/`__pycache__/` qui en est la motivation directe.

Aucun vrai dépôt GitHub n'est créé ni contacté : `depot` pointe vers un
dépôt qui n'existe pas, si bien que `git push` échoue proprement (dépôt
distant introuvable) sans jamais sortir du réseau local — cohérent avec le
test #257 d'origine.

Exécution :  python3 tests/test_init_git_local_258.py
Sortie      :  code 0 si tous les scénarios passent, 1 sinon.
"""

import subprocess
import sys
import tempfile
from pathlib import Path

RACINE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(RACINE))

import nouveau_projet as np  # noqa: E402
from garde_fou_faux_executables import verifier_faux_executables_actifs  # noqa: E402
from conftest import path_sans_wrapper_git_sec026  # noqa: E402

DEPOT_INEXISTANT = "AlainDelree/depot-de-test-258-inexistant"


def test_repertoire_neuf_vide():
    """Répertoire vide : comportement inchangé depuis #257 — init + commit +
    tentative de push automatiques, aucun fichier préexistant détecté."""
    with tempfile.TemporaryDirectory() as tmp:
        rep = Path(tmp)
        res = np.initialiser_git(str(rep), DEPOT_INEXISTANT)

        assert res["ok"], f"l'initialisation aurait dû réussir : {res}"
        assert res["deja_git"] is False
        assert res["contenu_preexistant"] == [], (
            f"un répertoire vide ne doit signaler aucun contenu préexistant : {res}")
        assert (rep / ".git").exists(), "git init n'a pas créé .git"
        assert (rep / ".gitignore").exists(), ".gitignore minimal non écrit"

        branche = subprocess.run(
            ["git", "branch", "--show-current"], cwd=rep,
            capture_output=True, text=True).stdout.strip()
        assert branche == "master", f"branche inattendue : {branche!r}"

        remote = subprocess.run(
            ["git", "remote", "get-url", "origin"], cwd=rep,
            capture_output=True, text=True).stdout.strip()
        assert remote == f"https://github.com/{DEPOT_INEXISTANT}.git", (
            f"remote HTTPS inattendu : {remote!r}")

        # Dépôt distant inexistant → le push doit échouer proprement, sans
        # faire échouer l'étape (ok reste True), et fournir la commande
        # manuelle de relance.
        assert res["push_ok"] is False, f"push_ok attendu False (dépôt inexistant) : {res}"
        assert res["commande_manuelle"] == f"cd {rep} && git push -u origin master"

    return {"push_ok": res["push_ok"], "contenu_preexistant": res["contenu_preexistant"]}


def test_deja_git():
    """Répertoire déjà versionné : comportement strictement inchangé — rien
    n'est fait, aucun remote ajouté, le fichier existant reste intact."""
    with tempfile.TemporaryDirectory() as tmp:
        rep = Path(tmp)
        subprocess.run(["git", "init", "-b", "main"], cwd=rep,
                       capture_output=True, text=True, check=True)
        marqueur = rep / "deja_la.txt"
        marqueur.write_text("contenu d'origine", encoding="utf-8")

        res = np.initialiser_git(str(rep), DEPOT_INEXISTANT)

        assert res == {
            "ok": True, "deja_git": True, "push_ok": None,
            "contenu_preexistant": [], "detail": "déjà un dépôt git — inchangé.",
            "commande_manuelle": None, "email_corrige": None,
        }, res
        assert marqueur.read_text(encoding="utf-8") == "contenu d'origine"
        remote = subprocess.run(
            ["git", "remote"], cwd=rep, capture_output=True, text=True).stdout.strip()
        assert remote == "", f"aucun remote ne devrait avoir été ajouté : {remote!r}"

    return {"deja_git": res["deja_git"]}


def test_contenu_preexistant_pas_de_push():
    """Cœur de l'issue #258 : répertoire non versionné contenant déjà un
    fichier (ni CONTEXTE.md, ni Specs, ni .gitignore) → init/remote/commit
    faits normalement, mais AUCUNE tentative de push, et la commande
    manuelle de push renvoyée pour relecture avant publication (dépôt
    public)."""
    with tempfile.TemporaryDirectory() as tmp:
        rep = Path(tmp)
        fichier_prexistant = rep / "donnees_client.csv"
        fichier_prexistant.write_text("nom,montant\nDupont,42\n", encoding="utf-8")
        # Un CONTEXTE.md déjà là ne doit PAS compter comme contenu préexistant
        # (issue #258, point 2) : c'est un fichier que le script crée lui-même.
        (rep / "CONTEXTE.md").write_text("", encoding="utf-8")

        appels = []
        vrai_run = subprocess.run

        def run_espion(cmd, *args, **kwargs):
            appels.append(cmd)
            return vrai_run(cmd, *args, **kwargs)

        subprocess.run = run_espion
        try:
            res = np.initialiser_git(str(rep), DEPOT_INEXISTANT)
        finally:
            subprocess.run = vrai_run

        assert res["ok"], f"l'initialisation aurait dû réussir : {res}"
        assert res["deja_git"] is False
        assert res["push_ok"] is None, (
            f"push_ok doit rester None (retenue volontaire, pas un échec) : {res}")
        assert res["contenu_preexistant"] == ["donnees_client.csv"], (
            f"CONTEXTE.md ne doit pas apparaître, seul le fichier réellement "
            f"préexistant doit être signalé : {res['contenu_preexistant']}")
        assert res["commande_manuelle"] == f"cd {rep} && git push -u origin master"
        assert "relu" in res["detail"], (
            f"le compte-rendu doit expliquer pourquoi (contenu non relu) : {res['detail']}")

        assert (rep / ".git").exists(), "git init n'a pas créé .git malgré le contenu préexistant"
        commits = vrai_run(["git", "log", "--oneline"], cwd=rep,
                           capture_output=True, text=True).stdout.strip().splitlines()
        assert len(commits) == 1, f"un seul commit initial attendu : {commits}"

        # Aucune commande `git push` ne doit avoir été tentée.
        commandes_push = [c for c in appels if isinstance(c, list) and "push" in c]
        assert not commandes_push, (
            f"un push a été tenté malgré le contenu préexistant : {commandes_push}")

    return {"contenu_preexistant": res["contenu_preexistant"],
            "commande_manuelle": res["commande_manuelle"]}


def test_venv_ignore_par_gitignore_pas_de_retenue():
    """Cœur de l'issue #260 : répertoire non versionné contenant un `venv/`
    (avec un fichier dedans) et un `__pycache__/`, mais AUCUN fichier
    réellement suivi par git — le `.gitignore` minimal écrit par le script
    exclut justement ces deux dossiers. `contenu_preexistant` doit rester
    VIDE (rien de tout ça n'atteint jamais l'index git) et le push doit être
    tenté normalement, comme sur un répertoire vide. Sur le code d'avant
    #260 (scan brut du disque via `rglob`, avant même l'écriture du
    `.gitignore`), ce scénario échoue : `venv/lib/module.py` et
    `__pycache__/module.cpython.pyc` remontent tous les deux comme contenu
    préexistant et le push est retenu à tort."""
    with tempfile.TemporaryDirectory() as tmp:
        rep = Path(tmp)
        venv_lib = rep / "venv" / "lib"
        venv_lib.mkdir(parents=True)
        (venv_lib / "module.py").write_text("# faux paquet installé\n", encoding="utf-8")
        pycache = rep / "__pycache__"
        pycache.mkdir()
        (pycache / "module.cpython-311.pyc").write_bytes(b"\x00\x01\x02")

        res = np.initialiser_git(str(rep), DEPOT_INEXISTANT)

        assert res["ok"], f"l'initialisation aurait dû réussir : {res}"
        assert res["deja_git"] is False
        assert res["contenu_preexistant"] == [], (
            f"un venv/__pycache__ exclu par le .gitignore minimal ne doit "
            f"jamais compter comme contenu préexistant : {res['contenu_preexistant']}")
        # Aucune retenue volontaire → le push est tenté normalement (et
        # échoue proprement, dépôt distant inexistant — pas un push_ok=None).
        assert res["push_ok"] is False, (
            f"push_ok attendu False (tentative normale, dépôt distant "
            f"inexistant), pas None (retenue) : {res}")
        assert res["commande_manuelle"] == f"cd {rep} && git push -u origin master"

        assert (rep / ".git").exists(), "git init n'a pas créé .git"
        # venv/ et __pycache__/ ne doivent pas être suivis par git.
        suivis = subprocess.run(
            ["git", "ls-files"], cwd=rep,
            capture_output=True, text=True).stdout.splitlines()
        assert not any(f.startswith("venv/") or f.startswith("__pycache__/")
                      for f in suivis), (
            f"venv/__pycache__ ne devraient pas être suivis par git : {suivis}")

    return {"contenu_preexistant": res["contenu_preexistant"],
            "push_ok": res["push_ok"]}


def test_timeout_git_ne_fait_pas_echouer_la_creation():
    """Point 1 de l'issue #258 : un `git push` qui dépasse son timeout doit
    être traité comme un échec normal de l'étape (comme un push refusé par
    le réseau), jamais remonter comme une exception ni bloquer l'appelant.
    Un faux `git` (en tête de PATH) délègue tout au vrai binaire sauf
    `push`, qu'il fait dépasser volontairement le timeout en dormant."""
    import os
    import stat

    if os.name == "nt":
        print("  (ignoré : faux `git` shebang bash utilisé pour simuler un timeout de push, non applicable sous Windows)")
        return {"ignore": True}

    with tempfile.TemporaryDirectory() as tmp:
        rep = Path(tmp) / "projet"
        rep.mkdir()
        bin_dir = Path(tmp) / "bin"
        bin_dir.mkdir()
        faux_git = bin_dir / "git"
        # PATH nettoyé du wrapper SEC-026 avant de chercher le « vrai » git
        # (issue #987) : lancé par un agent, le PATH ambiant commence déjà
        # par ce wrapper — `which git` y résoudrait sinon le WRAPPER, pas le
        # vrai binaire, et faux_git finirait par le rappeler en boucle
        # infinie pour toute commande (init, add, commit…) non-push, chacun
        # ignorant seulement son propre dossier pour chercher « le vrai ».
        env_sans_wrapper = dict(os.environ)
        env_sans_wrapper["PATH"] = path_sans_wrapper_git_sec026(
            env_sans_wrapper.get("PATH", ""))
        vrai_git = subprocess.run(["which", "git"], env=env_sans_wrapper,
                                  capture_output=True, text=True).stdout.strip()
        faux_git.write_text(
            "#!/bin/bash\n"
            'if [ "$1" = "push" ]; then\n'
            "  sleep 2\n"
            "  exit 0\n"
            "fi\n"
            f'exec "{vrai_git}" "$@"\n',
            encoding="utf-8",
        )
        faux_git.chmod(faux_git.stat().st_mode | stat.S_IEXEC | stat.S_IXGRP | stat.S_IXOTH)

        ancien_path = os.environ.get("PATH", "")
        ancien_timeout_push = np.TIMEOUT_GIT_PUSH
        try:
            os.environ["PATH"] = f"{bin_dir}{os.pathsep}{ancien_path}"
            verifier_faux_executables_actifs(bin_dir, ["git"])
            np.TIMEOUT_GIT_PUSH = 0.3
            res = np.initialiser_git(str(rep), DEPOT_INEXISTANT)
        finally:
            os.environ["PATH"] = ancien_path
            np.TIMEOUT_GIT_PUSH = ancien_timeout_push

        assert res["ok"], (
            f"un timeout de push ne doit PAS faire échouer la création : {res}")
        assert res["push_ok"] is False, f"push_ok attendu False après timeout : {res}"
        assert res["commande_manuelle"] == f"cd {rep} && git push -u origin master"

    return {"ok": res["ok"], "push_ok": res["push_ok"]}


def main():
    tests = [
        ("répertoire neuf vide → init + commit + tentative de push",
         test_repertoire_neuf_vide),
        ("déjà un dépôt git → strictement inchangé",
         test_deja_git),
        ("contenu préexistant (issue #258) → init/commit locaux, "
         "aucun push tenté, commande manuelle renvoyée",
         test_contenu_preexistant_pas_de_push),
        ("venv/__pycache__ préexistants mais ignorés par .gitignore "
         "(issue #260) → aucune retenue, push tenté normalement",
         test_venv_ignore_par_gitignore_pas_de_retenue),
        ("timeout de git push (issue #258) → échec normal de l'étape, "
         "pas d'exception, création non bloquée",
         test_timeout_git_ne_fait_pas_echouer_la_creation),
    ]
    echecs = 0
    for nom, fn in tests:
        try:
            rap = fn()
            print(f"  ✓ {nom}  ({rap})")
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
