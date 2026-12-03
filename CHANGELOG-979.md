## 3 décembre 2026 — issue #979

Audit de sécurité #113, règle SEC-010 (aucun secret en dur dans le code) :
`creer_projet_ccw_complet.ps1` déclarait un paramètre `-TopicNtfy` dont la
valeur par défaut était un ancien topic ntfy partagé écrit en clair. C'était
la dernière occurrence de ce défaut dans le code : l'issue #667 l'avait déjà
retiré de `nouveau_projet.py` et rendu `TOPIC_NTFY` facultatif côté watcher
et notifications.

**`creer_projet_ccw_complet.ps1`** — le paramètre `-TopicNtfy` n'a plus de
valeur par défaut (vide s'il n'est pas fourni, comme `#667`). L'étape 2/3
remplace toujours le placeholder `###TOPIC_NTFY_A_DEFINIR###`, y compris par
une chaîne vide quand aucun topic n'est donné (`TOPIC_NTFY` vide dans le
`.conf`, jamais le texte du placeholder) ; le message affiché distingue
désormais « TOPIC_NTFY défini à … » et « TOPIC_NTFY laissé vide — ntfy
désactivé ».

**`tests/test_topic_ntfy_ccw_complet_979.py`** (nouveau) — garde-fou
statique : plus de valeur par défaut codée en dur pour `-TopicNtfy`, message
d'étape distinguant les deux cas, et absence de l'ancien topic dans tout
fichier suivi par git (hors `CHANGELOG*.md`).
