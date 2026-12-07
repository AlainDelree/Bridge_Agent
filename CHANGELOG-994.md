## 7 décembre 2026 — issue #994

Onglet « En attente » : chaque ligne affiche désormais, discrètement en bas
(une petite zone de texte grisé entre les flèches ↑/↓ et Lancer/Supprimer),
le nom exact du fichier présent dans `issues_inbox/en_attente/` — y compris
pour un bloc issu d'un lot découpé ou un fichier `RELANCE` — pour qu'Alain
puisse vérifier sans ambiguïté qu'il correspond à ce dont Claude Chat lui
parle, sans avoir à ouvrir le fichier.

**`static/js/attente.js`** — nouvelle fonction pure `texteNomFichierAttente(item)`
qui reprend `item.id` tel quel (déjà le nom de fichier réel, voir
`app/issues_inbox.py::_lire_item_attente`, `"id": chemin.name`) — jamais
recalculé ni déduit du titre. `construireLigneDOM` pose un `<span
class="attente-nom-fichier">` entre `.attente-deplacement` et
`.attente-actions-principales` (dans `.attente-actions`, inséré en DOM après
coup, pas dans `markupActionsAttente()` qui reste une fonction pure sans
accès à `item` et dont les tests existants vérifient la structure exacte) —
`textContent` et `title` posés avec le même nom complet.

**`static/css/attente.css`** — nouvelle règle `.attente-nom-fichier` :
`flex:1 1 auto` + `min-width:40px` pour se placer dans l'espace libre entre
les deux groupes de boutons (`justify-content:space-between` déjà en place
sur `.attente-actions`), texte tronqué avec `text-overflow:ellipsis` sur une
seule ligne, petite taille (`11px`), gris discret (`#9a978f`), sans toucher
au reste de la disposition de la ligne. Le texte DOM complet reste toujours
présent (seul l'affichage est coupé) : la sélection/copie n'est jamais
tronquée, et le nom complet apparaît au survol via l'attribut `title`. Le
`flex-wrap` déjà présent sur `.attente-actions` absorbe le cas d'un écran
trop étroit (passage en plusieurs lignes plutôt qu'un chevauchement).

**Tests** — `static/js/tests/attente.test.js` : cinq nouveaux cas pour
`texteNomFichierAttente` (nom simple, suffixe de bloc découpé `--N`, fichier
`RELANCE`, id absent/vide, item absent). Suite JS complète (667 tests)
vérifiée verte ; suites Python touchant `en_attente/` (`test_champ_attente_713`,
`test_titre_relance_attente_953`, `test_decoupage_lot_en_attente_855`,
`test_ordre_attente_819`, 57 tests) vérifiées vertes — aucun fichier Python
modifié par cette issue (affichage seul, aucun changement de comportement
du watcher ni du contenu des fichiers).

**Documentation** — `BRIDGE_AGENT_DOC.md` §3.16 : une phrase ajoutée
décrivant ce nouvel affichage (emplacement, cas lot découpé/RELANCE).
