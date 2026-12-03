## 3 décembre 2026 — issue #976

Dans l'onglet « En attente », la rangée d'actions de chaque carte collait les
flèches ↑/↓ (réordonnancement, issue #819) directement contre « Lancer » et
« Supprimer » : Alain craignait de cliquer sur « Lancer » par erreur en
voulant déplacer une issue, alors que les flèches n'ont aucun rapport
fonctionnel avec ces deux boutons.

**`static/js/attente.js`** — `construireLigneDOM()` : la rangée `.attente-
actions` de chaque ligne délègue désormais son contenu à une nouvelle
fonction pure exportée `markupActionsAttente()`, qui regroupe les quatre
boutons en deux conteneurs distincts : `.attente-deplacement` (↑/↓) et
`.attente-actions-principales` (Lancer/Supprimer) — mêmes éléments, mêmes
libellés, mêmes infobulles, même ordre d'affichage, aucun changement de
`data-action` ni de comportement (déplacement/lancement/suppression
inchangés, délégation d'événements de `installerDelegation()` non touchée).

**`static/css/attente.css`** — `.attente-actions` passe de `justify-content:
flex-end` (tout à droite) à `justify-content:space-between` avec `flex-wrap:
wrap`, pour que `.attente-deplacement` (flèches) se retrouve à gauche et
`.attente-actions-principales` (Lancer/Supprimer) à droite, séparés par un
espace réel. À fenêtre étroite, les deux groupes passent sur deux lignes
(même `gap`) plutôt que de se chevaucher ou de redevenir côte à côte.
L'état désactivé de la flèche du haut sur la première issue (et de la
flèche du bas sur la dernière, `decisionDeplacementAttente`) est inchangé.

**Tests** (`static/js/tests/attente.test.js`) : import de `markup
ActionsAttente`, trois nouveaux tests structurels sur la chaîne HTML qu'elle
produit (flèches avant Lancer/Supprimer, dans deux conteneurs distincts ;
libellés/infobulles/`data-action` inchangés) — aucun test visuel/pixel.
Suite JS complète (`node --test static/js/socle/tests/ static/js/tests/`) :
705 passés, aucune régression. Suite Python non concernée (aucun fichier
`.py` modifié) : non relancée.

`CONTEXTE.md` non modifié (changement d'affichage pur, aucune règle ni
convention ni architecture concernée).
