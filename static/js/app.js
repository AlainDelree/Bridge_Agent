
// Connexion SSE dédiée au rafraîchissement instantané des résultats : depuis la
// refonte étape 3 (issue #627), le canal /stream est ouvert et géré par
// static/js/resultats.js (via la brique sse). L'ancien demarrerStreamFinIssue()
// d'app.js a été retiré — jamais deux connexions /stream.

// ─── Pont refonte Résultats (issue #627) — miroir store → ancien code ─────────
// static/js/resultats.js détient la SOURCE DE VÉRITÉ (store.issues / store.timing)
// et pilote le chargement, le SSE et les badges. app.js garde le rendu DOM d'une
// ligne et les fonctionnalités hors périmètre #627 (filtres, pastilles, case à
// cocher, badges ✅/Diff/All, détail, recherche, panneau latéral), qui lisent
// encore listeIssuesResultats / timingIssues. Ces quelques hooks, appelés PAR
// resultats.js via le pont, tiennent ce miroir à jour et déclenchent le rendu.
if (typeof window !== 'undefined') {
  window.__resultatsMiroirListe = function(liste) { listeIssuesResultats = liste; };
  window.__resultatsSetTiming   = function(map)   { timingIssues = map; };
  window.__resultatsListeVide   = function() {
    const zone = document.getElementById('liste-issues');
    if (zone) zone.innerHTML = '<div class="issue-vide">Aucun projet</div>';
  };
  // Remplace la SEULE ligne d'une issue déjà affichée (préserve la sélection),
  // à partir du miroir listeIssuesResultats déjà synchronisé.
  window.__resultatsRemplacerLigne = function(projet, numero) {
    const it = listeIssuesResultats.find(
      x => x.projet === projet && String(x.number) === String(numero));
    const ligne = trouverLigneIssue(projet, numero);
    if (it && ligne) remplacerLigneIssue(ligne, it);
  };
}

// SOURCE UNIQUE DE VÉRITÉ pour la couleur de chaque projet (issue #120,
// refondue #535). Utilisée à la fois pour l'accent du formulaire
// (couleurProjet) et pour les pastilles/badges/boutons de l'onglet Résultats
// (couleurProjetResultats). Couverture ÉTENDUE par #535 : avant, cette carte
// ne portait que les projets sans champ COULEUR persisté ; désormais elle
// couvre TOUS les projets déjà existants au moment de #535, car aucune
// couleur de l'ancien système (issue #534) n'atteint la saturation 100% ni le
// contraste texte noir requis par le nouveau style « fond coloré + texte
// noir » (voir styleAccentProjet ci-dessous). Un projet créé APRÈS #535 n'a
// pas d'entrée ici : sa couleur, générée dès la création avec les nouvelles
// règles, est directement lisible dans son .conf (voir couleurProjet).
// Gris neutre partagé par tous les projets à l'arrêt (issue #540) — signale
// volontairement l'absence d'identité propre plutôt qu'une teinte vive. Pas
// de contrainte de saturation 100% ici (justement le but), seul le contraste
// texte noir >= 4,5:1 est conservé (4,62:1 mesuré, même règle que les
// couleurs actives — voir _contraste_avec_noir côté nouveau_projet.py). DOIT
// rester en synchro avec la constante de même nom côté Python. Déclarée
// AVANT COULEURS_PROJET ci-dessous, qui la référence.
const COULEUR_PROJET_INACTIF = '#767676';

// Valeurs et ordre DOIVENT rester en synchro avec COULEURS_PROJETS_EXISTANTS
// dans nouveau_projet.py (même algorithme, mêmes hex gelés), À L'EXCEPTION
// des projets à l'arrêt (issue #540, voir COULEUR_PROJET_INACTIF ci-dessus) :
// ff_galerie et ecole restent des clés de CE dictionnaire, seule source de
// vérité pour leur affichage, mais leur valeur pointe vers le gris partagé —
// elles ont volontairement disparu de COULEURS_PROJETS_EXISTANTS côté Python
// (dictionnaire qui, lui, sert de garde-fou anti-collision pour les couleurs
// ACTIVES, incompatible avec un gris achromatique — voir le commentaire
// détaillé à cet endroit côté Python). 4 valeurs corrigées en #539 (alchess,
// actualise, bloc_score, ecole) : 3 paires restaient visuellement trop
// proches malgré une distance CIE76 au-dessus du seuil de garde de #535
// (même teinte Lab, clarté différente).
const COULEURS_PROJET = {
  'bridge_agent':           '#EB0000',
  'alchess':                '#00D68F',
  'actualise':              '#009DD6',
  'scrabble':               '#7AFFFF',
  'apiselect':              '#FFD429',
  'diagnostique_programme': '#FC00A8',
  'bloc_score':             '#FF8595',
  'chesscoach':             '#BB00FF',
  'rummikub':               '#ADFF8F',
  'ff_galerie':             COULEUR_PROJET_INACTIF,
  'ecole':                  COULEUR_PROJET_INACTIF,
};

// Clarté (HSL) de secours pour couleurHashProjet ci-dessous : 72% couvre,
// avec marge, TOUTES les teintes à saturation 100% pour un contraste texte
// noir >= 4.5:1 (le pire cas mesuré est le bleu pur ≈240°, qui a besoin
// d'environ 69% — voir _plancher_contraste_teinte côté nouveau_projet.py pour
// le calcul par teinte). Ce repli est transitoire (un nouveau projet créé via
// le modal, avant qu'une couleur définitive ne soit écrite dans son .conf) :
// une seule clarté fixe suffit, pas besoin du calcul par teinte du serveur.
const CLARTE_HASH_PROJET = 72;

// Couleur de secours STABLE dérivée du nom du projet (hash simple sur les
// charCodes → teinte HSL, saturation 100%, clarté fixe sûre). Même nom ⇒
// même couleur à chaque session. Sert uniquement aux projets pas encore
// présents dans COULEURS_PROJET (nouveau projet créé via le modal avant
// qu'on lui attribue une couleur dédiée).
function couleurHashProjet(nom) {
  let h = 0;
  for (let i = 0; i < nom.length; i++) {
    h = (h * 31 + nom.charCodeAt(i)) % 360;
  }
  return 'hsl(' + ((h + 360) % 360) + ', 100%, ' + CLARTE_HASH_PROJET + '%)';
}

// Couleur du projet, par ordre de priorité (issue #121, ordre inversé #535) :
//   1. la map fixe COULEURS_PROJET (projets existants au moment de #535,
//      dont la couleur est pilotée depuis le code — voir COULEURS_PROJET
//      ci-dessus pour le pourquoi) ;
//   2. sinon la couleur persistée dans le .conf (champ COULEUR), exposée par
//      lister_projets() et injectée dans window.COULEURS_PERSISTEES —
//      s'applique aux projets créés APRÈS #535, générés d'emblée conformes ;
//   3. sinon le hash HSL de secours (nouveau projet pas encore configuré),
//      plutôt qu'un gris uniforme, pour qu'il reste distinguable.
function couleurProjet(nom) {
  const persistees = window.COULEURS_PERSISTEES || {};
  return COULEURS_PROJET[nom] || persistees[nom] || couleurHashProjet(nom);
}

// ─── Style d'accent projet (issue #535) ───────────────────────────────────
// Nouveau style partout où la couleur de projet sert d'accent visuel : fond
// coloré (teinte + clarté du projet, saturation 100%) + texte NOIR, remplace
// l'ancien « texte coloré sur fond clair ». Porte de sortie volontairement
// simple (demandée par l'issue) : repasser STYLE_FOND_COLORE_PROJET à false
// suffit à revenir à l'ancien style PARTOUT — aucun site d'appel à modifier,
// car ils passent tous par styleAccentProjet()/appliquerStyleAccentProjet()
// ci-dessous plutôt que d'assigner directement style.color/background.
const STYLE_FOND_COLORE_PROJET = true;

// Renvoie {background, color} à appliquer pour représenter la couleur d'un
// projet, selon le style actif (voir STYLE_FOND_COLORE_PROJET ci-dessus).
function styleAccentProjet(couleur) {
  return STYLE_FOND_COLORE_PROJET
    ? { background: couleur, color: '#000' }
    : { background: '',      color: couleur };
}

// Applique styleAccentProjet() directement sur un élément DOM (background +
// color inline) — évite de dupliquer le if/else de styleAccentProjet() à
// chaque site d'appel.
function appliquerStyleAccentProjet(el, couleur) {
  const s = styleAccentProjet(couleur);
  el.style.background = s.background;
  el.style.color       = s.color;
}

// Applique l'accent visuel du projet : bordure gauche du select et du bandeau
// (accent, pas du texte coloré — inchangé par #535), et libellé
// « Projet actif : … » en fond coloré + texte noir (issue #535 : c'était
// auparavant du texte coloré sur fond clair).
function appliquerAccentProjet(nom) {
  const couleur = couleurProjet(nom);
  const select  = document.getElementById('projet');
  const bandeau = document.querySelector('.bandeau-projet');
  const label   = document.getElementById('projet-actif-label');
  if (select)  select.style.borderLeftColor  = couleur;
  if (bandeau) bandeau.style.borderLeftColor  = couleur;
  if (label) {
    label.textContent = 'Projet actif : ' + nom;
    appliquerStyleAccentProjet(label, couleur);
  }
  // Zone dangereuse (issue #594) : rappelle le projet ciblé juste au-dessus du
  // bouton de suppression, mis à jour à chaque changement de combobox — pour
  // qu'un utilisateur ne regardant que le bas de la page sache sans ambiguïté
  // sur quel projet il s'apprête à agir.
  const dangerNom = document.getElementById('danger-projet-cible-nom');
  if (dangerNom) dangerNom.textContent = nom;
}

// basculerOnglet a été sorti d'app.js vers static/js/onglets.js (issue #626,
// refonte web étape 2) : voir activerOnglet()/initialiserOnglets() là-bas,
// appelées via le pont pour les initialisations ci-dessous (inchangées) :
// chargerListeIssues/demarrerTempsRestant/demarrerPanneauLateral (Résultats,
// canal SSE demarrerStreamFinIssue permanent depuis #515, cf. plus bas),
// ccwOuvrirOnglet (pas de polling – chaque requête déclenche des appels SSH
// coûteux). L'onglet « Résultats inbox » et son rafraichirInbox ont été
// retirés d'ici (issue #639) : le polling /issues-inbox/etat (badge d'alerte
// + lignes rejetées) vit désormais dans static/js/resultats.js, et
// l'historique dans le panneau latéral. ccwOuvrirOnglet (onglet CCW) a été
// sorti vers static/js/ccw.js (issue #649) — toujours appelée via le pont,
// mais désormais une globale publiée par ce module. L'onglet Journal watcher
// (demarrerJournal/viderTerminal) a été sorti vers static/js/journal.js
// (issue #650, refonte web étape 11), branché par import direct depuis
// onglets.js — plus par le pont. L'onglet Configuration
// (chargerConfig/sauvegarderConfig + zone dangereuse de suppression de
// projet) a été sorti vers static/js/config.js (issue #651, refonte web
// étape 12), branché par import direct depuis onglets.js — plus par le pont.

// reinitialiserTimeout : un changement de projet MANUEL (sélecteur, chargement
// initial, ajouterProjetAuSelecteur) doit recharger le timeout par défaut du
// projet. En revanche, la détection d'en-tête (detecterProjetDansCorps) appelle
// onProjetChange(false) pour NE PAS écraser le TIMEOUT collé, dont la pose reste
// la seule responsabilité de detecterTimeoutDansCorps (issue #143).
async function onProjetChange(reinitialiserTimeout = true) {
  const nom = document.getElementById('projet').value;
  // Mémorise le projet choisi pour le restaurer à la prochaine ouverture.
  if (window.Bridge && window.Bridge.persistance) {
    window.Bridge.persistance.ecrireTexte(window.Bridge.persistance.CLES.projetActif, nom);
  }
  appliquerAccentProjet(nom);
  verifierStatut();
  // issue #848 : AWAIT (plutôt que fire-and-forget comme avant) pour qu'un
  // appelant (ex. static/js/config.js::preparerAudit, bouton « Préparer
  // l'audit ») puisse attendre la fin de cette mise à jour (TIMEOUT par
  // défaut, visibilité du champ Dépôt cible) avant d'écraser lui-même
  // certains champs du formulaire — comportement inchangé pour les appelants
  // existants (onchange="…" inline), aucun n'utilisait déjà la valeur de
  // retour de onProjetChange().
  await mettreAJourInfoProjet(reinitialiserTimeout);
  // Bibliothèque de templates (issue #284) : filtrée par projet, rechargée à
  // chaque changement de projet (manuel ou détection d'en-tête).
  chargerTemplates();
  // L'onglet Résultats est indépendant du sélecteur global (il agrège tous
  // les projets) : on ne le recharge donc PAS ici.
  // Si l'onglet Configuration est actif, recharger sa config pour le
  // nouveau projet (l'onglet lit désormais le sélecteur global #projet).
  if (document.getElementById('panneau-config').classList.contains('actif')) {
    chargerConfig();
  }
}

async function mettreAJourInfoProjet(reinitialiserTimeout = true) {
  const nom = document.getElementById('projet').value;
  try {
    const rep = await fetch('/config/' + encodeURIComponent(nom));
    const cfg = await rep.json();
    const depEl = document.getElementById('info-depot');
    const repEl = document.getElementById('info-rep-travail');
    const perEl = document.getElementById('info-perimetre');
    depEl.textContent = '📦 ' + cfg.depot;
    repEl.textContent = ' · 📁 ' + cfg.rep_travail;
    if (cfg.perimetre) {
      perEl.textContent = ' · 🔒 ' + cfg.perimetre;
    } else {
      perEl.textContent = '';
    }
    // Dépôt cible (REPO_CIBLE, issue #829, étend #125/#567) : champ
    // obligatoire affiché UNIQUEMENT pour un projet à PERIMETRE_DYNAMIQUE=true
    // (cfg.perimetre_dynamique, app/projets.py::get_config). Vidé à la
    // bascule vers un projet à périmètre fixe pour qu'une valeur saisie ne
    // reste pas invisiblement dans le formulaire (collecterFormulaire() la
    // lirait quand même et le backend la refuserait — issue #786, même
    // principe de « rien de silencieux »).
    const champRepoCible = document.getElementById('champ-repo-cible');
    if (champRepoCible) {
      const dynamique = !!cfg.perimetre_dynamique;
      champRepoCible.style.display = dynamique ? '' : 'none';
      if (!dynamique) {
        const champ = document.getElementById('repo-cible');
        if (champ) champ.value = '';
      }
    }
    // Le timeout par défaut suit la valeur TIMEOUT_CLAUDE du projet sélectionné,
    // relevée à au moins PLANCHER_TIMEOUT_ECRITURE si le mode écriture est
    // choisi (issue #752, voir creation.js::appliquerTimeoutDefaut). On ne
    // réinitialise le champ QUE lors d'un changement de projet manuel : lors
    // d'une détection d'en-tête (reinitialiserTimeout=false), le TIMEOUT
    // collé, déjà posé par detecterTimeoutDansCorps, doit être préservé (#143).
    if (reinitialiserTimeout) {
      appliquerTimeoutDefaut(cfg.timeout_claude || 300);
    }
    // Le libellé du bouton d'envoi affiche le projet cible pour éviter les
    // envois sur le mauvais projet.
    document.getElementById('btn-envoyer').textContent = 'Envoyer sur ' + cfg.nom;
  } catch(e) {}
}

// chargerConfig/sauvegarderConfig (onglet Configuration) ont été sortis vers
// static/js/config.js (issue #651, refonte web étape 12) — chargerConfig()
// reste appelée directement ci-dessus (onProjetChange, quand l'onglet
// Configuration est déjà actif) : elle est exposée en window.chargerConfig
// par config.js (voir son en-tête), une globale ordinaire comme avant la
// sortie.


// ─── Onglet Résultats : visualisation des issues ──────────────────────────

// Préfixe visuel d'une issue selon ses labels.
// needs-human prime sur tout ; sinon mode_write (✏️) puis done (✅) se cumulent ;
// à défaut, ○.
function prefixeIssue(labels) {
  const noms = (labels || []).map(l => ((l && l.name) || l || '').toLowerCase());
  if (noms.includes('needs-human')) return '⚠️';
  let p = '';
  if (noms.includes('mode_write')) p += '✏️';
  if (noms.includes('done'))       p += '✅';
  return p || '○';
}

// Détecte le TYPE d'une issue dans le pattern chef/ouvriers (issue #86).
// Renvoie 'ouvrier', 'chef' ou '' (issue normale). Trois signaux, l'un suffit :
//  - un label dont le nom contient « ouvrier » ou « chef » ;
//  - le titre commençant par « Ouvrier » ou « Chef » (insensible à la casse,
//    ex. « Ouvrier 3 : ... ») ;
//  - le corps contenant | TYPE | ouvrier | ou | TYPE | chef | (le corps n'est
//    disponible qu'au détail ; en liste la détection repose sur titre/labels).
// « ouvrier » est prioritaire sur « chef ».
function typeIssue(it) {
  const noms = ((it && it.labels) || [])
    .map(l => ((l && l.name) || l || '').toLowerCase());
  if (noms.some(n => n.includes('ouvrier'))) return 'ouvrier';
  if (noms.some(n => n.includes('chef')))    return 'chef';
  const titre = ((it && it.title) || '').trim().toLowerCase();
  if (/^ouvrier\b/.test(titre)) return 'ouvrier';
  if (/^chef\b/.test(titre))    return 'chef';
  const body = ((it && it.body) || '').toLowerCase();
  if (/\|\s*type\s*\|\s*ouvrier\s*\|/.test(body)) return 'ouvrier';
  if (/\|\s*type\s*\|\s*chef\s*\|/.test(body))    return 'chef';
  return '';
}

// Préfixe emoji du TYPE d'une issue : 🎯 chef, 👷 ouvrier, rien sinon.
function prefixeTypeIssue(it) {
  const t = typeIssue(it);
  return t === 'chef' ? '🎯' : (t === 'ouvrier' ? '👷' : '');
}

// Vrai si l'issue porte le label for-windows (traitée par l'agent CCW, sur le
// PC fixe) — détection PARTAGÉE par prefixeOSCible (icône) et
// etatCommitsDeclares (état "windows" de l'inventaire de fichiers, issue
// #808), pour que les deux ne puissent jamais diverger sur ce qui compte
// comme une issue Windows.
function estIssuePourWindows(it) {
  const noms = ((it && it.labels) || [])
    .map(l => ((l && l.name) || l || '').toLowerCase());
  return noms.includes('for-windows');
}

// Vrai si l'issue porte le label needs-human (échec définitif) — détection
// PARTAGÉE avec les autres lecteurs de ce label (ex. retirerNeedsHuman),
// utilisée par etatCommitsDeclares (issue #830) pour distinguer une ligne
// « Commits » absente par échec AVANT exécution (pas une anomalie de CCL)
// d'une ligne absente sur une issue réussie (vraie anomalie).
function estIssueEnEchec(it) {
  const noms = ((it && it.labels) || [])
    .map(l => ((l && l.name) || l || '').toLowerCase());
  return noms.includes('needs-human');
}

// Préfixe emoji de l'OS CIBLE d'une issue : 🪟 for-windows (CCW), rien sinon.
// Dimension DISTINCTE du type (chef/ouvrier) : les deux se cumulent (ex. un
// ouvrier for-windows affiche 👷🪟). On ne pose pas d'icône pour for-linux :
// c'est le cas par défaut (CCL), déjà signalé par le badge « for-linux » du
// détail — n'ajouter une icône que pour ce qui sort de l'ordinaire (issue #165).
function prefixeOSCible(it) {
  return estIssuePourWindows(it) ? '🪟' : '';
}

// Badge coloré pour un label dans le panneau de détail.
function badgeLabel(nom) {
  const map = {
    'done':        {cls: 'succes',   txt: '✅ succès'},
    'needs-human': {cls: 'echec',    txt: '⚠️ échec'},
    'mode_write':  {cls: 'ecriture', txt: '✏️ écriture'},
    'bridge':      {cls: 'gris',     txt: 'bridge'},
    'for-linux':   {cls: 'gris',     txt: 'for-linux'},
    'for-windows': {cls: 'bleu',     txt: '🪟 for-windows'},
  };
  const b = map[nom] || {cls: 'gris', txt: nom};
  return '<span class="badge-label ' + b.cls + '">' + escapeHtml(b.txt) + '</span>';
}

// ─── Onglet Résultats : vue consolidée multi-projets ──────────────────────
// L'onglet Résultats est INDÉPENDANT du sélecteur global : il agrège les
// issues de TOUS les projets, quel que soit le projet actif en haut.

// Couleur du projet pour l'onglet Résultats (pastilles, badges, boutons de
// filtre). Alias de couleurProjet : même source de vérité (COULEURS_PROJET)
// que l'accent du formulaire, donc couleur identique aux deux endroits.
function couleurProjetResultats(nom) {
  return couleurProjet(nom);
}

// Liste des noms de projets disponibles (lue depuis le sélecteur global, qui
// est peuplé côté serveur par lister_projets()).
function nomsProjetsDisponibles() {
  return [...document.getElementById('projet').options]
    .map(o => o.value).filter(Boolean);
}

// État de l'onglet Résultats : liste fusionnée des issues (chacune porte son
// projet source) + ensemble des projets actuellement affichés (filtre).
let listeIssuesResultats = [];
let projetsFiltresActifs = new Set();

// ── Limite d'issues chargées PAR PROJET (issue #271) ──────────────────────
// Transmise en paramètre de requête à /issues-liste/<projet> : c'est ce qui
// est TÉLÉCHARGÉ depuis GitHub, pas ce qui est affiché — le quota adaptatif
// d'appliquerFiltresListe() (issue #136) reste seul responsable de ce qui est
// MONTRÉ une fois la liste en mémoire. Un total serait ambigu (il faudrait le
// diviser par le nombre de projets actifs, qui change à chaque clic sur un
// filtre) ; exprimer un nombre par projet garde le même sens en toute
// circonstance. Défaut 5 (besoin courant réel dans 70% des cas d'après
// l'issue) et non 30 : l'ancienne valeur reste atteignable en remontant le
// champ. Changer la valeur ne déclenche PAS de rechargement automatique
// (cohérent avec #270) : seul le bouton rafraîchir applique la nouvelle limite
// (depuis l'issue #627 il n'y a plus de cache de liste à invalider).
const LIMITE_ISSUES_DEFAUT = 5;
const LIMITE_ISSUES_MIN = 1;
const LIMITE_ISSUES_MAX = 50;

function limiteIssuesProjet() {
  const persistance = window.Bridge && window.Bridge.persistance;
  const brut = persistance ? persistance.lireTexte(persistance.CLES.limiteIssues) : null;
  const n = parseInt(brut, 10);
  return Number.isFinite(n) && n >= LIMITE_ISSUES_MIN && n <= LIMITE_ISSUES_MAX
    ? n : LIMITE_ISSUES_DEFAUT;
}

// Applique une nouvelle valeur saisie : bornée, persistée — mais AUCUN
// rechargement déclenché ici (cohérent avec #270 : seul ↻ applique la limite).
// Plus de cache de liste à invalider depuis l'issue #627 (le store est la seule
// source de vérité).
function changerLimiteIssuesProjet(valeur) {
  const n = parseInt(valeur, 10);
  const bornee = Number.isFinite(n)
    ? Math.min(LIMITE_ISSUES_MAX, Math.max(LIMITE_ISSUES_MIN, n))
    : LIMITE_ISSUES_DEFAUT;
  if (window.Bridge && window.Bridge.persistance) {
    window.Bridge.persistance.ecrireTexte(window.Bridge.persistance.CLES.limiteIssues, bornee);
  }
  return bornee;
}

// Affiche/masque l'indicateur discret « Mise à jour… » sous la liste.
function majIndicateurListe(actif) {
  const el = document.getElementById('maj-indicateur');
  if (el) el.style.display = actif ? '' : 'none';
}

// Applique une liste d'issues à l'UI : filtres + boutons + rendu.
function appliquerListeIssues(liste, noms) {
  listeIssuesResultats = liste;
  projetsFiltresActifs = restaurerFiltresProjets(noms);
  filtreOuvriersActif  = restaurerFiltreOuvriers();
  construireBoutonsFiltre(noms);
  rendreListeIssues(true);
}

// Refonte étape 3 (issue #627) : le chargement de la liste vit désormais dans
// static/js/resultats.js (store = source de vérité, plus de cache localStorage,
// un projet en échec conserve ses issues + toast). On garde ce mince relais pour
// les appelants hérités (annuler / interrompre / relancer une issue), qui
// rechargent la liste après leur action puis réaffichent l'issue concernée.
function chargerListeIssues(nomsAFetcher) {
  if (window.Bridge && window.Bridge.resultats) {
    return window.Bridge.resultats.chargerListe(nomsAFetcher);
  }
  return Promise.resolve();
}

// Lit l'état des filtres depuis localStorage → Set des projets actifs.
// Clé absente/illisible → tous actifs (comportement par défaut). Un projet
// n'est inactif que s'il est explicitement marqué false ; un projet apparu
// depuis la dernière sauvegarde (absent de l'objet) est donc actif.
function restaurerFiltresProjets(noms) {
  const persistance = window.Bridge && window.Bridge.persistance;
  const etat = persistance ? persistance.lire(persistance.CLES.filtresResultats, null) : null;
  if (!etat || typeof etat !== 'object') return new Set(noms);
  return new Set(noms.filter(nom => etat[nom] !== false));
}

// ── Filtre « 👷 Ouvriers » (issue #86) ────────────────────────────────────
// Par défaut inactif → les issues de type ouvrier sont masquées dans Résultats.
// État persisté (true/false) sous cette clé ; absent/illisible → false.
let filtreOuvriersActif = false;

// Lit l'état du filtre ouvriers depuis localStorage (false par défaut).
function restaurerFiltreOuvriers() {
  const persistance = window.Bridge && window.Bridge.persistance;
  return persistance ? persistance.lireTexte(persistance.CLES.filtreOuvriers) === 'true' : false;
}

// Bascule l'affichage des issues ouvrières, persiste l'état et ré-applique le
// filtre. Si la ligne sélectionnée devient masquée, on sélectionne la première
// encore visible.
function basculerFiltreOuvriers() {
  filtreOuvriersActif = !filtreOuvriersActif;
  if (window.Bridge && window.Bridge.persistance) {
    window.Bridge.persistance.ecrireTexte(
      window.Bridge.persistance.CLES.filtreOuvriers, filtreOuvriersActif ? 'true' : 'false');
  }
  majBoutonOuvriers();
  appliquerFiltresListe();
  const sel = document.querySelector('#liste-issues .ligne-issue.selectionnee');
  if (!sel || sel.style.display === 'none') selectionnerPremiereVisible();
}

// Reflète l'état du filtre ouvriers sur le bouton toggle (grisé = inactif).
function majBoutonOuvriers() {
  const btn = document.getElementById('filtre-ouvriers');
  if (btn) btn.classList.toggle('inactif', !filtreOuvriersActif);
}

// Écrit l'état courant des filtres dans localStorage.
function sauvegarderFiltresProjets(noms) {
  const etat = {};
  for (const nom of noms) etat[nom] = projetsFiltresActifs.has(nom);
  if (window.Bridge && window.Bridge.persistance) {
    window.Bridge.persistance.ecrire(window.Bridge.persistance.CLES.filtresResultats, etat);
  }
}

// Agent d'exécution d'un projet (clé AGENT du .conf, issue #772) : lu depuis
// l'attribut data-agent de l'option correspondante du sélecteur global
// #projet, peuplé côté serveur (Config.agent, voir app/vues.py). Pas de
// fetch dédié : l'information est déjà là, posée une fois par page. Même
// source DOM que nomsProjetsDisponibles() ci-dessus.
function agentProjetResultats(nom) {
  const option = [...document.getElementById('projet').options]
    .find(o => o.value === nom);
  return option ? option.dataset.agent : '';
}

// (Re)construit la ligne de boutons toggle — un par projet + « Tous ».
function construireBoutonsFiltre(noms) {
  const zone = document.getElementById('filtres-projets');
  zone.innerHTML = '';
  const selectProjet = document.getElementById('projet');
  const agentDefaut = (selectProjet && selectProjet.dataset.agentDefaut) || '';
  for (const nom of noms) {
    const btn = document.createElement('span');
    btn.className = 'filtre-projet';
    // Bordure épaisse (issue #772) pour les projets qui tournent sur un agent
    // d'exécution autre que l'historique — marque l'exception, pas la règle.
    // Couleur fixée au noir dans les deux états par majClassesBoutonsFiltre
    // (issue #773, corrige #772 : suivre la sélection la rendait invisible) ;
    // l'épaisseur, elle, reste posée par cette seule classe CSS.
    if (window.Bridge && window.Bridge.resultats
        && window.Bridge.resultats.estAgentSecondaire(agentProjetResultats(nom), agentDefaut)) {
      btn.classList.add('agent-secondaire');
    }
    btn.dataset.projet = nom;
    // La couleur du projet est stockée en attribut data ; appliqueCouleurBouton
    // la reporte en texte + bordure quand le bouton est actif (indicateur
    // visible de projet, cohérent avec la pastille et le badge de détail).
    btn.dataset.couleur = couleurProjetResultats(nom);
    btn.onclick = () => basculerFiltreProjet(nom);
    btn.innerHTML = '<span class="pastille" style="background:'
      + couleurProjetResultats(nom) + '"></span>' + escapeHtml(nom);
    zone.appendChild(btn);
  }
  // Toggle « 👷 Ouvriers » (issue #86), après les boutons projet. Inactif par
  // défaut : les issues de type ouvrier restent masquées jusqu'à un clic.
  const ouv = document.createElement('span');
  ouv.id = 'filtre-ouvriers';
  ouv.className = 'filtre-projet ouvriers';
  ouv.textContent = '👷 Ouvriers';
  ouv.title = 'Afficher / masquer les issues de type ouvrier';
  ouv.onclick = basculerFiltreOuvriers;
  zone.appendChild(ouv);
  majBoutonOuvriers();
  const tous = document.createElement('span');
  tous.className = 'filtre-projet tous';
  tous.textContent = 'Tous';
  tous.onclick = basculerTousLesFiltres;
  zone.appendChild(tous);
  // Appelé ici, une fois TOUS les boutons créés (dont « Tous ») : sinon la
  // mise à jour de son état visuel (issue #262) n'aurait rien à trouver dans
  // le DOM, ce bouton étant créé après les boutons projet.
  majClassesBoutonsFiltre();
  // Champ « limite par projet » (issue #271), juste avant le bouton
  // rafraîchir. Recréé à chaque reconstruction de la ligne comme les autres
  // contrôles ci-dessus ; sa valeur est restaurée depuis localStorage à
  // chaque fois. Le libellé et le title précisent explicitement qu'il s'agit
  // d'un nombre PAR PROJET (pas un total) et que la saisie seule ne recharge
  // rien — cohérent avec la décision de #270 : seul le bouton ↻ recharge.
  const limiteLabel = document.createElement('label');
  limiteLabel.className = 'limite-issues-label';
  limiteLabel.title = 'Nombre d\'issues chargées par projet (pas un total). '
    + 'Ex. 5 → 5 issues par projet affiché. La saisie seule ne recharge '
    + 'rien : cliquez sur ↻ pour appliquer.';
  limiteLabel.textContent = 'par projet :';
  const limiteInput = document.createElement('input');
  limiteInput.type = 'number';
  limiteInput.id = 'limite-issues-projet';
  limiteInput.className = 'limite-issues-projet';
  limiteInput.min = String(LIMITE_ISSUES_MIN);
  limiteInput.max = String(LIMITE_ISSUES_MAX);
  limiteInput.step = '1';
  limiteInput.value = String(limiteIssuesProjet());
  limiteInput.title = limiteLabel.title;
  limiteInput.onchange = () => {
    limiteInput.value = String(changerLimiteIssuesProjet(limiteInput.value));
  };
  limiteLabel.appendChild(limiteInput);
  zone.appendChild(limiteLabel);
  // Bouton « Cocher tout » (issue #381), juste avant le bouton rafraîchir :
  // coche toutes les issues actuellement VISIBLES (respecte le filtre projet
  // courant, ou toutes si aucun filtre spécifique n'est actif), en réutilisant
  // le même mécanisme de case à cocher que la case individuelle (issue #154).
  const coutTout = document.createElement('button');
  coutTout.id = 'btn-cocher-tout';
  coutTout.className = 'btn-cocher-tout';
  coutTout.title = 'Cocher toutes les issues actuellement visibles (projet filtré, ou tous si aucun filtre)';
  coutTout.textContent = '✓ Cocher tout';
  coutTout.onclick = cocherToutesVisibles;
  zone.appendChild(coutTout);
  // Bouton « Tout à zéro » (issue #636), à côté de « Cocher tout » : marque comme
  // cochées, CÔTÉ SERVEUR, toutes les issues chargées de TOUS les projets (quel
  // que soit le filtre courant) → remet toutes les pastilles à zéro. Ne déclenche
  // AUCUNE copie presse-papier ; confirmation légère (toasts.confirmer) via le
  // module dédié (static/js/resultats_coches.js).
  const coutZero = document.createElement('button');
  coutZero.id = 'btn-remise-zero-cases';
  coutZero.className = 'btn-remise-zero-cases';
  coutZero.title = 'Marquer comme traitées toutes les issues chargées de TOUS les '
    + 'projets (remet toutes les pastilles à zéro). Ne copie rien.';
  coutZero.textContent = '⊘ Tout à zéro';
  coutZero.onclick = () => {
    if (window.Bridge && window.Bridge.resultatsCoches) {
      window.Bridge.resultatsCoches.remettreAZero();
    }
  };
  zone.appendChild(coutZero);
  // Bouton rafraîchir déplacé ici, juste après « Tous » (issue #57). Recréé à
  // chaque reconstruction de la ligne car zone.innerHTML est vidé au début.
  const rafr = document.createElement('button');
  rafr.id = 'btn-rafraichir';
  rafr.className = 'btn-rafraichir';
  rafr.title = 'Rafraîchir depuis GitHub';
  rafr.textContent = '↻';
  rafr.onclick = () => rafraichirResultats('clic');
  zone.appendChild(rafr);
  // Heure de dernière synchronisation réseau de la liste (issue #729), juste
  // après le ↻ : repère discret pour voir d'un coup d'œil si l'affichage peut
  // être périmé. Recréé à chaque reconstruction de cette barre (chargement
  // initial, ↻, resynchro #705/#729) — donc toujours à jour, sans abonnement
  // dédié ni rafraîchissement par minuterie.
  const syncInfo = document.createElement('span');
  syncInfo.id = 'resultats-derniere-sync';
  syncInfo.className = 'resultats-derniere-sync';
  syncInfo.title = 'Heure de la dernière synchronisation réseau de la liste '
    + 'Résultats (liste + décomptes + cases cochées).';
  syncInfo.textContent = (window.Bridge && window.Bridge.resultats
    && window.Bridge.resultats.texteDerniereSync && window.Bridge.resultats.texteDerniereSync()) || '';
  // Coloré si la synchro est ancienne — au-delà de 3x l'intervalle de
  // rafraîchissement périodique réglé (issue #917 point 6).
  const syncAncienne = !!(window.Bridge && window.Bridge.veille
    && window.Bridge.veille.syncEstAncienne && window.Bridge.veille.syncEstAncienne());
  syncInfo.classList.toggle('resultats-derniere-sync-ancienne', syncAncienne);
  zone.appendChild(syncInfo);
  // Pastilles de notification sur les boutons de filtre projet (issue #381),
  // calculées depuis les données déjà en mémoire — voir majPastillesFiltres().
  majPastillesFiltres();
}

// « Cocher tout » (issue #381, périmètre élargi #636) : délègue au module dédié.
// Depuis l'issue #636, coche toutes les issues chargées DANS LA LIMITE PAR PROJET
// des projets actuellement filtrés (même périmètre que les pastilles, sans le
// quota d'affichage ni le filtre ouvriers) — de sorte qu'après coup aucune
// pastille des projets actifs ne reste. NE déclenche AUCUNE copie.
function cocherToutesVisibles() {
  if (window.Bridge && window.Bridge.resultatsCoches) {
    window.Bridge.resultatsCoches.cocherTout();
  }
}

// Pastille de notification sur chaque bouton de filtre projet (issue #381) :
// petit badge rouge affichant le nombre d'issues OUVERTES ni done ni
// needs-human de ce projet, visible même quand le projet n'est PAS
// sélectionné dans le filtre. Calcul purement local depuis
// listeIssuesResultats (déjà en mémoire) — aucun fetch réseau. Appelée à
// chaque (re)construction des boutons et à chaque mise à jour de la liste
// (rendreListeIssues, remplacerLigneIssue).
// Portée respectée (issue #382) : ne compte que dans les N premières issues
// de CHAQUE projet (N = limiteIssuesProjet(), le champ « par projet : N »),
// même lecture de la limite que celle qui borne le téléchargement — sinon un
// cache plus profond que la limite couramment affichée (N abaissé sans clic
// sur ↻, cf. commentaire de limiteIssuesProjet) gonflerait la pastille
// au-delà de ce que l'utilisateur voit réellement dans la liste.
// Compte les issues DÉCOCHÉES (issue #383) : la case à cocher « traité/lu »
// (état SERVEUR depuis l'issue #636, voir estResultatCoche → module
// resultats_coches.js) reflète si Alain a déjà traité/lu ce résultat —
// indépendamment de son état GitHub (open/closed, labels done/needs-human). Une
// issue décochée reste à traiter quel que soit son état GitHub, donc plus aucun
// filtre sur state/labels ici. Ce périmètre (N premières par projet) est EXACTEMENT
// celui coché par « Cocher tout » et la remise à zéro (issue #636,
// premieresParProjet) : après ces actions, aucune pastille concernée ne reste.
function majPastillesFiltres() {
  const limite = limiteIssuesProjet();
  const vus = {};
  const comptes = {};
  listeIssuesResultats.forEach(it => {
    const v = vus[it.projet] || 0;
    if (v >= limite) return;
    vus[it.projet] = v + 1;
    if (estResultatCoche(it.projet, String(it.number))) return;
    comptes[it.projet] = (comptes[it.projet] || 0) + 1;
  });
  document.querySelectorAll('#filtres-projets .filtre-projet[data-projet]').forEach(btn => {
    const n = comptes[btn.dataset.projet] || 0;
    let pastilleNotif = btn.querySelector('.pastille-notif');
    if (!n) {
      if (pastilleNotif) pastilleNotif.remove();
      return;
    }
    if (!pastilleNotif) {
      pastilleNotif = document.createElement('span');
      pastilleNotif.className = 'pastille-notif';
      btn.appendChild(pastilleNotif);
    }
    pastilleNotif.textContent = String(n);
  });
  majAlertesBadgesProjets(window.Bridge && window.Bridge.store && window.Bridge.store.get('alertesWatchers'));
}

// Marqueur « ⚠️ N en file, watcher éteint » sur le badge du filtre projet
// (issue #945) — calculé par static/js/panneau_lateral.js (evaluerAlertesWatchers,
// store.alertesWatchers), AUCUN calcul ni fetch réseau ici : ce badge se
// contente de refléter le résultat déjà écrit dans le store. Appelée à
// chaque (re)construction des boutons de filtre (majPastillesFiltres) et à
// chaque mise à jour de store.alertesWatchers (abonnement plus bas) — sans
// quoi le marqueur disparaîtrait au premier rechargement de la liste suivant
// sa pose.
function majAlertesBadgesProjets(dict) {
  document.querySelectorAll('#filtres-projets .filtre-projet[data-projet]').forEach(btn => {
    const info = (dict || {})[btn.dataset.projet];
    const enAlerte = !!(info && info.alerte);
    btn.classList.toggle('alerte-watcher', enAlerte);
    btn.title = enAlerte
      ? ('⚠️ ' + info.enFile + ' en file, watcher éteint')
      : '';
  });
}

// Active/désactive un projet dans le filtre puis masque/affiche les lignes
// correspondantes (display:none). Si la ligne sélectionnée devient masquée, on
// bascule sur la première ligne encore visible.
function basculerFiltreProjet(nom) {
  if (projetsFiltresActifs.has(nom)) projetsFiltresActifs.delete(nom);
  else projetsFiltresActifs.add(nom);
  sauvegarderFiltresProjets(nomsProjetsDisponibles());
  // Purge le cache détail des projets sortis du filtre (issue #644) : sans
  // ça, un projet consulté puis masqué accumule ses entrées indéfiniment.
  if (window.Bridge && window.Bridge.persistance) {
    window.Bridge.persistance.purgerCacheDetailHorsProjets([...projetsFiltresActifs]);
  }
  majClassesBoutonsFiltre();
  appliquerFiltresListe();
  const sel = document.querySelector('#liste-issues .ligne-issue.selectionnee');
  if (!sel || sel.style.display === 'none') selectionnerPremiereVisible();
  // La précharge du rapport est restreinte aux pastilles sélectionnées (issue
  // #835 point 1) : la relancer ici fait préparer les nouveaux projets
  // affichés, et abandonne au passage les préparations en file d'un projet
  // qui vient d'être masqué (celles déjà prêtes sont conservées).
  if (window.Bridge && window.Bridge.resultatsCoches) {
    window.Bridge.resultatsCoches.precharderVisibles();
  }
  // Un projet qui vient d'être sélectionné n'est rechargé QU'À CE MOMENT
  // (issue #917 point 3) — jamais pendant qu'il était désélectionné.
  if (window.Bridge && window.Bridge.veille) window.Bridge.veille.surSelectionChangee();
}

// Bascule « Tous » entre deux états (issue #262) : un vrai toggle, pas une
// simple remise à zéro. Si au moins un projet est masqué → tout afficher ;
// si tout est déjà affiché → tout masquer. Seul l'état « tout affiché »
// bascule vers « tout masqué » ; tout état partiel revient à « tout affiché ».
// L'ensemble vide (tout masqué) est un état légitime et volontaire — l'ancien
// garde-fou de l'issue #259, qui l'interdisait, a été retiré : il contredisait
// désormais l'intention même de la fonction.
// Persistance localStorage asymétrique, à dessein : « tout affiché » efface
// la mémoire (retour au défaut au prochain chargement, comme avant #262) ;
// « tout masqué » est au contraire persisté via sauvegarderFiltresProjets
// (comme basculerFiltreProjet), sans quoi un rechargement de page annulerait
// silencieusement le masquage volontaire de l'utilisateur.
function basculerTousLesFiltres() {
  const noms = nomsProjetsDisponibles();
  const tousAffiches = noms.every(nom => projetsFiltresActifs.has(nom));
  if (tousAffiches) {
    projetsFiltresActifs = new Set();
    sauvegarderFiltresProjets(noms);
  } else {
    projetsFiltresActifs = new Set(noms);
    if (window.Bridge && window.Bridge.persistance) {
      window.Bridge.persistance.supprimer(window.Bridge.persistance.CLES.filtresResultats);
    }
  }
  // Purge le cache détail des projets sortis du filtre (issue #644, cf.
  // basculerFiltreProjet) — sans effet quand « Tous » vient d'être réactivé.
  if (window.Bridge && window.Bridge.persistance) {
    window.Bridge.persistance.purgerCacheDetailHorsProjets([...projetsFiltresActifs]);
  }
  majClassesBoutonsFiltre();
  appliquerFiltresListe();
  const sel = document.querySelector('#liste-issues .ligne-issue.selectionnee');
  if (!sel || sel.style.display === 'none') selectionnerPremiereVisible();
  // Voir basculerFiltreProjet ci-dessus (issue #835 point 1).
  if (window.Bridge && window.Bridge.resultatsCoches) {
    window.Bridge.resultatsCoches.precharderVisibles();
  }
  // Voir basculerFiltreProjet ci-dessus (issue #917 point 3).
  if (window.Bridge && window.Bridge.veille) window.Bridge.veille.surSelectionChangee();
}

// Projets actifs dans le filtre de l'onglet Résultats (issue #428) : le
// sous-ensemble réellement affiché — égal à nomsProjetsDisponibles() quand
// « Tous » est actif (rien à restreindre), un sous-ensemble strict sinon (y
// compris vide si tous les projets sont masqués). Utilisé par
// rafraichirResultats() pour ne fetcher/invalider que ce qui est visible,
// au lieu de systématiquement tous les projets disponibles.
function projetsActifsDansFiltreResultats() {
  return nomsProjetsDisponibles().filter(nom => projetsFiltresActifs.has(nom));
}

function majClassesBoutonsFiltre() {
  document.querySelectorAll('#filtres-projets .filtre-projet[data-projet]')
    .forEach(btn => {
      const actif = projetsFiltresActifs.has(btn.dataset.projet);
      btn.classList.toggle('inactif', !actif);
      // Agent secondaire (issue #773, corrige #772) : sur ces pastilles, la
      // bordure épaisse doit rester visible dans les DEUX états — or suivre
      // la sélection la rendait invisible (couleur du projet sur fond déjà
      // de cette couleur quand actif, gris à peine perceptible sinon). On
      // assume donc ici le conflit que #772 évitait : pour ces seules
      // pastilles, la couleur de bordure ne suit plus l'état de sélection,
      // elle est fixée au noir quel que soit cet état.
      if (btn.classList.contains('agent-secondaire')) {
        if (actif) appliquerStyleAccentProjet(btn, btn.dataset.couleur);
        else { btn.style.background = ''; btn.style.color = ''; }
        btn.style.borderColor = '#000';
        return;
      }
      // Actif : fond coloré + texte noir (issue #535 — auparavant texte +
      // bordure colorés sur fond clair). Inactif : on efface le style inline
      // pour laisser la classe .inactif (grisé) reprendre la main.
      if (actif) {
        appliquerStyleAccentProjet(btn, btn.dataset.couleur);
        btn.style.borderColor = btn.dataset.couleur;
      } else {
        btn.style.background  = '';
        btn.style.color       = '';
        btn.style.borderColor = '';
      }
    });
  // Bouton « Tous » (issue #262) : reflète l'action du PROCHAIN clic, pas
  // l'état courant — grisé (.inactif) tant qu'au moins un projet est masqué,
  // ce qui correspond à « le prochain clic affichera tout ».
  const boutonTous = document.querySelector('#filtres-projets .filtre-projet.tous');
  if (boutonTous) {
    const tousAffiches = nomsProjetsDisponibles().every(nom => projetsFiltresActifs.has(nom));
    boutonTous.classList.toggle('inactif', !tousAffiches);
    boutonTous.title = tousAffiches ? 'Tout masquer' : 'Tout afficher';
  }
}

// Convertit une couleur hexadécimale #RRGGBB en rgba() avec l'alpha demandé.
// Sert aux fonds translucides (survol/sélection) propres à chaque projet.
function avecOpacite(hex, alpha) {
  const m = /^#?([0-9a-f]{6})$/i.exec(hex || '');
  if (!m) return hex;
  const n = parseInt(m[1], 16);
  return 'rgba(' + ((n >> 16) & 255) + ',' + ((n >> 8) & 255) + ','
       + (n & 255) + ',' + alpha + ')';
}

// ─── Case à cocher « traité/lu » par résultat (issue #154, refondue #636) ──────
// Repère visuel personnel pour Alain (« ce résultat, je l'ai déjà traité/lu »),
// SANS logique métier. Depuis l'issue #636, l'état ne vit PLUS dans le
// localStorage mais CÔTÉ SERVEUR (store.casesCochees, routes /cases-cochees) :
// il survit à un plantage du PC et est identique quel que soit le navigateur ou
// l'adresse d'accès (localhost / --lan). Toute la logique (état serveur, copie
// fiable au cochage, « Cocher tout », remise à zéro) vit dans le module dédié
// static/js/resultats_coches.js ; ces fonctions ne sont plus que de minces
// relais appelés par le markup inline des lignes (onchange/onclick) et par
// majPastillesFiltres. Repli sûr (false / no-op) tant que le module n'est pas prêt.
function estResultatCoche(projet, numero) {
  if (window.Bridge && window.Bridge.resultatsCoches) {
    return window.Bridge.resultatsCoches.estCoche(projet, numero);
  }
  return false;
}
// Bascule appelée par onchange de la case → module dédié (persistance serveur,
// grisage, pastilles, et copie fiable au cochage — jamais de faux succès).
function basculerCocheResultat(event, projet, numero) {
  if (window.Bridge && window.Bridge.resultatsCoches) {
    window.Bridge.resultatsCoches.basculer(event, projet, numero);
  }
  // Issue #940 : la garde #878 (coucheResultatEnInteraction) ne doit
  // considérer cette case « en interaction » que pendant son geste RÉEL
  // (mousedown → ce `change`), jamais au-delà simplement parce qu'elle garde
  // le focus ensuite (ce qu'un clic de souris fait tant que rien d'autre ne
  // le prend). `basculer` ci-dessus a déjà engagé, SYNCHRONEMENT, la copie
  // presse-papier (étape 1 de basculer — dans la fenêtre d'activation
  // utilisateur) : retirer le focus ICI ne peut donc plus annuler le clic
  // (objectif de #878), et met fin à la garde dès que son effet a eu lieu.
  const cb = event && event.target;
  if (cb && cb.blur) cb.blur();
}

// Relit l'état serveur (depuis #636, voir estResultatCoche ci-dessus) et
// resynchronise l'état de TOUTES les cases à cocher « résultat » actuellement
// dans le DOM (issue #462). construireLigneIssueDOM lit déjà cet état à la
// CONSTRUCTION d'une ligne, mais rien ne garantissait qu'un futur redessin
// partiel (heartbeat, SSE) passe par cette construction — ce filet de
// sécurité resynchronise explicitement après coup, pour que l'état
// coché/décoché survive à toute mise à jour dynamique du DOM exactement
// comme il survit à un F5.
function restaurerCasesCocheesResultats() {
  document.querySelectorAll('.ligne-issue').forEach(ligne => {
    const cb = ligne.querySelector('.coche-resultat');
    if (!cb) return;
    // Garde #463 : ne jamais écraser la case sur laquelle l'utilisateur est
    // EN TRAIN d'agir (focus actif au moment de l'appel). basculerCocheResultat
    // gère déjà cette case précise ; la resynchroniser ici en pleine bascule
    // recréerait la course qui, sur Edge/Firefox Windows, pouvait annuler le
    // clic avant même que le onchange ne déclenche la copie (régression #462).
    if (document.activeElement === cb) return;
    const coche = estResultatCoche(ligne.dataset.projet, ligne.dataset.numero);
    cb.checked = coche;
    ligne.classList.toggle('resultat-traite', coche);
  });
  // Repère « prêt à copier » (issue #835 point 2) : relu ici aussi, pour
  // qu'un redessin partiel (lignes reconstruites) reflète immédiatement l'état
  // déjà connu du module dédié, sans attendre son prochain cycle de 30s.
  if (window.Bridge && window.Bridge.resultatsCoches && window.Bridge.resultatsCoches.majReperesVisibles) {
    window.Bridge.resultatsCoches.majReperesVisibles();
  }
}

// Construit l'élément DOM d'UNE ligne d'issue (case à cocher, pastille,
// badges ✅/Diff/All, titre) — markup PARTAGÉ entre la liste principale de
// l'onglet Résultats (rendreListeIssues) et la fenêtre de recherche par titre
// (issue #321), pour que chaque résultat de recherche soit une réplique EXACTE
// d'une ligne de l'onglet. Les badges ✅/Diff/All sont câblés ICI (leur action
// copierReponseDepuisBadge & consorts ne dépend d'aucun contexte, juste de
// projet+numéro) ; en revanche onclick/ondblclick de la ligne elle-même ne
// sont PAS posés ici — chaque appelant les branche selon son propre contexte
// (sélection + zone de détail cible).
function construireLigneIssueDOM(it) {
  const etat = (it.state || '').toUpperCase() === 'CLOSED' ? 'fermé' : 'ouvert';
  const couleur = couleurProjetResultats(it.projet);
  const numero = String(it.number);
  // Horodatage en heure locale du navigateur (issue #58). Depuis l'issue #95,
  // la ligne n'affiche QUE l'heure "HH:MM:SS" (colonne plus étroite) ; la date
  // complète "DD/MM/YYYY HH:MM:SS" reste disponible au survol (attribut title).
  const dObj = it.createdAt ? new Date(it.createdAt) : null;
  const heureCreation = dObj
    ? dObj.toLocaleTimeString('fr-FR', {
        hour: '2-digit', minute: '2-digit', second: '2-digit'
      })
    : '';
  const dateCreation = dObj
    ? dObj.toLocaleString('fr-FR', {
        day: '2-digit', month: '2-digit', year: 'numeric',
        hour: '2-digit', minute: '2-digit', second: '2-digit'
      })
    : '';
  const ligne = document.createElement('div');
  ligne.className = 'ligne-issue';
  ligne.dataset.projet = it.projet;
  ligne.dataset.numero = numero;
  // Horodatage de CETTE construction (issue #878, journal de diagnostic de
  // la copie presse-papier) : lu par static/js/resultats_coches.js pour
  // savoir si la ligne a été (re)dessinée depuis moins de quelques secondes
  // au moment d'un clic sur sa case — corrélation avec un clic resté sans
  // effet, sans rapport avec le choix de remplacer ou non la ligne (voir les
  // gardes de remplacerLigneIssue/rendreListeIssues ci-dessous).
  ligne.dataset.redessineeA = String(Date.now());
  // Case à cocher libre (issue #154) : repère visuel personnel d'Alain, SANS
  // aucune signification métier. État persisté côté navigateur uniquement
  // (localStorage), jamais envoyé au serveur. On lit l'état mémorisé pour
  // pré-cocher la case et marquer la ligne « traitée » dès le rendu (texte
  // grisé + fond pâle, badges colorés préservés — voir .resultat-traite, #155).
  const dejaCoche = estResultatCoche(it.projet, numero);
  if (dejaCoche) ligne.classList.add('resultat-traite');
  // TYPE de l'issue (pattern chef/ouvriers, issue #86) porté en dataset :
  // exploité par appliquerFiltresListe() pour masquer les ouvriers au besoin.
  ligne.dataset.type = typeIssue(it);
  // Texte de la ligne en noir par défaut (issue #535 — auparavant coloré à la
  // couleur du projet) : peindre TOUTE une ligne de liste (date, titre,
  // badges) au fond coloré + texte noir du nouveau système serait, sur une
  // liste multi-projets, une mosaïque de fonds saturés bien plus lourde à
  // scanner que la pastille ● ci-dessous (déjà fond coloré, inchangée) —
  // c'est elle qui porte l'identité projet de la ligne, pas le texte. Fonds
  // translucides propres au projet portés par des variables CSS, exploités
  // par .ligne-issue:hover/.selectionnee (inchangé).
  ligne.style.setProperty('--bg-hover', avecOpacite(couleur, 0.10));
  ligne.style.setProperty('--bg-sel',   avecOpacite(couleur, 0.20));
  ligne.title = 'Double-cliquez pour afficher le détail de cette issue';
  // Gauche : badges emoji (✅ ✏️ ⚠️ ○) + pastille ● colorée du projet.
  // Centre : #N — titre [état].
  // Le badge ✅ des issues FERMÉES portant le label « done » (les seules qui
  // ont une réponse CCL) devient cliquable : un clic copie directement la
  // réponse CCL sans ouvrir le détail (issue #62).
  // Préfixe visuel du TYPE (🎯 chef / 👷 ouvrier / rien) et de l'OS CIBLE
  // (🪟 for-windows / rien) devant les badges. Deux dimensions distinctes et
  // cumulables : un ouvrier for-windows affiche « 👷🪟 » (issue #165).
  const prefType = prefixeTypeIssue(it) + prefixeOSCible(it);
  const nomsLabelsLigne = (it.labels || [])
    .map(l => ((l && l.name) || l || '').toLowerCase());
  // Ligne OUVERTE (issue #641, refonte web étape 6) : ⚠️ needs-human / ✏️
  // mode_write deviennent des actions cliquables (retirer needs-human /
  // interrompre) + contrôle de son propre à l'issue — voir actions_ligne.js.
  // Ligne FERMÉE : préfixe purement statique inchangé (prefixeIssue).
  const prefixeOuAction = (etat === 'ouvert' && window.Bridge && window.Bridge.actionsLigne)
    ? window.Bridge.actionsLigne.rendreActionsLigneOuverte(it.projet, numero, it.labels, it.title)
    : prefixeIssue(it.labels);
  let badgesHtml = (prefType ? prefType + ' ' : '') + prefixeOuAction;
  if (etat === 'fermé' && nomsLabelsLigne.includes('done')
      && badgesHtml.includes('✅')) {
    // Trois badges aux rôles distincts et non redondants (issue #116) :
    //   ✅ (vert) → réponse CCL COMPLÈTE seule (plus jamais le résumé),
    //   « Diff »  → diff seul du/des commit(s) associé(s),
    //   « All »   → réponse complète + diff ensemble.
    // Le badge ✅ (vert) copie la réponse CCL COMPLÈTE (résumé + détails), sans
    // le diff. Le résumé seul n'est plus copié par aucun badge (issue #116).
    badgesHtml = badgesHtml.replace('✅',
      '<span class="badge-copie-ccl" title="Copier la réponse CCL complète"'
      + ' onclick="copierReponseDepuisBadge(event, \''
      + escapeHtml(it.projet) + '\', ' + Number(numero) + ')">✅</span>');
    // Badge « Diff » (issue #116) : copie UNIQUEMENT le diff du/des commit(s)
    // associé(s) (résultat de git show), sans la réponse. Sans commit (issue en
    // lecture seule), comportement neutre — rien n'est copié, pas d'erreur.
    badgesHtml +=
      '<span class="badge-copie-diff" title="Copier le diff seul du/des commit(s)"'
      + ' onclick="copierDiffDepuisBadge(event, \''
      + escapeHtml(it.projet) + '\', ' + Number(numero) + ')">Diff</span>';
    // Badge « All » (issue #116) : copie, en un seul geste, la réponse CCL
    // COMPLÈTE suivie du diff du/des commit(s) associé(s). Sans commit (lecture
    // seule), copie la réponse seule — sans section diff vide ni erreur.
    badgesHtml +=
      '<span class="badge-copie-all" title="Copier la réponse complète + le diff"'
      + ' onclick="copierToutEtDiffDepuisBadge(event, \''
      + escapeHtml(it.projet) + '\', ' + Number(numero) + ')">All</span>';
  }
  // Badge « modèle forcé » (issue #638) : n'apparaît QUE si l'issue a forcé un
  // modèle (champ MODELE de son en-tête) différent du défaut de son projet. La
  // décision est prise par l'unique fonction testée du moteur Résultats
  // (window.Bridge.resultats.calculerBadgeModele) — repli silencieux (aucun
  // badge) si le pont n'est pas encore disponible. Le badge se place APRÈS le
  // titre et AVANT les badges de temps, sans les recouvrir.
  // Span TOUJOURS présent dans le DOM, masqué (display:none) si rien à
  // afficher — comme .ligne-estimation/.ligne-tempsrestant ci-dessous (issue
  // #640) : sans cette présence systématique, majBadges() n'aurait rien à
  // retrouver via querySelector pour mettre à jour ce badge sur une ligne
  // déjà construite (ex. backfill de modele/modele_defaut à debut_issue),
  // et resterait contraint de reconstruire toute la ligne pour l'afficher.
  const decisionModele = (window.Bridge && window.Bridge.resultats
      && window.Bridge.resultats.calculerBadgeModele)
    ? window.Bridge.resultats.calculerBadgeModele(it.modele, it.modele_defaut)
    : { afficher: false };
  const badgeModeleHtml =
    '<span class="badge-modele"' + (decisionModele.afficher ? '' : ' style="display:none"')
    + ' title="' + escapeHtml(decisionModele.titre || '') + '">'
    + escapeHtml(decisionModele.label || '') + '</span>';
  // Badge « sans REDACTEUR » (issue #647) : signale, sans jamais bloquer la
  // création, qu'une issue a été créée sans le champ optionnel REDACTEUR
  // (label GitHub `sans-redacteur`, posé par construire_labels() côté
  // watcher_issues_inbox.py). Même patron que le badge modèle ci-dessus :
  // span TOUJOURS présent, masqué si rien à afficher, pour que majBadges()
  // puisse le retrouver via querySelector sans reconstruire la ligne.
  const decisionSansRedacteur = (window.Bridge && window.Bridge.resultats
      && window.Bridge.resultats.calculerBadgeSansRedacteur)
    ? window.Bridge.resultats.calculerBadgeSansRedacteur(it.labels)
    : { afficher: false };
  const badgeSansRedacteurHtml =
    '<span class="badge-sans-redacteur"' + (decisionSansRedacteur.afficher ? '' : ' style="display:none"')
    + ' title="' + escapeHtml(decisionSansRedacteur.titre || '') + '">⚠</span>';
  // Badge « sans COMPLEXITE » (issue #844) : même patron que le badge sans
  // REDACTEUR ci-dessus (label GitHub `sans-complexite`, posé par
  // construire_labels() côté watcher_issues_inbox.py ET app/issues.py).
  // Symbole et couleur distincts (resultats.css) pour rester reconnaissable
  // au premier coup d'œil face au badge sans REDACTEUR.
  const decisionSansComplexite = (window.Bridge && window.Bridge.resultats
      && window.Bridge.resultats.calculerBadgeSansComplexite)
    ? window.Bridge.resultats.calculerBadgeSansComplexite(it.labels)
    : { afficher: false };
  const badgeSansComplexiteHtml =
    '<span class="badge-sans-complexite"' + (decisionSansComplexite.afficher ? '' : ' style="display:none"')
    + ' title="' + escapeHtml(decisionSansComplexite.titre || '') + '">❔</span>';
  ligne.innerHTML =
    // Case à cocher libre (issue #154), tout à gauche de la ligne. Le clic ne
    // doit PAS sélectionner/ouvrir l'issue (stopPropagation) ; onchange délègue
    // à basculerCocheResultat() qui persiste l'état dans localStorage.
    '<input type="checkbox" class="coche-resultat"'
    + (dejaCoche ? ' checked' : '')
    + ' title="Repère personnel : marquer ce résultat comme traité/lu"'
    + ' onclick="event.stopPropagation()"'
    + ' onchange="basculerCocheResultat(event, \''
    + escapeHtml(it.projet) + '\', ' + Number(numero) + ')">'
    // Repère « prêt à copier » (issue #835 point 2) : span TOUJOURS présent
    // (masqué par défaut), même patron que badge-modele/badge-sans-redacteur
    // ci-dessous — mis à jour sans reconstruire la ligne par
    // window.Bridge.resultatsCoches.majReperesVisibles (module dédié, seul à
    // connaître l'état des textes préparés).
    + '<span class="repere-pret-copie" style="display:none"'
    + ' title="Rapport prêt : la copie sera immédiate">✓</span>'
    + '<span class="ligne-date" title="' + escapeHtml(dateCreation) + '"'
    + ' style="font-size:11px;color:#999;'
    + 'min-width:66px;font-family:monospace">' + escapeHtml(heureCreation) + '</span>'
    + '<span class="ligne-gauche">'
    + '<span class="ligne-badges">' + badgesHtml + '</span>'
    + '<span class="pastille-ligne" style="background:' + couleur + '"></span>'
    + '</span>'
    + '<span class="ligne-texte">#' + escapeHtml(numero) + ' — '
    + escapeHtml(it.title) + '</span>'
    // Suffixe [fermé]/[ouvert] sorti du span tronqué (issue #700) : span
    // distinct avec flex-shrink:0 (resultats.css) pour ne jamais disparaître
    // derrière l'ellipsis d'un titre long.
    + '<span class="ligne-etat">[' + etat + ']</span>'
    // Badge « modèle forcé » (issue #638) : entre le titre et les badges de
    // temps, présent aussi pour les issues fermées (rien pour la majorité).
    + badgeModeleHtml
    // Badge « sans REDACTEUR » (issue #647) : juste après, même raison
    // d'être présent aussi sur une issue fermée.
    + badgeSansRedacteurHtml
    // Badge « sans COMPLEXITE » (issue #844) : juste après, même raison
    // d'être présent aussi sur une issue fermée.
    + badgeSansComplexiteHtml
    // Badge d'estimation prédictive (issue #108) PUIS badge de temps restant
    // (issues #91/#106) : l'estimation (durée médiane historique du même
    // projet+type+mode) s'affiche JUSTE AVANT le décompte, qui reste inchangé.
    // Ces deux spans vides sont remplis/actualisés par le moteur Résultats
    // (window.Bridge.resultats.majBadges, static/js/resultats.js, issue #627).
    + (etat === 'ouvert'
        ? '<span class="ligne-estimation" style="display:none"></span>'
          + '<span class="ligne-tempsrestant" style="display:none"></span>'
        : '');
  return ligne;
}

// (Re)construit la liste HTML cliquable à partir de listeIssuesResultats. TOUTES
// les issues sont rendues comme lignes ; le filtre projet ne fait que masquer
// (display:none) les lignes des projets inactifs. Chaque ligne est coloriée à la
// couleur de son projet ; le clic simple sélectionne (selectionnerLigne), le
// double-clic charge et affiche le détail (afficherIssue, issue #261). Si
// reset=true, la sélection courante est conservée si elle existe toujours
// (voir restaurerSelectionApresRendu, issue #943) ; seule une sélection
// absente/disparue retombe sur la première issue visible.
// Câble le clic simple (sélection seule, issue #261), le ctrl+clic (détail +
// défilement jusqu'au résultat CCL) et le double-clic (détail) d'une ligne.
// Extrait de rendreListeIssues pour être réutilisé par remplacerLigneIssue
// (issue #334), qui reconstruit une ligne isolée après vérification du
// dépassement TIMEOUT — même rendu, mêmes gestes qu'un rendu de liste complet.
function brancherEvenementsLigneIssue(ligne, it) {
  const numero = String(it.number);
  ligne.onclick = async (event) => {
    event.preventDefault();
    if (event.ctrlKey) {
      await afficherIssue(it.projet, numero);
      setTimeout(() => {
        const cible = document.querySelector('#zone-issue .commentaire.resultat')
                   || document.querySelector('#zone-issue .commentaire:last-child');
        if (cible) cible.scrollIntoView({behavior: 'smooth', block: 'start'});
      }, 100);
    } else {
      selectionnerLigne(it.projet, numero);
    }
  };
  ligne.ondblclick = async (event) => {
    event.preventDefault();
    await afficherIssue(it.projet, numero);
  };
}

// Garde (issue #878) : étend aux deux reconstructions ci-dessous
// (rendreListeIssues/remplacerLigneIssue) la garde posée par #462/#463 dans
// restaurerCasesCocheesResultats (« ne jamais toucher la case sur laquelle
// l'utilisateur est EN TRAIN d'agir »). Un checkbox reçoit le FOCUS au
// mousedown, AVANT que le navigateur ne déclenche `click` puis `change` —
// si le nœud lui-même est détruit et remplacé entre ces deux instants (par
// un événement /stream `fin_issue` en plein redessin de la ligne qui vient
// de se terminer, ou par la resynchronisation complète de la liste après un
// long retour d'onglet/une reconnexion SSE), le navigateur n'a plus de cible
// vivante à qui livrer `click`/`change` : le clic n'a ALORS AUCUN EFFET, ni
// `basculerCocheResultat` ni donc la copie ne s'exécutent (issue #878 —
// mécanisme établi par relecture du code : remplacerLigneIssue/
// rendreListeIssues remplaçaient jusqu'ici la case SANS AUCUNE garde,
// contrairement à restaurerCasesCocheesResultats). Renvoie l'élément
// `.coche-resultat` actif s'il est dans `racine`, sinon null.
//
// Bornée dans le temps depuis l'issue #940 (pas par cette fonction elle-même,
// qui ne fait toujours qu'une lecture de focus) : `basculerCocheResultat`
// retire désormais le focus de la case dès que son `change` est traité (fin
// réelle du geste), et `differerRenduSurCoche` ci-dessous plafonne de toute
// façon le report à DELAI_MAX_REPORT_RENDU_MS — AVANT #940, une case cochée
// par un clic gardait le focus tant que rien d'autre ne le prenait (aucun
// clic ailleurs, aucune touche), et un rendu demandé pendant ce temps
// attendait alors INDÉFINIMENT (symptôme : ligne d'une issue tout juste
// créée absente jusqu'au prochain ↻ manuel).
function coucheResultatEnInteraction(racine) {
  const actif = document.activeElement;
  if (!actif || !actif.classList || !actif.classList.contains('coche-resultat')) return null;
  if (racine && racine.contains && !racine.contains(actif)) return null;
  return actif;
}

// Plafond du report d'un rendu différé par la garde #878 (issue #940 point
// 3) — FILET DE SÉCURITÉ, pas le délai normal attendu : en usage normal,
// `basculerCocheResultat` retire le focus de la case dès que son `change`
// est traité, ce qui conclut `differerRenduSurCoche` ci-dessous bien avant
// ce plafond (focusout immédiat). Il ne s'applique donc que dans les cas
// résiduels où aucun `change`/`focusout` ne survient (ex. case focalisée au
// clavier sans être basculée) — « de l'ordre de la seconde » demandé par la
// tâche, pour qu'un rendu ne reste JAMAIS en attente plus longtemps, même si
// le focus n'a pas bougé.
const DELAI_MAX_REPORT_RENDU_MS = 1000;

// Diffère l'exécution de `executer` (un rendu que la garde #878 vient de
// bloquer — `coche` est l'élément renvoyé par coucheResultatEnInteraction)
// jusqu'à la fin RÉELLE du geste en cours sur `coche`, et jamais plus tard
// que DELAI_MAX_REPORT_RENDU_MS après cet appel (issue #940 points 2 et 3) :
// le PREMIER de son `focusout` (déclenché dès que basculerCocheResultat lui
// retire le focus après son `change`, ou si l'utilisateur déplace lui-même
// le focus ailleurs) ou de ce plafond déclenche `executer`, jamais les deux.
// Journalise (point 4) la durée RÉELLE du report, dans logs/charge_interface.log.
function differerRenduSurCoche(coche, typeRendu, executer) {
  const debut = Date.now();
  let fait = false;
  const conclure = () => {
    if (fait) return;
    fait = true;
    clearTimeout(minuteur);
    coche.removeEventListener('focusout', conclure);
    journaliserRenduDiffere(typeRendu, Date.now() - debut);
    executer();
  };
  coche.addEventListener('focusout', conclure, { once: true });
  const minuteur = setTimeout(conclure, DELAI_MAX_REPORT_RENDU_MS);
}

// Journalise côté serveur (logs/charge_interface.log, POST
// /journal-rendu-differe, issue #940 point 4) un rendu différé par la garde
// #878 puis exécuté — type de rendu et durée RÉELLE du report en
// millisecondes, pour vérifier à l'usage qu'il reste court. Best-effort
// strict, comme le reste de ce journal (voir
// resultats.js::journaliserReouvertureStream) : un échec réseau ne doit
// jamais se faire remarquer, ni retarder le rendu lui-même (déjà exécuté par
// differerRenduSurCoche avant cet appel).
function journaliserRenduDiffere(typeRendu, dureeReportMs) {
  if (window.Bridge && window.Bridge.api) {
    window.Bridge.api.post('/journal-rendu-differe',
      { type_rendu: typeRendu, duree_report_ms: dureeReportMs }, { silencieux: true }).catch(() => {});
  }
}

function rendreListeIssues(reset) {
  const zone = document.getElementById('liste-issues');
  // Garde #878 (voir coucheResultatEnInteraction ci-dessus) : une
  // resynchronisation complète (retour d'onglet après ≥30s masqué, ou
  // reconnexion SSE — static/js/resultats.js::surOuvertureSse) détruirait
  // TOUTES les cases, y compris celle sur laquelle l'utilisateur vient de
  // cliquer à l'instant du retour. Différé (durée bornée, voir
  // differerRenduSurCoche ci-dessus — issue #940) plutôt que sauté : la
  // liste reste à jour, juste pas EN PLEIN GESTE. Appelle DIRECTEMENT
  // executerRenduListeIssues (PAS rendreListeIssues elle-même) : au plafond,
  // le focus peut n'avoir toujours pas bougé — se rappeler ici réarmerait la
  // même garde et reporterait indéfiniment malgré le plafond déjà écoulé
  // (c'est précisément le report SANS LIMITE de l'issue #940 qu'il faut
  // éviter). Le rendu forcé au plafond relit quand même les données les plus
  // fraîches connues : executerRenduListeIssues lit listeIssuesResultats
  // (variable globale) au moment où elle s'exécute, pas au moment de l'appel
  // différé.
  const cocheActive = coucheResultatEnInteraction(zone);
  if (cocheActive) {
    differerRenduSurCoche(cocheActive, 'liste', () => executerRenduListeIssues(reset));
    return;
  }
  executerRenduListeIssues(reset);
}

// Corps RÉEL du rendu de la liste, extrait de rendreListeIssues (issue #940)
// pour que le rendu forcé au plafond de differerRenduSurCoche ne repasse pas
// par la garde #878 (voir rendreListeIssues ci-dessus).
function executerRenduListeIssues(reset) {
  const zone = document.getElementById('liste-issues');
  zone.innerHTML = '';
  if (!listeIssuesResultats.length) {
    zone.innerHTML = '<div class="issue-vide">Aucune issue à afficher</div>';
    document.getElementById('zone-issue').innerHTML =
      '<div class="issue-vide">Aucune issue à afficher</div>';
    return;
  }
  for (const it of listeIssuesResultats) {
    const ligne = construireLigneIssueDOM(it);
    brancherEvenementsLigneIssue(ligne, it);
    zone.appendChild(ligne);
  }
  appliquerFiltresListe();
  restaurerCasesCocheesResultats();
  if (window.Bridge && window.Bridge.resultats) window.Bridge.resultats.majBadges();
  majPastillesFiltres();
  if (reset) restaurerSelectionApresRendu();
}

// Après un rendu COMPLET de la liste (rechargement réseau — ↻, réveil, flux
// silencieux — ou événement début/fin/création d'issue, issue #933) : la
// reconstruction ci-dessus repart d'un #liste-issues vide, donc plus aucune
// ligne ne porte .selectionnee. Issue #943 : si l'issue actuellement
// sélectionnée (projetCourant/numeroCourant, INCHANGÉS par ce rendu) est
// toujours présente ET visible dans la liste rafraîchie, on se contente de
// remarquer sa ligne et de rafraîchir le panneau Infrastructure (purement
// local, cf. docs/contexte/interface_rafraichissement.md) — zone de détail
// ET panneau d'actions restent sur la MÊME issue, sans relancer son
// chargement (on n'appelle PAS selectionnerLigne/afficherIssue). Un
// changement de projet/filtre ne passe pas par ici (basculerFiltreProjet/
// basculerTousLesFiltres/basculerFiltreOuvriers appellent directement
// selectionnerPremiereVisible si la sélection devient masquée) : seuls les
// cas « pas de sélection », « issue disparue de la liste » ou « issue
// filtrée/masquée » retombent sur le comportement historique (issue #261).
function restaurerSelectionApresRendu() {
  if (projetCourant != null && numeroCourant != null) {
    const ligne = trouverLigneIssue(projetCourant, numeroCourant);
    if (ligne && ligne.style.display !== 'none') {
      ligne.classList.add('selectionnee');
      rafraichirPanneauLateralResultats();
      return;
    }
  }
  selectionnerPremiereVisible();
}

// Masque/affiche les lignes selon les projets actifs ET le filtre ouvriers
// (filtre = display:none). Une ligne ouvrière reste masquée tant que le toggle
// « 👷 Ouvriers » est inactif (issue #86).
function appliquerFiltresListe() {
  // Quota adaptatif par projet (issue #136) : au lieu d'un plafond fixe, le
  // nombre d'issues affichées par projet dépend du nombre de projets actifs
  // dans le filtre. 1 projet → 30 ; 2 → 15 ; 3 → 10 ; 4 → 7 ; etc. Ce calcul
  // reste basé sur 30 (délibérément non touché par #271) : il plafonne ce qui
  // est MONTRÉ, indépendamment de limiteIssuesProjet() qui plafonne ce qui est
  // TÉLÉCHARGÉ. Si la limite de téléchargement est plus basse que ce quota
  // d'affichage, ce dernier n'a simplement rien de plus à masquer — sans
  // conséquence, les deux mécanismes ne se contredisent pas.
  const nActifs = projetsFiltresActifs.size;
  const quota   = nActifs > 0 ? Math.max(1, Math.floor(30 / nActifs)) : 0;

  // Compteur par projet, incrémenté dans l'ordre du DOM (déjà trié par date
  // décroissante globale) uniquement pour les lignes réellement affichables
  // (projet actif ET non masquée par le filtre ouvriers).
  const comptes = {};
  document.querySelectorAll('#liste-issues .ligne-issue').forEach(ligne => {
    const projet         = ligne.dataset.projet;
    const projetVisible  = projetsFiltresActifs.has(projet);
    const ouvrierMasque  = ligne.dataset.type === 'ouvrier' && !filtreOuvriersActif;
    let visible = projetVisible && !ouvrierMasque;
    if (visible) {
      const n = comptes[projet] || 0;
      if (n < quota) comptes[projet] = n + 1;   // dans le quota → on la garde
      else visible = false;                     // quota atteint → masquée
    }
    ligne.style.display = visible ? '' : 'none';
  });
}

// ─── Miroir des données de temps (issue #627) ─────────────────────────────
// Le moteur de décompte/estimation (chargement des temps, calcul et application
// des badges, fetch unique post-dépassement #334, tick 1 s, canal /stream) vit
// désormais dans static/js/resultats.js, avec le store pour source de vérité.
// app.js n'en garde qu'un MIROIR (timingIssues), tenu à jour par resultats.js via
// __resultatsSetTiming, pour les fonctionnalités hors périmètre #627 encore ici
// (panneau latéral : resumeProjetMonitoring). cleTiming reste la clé partagée.
let timingIssues = {};   // MIROIR "projet#numero" → {timeout, max_essais, backoff, debut, sans_limite, estimation}

function cleTiming(projet, numero) { return projet + '#' + numero; }

// Retrouve la ligne DOM d'une issue par projet+numéro (pas de sélecteur CSS
// construit à partir de valeurs externes, pour rester robuste à un nom de
// projet contenant des caractères spéciaux).
function trouverLigneIssue(projet, numero) {
  numero = String(numero);
  return [...document.querySelectorAll('#liste-issues .ligne-issue')]
    .find(l => l.dataset.projet === projet && l.dataset.numero === numero);
}

// Remplace intégralement la ligne DOM d'une issue par une version reconstruite
// à partir des données fraîches `it` — même rendu et mêmes gestes (clic/double-
// clic) qu'un ↻ manuel global, mais restreint à cette seule ligne (issue #334).
// Appelée en direct depuis l'événement /stream `fin_issue`/`debut_issue`
// (static/js/resultats.js, via window.__resultatsRemplacerLigne) — c'est-à-dire
// potentiellement AU MOMENT MÊME où Alain clique la case de l'issue qui vient
// de se terminer (issue #878, voir coucheResultatEnInteraction ci-dessus).
function remplacerLigneIssue(ligneAncienne, it) {
  const cocheActive = coucheResultatEnInteraction(ligneAncienne);
  if (cocheActive) {
    // Différé (durée bornée, voir differerRenduSurCoche ci-dessus — issue
    // #940) : relit les données les PLUS FRAÎCHES connues pour cette issue
    // au moment de l'exécution (pas celles, potentiellement périmées, de cet
    // appel différé) — même lecture que window.__resultatsRemplacerLigne.
    // Appelle DIRECTEMENT executerRemplacementLigneIssue (PAS
    // remplacerLigneIssue elle-même) : au plafond, le focus peut n'avoir
    // toujours pas bougé — se rappeler ici réarmerait la même garde et
    // reporterait indéfiniment malgré le plafond déjà écoulé (voir
    // rendreListeIssues/executerRenduListeIssues ci-dessus, même raison).
    differerRenduSurCoche(cocheActive, 'ligne', () => {
      const fraiche = listeIssuesResultats.find(
        (x) => x.projet === it.projet && String(x.number) === String(it.number));
      const ligneActuelle = trouverLigneIssue(it.projet, String(it.number));
      if (fraiche && ligneActuelle) executerRemplacementLigneIssue(ligneActuelle, fraiche);
    });
    return;
  }
  executerRemplacementLigneIssue(ligneAncienne, it);
}

// Corps RÉEL du remplacement d'une ligne, extrait de remplacerLigneIssue
// (issue #940) pour que le remplacement forcé au plafond de
// differerRenduSurCoche ne repasse pas par la garde #878 (voir
// remplacerLigneIssue ci-dessus).
function executerRemplacementLigneIssue(ligneAncienne, it) {
  const nouvelle = construireLigneIssueDOM(it);
  brancherEvenementsLigneIssue(nouvelle, it);
  if (ligneAncienne.classList.contains('selectionnee')) nouvelle.classList.add('selectionnee');
  ligneAncienne.replaceWith(nouvelle);
  appliquerFiltresListe();
  restaurerCasesCocheesResultats();
  if (window.Bridge && window.Bridge.resultats) window.Bridge.resultats.majBadges();
  majPastillesFiltres();
}
// ── Panneau latéral de l'onglet Résultats — glue de transition (issue #628) ──
// Le panneau lui-même (rendu, événements, cycle de vie) a été sorti vers
// static/js/panneau_lateral.js (refonte web étape 4, ARCHITECTURE.md §6.7).
// Il ne reste ici que ce qui dépend d'un état encore propriété d'app.js
// (listeIssuesResultats/timingIssues/projetCourant/numeroCourant : liste des
// issues — autres étapes de la refonte), exposé au module via le pont
// (appelerAncien, voir socle/pont.js). ccwProjetsConnus a rejoint
// static/js/ccw.js (issue #649) : le panneau l'importe désormais directement.

// Résumé « X en cours, Y en file » d'un projet (issue #381), calculé
// UNIQUEMENT à partir de données déjà en mémoire — jamais de fetch réseau
// supplémentaire ici : le monitoring se rafraîchit déjà tout seul toutes les
// 30s (rendrePanneauLateralMonitoring), un appel gh par projet à ce rythme
// reproduirait la surconsommation de quota GraphQL déjà corrigée par
// l'issue #270. « en cours » = issue ouverte for-linux/for-windows (ni done ni
// needs-human) dont l'ACK watcher est déjà connu (timingIssues[...].debut
// renseigné — ce MIROIR est alimenté par static/js/resultats.js, issue #627) ;
// « en file » = même filtre mais sans ACK connu — soit réellement en attente,
// soit parce que le timing n'a simplement pas encore été chargé pour ce projet.
// enFileLinux (issue #999) : même compte « en file », restreint aux SEULES
// issues for-linux — c'est le watcher CCL qui reste silencieux quand il n'a
// rien à traiter, jamais le volume for-windows (traité par le service CCW du
// projet, ou par le canal central for-windows/Bridge_Agent) : une issue
// for-windows en file ne doit jamais déclencher l'alerte « watcher éteint »
// du watcher CCL (panneau_lateral.js::evaluerAlertesWatchers — constat du
// 09/12/2026, une issue for-windows de Scrabble en file affichait à tort
// « 1 en file, watcher éteint » alors que le watcher CCW de Scrabble
// tournait). enFile (les deux types) reste inchangé pour l'affichage
// « N en cours, N en file » du panneau.
function resumeProjetMonitoring(nom) {
  let enCours = 0, enFile = 0, enFileLinux = 0;
  listeIssuesResultats.forEach(it => {
    if (it.projet !== nom) return;
    if ((it.state || '').toUpperCase() !== 'OPEN') return;
    const noms = (it.labels || []).map(l => ((l && l.name) || l || '').toLowerCase());
    if (!noms.includes('for-linux') && !noms.includes('for-windows')) return;
    if (noms.includes('done') || noms.includes('needs-human')) return;
    const t = timingIssues[cleTiming(nom, it.number)];
    if (t && t.debut) {
      enCours++;
    } else {
      enFile++;
      if (noms.includes('for-linux')) enFileLinux++;
    }
  });
  return {enCours: enCours, enFile: enFile, enFileLinux: enFileLinux};
}

// Sélection courante (projet/numéro + issue correspondante dans
// listeIssuesResultats), lue par le panneau latéral pour sa zone d'actions
// contextuelles et son bouton « Tester le son » (issue #628).
function obtenirIssueSelectionnee() {
  const it = (projetCourant && numeroCourant)
    ? listeIssuesResultats.find(
        x => x.projet === projetCourant && String(x.number) === String(numeroCourant))
    : null;
  return {projet: projetCourant, numero: numeroCourant, issue: it || null};
}

// Reflète dans listeIssuesResultats (sans refetch réseau) un label de
// notification basculé depuis le panneau latéral (toggleLabelNotif,
// static/js/panneau_lateral.js), pour rester cohérent avec l'état affiché
// ailleurs (ex. si un autre widget lit aussi les labels de cette issue).
function actualiserLabelIssueLocal(nom, numero, label, actif) {
  const it = listeIssuesResultats.find(
    x => x.projet === nom && String(x.number) === String(numero));
  if (!it) return;
  const dejaPresent = (it.labels || []).some(
    l => ((l && l.name) || l || '').toLowerCase() === label);
  if (actif && !dejaPresent) {
    it.labels = (it.labels || []).concat([{name: label}]);
  } else if (!actif && dejaPresent) {
    it.labels = (it.labels || []).filter(
      l => ((l && l.name) || l || '').toLowerCase() !== label);
  }
}

// Sélectionne la première ligne encore visible SANS charger son détail (voir
// selectionnerLigne, issue #261) ; vide le détail s'il n'y a plus rien à
// afficher. Appelée à l'ouverture de l'onglet, à chaque changement de filtre
// projet et après chaque rafraîchissement de liste — aucun de ces gestes ne
// doit déclencher de fetch réseau.
function selectionnerPremiereVisible() {
  const premiere = [...document.querySelectorAll('#liste-issues .ligne-issue')]
    .find(ligne => ligne.style.display !== 'none');
  if (premiere) {
    selectionnerLigne(premiere.dataset.projet, premiere.dataset.numero);
  } else {
    // Aucune ligne visible (ex. issue #262 : toggle « Tous » à l'état tout
    // masqué) : on retire aussi la classe .selectionnee de la ligne masquée,
    // sinon elle reste marquée sélectionnée en coulisse — un futur retour à
    // l'affichage la retrouverait "déjà sélectionnée" et sauterait la
    // resynchronisation (zone de détail restée sur ce message).
    document.querySelectorAll('#liste-issues .ligne-issue.selectionnee')
      .forEach(ligne => ligne.classList.remove('selectionnee'));
    projetCourant = null;
    numeroCourant = null;
    document.getElementById('zone-issue').innerHTML =
      '<div class="issue-vide">Aucune issue à afficher</div>';
    majBoutonTesterSonActif();
  }
}

function escapeHtml(t) {
  const d = document.createElement('div');
  d.textContent = t == null ? '' : t;
  return d.innerHTML;
}

// Rendu HTML restreint pour la réponse CCL (issue #61). On échappe TOUT le
// corps (aucune balise brute ne survit), puis on ré-autorise uniquement une
// liste blanche de balises sûres SANS attribut. Toute autre balise — ou une
// balise autorisée mais porteuse d'attributs, ex. <details open> ou
// <a href> — ne matche pas et reste échappée : elle s'affiche telle quelle
// plutôt que d'être interprétée. Pas d'injection possible via attributs.
function rendreHtmlRestreint(t) {
  // Échappement déterministe (& d'abord) — ne dépend pas de la sérialisation
  // du navigateur, contrairement à escapeHtml().
  let s = (t == null ? '' : String(t))
    .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
  const balises = ['details','summary','p','br','strong','em','code','pre',
                   'ul','ol','li','h1','h2','h3','h4','h5','h6'];
  balises.forEach(function(b) {
    s = s.split('&lt;' + b + '&gt;').join('<' + b + '>');   // ouvrante <tag>
    s = s.split('&lt;/' + b + '&gt;').join('</' + b + '>'); // fermante </tag>
  });
  // <br> auto-fermant toléré sous ses deux formes courantes.
  s = s.split('&lt;br/&gt;').join('<br/>').split('&lt;br /&gt;').join('<br/>');
  return s;
}

// Cache localStorage du détail d'une issue (issue #52). Clé par projet+numéro
// (window.Bridge.persistance.cleCacheDetail), avec un TTL court : le détail
// (commentaires, état) évolue vite, on n'affiche donc le cache que s'il a
// moins de TTL_DETAIL_MS.

// Projet/numéro actuellement SÉLECTIONNÉ dans la liste (ligne en surbrillance),
// que son détail ait été chargé ou non. Permet au bouton rafraîchir (issue #56)
// de recharger l'issue affichée.
let projetCourant = null;
let numeroCourant = null;
// true seulement si le détail de projetCourant/numeroCourant a réellement été
// chargé (double-clic ou Ctrl+clic — voir afficherIssue), PAS pour une simple
// sélection (clic simple, sélection automatique — voir selectionnerLigne).
// Distingue « ligne mise en évidence » de « détail effectivement demandé »,
// pour que le rafraîchissement (issue #56) ne force pas un fetch que
// l'utilisateur n'a jamais explicitement demandé (issue #261).
let detailCourantCharge = false;
const TTL_DETAIL_MS = 60000;
// Jeton anti-course : chaque appel à afficherIssue l'incrémente ; un fetch qui
// revient alors qu'une autre issue a été demandée entre-temps est ignoré.
let afficherIssueSeq = 0;

// Construit le HTML de détail d'une issue à partir de sa donnée brute (`it`).
// Fonction pure : même sortie depuis le cache et depuis le fetch frais.
function construireHtmlIssue(it, nom) {
  const ferme = (it.state || '').toUpperCase() === 'CLOSED';
  let html = '';
  html += '<div class="issue-titre">#' + escapeHtml(it.number) + ' — ' + escapeHtml(it.title) + '</div>';

  // Badge coloré du projet source (couleur cohérente avec les filtres).
  // Fond coloré + texte noir (issue #535 — auparavant fond coloré + texte
  // BLANC, imprécis sur la partie haute de la plage de clarté 40-90%).
  {
    const sBadge = styleAccentProjet(couleurProjetResultats(nom));
    html += '<div><span class="badge-projet" style="background:' + sBadge.background
          + ';color:' + sBadge.color + '">'
          + '<span class="pastille"></span>' + escapeHtml(nom) + '</span></div>';
  }

  html += '<div class="issue-badges">';
  html += '<span class="badge-etat ' + (ferme ? 'ferme' : 'ouvert') + '">'
        + (ferme ? 'fermé' : 'ouvert') + '</span>';
  for (const lab of (it.labels || [])) {
    html += badgeLabel(lab.name || lab);
  }
  html += '</div>';

  // Plus AUCUN bouton d'action par issue dans ce panneau de détail (issue
  // #950, décision d'Alain) : « Annuler cette issue » et « Interrompre et
  // fermer cette issue » vivaient ici juste avant cette issue — retirés,
  // l'action équivalente vit désormais sur la LIGNE de la liste des
  // résultats (voir static/js/actions_ligne.js), jamais dans un panneau. Un
  // double-clic sur une ligne ouvre ce détail puis le referme parfois
  // quelques secondes plus tard (rafraîchissement) : un bouton de panneau
  // pouvait alors viser une autre issue que celle crue affichée — un bouton
  // de LIGNE ne peut viser que SA PROPRE issue.
  const nomsLabels = (it.labels || []).map(l => ((l.name || l) || '').toLowerCase());

  // Issue en échec définitif (label needs-human) et toujours ouverte : rappel
  // visuel SEUL (jamais un bouton — voir ci-dessus) de l'intervention humaine
  // requise. Les actions « Relancer »/« Fermer » vivent sur la ligne.
  if (!ferme && nomsLabels.includes('needs-human')) {
    html += '<div class="bloc-annuler">'
          + '<span class="traitement-encours">'
          + '⚠️ Échec — intervention humaine requise</span></div>';
  }

  html += '<div class="issue-body">' + escapeHtml(it.body || '(pas de description)') + '</div>';

  const comms = it.comments || [];
  html += '<div class="issue-sep">Commentaires (' + comms.length + ')</div>';
  if (!comms.length) {
    html += '<div class="issue-vide">Aucun commentaire</div>';
  } else {
    // La réponse de CCL (dernier commentaire) est affichée en premier ;
    // les autres commentaires suivent dans l'ordre chronologique.
    const dernier = comms.length - 1;
    const ordre = [dernier, ...comms.map((_, i) => i).filter(i => i !== dernier)];
    ordre.forEach(i => {
      const c = comms[i];
      const auteur = (c.author && c.author.login) ? c.author.login : (c.author || 'inconnu');
      if (i === dernier) {
        // Réponse de CCL : on sépare le résumé court (texte AVANT <details>)
        // du bloc détails verbeux. Le bouton « Copier » est ancré au bloc
        // résumé et ne copie que ce résumé — pas les détails (issue #59).
        const corpsBrut = retirerMarqueurResultat(c.body || '');
        const idxDetails = corpsBrut.indexOf('<details>');
        const resume = (idxDetails >= 0 ? corpsBrut.slice(0, idxDetails) : corpsBrut)
                       .replace(/\s+$/, '');
        const details = idxDetails >= 0 ? corpsBrut.slice(idxDetails) : '';
        // Hash(s) de commit détecté(s) dans la réponse CCL : alimentent l'onglet
        // « Diff » (issue #114). Liste vide pour une issue en lecture seule.
        const hashes = hashesDeCommit(it);
        // Onglet « Réponse » : le contenu actuel (résumé + détails dépliables).
        // Onglet « Diff » : chargé paresseusement au clic (git show du/des
        // commit(s)), ou message clair si aucun commit associé (issue #114).
        html += '<div class="commentaire resultat">'
              + '<div class="commentaire-auteur">' + escapeHtml(auteur) + ' — résultat CCL</div>'
              + '<div class="reponse-onglets">'
              + '<div class="reponse-tabs">'
              + '<button class="reponse-tab actif" onclick="basculerOngletReponse(this,\'reponse\')">Réponse</button>'
              + '<button class="reponse-tab" onclick="basculerOngletReponse(this,\'diff\')">Diff</button>'
              + '</div>'
              + '<div class="reponse-pane reponse-pane-reponse actif">'
              + '<div class="commentaire-resume">'
              // « Copier résumé » : le texte avant <details> uniquement (issue #59).
              // « Copier tout » : résumé + détails en markdown brut (issue #77).
              // Les deux boutons sont côte à côte dans un conteneur flex ancré en
              // haut à droite, au lieu de deux absolute superposés (issue #81).
              + '<div class="copier-actions">'
              + '<button class="btn-copier" onclick="copierReponse(this)">Copier résumé</button>'
              + '<button class="btn-copier" onclick="copierTout(this)">Copier tout</button>'
              + '</div>'
              // Le bloc <details> brut (markdown non rendu) est conservé caché ici
              // pour que « Copier tout » puisse reconstruire le texte exact à coller
              // dans Claude Chat, indépendamment du rendu HTML de l'accordéon.
              + (details
                  ? '<div class="commentaire-details-brut" style="display:none">'
                    + escapeHtml(details) + '</div>'
                  : '')
              + '<div class="commentaire-corps">' + escapeHtml(resume) + '</div>'
              + '</div>';
        if (details) {
          // Le corps contient un bloc <details> : on le rend en HTML restreint
          // (liste blanche de balises sûres) pour un accordéon dépliable et
          // interactif au lieu de markdown brut échappé (issue #61).
          html += '<div class="commentaire-details commentaire-html">'
                + rendreHtmlRestreint(details) + '</div>';
        }
        html += '</div>'   // fin .reponse-pane-reponse
              // Onglet Diff : les hash sont portés en dataset ; le contenu est
              // chargé au premier clic sur l'onglet (chargerDiffOnglet).
              + '<div class="reponse-pane reponse-pane-diff" data-charge="0"'
              + ' data-projet="' + escapeHtml(nom) + '"'
              + ' data-hashes="' + escapeHtml(hashes.join(',')) + '">'
              + (hashes.length
                  ? '<div class="diff-vide">Cliquez sur l\'onglet « Diff » pour charger le diff.</div>'
                  : '<div class="diff-vide">Aucun commit associé à cette issue.</div>')
              + '</div>'   // fin .reponse-pane-diff
              + '</div>';  // fin .reponse-onglets
        html += '</div>';  // fin .commentaire.resultat
      } else {
        // Autres commentaires (ACK, etc.) : rendu texte échappé (sécurité) +
        // bouton « Copier » discret en haut à droite, ancré au bloc (issue #61).
        html += '<div class="commentaire commentaire-copiable">'
              + '<button class="btn-copier" onclick="copierReponse(this)">Copier</button>'
              + '<div class="commentaire-auteur">' + escapeHtml(auteur) + '</div>'
              + '<div class="commentaire-corps">' + escapeHtml(c.body || '') + '</div>'
              + '</div>';
      }
    });
  }
  return html;
}

// Sélectionne visuellement une ligne (fond coloré persistant, classe
// .selectionnee) et mémorise projetCourant/numeroCourant, SANS charger son
// détail. Utilisée par le clic simple et la sélection automatique (issue
// #261) : contrairement à afficherIssue(), aucun fetch n'est déclenché — la
// zone de détail affiche un état neutre invitant au double-clic. Invalide au
// passage tout fetch de détail encore en vol (afficherIssueSeq) pour qu'il ne
// vienne pas écraser cet état neutre après coup.
function selectionnerLigne(nom, numero) {
  numero = numero == null ? '' : String(numero);
  ++afficherIssueSeq;
  detailCourantCharge = false;
  document.querySelectorAll('#liste-issues .ligne-issue.selectionnee')
    .forEach(ligne => ligne.classList.remove('selectionnee'));
  const ligneSel = [...document.querySelectorAll('#liste-issues .ligne-issue')]
    .find(ligne => ligne.dataset.projet === nom && ligne.dataset.numero === numero);
  if (ligneSel) ligneSel.classList.add('selectionnee');
  const zone = document.getElementById('zone-issue');
  if (!numero || !nom) {
    projetCourant = null;
    numeroCourant = null;
    zone.innerHTML = '<div class="issue-vide">Aucune issue à afficher</div>';
    majBoutonTesterSonActif();
    rafraichirPanneauLateralResultats();
    return;
  }
  projetCourant = nom;
  numeroCourant = numero;
  zone.innerHTML = '<div class="issue-vide">Double-cliquez une issue pour afficher son détail.</div>';
  majBoutonTesterSonActif();
  rafraichirPanneauLateralResultats();
}

async function afficherIssue(nom, numero) {
  numero = numero == null ? '' : String(numero);
  selectionnerLigne(nom, numero);
  if (!numero || !nom) return;
  const seq = ++afficherIssueSeq;
  detailCourantCharge = true;
  const zone = document.getElementById('zone-issue');

  // 1) Cache frais (< TTL) : affichage immédiat. Passé le TTL, on force le fetch
  //    pour ne montrer que du frais (état/commentaires évoluent vite).
  const persistance = window.Bridge && window.Bridge.persistance;
  const cleCache = persistance ? persistance.cleCacheDetail(nom, numero) : null;
  let htmlAffiche = null;
  if (persistance) {
    const obj = persistance.lire(cleCache, null);
    if (obj && obj.it && (Date.now() - obj.ts) < TTL_DETAIL_MS) {
      htmlAffiche = construireHtmlIssue(obj.it, nom);
      zone.innerHTML = htmlAffiche;
    }
  }
  if (htmlAffiche === null) {
    zone.innerHTML = '<div class="issue-vide">Chargement de l\'issue #' + escapeHtml(numero) + '…</div>';
  }

  // 2) Fetch d'arrière-plan ; met à jour l'affichage et le cache si différent.
  try {
    const rep = await fetch('/issue/' + encodeURIComponent(nom) + '/' + encodeURIComponent(numero));
    const it = await rep.json();
    // Une autre issue a été demandée entre-temps : on n'écrase pas son affichage.
    if (seq !== afficherIssueSeq) return;
    if (it.erreur) {
      // Alerte explicite de panne GitHub (issue #732) : déclenchée seulement
      // si le serveur a classé cet échec comme « panne probable » (timeout,
      // réseau, 5xx) — jamais sur une erreur normale (404…).
      if (window.Bridge && window.Bridge.panneGithub) window.Bridge.panneGithub.signalerEchecPossible(it);
      if (htmlAffiche === null) {
        zone.innerHTML = '<div class="issue-vide">Erreur : ' + escapeHtml(it.erreur) + '</div>';
      }
      return;
    }
    if (persistance) persistance.ecrire(cleCache, {ts: Date.now(), it: it});
    const htmlFrais = construireHtmlIssue(it, nom);
    if (htmlFrais !== htmlAffiche) {
      zone.innerHTML = htmlFrais;
    }
  } catch(e) {
    if (seq === afficherIssueSeq && htmlAffiche === null) {
      zone.innerHTML = '<div class="issue-vide">Erreur réseau : ' + escapeHtml(e.message) + '</div>';
    }
  }
}

// ─── Fenêtre de recherche par titre (issue #321) ──────────────────────────
// Contexte : le 02/08/2026 une issue a été envoyée en double (#315/#316)
// faute de moyen rapide de vérifier si un sujet avait déjà été traité. La
// PORTÉE de recherche (nombre d'issues ratissées PAR PROJET sélectionné dans
// les filtres) est INDÉPENDANTE de la limite d'affichage de l'onglet
// (limiteIssuesProjet) : la recherche re-interroge toujours GitHub avec sa
// propre portée — elle ne filtre jamais listeIssuesResultats déjà en mémoire,
// sans quoi une issue au-delà de la limite d'affichage resterait introuvable.

// Jeton anti-course dédié à la zone de détail de la fenêtre de recherche —
// INDÉPENDANT de afficherIssueSeq (zone-issue de l'onglet Résultats) : les
// deux zones chargent des détails en parallèle sans interférer, et un
// double-clic dans la fenêtre n'affecte jamais projetCourant/numeroCourant ni
// la sélection de l'onglet (contrairement à afficherIssue, qui reste dédiée à
// #zone-issue et inchangée).
let seqDetailRecherche = 0;

// Charge et affiche le détail d'un résultat de recherche dans la zone de
// détail PROPRE à la fenêtre (#zone-issue-recherche, autonome — jamais
// #zone-issue de l'onglet). Reprend la même mécanique cache TTL + fetch +
// rendu que afficherIssue, en réutilisant construireHtmlIssue (même badges,
// mêmes onglets Réponse/Diff) sans la dupliquer.
async function afficherIssueRecherche(nom, numero) {
  numero = numero == null ? '' : String(numero);
  const zone = document.getElementById('zone-issue-recherche');
  if (!zone || !nom || !numero) return;
  const seq = ++seqDetailRecherche;

  const persistance = window.Bridge && window.Bridge.persistance;
  const cleCache = persistance ? persistance.cleCacheDetail(nom, numero) : null;
  let htmlAffiche = null;
  if (persistance) {
    const obj = persistance.lire(cleCache, null);
    if (obj && obj.it && (Date.now() - obj.ts) < TTL_DETAIL_MS) {
      htmlAffiche = construireHtmlIssue(obj.it, nom);
      zone.innerHTML = htmlAffiche;
    }
  }
  if (htmlAffiche === null) {
    zone.innerHTML = '<div class="issue-vide">Chargement de l\'issue #' + escapeHtml(numero) + '…</div>';
  }

  try {
    const rep = await fetch('/issue/' + encodeURIComponent(nom) + '/' + encodeURIComponent(numero));
    const it = await rep.json();
    if (seq !== seqDetailRecherche) return;
    if (it.erreur) {
      if (htmlAffiche === null) {
        zone.innerHTML = '<div class="issue-vide">Erreur : ' + escapeHtml(it.erreur) + '</div>';
      }
      return;
    }
    if (persistance) persistance.ecrire(cleCache, {ts: Date.now(), it: it});
    const htmlFrais = construireHtmlIssue(it, nom);
    if (htmlFrais !== htmlAffiche) {
      zone.innerHTML = htmlFrais;
    }
  } catch(e) {
    if (seq === seqDetailRecherche && htmlAffiche === null) {
      zone.innerHTML = '<div class="issue-vide">Erreur réseau : ' + escapeHtml(e.message) + '</div>';
    }
  }
}

// Lit le champ « portée » de la recherche, bornée par les mêmes constantes
// que la limite d'affichage (LIMITE_ISSUES_MIN..MAX) — deux réglages distincts
// partageant les mêmes bornes serveur (_limite_issues_requete).
function porteeRechercheTitre() {
  const input = document.getElementById('recherche-titre-portee');
  const n = parseInt(input ? input.value : '', 10);
  const bornee = Number.isFinite(n)
    ? Math.min(LIMITE_ISSUES_MAX, Math.max(LIMITE_ISSUES_MIN, n))
    : 15;
  if (input) input.value = String(bornee);
  return bornee;
}

// (Re)construit la liste des résultats de recherche : réplique EXACTE d'une
// ligne de l'onglet Résultats (construireLigneIssueDOM, mêmes badges), dont le
// double-clic cible la zone de détail PROPRE à la fenêtre (afficherIssueRecherche),
// jamais celle de l'onglet.
function rendreResultatsRecherche(resultats) {
  const zone = document.getElementById('liste-resultats-recherche');
  zone.innerHTML = '';
  if (!resultats.length) {
    zone.innerHTML = '<div class="issue-vide">Aucun résultat</div>';
    return;
  }
  for (const it of resultats) {
    const numero = String(it.number);
    const ligne = construireLigneIssueDOM(it);
    ligne.ondblclick = async (event) => {
      event.preventDefault();
      await afficherIssueRecherche(it.projet, numero);
    };
    zone.appendChild(ligne);
  }
  restaurerCasesCocheesResultats();
}

function ouvrirModalRechercheTitre() {
  const modal = document.getElementById('modal-recherche-titre');
  if (modal) modal.classList.add('actif');
}

function fermerModalRechercheTitre() {
  const modal = document.getElementById('modal-recherche-titre');
  if (modal) modal.classList.remove('actif');
}

// Lance la recherche par titre : un appel gh --state all --limit <portée> PAR
// PROJET sélectionné dans les filtres (issue #321), state=all car on cherche
// justement à retrouver un sujet DÉJÀ traité (doublon #315/#316). Déclenchée
// UNIQUEMENT au clic sur le bouton (ou Entrée dans le champ texte) — jamais à
// la frappe, cohérent avec la décision de #270 pour le bouton ↻. L'échec d'un
// projet n'annule pas la recherche sur les autres : ce qui a réussi est
// agrégé, les projets en échec sont listés dans un message discret.
async function lancerRechercheTitre() {
  const champTexte = document.getElementById('recherche-titre-texte');
  const titre = (champTexte ? champTexte.value : '').trim();
  const zoneErreurs = document.getElementById('recherche-titre-erreurs');
  if (zoneErreurs) { zoneErreurs.style.display = 'none'; zoneErreurs.innerHTML = ''; }

  if (!titre) {
    if (zoneErreurs) {
      zoneErreurs.textContent = 'Saisissez un titre à rechercher.';
      zoneErreurs.style.display = '';
    }
    return;
  }
  // Portée = projets ACTUELLEMENT sélectionnés dans les filtres de l'onglet
  // (projetsFiltresActifs) — pas tous les projets configurés.
  const projets = nomsProjetsDisponibles().filter(nom => projetsFiltresActifs.has(nom));
  if (!projets.length) {
    if (zoneErreurs) {
      zoneErreurs.textContent = 'Aucun projet sélectionné — activez au moins un filtre projet ci-dessus.';
      zoneErreurs.style.display = '';
    }
    return;
  }

  const portee = porteeRechercheTitre();
  const btn = document.getElementById('btn-recherche-titre');
  const indicateur = document.getElementById('recherche-titre-indicateur');
  if (btn) btn.disabled = true;
  if (indicateur) indicateur.style.display = '';

  const echecs = [];
  let resultats = [];
  try {
    // Un appel gh PAR PROJET sélectionné, chacun avec sa propre portée — la
    // recherche ne s'arrête pas au premier match, elle ratisse toute la
    // portée de tous les projets sélectionnés (issue #321).
    const listes = await Promise.all(projets.map(async nom => {
      try {
        const rep = await fetch('/recherche-issues/' + encodeURIComponent(nom)
          + '?titre=' + encodeURIComponent(titre)
          + '&limite=' + encodeURIComponent(portee));
        const json = await rep.json();
        if (!Array.isArray(json)) {
          echecs.push(nom + ' : ' + (json && json.erreur ? json.erreur : 'erreur inconnue'));
          return [];
        }
        return json.map(it => Object.assign({}, it, {projet: nom}));
      } catch(e) {
        echecs.push(nom + ' : erreur réseau (' + e.message + ')');
        return [];
      }
    }));
    resultats = listes.flat();
  } finally {
    if (btn) btn.disabled = false;
    if (indicateur) indicateur.style.display = 'none';
  }

  // Filtre « 👷 Ouvriers » (issue #86), même détection que l'onglet — appliqué
  // uniquement sur les projets ratissés (les autres n'ont de toute façon pas
  // été interrogés).
  if (!filtreOuvriersActif) {
    resultats = resultats.filter(it => typeIssue(it) !== 'ouvrier');
  }
  resultats.sort((a, b) => new Date(b.createdAt) - new Date(a.createdAt));

  if (zoneErreurs && echecs.length) {
    zoneErreurs.innerHTML = '⚠️ Échec sur ' + echecs.length + ' projet(s) : '
      + echecs.map(escapeHtml).join(' — ');
    zoneErreurs.style.display = '';
  }

  rendreResultatsRecherche(resultats);
  const zoneDetail = document.getElementById('zone-issue-recherche');
  if (zoneDetail) {
    zoneDetail.innerHTML = '<div class="issue-vide">Double-cliquez un résultat pour afficher son détail.</div>';
  }
  ouvrirModalRechercheTitre();
}

// Bouton rafraîchir (issue #56) : vide le cache localStorage (liste + tous les
// détails) puis recharge tout depuis GitHub. Contourne le TTL du cache détail,
// qui peut montrer une issue « ouverte » alors que le watcher l'a fermée.
async function rafraichirResultats(raison) {
  // Mémorise l'issue affichée AVANT le rechargement : la liste est réécrite par
  // resultats.js en auto-sélectionnant la première ligne (sans charger son
  // détail, voir selectionnerLigne). On mémorise aussi si ce détail avait été
  // explicitement chargé (double-clic/Ctrl+clic) — sélection automatique et clic
  // simple ne comptent pas (issue #261) : sans ça, on rechargerait de force un
  // détail que personne n'a demandé.
  const projet = projetCourant;
  const numero = numeroCourant;
  const etaitCharge = detailCourantCharge;

  // Restreint le rechargement aux seuls projets actifs dans le filtre de
  // l'onglet Résultats (issue #428) : évite un fetch « gh issue list » par
  // projet DISPONIBLE quand l'utilisateur n'en regarde qu'un sous-ensemble.
  // « Tous » actif (ou aucun filtre spécifique) → comportement inchangé.
  const nomsDisponibles = nomsProjetsDisponibles();
  const nomsActifs = projetsActifsDansFiltreResultats();
  const rechargeTout = nomsActifs.length === nomsDisponibles.length;

  // Cache détail « bridge_cache_detail_<projet>_* » — TOUT le cache, projets
  // actifs comme masqués (issue #644 : purger seulement les projets actifs du
  // filtre, comme avant, laissait les projets masqués accumuler leurs entrées
  // indéfiniment ; le cache de LISTE a disparu avec l'issue #627, le store est
  // la seule vérité, purger systématiquement le détail à chaque ↻ ne coûte
  // qu'un fetch déjà en cours de toute façon pour les projets actifs).
  if (window.Bridge && window.Bridge.persistance) {
    window.Bridge.persistance.purgerCacheDetailProjets(null);
  }
  // Recharge liste ET badges de temps restant d'un même geste, via le moteur
  // Résultats (issue #627) — restreinte aux projets filtrés, sauf si « Tous »
  // est actif (undefined → tous les projets).
  if (window.Bridge && window.Bridge.resultats) {
    // `raison` (issue #933 point 5, journal des rechargements de liste) :
    // transmise par le bouton ↻ explicite ('clic') ; absente quand ce même
    // rechargement est rejoué par resynchroniserResultatsAuRetour (retour de
    // masquage / reconnexion SSE, issue #705) — ne pas l'étiqueter 'clic' à
    // tort dans ce cas.
    await window.Bridge.resultats.rafraichir(rechargeTout ? undefined : nomsActifs, raison ? { raison } : undefined);
  }
  // Ne recharge l'issue affichée que si son détail avait été explicitement
  // chargé — pas seulement sélectionnée (issue #261).
  if (etaitCharge && projet && numero) {
    await afficherIssue(projet, numero);
  }
}

// ─── Resynchronisation auto (issue #705) ─────────────────────────────────────
// Déclenche le même rafraîchissement que le bouton ↻ (rafraichirResultats),
// mais depuis deux déclencheurs automatiques : retour au premier plan de
// l'onglet après masquage prolongé, et reconnexion SSE après coupure (voir
// demarrerCycleVie et static/js/resultats.js::surOuvertureSse). Garde simple
// contre les rafales : les deux déclencheurs peuvent survenir à quelques
// secondes d'intervalle (ex. reconnexion SSE juste après le retour d'onglet).
let resyncAutoEnCours    = false;
let dernierResyncAutoMs  = 0;
const DELAI_MIN_ENTRE_RESYNCS_AUTO_MS = 5000;

async function resynchroniserResultatsAuRetour() {
  const maintenant = Date.now();
  if (resyncAutoEnCours || (maintenant - dernierResyncAutoMs) < DELAI_MIN_ENTRE_RESYNCS_AUTO_MS) {
    return;
  }
  resyncAutoEnCours = true;
  dernierResyncAutoMs = maintenant;
  try {
    await rafraichirResultats();
  } finally {
    resyncAutoEnCours = false;
  }
}

// Copie le texte de la réponse CCL (dernier commentaire) dans le presse-papier.
// Feedback visuel « ✓ Copié ! » pendant 2 s. Fallback silencieux (sélection du
// texte + warning console) si navigator.clipboard est indisponible (non-HTTPS).
// ─── Garde « copie vide » (issue #122) ───────────────────────────────────────
// Plusieurs fonctions de copie peuvent aboutir à un texte vide sans jamais le
// signaler : fetch du détail en échec, réponse CCL pas encore propagée côté
// GitHub au moment du clic, etc. Elles affichaient alors ✓ (identique au succès)
// et écrasaient le presse-papier avec du vide — Alain collait du vide sans le
// savoir. Ces helpers factorisent la garde : détecter le texte vide, NE PAS
// copier (préserver un presse-papier peut-être utile) et afficher un feedback ⚠
// distinct du ✓ pendant ~2 s, avec un tooltip explicite.
const TITRE_COPIE_VIDE =
  'Réponse pas encore disponible — réessaie dans quelques secondes';

// texte est-il vide (chaîne vide ou uniquement des espaces / retours ligne) ?
function texteCopieVide(texte) {
  return !texte || !texte.trim();
}

// (issue #636) Le feedback ⚠ des badges de liste (✅/Diff/All) vit désormais dans
// static/js/resultats_coches.js (feedbackBadge), avec le moteur de copie fiable —
// l'ancien feedbackBadgeVide d'app.js a été retiré dans le même mouvement.

// Feedback ⚠ sur un bouton « Copier … » : ⚠ + tooltip explicite pendant ~2 s,
// puis restauration du libellé et du titre d'origine. Ne touche pas au
// presse-papier.
function feedbackBoutonVide(btn, libelle) {
  if (!btn) return;
  const titreOriginal = btn.title;
  btn.disabled = true;
  btn.textContent = '⚠';
  btn.title = TITRE_COPIE_VIDE;
  setTimeout(function() {
    btn.textContent = libelle;
    btn.title = titreOriginal;
    btn.disabled = false;
  }, 2000);
}

// Copie texte dans le presse-papier : navigator.clipboard.writeText() si
// disponible et la promesse aboutit ; sinon fallback document.execCommand
// ('copy') via un <textarea> temporaire hors écran (issue #464). Nécessaire en
// HTTP non-localhost (mode --lan) : navigator.clipboard est restreint aux
// contextes sécurisés (HTTPS/localhost) et y est silencieusement indisponible.
// Retourne true si la copie a réussi (par l'une ou l'autre voie).
async function copierPressePapier(texte) {
  if (navigator.clipboard && navigator.clipboard.writeText) {
    try {
      await navigator.clipboard.writeText(texte);
      return true;
    } catch(e) {
      console.warn('copierPressePapier : échec navigator.clipboard, fallback execCommand.', e);
    }
  }
  try {
    const ta = document.createElement('textarea');
    ta.value = texte;
    ta.style.position = 'fixed';
    ta.style.left = '-9999px';
    ta.style.top = '0';
    document.body.appendChild(ta);
    ta.focus();
    ta.select();
    const ok = document.execCommand('copy');
    document.body.removeChild(ta);
    if (!ok) console.warn('copierPressePapier : échec document.execCommand(copy).');
    return ok;
  } catch(e) {
    console.warn('copierPressePapier : échec fallback execCommand.', e);
    return false;
  }
}

async function copierReponse(btn) {
  // Le bouton vit dans le bloc résumé : on copie le texte de CE bloc
  // uniquement (résumé court), jamais le bloc détails verbeux (issue #59).
  const bloc = btn.closest('.commentaire-resume') || btn.closest('.commentaire');
  const corps = bloc ? bloc.querySelector('.commentaire-corps') : null;
  if (!corps) return;
  // Libellé d'origine : « Copier résumé » (CCL, issue #77) ou « Copier » (autres
  // commentaires, issue #61) — on le restaure après le retour visuel.
  const libelle = btn.textContent;
  const texte = corps.textContent || '';
  // Garde « copie vide » (issue #122) : rien à copier → feedback ⚠, pas de ✓.
  if (texteCopieVide(texte)) { feedbackBoutonVide(btn, libelle); return; }
  if (await copierPressePapier(texte)) {
    btn.disabled = true;
    btn.textContent = '✓ Copié !';
    setTimeout(function() {
      btn.textContent = libelle;
      btn.disabled = false;
    }, 2000);
    return;
  }
  // Fallback ultime (échec clipboard ET execCommand) : on sélectionne le texte
  // du bloc pour permettre un Ctrl+C manuel.
  const sel = window.getSelection();
  if (sel) {
    const range = document.createRange();
    range.selectNodeContents(corps);
    sel.removeAllRanges();
    sel.addRange(range);
  }
}

// Retire la ligne marqueur `<!-- bridge:resultat -->` (posée en tête du
// commentaire CCL par watcher.py, MARQUEUR_RESULTAT) du texte brut avant
// affichage/copie (issue #426) : ce marqueur HTML est avalé par le parseur
// de Claude.ai au collage, rendant le contenu illisible. Il reste dans le
// corps GitHub brut (utile à watcher.py pour repérer le commentaire) — on ne
// le filtre qu'à la lecture côté interface, jamais côté GitHub.
function retirerMarqueurResultat(texte) {
  return (texte || '').replace(/^<!--\s*bridge:resultat\s*-->\n?/, '');
}

// Reconstruit la réponse CCL COMPLÈTE en markdown brut (issue #77) : le résumé,
// une ligne vide, puis le contenu du bloc <details> débarrassé de ses seules
// balises structurantes (<details>, <summary>, </summary>, </details>). Le texte
// interne (dont le libellé du <summary>) est conservé tel quel — résultat lisible
// et collable directement dans Claude Chat. Si les détails sont vides, on ne
// renvoie que le résumé (pas de ligne vide superflue).
function texteReponseComplete(resume, detailsBrut) {
  const contenu = (detailsBrut || '')
    .split('<details>').join('')
    .split('</details>').join('')
    .split('<summary>').join('')
    .split('</summary>').join('')
    .replace(/^\s+|\s+$/g, '');
  const r = (resume || '').replace(/\s+$/, '');
  return contenu ? (r + '\n\n' + contenu) : r;
}

// « Copier tout » (issue #77) : copie la réponse CCL complète (résumé + détails)
// en markdown brut, via texteReponseComplete(). Même feedback visuel que
// « Copier résumé » — « ✓ Copié ! » pendant 1,5 s puis retour au libellé. Le
// résumé est lu dans .commentaire-corps, les détails bruts dans le bloc caché
// .commentaire-details-brut. Fallback silencieux (sélection du résumé) si
// navigator.clipboard est indisponible (contexte non-HTTPS).
async function copierTout(btn) {
  const bloc = btn.closest('.commentaire-resume') || btn.closest('.commentaire');
  if (!bloc) return;
  const corps  = bloc.querySelector('.commentaire-corps');
  const brutEl = bloc.querySelector('.commentaire-details-brut');
  const resume = corps  ? (corps.textContent  || '') : '';
  const details = brutEl ? (brutEl.textContent || '') : '';
  const texte  = texteReponseComplete(resume, details);
  const libelle = btn.textContent;
  // Garde « copie vide » (issue #122) : rien à copier → feedback ⚠, pas de ✓.
  if (texteCopieVide(texte)) { feedbackBoutonVide(btn, libelle); return; }
  if (await copierPressePapier(texte)) {
    btn.disabled = true;
    btn.textContent = '✓ Copié !';
    setTimeout(function() {
      btn.textContent = libelle;
      btn.disabled = false;
    }, 1500);
    return;
  }
  // Fallback ultime (échec clipboard ET execCommand) : à défaut de
  // presse-papier, on sélectionne au moins le résumé
  // affiché (le texte complet reconstruit ne peut pas être injecté dans le DOM).
  const sel = window.getSelection();
  if (sel && corps) {
    const range = document.createRange();
    range.selectNodeContents(corps);
    sel.removeAllRanges();
    sel.addRange(range);
  }
}

// Clic sur le badge ✅ (vert) d'une issue fermée+done (issue #62, comportement
// revu #116) : copie la réponse CCL COMPLÈTE (résumé + détails) directement
// depuis la liste, sans ouvrir le détail — plus jamais le résumé seul. Réutilise
// reponseCompleteCcl(), comme le badge « All ». Utilise le cache
// bridge_cache_detail_<projet>_<numero> s'il est frais (< TTL), sinon fetch le
// détail (et met le cache à jour). Feedback visuel bref sur le badge lui-même,
// sans modifier la ligne. stopPropagation() empêche la sélection de la ligne.
// Clic sur le badge ✅ (vert) d'une issue fermée+done : copie la réponse CCL
// COMPLÈTE. Depuis l'issue #636, la copie est ENGAGÉE PENDANT LE GESTE (moteur
// unique de resultats_coches.js — ClipboardItem/promesse en contexte sécurisé,
// texte préchargé + execCommand en --lan) et ne signale jamais de faux succès.
function copierReponseDepuisBadge(event, nom, numero) {
  if (window.Bridge && window.Bridge.resultatsCoches) {
    window.Bridge.resultatsCoches.copierReponseBadge(event, nom, numero);
  }
}

// Reconstruit la réponse CCL COMPLÈTE (résumé + détails) en markdown brut à
// partir d'une donnée issue brute — équivalent de « Copier tout » du détail
// (issue #77), mais pour l'icône « All » de la liste (issue #95). Réutilise
// texteReponseComplete() pour retirer les seules balises structurantes du bloc
// <details>.
function reponseCompleteCcl(it) {
  const comms = (it && it.comments) || [];
  if (!comms.length) return '';
  const corpsBrut = retirerMarqueurResultat(comms[comms.length - 1].body || '');
  const idxDetails = corpsBrut.indexOf('<details>');
  const resume  = (idxDetails >= 0 ? corpsBrut.slice(0, idxDetails) : corpsBrut)
                  .replace(/\s+$/, '');
  const details = idxDetails >= 0 ? corpsBrut.slice(idxDetails) : '';
  return texteReponseComplete(resume, details);
}

// ─── Onglets Réponse / Diff du détail d'une issue (issue #114) ────────────────

// Extrait la liste des hash de commit mentionnés dans la réponse CCL (dernier
// commentaire). Le template de réponse (watcher.py::ligne_commits, cf. commentaire
// croisé à cet endroit) porte une ligne « Commits (dans <cwd>) : <hash> (backup)
// + <hash> (fix) — … » (ou « Commits (dans <cwd>) : aucun » en lecture seule) :
// on cible cette ligne — en tolérant ce qui s'intercale entre « Commits » et
// « : », chemin de travail compris (issue #784 : le chemin a été ajouté au
// gabarit le 30/08, cassant la reconnaissance qui n'attendait rien entre les
// deux) — et on en tire les jetons hexadécimaux 7-40 caractères, dédupliqués
// dans l'ordre. Liste vide si aucun commit (issue en lecture seule). Couverture :
// static/js/tests/hashes_commit.test.js (lit le gabarit réel de watcher.py).
// Trouve la ligne « Commits … : … » du dernier commentaire, ou null — partagée
// par hashesDeCommit et etatCommitsDeclares (issue #788) pour que les deux ne
// puissent jamais diverger sur la détection de la ligne.
function ligneCommitsDeclares(it) {
  const comms = (it && it.comments) || [];
  if (!comms.length) return null;
  const corps = comms[comms.length - 1].body || '';
  return corps.split('\n').find(l => /^\s*commits?\b[^:]*:/i.test(l)) || null;
}

function hashesDeCommit(it) {
  const ligneCommits = ligneCommitsDeclares(it);
  if (!ligneCommits) return [];
  const trouves = ligneCommits.match(/\b[0-9a-f]{7,40}\b/gi) || [];
  const vus = [];
  trouves.forEach(h => { h = h.toLowerCase(); if (!vus.includes(h)) vus.push(h); });
  return vus;
}

// Classifie la ligne « Commits … » pour l'inventaire de fichiers de la case à
// cocher (issue #788) — cinq cas à ne JAMAIS confondre :
//   - 'windows' : l'issue porte le label for-windows (estIssuePourWindows) →
//                 PRIORITAIRE sur tous les autres cas, quels que soient les
//                 commits indiqués (hashes, "aucun" ou ligne absente) : ses
//                 commits sont sur le PC fixe (worktree CCW), le dépôt
//                 interrogé par cette page (ThinkPad) ne les connaît pas —
//                 inventaire par construction impossible, pas une anomalie
//                 (issue #808).
//   - 'hashes'  : au moins un commit exploitable → inventaire à construire.
//   - 'aucun'   : la ligne le dit explicitement (issue en lecture seule,
//                 gabarit watcher.py::ligne_commits "… : aucun (lecture seule)")
//                 → cas normal, aucune section ni alerte à ajouter.
//   - 'echec'   : ligne absente/non reconnue ET l'issue porte le label
//                 needs-human → elle a échoué AVANT que CCL ne soit lancé (ex.
//                 abandon de configuration), le watcher a posté son propre
//                 commentaire de refus sans ligne « Commits » : pas une
//                 anomalie de CCL, rien à inventorier (issue #830).
//   - 'absente' : ligne absente du commentaire, OU présente mais ni "aucun" ni
//                 un hash reconnu (gabarit changé, reconnaissance cassée…),
//                 pour une issue SANS needs-human (donc réussie) → une vraie
//                 anomalie à signaler dans le texte copié, jamais en silence
//                 (un bug de reconnaissance des commits est déjà resté
//                 invisible deux mois, issue #784, cf. hashesDeCommit).
function etatCommitsDeclares(it) {
  if (estIssuePourWindows(it)) return { etat: 'windows', hashes: hashesDeCommit(it) };
  const ligneCommits = ligneCommitsDeclares(it);
  if (!ligneCommits) {
    return { etat: estIssueEnEchec(it) ? 'echec' : 'absente', hashes: [] };
  }
  const hashes = hashesDeCommit(it);
  if (hashes.length) return { etat: 'hashes', hashes };
  if (/\baucun\b/i.test(ligneCommits)) return { etat: 'aucun', hashes: [] };
  return { etat: estIssueEnEchec(it) ? 'echec' : 'absente', hashes: [] };
}

// Colore un texte de diff (sortie de `git show`) ligne par ligne : ajouts en
// vert, retraits en rouge, en-têtes de section (@@) et métadonnées (diff/index/
// commit/…) distincts. Chaque ligne est échappée AVANT insertion (sécurité).
function colorierDiff(texte) {
  return (texte || '').split('\n').map(function(l) {
    const e = escapeHtml(l);
    if (l.startsWith('@@')) return '<span class="diff-hunk">' + e + '</span>';
    if (l.startsWith('+') && !l.startsWith('+++')) return '<span class="diff-add">' + e + '</span>';
    if (l.startsWith('-') && !l.startsWith('---')) return '<span class="diff-del">' + e + '</span>';
    if (/^(diff |index |\+\+\+|---|commit |Author:|Date:|Merge:)/.test(l))
      return '<span class="diff-meta">' + e + '</span>';
    return e;
  }).join('\n');
}

// Bascule entre les onglets « Réponse » et « Diff » du bloc résultat CCL. Le
// diff est chargé paresseusement au premier affichage de son onglet
// (chargerDiffOnglet), pour ne pas appeler `git show` tant qu'Alain ne consulte
// pas le diff.
function basculerOngletReponse(btn, onglet) {
  const onglets = btn.closest('.reponse-onglets');
  if (!onglets) return;
  onglets.querySelectorAll('.reponse-tab').forEach(t => t.classList.remove('actif'));
  btn.classList.add('actif');
  onglets.querySelectorAll('.reponse-pane').forEach(p => p.classList.remove('actif'));
  const pane = onglets.querySelector('.reponse-pane-' + onglet);
  if (!pane) return;
  pane.classList.add('actif');
  if (onglet === 'diff') chargerDiffOnglet(pane);
}

// Charge (une seule fois) le contenu de l'onglet « Diff » : pour chaque hash
// porté par le dataset, appelle /diff/<projet>/<hash> et rend la sortie colorée.
// Aucun hash (lecture seule) : le message « aucun commit associé » posé à la
// construction reste affiché, rien à charger. En cas d'erreur réseau, l'onglet
// est remis en état « à recharger » pour permettre une nouvelle tentative.
async function chargerDiffOnglet(pane) {
  if (!pane || pane.dataset.charge === '1') return;
  const hashes = (pane.dataset.hashes || '').split(',').filter(Boolean);
  if (!hashes.length) return;   // message « aucun commit » déjà en place
  pane.dataset.charge = '1';
  const nom = pane.dataset.projet || '';
  pane.innerHTML = '<div class="diff-vide">Chargement du diff…</div>';
  const morceaux = [];
  let echecReseau = false;
  for (const h of hashes) {
    try {
      const rep = await fetch('/diff/' + encodeURIComponent(nom)
                              + '/' + encodeURIComponent(h));
      const json = await rep.json();
      if (json.erreur) {
        morceaux.push('<div class="diff-erreur">Commit ' + escapeHtml(h)
                      + ' : ' + escapeHtml(json.erreur) + '</div>');
      } else {
        morceaux.push('<pre class="diff-bloc">' + colorierDiff(json.diff || '') + '</pre>');
      }
    } catch(e) {
      echecReseau = true;
      morceaux.push('<div class="diff-erreur">Commit ' + escapeHtml(h)
                    + ' : erreur réseau.</div>');
    }
  }
  if (echecReseau) pane.dataset.charge = '0';   // autorise une nouvelle tentative
  pane.innerHTML = morceaux.join('');
}

// Clic sur le badge « All » d'une issue fermée+done (issue #114, rôle confirmé
// #116) : copie, en un seul geste, la réponse CCL COMPLÈTE (réutilise
// reponseCompleteCcl) suivie du diff du/des commit(s) associé(s) (fetch /diff
// pour chaque hash). Sans commit (lecture seule), copie la réponse seule — sans
// section diff vide ni erreur. Même mécanique cache/fetch et feedback que les
// autres badges de la liste.
// Clic sur le badge « All » d'une issue fermée+done (issue #114/#116) : copie la
// réponse CCL COMPLÈTE + le diff du/des commit(s). Depuis l'issue #636, copie
// ENGAGÉE PENDANT LE GESTE via le moteur unique de resultats_coches.js (plus de
// fetch avant écriture qui faisait perdre l'activation) ; feedback honnête.
function copierToutEtDiffDepuisBadge(event, nom, numero) {
  if (window.Bridge && window.Bridge.resultatsCoches) {
    window.Bridge.resultatsCoches.copierAllBadge(event, nom, numero);
  }
}

// Clic sur le badge « Diff » d'une issue fermée+done (issue #116) : copie
// UNIQUEMENT le diff du/des commit(s) associé(s) (fetch /diff pour chaque hash),
// sans la réponse — pendant du bloc résultat filtré sur son seul onglet « Diff ».
// Sans commit (lecture seule), comportement NEUTRE : rien n'est copié, feedback
// « ∅ » bref, pas d'erreur. Même mécanique cache/fetch du détail et feedback que
// les autres badges de la liste.
// Clic sur le badge « Diff » d'une issue fermée+done (issue #116) : copie
// UNIQUEMENT le diff du/des commit(s). Sans commit (lecture seule), feedback « ∅ »
// neutre. Depuis l'issue #636, copie ENGAGÉE PENDANT LE GESTE via le moteur unique
// de resultats_coches.js ; feedback honnête (jamais de ✓ sur échec).
function copierDiffDepuisBadge(event, nom, numero) {
  if (window.Bridge && window.Bridge.resultatsCoches) {
    window.Bridge.resultatsCoches.copierDiffBadge(event, nom, numero);
  }
}

// Ferme une issue en attente sur GitHub (pas encore traitée par le watcher),
// puis rafraîchit l'affichage et la combobox. Appelée depuis le bouton
// « Annuler » de la ligne (issue #950, annulerDepuisLigne) — plus jamais
// depuis le panneau de détail. Le serveur (app.issues.annuler_issue)
// revérifie, juste avant le `gh issue close`, que l'issue n'a pas démarré
// entre-temps (route #947) : si elle tourne déjà, il répond `succes:false`
// avec un message invitant à utiliser « Interrompre » plutôt, affiché
// ci-dessous comme n'importe quelle autre erreur — pas de double contrôle
// côté client.
// Garde anti-double-clic + désactivation de TOUS les boutons de la ligne
// pendant l'attente réseau (issue #956, point 2 — jusqu'ici absente pour
// « Annuler », contrairement à « Interrompre »/« Fermer » #748/#951) : voir
// _demarrerActionLigne/_rafraichirBoutonsLigne, définies plus bas dans ce
// fichier (déclarations de fonction, hissées — l'ordre d'appel n'importe
// pas).
async function annulerIssue(nom, numero) {
  if (!confirm("Annuler (fermer) l'issue #" + numero + " sur GitHub ?")) return;
  if (!_demarrerActionLigne(nom, numero, 'annuler')) {
    alert('Une action est déjà en cours pour cette issue.');
    return;
  }
  _rafraichirBoutonsLigne();
  try {
    const rep = await fetch('/annuler-issue/' + encodeURIComponent(nom)
                            + '/' + encodeURIComponent(numero), {method: 'POST'});
    const json = await rep.json();
    if (!json.succes) {
      alert('Erreur : ' + (json.message || 'échec de l\'annulation.'));
      return;
    }
  } catch(e) {
    alert('Erreur réseau : ' + e.message);
    return;
  } finally {
    _terminerActionLigne(nom, numero);
    _rafraichirBoutonsLigne();
  }
  // Recharge la liste (l'issue devient fermée) puis réaffiche la même issue si
  // sa ligne existe encore et reste visible (projet non filtré).
  const numStr = String(numero);
  await chargerListeIssues();
  const ligne = [...document.querySelectorAll('#liste-issues .ligne-issue')]
    .find(l => l.dataset.projet === nom && l.dataset.numero === numStr);
  if (ligne && ligne.style.display !== 'none') {
    await afficherIssue(nom, numStr);
  }
}

// Cœur technique d'une fermeture GitHub (POST /fermer-issue, issue #80,
// factorisé de fermerIssue() par l'issue #951 pour être réutilisé par la
// séquence de fermeture d'une issue EN COURS ci-dessous, une fois — et
// seulement une fois — son arrêt confirmé) : un seul `gh issue close`
// (app.issues.fermer_issue, qui retire aussi needs-human APRÈS la fermeture
// depuis #951, voir sa docstring), puis rechargement de la liste et
// réaffichage de la même issue si sa ligne reste visible. AUCUNE
// confirmation ici — à l'appelant de l'avoir déjà obtenue.
async function _executerFermetureGh(nom, numero) {
  try {
    const rep = await fetch('/fermer-issue/' + encodeURIComponent(nom)
                            + '/' + encodeURIComponent(numero), {method: 'POST'});
    const json = await rep.json();
    if (!json.succes) {
      alert('Erreur : ' + (json.message || 'échec de la fermeture.'));
      return;
    }
  } catch(e) {
    alert('Erreur réseau : ' + e.message);
    return;
  }
  // Recharge la liste (l'issue devient fermée) puis réaffiche la même issue si
  // sa ligne existe encore et reste visible (projet non filtré).
  const numStr = String(numero);
  await chargerListeIssues();
  const ligne = [...document.querySelectorAll('#liste-issues .ligne-issue')]
    .find(l => l.dataset.projet === nom && l.dataset.numero === numStr);
  if (ligne && ligne.style.display !== 'none') {
    await afficherIssue(nom, numStr);
  }
}

// Ferme définitivement une issue interrompue/needs-human (issue #80),
// appelée depuis le bouton « Fermer » de la ligne (issue #950,
// fermerDepuisLigne) quand l'issue porte DÉJÀ needs-human — elle est donc
// déjà arrêtée, rien à attendre. Plus jamais depuis le panneau
// Infrastructure. Texte VRAI (issue #950, #938 point 2.1 appliqué ici aussi
// par cohérence) : NE touche QUE GitHub (gh issue close), jamais le watcher
// ni les autres issues du projet. Distincte de la séquence de fermeture
// d'une issue ENCORE EN COURS (issue #951, voir
// fermerIssueEnCoursDepuisLigne ci-dessous), qui doit d'abord l'arrêter.
async function fermerIssue(nom, numero) {
  if (!confirm("Fermer définitivement l'issue #" + numero + " ?\n\n"
             + "Ferme l'issue sur GitHub sans toucher au watcher ni aux autres "
             + "issues de ce projet. Irréversible.")) return;
  // Garde anti-double-clic + désactivation de TOUS les boutons de la ligne
  // (issue #956, point 2 — jusqu'ici absente pour ce chemin de fermeture
  // simple).
  if (!_demarrerActionLigne(nom, numero, 'fermer')) {
    alert('Une action est déjà en cours pour cette issue.');
    return;
  }
  _rafraichirBoutonsLigne();
  try {
    await _executerFermetureGh(nom, numero);
  } finally {
    _terminerActionLigne(nom, numero);
    _rafraichirBoutonsLigne();
  }
}

// ─── Fermeture propre d'une issue EN COURS (issue #951, étude #939/#946/
// #947/#948/#949/#950) ──────────────────────────────────────────────────────
// Avant cette issue, le bouton « Fermer » de la ligne n'existait QUE pour une
// issue déjà needs-human/interrompue (ci-dessus) — fermer une issue encore
// en traitement obligeait à utiliser l'ancien bouton « Interrompre et
// fermer » du détail (retiré par #950) qui arrêtait TOUT le watcher du
// projet puis fermait avec un commentaire trompeur (#938 point 2.1). Règle
// d'Alain (voir docs/contexte/interruption_issue.md) : fermer une issue
// proprement sans toucher aux AUTRES issues du projet si possible (cas
// normal, interruption CIBLÉE #949 : SEULE cette issue est concernée) ;
// sinon (issue interactive, #949 ne la couvre pas), ne le faire que si les
// autres issues du projet sont interrompues ou s'il n'y en a pas — avec un
// choix explicite proposé à Alain, jamais une décision automatique.
//
// Invariant central, dans les deux cas : NE JAMAIS fermer l'issue tant que
// son traitement tourne encore — toujours déposer/attendre l'ARRÊT avant
// d'appeler _executerFermetureGh() ci-dessus.

// Délai maximal d'attente de l'arrêt (de l'ordre de 30s, #951 point 2) et
// intervalle de sondage de /issues-en-cours (purement local, aucun appel
// GitHub — voir app.watchers.issues_en_cours) — partagés par la fermeture
// normale (attend CETTE issue) et la fermeture interactive avec d'autres
// issues en cours (attend les AUTRES avant d'arrêter le watcher).
const DELAI_MAX_ATTENTE_ARRET_FERMETURE_MS = 30000;
const INTERVALLE_SONDAGE_FERMETURE_MS = 3000;

// Labels d'une issue déjà CONNUS localement, pour décider du mécanisme de
// fermeture — PAS d'appel GitHub supplémentaire (contrainte de l'issue
// #951) : lus en priorité depuis le store du socle (window.Bridge.store,
// alimenté par /issues-liste pour TOUTES les issues ouvertes connues,
// static/js/socle/store.js), plus complet que labelsIssueDepuisCache
// ci-dessus (qui ne connaît que les issues dont le DÉTAIL a déjà été
// affiché) — utile ici pour une issue qui n'a peut-être jamais été ouverte,
// y compris une AUTRE issue du même projet (cas interactif, voir plus bas).
// Repli sur labelsIssueDepuisCache si le store est indisponible ou muet.
function labelsIssueCourante(nom, numero) {
  const store = window.Bridge && window.Bridge.store;
  const issue = store ? store.lireIssue(nom, Number(numero)) : null;
  if (issue && Array.isArray(issue.labels)) {
    return issue.labels.map(l => (l && l.name) || l || '').filter(Boolean);
  }
  return labelsIssueDepuisCache(nom, numero);
}

// Registre partagé « action en cours » d'UNE ligne (issue #956, remplace les
// ensembles séparés _interruptionsEnCours/_fermeturesEnCours + leurs
// fonctions de désactivation imperative — voir static/js/actions_ligne.js
// pour la décision pure CONSULTÉE par resultats.js::majBadges() à chaque
// recalcul, qui survit désormais à toute reconstruction de la ligne, au lieu
// d'un état posé une seule fois sur les nœuds DOM présents au clic). UNE
// SEULE action à la fois pour une ligne donnée : démarrer une fermeture
// alors qu'une interruption tourne déjà (ou l'inverse) est refusé par
// demarrerActionLigne — c'est voulu, TOUS les boutons de la ligne doivent
// être désactivés pendant N'IMPORTE QUELLE action confirmée (point 2).
function _demarrerActionLigne(nom, numero, action) {
  const actionsLigne = window.Bridge && window.Bridge.actionsLigne;
  if (!actionsLigne) return true; // socle indisponible (tests) : ne bloque jamais l'action elle-même
  return actionsLigne.demarrerActionLigne(actionsLigne.registreActionsLigne, nom, numero, action);
}
function _terminerActionLigne(nom, numero) {
  const actionsLigne = window.Bridge && window.Bridge.actionsLigne;
  if (actionsLigne) actionsLigne.terminerActionLigne(actionsLigne.registreActionsLigne, nom, numero);
}
// Réapplique IMMÉDIATEMENT la décision d'affichage (disabled + « ⏳ … ») sur
// la ligne concernée, sans attendre le prochain tick (1s) — même retour
// visuel instantané qu'avant #956, mais via la SEULE décision consultée par
// tout rendu ultérieur (plus de double mécanisme à faire diverger).
function _rafraichirBoutonsLigne() {
  if (window.Bridge && window.Bridge.resultats) window.Bridge.resultats.majBadges();
}

// Message d'échec/délai dépassé — toast si disponible, sinon alert() (même
// repli que le reste de ce fichier).
function _signalerEchecFermeture(texte) {
  if (window.Bridge && window.Bridge.toasts) window.Bridge.toasts.erreur(texte);
  else alert(texte);
}

// Sonde GET /issues-en-cours/<nom> (purement local, aucun appel GitHub,
// issue #947) jusqu'à ce qu'AUCUN des `numeros` donnés n'y figure plus, ou
// jusqu'au délai maximal — SANS bloquer l'interface (await sur setTimeout,
// jamais de boucle synchrone). Renvoie true si tous sont absents avant le
// délai, false s'il est dépassé. Utilisée pour attendre l'arrêt de CETTE
// issue (fermeture normale) comme pour attendre l'arrêt des AUTRES issues
// avant une fermeture interactive (point 3 de l'issue #951) — un sondage
// réseau en échec compte comme « encore en cours » pour CE tour (retenté au
// tour suivant, dans le même délai global) plutôt que d'interrompre
// l'attente sur une simple coupure ponctuelle.
async function _attendreIssuesAbsentesDeEnCours(nom, numeros, delaiMaxMs) {
  const ensemble = new Set(numeros.map(Number));
  const limite = Date.now() + delaiMaxMs;
  while (Date.now() < limite) {
    await new Promise((r) => setTimeout(r, INTERVALLE_SONDAGE_FERMETURE_MS));
    try {
      const rep = await fetch('/issues-en-cours/' + encodeURIComponent(nom));
      const json = await rep.json();
      const issues = Array.isArray(json.issues) ? json.issues : [];
      if (!issues.some((i) => ensemble.has(i.numero))) return true;
    } catch (e) {
      continue;
    }
  }
  return false;
}

// Dépose la demande d'interruption CIBLÉE (#949) de `numero` et attend son
// arrêt (route #947, délai #951 ci-dessus) — PUIS SEULEMENT ALORS ferme sur
// GitHub. Trois issues possibles, toutes couvertes par l'invariant « ne
// jamais fermer avant l'arrêt » :
//   - demande refusée par une vraie erreur (succes:false, ex. écriture du
//     fichier-sentinelle en échec) → message, PAS de fermeture ;
//   - demande non déposée car l'issue n'est déjà plus en cours (deposee:
//     false, succes:true — elle a fini entre le clic et cet appel, #951
//     point 2 « Si l'issue a déjà fini entre-temps, fermer simplement ») →
//     fermeture immédiate, rien à attendre ;
//   - demande déposée → attend l'arrêt ; si confirmé à temps, ferme ; sinon
//     (délai dépassé), message clair, PAS de fermeture — l'issue reste dans
//     son état (en cours ou déjà passée à needs-human par le watcher).
async function _fermerIssueApresArretCible(nom, numero, depot) {
  let demande;
  try {
    const rep = await fetch('/demander-interruption-issue', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({depot: depot, numero: Number(numero)})
    });
    demande = await rep.json();
  } catch (e) {
    alert("Erreur réseau lors de la demande d'arrêt : " + e.message
        + "\n\nL'issue #" + numero + " n'a PAS été fermée — réessayez.");
    return;
  }
  if (!demande.succes) {
    alert('Erreur : ' + (demande.erreur || "échec de la demande d'arrêt.")
        + "\n\nL'issue #" + numero + " n'a PAS été fermée — réessayez.");
    return;
  }
  if (demande.deposee) {
    const arretee = await _attendreIssuesAbsentesDeEnCours(
      nom, [numero], DELAI_MAX_ATTENTE_ARRET_FERMETURE_MS);
    if (!arretee) {
      _signalerEchecFermeture(
        "Issue #" + numero + " : son arrêt n'est pas confirmé après "
        + Math.round(DELAI_MAX_ATTENTE_ARRET_FERMETURE_MS / 1000) + "s — elle n'a PAS été "
        + 'fermée (elle reste en cours, ou vient de passer à needs-human). '
        + 'Réessayez « Fermer » dans un instant.');
      return;
    }
  }
  await _executerFermetureGh(nom, numero);
}

// Cas normal (issue #951, point 2) : issue NON interactive, encore en
// cours. Confirmation claire (numéro, titre, effet), puis séquence
// dépôt→attente→fermeture ci-dessus, sous la garde anti-double-clic
// partagée (_demarrerActionLigne, issue #956) — l'issue n'est jamais fermée
// tant qu'elle tourne, et TOUS les boutons de sa ligne restent désactivés
// jusqu'à la fin complète de la séquence, quel que soit le rendu qui
// survient pendant l'attente.
async function fermerIssueNormaleEnCoursDepuisLigne(nom, numero, titre) {
  const depot = depotDuProjet(nom);
  if (!depot) {
    alert('Dépôt GitHub introuvable pour le projet « ' + nom + ' » — impossible de fermer.');
    return;
  }
  if (!confirm("Fermer l'issue #" + numero + (titre ? ' — ' + titre : '') + " ?\n\n"
             + 'Cette issue SEULE sera arrêtée puis fermée sur GitHub — les AUTRES issues de ce '
             + 'projet continuent normalement, et le travail déjà fait (worktree, commits éventuels) '
             + 'est conservé tel quel. Irréversible. Continuer ?')) return;

  if (!_demarrerActionLigne(nom, numero, 'fermer')) {
    alert('Une action est déjà en cours pour cette issue.');
    return;
  }
  _rafraichirBoutonsLigne();
  try {
    await _fermerIssueApresArretCible(nom, numero, depot);
  } finally {
    _terminerActionLigne(nom, numero);
    _rafraichirBoutonsLigne();
  }
}

// Autres issues ACTUELLEMENT en cours de ce projet (route #947, exclut
// `numero`), enrichies de leur statut interactif (issue #951, point 3) —
// relu depuis labelsIssueCourante() ci-dessus (store local, AUCUN appel
// GitHub supplémentaire) via le même mécanismeInterruptionLigne() que le
// bouton « Interrompre » (static/js/actions_ligne.js), pour ne jamais
// diverger sur ce qui compte comme « interactive ». Renvoie null (plutôt
// que []) sur une erreur réseau de /issues-en-cours elle-même (ROUTE locale
// — une erreur ici est inattendue) : l'appelant doit alors s'abstenir par
// prudence, jamais supposer « aucune autre ».
async function _autresIssuesEnCoursPourFermeture(nom, numero) {
  let issues;
  try {
    const rep = await fetch('/issues-en-cours/' + encodeURIComponent(nom)
      + '?exclure=' + encodeURIComponent(numero));
    const json = await rep.json();
    issues = Array.isArray(json.issues) ? json.issues : [];
  } catch (e) {
    return null;
  }
  const actionsLigne = window.Bridge && window.Bridge.actionsLigne;
  return issues.map((i) => {
    const labels = labelsIssueCourante(nom, i.numero);
    const interactif = !!(actionsLigne
      && actionsLigne.mecanismeInterruptionLigne(labels) === 'watcher_complet');
    return {numero: i.numero, mode: i.mode, interactif: interactif};
  });
}

// Réutilise l'overlay générique #modal-confirmation (templates/fragments/
// modale_confirmation.html, déjà partagé par static/js/creation.js —
// afficherModalIncoherence/afficherModalErreur, même patron de
// sauvegarde/restauration des libellés et de la visibilité des deux
// boutons) pour la « fenêtre » à deux actions du cas interactif (issue
// #951, point 3) : « Interrompre les autres puis fermer » / « Annuler », ou
// « OK » seul (masquerOui) quand aucune action n'est proposée. Résout true
// si le bouton OUI a été cliqué, false sinon (Annuler, ou overlay à bouton
// unique).
function afficherModalFermetureInteractive(titre, messageHtml, libelleOui, libelleNon, masquerOui) {
  return new Promise((resolve) => {
    const overlay = document.getElementById('modal-confirmation');
    const liste   = document.getElementById('modal-liste');
    const btnOui  = document.getElementById('modal-oui');
    const btnNon  = document.getElementById('modal-non');
    const ouiAvant = btnOui.textContent;
    const nonAvant = btnNon.textContent;
    const ouiAffichageAvant = btnOui.style.display;
    document.getElementById('modal-titre').textContent = titre;
    liste.style.display = '';
    liste.innerHTML = messageHtml;
    btnOui.textContent = libelleOui;
    btnNon.textContent = libelleNon;
    btnOui.style.display = masquerOui ? 'none' : '';
    function fermer(reponse) {
      overlay.classList.remove('actif');
      btnOui.onclick = null; btnNon.onclick = null;
      btnOui.textContent = ouiAvant;
      btnNon.textContent = nonAvant;
      btnOui.style.display = ouiAffichageAvant;
      resolve(reponse);
    }
    btnOui.onclick = () => fermer(true);
    btnNon.onclick = () => fermer(false);
    overlay.classList.add('actif');
  });
}

// Étape technique partagée (RAW, sans garde ni confirmation — ses deux
// appelants ci-dessous détiennent déjà la garde partagée, issue #956) : arrête
// le watcher ENTIER du projet (mécanisme historique #323, même route
// /interrompre que interrompreIssue ci-dessous) puis, SEULEMENT si cet arrêt
// a réussi, ferme l'issue (issue #951, point 3).
async function _interrompreWatcherCompletPuisFermer(nom, numero, depot, labels) {
  let resultat;
  try {
    const rep = await fetch('/interrompre', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({depot: depot, numero: Number(numero), labels: labels || []})
    });
    resultat = await rep.json();
  } catch (e) {
    alert("Erreur réseau lors de l'arrêt du watcher : " + e.message
        + "\n\nL'issue #" + numero + " n'a PAS été fermée.");
    return;
  }
  if (!resultat.succes) {
    alert('Erreur : ' + (resultat.erreur || "échec de l'arrêt du watcher.")
        + "\n\nL'issue #" + numero + " n'a PAS été fermée.");
    return;
  }
  await _executerFermetureGh(nom, numero);
}

// Cas interactif, SANS autre issue en cours (issue #951, point 3, premier
// cas) : arrête directement le watcher entier puis ferme — rien d'autre à
// attendre, rien d'autre n'est affecté.
async function fermerIssueInteractiveSansAutres(nom, numero, depot, labels) {
  if (!_demarrerActionLigne(nom, numero, 'fermer')) {
    alert('Une action est déjà en cours pour cette issue.');
    return;
  }
  _rafraichirBoutonsLigne();
  try {
    await _interrompreWatcherCompletPuisFermer(nom, numero, depot, labels);
  } finally {
    _terminerActionLigne(nom, numero);
    _rafraichirBoutonsLigne();
  }
}

// Cas interactif AVEC d'autres issues (toutes NON interactives — l'appelant
// l'a déjà garanti, issue #951, point 3, choix « Interrompre les autres
// puis fermer ») : interrompt chacune via #949 (best-effort, la vérification
// d'arrêt ci-dessous tranche), attend qu'AUCUNE ne figure plus en cours,
// puis SEULEMENT ALORS arrête le watcher entier et ferme. Si elles ne
// s'arrêtent pas toutes à temps : message clair, watcher PAS arrêté, issue
// PAS fermée — aucune action destructrice sans la confirmation explicite
// déjà obtenue pour une attente qui, elle, a échoué.
async function fermerIssueInteractiveAvecAutres(nom, numero, depot, labels, autresNumeros) {
  if (!_demarrerActionLigne(nom, numero, 'fermer')) {
    alert('Une action est déjà en cours pour cette issue.');
    return;
  }
  _rafraichirBoutonsLigne();
  try {
    for (const autreNumero of autresNumeros) {
      try {
        const rep = await fetch('/demander-interruption-issue', {
          method: 'POST',
          headers: {'Content-Type': 'application/json'},
          body: JSON.stringify({depot: depot, numero: Number(autreNumero)})
        });
        await rep.json();
      } catch (e) { /* best-effort — la vérification d'arrêt ci-dessous tranche */ }
    }
    const toutesArretees = await _attendreIssuesAbsentesDeEnCours(
      nom, autresNumeros, DELAI_MAX_ATTENTE_ARRET_FERMETURE_MS);
    if (!toutesArretees) {
      _signalerEchecFermeture(
        "Les autres issues de ce projet ne se sont pas toutes arrêtées après "
        + Math.round(DELAI_MAX_ATTENTE_ARRET_FERMETURE_MS / 1000) + "s — l'issue interactive #"
        + numero + " n'a PAS été fermée, le watcher n'a PAS été arrêté. Réessayez « Fermer » "
        + 'dans un instant.');
      return;
    }
    await _interrompreWatcherCompletPuisFermer(nom, numero, depot, labels);
  } finally {
    _terminerActionLigne(nom, numero);
    _rafraichirBoutonsLigne();
  }
}

// Cas interactif (issue #951, point 3) : interroge d'abord les AUTRES
// issues en cours de ce projet (#947), puis décide — aucune issue n'est
// JAMAIS arrêtée sans un choix explicite d'Alain à chaque étape qui compte.
async function fermerIssueInteractiveDepuisLigne(nom, numero, titre, labels) {
  const depot = depotDuProjet(nom);
  if (!depot) {
    alert('Dépôt GitHub introuvable pour le projet « ' + nom + ' » — impossible de fermer.');
    return;
  }
  const autres = await _autresIssuesEnCoursPourFermeture(nom, numero);
  if (autres === null) {
    alert('Impossible de vérifier les autres issues en cours de ce projet — fermeture annulée '
        + 'par prudence. Réessayez.');
    return;
  }

  if (autres.length === 0) {
    if (!confirm("Fermer l'issue interactive #" + numero + (titre ? ' — ' + titre : '') + " ?\n\n"
               + 'Issue en session tmux interactive : son arrêt arrête le watcher ENTIER du projet '
               + '« ' + nom + ' » (mécanisme historique, #949 ne la couvre pas). Aucune autre issue de '
               + "ce projet n'est actuellement en cours — rien d'autre ne sera affecté. Le travail déjà "
               + 'fait (worktree, commits éventuels) est conservé tel quel. Continuer ?')) return;
    await fermerIssueInteractiveSansAutres(nom, numero, depot, labels);
    return;
  }

  const autresInteractives = autres.filter((a) => a.interactif);
  const listeTexte = autres.map((a) => '#' + a.numero
    + (a.interactif ? ' (interactive)' : (a.mode === 'ecriture' ? ' (écriture)' : ' (lecture)'))
  ).join(', ');

  if (autresInteractives.length > 0) {
    await afficherModalFermetureInteractive(
      '⛔ Fermeture impossible pour le moment',
      "D'autres issues de ce projet sont actuellement en cours (" + escapeHtml(listeTexte) + "), "
      + "dont au moins une est ELLE-MÊME interactive — elle ne peut pas être interrompue proprement "
      + "(même limite que le bouton « Interrompre » pour une telle issue). Arrêtez-la manuellement "
      + "avant de réessayer de fermer l'issue #" + numero + '.',
      'OK', 'Annuler', true);
    return;
  }

  const continuer = await afficherModalFermetureInteractive(
    "Fermer l'issue interactive #" + numero + (titre ? ' — ' + titre : ''),
    'Son arrêt arrête le watcher ENTIER du projet « ' + escapeHtml(nom) + ' ». D\'autres issues de ce '
    + 'projet sont actuellement en cours (' + escapeHtml(listeTexte) + ') : elles seront d\'abord '
    + 'interrompues (interruption ciblée #949, sans toucher à leur worktree), avant d\'arrêter le '
    + 'watcher et de fermer CETTE issue. Le travail déjà fait pour chacune est conservé tel quel.',
    'Interrompre les autres puis fermer', 'Annuler', false);
  if (!continuer) return;

  await fermerIssueInteractiveAvecAutres(nom, numero, depot, labels, autres.map((a) => a.numero));
}

// Point d'entrée unique de la fermeture d'une issue EN COURS (issue #951) —
// décide seulement du MÉCANISME (même détection que le bouton « Interrompre »,
// mecanismeInterruptionLigne, pour ne jamais diverger) puis délègue.
async function fermerIssueEnCoursDepuisLigne(nom, numero, titre, labels) {
  const actionsLigne = window.Bridge && window.Bridge.actionsLigne;
  const mecanisme = (actionsLigne && actionsLigne.mecanismeInterruptionLigne(labels)) || 'ciblee';
  if (mecanisme === 'watcher_complet') {
    await fermerIssueInteractiveDepuisLigne(nom, numero, titre, labels);
  } else {
    await fermerIssueNormaleEnCoursDepuisLigne(nom, numero, titre);
  }
}

// ─── Interruption historique d'une issue en cours — watcher ENTIER d'un
// projet (issue #323, suite #320) ───────────────────────────────────────────
// Ne ferme PAS l'issue (needs-human + commentaire seulement, trace
// conservée), et gère aussi bien for-linux (CCL) que for-windows (CCW via
// SSH/nssm). Depuis l'issue #950, ce mécanisme n'est plus le chemin NORMAL
// du bouton « Interrompre » de la ligne (remplacé par l'interruption CIBLÉE
// #949 — demanderInterruptionCibleeDepuisLigne ci-dessous, qui n'affecte
// QUE l'issue visée) : il reste utilisé pour (a) une issue INTERACTIVE
// (session tmux, jamais couverte par #949, voir interrompreDepuisLigne) et
// (b) le bouton « Interrompre et relancer (watcher CCL) » du panneau
// Infrastructure, niveau PROJET, conservé tel quel (issue #950 point 7).
// Le dépôt GitHub est lu depuis le <select id="projet"> peuplé côté serveur
// (« nom — depot », cf. templates/index.html et ajouterProjetAuSelecteur) —
// JAMAIS déduit du nom du projet (les deux peuvent diverger, voir la route
// Flask /interrompre, app/interruption.py). Les labels viennent du cache
// localStorage du détail déjà affiché (window.Bridge.persistance.cleCacheDetail),
// forcément à jour puisque c'est ce détail qui vient de faire apparaître le bouton.
function depotDuProjet(nom) {
  const select = document.getElementById('projet');
  if (!select) return null;
  const opt = [...select.options].find(o => o.value === nom);
  if (!opt) return null;
  const idx = (opt.textContent || '').indexOf(' — ');
  return idx >= 0 ? opt.textContent.slice(idx + 3).trim() : null;
}

function labelsIssueDepuisCache(nom, numero) {
  try {
    const persistance = window.Bridge && window.Bridge.persistance;
    const obj = persistance ? persistance.lire(persistance.cleCacheDetail(nom, numero), null) : null;
    if (obj && obj.it && Array.isArray(obj.it.labels)) {
      return obj.it.labels.map(l => (l && l.name) || l || '').filter(Boolean);
    }
  } catch(e) {}
  return [];
}

// Détecte si l'issue interrompue ÉCRIVAIT dans le working tree du projet, à
// partir des mêmes labels que prefixeIssue() (mode_write, ligne ~606) —
// étendu à mode_scratch (lecture active, #327). Renvoie 'ecriture',
// 'lecture_active' ou null (lecture seule : pas de working tree modifié,
// donc aucun avertissement à afficher — issue #332).
function modeEcritureDepuisLabels(labels) {
  const noms = (labels || []).map(l => (l || '').toLowerCase());
  if (noms.includes('mode_write'))   return 'ecriture';
  if (noms.includes('mode_scratch')) return 'lecture_active';
  return null;
}

// Message d'avertissement working tree, ajouté à la confirmation AVANT le
// kill et/ou au rappel de la modal de résultat APRÈS (issue #332) — mêmes
// faits, formulé une seule fois pour ne pas diverger entre les deux emplois.
function avertissementWorkingTree(modeEcr, nom) {
  if (modeEcr === 'ecriture') {
    return "le kill peut tomber en pleine écriture : le working tree de « " + nom + " » "
         + 'peut rester PARTIEL (fichier à moitié écrit, backup sans le fix). '
         + 'Vérifiez `git status` dans ~/' + nom + ' avant de relancer une issue sur ce projet '
         + '(annulez si besoin, ou repartez du commit avant-XXX).';
  }
  if (modeEcr === 'lecture_active') {
    return 'le garde-fou de restauration (#327) tourne APRÈS claude — un kill peut tomber avant, '
         + 'donc le working tree de « ' + nom + ' » a pu ne PAS être restauré. '
         + 'Un `git status` de vérification dans ~/' + nom + ' est recommandé avant de relancer.';
  }
  return '';
}

// Avertissement listant les AUTRES issues actuellement en cours de ce projet
// (route #947, /issues-en-cours) — ajouté aux confirmations des actions qui
// arrêtent TOUT le watcher du projet (donc toutes ses issues en cours, pas
// seulement celle visée) : interrompreIssue() ci-dessous (watcher entier —
// comportement historique pour une issue interactive, et bouton « Interrompre
// et relancer » du panneau latéral). Jamais utilisé pour l'interruption
// CIBLÉE d'une issue normale (#949), qui ne touche justement aucune autre
// issue par construction. Best-effort (issue #950, points 6/7) : une erreur
// réseau ne bloque jamais la confirmation — mieux vaut prévenir sans détail
// précis que ne pas prévenir du tout.
async function avertissementAutresIssuesEnCours(nom, numeroAExclure) {
  try {
    const url = '/issues-en-cours/' + encodeURIComponent(nom)
      + (numeroAExclure != null ? '?exclure=' + encodeURIComponent(numeroAExclure) : '');
    const rep = await fetch(url);
    const json = await rep.json();
    const issues = Array.isArray(json.issues) ? json.issues : [];
    if (!issues.length) return '';
    const liste = issues.map(i => '#' + (i.numero != null ? i.numero : '?')
      + ' (' + (i.mode === 'ecriture' ? 'écriture' : 'lecture') + ')').join(', ');
    return '\n\n⚠️ ' + issues.length + ' autre(s) issue(s) de ce projet ACTUELLEMENT en cours ('
      + liste + ') seront interrompues EN MÊME TEMPS, sans label ni commentaire posé sur elles, '
      + 'et reprises depuis le début au redémarrage du watcher.';
  } catch (e) {
    return '\n\n⚠️ Impossible de vérifier les autres issues en cours de ce projet (elles '
         + 'seraient interrompues en même temps si le watcher en traite d\'autres).';
  }
}

// Désactive/réactive visuellement le bouton « Interrompre et relancer » du
// panneau latéral QUAND il suit le chemin HISTORIQUE (issue for-windows/CCW,
// délégué — hors périmètre de la refonte #954/#956 des boutons de niveau
// projet CCL, voir static/js/interruption_projet.js) — disabled + libellé
// « Interruption en cours… », restauré si l'appel échoue (un succès recharge
// le panneau, qui le reconstruit déjà dans son état normal, rien à
// restaurer). Le bouton « Interrompre » de LA LIGNE, lui, est désormais
// désactivé via le registre partagé (_demarrerActionLigne/
// _rafraichirBoutonsLigne, issue #956) — consulté par tout rendu, pas posé
// ici une seule fois sur les nœuds présents au clic.
function _marquerInterruptionEnCours(nom, numero, active) {
  const numStr = String(numero);
  const bouton = document.querySelector(
    '#pl-zone-actions [data-action="pl-interrompre-relancer"][data-projet="' + CSS.escape(nom)
    + '"][data-numero="' + numStr + '"]');
  if (bouton) {
    bouton.disabled = active;
    bouton.classList.toggle('en-attente-interruption', active);
    if (active) {
      if (bouton.dataset.libelleAvantAttente === undefined) bouton.dataset.libelleAvantAttente = bouton.textContent;
      bouton.textContent = '⏳ Interruption en cours…';
    } else if (bouton.dataset.libelleAvantAttente !== undefined) {
      bouton.textContent = bouton.dataset.libelleAvantAttente;
      delete bouton.dataset.libelleAvantAttente;
    }
  }
}

// Retourne true si l'interruption a réellement été effectuée (utilisé par
// interrompreEtRelancer, issue #381, pour savoir s'il doit enchaîner sur la
// relance — false si annulée par l'utilisateur ou en échec).
async function interrompreIssue(nom, numero) {
  const depot = depotDuProjet(nom);
  if (!depot) {
    alert('Dépôt GitHub introuvable pour le projet « ' + nom + ' » — impossible d\'interrompre.');
    return false;
  }
  const labels  = labelsIssueDepuisCache(nom, numero);
  const windows = labels.map(l => l.toLowerCase()).includes('for-windows');
  const modeEcr = modeEcritureDepuisLabels(labels);
  const avertTree = avertissementWorkingTree(modeEcr, nom);
  // Liste des AUTRES issues en cours de ce projet (issue #950, points 6/7) :
  // ce mécanisme (watcher entier) les affecte aussi, contrairement à
  // l'interruption CIBLÉE #949 — #938 point 2.2 avait relevé que ni le
  // libellé ni la confirmation ne le mentionnaient jusqu'ici.
  const avertAutres = await avertissementAutresIssuesEnCours(nom, numero);
  if (!confirm("Interrompre le traitement de l'issue #" + numero
             + (windows ? ' (CCW / Windows)' : ' (CCL / Linux)') + " ?\n\n"
             + 'Le watcher ' + (windows ? 'CCW-Watcher' : 'du projet')
             + ' sera ARRÊTÉ (les autres issues en file restent ouvertes sur GitHub, '
             + 'mais en attente tant que le watcher n\'est pas relancé MANUELLEMENT). '
             + "L'issue sera marquée needs-human — elle ne sera PAS fermée."
             + (avertTree ? '\n\n⚠️ Cette issue écrit dans le projet : ' + avertTree : '')
             + avertAutres
             + ' Continuer ?')) return false;

  // Garde anti-double-déclenchement (issue #748, étendue #956) : un clic
  // pendant qu'une action est déjà en cours pour CETTE issue est ignoré avec
  // un message court, plutôt que de relancer un second appel réseau
  // concurrent — TOUS les boutons de la ligne restent désactivés pendant
  // l'attente (_rafraichirBoutonsLigne, consulté par tout rendu ultérieur).
  if (!_demarrerActionLigne(nom, numero, 'interrompre')) {
    alert('Une action est déjà en cours pour cette issue.');
    return false;
  }
  _marquerInterruptionEnCours(nom, numero, true);
  _rafraichirBoutonsLigne();

  let resultat;
  try {
    const rep = await fetch('/interrompre', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({depot: depot, numero: Number(numero), labels: labels})
    });
    resultat = await rep.json();
  } catch(e) {
    alert('Erreur réseau : ' + e.message);
    _terminerActionLigne(nom, numero);
    _marquerInterruptionEnCours(nom, numero, false);
    _rafraichirBoutonsLigne();
    return false;
  }
  if (!resultat.succes) {
    alert('Erreur : ' + (resultat.erreur || "échec de l'interruption."));
    _terminerActionLigne(nom, numero);
    _marquerInterruptionEnCours(nom, numero, false);
    _rafraichirBoutonsLigne();
    return false;
  }
  _terminerActionLigne(nom, numero);
  _marquerInterruptionEnCours(nom, numero, false);
  _rafraichirBoutonsLigne();
  ouvrirModalInterrompre(resultat, avertTree, nom, numero, windows);

  // Recharge la liste (l'issue porte désormais needs-human) puis réaffiche.
  const numStr = String(numero);
  await chargerListeIssues();
  const ligne = [...document.querySelectorAll('#liste-issues .ligne-issue')]
    .find(l => l.dataset.projet === nom && l.dataset.numero === numStr);
  if (ligne && ligne.style.display !== 'none') {
    await afficherIssue(nom, numStr);
  }
  return true;
}

// Interrompt l'issue PUIS relance immédiatement le watcher de son projet, en
// un seul geste (issue #381) — CCL (sidebarRelancerWatcherCCL) ou CCW
// (ccwRedemarrerProjet) selon le label for-windows de l'issue. Réutilise
// interrompreIssue() tel quel (même confirmation, même route /interrompre,
// même modal de résultat) ; la relance n'a lieu que si l'interruption a
// réellement été effectuée (pas annulée, pas en échec).
async function interrompreEtRelancer(nom, numero) {
  const labels  = labelsIssueDepuisCache(nom, numero);
  const windows = labels.map(l => l.toLowerCase()).includes('for-windows');
  const ok = await interrompreIssue(nom, numero);
  if (!ok) return;
  if (windows) {
    await ccwRedemarrerProjet(nom);
  } else {
    await sidebarRelancerWatcherCCL(nom);
  }
}

// Relance une issue bloquée en needs-human (issue #460) : retire simplement
// ce label côté GitHub (route Flask /relancer-issue, app/interruption.py) —
// il n'existe PAS de label « pending » dans ce projet, une issue ouverte
// sans needs-human ni done est déjà éligible au prochain cycle du watcher
// (voir watcher.py). Redémarre aussi le watcher CCL cible s'il s'était
// éteint par inactivité (issue #574, cohérence avec la création d'issue
// #202 et le bloc RELANCE #572) — labels transmis au serveur pour la garde
// for-linux/for-windows, même mécanisme que interrompreIssue() ci-dessus.
// Labels lus via labelsIssueCourante() (issue #955, PAS labelsIssueDepuisCache
// comme avant) : le bouton « Relancer » de la ligne n'exige jamais d'avoir
// préalablement ouvert le détail de CETTE issue (double-clic) — appelé juste
// après « Arrêter », le cache détail peut être totalement absent, for-linux
// alors manquant des labels transmis au serveur, qui ne redémarre alors
// JAMAIS le watcher (#574 silencieusement inopérant). labelsIssueCourante lit
// en priorité le store du socle (alimenté par /issues-liste pour TOUTES les
// issues ouvertes connues), qui connaît déjà cette issue sans l'avoir ouverte.
async function relancerIssue(nom, numero) {
  const depot = depotDuProjet(nom);
  if (!depot) {
    alert('Dépôt GitHub introuvable pour le projet « ' + nom + ' » — impossible de relancer.');
    return;
  }
  const labels = labelsIssueCourante(nom, numero);
  if (!confirm("Retirer le label needs-human de l'issue #" + numero + " ?\n\n"
             + "L'issue sera reprise par le watcher "
             + "à son prochain cycle (s'il tourne — redémarré automatiquement "
             + "s'il s'était éteint, issue #574).")) return;

  // Garde anti-double-clic + désactivation de TOUS les boutons de la ligne
  // (issue #956, point 2 — jusqu'ici absente pour « Relancer »). Si une
  // séquence de niveau PROJET est en train de relancer CETTE MÊME issue
  // (static/js/interruption_projet.js, action 'projet'), le clic est refusé
  // de la même façon — évite une relance concurrente.
  if (!_demarrerActionLigne(nom, numero, 'relancer')) {
    alert('Une action est déjà en cours pour cette issue.');
    return;
  }
  _rafraichirBoutonsLigne();

  let resultat;
  try {
    const rep = await fetch('/relancer-issue', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({depot: depot, numero: Number(numero), labels: labels})
    });
    resultat = await rep.json();
  } catch(e) {
    alert('Erreur réseau : ' + e.message);
    _terminerActionLigne(nom, numero);
    _rafraichirBoutonsLigne();
    return;
  }
  if (!resultat.succes || resultat.statut_global === 'echec') {
    // Alerte explicite de panne GitHub (issue #732) : voir afficherIssue()
    // ci-dessus pour la même logique (panne_probable posé côté serveur).
    if (window.Bridge && window.Bridge.panneGithub) window.Bridge.panneGithub.signalerEchecPossible(resultat);
    const detail = (resultat.etapes || []).map(e => e.message).filter(Boolean).join(' / ');
    alert('Erreur : ' + (resultat.erreur || detail || 'échec de la relance.'));
    _terminerActionLigne(nom, numero);
    _rafraichirBoutonsLigne();
    return;
  }
  _terminerActionLigne(nom, numero);
  _rafraichirBoutonsLigne();

  // Recharge la liste (l'issue a perdu needs-human) puis réaffiche si visible.
  await chargerListeIssues();
  const numStr = String(numero);
  const ligne = [...document.querySelectorAll('#liste-issues .ligne-issue')]
    .find(l => l.dataset.projet === nom && l.dataset.numero === numStr);
  if (ligne && ligne.style.display !== 'none') {
    await afficherIssue(nom, numStr);
  }
}

// ─── Actions cliquables sur la ligne d'une issue OUVERTE (issue #641, refonte
// web étape 6 ; refonte complète des boutons par état, issue #950) ─────────
// Appelées par les onclick inline générés par actions_ligne.js (zone d'actions
// + contrôle de son de construireLigneIssueDOM) — stopPropagation() EN
// PREMIER empêche la sélection de la ligne au clic (même patron que les
// badges ✅/Diff/All, cf. copierReponseDepuisBadge ci-dessus), partout. Un
// bouton agit toujours sur l'issue (projet+numéro) de SA PROPRE ligne, close
// dans son propre onclick au moment du RENDU — jamais sur la sélection
// courante ni sur le panneau de détail (issue #950, point 8).
function annulerDepuisLigne(event, nom, numero) {
  if (event) event.stopPropagation();
  annulerIssue(nom, numero);
}

// « Fermer » (issue #950, étendu #951) : deux comportements bien séparés
// selon l'état RÉEL de l'issue au moment du clic (lu sur les labels connus,
// labelsIssueCourante — jamais la sélection courante) —
//   - needs-human déjà posé → déjà arrêtée, simple `gh issue close`
//     (fermerIssue(), comportement #950 inchangé) ;
//   - sinon (encore EN COURS, label absent) → séquence de fermeture propre
//     de l'issue #951 (interruption CIBLÉE puis fermeture pour une issue
//     normale, fenêtre dédiée pour une issue interactive — voir
//     fermerIssueEnCoursDepuisLigne ci-dessus).
// `titre` lu directement sur le bouton cliqué (data-titre, posé par
// actions_ligne.js au rendu de la ligne), même patron que
// interrompreDepuisLigne ci-dessous.
function fermerDepuisLigne(event, nom, numero) {
  if (event) event.stopPropagation();
  const titre = (event && event.currentTarget && event.currentTarget.dataset.titre) || '';
  const labels = labelsIssueCourante(nom, numero);
  const noms = labels.map(l => l.toLowerCase());
  if (noms.includes('needs-human')) {
    fermerIssue(nom, numero);
    return;
  }
  fermerIssueEnCoursDepuisLigne(nom, numero, titre, labels);
}

// « Relancer » réutilise TEL QUEL relancerIssue() (même route, même
// confirm()) — aucune duplication.
function retirerNeedsHumanDepuisLigne(event, nom, numero) {
  if (event) event.stopPropagation();
  relancerIssue(nom, numero);
}

// « Interrompre » (issue #950, remplace l'ancienne icône verte/rouge qui
// appelait /interrompre — watcher ENTIER du projet, étude #938/#939) :
//   - issue INTERACTIVE (session tmux, étude #888, jamais couverte par #949,
//     voir docs/contexte/interruption_issue.md) → comportement HISTORIQUE
//     inchangé, délégué tel quel à interrompreIssue() (watcher entier, sa
//     confirmation liste désormais les autres issues en cours, voir
//     avertissementAutresIssuesEnCours) ;
//   - sinon → interruption CIBLÉE (#949) : SEULE cette issue est arrêtée.
// `titre` lu directement sur le bouton cliqué (data-titre, posé par
// actions_ligne.js au rendu de la ligne) — jamais depuis un cache ou la
// sélection courante.
async function interrompreDepuisLigne(event, nom, numero) {
  if (event) event.stopPropagation();
  const titre = (event && event.currentTarget && event.currentTarget.dataset.titre) || '';
  const labels = labelsIssueDepuisCache(nom, numero);
  const mecanisme = (window.Bridge && window.Bridge.actionsLigne
      && window.Bridge.actionsLigne.mecanismeInterruptionLigne(labels)) || 'ciblee';
  if (mecanisme === 'watcher_complet') {
    await interrompreIssue(nom, numero);
    return;
  }
  await demanderInterruptionCibleeDepuisLigne(nom, numero, titre);
}

// Cœur de l'interruption CIBLÉE depuis la ligne (issue #949/#950) : dépose
// une demande d'interruption PROPRE à cette issue (POST
// /demander-interruption-issue, app.interruption) — le watcher qui la traite
// la détecte à son prochain tour de sondage (~3s, voir docs/contexte/
// interruption_issue.md) et pose lui-même needs-human ; AUCUNE autre issue
// du projet n'est affectée, AUCUN redémarrage du watcher. Pas de
// rechargement forcé ici : les mécanismes de rafraîchissement EXISTANTS
// (événement SSE fin_issue, posté par le watcher à la fin du traitement de
// cette issue, puis resultats.chargerListe du projet concerné) mettent la
// ligne à jour d'eux-mêmes sous une dizaine de secondes, sans aucun nouvel
// appel GitHub ni nouveau mécanisme.
async function demanderInterruptionCibleeDepuisLigne(nom, numero, titre) {
  const depot = depotDuProjet(nom);
  if (!depot) {
    alert('Dépôt GitHub introuvable pour le projet « ' + nom + ' » — impossible d\'interrompre.');
    return;
  }
  if (!confirm("Interrompre l'issue #" + numero + (titre ? ' — ' + titre : '') + " ?\n\n"
             + 'Seule CETTE issue sera arrêtée : elle recevra needs-human dans les secondes '
             + 'qui suivent, les AUTRES issues de ce projet continuent normalement, et elle '
             + 'pourra être relancée ensuite avec « Relancer ». Continuer ?')) return;

  // Même garde anti-double-déclenchement que le mécanisme historique (issue
  // #748, étendue #956 à TOUS les boutons de la ligne) — pas strictement
  // nécessaire côté serveur ici (dépôt de sentinelle idempotent, voir
  // app.interruption.deposer_demande_interruption), mais un seul bouton
  // « Interrompre » pour les deux mécanismes : même retour visuel dans les
  // deux cas, plus simple à suivre pour Alain.
  if (!_demarrerActionLigne(nom, numero, 'interrompre')) {
    alert('Une action est déjà en cours pour cette issue.');
    return;
  }
  _rafraichirBoutonsLigne();

  let resultat;
  try {
    const rep = await fetch('/demander-interruption-issue', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({depot: depot, numero: Number(numero)})
    });
    resultat = await rep.json();
  } catch(e) {
    alert('Erreur réseau : ' + e.message);
    _terminerActionLigne(nom, numero);
    _rafraichirBoutonsLigne();
    return;
  }
  _terminerActionLigne(nom, numero);
  _rafraichirBoutonsLigne();

  if (!resultat.succes) {
    alert('Erreur : ' + (resultat.erreur || "échec de la demande d'interruption."));
    return;
  }
  if (!resultat.deposee) {
    // Message clair, SANS le traiter comme une erreur (issue #950, point 2) :
    // l'issue a pu se terminer entre le clic et l'appel réseau.
    const texte = "Issue #" + numero + " : elle ne semble plus en cours de traitement — "
                + 'rien à interrompre (déjà terminée, ou pas encore démarrée).';
    if (window.Bridge && window.Bridge.toasts) window.Bridge.toasts.info(texte);
    else alert(texte);
    return;
  }
  if (window.Bridge && window.Bridge.toasts) {
    window.Bridge.toasts.succes("Demande d'interruption déposée pour l'issue #" + numero
      + ' — elle passera à needs-human sous une dizaine de secondes, sans rechargement manuel.',
      false);
  }
}

function choisirSonIssueDepuisLigne(event, nom, numero, valeurBrute) {
  if (event) event.stopPropagation();
  if (window.Bridge && window.Bridge.actionsLigne) {
    window.Bridge.actionsLigne.choisirSonIssueLigne(event.currentTarget, nom, numero, valeurBrute);
  }
}

const LIBELLES_STATUT_INTERROMPRE = {
  ok:              {icone: '✅', texte: 'Interruption effectuée'},
  succes_partiel:  {icone: '⚠️', texte: 'Interruption partielle — certaines étapes ont échoué'},
  echec_critique:  {icone: '⛔', texte: "Interruption incomplète — action manuelle requise"},
};
const BADGES_ETAPE_INTERROMPRE = {succes: '✅', rien_a_faire: '➖', echec: '❌'};

function ouvrirModalInterrompre(resultat, avertTree, nom, numero, windows) {
  const overlay = document.getElementById('modal-interrompre');
  const titre   = document.getElementById('modal-interrompre-titre');
  const liste   = document.getElementById('modal-interrompre-liste');
  const rappel  = document.getElementById('modal-interrompre-rappel');

  const lib = LIBELLES_STATUT_INTERROMPRE[resultat.statut_global]
           || {icone: '', texte: resultat.statut_global || '?'};
  titre.textContent = lib.icone + ' ' + lib.texte;

  liste.innerHTML = (resultat.etapes || []).map(e =>
    '<div class="etape-interrompre etape-' + escapeHtml(e.statut) + '">'
    + '<span class="etape-badge">' + (BADGES_ETAPE_INTERROMPRE[e.statut] || '?') + '</span> '
    + '<b>' + escapeHtml(e.etape) + '</b> — ' + escapeHtml(e.message || '')
    + '</div>'
  ).join('') || '<div class="issue-vide">Aucune étape.</div>';

  let rappelTexte = resultat.agent === 'windows'
    ? 'Service CCW-Watcher arrêté — relance via l\'onglet CCW (pas de rallumage automatique).'
    : 'Relance manuelle du watcher obligatoire (panneau latéral Infrastructure) — pas de rallumage automatique.';
  if (resultat.statut_global === 'echec_critique') {
    rappelTexte += " ⛔ Un process n'a pas pu être confirmé mort — vérifiez avec ps / le "
                 + 'Gestionnaire des tâches AVANT de relancer le watcher (le verrou a été '
                 + 'volontairement laissé en place pour éviter un double traitement).';
  } else if (resultat.statut_global === 'succes_partiel') {
    rappelTexte += ' ⚠ Certaines étapes ont échoué (détail ci-dessus) — vérifiez avant de relancer.';
  }
  if (avertTree) {
    rappelTexte += ' ⚠️ Cette issue écrivait dans le projet : ' + avertTree
                 + ' Ne relancez aucune issue sur ce projet avant working tree propre.';
  }
  rappel.textContent = rappelTexte;

  overlay.classList.add('actif');
  preparerFormulaireRelanceConsigne(nom, numero, windows);
}

function fermerModalInterrompre() {
  document.getElementById('modal-interrompre').classList.remove('actif');
}

// ─── Corriger la consigne et relancer, depuis la modale d'interruption
// (issue #896) : relie le bouton ⛔ « Interrompre » (needs-human posé SANS
// fermer l'issue ni toucher au worktree, voir app/interruption.py) au champ
// `RELANCE` d'issues_inbox/ (§3.14 BRIDGE_AGENT_DOC.md, route Flask
// app/issues_inbox.py::relancer_avec_consigne) — AUCUN second chemin de
// relance : la validation (projet/dépôt/état de l'issue, TIMEOUT
// numérique…) reste celle du watcher spool, exécutée en asynchrone après
// dépôt du fichier. ───────────────────────────────────────────────────────

// Contexte de la correction en cours (nom/numéro/for-windows), posé par
// preparerFormulaireRelanceConsigne() à l'ouverture de la modale — lu par
// deposerRelanceConsigne() au clic sur le bouton de dépôt.
let _contexteRelanceConsigne = null;

// Logique pure (testée sous Node, static/js/tests/) : construit le message
// à afficher dans #ri-non-committes à partir de la réponse de GET
// /avancement/<projet>/<numero> — AUCUNE conséquence bloquante, le worktree
// n'est jamais perdu par l'interruption (conservé tel quel, voir
// app/interruption.py::interrompre_linux) : ce message informe seulement
// Alain de ce qui n'est pas encore committé, pour qu'il vérifie s'il le
// souhaite avant de relancer.
function messageNonCommittesRelance(resultatAvancement) {
  if (!resultatAvancement || !resultatAvancement.disponible) {
    const msg = resultatAvancement && resultatAvancement.message;
    return {avertissement: false, texte: msg || 'Avancement indisponible pour cette issue.'};
  }
  const fichiers = resultatAvancement.fichiers_non_committes || [];
  if (!fichiers.length) {
    return {avertissement: false, texte: 'Working tree propre : aucun fichier non committé.'};
  }
  const liste = fichiers.map(f => f.chemin).join(', ');
  return {
    avertissement: true,
    texte: "⚠️ Travail NON committé dans le worktree (conservé tel quel par l'interruption, "
         + 'pas perdu, mais à vérifier avant de relancer) : ' + liste,
  };
}

// Réinitialise le formulaire de correction à l'ouverture de la modale
// d'interruption, puis lance la vérification du working tree (issue for-
// windows/CCW : non disponible depuis cette interface, message dédié plutôt
// qu'un appel réseau voué à l'échec — voir app/avancement.py).
async function preparerFormulaireRelanceConsigne(nom, numero, windows) {
  _contexteRelanceConsigne = {nom: nom, numero: numero, windows: windows};
  document.getElementById('ri-texte').value = '';
  document.getElementById('ri-timeout').value = '';
  const resultatDiv = document.getElementById('ri-resultat');
  resultatDiv.style.display = 'none';
  resultatDiv.textContent = '';
  const bouton = document.getElementById('btn-deposer-relance');
  bouton.disabled = false;
  bouton.textContent = '📨 Déposer la relance (issues_inbox)';

  const zone = document.getElementById('ri-non-committes');
  zone.style.display = 'block';
  zone.className = 'message avertissement';
  if (windows) {
    zone.textContent = '⚠️ Issue for-windows (CCW) : vérification du working tree non disponible '
                      + 'depuis cette interface — vérifiez à la main sur le PC fixe avant de relancer.';
    return;
  }
  zone.textContent = 'Vérification du working tree…';
  try {
    const labels = labelsIssueDepuisCache(nom, numero);
    const url = '/avancement/' + encodeURIComponent(nom) + '/' + encodeURIComponent(numero)
              + '?labels=' + encodeURIComponent(labels.join(','));
    const rep = await fetch(url);
    const resultatAvancement = await rep.json();
    const msg = messageNonCommittesRelance(resultatAvancement);
    zone.textContent = msg.texte;
    zone.className = msg.avertissement ? 'message avertissement' : 'message';
    zone.style.display = 'block';
  } catch(e) {
    zone.textContent = 'Erreur réseau lors de la vérification du working tree : ' + e.message;
  }
}

// Dépose le fichier RELANCE (POST /issues-inbox/relancer-avec-consigne) à
// partir des champs du formulaire — jamais réactivé après un dépôt réussi
// (évite un second fichier RELANCE accidentel pour la même correction) ;
// réactivé après une erreur, pour permettre de corriger et réessayer.
async function deposerRelanceConsigne() {
  if (!_contexteRelanceConsigne) return;
  const {nom, numero} = _contexteRelanceConsigne;
  const texte        = document.getElementById('ri-texte').value.trim();
  const timeoutBrut   = document.getElementById('ri-timeout').value.trim();
  if (!texte && !timeoutBrut) {
    alert('Rien à corriger : remplissez la consigne et/ou le TIMEOUT avant de déposer la relance.');
    return;
  }

  const avertZone = document.getElementById('ri-non-committes');
  const avertissementActif = avertZone.classList.contains('avertissement')
                            && avertZone.textContent.indexOf('NON committé') !== -1;
  let confirmTexte = "Déposer cette relance (fichier RELANCE dans issues_inbox/) pour l'issue #"
                    + numero + " ?\n\nLe MODE et les labels ne seront PAS modifiés par ce chemin "
                    + '(à corriger à la main sur GitHub si besoin).';
  if (avertissementActif) confirmTexte += '\n\n' + avertZone.textContent;
  if (!confirm(confirmTexte)) return;

  const bouton      = document.getElementById('btn-deposer-relance');
  const resultatDiv = document.getElementById('ri-resultat');
  bouton.disabled = true;
  bouton.textContent = 'Dépôt en cours…';
  resultatDiv.style.display = 'none';

  const payload = {projet: nom, numero: Number(numero), texte: texte};
  if (timeoutBrut) payload.timeout_s = Number(timeoutBrut);

  let json;
  try {
    const rep = await fetch('/issues-inbox/relancer-avec-consigne', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify(payload)
    });
    json = await rep.json();
  } catch(e) {
    resultatDiv.className = 'message avertissement';
    resultatDiv.textContent = 'Erreur réseau : ' + e.message;
    resultatDiv.style.display = 'block';
    bouton.disabled = false;
    bouton.textContent = '📨 Déposer la relance (issues_inbox)';
    return;
  }

  if (!json.succes) {
    resultatDiv.className = 'message avertissement';
    resultatDiv.textContent = 'Erreur : ' + (json.erreur || 'échec du dépôt.');
    resultatDiv.style.display = 'block';
    bouton.disabled = false;
    bouton.textContent = '📨 Déposer la relance (issues_inbox)';
    return;
  }

  let texteOk = '✅ Déposé : ' + json.fichier + '.';
  if (json.watcher_demarre) texteOk += ' Watcher spool démarré (pid ' + json.watcher_pid + ').';
  else if (json.watcher_actif) texteOk += ' Watcher spool déjà actif — traité au prochain cycle.';
  if (json.avertissement) texteOk += ' ⚠️ ' + json.avertissement;
  resultatDiv.className = 'message succes';
  resultatDiv.textContent = texteOk;
  resultatDiv.style.display = 'block';
  bouton.textContent = '✅ Déposé';
}

// ─── Onglet « Nouvelle issue » : SORTI d'app.js (issue #652) ───────────────
// Tout le formulaire de création (collecterFormulaire, envoyerIssue, templates
// #284, pièce jointe image #191, envoi en lot #135, détecteurs d'en-tête
// #109/#111/#326, résumé #117, aperçu, modales, mémorisation notif_pc #93) vit
// désormais dans static/js/creation.js (module ES, refonte web §6.7). Ce module
// s'initialise par IMPORT DIRECT depuis onglets.js (initCreation), publie
// chargerTemplates()/afficherMessage() en globales window.* pour l'ancien code
// restant ici (onProjetChange, lancerWatcher), et appelle onProjetChange()/
// mettreAJourInfoProjet() par le pont (appelerAncien).

async function verifierStatut() {
  const nom = document.getElementById('projet').value;
  try {
    const rep  = await fetch('/statut/' + encodeURIComponent(nom));
    const json = await rep.json();
    const dot  = document.getElementById('dot-statut');
    const txt  = document.getElementById('texte-statut');
    const btn  = document.getElementById('btn-watcher');
    if (json.actif) {
      dot.style.background = '#5cb85c';
      txt.style.color      = '#155724';
      txt.textContent      = 'Watcher actif (pid ' + json.pid + ')';
      btn.textContent      = 'Relancer le watcher';
    } else {
      dot.style.background = '#d9534f';
      txt.style.color      = '#888';
      txt.textContent      = 'Watcher inactif';
      btn.textContent      = 'Lancer le watcher';
    }
  } catch(e) { /* réseau indisponible — on ignore */ }
}

async function lancerWatcher() {
  const btn = document.getElementById('btn-watcher');
  btn.disabled = true; btn.textContent = 'Démarrage…';
  try {
    const rep  = await fetch('/lancer-watcher', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({projet: document.getElementById('projet').value})
    });
    const json = await rep.json();
    if (!json.succes) afficherMessage('Erreur watcher : ' + json.erreur, 'erreur');
  } catch(e) {
    afficherMessage('Erreur réseau : ' + e.message, 'erreur');
  }
  btn.disabled = false;
  await verifierStatut();
}

// Au chargement : restaure le dernier projet mémorisé (localStorage) s'il
// correspond encore à une option existante, puis initialise l'accent visuel, le
// statut et les infos via onProjetChange(). Sonde ensuite toutes les 5 s.
// window.Bridge n'est publié qu'après l'exécution du module socle (voir
// scripts.html) : on attend DOMContentLoaded, comme rafraichirReplisRepTravail
// plus haut, pour que window.Bridge.persistance existe déjà (issue #644).
window.addEventListener('DOMContentLoaded', function restaurerProjet() {
  const select = document.getElementById('projet');
  const persistance = window.Bridge && window.Bridge.persistance;
  const dernier = persistance ? persistance.lireTexte(persistance.CLES.projetActif) : null;
  if (dernier && [...select.options].some(o => o.value === dernier)) {
    select.value = dernier;
  }
  onProjetChange();
});
setInterval(verifierStatut, 5000);

// ─── Onglet « Résultats inbox » : SUPPRIMÉ (issue #639) ────────────────────
// L'ancien polling /issues-inbox/etat (badge d'alerte + tableau des fichiers
// rejetés + historique) a quitté app.js : le badge d'alerte et la
// reconstruction des lignes rouges des fichiers rejetés vivent désormais dans
// static/js/resultats.js (polling continu identique, 7s), l'historique du
// watcher spool dans le panneau latéral (static/js/panneau_lateral.js).

// ─── Indicateur de rate limit GitHub GraphQL (issue #607) ─────────────────
// Pilule compacte du bandeau supérieur, TOUJOURS visible quel que soit
// l'onglet actif — polling global indépendant des onglets, même cadence
// (30s) que le monitoring infrastructure de la sidebar Résultats (voir
// rendrePanneauLateralMonitoring). /rate-limit exécute gh api rate_limit
// côté serveur, qui ne consomme NI le quota core NI le quota graphql
// (vérifié empiriquement, issue #263) : ce polling ne peut donc pas
// lui-même épuiser le quota qu'il surveille.
async function rafraichirRateLimit() {
  const el = document.getElementById('rate-limit-widget');
  if (!el) return;
  try {
    const rep = await fetch('/rate-limit');
    const data = await rep.json();
    if (!data.ok) {
      el.textContent = '⚡ ? / 5000';
      el.className = 'rate-limit rl-gris';
      el.title = data.erreur || 'Rate limit GitHub indisponible';
      return;
    }
    // Seuils issue #607 : vert < 70% utilisé, orange 70-90%, rouge > 90%
    // (risque immédiat de « Aucune issue à afficher » sans explication).
    const pct = data.limit ? (data.used / data.limit) * 100 : 0;
    const classe = pct > 90 ? 'rl-rouge' : (pct >= 70 ? 'rl-orange' : 'rl-vert');
    const heureReset = new Date(data.reset * 1000)
      .toLocaleTimeString('fr-FR', {hour: '2-digit', minute: '2-digit'});
    el.textContent = '⚡ ' + data.used + ' / ' + data.limit + ' · reset ' + heureReset;
    el.className = 'rate-limit ' + classe;
    el.title = data.remaining + ' requêtes GraphQL restantes';
  } catch(e) {
    // Best-effort, silencieux : état dégradé plutôt qu'un widget qui disparaît.
    el.textContent = '⚡ ? / 5000';
    el.className = 'rate-limit rl-gris';
  }
}
rafraichirRateLimit();
setInterval(rafraichirRateLimit, 30000);

// ─── Bandeau global « écriture directe dans REP_TRAVAIL » (issue #609) ─────
// Visible sur TOUS les onglets, même principe que le bandeau éval Windows
// (#454) et l'alarme inbox (#483) ci-dessus. Depuis l'issue #611, ce bandeau
// ne signale plus qu'un cas anormal — voir app.watchers.repli_rep_travail :
// toute tâche mode_write obtient d'abord un worktree dédié (tentatives
// -bis/-ter incluses), donc ce n'est plus que le repli en tout dernier
// recours après échec des 3 tentatives (issue #589), aussi signalé
// activement côté watcher (notify-send). DISTINCT de l'incident
// relecture_bridge #73 (diagnostic confirmé le 24/09/2026) : #73 tournait
// dans son propre worktree quand un redémarrage du watcher (systemctl --user
// restart, qui tue tout le cgroup) l'a fait reprendre comme premier slot
// directement dans REP_TRAVAIL — l'ancien comportement du premier slot,
// supprimé depuis par #611, pas ce repli #589. Le dossier principal du
// projet est alors en cours d'écriture et ne doit PAS être touché (merge,
// push) avant la fin.
// Mutualisé avec le monitoring du panneau latéral Infrastructure (issue #628,
// pont socle→ancien, voir socle/pont.js) : au lieu de son propre fetch
// /watchers, ce bandeau s'abonne à store.watchers, alimenté par l'UNIQUE
// lecture périodique de /watchers de static/js/panneau_lateral.js
// (rafraichirWatchersPartages, même cadence 30s qu'avant). Affichage inchangé.
function rafraichirReplisRepTravail(watchersMap) {
  const bandeau = document.getElementById('bandeau-repli-rep-travail');
  if (!bandeau) return;
  const enRepli = Object.values(watchersMap || {})
    .filter(w => w.repli_rep_travail).map(w => w.nom);
  if (enRepli.length) {
    bandeau.textContent = '⚠️ Tâche mode_write en cours directement dans REP_TRAVAIL '
      + '(hors worktree isolé) pour : ' + enRepli.join(', ')
      + ' — ne pas merger/pousser le dossier principal avant la fin.';
    bandeau.style.display = 'block';
  } else {
    bandeau.style.display = 'none';
  }
}
// window.Bridge n'est publié qu'après l'exécution du module (voir
// scripts.html) : DOMContentLoaded, qui n'est déclenché qu'une fois TOUS les
// scripts différés/modules exécutés, garantit que window.Bridge.store existe
// déjà au moment de cet abonnement.
window.addEventListener('DOMContentLoaded', function() {
  if (window.Bridge && window.Bridge.store) {
    window.Bridge.store.abonnerCle('watchers', rafraichirReplisRepTravail);
    // Badge du filtre projet (issue #945) : se met à jour dès que
    // panneau_lateral.js (evaluerAlertesWatchers) réécrit store.alertesWatchers
    // — y compris quand le panneau Infrastructure est fermé (la lecture
    // /watchers qui l'alimente tourne en continu, voir panneau_lateral.js).
    window.Bridge.store.abonnerCle('alertesWatchers', majAlertesBadgesProjets);
  }
});

// ─── Canal SSE de début/fin d'issue (issues #350, #515, refonte #627) ──────
// Le canal /stream (debut_issue / fin_issue / creation_issue) est désormais
// ouvert et géré par static/js/resultats.js (via la brique sse), au chargement
// de la page, en permanence — indépendamment de l'onglet actif, comme avant.
// L'ancien demarrerStreamFinIssue() d'app.js a été retiré pour garantir une
// UNIQUE connexion /stream (jamais deux). Le traitement des événements y est
// CIBLÉ sur le projet+issue concernés et alimente le store, source de vérité.

// ─── Cycle de vie : onglet ↔ serveur ──────────────────────────────────────
// Deux liens : (1) heartbeat navigateur → serveur, qui laisse le serveur se
// couper tout seul quand l'onglet est fermé ; (2) canal SSE serveur → onglet,
// qui affiche un overlay quand le serveur s'arrête (Ctrl+C ou coupure brutale).
let sourceEvents     = null;
let timerErreurArret = null;
// Horodatage du passage de l'onglet en arrière-plan (issue #705), ou null
// tant qu'il est au premier plan — voir le gestionnaire visibilitychange.
let momentMasquageOnglet = null;

function afficherOverlayArret() {
  const ov = document.getElementById('overlay-arret');
  if (ov) ov.classList.add('actif');
}

// Bandeau rouge « connexion perdue » (issue #917 point 8) — DISTINCT de
// l'overlay bloquant ci-dessus (réservé à l'arrêt VOLONTAIRE du serveur,
// événement « shutdown » explicite, inchangé) et du voile gris de veille
// (static/js/veille.js) : signale une coupure brutale (serveur tué sans
// signal, détectée par sourceEvents.onerror ci-dessous) sans bloquer
// l'interface ni exiger de rechargement — disparaît automatiquement à la
// reprise (sourceEvents.onopen).
function afficherBandeauConnexionPerdue() {
  const b = document.getElementById('bandeau-connexion-perdue');
  if (b) b.style.display = 'block';
}
function masquerBandeauConnexionPerdue() {
  const b = document.getElementById('bandeau-connexion-perdue');
  if (b) b.style.display = 'none';
}

// Heartbeat périodique : signale au serveur que l'onglet est toujours ouvert.
function envoyerHeartbeat() {
  fetch('/heartbeat', {method: 'POST'}).catch(() => {});
}

// Avant tout déchargement (F5, Ctrl+R, navigation, fermeture), on pose un
// drapeau : au chargement suivant, sa présence révèle un simple rechargement.
window.addEventListener('beforeunload', function() {
  try { sessionStorage.setItem('_refresh', '1'); } catch(e) {}
});

function demarrerCycleVie() {
  // Distinction refresh / fermeture : si le drapeau est présent, c'était un
  // rechargement — on le retire et on reprend normalement. S'il est absent,
  // c'était une vraie fermeture (mais alors le serveur est déjà coupé : la
  // connexion SSE tombée — et le heartbeat interrompu — l'ont fait s'arrêter,
  // donc ce code ne s'exécute pas).
  try {
    if (sessionStorage.getItem('_refresh')) sessionStorage.removeItem('_refresh');
  } catch(e) {}

  envoyerHeartbeat();
  setInterval(envoyerHeartbeat, 5000);

  // Résistance au throttling (issue #157) : les navigateurs ralentissent
  // fortement le setInterval des onglets en arrière-plan, ce qui pouvait faire
  // croire au serveur que l'onglet était fermé. Au retour au premier plan, on
  // force un heartbeat immédiat. La détection de vraie fermeture repose surtout
  // sur la connexion SSE /events (non throttlée), ceci n'est qu'un renfort.
  //
  // Resynchronisation Résultats (issue #705) : un masquage prolongé peut faire
  // manquer un événement /stream (creation_issue notamment), laissant la liste
  // périmée jusqu'au ↻ manuel. Si l'onglet est resté masqué plus que le seuil
  // (voir resultats.js::fautResynchroniserApresMasquage), on déclenche le même
  // rafraîchissement que le bouton ↻ au retour. Comportement inchangé tant que
  // l'utilisateur reste sur la page.
  document.addEventListener('visibilitychange', function() {
    if (document.hidden) {
      momentMasquageOnglet = Date.now();
      return;
    }
    envoyerHeartbeat();
    const dureeMasqueeMs = momentMasquageOnglet !== null ? Date.now() - momentMasquageOnglet : 0;
    momentMasquageOnglet = null;
    const resync = window.Bridge && window.Bridge.resultats
      && window.Bridge.resultats.fautResynchroniserApresMasquage
      && window.Bridge.resultats.fautResynchroniserApresMasquage(dureeMasqueeMs);
    if (resync) resynchroniserResultatsAuRetour();
  });

  // Canal serveur → onglet.
  sourceEvents = new EventSource('/events');

  // Arrêt propre du serveur (Ctrl+C) : event « shutdown » explicite.
  sourceEvents.addEventListener('shutdown', function() {
    if (timerErreurArret) { clearTimeout(timerErreurArret); timerErreurArret = null; }
    sourceEvents.close();
    afficherOverlayArret();
  });

  // Connexion (r)établie : annule une éventuelle alerte en attente ET masque
  // le bandeau rouge si une coupure brutale l'avait affiché (issue #917
  // point 8 : « disparaît à la reprise »).
  sourceEvents.onopen = function() {
    if (timerErreurArret) { clearTimeout(timerErreurArret); timerErreurArret = null; }
    masquerBandeauConnexionPerdue();
  };

  // Coupure brutale (serveur tué sans signal) : la connexion SSE tombe en
  // erreur. Délai de 3 s avant le bandeau pour ne pas réagir à un
  // micro-freeze ; si la connexion se rétablit entre-temps, onopen l'annule.
  // Issue #917 point 8 : affiche désormais le bandeau rouge NON BLOQUANT
  // (auto-récupérable), plutôt que l'overlay bloquant — réservé, lui, à
  // l'arrêt volontaire explicite (événement « shutdown » ci-dessus, inchangé).
  sourceEvents.onerror = function() {
    if (timerErreurArret) return;
    timerErreurArret = setTimeout(function() {
      timerErreurArret = null;
      afficherBandeauConnexionPerdue();
    }, 3000);
  };
}
demarrerCycleVie();

// Arrêt volontaire depuis l'onglet : window.close() est autorisé par le
// navigateur car déclenché par une action utilisateur (contrairement à Ctrl+C
// côté serveur, qui ne peut que déclencher l'overlay via /events). On prévient
// le serveur (/quitter pose arret_demande puis os._exit après 2 s) et on ferme.
async function quitter() {
  if (!confirm('Arrêter new_issue.py et fermer l\'onglet ?')) return;
  await fetch('/quitter', {method: 'POST'});
  window.close();
}

// ─── Mémorisation de notif_pc (issue #93) + viderFormulaire : voir creation.js
// (sortis d'app.js à l'issue #652, refonte web §6.7).

// ─── Nouveau projet (issue #99) ───────────────────────────────────────────
// Modal reproduisant fidèlement les étapes de nouveau_projet.py, exécutées
// côté serveur par app/nouveau_projet.py (qui réutilise le script CLI sans le
// dupliquer). Les défauts (dépôt, répertoire) sont pré-remplis mais restent
// modifiables ; un champ touché à la main n'est plus écrasé par l'auto-remplissage.

let npDepotEdite = false, npRepEdite = false, npPerimetreEdite = false;
let npTimerVerif = null;
// Numéro incrémenté à chaque appel de npVerifier (issue #882) : une réponse
// qui revient alors qu'un appel plus récent a déjà été lancé (nom/dépôt modifié
// pendant que la requête précédente était encore en l'air) ne porte plus sur
// la valeur actuelle des champs — elle est identifiée par ce numéro et
// ignorée silencieusement (voir npVerifier) plutôt que d'écraser ou de
// survivre à côté de l'affichage du nom réellement en cours.
let npVerifNumero = 0;
// Couleur d'accent choisie dans le modal (hex #RRGGBB). '' tant qu'aucune
// pastille n'est rendue ou si la palette est épuisée (issue #121).
let npCouleurChoisie = '';

function ouvrirNouveauProjet() {
  ['np-nom', 'np-depot', 'np-rep', 'np-perimetre'].forEach(id =>
    document.getElementById(id).value = '');
  document.getElementById('np-creer-depot').checked = true;
  document.getElementById('np-creer-depot-ligne').style.display = 'none';
  // Visibilité par défaut du dépôt à créer (issue #879) : suit
  // window.DEPOT_PUBLIC_PAR_DEFAUT (fragments/scripts.html, depuis
  // identite.depot_public_par_defaut() — COPIE_NON_PROPRIETAIRE /
  // DEPOT_PRIVE_PAR_DEFAUT de identite_locale.conf), jamais un `true` codé
  // en dur qui ignorerait ces réglages.
  document.getElementById('np-public').checked = window.DEPOT_PUBLIC_PAR_DEFAUT !== false;
  document.getElementById('np-public-ligne').style.display = 'none';
  document.getElementById('np-avertissement-prive').style.display = 'none';
  document.getElementById('np-nom-msg').textContent = '';
  document.getElementById('np-depot-msg').textContent = '';
  document.getElementById('np-rep-msg').textContent = '';
  document.getElementById('np-compte-rendu').style.display = 'none';
  document.getElementById('np-message').style.display = 'none';
  document.getElementById('np-rappel-git').style.display = 'none';
  document.getElementById('np-rappel-installer').style.display = 'none';
  document.getElementById('np-rappel-projet').style.display = 'none';
  // Case « Projet CCW » (issue #559, ordre corrigé par #560) : toujours
  // décochée à l'ouverture, tokens jamais pré-remplis d'une session à
  // l'autre. Le bloc étape 2 (#np-ccw-post-bloc) est masqué tant que le
  // projet n'a pas été (re)créé avec succès dans CETTE ouverture du modal.
  document.getElementById('np-ccw').checked = false;
  document.getElementById('np-ccw-bloc').style.display = 'none';
  document.getElementById('np-ccw-gh-token').value = '';
  document.getElementById('np-ccw-oauth-token').value = '';
  document.getElementById('np-ccw-msg').textContent = '';
  document.getElementById('np-ccw-cle-etat').textContent = '';
  document.getElementById('np-ccw-post-bloc').style.display = 'none';
  document.getElementById('np-ccw-post-msg').textContent = '';
  document.getElementById('np-rappel-ccw').style.display = 'none';
  const btn = document.getElementById('np-creer');
  btn.disabled = false; btn.textContent = 'Créer le projet';
  document.getElementById('np-fermer').textContent = 'Fermer';
  npDepotEdite = npRepEdite = npPerimetreEdite = false;
  npChargerCouleurs();
  document.getElementById('modal-nouveau-projet').classList.add('actif');
  document.getElementById('np-nom').focus();
}

function fermerNouveauProjet() {
  document.getElementById('modal-nouveau-projet').classList.remove('actif');
}

// Charge les couleurs de la palette encore libres (couleurs déjà attribuées à
// un projet existant exclues côté serveur) et rend une pastille par couleur.
// Appelée à l'ouverture du modal ; le nom n'a pas d'incidence sur la liste, on
// interroge donc /verifier avec un nom vide (qui renvoie couleurs_disponibles
// dans tous les cas).
async function npChargerCouleurs() {
  const cont = document.getElementById('np-couleurs');
  cont.innerHTML = 'Chargement…';
  npCouleurChoisie = '';
  let r;
  try {
    r = await (await fetch('/nouveau-projet/verifier?nom=')).json();
  } catch (e) {
    cont.textContent = 'Couleurs indisponibles (erreur réseau) — attribution automatique.';
    return;
  }
  npRendreCouleurs(r.couleurs_disponibles || []);
}

// Rend les pastilles cliquables et pré-sélectionne la première disponible.
function npRendreCouleurs(couleurs) {
  const cont = document.getElementById('np-couleurs');
  cont.innerHTML = '';
  if (!couleurs.length) {
    cont.textContent = 'Palette épuisée — couleur attribuée automatiquement.';
    npCouleurChoisie = '';
    return;
  }
  couleurs.forEach((c, i) => {
    const p = document.createElement('button');
    p.type = 'button';
    p.className = 'np-pastille' + (i === 0 ? ' choisie' : '');
    p.style.background = c;
    p.title = c;
    p.dataset.couleur = c;
    p.onclick = () => npChoisirCouleur(c);
    cont.appendChild(p);
  });
  npCouleurChoisie = couleurs[0];
}

// Sélectionne une pastille (couleur choisie pour le nouveau projet).
function npChoisirCouleur(c) {
  npCouleurChoisie = c;
  document.querySelectorAll('#np-couleurs .np-pastille').forEach(p =>
    p.classList.toggle('choisie', p.dataset.couleur === c));
}

// Saisie du nom : débounce puis vérification serveur (validité, .conf déjà pris,
// existence du dépôt) et pré-remplissage des champs par défaut non encore édités.
function npNomChange() {
  clearTimeout(npTimerVerif);
  npTimerVerif = setTimeout(npVerifier, 350);
}

// Changement manuel du dépôt : vérifie immédiatement son existence sur GitHub.
async function npVerifierDepot() {
  clearTimeout(npTimerVerif);
  await npVerifier();
}

async function npVerifier() {
  // Casse telle que tapée transmise AU SERVEUR sans la forcer en minuscules
  // (issue #738) : depot_defaut/rep_defaut côté serveur en ont besoin pour
  // proposer AnnuaireToken plutôt qu'Annuairetoken. r.nom (renvoyé par le
  // serveur, toujours en minuscules) sert ensuite pour les messages portant
  // sur la clé interne (ex. configs/<nom>.conf).
  //
  // Numéro de CETTE vérification (issue #882) : tout appel de npVerifier,
  // qu'il vienne du débounce sur le nom ou du onchange sur le dépôt,
  // incrémente npVerifNumero — AVANT même de lire les champs, pour
  // invalider immédiatement toute requête encore en vol lancée par un appel
  // précédent. Comparé à npVerifNumero après l'attente réseau : s'il a
  // changé, une vérification plus récente a déjà été lancée pendant cette
  // attente, la réponse ne porte plus sur la valeur actuelle des champs —
  // ignorée silencieusement (pas d'affichage, pas de pré-remplissage).
  const numero = ++npVerifNumero;
  const nomSaisi  = document.getElementById('np-nom').value.trim();
  const depotSaisi = document.getElementById('np-depot').value.trim();
  const nomMsg    = document.getElementById('np-nom-msg');
  const ligneCreer = document.getElementById('np-creer-depot-ligne');
  if (!nomSaisi) {
    nomMsg.textContent = '';
    document.getElementById('np-depot-msg').textContent = '';
    document.getElementById('np-rep-msg').textContent = '';
    ligneCreer.style.display = 'none';
    document.getElementById('np-public-ligne').style.display = 'none';
    document.getElementById('np-avertissement-prive').style.display = 'none';
    return;
  }
  // Rien n'est affiché tant que CETTE vérification n'est pas arrivée : évite
  // qu'un message portant sur un nom intermédiaire (ex. « …/Bridge » tapé
  // avant « …/Bridgebc ») reste visible pendant que la frappe continue.
  nomMsg.textContent = '';
  document.getElementById('np-depot-msg').textContent = '';
  let r;
  try {
    const url = '/nouveau-projet/verifier?nom=' + encodeURIComponent(nomSaisi)
              + (depotSaisi ? '&depot=' + encodeURIComponent(depotSaisi) : '');
    r = await (await fetch(url)).json();
  } catch (e) {
    if (numero !== npVerifNumero) return; // supplantée pendant la requête : ignorer même l'erreur réseau
    nomMsg.textContent = 'Erreur réseau : ' + e.message;
    nomMsg.style.color = '#a32d2d';
    return;
  }
  if (numero !== npVerifNumero) return; // réponse en retard sur un nom qui n'est plus celui du champ (issue #882)

  if (!r.nom_valide) {
    nomMsg.textContent = '⚠ Format invalide (minuscules, chiffres, underscore ; commence par une lettre).';
    nomMsg.style.color = '#a32d2d';
  } else if (r.conf_existe) {
    nomMsg.textContent = '⚠ configs/' + r.nom + '.conf existe déjà — choisir un autre nom.';
    nomMsg.style.color = '#a32d2d';
  } else {
    nomMsg.textContent = '✓ Nom disponible.';
    nomMsg.style.color = '#2e7d32';
  }

  // Pré-remplissage : uniquement les champs que l'utilisateur n'a pas touchés.
  const repMsg = document.getElementById('np-rep-msg');
  if (r.nom_valide) {
    if (!npDepotEdite && r.depot_defaut) document.getElementById('np-depot').value = r.depot_defaut;
    if (!npRepEdite   && r.rep_defaut)   document.getElementById('np-rep').value   = r.rep_defaut;
    if (r.rep_casse_differente) {
      repMsg.textContent = '⚠ Un dossier ' + r.rep_casse_differente
                          + ' existe déjà avec une casse différente — vérifier '
                          + "qu'il ne s'agit pas d'un doublon.";
      repMsg.style.color = '#8a6d00';
    } else {
      repMsg.textContent = '';
    }
  } else {
    repMsg.textContent = '';
  }

  npAfficherEtatDepot(r);
}

// Affiche l'état du dépôt vérifié : existant → installation (pas de recréation),
// absent → propose la case « créer le dépôt ».
function npAfficherEtatDepot(r) {
  const depotMsg   = document.getElementById('np-depot-msg');
  const ligneCreer = document.getElementById('np-creer-depot-ligne');
  const lignePublic = document.getElementById('np-public-ligne');
  if (!r.nom_valide || !r.depot) {
    depotMsg.textContent = '';
    ligneCreer.style.display = 'none';
    lignePublic.style.display = 'none';
    document.getElementById('np-avertissement-prive').style.display = 'none';
    return;
  }
  if (r.depot_existe) {
    depotMsg.textContent = '✓ ' + r.depot + ' existe déjà → installation dessus (pas de recréation).';
    depotMsg.style.color = '#2e7d32';
    ligneCreer.style.display = 'none';
    lignePublic.style.display = 'none';
    document.getElementById('np-avertissement-prive').style.display = 'none';
  } else {
    depotMsg.textContent = 'ℹ ' + r.depot + " n'existe pas encore.";
    depotMsg.style.color = '#8a6d00';
    ligneCreer.style.display = 'block';
    lignePublic.style.display = 'block';
    npMajAvertissementPrive();
  }
}

// Affiche le rappel GH_TOKEN sous la case publique/privée : visible
// uniquement quand un dépôt privé est choisi (case décochée) — issue #529 —
// ET que GH_TOKEN/GITHUB_TOKEN est effectivement présent dans l'environnement
// du processus de l'interface (window.GH_TOKEN_ENV_PRESENT, depuis
// identite.token_github_env_present() côté serveur, fragments/scripts.html) —
// issue #882. Sans l'une de ces deux variables, `gh` utilise son propre
// jeton de trousseau (`gh auth login`) : cet avertissement, pensé pour un
// jeton fine-grained scopé étroitement, ne le concerne pas dans ce cas.
// En cas de doute (réglage absent/indéterminé, valeur ni true ni false) on
// GARDE l'avertissement — seule une valeur explicitement `false` le masque,
// comportement inchangé là où il est justifié (installation d'Alain).
function npMajAvertissementPrive() {
  const prive = !document.getElementById('np-public').checked;
  document.getElementById('np-avertissement-prive').style.display =
    (prive && window.GH_TOKEN_ENV_PRESENT !== false) ? 'block' : 'none';
}

function npMsg(texte, type) {
  const el = document.getElementById('np-message');
  el.textContent = texte;
  el.className = 'message ' + type;
  el.style.display = 'block';
}

// Case « Projet CCW » (issue #559, 3/3 ; ordre corrigé par #560) :
// affiche/masque le bloc d'information « avant création » (PAS de champs
// tokens à ce stade — le dépôt n'existe pas encore) et vérifie l'état du
// cache local de la clé publique de bootstrap.
function npCcwToggle() {
  const actif = document.getElementById('np-ccw').checked;
  document.getElementById('np-ccw-bloc').style.display = actif ? 'block' : 'none';
  if (actif) npCcwChargerEtatCle();
}

async function npCcwChargerEtatCle() {
  const etat = document.getElementById('np-ccw-cle-etat');
  etat.textContent = 'Vérification de la clé publique de bootstrap…';
  etat.style.color = '#555';
  let r;
  try {
    r = await (await fetch('/projet-ccw/cle-publique/etat')).json();
  } catch (e) {
    etat.textContent = '⚠ Impossible de vérifier la clé publique (erreur réseau).';
    etat.style.color = '#a32d2d';
    return;
  }
  if (r.presente) {
    etat.textContent = '✓ Clé publique en cache (rafraîchie le ' + r.derniere_maj + ').';
    etat.style.color = '#2e7d32';
  } else {
    etat.textContent = '⚠ Aucune clé publique en cache — cliquez « Rafraîchir la clé » '
                      + 'ci-dessous avant de soumettre (CCW doit être allumé et joignable en SSH).';
    etat.style.color = '#a32d2d';
  }
}

// Rafraîchissement MANUEL du cache local (SSH vers CCW) — jamais déclenché
// automatiquement à la soumission (voir décision documentée dans
// app/projet_ccw.py) : à utiliser après une (première génération ou)
// rotation de la paire de clés côté CCW.
async function npCcwRafraichirCle(btn) {
  const avant = btn.textContent;
  btn.disabled = true; btn.textContent = 'Récupération…';
  const msg = document.getElementById('np-ccw-msg');
  msg.textContent = '';
  let r;
  try {
    const rep = await fetch('/projet-ccw/rafraichir-cle', {method: 'POST'});
    r = await rep.json();
  } catch (e) {
    btn.disabled = false; btn.textContent = avant;
    msg.textContent = 'Erreur réseau : ' + e.message;
    msg.style.color = '#a32d2d';
    return;
  }
  btn.disabled = false; btn.textContent = avant;
  if (r.succes) {
    msg.textContent = '✓ ' + (r.message || 'Clé rafraîchie.');
    msg.style.color = '#2e7d32';
    npCcwChargerEtatCle();
  } else {
    msg.textContent = '❌ ' + (r.erreur || 'Échec.');
    msg.style.color = '#a32d2d';
  }
}

// Chiffrement + génération des 2 issues croisées — appelé UNIQUEMENT par un
// clic explicite sur « Finaliser le bootstrap CCW » (npCcwFinaliser), donc
// forcément après le succès de la création du dépôt (issue #560 : impossible
// de scoper un token fine-grained sur un dépôt qui n'existe pas encore).
// Échec ici n'annule pas la création du projet CCL déjà faite : affiché dans
// un encart séparé, le projet reste utilisable normalement côté CCL. Renvoie
// true/false pour que l'appelant sache s'il doit permettre une nouvelle
// tentative (bloc de saisie laissé visible) ou non.
async function npCcwBootstrap(nom, depot, ghToken, oauthToken) {
  const box = document.getElementById('np-rappel-ccw');
  box.innerHTML = '<div class="titre">⏳ Projet CCW — génération des 2 issues…</div>';
  box.style.display = 'block';
  let r;
  try {
    const rep = await fetch('/projet-ccw/bootstrap', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({nom, depot, gh_token: ghToken, oauth_token: oauthToken}),
    });
    r = await rep.json();
  } catch (e) {
    box.innerHTML = '<div class="titre">❌ Projet CCW — erreur réseau</div><div>'
                   + escapeHtml(e.message) + '</div>';
    return false;
  }
  if (r.succes) {
    box.innerHTML =
      '<div class="titre">✅ Projet CCW — 2 issues créées</div>'
      + '<div>Issue CCL (réinstallation) : <a href="' + escapeHtml(r.issue_ccl_url) + '" target="_blank">#'
      + r.issue_ccl_numero + '</a></div>'
      + '<div>Issue CCW (création du service) : <a href="' + escapeHtml(r.issue_ccw_url) + '" target="_blank">#'
      + r.issue_ccw_numero + '</a></div>'
      + '<div style="margin-top:6px">Si CCW est éteint, l\'issue CCW attend simplement dans la '
      + 'file — aucune action supplémentaire nécessaire.</div>';
    return true;
  }
  let html = '<div class="titre">❌ Projet CCW — échec</div><div>' + escapeHtml(r.erreur || 'Erreur inconnue.') + '</div>';
  if (r.issue_ccl_numero) {
    html += '<div>Issue CCL déjà créée : <a href="' + escapeHtml(r.issue_ccl_url) + '" target="_blank">#'
          + r.issue_ccl_numero + '</a></div>';
  }
  box.innerHTML = html;
  return false;
}

// Étape 2 (issue #560) : révèle le bloc de finalisation CCW une fois le
// dépôt réellement créé (res.depot connu), avec son nom injecté dans les
// instructions — c'est SEULEMENT à partir d'ici que l'utilisateur peut créer
// un token fine-grained valide (scopé sur un dépôt qui existe). Masque le
// bloc « avant création » pour éviter toute confusion sur l'étape en cours.
function npCcwAfficherPostBloc(nom, depot) {
  document.getElementById('np-ccw-bloc').style.display = 'none';
  document.getElementById('np-ccw-post-depot').textContent = depot;
  document.getElementById('np-ccw-post-depot-2').textContent = depot;
  document.getElementById('np-ccw-gh-token').value = '';
  document.getElementById('np-ccw-oauth-token').value = '';
  document.getElementById('np-ccw-post-msg').textContent = '';
  const post = document.getElementById('np-ccw-post-bloc');
  post.dataset.nom = nom;
  post.dataset.depot = depot;
  post.style.display = 'block';
}

// Clic sur « Finaliser le bootstrap CCW » (étape 2, issue #560) : lit les 2
// tokens saisis MAINTENANT (dépôt déjà créé, donc scopables) et déclenche
// npCcwBootstrap. Le bloc de saisie reste affiché en cas d'échec (nouvelle
// tentative possible sans recréer le projet) et se masque au succès.
async function npCcwFinaliser() {
  const post  = document.getElementById('np-ccw-post-bloc');
  const gh    = document.getElementById('np-ccw-gh-token').value;
  const oauth = document.getElementById('np-ccw-oauth-token').value;
  const msg   = document.getElementById('np-ccw-post-msg');
  if (!gh || !oauth) {
    msg.textContent = 'Les deux tokens (GH_TOKEN, CLAUDE_CODE_OAUTH_TOKEN) sont requis.';
    msg.style.color = '#a32d2d';
    return;
  }
  const btn = document.getElementById('np-ccw-btn-finaliser');
  btn.disabled = true; btn.textContent = 'Finalisation…';
  const ok = await npCcwBootstrap(post.dataset.nom, post.dataset.depot, gh, oauth);
  btn.disabled = false; btn.textContent = 'Finaliser le bootstrap CCW';
  if (ok) post.style.display = 'none';
}

async function soumettreNouveauProjet() {
  const nom = document.getElementById('np-nom').value.trim().toLowerCase();
  const cr  = document.getElementById('np-compte-rendu');
  document.getElementById('np-message').style.display = 'none';
  cr.style.display = 'none';
  document.getElementById('np-rappel-git').style.display = 'none';
  document.getElementById('np-rappel-installer').style.display = 'none';
  document.getElementById('np-rappel-projet').style.display = 'none';
  document.getElementById('np-ccw-post-bloc').style.display = 'none';
  document.getElementById('np-rappel-ccw').style.display = 'none';
  if (!nom) { npMsg('Un nom de projet est requis.', 'erreur'); return; }

  // Case « Projet CCW » (issue #559, ordre corrigé par #560) : rien n'est
  // exigé ICI, à la création — les 2 tokens ne sont PLUS demandés à ce
  // stade (le dépôt n'existe pas encore, un token fine-grained ne peut pas
  // y être scopé) : ils ne seront saisis qu'à l'étape 2, une fois le dépôt
  // réellement créé (npCcwAfficherPostBloc).
  const ccwActif = document.getElementById('np-ccw').checked;

  const btn = document.getElementById('np-creer');
  const avant = btn.textContent;
  btn.disabled = true; btn.textContent = 'Création…';

  const data = {
    nom,
    depot:     document.getElementById('np-depot').value.trim(),
    rep:       document.getElementById('np-rep').value.trim(),
    perimetre: document.getElementById('np-perimetre').value.trim(),
    couleur:   npCouleurChoisie,
    creer_depot_si_absent: document.getElementById('np-creer-depot').checked,
    public: document.getElementById('np-public').checked,
  };

  let res;
  try {
    const rep = await fetch('/nouveau-projet', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify(data),
    });
    res = await rep.json();
  } catch (e) {
    btn.disabled = false; btn.textContent = avant;
    npMsg('Erreur réseau : ' + e.message, 'erreur');
    return;
  }
  btn.textContent = avant;

  // Compte-rendu par étape (succès/échec), cohérent avec le script CLI.
  if (res.etapes && res.etapes.length) {
    cr.innerHTML = res.etapes.map(e =>
      (e.ok ? '✓ ' : '❌ ') + '<b>' + escapeHtml(e.etape) + '</b> — ' + escapeHtml(e.detail || '')
    ).join('<br>');
    cr.style.display = 'block';
  }

  if (res.succes) {
    npMsg('✅ Projet « ' + res.nom + ' » créé'
          + (res.depot_existait ? ' (installé sur dépôt existant)' : '') + '.', 'succes');
    // Enregistre la couleur persistée pour ce projet afin que les onglets déjà
    // chargés (Résultats, accent du bandeau) l'utilisent sans recharger la page.
    if (res.couleur) {
      window.COULEURS_PERSISTEES = window.COULEURS_PERSISTEES || {};
      window.COULEURS_PERSISTEES[res.nom] = res.couleur;
    }
    ajouterProjetAuSelecteur(res.nom, res.depot);
    // Depuis l'issue #645, BRIDGE_AGENT_DOC.md (§2) est committé ET poussé
    // AUTOMATIQUEMENT par creer_projet() (côté serveur) — l'étape « Commit
    // doc Bridge_Agent » du compte-rendu ci-dessus en rend déjà compte. Cet
    // encart ne s'affiche donc plus que si ce commit/push automatique a
    // échoué (doc_commit_statut ≠ "ok"/"rien_a_faire") : sinon rien à faire.
    afficherRappelGit(res.nom, res.doc_commit_statut, res.doc_commit_commande_manuelle);
    // Rappel du hook de relecture Relecture_Bridge (issue #578) : un nouveau
    // projet n'est détecté par installer.sh qu'au prochain lancement manuel
    // (celui-ci lit la liste des projets depuis BRIDGE_AGENT_DOC.md §2,
    // #571) — rien ne le rappelait spontanément, facile à oublier. Affiché
    // SEULEMENT si l'outil est effectivement présent sur cette machine
    // (res.relecture_disponible, détecté côté serveur par
    // identite.relecture_disponible()) : cet outil appartient à la
    // configuration d'Alain, absent sur la machine d'un tiers (issue #870).
    if (res.relecture_disponible) {
      afficherRappelInstaller();
    } else {
      document.getElementById('np-rappel-installer').style.display = 'none';
    }
    // Rappels propres au PROJET créé (dépôt distinct de Bridge_Agent) : issue
    // #257 — sans eux l'encart ci-dessus, seul affiché jusque-là, laissait
    // croire à tort que rien d'autre n'était à faire.
    afficherRappelProjet(res);
    // Case « Projet CCW » (issue #559, ordre corrigé par #560) : le dépôt
    // (res.depot) vient d'être créé avec succès — c'est SEULEMENT
    // maintenant qu'un token fine-grained peut être scopé dessus. On révèle
    // donc le bloc de finalisation (étape 2) au lieu d'appeler
    // /projet-ccw/bootstrap directement ; l'appel réel n'a lieu qu'au clic
    // sur « Finaliser le bootstrap CCW » (npCcwFinaliser).
    if (ccwActif) {
      npCcwAfficherPostBloc(res.nom, res.depot);
    }
    // Création réussie : on verrouille « Créer » (évite un double envoi) et on
    // renomme « Fermer » en « Terminé ».
    btn.disabled = true;
    document.getElementById('np-fermer').textContent = 'Terminé';
  } else {
    btn.disabled = false;
    npMsg('❌ ' + (res.erreur || 'Échec de la création.'), 'erreur');
  }
}

// Affiche l'encart de rappel git après une création réussie, SEULEMENT si le
// commit/push automatique de BRIDGE_AGENT_DOC.md (creer_projet(), issue #645)
// n'a pas pleinement réussi — sinon (statutDoc "ok" ou "rien_a_faire") rien à
// faire, l'encart reste masqué. `commandeManuelle` vient telle quelle du
// serveur (doc_commit_commande_manuelle), déjà adaptée au cas (push seul si
// le commit local a réussi, séquence complète sinon). Un clic sur le <pre>
// sélectionne tout le bloc pour un copier-coller immédiat. Pas de
// persistance : l'encart n'a de sens que pour la création qui vient d'avoir
// lieu et disparaît à la prochaine ouverture du modal (issue #118).
// "non_applicable" (copie non-propriétaire, COPIE_NON_PROPRIETAIRE, issue
// #870) : aucun commit n'est JAMAIS tenté sur BRIDGE_AGENT_DOC.md dans ce
// cas — l'étape « Documentation » du compte-rendu ci-dessus l'annonce déjà
// clairement, ce n'est pas un échec et cet encart n'a pas lieu d'être.
function afficherRappelGit(nom, statutDoc, commandeManuelle) {
  const box = document.getElementById('np-rappel-git');
  if (statutDoc === 'ok' || statutDoc === 'rien_a_faire' || statutDoc === 'non_applicable') {
    box.style.display = 'none';
    return;
  }
  const cmds = commandeManuelle || ('cd ~/Bridge_Agent\n'
             + 'git add BRIDGE_AGENT_DOC.md\n'
             + 'git commit -m "Ajout du projet ' + nom + ' (§2)"\n'
             + 'git push');
  const intro = statutDoc === 'push_echoue'
    ? 'Le projet est créé et <b>BRIDGE_AGENT_DOC.md</b> (§2) a été committé '
      + 'automatiquement en LOCAL, mais le push a échoué (réseau, conflit '
      + "avec origin…). Tant qu'il n'est pas poussé, le projet reste invisible "
      + 'pour Claude Chat.'
    : 'Le projet est créé, mais le commit automatique de '
      + '<b>BRIDGE_AGENT_DOC.md</b> (§2) a échoué.';
  const box_titre = statutDoc === 'push_echoue' ? 'pousser la doc' : 'committer/pousser la doc';
  box.innerHTML =
    '<div class="titre">⚠ Action requise — dépôt Bridge_Agent : ' + box_titre + '</div>'
    + intro + ' Exécute (clic pour sélectionner) :'
    + '<pre onclick="npSelectionnerTexte(this)">' + escapeHtml(cmds) + '</pre>';
  box.style.display = 'block';
}

// Affiche l'encart de rappel pour relancer le hook de relecture de
// Relecture_Bridge : un nouveau projet n'est pas détecté automatiquement,
// installer.sh doit être relancé pour le repérer et l'installer (#571 : il
// lit la liste des projets depuis BRIDGE_AGENT_DOC.md §2). Simple rappel —
// jamais exécuté depuis le process Flask, le hook tourne sur la machine
// d'Alain (issue #578). Même style/logique de copier-coller que
// afficherRappelGit ci-dessus.
function afficherRappelInstaller() {
  const cmds = 'cd ~/Relecture_Bridge\n'
             + './installer.sh';
  const box = document.getElementById('np-rappel-installer');
  box.innerHTML =
    '<div class="titre">⚠ Action requise — relancer le hook de relecture</div>'
    + 'Un nouveau projet ne reçoit pas automatiquement le hook de relecture '
    + 'de <b>Relecture_Bridge</b>. Relance <code>installer.sh</code> pour le '
    + 'détecter et l\'installer (clic pour sélectionner) :'
    + '<pre onclick="npSelectionnerTexte(this)">' + escapeHtml(cmds) + '</pre>';
  box.style.display = 'block';
}

// Rappels propres au PROJET créé (dépôt distinct de Bridge_Agent, cf.
// afficherRappelGit ci-dessus) — issue #257, complété #258. Deux points,
// jamais mentionnés nulle part avant l'issue #257 :
//  1. CONTEXTE.md est créé VIDE (injecté dans chaque prompt CCL, plafonné à
//     4000 caractères) — toujours à rappeler, quel que soit le cas git.
//  2. Si l'initialisation git du répertoire de travail n'a pas pu se
//     terminer (push initial échoué), OU si le push a été VOLONTAIREMENT
//     retenu parce que le répertoire contenait déjà du contenu non relu
//     (issue #258), les commandes manuelles nécessaires. Les deux cas
//     partagent commande_manuelle mais doivent rester des messages distincts :
//     le premier est un échec, le second une retenue délibérée — les
//     confondre laisserait croire à une erreur là où rien n'a raté.
// Encart visuellement distinct (bordure bleue) de celui de afficherRappelGit
// (bordure orange) : c'est précisément la confusion entre « dépôt
// Bridge_Agent » et « dépôt du projet créé » qui a fait passer inaperçu le
// bug d'origine de l'issue #257.
function afficherRappelProjet(res) {
  const box = document.getElementById('np-rappel-projet');
  let html = '<div class="titre">ℹ Côté projet « ' + escapeHtml(res.nom) + ' » créé</div>';
  html += '<div>CONTEXTE.md est créé <b>VIDE</b> — à rédiger avant de compter sur '
        + 'le projet : c\'est ce fichier qui est injecté dans chaque prompt CCL '
        + '(plafonné à 4000 caractères).</div>';
  if (res.git_deja_git) {
    html += '<div>Dépôt git local : déjà un dépôt git existant, inchangé.</div>';
  } else if (res.git_push_ok) {
    html += '<div>Dépôt git local : initialisé (branche master, remote HTTPS) '
          + 'et poussé sur origin/master.</div>';
  } else if (res.git_contenu_preexistant && res.git_contenu_preexistant.length) {
    const noms = res.git_contenu_preexistant.slice(0, 10);
    const reste = res.git_contenu_preexistant.length - noms.length;
    html += '<div>⚠ Push <b>volontairement non déclenché</b> : le répertoire '
          + 'contenait déjà '
          + res.git_contenu_preexistant.length + ' fichier(s) non relu(s) — '
          + "ce n'est pas un échec, rien n'a été publié :</div>"
          + '<pre>' + escapeHtml(noms.join('\n'))
          + (reste > 0 ? '\n… et ' + reste + ' autre(s).' : '') + '</pre>'
          + '<div>Après vérification de ce contenu, lance (clic pour '
          + 'sélectionner) :</div>'
          + '<pre onclick="npSelectionnerTexte(this)">'
          + escapeHtml(res.git_commande_manuelle) + '</pre>';
  } else if (res.git_commande_manuelle) {
    html += '<div>⚠ Initialisation git incomplète — à terminer à la main '
          + '(clic pour sélectionner) :</div>'
          + '<pre onclick="npSelectionnerTexte(this)">'
          + escapeHtml(res.git_commande_manuelle) + '</pre>';
  }
  box.innerHTML = html;
  box.style.display = 'block';
}

// Sélectionne tout le texte d'un élément (le <pre> des commandes git) pour que
// l'utilisateur puisse copier en un clic puis Ctrl+C.
function npSelectionnerTexte(el) {
  const sel = window.getSelection();
  const range = document.createRange();
  range.selectNodeContents(el);
  sel.removeAllRanges();
  sel.addRange(range);
}

// Rafraîchit le sélecteur global SANS redémarrer new_issue.py (contrainte
// issue #99 : le <select> est peuplé côté serveur au chargement). Ajoute (ou
// met à jour) l'option, la sélectionne, met à jour le compteur d'en-tête, puis
// onProjetChange() applique accent/statut/infos — le projet est aussitôt utilisable.
function ajouterProjetAuSelecteur(nom, depot) {
  const select = document.getElementById('projet');
  let opt = [...select.options].find(o => o.value === nom);
  if (!opt) {
    opt = document.createElement('option');
    opt.value = nom;
    select.appendChild(opt);
  }
  opt.textContent = nom + ' — ' + depot;
  select.value = nom;
  const statut = document.querySelector('.entete .statut');
  if (statut) statut.textContent = select.options.length + ' projet(s) disponible(s)';
  onProjetChange();
}

// Symétrique de ajouterProjetAuSelecteur ci-dessus (issue #587) : retire
// l'option du <select> après une suppression réussie et sélectionne le
// premier projet restant (s'il y en a un) pour laisser l'interface utilisable.
// Reste dans app.js après la sortie de la « Zone dangereuse » (suppression de
// projet) vers static/js/config.js (issue #651) : cette fonction manipule le
// sélecteur global #projet du bandeau supérieur, pas un élément de l'onglet
// Configuration — config.js l'appelle via le pont (appelerAncien).
function retirerProjetDuSelecteur(nom) {
  const select = document.getElementById('projet');
  const opt = [...select.options].find(o => o.value === nom);
  if (opt) opt.remove();
  const statut = document.querySelector('.entete .statut');
  if (statut) statut.textContent = select.options.length + ' projet(s) disponible(s)';
  if (select.options.length) {
    select.value = select.options[0].value;
    onProjetChange();
  }
}

