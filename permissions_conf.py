"""permissions_conf.py — droits 600 sur les fichiers .conf du bridge (issue
#967, suite au premier audit de Bridge_Agent — #113 de Diagnostique_Programme).

`configs/*.conf` (un par projet) et `identite_locale.conf` contiennent des
réglages propres à la machine, dont les topics de notification : ils n'ont
pas à être lisibles par les autres comptes du poste. Même principe que
`configs/secret_notifications.bin` (issue #962, app/secret_notifications.py) :
`os.chmod` est sans effet réel sous Windows/NTFS, jamais une erreur pour
autant (code partagé avec CCW) — pas besoin de garde `os.name == "nt""
explicite, ce best-effort suffit partout.

Utilisé par nouveau_projet.py (création), app/projets.py et
app/projet_ccw.py (réécriture depuis l'interface), et watcher.py
(restauration du garde-fou #318, resserrement au démarrage de new_issue.py).
"""

import os
from pathlib import Path


def ecrire_conf_600(chemin: Path, contenu: str, encoding: str = "utf-8") -> None:
    """Crée ou réécrit `chemin` avec des droits 600 posés dès la création par
    `os.open` lui-même (jamais un `chmod` après coup) : aucune fenêtre où le
    fichier existerait avec des droits plus permissifs, même brièvement. Un
    fichier déjà existant est tronqué en place (`O_CREAT` sans `O_EXCL`) —
    ses droits ne changent alors pas via `os.open` seul (le `mode` n'est
    appliqué qu'à la création réelle de l'inode), d'où l'appel systématique à
    `restreindre_a_600` ci-dessous en complément, qui couvre ce cas."""
    chemin.parent.mkdir(parents=True, exist_ok=True)
    descripteur = os.open(str(chemin), os.O_CREAT | os.O_WRONLY | os.O_TRUNC, 0o600)
    with os.fdopen(descripteur, "w", encoding=encoding) as f:
        f.write(contenu)
    restreindre_a_600(chemin)


def restreindre_a_600(chemin: Path) -> None:
    """Pose les droits 600 sur un fichier déjà existant, best-effort : sans
    effet réel sous Windows/NTFS, jamais d'erreur levée pour autant."""
    try:
        os.chmod(chemin, 0o600)
    except OSError:
        pass
