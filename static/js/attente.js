// attente.js — onglet « En attente » : issues mises de côté par le champ
// d'en-tête ATTENTE avant leur création (issue #713, interface issue #714).
//
// RESPONSABILITÉ
//   Liste des éléments de issues_inbox/en_attente/ (GET /issues-attente),
//   actions « Lancer » (POST /issues-attente/lancer) et « Supprimer » (POST
//   /issues-attente/supprimer, après confirmation — suppression définitive,
//   aucun archivage). Alain seul juge si la CONDITION affichée est remplie :
//   « Lancer » ne vérifie rien (hors périmètre de cette issue, cf. le corps
//   de l'issue #714) ; l'issue lancée rejoint ensuite le circuit normal et
//   apparaît dans Résultats par le chemin habituel (création, événement SSE
//   creation_issue) — pas de changement d'onglet automatique ici.
//
//   Ordre manuel (issue #819) : boutons ↑/↓ par ligne (POST
//   /issues-attente/deplacer, {id, sens}) — l'ordre choisi est persisté
//   côté serveur (app/issues_inbox.py::fusionner_ordre_attente), survit au
//   rechargement et au redémarrage de new_issue.py. Succès → rechargement
//   complet de la liste (chargerListeAttente), le serveur restant la seule
//   source de vérité de l'ordre.
//
// BADGE — compteur suivant le sondage déjà en place (issue #705 : une mise à
// jour uniquement par événements peut être manquée). static/js/resultats.js
// pousse déjà nb_en_attente ET signature_attente (issue #713, puis #825 pour
// la signature ; GET /issues-inbox/etat) dans store.issuesInbox.nbEnAttente/
// .signatureAttente à chaque cycle de rafraichirInbox() ; ce module s'y
// abonne pour mettre à jour le badge et, si l'onglet « En attente » est
// actuellement ouvert, recharger la liste dès que l'UN OU L'AUTRE change
// (fautRechargerAttente ci-dessous) — la signature couvre le remplacement
// d'un fichier sous le même nom, que le seul compteur ne détecte pas.
// Aucun polling dédié supplémentaire.
//
// INITIALISATION : initAttente() est appelée une fois par index.js (import
// direct, comme initJournal()/initialiserCcw()) ; elle installe la
// délégation des boutons Lancer/Supprimer et les deux abonnements au store
// (activation de l'onglet, compteur en_attente). Pas d'entrée dans
// onglets.js::initialisationsPour — ce module réagit directement à
// store.ongletActif, comme resultats.js (issue #632).

import { store } from './socle/store.js';
import { api } from './socle/api.js';
import { toasts } from './socle/toasts.js';
import * as dom from './socle/dom.js';
import { appelerAncien } from './socle/pont.js';
import { copierTexteConnu, signalerEchecCopie } from './resultats_coches.js';
import { formaterDuree } from './resultats.js';

// ─────────────────────────────────────────────────────────────────────────────
// LOGIQUE PURE (testée sous Node — voir static/js/tests/attente.test.js)
//    Aucune dépendance au DOM ni au réseau.
// ─────────────────────────────────────────────────────────────────────────────

/** "JJ/MM/AAAA HH:MM" en heure locale, à partir d'un objet Date (pas d'un
 *  epoch — la conversion epoch→Date reste à l'appelant, cf. descriptionLigneAttente
 *  ci-dessous) ; chaîne vide si `dateObj` est absent/falsy. */
export function formaterDateAttente(dateObj) {
  if (!dateObj) return '';
  const pad = (n) => String(n).padStart(2, '0');
  return pad(dateObj.getDate()) + '/' + pad(dateObj.getMonth() + 1) + '/' + dateObj.getFullYear()
       + ' ' + pad(dateObj.getHours()) + ':' + pad(dateObj.getMinutes());
}

// Faut-il afficher le badge « nombre d'éléments en attente » sur l'onglet
// (issue #714, § tâche demandée : visible seulement si > 0, rien d'affiché
// sinon). Logique pure, testée sous Node.
export function decisionBadgeAttente(nb) {
  const n = Number(nb) || 0;
  return n > 0 ? { afficher: true, texte: String(n) } : { afficher: false, texte: '' };
}

// Les boutons monter/descendre d'une ligne (issue #819) — la première ligne
// ne peut pas monter, la dernière ne peut pas descendre. Logique pure,
// testée sous Node : `index`/`total` sont la position de l'élément et le
// nombre total d'éléments affichés (fournis par rendreListe ci-dessous).
export function decisionDeplacementAttente(index, total) {
  return { peutMonter: index > 0, peutDescendre: index < total - 1 };
}

// Descriptif d'affichage d'une ligne (titre/projet/date/condition), avec les
// replis explicites demandés par l'issue (titre/condition jamais vides à
// l'écran). `item` = {id, titre, projet, date, condition, relance_numero}
// tel que renvoyé par GET /issues-attente (voir
// app/issues_inbox.py::_lire_item_attente).
// `projetAffiche` (issue #728) : repli « projet inconnu » pour la pastille
// nominative quand le projet est vide — un bloc issu d'un fichier découpé en
// lot peut en théorie arriver ici sans PROJET (cf. decouper_corps_en_blocs,
// scripts/watcher_issues_inbox.py : le contenu avant le premier #Titre: n'
// appartient à aucun bloc). `projet` reste la valeur brute (vide incluse).
//
// `relance_numero` (issue #953) : un fichier de relance (en-tête `| RELANCE
// | #N |`, déposé directement dans en_attente/) n'a jamais de `#Titre:` —
// sans ce champ, sa carte affichait « (sans titre) » et « Condition :
// (aucune condition) », impossible à rattacher à une issue sans l'ouvrir.
// Un numéro lisible (entier) distingue ce cas : titre → « Relance #N », et
// la ligne de condition devient un libellé dédié plutôt que la case
// générique — SAUF si ce même fichier porte aussi une vraie condition
// ATTENTE (rare mais possible), alors affichée normalement comme pour toute
// autre issue. Numéro absent/illisible (relance_numero non entier, y
// compris pour un fichier qui n'est pas une relance) → replis inchangés.
export function descriptionLigneAttente(item) {
  const it = item || {};
  const numeroRelance = Number.isInteger(it.relance_numero) ? it.relance_numero : null;
  const condition = it.condition || '';
  const titre = numeroRelance !== null ? ('Relance #' + numeroRelance) : (it.titre || '(sans titre)');
  // « aucune condition » (issue #855), pas « condition non précisée » :
  // un bloc sans champ ATTENTE (dépôt manuel direct dans en_attente/, hors
  // circuit du champ ATTENTE lui-même) n'a simplement RIEN à préciser, ce
  // n'est pas une donnée manquante/corrompue.
  const ligneCondition = (numeroRelance !== null && !condition)
    ? ('🔄 Relance de l\'issue #' + numeroRelance + ' : sera exécutée au lancement')
    : ('⏳ Condition : ' + (condition || '(aucune condition)'));
  return {
    titre,
    projet: it.projet || '',
    projetAffiche: it.projet || 'projet inconnu',
    date: formaterDateAttente(it.date ? new Date(it.date * 1000) : null),
    condition: condition || '(aucune condition)',
    ligneCondition,
  };
}

// ─── Pastille durée typique / durée maximale (issue #842) ─────────────────
// Même esprit que la pastille « ≈ … » des issues en cours (voir
// static/js/resultats.js::calculerBadgeEstimation) et le MÊME formatage de
// durée (formaterDuree, importé ci-dessus, jamais reproduit ici) : la durée
// maximale possible est le TIMEOUT par tentative × le nombre de tentatives
// du projet (ex. 3 × 40min → 120min), ou « infini » pour une issue critique
// (priorité haute ou critique, retry sans limite — cf. app/issues_inbox.py::
// _lire_item_attente, champ `critique`). `item` = élément renvoyé par GET
// /issues-attente, enrichi des champs timeout_s/max_essais/critique/
// duree_max_s/duree_typique_s.
//
// Rendu en trois morceaux (`prefixe`/`infini`/`suffixe`) plutôt qu'une seule
// chaîne : le mot « infini » porte sa PROPRE classe CSS (PASTILLE_CLASSE_INFINI,
// posée par construireLigneDOM ci-dessous) — distincte du reste du texte,
// pour rester identifiable même sans la couleur rouge (texte en gras, cf.
// static/css/attente.css), conformément à l'exigence de contraste de
// l'issue #842 (le rouge ne doit jamais être le SEUL porteur de
// l'information).
export const PASTILLE_CLASSE_INFINI = 'pastille-duree-infini';

export function descriptionPastilleDureeAttente(item) {
  const it = item || {};
  const typiqueConnue = typeof it.duree_typique_s === 'number' && Number.isFinite(it.duree_typique_s);
  const maxConnue = typeof it.timeout_s === 'number' && typeof it.max_essais === 'number';
  const prefixe = typiqueConnue ? '≈ ' + formaterDuree(it.duree_typique_s) + ' · ' : '';
  const titreTypique = typiqueConnue
    ? 'Durée typique (≈) observée sur les issues comparables du même projet, type, mode et '
    + 'complexité. '
    : '';

  if (it.critique) {
    return {
      classe: 'pastille-duree-attente',
      prefixe,
      infini: true,
      suffixe: '',
      titre: titreTypique + 'Issue critique (priorité haute ou critique) : reprise à chaque '
           + 'cycle, sans limite de tentatives — aucune durée maximale.',
    };
  }
  if (maxConnue) {
    const duree_max_s = it.timeout_s * it.max_essais;
    return {
      classe: 'pastille-duree-attente',
      prefixe,
      infini: false,
      suffixe: 'max ' + formaterDuree(duree_max_s),
      titre: titreTypique + 'Durée maximale possible (max) : ' + it.max_essais
           + ' tentatives de ' + formaterDuree(it.timeout_s) + ' au maximum.',
    };
  }
  return {
    classe: 'pastille-duree-attente pastille-duree-inconnue',
    prefixe: '',
    infini: false,
    suffixe: 'durée inconnue',
    titre: '',
  };
}

// Texte à copier par le bouton « copier » posé à côté du titre (issue #823,
// pour recopier exactement le titre d'une issue en attente vers le Chat de
// projet — ex. relance #820). Le titre EXACT tel qu'écrit dans le fichier,
// JAMAIS le repli « (sans titre) » de descriptionLigneAttente ci-dessus (le
// copier coller littéralement « (sans titre) » n'aiderait personne) : absent
// (null) si l'élément n'a pas de titre — l'appelant ne doit alors poser aucun
// bouton. Logique pure, testée sous Node.
export function texteACopierAttente(item) {
  const titre = item && item.titre;
  return (titre && String(titre).trim()) ? titre : null;
}

// Nom du fichier affiché discrètement en bas de ligne (issue #994) : Claude
// Chat parle parfois d'une issue en attente par son nom de fichier, parfois
// par son titre — Alain devait jusqu'ici vérifier les deux à la main. `item.id`
// EST déjà le nom de fichier réel dans en_attente/ (voir app/issues_inbox.py::
// _lire_item_attente, `"id": chemin.name`) : repris ici tel quel, JAMAIS
// recalculé/déduit du titre — y compris pour un bloc issu d'un lot découpé
// (nom attribué par decouper_fichiers_lot_attente) ou un fichier RELANCE
// (jamais de #Titre:, voir descriptionLigneAttente ci-dessus). Logique pure,
// testée sous Node.
export function texteNomFichierAttente(item) {
  return (item && item.id) ? String(item.id) : '';
}

// Markup de la rangée d'actions d'une ligne (issue #976) : les flèches ↑/↓
// vivent dans leur PROPRE conteneur (.attente-deplacement), à gauche, séparé
// de .attente-actions-principales (Lancer/Supprimer) à droite — Alain avait
// peur de cliquer sur « Lancer » par erreur en voulant déplacer une issue, les
// flèches n'ayant aucun rapport fonctionnel avec Lancer/Supprimer. La
// séparation visuelle (espace réel entre les deux groupes) vient du CSS
// (.attente-actions: justify-content:space-between, static/css/attente.css)
// ; ordre d'affichage, comportement, libellés et infobulles inchangés.
// Chaîne HTML pure, sans dépendance au DOM — testée sous Node.
export function markupActionsAttente() {
  return '<div class="attente-deplacement">'
    + '<button class="deplacer" data-action="attente-monter" title="Monter">↑</button>'
    + '<button class="deplacer" data-action="attente-descendre" title="Descendre">↓</button>'
    + '</div>'
    + '<div class="attente-actions-principales">'
    + '<button class="primaire" data-action="attente-lancer">Lancer</button>'
    + '<button class="danger" data-action="attente-supprimer">Supprimer</button>'
    + '</div>';
}

// Fond neutre de la pastille nominative quand le projet est vide/inconnu
// (issue #728) — signale l'absence d'identité de projet plutôt que de ne
// rien afficher ; même gris que l'ancien repli de couleurProjet.
const COULEUR_PROJET_INCONNU = '#888';

// Couleur de fond de la pastille nominative : couleur du projet (réutilise
// couleurProjet de l'ancien code via le pont — AUCUNE table de couleurs
// dupliquée ici), ou le gris neutre ci-dessus si le projet est vide.
export function couleurFondPastilleProjet(projet) {
  if (!projet) return COULEUR_PROJET_INCONNU;
  return appelerAncien('couleurProjet', projet) || COULEUR_PROJET_INCONNU;
}

// ─── Couleur de texte selon le fond (issue #728) ───────────────────────────
// Choisit noir ou blanc selon la couleur de fond fournie (formats produits
// par couleurProjet/couleurHashProjet côté app.js : hex #RGB/#RRGGBB ou
// hsl(h, s%, l%)) — celui des deux qui offre le MEILLEUR contraste WCAG,
// même formule que _contraste_avec_noir de palette.py, appliquée ici à la
// couleur déjà calculée plutôt qu'à l'inverse (générer une clarté qui
// garantit le noir). Fond non reconnu → noir (comportement sans régression :
// toutes les couleurs de projet existantes garantissent déjà un contraste
// noir >= 4.5:1, voir palette.py). Logique pure, testée sous Node.
function analyserCouleurFond(couleur) {
  const c = (couleur || '').trim();
  const hex6 = /^#([0-9a-f]{6})$/i.exec(c);
  if (hex6) {
    const n = parseInt(hex6[1], 16);
    return { r: (n >> 16) & 255, g: (n >> 8) & 255, b: n & 255 };
  }
  const hex3 = /^#([0-9a-f]{3})$/i.exec(c);
  if (hex3) {
    const [r, g, b] = hex3[1].split('').map((h) => parseInt(h + h, 16));
    return { r, g, b };
  }
  const hsl = /^hsl\(\s*([\d.]+)\s*,\s*([\d.]+)%\s*,\s*([\d.]+)%\s*\)$/i.exec(c);
  if (hsl) return hslVersRgb(Number(hsl[1]), Number(hsl[2]), Number(hsl[3]));
  return null;
}

function hslVersRgb(h, s, l) {
  const hh = (((h % 360) + 360) % 360) / 360;
  const ss = s / 100;
  const ll = l / 100;
  if (ss === 0) {
    const v = Math.round(ll * 255);
    return { r: v, g: v, b: v };
  }
  const q = ll < 0.5 ? ll * (1 + ss) : ll + ss - ll * ss;
  const p = 2 * ll - q;
  const canal = (t0) => {
    let t = t0;
    if (t < 0) t += 1;
    if (t > 1) t -= 1;
    if (t < 1 / 6) return p + (q - p) * 6 * t;
    if (t < 1 / 2) return q;
    if (t < 2 / 3) return p + (q - p) * (2 / 3 - t) * 6;
    return p;
  };
  return {
    r: Math.round(canal(hh + 1 / 3) * 255),
    g: Math.round(canal(hh) * 255),
    b: Math.round(canal(hh - 1 / 3) * 255),
  };
}

function luminanceRelative({ r, g, b }) {
  const lin = (canal8bits) => {
    const v = canal8bits / 255;
    return v <= 0.03928 ? v / 12.92 : Math.pow((v + 0.055) / 1.055, 2.4);
  };
  return 0.2126 * lin(r) + 0.7152 * lin(g) + 0.0722 * lin(b);
}

export function couleurTexteSurFond(couleurFond) {
  const rgb = analyserCouleurFond(couleurFond);
  if (!rgb) return '#000';
  const l = luminanceRelative(rgb);
  const contrasteNoir = (l + 0.05) / 0.05;
  const contrasteBlanc = 1.05 / (l + 0.05);
  return contrasteNoir >= contrasteBlanc ? '#000' : '#fff';
}

// Interprète l'échec d'un appel /issues-attente/lancer ou /supprimer : ces
// deux routes renvoient un statut HTTP non-2xx sur erreur (400/404/500, voir
// app/issues_inbox.py), donc api.post() lève une ErreurApi dont `.corps` est
// le texte brut de la réponse (JSON ici) — on y relit le champ `erreur` posé
// par le serveur ; à défaut (corps non-JSON, absent) on retombe sur `repli`.
// Logique pure, testée sous Node.
export function messageEchecAttente(erreurApi, repli) {
  if (erreurApi && erreurApi.corps) {
    try {
      const corps = JSON.parse(erreurApi.corps);
      if (corps && corps.erreur) return corps.erreur;
    } catch (e) { /* corps non-JSON : repli */ }
  }
  return repli;
}

// ─────────────────────────────────────────────────────────────────────────────
// RENDU DOM
// ─────────────────────────────────────────────────────────────────────────────

function zoneListe() {
  return document.getElementById('attente-liste');
}

// Remplit la pastille durée (issue #842) à partir de descriptionPastilleDureeAttente
// — `prefixe`/`suffixe` posés en noeuds texte (jamais innerHTML, même règle
// que le reste de ce fichier), « infini » dans son propre <span> pour porter
// sa classe dédiée (PASTILLE_CLASSE_INFINI, cf. static/css/attente.css :
// gras + couleur rouge, le gras seul suffit à le distinguer sans la couleur).
function construirePastilleDuree(pastille, item) {
  if (!pastille) return;
  const desc = descriptionPastilleDureeAttente(item);
  pastille.className = desc.classe;
  pastille.title = desc.titre;
  pastille.textContent = '';
  if (desc.prefixe) pastille.appendChild(document.createTextNode(desc.prefixe));
  if (desc.infini) {
    const spanInfini = document.createElement('span');
    spanInfini.className = PASTILLE_CLASSE_INFINI;
    spanInfini.textContent = 'infini';
    pastille.appendChild(spanInfini);
  } else if (desc.suffixe) {
    pastille.appendChild(document.createTextNode(desc.suffixe));
  }
}

function construireLigneDOM(item, index, total) {
  const desc = descriptionLigneAttente(item);
  const fond = couleurFondPastilleProjet(desc.projet);
  const texte = couleurTexteSurFond(fond);
  const { peutMonter, peutDescendre } = decisionDeplacementAttente(index, total);
  const titreACopier = texteACopierAttente(item);
  const div = document.createElement('div');
  div.className = 'ligne-attente';
  div.dataset.id = item.id;
  div.innerHTML =
    '<div class="attente-entete">'
    + '<span class="pastille-projet"></span>'
    + '<span class="attente-titre"></span>'
    // Bouton « copier » (issue #823) : jamais posé si l'élément n'a pas de
    // titre (titreACopier null) — rien à copier, pas de bouton. Le texte du
    // titre lui-même n'est JAMAIS concaténé ici (voir dataset.titreCopie
    // plus bas, posé en propriété — jamais en innerHTML).
    + (titreACopier
        ? '<button type="button" class="attente-copier-titre" data-action="attente-copier-titre"'
          + ' title="Copier le titre">📋</button>'
        : '')
    + '<span class="pastille-duree-attente"></span>'
    + '<span class="attente-date"></span>'
    + '</div>'
    + '<div class="attente-condition"></div>'
    + '<div class="attente-actions">'
    + markupActionsAttente()
    + '</div>';
  // Texte posé via textContent (jamais innerHTML) : titre/projet/condition
  // viennent du contenu d'un fichier déposé dans issues_inbox/, jamais fiable
  // à injecter tel quel — même précaution que resultats.js (lignes fichier).
  const pastille = div.querySelector('.pastille-projet');
  pastille.style.background = fond;
  pastille.style.color = texte;
  pastille.textContent = desc.projetAffiche;
  div.querySelector('.attente-titre').textContent = desc.titre;
  construirePastilleDuree(div.querySelector('.pastille-duree-attente'), item);
  div.querySelector('.attente-date').textContent = desc.date;
  div.querySelector('.attente-condition').textContent = desc.ligneCondition;
  // Nom du fichier (issue #994) : posé en DOM entre les deux groupes de
  // boutons (.attente-deplacement à gauche, .attente-actions-principales à
  // droite) — PAS dans markupActionsAttente() ci-dessus, qui reste une
  // fonction pure sans accès à `item` et dont les tests existants vérifient
  // la structure exacte. `title` = nom complet (survol), `textContent` = même
  // valeur (sélectionnable/copiable même tronquée visuellement par le CSS,
  // voir .attente-nom-fichier dans static/css/attente.css : le texte DOM
  // sous-jacent reste entier, seul l'affichage est coupé).
  const nomFichier = texteNomFichierAttente(item);
  const spanNomFichier = document.createElement('span');
  spanNomFichier.className = 'attente-nom-fichier';
  spanNomFichier.textContent = nomFichier;
  spanNomFichier.title = nomFichier;
  div.querySelector('.attente-actions')
    .insertBefore(spanNomFichier, div.querySelector('.attente-actions-principales'));
  div.querySelector('[data-action="attente-monter"]').disabled = !peutMonter;
  div.querySelector('[data-action="attente-descendre"]').disabled = !peutDescendre;
  const boutonCopier = div.querySelector('[data-action="attente-copier-titre"]');
  // dataset = propriété DOM (comme textContent plus haut), pas une injection
  // dans le HTML : le navigateur échappe lui-même la valeur de l'attribut.
  if (boutonCopier) boutonCopier.dataset.titreCopie = titreACopier;
  return div;
}

function rendreListe(items) {
  const zone = zoneListe();
  if (!zone) return;
  zone.innerHTML = '';
  if (!items || !items.length) {
    const vide = document.createElement('div');
    vide.className = 'issue-vide';
    vide.textContent = 'Aucune issue en attente';
    zone.appendChild(vide);
    return;
  }
  items.forEach((item, index) => zone.appendChild(construireLigneDOM(item, index, items.length)));
}

// ─── Chargement de la liste (ouverture d'onglet / après chaque action / ─────
//     compteur du badge changé pendant que l'onglet est ouvert) ────────────
let chargementEnCours = false;
export async function chargerListeAttente() {
  if (chargementEnCours) return;
  chargementEnCours = true;
  try {
    const rep = await api.get('/issues-attente', { silencieux: true });
    rendreListe(rep && rep.items);
  } catch (e) {
    toasts.erreur('En attente — échec du chargement : ' + e.message);
  } finally {
    chargementEnCours = false;
  }
}

// ─── Actions ────────────────────────────────────────────────────────────────
function basculerBoutons(ligneEl, desactives) {
  ligneEl.querySelectorAll('button').forEach((b) => { b.disabled = desactives; });
}

async function lancer(id, ligneEl) {
  basculerBoutons(ligneEl, true);
  try {
    const rep = await api.post('/issues-attente/lancer', { id }, { silencieux: true });
    toasts.succes('Issue lancée' + (rep && rep.fichier ? ' (' + rep.fichier + ')' : '')
                 + ' — elle apparaîtra dans Résultats.', false);
    ligneEl.remove();
    if (!zoneListe().children.length) rendreListe([]);
  } catch (e) {
    toasts.erreur(messageEchecAttente(e, 'Échec du lancement.'));
    basculerBoutons(ligneEl, false);
  }
}

async function supprimer(id, ligneEl) {
  const ok = await toasts.confirmer(
    'Supprimer définitivement cette issue en attente ?\n\n'
    + 'Aucun archivage : le texte d\'origine sera perdu.',
    { texteConfirmer: 'Supprimer' });
  if (!ok) return;
  basculerBoutons(ligneEl, true);
  try {
    await api.post('/issues-attente/supprimer', { id }, { silencieux: true });
    toasts.succes('Issue en attente supprimée.', false);
    ligneEl.remove();
    if (!zoneListe().children.length) rendreListe([]);
  } catch (e) {
    toasts.erreur(messageEchecAttente(e, 'Échec de la suppression.'));
    basculerBoutons(ligneEl, false);
  }
}

// Déplacement manuel (issue #819) : succès → liste entièrement rechargée
// depuis le serveur (ordre déjà réécrit côté route) plutôt qu'une
// réorganisation DOM locale — solution la plus simple, cohérente avec le
// fait que /issues-attente est déjà la source unique de vérité de l'ordre.
async function deplacer(id, sens, ligneEl) {
  basculerBoutons(ligneEl, true);
  try {
    await api.post('/issues-attente/deplacer', { id, sens }, { silencieux: true });
    await chargerListeAttente();
  } catch (e) {
    toasts.erreur(messageEchecAttente(e, 'Échec du déplacement.'));
    basculerBoutons(ligneEl, false);
  }
}

// Feedback du bouton « copier » (issue #823) : toast discret, jamais de faux
// succès (copierTexteConnu n'appelle succes() que si l'écriture a réellement
// eu lieu) ; un échec réutilise signalerEchecCopie (resultats_coches.js), qui
// joint le titre dans une zone sélectionnable pour un Ctrl+C manuel — même
// filet que les copies de l'onglet Résultats.
function feedbackCopieTitre() {
  return {
    succes: () => toasts.succes('Titre copié dans le presse-papier.', false),
    echec: (e, texte, detail) => signalerEchecCopie(texte, detail),
  };
}

function installerDelegation() {
  dom.surAction('[data-action="attente-copier-titre"]', 'click', (evenement, element) => {
    // stopPropagation : ce bouton vit dans l'en-tête de la ligne, jamais dans
    // la zone d'actions Lancer/Supprimer/↑/↓ — mais un clic ne doit JAMAIS
    // déclencher l'une de ces actions ni rien d'autre (exigence explicite de
    // l'issue #823), d'où cette garde même si aucun gestionnaire ambiant sur
    // la ligne n'existe aujourd'hui.
    evenement.stopPropagation();
    const titreCopie = element.dataset.titreCopie;
    if (!titreCopie) return;
    copierTexteConnu(titreCopie, feedbackCopieTitre());
  });
  dom.surAction('[data-action="attente-lancer"]', 'click', (evenement, element) => {
    const ligne = element.closest('.ligne-attente');
    if (ligne) lancer(ligne.dataset.id, ligne);
  });
  dom.surAction('[data-action="attente-supprimer"]', 'click', (evenement, element) => {
    const ligne = element.closest('.ligne-attente');
    if (ligne) supprimer(ligne.dataset.id, ligne);
  });
  dom.surAction('[data-action="attente-monter"]', 'click', (evenement, element) => {
    const ligne = element.closest('.ligne-attente');
    if (ligne) deplacer(ligne.dataset.id, 'haut', ligne);
  });
  dom.surAction('[data-action="attente-descendre"]', 'click', (evenement, element) => {
    const ligne = element.closest('.ligne-attente');
    if (ligne) deplacer(ligne.dataset.id, 'bas', ligne);
  });
}

// ─── Badge (suit le sondage /issues-inbox/etat déjà en place, voir en-tête) ──
function majBadge(nb) {
  const badge = document.getElementById('badge-attente');
  if (!badge) return;
  const decision = decisionBadgeAttente(nb);
  badge.style.display = decision.afficher ? '' : 'none';
  badge.textContent = decision.texte;
}

// Faut-il recharger la liste à la réception d'un nouvel état issuesInbox,
// pendant que l'onglet est ouvert : sur changement du NOMBRE d'éléments
// (issue #713, ex. un élément lancé/supprimé depuis un autre onglet/
// appareil) ou de la SIGNATURE de leur contenu (issue #825, ex. un fichier
// remplacé par une version modifiée sous le même nom — même nombre
// d'éléments avant/après, donc invisible au seul compteur). Logique pure,
// testée sous Node : `precedent`/`nouveau` = {nb, signature}.
export function fautRechargerAttente(precedent, nouveau) {
  const p = precedent || {};
  const n = nouveau || {};
  return n.nb !== p.nb || n.signature !== p.signature;
}

let ongletActifAttente = false;
let dernierNbConnu = null;
let derniereSignatureConnue = null;

function surChangementInbox(val) {
  const nb = val && val.nbEnAttente;
  const signature = val && val.signatureAttente;
  majBadge(nb);
  if (ongletActifAttente
      && fautRechargerAttente({ nb: dernierNbConnu, signature: derniereSignatureConnue },
                               { nb, signature }))
    chargerListeAttente();
  dernierNbConnu = nb;
  derniereSignatureConnue = signature;
}

function surChangementOnglet(nom) {
  ongletActifAttente = nom === 'attente';
  if (ongletActifAttente) chargerListeAttente();
}

/** Point d'entrée, appelé une fois par index.js. */
export function initAttente() {
  installerDelegation();
  store.abonnerCle('ongletActif', surChangementOnglet);
  store.abonnerCle('issuesInbox', surChangementInbox);
}
