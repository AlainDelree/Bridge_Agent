"""Secret partagé des routes /notifier-* (issue #962, suite au premier audit
de Bridge_Agent — #113 de Diagnostique_Programme, règles SEC-015 et SEC-029).

Ces sept routes (`/notifier-fin-issue`, `/notifier-debut-issue`,
`/notifier-fichier-recu`, `/notifier-creation-issue`,
`/notifier-fichier-refuse`, `/notifier-case-decochee`,
`/notifier-issue-a-surveiller`) ne sont appelées QUE par des scripts locaux
(`scripts/traitement_fin.py`, `scripts/watcher_issues_inbox.py`, et
`watcher.py` via `traitement_fin.notifier_fin_issue`/`notifier_debut_issue`).
Le contrôle d'adresse/d'en-têtes (`app/garde_notifier.py`) ne suffit pas à
lui seul : en `--externe`, le tunnel cloudflared tourne SUR cette même
machine, donc ses requêtes relayées arrivent elles aussi depuis la boucle
locale (voir le commentaire de `_adresse_cliente` dans `app/auth.py`). Ce
secret partagé, connu seulement du serveur et des scripts locaux, ferme
cette porte.

Propre à CHAQUE MACHINE, jamais partagé entre elles (décision d'Alain) :
`watcher.py` et ces scripts sont le MÊME code sur le ThinkPad (CCL) et sur
le PC Windows (CCW), mais chaque machine a son propre couple `new_issue`/
watcher — un appel vers `http://localhost:5100/...` vise toujours
l'interface de LA MÊME machine. Chaque installation génère donc son propre
fichier, jamais committé, jamais recopié d'une machine à l'autre.

Nom volontairement SANS extension `.conf`
(`configs/secret_notifications.bin`, même dossier que
`configs/secret_key.bin`, issue #676) : le garde-fou de `watcher.py`
(`_empreinte_configs`/`_restaurer_configs_modifies`, issue #318) ne
surveille QUE `configs/*.conf` — un fichier `.conf` serait pris pour un
réglage de projet et restauré ou signalé à tort à la fin de chaque
traitement mode_write.
"""

import os
import secrets
from pathlib import Path

RACINE = Path(__file__).resolve().parent.parent
FICHIER_SECRET_NOTIFICATIONS = RACINE / "configs" / "secret_notifications.bin"

TAILLE_SECRET_OCTETS = 32


def assurer_secret_notifications(chemin: Path = FICHIER_SECRET_NOTIFICATIONS) -> None:
    """Crée `chemin` avec des octets aléatoires si absent, directement avec
    des droits 600 — création EXCLUSIVE (`os.O_CREAT | os.O_EXCL`, le mode
    posé par `os.open` lui-même, jamais par un `chmod` après coup) : aucune
    fenêtre où le fichier existerait en clair avec des droits plus
    permissifs, même brièvement. Si le fichier existe déjà avec d'autres
    permissions, les resserre à 600 — best-effort : `os.chmod` n'a aucun
    effet réel sous Windows/NTFS (comme pour `configs/secret_key.bin`,
    issue #676), sans lever d'erreur pour autant."""
    chemin.parent.mkdir(parents=True, exist_ok=True)
    try:
        descripteur = os.open(str(chemin), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except FileExistsError:
        try:
            os.chmod(chemin, 0o600)
        except OSError:
            pass
        return
    with os.fdopen(descripteur, "wb") as f:
        f.write(secrets.token_bytes(TAILLE_SECRET_OCTETS))


def lire_secret_notifications(chemin: Path = FICHIER_SECRET_NOTIFICATIONS) -> bytes | None:
    """Relit le secret À CHAQUE appel, jamais mis en cache en mémoire : ni
    l'ordre de démarrage entre `new_issue.py` et les scripts, ni une
    régénération manuelle du fichier ne doivent exiger un redémarrage.
    Retourne None si le fichier est absent, illisible, ou vide — un fichier
    vide n'est JAMAIS traité comme un secret valide."""
    try:
        contenu = chemin.read_bytes()
    except OSError:
        return None
    return contenu if contenu else None
