#!/usr/bin/env python3
"""Test — issue #981 (SEC-026) : lancer les agents sans accès GitHub et
refuser techniquement tout `git push` venant d'un agent.

Contexte complet : docs/contexte/lancement_agent.md. Avant cette issue,
l'agent (Claude Code lancé par watcher.py en MODE_ECRITURE/MODE_LECTURE_
ACTIVE, `--dangerously-skip-permissions`) recevait une COPIE INTÉGRALE de
l'environnement du watcher — donc, sur l'installation d'Alain, les mêmes
identifiants GitHub personnels que lui (gh authentifié par trousseau, aide
d'identification git `!gh auth git-credential` pour github.com dans
~/.gitconfig). L'interdiction de `git push` ne reposait que sur une
consigne de prompt.

Couvre :
1. `watcher._env_github_neutralise()` — logique pure : retire GH_TOKEN/
   GITHUB_TOKEN, pose GH_CONFIG_DIR vers un dossier dédié toujours vide,
   réinitialise `credential.helper` via GIT_CONFIG_COUNT/KEY/VALUE, et met
   le wrapper `git` sans push en tête de PATH — sans muter le dict reçu.
2. Le wrapper `scripts/git_wrapper_sans_push/git` lui-même, par un vrai
   `git push` lancé en sous-process contre un dépôt distant LOCAL
   TEMPORAIRE (jamais GitHub) :
     - échoue quand son PATH commence par le dossier du wrapper (= environ-
       nement d'un agent) — y compris la forme détournée `git -C <dossier>
       push` ;
     - réussit avec un PATH normal (= environnement d'Alain, jamais touché) ;
     - les commandes git NON-push passent toujours par le wrapper sans
       changement de comportement ;
     - un commit fait via le wrapper déclenche bien un crochet
       `post-commit` (celui de Relecture_Bridge), exactement comme un
       commit fait sans le wrapper — condition impérative de l'issue #981.
3. Câblage dans `lancer_claude` (lecture de source, même précaution que
   tests/test_avertissement_gh_token_882.py::test_vues_transmet_...) :
   le nettoyage ne s'applique qu'en MODE_ECRITURE/MODE_LECTURE_ACTIVE, sur
   POSIX, et JAMAIS pour le TYPE « chef ».

Non couvert par ces tests automatiques (voir le rapport de clôture de
l'issue #981) : lancement réel d'un agent Claude Code avec cet environnement
nettoyé (essai manuel impératif, point 6 de l'issue) ; neutralisation de
l'agent SSH (hors périmètre, non demandé — le wrapper bloque `git push`
quel que soit le protocole, SSH compris).

Exécution :  python3 -m pytest tests/test_lancement_sans_github_981.py
         ou  python3 tests/test_lancement_sans_github_981.py
"""

import os
import subprocess
import sys
import tempfile
from pathlib import Path

RACINE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(RACINE))

import watcher  # noqa: E402
from conftest import path_sans_wrapper_git_sec026  # noqa: E402

WRAPPER_DIR = watcher.DOSSIER_GIT_WRAPPER_SANS_PUSH
EST_POSIX = os.name != "nt"


# ─── 1. watcher._env_github_neutralise() — logique pure ────────────────────

def test_retire_gh_token_et_github_token():
    env = watcher._env_github_neutralise({"GH_TOKEN": "x", "GITHUB_TOKEN": "y", "AUTRE": "z"})
    assert "GH_TOKEN" not in env
    assert "GITHUB_TOKEN" not in env
    assert env["AUTRE"] == "z"


def test_pose_gh_config_dir_dedie_et_vide():
    env = watcher._env_github_neutralise({})
    assert env.get("GH_CONFIG_DIR") == str(watcher.DOSSIER_GH_VIDE)
    dossier = Path(env["GH_CONFIG_DIR"])
    assert dossier.is_dir()
    assert list(dossier.iterdir()) == [], (
        "GH_CONFIG_DIR doit rester un dossier vide — toute entrée dedans "
        "serait une config/jeton gh résiduel.")


def test_reinitialise_credential_helper_par_config_cmdline():
    env = watcher._env_github_neutralise({})
    assert env.get("GIT_CONFIG_COUNT") == "1"
    assert env.get("GIT_CONFIG_KEY_0") == "credential.helper"
    assert env.get("GIT_CONFIG_VALUE_0") == ""


def test_prepend_wrapper_sans_push_au_path():
    env = watcher._env_github_neutralise({"PATH": "/usr/bin"})
    assert env["PATH"].startswith(str(WRAPPER_DIR) + os.pathsep)
    assert env["PATH"].endswith("/usr/bin")


def test_ne_mute_pas_le_dict_recu():
    original = {"GH_TOKEN": "x"}
    watcher._env_github_neutralise(original)
    assert original == {"GH_TOKEN": "x"}, "doit retourner une COPIE, jamais muter l'argument"


# ─── 2. Wrapper git réel, sous-process, dépôt distant LOCAL temporaire ──────

def _preparer_depots(tmp: Path) -> tuple[Path, Path]:
    """Un dépôt local avec un commit, et un dépôt bare local qui joue le rôle
    de « remote » — jamais GitHub, conformément à l'issue #981 point 5."""
    local = tmp / "local"
    bare = tmp / "remote_bare.git"
    subprocess.run(["git", "init", "-q", "-b", "main", str(bare), "--bare"], check=True)
    subprocess.run(["git", "init", "-q", "-b", "main", str(local)], check=True)
    subprocess.run(["git", "-C", str(local), "config", "user.email", "t@example.com"], check=True)
    subprocess.run(["git", "-C", str(local), "config", "user.name", "Test"], check=True)
    (local / "a.txt").write_text("hello\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(local), "add", "a.txt"], check=True)
    subprocess.run(["git", "-C", str(local), "commit", "-q", "-m", "premier commit"], check=True)
    subprocess.run(["git", "-C", str(local), "remote", "add", "origin", str(bare)], check=True)
    return local, bare


def _env_avec_wrapper_en_tete() -> dict:
    """PATH nettoyé de toute copie préexistante du wrapper (issue #987) avant
    de poser WRAPPER_DIR en tête : lancé par un agent, le PATH ambiant porte
    déjà la copie de production du wrapper (watcher._env_github_neutralise) —
    en reposer une seconde (celle de CE dépôt, chemin différent dans un
    worktree) sans ce nettoyage crée une boucle d'exec infinie entre les
    deux copies pour toute commande non-push (chacune ignore seulement son
    propre dossier en cherchant le « vrai » git, et retrouve l'autre)."""
    env = dict(os.environ)
    path_propre = path_sans_wrapper_git_sec026(env.get("PATH", ""))
    env["PATH"] = f"{WRAPPER_DIR}{os.pathsep}{path_propre}"
    return env


def _env_normal_sans_neutralisation_agent() -> dict:
    """Environnement de push « normal » (celui d'Alain), construit
    explicitement plutôt que lu dans os.environ (issue #987) : lancé par un
    agent, os.environ porte déjà la neutralisation SEC-026 (wrapper en tête
    de PATH, GH_CONFIG_DIR vide, credential.helper réinitialisé) — le
    recopier tel quel ne simule plus du tout l'environnement normal
    qu'il est censé représenter. Retire donc ces artefacts s'ils sont
    présents ; dans le terminal normal d'Alain (aucun artefact présent),
    le résultat est identique à dict(os.environ)."""
    env = dict(os.environ)
    env["PATH"] = path_sans_wrapper_git_sec026(env.get("PATH", ""))
    for cle in ("GH_CONFIG_DIR", "GIT_CONFIG_COUNT", "GIT_CONFIG_KEY_0", "GIT_CONFIG_VALUE_0"):
        env.pop(cle, None)
    return env


def test_wrapper_absent_sans_cette_issue_le_push_reussirait():
    # Garde-fou de cohérence : si ce fichier disparaît un jour, le test
    # suivant deviendrait un faux positif silencieux plutôt qu'une erreur
    # claire — on vérifie donc d'abord qu'il existe bien.
    assert WRAPPER_DIR.is_dir(), f"{WRAPPER_DIR} doit exister (scripts/git_wrapper_sans_push/git)"
    assert (WRAPPER_DIR / "git").is_file()
    assert os.access(WRAPPER_DIR / "git", os.X_OK)


def test_push_echoue_avec_environnement_d_agent():
    if not EST_POSIX:
        print("  (ignoré : wrapper bash non applicable sous Windows)")
        return
    with tempfile.TemporaryDirectory() as tmp:
        local, bare = _preparer_depots(Path(tmp))
        resultat = subprocess.run(
            ["git", "push", "origin", "main"], cwd=str(local),
            env=_env_avec_wrapper_en_tete(), capture_output=True, text=True)
        assert resultat.returncode != 0, "le push aurait dû être refusé par le wrapper"
        assert "SEC-026" in resultat.stderr
        # Rien n'a atteint le dépôt distant.
        refs = subprocess.run(["git", "-C", str(bare), "branch"], capture_output=True, text=True)
        assert "main" not in refs.stdout


def test_push_echoue_meme_detourne_avec_dash_c():
    if not EST_POSIX:
        print("  (ignoré : wrapper bash non applicable sous Windows)")
        return
    with tempfile.TemporaryDirectory() as tmp:
        local, bare = _preparer_depots(Path(tmp))
        resultat = subprocess.run(
            ["git", "-C", str(local), "push", "origin", "main"], cwd=tmp,
            env=_env_avec_wrapper_en_tete(), capture_output=True, text=True)
        assert resultat.returncode != 0, "git -C <dossier> push doit aussi être refusé"


def test_push_reussit_avec_environnement_normal_d_alain():
    # env explicitement reconstruit, pas dict(os.environ) tel quel (issue
    # #987) : lancé par un agent, os.environ porte déjà la neutralisation
    # SEC-026 — le push y échouerait pour la même raison que le test
    # précédent, ce qui ne dirait rien de l'environnement normal visé ici.
    with tempfile.TemporaryDirectory() as tmp:
        local, bare = _preparer_depots(Path(tmp))
        resultat = subprocess.run(
            ["git", "push", "origin", "main"], cwd=str(local),
            env=_env_normal_sans_neutralisation_agent(), capture_output=True, text=True)
        assert resultat.returncode == 0, resultat.stderr
        refs = subprocess.run(["git", "-C", str(bare), "branch"], capture_output=True, text=True)
        assert "main" in refs.stdout


def test_commande_non_push_fonctionne_normalement_via_wrapper():
    if not EST_POSIX:
        print("  (ignoré : wrapper bash non applicable sous Windows)")
        return
    with tempfile.TemporaryDirectory() as tmp:
        local, _bare = _preparer_depots(Path(tmp))
        resultat = subprocess.run(
            ["git", "log", "--oneline", "-1"], cwd=str(local),
            env=_env_avec_wrapper_en_tete(), capture_output=True, text=True)
        assert resultat.returncode == 0
        assert "premier commit" in resultat.stdout


def test_commit_via_wrapper_declenche_toujours_post_commit():
    if not EST_POSIX:
        print("  (ignoré : wrapper bash non applicable sous Windows)")
        return
    with tempfile.TemporaryDirectory() as tmp:
        local, _bare = _preparer_depots(Path(tmp))
        temoin = Path(tmp) / "post_commit_temoin.log"
        hook = local / ".git" / "hooks" / "post-commit"
        hook.write_text(f"#!/bin/bash\necho tire >> {temoin}\n", encoding="utf-8")
        hook.chmod(0o755)
        (local / "a.txt").write_text("hello\nencore\n", encoding="utf-8")
        env = _env_avec_wrapper_en_tete()
        subprocess.run(["git", "add", "a.txt"], cwd=str(local), env=env, check=True)
        resultat = subprocess.run(
            ["git", "commit", "-q", "-m", "second commit via wrapper"],
            cwd=str(local), env=env, capture_output=True, text=True)
        assert resultat.returncode == 0, resultat.stderr
        assert temoin.is_file(), (
            "le crochet post-commit (Relecture_Bridge) doit se déclencher même "
            "pour un commit fait via le wrapper git sans push (issue #981)")


# ─── 3. Câblage dans lancer_claude (lecture de source) ─────────────────────

def test_nettoyage_scope_ecriture_et_lecture_active_hors_chef():
    contenu = (RACINE / "watcher.py").read_text(encoding="utf-8")
    assert 'and mode in (MODE_ECRITURE, MODE_LECTURE_ACTIVE)' in contenu
    assert 'and type_issue_lancement != "chef"' in contenu
    assert 'os.name != "nt"' in contenu
    assert "env_resultant = _env_github_neutralise(env_resultant)" in contenu


def test_instruction_gh_issue_create_conditionnee_au_type_chef():
    contenu = (RACINE / "watcher.py").read_text(encoding="utf-8")
    assert 'if type_issue_lancement == "chef":' in contenu
    assert "Tu n'as plus accès à `gh` ni à GitHub depuis cet agent" in contenu


def main() -> int:
    import inspect
    import types
    tests = [(n, f) for n, f in globals().items()
             if n.startswith("test_") and isinstance(f, types.FunctionType)]
    echecs = 0
    for nom, fn in tests:
        params = inspect.signature(fn).parameters
        if "tmp_path" in params or "monkeypatch" in params:
            print(f"  · {nom} (ignoré hors pytest — nécessite un fixture)")
            continue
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
    print("\n✅ Tous les scénarios directement exécutables passent (lancer pytest pour la couverture complète).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
