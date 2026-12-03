## 4 décembre 2026 — issue #980

`CONTEXTE.md` approchait le plafond d'injection de 4000 caractères (3984,
16 de marge) avec l'index des fichiers de domaine en toute fin de fichier —
le premier contenu tronqué en cas de dépassement. Section « Architecture »
allégée : le détail des modules `app/`, déjà tenu à jour dans
`ARCHITECTURE.md` §1-2, et le comportement du watcher (`git pull
--ff-only`, verrou d'instance), déjà documenté dans `BRIDGE_AGENT_DOC.md`
§1, sont désormais cités par renvoi direct au lieu d'être recopiés.
Retrait des numéros d'issue qui ne servaient qu'à dater une règle sans
aider l'agent (`audit #113, #966` sur les dépendances épinglées, `issue
#901` sur le mode interactif) et de la convention `#Titre:` déjà
documentée en §11. Taille finale : 3236 caractères (marge ~764 avant le
plafond). Aucun fichier de domaine créé : tout le détail déplacé était
déjà couvert par `ARCHITECTURE.md` ou `BRIDGE_AGENT_DOC.md`, donc l'index
cite directement ces sections plutôt qu'un nouveau fichier.
