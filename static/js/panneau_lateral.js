// panneau_lateral.js — panneau latéral « Infrastructure » de l'onglet Résultats
// (issue #628, refonte web étape 4 — sorti d'app.js selon ARCHITECTURE.md §6.7).
//
// RESPONSABILITÉ
//   Colonne latérale (non recouvrante, voir static/css/resultats.css) affichée
//   à côté de la liste de l'onglet Résultats : monitoring passif des watchers
//   CCL + services CCW connus, interrupteur GLOBAL du bip, contrôle du watcher
//   spool (issues_inbox), et — pour l'issue actuellement sélectionnée — le
//   seul toggle 🔔 Notifications (plus aucune action de fermeture/relance par
//   issue depuis l'issue #950, voir ci-dessous). Ouvert par défaut, état
//   mémorisé (persistance.js) et conservé d'un onglet à l'autre —
//   contrairement à l'ancien comportement (réinitialisé à chaque entrée dans
//   l'onglet Résultats).
//
// DÉPLACÉ SUR LA LIGNE, PLUS AUCUNE ACTION PAR ISSUE ICI (issue #641, refonte
// web étape 6 ; complété par l'issue #950, décision d'Alain : TOUTES les
// actions par issue vivent sur la ligne, jamais dans un panneau — un bouton
// de panneau peut viser une autre issue que celle crue sélectionnée après une
// sélection qui « saute », #943) : Interrompre l'issue, Retirer needs-human,
// Fermer définitivement (fermerIssue, bouton `pl-fermer-issue` retiré par
// #950) et le contrôle de son PROPRE à l'issue (#637, étape 7b) ne sont PLUS
// ici — voir static/js/actions_ligne.js, groupe de boutons directement sur la
// ligne de la liste.
//
// BOUTONS DE NIVEAU PROJET (issue #954, refonte complète — remplace l'étude
// #938/C2 ci-dessus mentionnée dans l'historique) : « Lancer »/« Redémarrer
// le watcher », « Arrêter » et « ⛔ Tout interrompre pour ce projet » (ligne
// de chaque watcher CCL) + « Interrompre et relancer (watcher CCL/CCW) »
// (zone Actions de l'issue sélectionnée, reste niveau PROJET) agissent tous
// sur le WATCHER d'un projet, jamais plus en silence sur des issues en cours
// — voir l'en-tête de static/js/interruption_projet.js, qui porte désormais
// toute cette logique (importée ci-dessous), pour le principe retenu et le
// détail de chaque séquence.
//
// CE QUI N'EST PAS ICI (reste dans static/js/app.js, autres étapes de la
// refonte) : la liste des issues et le détail d'une issue (listeIssuesResultats,
// projetCourant/numeroCourant, construireHtmlIssue), les projets
// (nomsProjetsDisponibles), les actions réseau sur UNE issue (interrompreIssue,
// relancerIssue, fermerIssue) et interrompreEtRelancer (chemin HISTORIQUE,
// désormais atteint uniquement pour une issue for-windows/CCW, voir
// interruption_projet.js). Ce module les appelle via le pont (appelerAncien)
// — voir socle/pont.js — sans y référer en dur, et expose en retour les
// points d'entrée qu'app.js appelle encore (rafraichirPanneauLateralResultats,
// majBoutonTesterSonActif, sidebarRelancerWatcherCCL) comme globales
// `window.*`. démarrerPanneauLateral/arreterPanneauLateral, eux, ne sont plus
// exposés : depuis #632, ce module s'abonne lui-même à store.ongletActif
// (voir initPanneauLateral) — personne d'autre n'a jamais besoin de les
// appeler par leur nom.
//
// ONGLET CCW (issue #649, refonte web) : sorti dans static/js/ccw.js —
// obtenirCcwProjetsConnus/ccwChargerProjets/ccwRedemarrerProjet/
// ccwNettoyerVerrous sont désormais importés DIRECTEMENT (module ES → module
// ES), plus via le pont — voir l'en-tête de ccw.js pour le sens inverse
// (ccw.js → ce module, resté sur le pont pour éviter un cycle d'imports).
//
// MUTUALISATION /watchers (issue #628) : rafraichirWatchersPartages() est
// l'UNIQUE source de lecture de /watchers, écrite dans store.watchers — le
// bandeau de repli REP_TRAVAIL (static/js/app.js) s'y abonne désormais au lieu
// de fetcher lui-même (voir rafraichirReplisRepTravail dans app.js).

import { store } from './socle/store.js';
import { api } from './socle/api.js';
import { toasts } from './socle/toasts.js';
import { signalerEchecPossible } from './socle/panne_github.js';
import * as dom from './socle/dom.js';
import * as persistance from './socle/persistance.js';
import { appelerAncien } from './socle/pont.js';
// Import direct (issue #649, plutôt que par le pont — les deux sont des
// modules ES) : voir l'en-tête de ccw.js pour le sens inverse (pont conservé).
import { obtenirCcwProjetsConnus, ccwChargerProjets, ccwRedemarrerProjet, ccwNettoyerVerrous } from './ccw.js';
// Boutons de niveau PROJET (issue #954, suite #947/#949/#950/#951) : « Tout
// interrompre pour ce projet », « Redémarrer le watcher »/« Interrompre et
// relancer (watcher CCL) » et « Arrêter » enrichi — voir l'en-tête de
// interruption_projet.js pour le principe (plus aucun arrêt d'issue sans
// qu'elle soit nommée et le choix explicite).
import {
  afficherBoutonToutInterrompre, libelleBoutonWatcherCcl,
  toutInterrompreProjet, redemarrerWatcherAvecRelance, arreterWatcherProjet,
  // Décision + registre « action en cours » (issue #956) — CONSULTÉS ici à
  // chaque reconstruction des boutons de niveau projet, pour que l'état
  // survive à tout rendu complet déclenché pendant l'attente (ex. événement
  // SSE d'une autre issue) — voir l'en-tête de interruption_projet.js.
  registreActionsProjet, actionProjetEnCours, decisionBoutonProjet,
} from './interruption_projet.js';

const CLE_PANNEAU_OUVERT = 'bridge_panneau_lateral_ouvert';

let intervalPanneauLateral = null;

// ─────────────────────────────────────────────────────────────────────────────
// LOGIQUE PURE (testée sous Node — voir static/js/tests/panneau_lateral.test.js)
//    Aucune dépendance au DOM ni au réseau.
// ─────────────────────────────────────────────────────────────────────────────

// Faut-il afficher le bouton « ⏹ Arrêter » sur la ligne d'un watcher CCL du
// panneau latéral (issue #655) : seulement s'il est actif — même patron que
// afficherBoutonDemarrer/afficherBoutonArreter pour les services CCW
// (static/js/ccw.js), mais un seul bouton ici (pas de « Démarrer » séparé,
// « ▶ Lancer »/« ↺ Relancer » restent un bouton unique déjà en place).
export function afficherBoutonArreterWatcherCcl(actif) { return !!actif; }

// Sélection des watchers CCL à traiter par « ↺ Relancer les allumés » (issue
// #753) : seulement les watchers ACTUELLEMENT ACTIFS (jamais un éteint, à la
// différence de « ↺ Relancer tous les CCL » qui allume aussi les éteints) et
// SANS issue en cours (un redémarrage l'interromprait) — même patron que
// planifierPoseTokenTous (static/js/ccw.js, issue #743) : décide par projet,
// jamais d'arrêt de force. Un éteint n'apparaît dans aucune des deux listes
// (hors périmètre de ce bouton, pas un « ignoré » à signaler).
//   - resumeParProjet : { <projet>: {enCours, enFile} | null | undefined } —
//     même forme que appelerAncien('resumeProjetMonitoring', projet), DÉJÀ
//     calculée en mémoire par le monitoring (aucun fetch réseau
//     supplémentaire ici).
export function selectionnerWatchersActifsARelancer(noms, watchersMap, resumeParProjet) {
  const relances = [];
  const ignores = [];
  (noms || []).forEach(function(nom) {
    const actif = !!(watchersMap && watchersMap[nom] && watchersMap[nom].actif);
    if (!actif) return;
    const resume = (resumeParProjet && resumeParProjet[nom]) || { enCours: 0 };
    if (resume.enCours > 0) ignores.push(nom); else relances.push(nom);
  });
  return { relances, ignores };
}

// Résumé court affiché après « ↺ Relancer les allumés » — texte + type de
// toast à utiliser (issue #753) : simple succès (toast non comptabilisé,
// option de l'issue #747 — l'utilisateur vient de cliquer, il le voit déjà)
// tant qu'aucun projet n'a été ignoré ; dès qu'un projet occupé l'a été,
// avertissement (toujours comptabilisé, voir estComptabilise dans toasts.js)
// avec les noms des projets occupés.
export function resumerRelanceActifs(relances, ignores) {
  const n = (relances || []).length;
  const m = (ignores || []).length;
  let texte = n + ' relancé(s), ' + m + ' ignoré(s)';
  if (m > 0) texte += ' (' + ignores.join(', ') + ')';
  return { texte: texte, type: m > 0 ? 'avertissement' : 'succes' };
}

// Relance chaque projet de `projets` l'un après l'autre via `lancerUnProjet`
// (même patron que la boucle déjà en place dans sidebarRelancerTousEteints/
// sidebarRelancerTousCCL, extrait ici pour rester testable sous Node) : la
// relance en échec d'un projet n'empêche jamais les suivants d'être tentés.
export async function relancerSequentiellement(projets, lancerUnProjet) {
  for (const nom of (projets || [])) {
    try {
      await lancerUnProjet(nom);
    } catch (e) { /* une relance en échec ne doit pas bloquer les suivantes */ }
  }
}

// État de la case « 🔔 Notifications » du panneau, dérivé du label réel de
// l'issue sélectionnée (correctif anomalie #4, issue #633) : la case cochée
// reflète directement — et SEULEMENT — la présence du label GitHub
// correspondant, quel que soit le chemin par lequel l'issue est arrivée dans
// le store (chargement initial, ↻, creation_issue, debut_issue, fin_issue —
// voir le correctif de chargerTimingProjet dans resultats.js, qui garantit que
// ce label reste à jour). `nomsLabels` : labels déjà normalisés en
// minuscules (voir rendrePanneauLateralActions).
export function etatsCasesNotif(nomsLabels) {
  const labels = nomsLabels || [];
  return {
    notif_pc: labels.includes('notif_pc'),
  };
}

// ─── Alerte « en file, watcher éteint » (issue #945) ───────────────────────
// Un projet a au moins une issue « en file » (ouverte, ni needs-human ni
// done — resumeProjetMonitoring côté app.js) alors que son watcher CCL est
// éteint : personne ne la traitera jusqu'à une relance manuelle. Même patron
// que le silence de flux /stream (veille.js #937) : un point de départ de
// grâce par projet, réarmé dès que la condition cesse d'être réunie
// (evaluerAlertesWatchers ci-dessous, orchestration), et un épisode déjà
// signalé pour n'émettre qu'UNE notification par épisode.
//
// Délai de grâce ~60 s (issue #945) : un watcher relancé automatiquement au
// dépôt d'une issue (redemarrer_si_eteint, app/watchers.py) met un instant à
// publier son fichier PID — sans ce délai, la fenêtre entre le dépôt et ce
// court lancement afficherait une fausse alerte à chaque création d'issue.
export const DELAI_GRACE_ALERTE_WATCHER_MS = 60000;

// Condition brute (issue #945), sans tenir compte du délai de grâce ni de
// l'épisode déjà signalé — ceux-ci restent du ressort de
// fautAlerterWatcherEteint/doitNotifierAlerteWatcher ci-dessous.
export function enAttenteWatcherEteint(enFile, watcherActif) {
  return (enFile || 0) > 0 && !watcherActif;
}

// Compte à transmettre à enAttenteWatcherEteint (issue #999) — restreint aux
// SEULES issues for-linux, jamais for-windows : c'est le watcher CCL qui est
// surveillé ici, pas le service CCW du projet (ou le canal central
// for-windows/Bridge_Agent), qui traite les issues for-windows indépendamment
// de l'état du watcher CCL. `resume` : objet renvoyé par resumeProjetMonitoring
// (app.js, via le pont) — { enCours, enFile, enFileLinux }. Constat du
// 09/12/2026 : une issue for-windows de Scrabble en file affichait à tort
// « 1 en file, watcher éteint » alors que le watcher CCL de Scrabble n'avait
// aucune raison de la traiter.
export function enFilePourAlerteWatcher(resume) {
  return (resume && resume.enFileLinux) || 0;
}

// `depuisMs` : ancienneté (ms) du dernier instant où enAttenteWatcherEteint
// est devenue vraie EN CONTINU pour ce projet — null si la condition n'est
// pas réunie à cet instant. True seulement une fois le délai de grâce dépassé.
export function fautAlerterWatcherEteint(depuisMs, seuilMs = DELAI_GRACE_ALERTE_WATCHER_MS) {
  return depuisMs != null && depuisMs >= seuilMs;
}

// Un seul déclenchement (toast) par épisode d'alerte (issue #945) — même
// principe que doitRechargerListePourSilence (veille.js #937) : vrai
// seulement à la transition qui fait passer l'alerte d'inactive à active.
export function doitNotifierAlerteWatcher(alerteActive, episodeDejaSignale) {
  return alerteActive && !episodeDejaSignale;
}

// Texte affiché sur le badge projet et la ligne du panneau Infrastructure
// (issue #945) — identique aux deux endroits.
export function texteAlerteWatcher(enFile) {
  return `${enFile} en file, watcher éteint`;
}

// Texte de la ligne d'alerte réseau du panneau Infrastructure (issue #952,
// corrigé #1005) — null si rien à afficher. Un marqueur de panne réseau
// périmé (watcher inactif depuis longtemps, marqueur jamais retiré par un
// arrêt brutal) ne doit JAMAIS afficher « en attente du réseau » : ce
// libellé n'a de sens que si un watcher ACTIF est réellement en train
// d'attendre. Les publications encore en attente, elles, restent une
// information utile même watcher arrêté (elles seront rejouées à son
// prochain démarrage, §17.3) — affichées seules, sans ce libellé, dans ce cas.
export function texteAlerteReseau(actif, enPanneReseau, nbEnAttente) {
  const panneAffichee = !!(actif && enPanneReseau);
  if (!panneAffichee && !nbEnAttente) return null;
  return (panneAffichee ? 'en attente du réseau — ' : '') + nbEnAttente + ' publication(s) en attente';
}

// ─── Bouton « Avancement » (issue #887) : commits + fichiers (committés/non
// committés) du worktree dédié à l'issue sélectionnée, lecture seule (GET
// /avancement/<projet>/<numero>) — pour estimer l'avancement d'une tâche en
// cours sans ouvrir de terminal. Rendu entièrement ici (pas via le pont) :
// fonctionnalité neuve, aucun code hérité d'app.js à réutiliser. ────────────

// Horodatage epoch (secondes) → heure lisible française, '—' si absent/
// invalide (pur, testé sous Node).
export function formaterHorodatageAvancement(epochSecondes) {
  if (!epochSecondes) return '—';
  const d = new Date(epochSecondes * 1000);
  if (Number.isNaN(d.getTime())) return '—';
  return d.toLocaleString('fr-FR', { dateStyle: 'short', timeStyle: 'medium' });
}

// Une ligne de fichier +N/-M — compteurs manquants (fichier binaire, issue
// #788) affichés '?' plutôt qu'un faux 0 ; chemin renommé affiché
// « ancien → nouveau ».
export function ligneFichierAvancement(f) {
  const ajoutees = (f.ajoutees === null || f.ajoutees === undefined) ? '?' : f.ajoutees;
  const supprimees = (f.supprimees === null || f.supprimees === undefined) ? '?' : f.supprimees;
  const chemin = f.ancien_chemin ? (f.ancien_chemin + ' → ' + f.chemin) : f.chemin;
  return dom.echapperHtml(chemin) + ' <span class="av-plus">+' + ajoutees + '</span>/'
       + '<span class="av-moins">-' + supprimees + '</span> (' + dom.echapperHtml(f.statut || '') + ')';
}

// Corps complet de la modale à partir de la réponse JSON de /avancement
// (pur — aucun accès réseau ici, juste le rendu). Deux formes de réponse :
//   - { disponible:false, message } : cas dégradé (lecture seule/active,
//     for-windows/CCW, worktree introuvable) — message serveur affiché tel
//     quel, jamais un échec brut.
//   - { disponible:true, ... } : détail complet (worktree, dernière
//     activité, commits, fichiers committés/non committés).
export function rendreCorpsAvancement(resultat) {
  if (!resultat) {
    return '<div class="av-ligne-vide">Réponse vide du serveur.</div>';
  }
  if (!resultat.disponible) {
    return '<div class="message">' + dom.echapperHtml(resultat.message || resultat.erreur
      || 'Aucun avancement à montrer.') + '</div>';
  }
  const commits = resultat.commits || [];
  const committes = resultat.fichiers_committes || [];
  const nonCommittes = resultat.fichiers_non_committes || [];

  let html = '<div class="av-section-titre">Worktree</div>'
           + '<div class="av-ligne">' + dom.echapperHtml(resultat.chemin || '?') + ' (branche '
           + dom.echapperHtml(resultat.branche || '?') + ')</div>'
           + '<div class="av-ligne">Dernière activité : '
           + formaterHorodatageAvancement(resultat.derniere_activite) + '</div>';

  html += '<div class="av-section-titre">Commits depuis '
        + dom.echapperHtml(resultat.branche_base || 'la base') + ' (' + commits.length + ')</div>';
  html += commits.length
    ? commits.map((c) => '<div class="av-ligne">' + dom.echapperHtml(c.hash) + ' — '
        + dom.echapperHtml(c.message) + ' <span style="color:#888">('
        + formaterHorodatageAvancement(c.horodatage) + ')</span></div>').join('')
    : '<div class="av-ligne-vide">Aucun commit depuis la base.</div>';

  html += '<div class="av-section-titre">Fichiers committés (' + committes.length + ')</div>';
  html += committes.length
    ? committes.map((f) => '<div class="av-ligne">' + ligneFichierAvancement(f) + '</div>').join('')
    : '<div class="av-ligne-vide">Aucun.</div>';

  html += '<div class="av-section-titre">Fichiers non committés (' + nonCommittes.length + ')</div>';
  html += nonCommittes.length
    ? nonCommittes.map((f) => '<div class="av-ligne">' + ligneFichierAvancement(f) + '</div>').join('')
    : '<div class="av-ligne-vide">Working tree propre.</div>';

  return html;
}

// Ouvre la modale, affiche un état « Chargement… » puis le résultat de GET
// /avancement/<nom>/<numero> — à la demande seulement (clic), jamais de
// sondage permanent (Alain préfère explicitement les mises à jour à la
// demande, cf. issue #887). `silencieux:true` : une réponse dégradée
// (disponible:false) est un succès HTTP 200, pas une erreur à signaler par
// toast ; seule une vraie panne réseau/serveur l'est (catch ci-dessous).
async function ouvrirAvancement(nom, numero, labelsCsv) {
  const overlay = dom.$('#modal-avancement');
  const titre   = dom.$('#modal-avancement-titre');
  const corps   = dom.$('#modal-avancement-corps');
  if (!overlay || !titre || !corps) return;
  titre.textContent = '📊 Avancement — ' + nom + ' #' + numero;
  corps.innerHTML = '<div class="av-ligne-vide">Chargement…</div>';
  overlay.classList.add('actif');
  try {
    const url = '/avancement/' + encodeURIComponent(nom) + '/' + encodeURIComponent(numero)
              + '?labels=' + encodeURIComponent(labelsCsv || '');
    const resultat = await api.get(url, { silencieux: true });
    corps.innerHTML = rendreCorpsAvancement(resultat);
  } catch (e) {
    corps.innerHTML = '<div class="message avertissement">Erreur : ' + dom.echapperHtml(e.message) + '</div>';
  }
}

function fermerAvancement() {
  const overlay = dom.$('#modal-avancement');
  if (overlay) overlay.classList.remove('actif');
}

// ─── État ouvert/fermé (persisté, ouvert par défaut) ───────────────────────
function panneauEstOuvert() {
  return persistance.lire(CLE_PANNEAU_OUVERT, true);
}

function appliquerEtatPanneau(ouvert) {
  const panneau = dom.$('#panneau-lateral-resultats');
  const toggle  = dom.$('#pl-toggle');
  if (!panneau || !toggle) return;
  panneau.classList.toggle('ferme', !ouvert);
  toggle.classList.toggle('actif', ouvert);
}

function basculerPanneauLateral() {
  const ouvert = !panneauEstOuvert();
  persistance.ecrire(CLE_PANNEAU_OUVERT, ouvert);
  appliquerEtatPanneau(ouvert);
}

// ─── Cycle de vie (piloté par store.ongletActif, voir initPanneauLateral) ──
function demarrerPanneauLateral() {
  appliquerEtatPanneau(panneauEstOuvert());
  rafraichirPanneauLateralResultats();
  initZoneSon();
  arreterPanneauLateral();
  intervalPanneauLateral = setInterval(rafraichirPanneauLateralResultats, 30000);
}

function arreterPanneauLateral() {
  if (intervalPanneauLateral) { clearInterval(intervalPanneauLateral); intervalPanneauLateral = null; }
}

async function rafraichirPanneauLateralResultats() {
  const panneau = dom.$('#panneau-resultats');
  if (!panneau || !panneau.classList.contains('actif')) return;
  // Les trois zones sont indépendantes : le monitoring se rafraîchit toujours,
  // les actions contextuelles se (re)rendent — ou se vident — selon la
  // sélection courante, sans attendre le fetch du monitoring.
  await rendrePanneauLateralMonitoring();
  await rendrePanneauLateralExtras();
  rendrePanneauLateralActions();
}

// ─── Lecture mutualisée de /watchers (panneau + bandeau repli REP_TRAVAIL) ──
// Unique fetch, écrit dans store.watchers ({ nomProjet: {pid, actif, …} }).
// Tourne en continu dès le chargement de la page (comme le faisait déjà le
// bandeau de repli avant #628), en plus d'être rappelée à chaque rendu du
// monitoring pour rester fraîche sans attendre jusqu'à 30s à l'entrée de
// l'onglet.
async function rafraichirWatchersPartages() {
  try {
    const liste = await api.get('/watchers', { silencieux: true });
    const dict = {};
    (liste || []).forEach(w => { dict[w.nom] = w; });
    store.set('watchers', dict);
    evaluerAlertesWatchers(dict);
  } catch (e) { /* best-effort, silencieux : le store garde son dernier état connu */ }
}

// ─── Orchestration de l'alerte « en file, watcher éteint » (issue #945) ────
// État par projet, UNIQUE source (point de départ de grâce + épisode déjà
// signalé — voir les fonctions pures ci-dessus) : appelée depuis la seule
// lecture périodique de /watchers ci-dessus (rafraichirWatchersPartages,
// tourne en continu dès le chargement de la page, panneau ouvert ou non —
// condition nécessaire pour que le badge projet de la liste des résultats,
// toujours visible, reste à jour même si le panneau Infrastructure est
// fermé). Écrit le résultat dans store.alertesWatchers ({ nom: {alerte,
// enFile} }), lu par rendrePanneauLateralMonitoring ci-dessous ET par
// static/js/app.js (badge du filtre projet) — un seul calcul, deux affichages,
// jamais deux notifications pour le même épisode. Aucun appel réseau
// supplémentaire : watchersMap vient du fetch /watchers déjà en cours,
// resumeProjetMonitoring (app.js) lit listeIssuesResultats déjà en mémoire.
const referenceAlerteWatcherMs = new Map();    // nom -> ms (Date.now() du début de l'attente)
const episodeAlerteWatcherSignale = new Map(); // nom -> bool (toast déjà émis pour cet épisode)

function evaluerAlertesWatchers(watchersMap) {
  const noms = appelerAncien('nomsProjetsDisponibles') || [];
  const maintenant = Date.now();
  const dict = {};
  noms.forEach(function(nom) {
    const actif = !!(watchersMap[nom] && watchersMap[nom].actif);
    const resume = appelerAncien('resumeProjetMonitoring', nom) || { enCours: 0, enFile: 0, enFileLinux: 0 };
    // issue #999 : le déclenchement ET le nombre affiché par l'alerte ne
    // comptent que les issues for-linux (enFilePourAlerteWatcher) — DISTINCT
    // de resume.enFile (les deux types), utilisé par ailleurs pour la ligne
    // « N en cours, N en file » du panneau (rendrePanneauLateralMonitoring).
    const enFileAlerte = enFilePourAlerteWatcher(resume);
    if (!enAttenteWatcherEteint(enFileAlerte, actif)) {
      referenceAlerteWatcherMs.delete(nom);
      episodeAlerteWatcherSignale.delete(nom);
      dict[nom] = { alerte: false, enFile: enFileAlerte };
      return;
    }
    if (!referenceAlerteWatcherMs.has(nom)) referenceAlerteWatcherMs.set(nom, maintenant);
    const alerte = fautAlerterWatcherEteint(maintenant - referenceAlerteWatcherMs.get(nom));
    if (doitNotifierAlerteWatcher(alerte, !!episodeAlerteWatcherSignale.get(nom))) {
      episodeAlerteWatcherSignale.set(nom, true);
      toasts.avertissement(
        '⚠️ Projet « ' + nom + ' » : ' + texteAlerteWatcher(enFileAlerte) + '.',
        true, { cle: 'alerte-watcher-' + nom },
      );
    }
    dict[nom] = { alerte: alerte, enFile: enFileAlerte };
  });
  store.set('alertesWatchers', dict);
}

// Rendu d'UN bouton de niveau projet (issue #956) — consulte decisionBoutonProjet
// pour que le `disabled`/libellé « ⏳ … » soit déjà CORRECT dès la construction
// du markup, à CHAQUE reconstruction (pas seulement posé après coup par
// marquerActionProjetEnCours, static/js/interruption_projet.js, qui ne vise
// que les nœuds DÉJÀ présents au moment du clic).
function rendreBoutonProjet(dataAction, nom, classe, libelleNormal, decisionProjet) {
  return '<button class="' + classe + '" data-action="' + dataAction + '" data-projet="'
    + dom.echapperHtml(nom) + '"' + (decisionProjet.desactive ? ' disabled' : '') + '>'
    + (decisionProjet.desactive ? decisionProjet.libelle : libelleNormal) + '</button>';
}

// ─── Zone haute : monitoring infrastructure (watchers CCL + services CCW) ──
async function rendrePanneauLateralMonitoring() {
  const zone = dom.$('#pl-zone-monitoring');
  if (!zone) return;
  await rafraichirWatchersPartages();
  const watchersMap       = store.get('watchers') || {};
  const alertesWatchers   = store.get('alertesWatchers') || {};
  const noms              = appelerAncien('nomsProjetsDisponibles') || [];
  const ccwProjetsConnus  = obtenirCcwProjetsConnus() || [];

  let html = '<div class="titre-section" style="margin-top:0">Monitoring infrastructure</div>'
           + '<div class="pl-sous">Tous projets actifs — actualisé toutes les 30 s</div>';

  html += '<div class="pl-resume-titre">Watchers CCL</div>';
  const cclEteints = [];
  const cclActifs = [];
  noms.forEach(function(nom) {
    const actif = !!(watchersMap[nom] && watchersMap[nom].actif);
    if (!actif) cclEteints.push(nom); else cclActifs.push(nom);
    const resume = appelerAncien('resumeProjetMonitoring', nom) || { enCours: 0, enFile: 0, enFileLinux: 0 };
    const enAlerte = !!(alertesWatchers[nom] && alertesWatchers[nom].alerte);
    // issue #999 : le nombre affiché sur CETTE ligne d'alerte vient du MÊME
    // calcul filtré (for-linux uniquement) que le badge projet d'app.js —
    // jamais resume.enFile (les deux types), réservé à la ligne
    // « N en cours, N en file » juste en dessous.
    const enFileAlerteLigne = (alertesWatchers[nom] && alertesWatchers[nom].enFile) || 0;
    // Issue #952 : visibilité panne réseau — champs purement locaux côté
    // watcher (fichier marqueur + comptage de fichiers), déjà portés par
    // l'UNIQUE lecture périodique de /watchers (aucun appel GitHub de plus).
    const enPanneReseau = !!(watchersMap[nom] && watchersMap[nom].en_panne_reseau);
    const nbEnAttente = (watchersMap[nom] && watchersMap[nom].publications_en_attente) || 0;
    // Issue #1005 : « en attente du réseau » seulement si le watcher est
    // ACTIF — sinon le marqueur est forcément périmé (watcher inactif ne
    // peut pas être « en train d'attendre » quoi que ce soit) ; les
    // publications réellement en attente, elles, restent affichées même
    // watcher éteint (voir texteAlerteReseau ci-dessus).
    const texteAlerteReseauLigne = texteAlerteReseau(actif, enPanneReseau, nbEnAttente);
    // Issue #956 : CONSULTÉ à chaque reconstruction (pas seulement posé une
    // fois au clic) — voir l'en-tête de interruption_projet.js.
    const decisionProjet = decisionBoutonProjet(actionProjetEnCours(registreActionsProjet, nom));
    html += '<div class="pl-ligne">'
          + '<span class="pl-ligne-libelle">' + (actif ? '🟢' : '⚫') + ' ' + dom.echapperHtml(nom) + '</span>'
          + '<span class="pl-ligne-btns">'
          + rendreBoutonProjet('pl-relancer-ccl', nom, 'pl-btn-mini', libelleBoutonWatcherCcl(actif), decisionProjet)
          + (afficherBoutonArreterWatcherCcl(actif)
              ? rendreBoutonProjet('pl-arreter-ccl', nom, 'pl-btn-mini', '⏹ Arrêter', decisionProjet)
              : '')
          // « Tout interrompre pour ce projet » (issue #954, point 1) : action
          // à part entière, distincte des boutons watcher ci-dessus — n'arrête
          // QUE les issues en cours de CE projet, jamais le watcher lui-même.
          + (afficherBoutonToutInterrompre(resume.enCours)
              ? rendreBoutonProjet('pl-tout-interrompre-projet', nom, 'pl-btn-mini danger', '⛔ Tout interrompre', decisionProjet)
              : '')
          + '</span>'
          + '</div>'
          + '<div class="pl-sous-projet">' + resume.enCours + ' en cours, ' + resume.enFile + ' en file</div>'
          + (enAlerte
              ? '<div class="pl-alerte-watcher">⚠️ ' + dom.echapperHtml(texteAlerteWatcher(enFileAlerteLigne)) + '</div>'
              : '')
          + (texteAlerteReseauLigne
              ? '<div class="pl-alerte-watcher">⚠️ ' + dom.echapperHtml(texteAlerteReseauLigne) + '</div>'
              : '');
  });
  if (noms.length) {
    html += '<div class="pl-boutons-ccl">';
    if (cclEteints.length) {
      html += '<button class="pl-btn-vm" data-action="pl-relancer-eteints">▶ Lancer les éteints</button>';
    }
    if (cclActifs.length) {
      html += '<button class="pl-btn-vm" data-action="pl-relancer-actifs">↺ Relancer les allumés</button>';
    }
    html += '<button class="pl-btn-vm" data-action="pl-relancer-tous-ccl" '
          + 'title="Relance aussi les watchers éteints, les allume donc inutilement">'
          + '↺ Relancer tous les CCL</button>';
    html += '</div>';
  }

  html += '<div class="pl-resume-titre">Services CCW</div>';
  if (ccwProjetsConnus.length) {
    ccwProjetsConnus.forEach(function(p) {
      const actif = p.etat === 'running';
      html += '<div class="pl-ligne"><span class="pl-ligne-libelle">'
            + (actif ? '🟢' : '⚫') + ' ' + dom.echapperHtml(p.projet)
            + (actif ? '' : ' (' + dom.echapperHtml(p.etat || '?') + ')') + '</span></div>';
    });
  } else {
    html += '<div class="pl-lien" data-action="pl-charger-ccw">🔄 Vérifier les services CCW</div>';
  }

  html += '<div class="pl-sous" style="margin-top:10px">Mis à jour à '
        + new Date().toLocaleTimeString('fr-FR', { hour: '2-digit', minute: '2-digit', second: '2-digit' })
        + '</div>';
  zone.innerHTML = html;
}

async function sidebarChargerCcw() {
  await ccwChargerProjets();
}

// ─── Interrupteur global plat/cloche du bip (#pl-zone-son, issue #527) ─────
// Déplacé tel quel (issue #628) : comportement inchangé, seule la brique
// réseau change (api.* au lieu de fetch() en dur).
async function initZoneSon() {
  const seg = dom.$('#pl-son-segmente');
  if (!seg) return;
  let son = 'plat';
  try {
    const donnees = await api.get('/son-actif', { silencieux: true });
    if (donnees && (donnees.son === 'plat' || donnees.son === 'cloche')) son = donnees.son;
  } catch (e) { /* défaut 'plat' conservé */ }
  refleterSonActif(son);
}

function refleterSonActif(son) {
  const optPlat   = dom.$('#pl-son-opt-plat');
  const optCloche = dom.$('#pl-son-opt-cloche');
  if (optPlat)   optPlat.classList.toggle('actif', son === 'plat');
  if (optCloche) optCloche.classList.toggle('actif', son === 'cloche');
}

// Grise « Tester le son » tant qu'aucune ligne n'est sélectionnée (issue #533).
function majBoutonTesterSonActif() {
  const btn = dom.$('#pl-btn-tester-son');
  if (!btn) return;
  const { projet } = appelerAncien('obtenirIssueSelectionnee') || {};
  btn.disabled = !projet;
  btn.title = projet ? '' : 'Aucune ligne sélectionnée';
}

async function choisirSonActif(son) {
  refleterSonActif(son);   // optimiste : réactivité immédiate au clic
  try {
    await api.post('/son-actif', { son: son });
  } catch (e) { /* déjà signalé par api.post (toast) */ }
}

async function testerSonActif() {
  const { projet } = appelerAncien('obtenirIssueSelectionnee') || {};
  if (!projet) return;
  try {
    await api.post('/tester-son', { projet: projet });
  } catch (e) { /* déjà signalé par api.post (toast) */ }
}

// ─── Zone médiane : watcher spool (issues_inbox, issue #485) ──────────────
async function rendrePanneauLateralExtras() {
  const zone = dom.$('#pl-zone-extras');
  if (!zone) return;
  let etat = null;
  try {
    etat = await api.get('/issues-inbox/etat', { silencieux: true });
  } catch (e) { etat = null; }
  if (!etat) { zone.innerHTML = ''; return; }

  const actif = !!etat.watcher_actif;
  let html = '<div class="pl-resume-titre">Watcher spool</div>';
  html += '<div class="pl-ligne"><span class="pl-ligne-libelle">'
        + (actif ? '🟢' : '⚫') + ' Watcher spool (issues_inbox)</span>'
        + '<button class="pl-btn-mini" data-action="pl-demarrer-watcher-inbox">'
        + (actif ? '↺ Relancer' : '▶ Démarrer') + '</button>'
        + '</div>';
  if (actif) {
    const restant = (etat.watcher_restant_s === null || etat.watcher_restant_s === undefined)
      ? 'indéfini' : formaterDureeRestante(etat.watcher_restant_s);
    html += '<div class="pl-sous-projet">Extinction : ' + restant + '</div>';
    html += '<div class="pl-boutons-ccl">'
          + '<button class="pl-btn-vm" data-action="pl-arreter-watcher-inbox">⏹ Arrêter</button>'
          + '</div>';
  }
  // Historique récent du watcher spool (issue #639) : rejoint ici depuis
  // l'ancien onglet « Résultats inbox », supprimé. Repli discret dans un
  // <details> fermé par défaut — n'alourdit le panneau que si on l'ouvre.
  // Mêmes dernières lignes de logs/issues_inbox.log qu'exposées par
  // /issues-inbox/etat, déjà chargé ci-dessus (aucun fetch supplémentaire).
  const lignes = etat.historique || [];
  html += '<details class="pl-inbox-historique">'
        + '<summary>Historique récent</summary>'
        + '<div class="inbox-historique">'
        + (lignes.length ? dom.echapperHtml(lignes.join('\n'))
                         : '(aucun historique pour le moment)')
        + '</div></details>';
  zone.innerHTML = html;
}

function formaterDureeRestante(secondes) {
  const totalMin = Math.max(1, Math.ceil(secondes / 60));
  const h = Math.floor(totalMin / 60);
  const m = totalMin % 60;
  return h > 0 ? (h + 'h' + String(m).padStart(2, '0')) : (m + ' min');
}

// Démarre/relance le watcher spool directement, sans boîte de dialogue
// (issue #754 — la question de durée posée ici jusque-là répondait à un
// besoin disparu, #485 : le spool ne surveille qu'un dossier local, sans
// coût GitHub). Toujours sans durée limite (duree_min=0, comportement par
// défaut déjà en place) — même patron disable/libellé/rétablissement que
// les autres boutons du panneau (sidebarRelancerWatcherCCL,
// sidebarArreterWatcherInbox…) ; aucun toast de succès, le point vert du
// panneau confirme l'action après rafraîchissement.
export async function sidebarDemarrerWatcherInbox(btn) {
  const label = btn ? btn.textContent : null;
  if (btn) { btn.disabled = true; btn.textContent = 'Démarrage…'; }
  try {
    await api.post('/issues-inbox/demarrer-watcher', { duree_min: 0 });
  } catch (e) { /* déjà signalé par api.post (toast) */ }
  if (btn) { btn.disabled = false; if (label !== null) btn.textContent = label; }
  await rafraichirPanneauLateralResultats();
}

async function sidebarArreterWatcherInbox(btn) {
  const ok = await toasts.confirmer('Arrêter le watcher spool (issues_inbox) ?', { texteConfirmer: 'Arrêter' });
  if (!ok) return;
  const label = btn ? btn.textContent : null;
  if (btn) { btn.disabled = true; btn.textContent = 'Arrêt…'; }
  try {
    await api.post('/issues-inbox/arreter-watcher');
  } catch (e) { /* déjà signalé par api.post (toast) */ }
  if (btn) { btn.disabled = false; if (label !== null) btn.textContent = label; }
  await rafraichirPanneauLateralResultats();
}

// ─── Zone basse : actions contextuelles sur l'issue sélectionnée ──────────
function libelleModeIssue(nomsLabels) {
  const modeEcr = appelerAncien('modeEcritureDepuisLabels', nomsLabels);
  if (modeEcr === 'ecriture')       return '⚠️ Écriture';
  if (modeEcr === 'lecture_active') return '✏️ Lecture active';
  return '📖 Lecture seule';
}

function rendrePanneauLateralActions() {
  const zone = dom.$('#pl-zone-actions');
  if (!zone) return;
  const { projet: nom, numero, issue: it } = appelerAncien('obtenirIssueSelectionnee') || {};
  if (!nom || !numero) { zone.innerHTML = ''; return; }
  const nomsLabels = it ? (it.labels || []).map(l => ((l && l.name) || l || '').toLowerCase()) : [];
  const ferme = !!(it && (it.state || '').toUpperCase() === 'CLOSED');

  // Même condition que l'ancien bouton « Interrompre » du détail d'issue
  // (retiré du détail par l'issue #628, cette action ne vit plus qu'ici) :
  // issue ouverte, ni done ni needs-human.
  const interromptible = !!it && !ferme
    && !nomsLabels.includes('done') && !nomsLabels.includes('needs-human');
  const ccwProjetsConnus = obtenirCcwProjetsConnus() || [];
  const service = ccwProjetsConnus.find(p => (p.projet || '').toLowerCase() === nom.toLowerCase()) || null;
  const windows = nomsLabels.includes('for-windows');
  const libelleWatcherCible = windows ? 'watcher CCW' : 'watcher CCL';

  let html = '<hr class="pl-sep">'
           + '<div class="titre-section" style="margin-top:0">Actions — '
           + dom.echapperHtml(nom) + ' #' + dom.echapperHtml(numero) + '</div>';
  if (it) {
    html += '<div class="pl-mode-issue">' + libelleModeIssue(nomsLabels) + '</div>';
  }
  if (interromptible) {
    const etatsNotif = etatsCasesNotif(nomsLabels);
    html += '<div class="pl-notifs">'
          + '<div class="pl-notifs-titre">🔔 Notifications</div>'
          + rendreCheckboxNotif(nom, numero, 'notif_pc',   'Bureau', etatsNotif.notif_pc)
          + '<div id="pl-notif-erreur" class="pl-notif-erreur"></div>'
          + '</div>';
  }
  html += '<div class="pl-actions">';
  if (interromptible) {
    // Bouton « Avancement » (issue #887) : commits + fichiers du worktree
    // dédié à CETTE issue, lecture seule — voir ouvrirAvancement() plus bas.
    // Mêmes labels que ceux déjà normalisés ci-dessus (nomsLabels), transmis
    // au serveur en paramètre de requête : évite un second appel GitHub pour
    // déterminer le mode (écriture/lecture active/lecture seule/for-windows).
    html += '<button data-action="pl-avancement" data-projet="' + dom.echapperHtml(nom)
          + '" data-numero="' + Number(numero) + '" data-labels="'
          + dom.echapperHtml(nomsLabels.join(',')) + '">📊 Avancement</button>';
  }
  // Issue #956 : CONSULTÉ à chaque reconstruction de cette zone (changement
  // de sélection, ou l'un des rafraîchissements groupés de
  // rafraichirPanneauLateralResultats) — même décision que la zone
  // monitoring ci-dessus, voir rendreBoutonProjet(). Ne s'applique PAS au
  // bouton « Interrompre et relancer » windows (CCW délégué) ci-dessous : ce
  // chemin reste HISTORIQUE, hors périmètre #954/#956 (aucune visibilité
  // locale sur le watcher CCW).
  const decisionProjetSelection = decisionBoutonProjet(actionProjetEnCours(registreActionsProjet, nom));
  html += rendreBoutonProjet('pl-relancer-ccl', nom, '', '↺ Redémarrer le watcher CCL', decisionProjetSelection);
  if (interromptible) {
    // Issue #954, point 3 : ce bouton agit désormais au niveau du PROJET de
    // l'issue sélectionnée (jamais seulement sur elle) — pour un projet CCL
    // (linux), même séquence que « Redémarrer le watcher » ci-dessus (#947
    // nomme les issues en cours, #949 les interrompt proprement, puis
    // relance automatique) ; pour une issue for-windows (CCW, délégué par
    // SSH), ce mécanisme n'a aucune visibilité — comportement HISTORIQUE
    // conservé (interrompreEtRelancer, static/js/app.js).
    const libelleBoutonRelance = windows
      ? '⛔ Interrompre et relancer (' + libelleWatcherCible + ')'
      : '↺ Redémarrer le watcher CCL (interrompt les issues en cours)';
    const desactiveCcl = !windows && decisionProjetSelection.desactive;
    html += '<button class="danger" data-action="pl-interrompre-relancer" data-projet="' + dom.echapperHtml(nom)
          + '" data-numero="' + Number(numero) + '" data-windows="' + (windows ? '1' : '0') + '"'
          + (desactiveCcl ? ' disabled' : '') + '>'
          + (desactiveCcl ? decisionProjetSelection.libelle : libelleBoutonRelance) + '</button>';
  }
  // Bouton « ✖ Fermer l'issue » retiré d'ici par l'issue #950 (décision
  // d'Alain : toutes les actions par issue sur la ligne) — voir le bouton
  // « Fermer » de static/js/actions_ligne.js (même route /fermer-issue,
  // commentaire GitHub corrigé côté serveur, aucun changement de mécanisme).
  if (service) {
    html += '<button data-action="pl-ccw-relancer" data-projet="' + dom.echapperHtml(nom) + '">'
          + '↺ Relancer watcher CCW</button>'
          + '<button class="danger" data-action="pl-ccw-nettoyer" data-projet="' + dom.echapperHtml(nom) + '">'
          + '🔒 Nettoyer verrous CCW + redémarrer</button>';
  }
  html += '</div>';
  // Lien de repli sans objet pour une issue for-linux (issue #633) : le
  // service CCW n'existe que côté Windows, ce lien n'a de sens que si le
  // service en question pourrait exister pour CETTE issue.
  if (windows && !ccwProjetsConnus.length) {
    html += '<div class="pl-lien" data-action="pl-charger-ccw">🔄 Vérifier le service CCW de ce projet</div>';
  }
  zone.innerHTML = html;
}

function rendreCheckboxNotif(nom, numero, label, libelle, coche) {
  return '<label class="pl-notif-ligne">'
       + '<input type="checkbox"' + (coche ? ' checked' : '') + ' data-action="pl-notif-toggle" data-projet="' + dom.echapperHtml(nom)
       + '" data-numero="' + Number(numero) + '" data-label="' + label + '"> '
       + dom.echapperHtml(libelle) + '</label>';
}

async function toggleLabelNotif(nom, numero, label, cb) {
  const actif = cb.checked;
  cb.disabled = true;
  let ok = false, erreur = '';
  try {
    const json = await api.post('/modifier-label-notif',
      { projet: nom, numero: numero, label: label, actif: actif }, { silencieux: true });
    ok = !!(json && json.succes);
    if (!ok) {
      erreur = (json && json.erreur) || 'échec de la mise à jour du label.';
      // Alerte explicite de panne GitHub (issue #732) : cette route répond
      // toujours en HTTP 200 (succes:false en JSON) — pas d'ErreurApi ici.
      signalerEchecPossible(json);
    }
  } catch (e) {
    erreur = 'Erreur réseau : ' + e.message;
  }
  cb.disabled = false;
  if (!ok) {
    cb.checked = !actif;
    afficherErreurNotifDiscrete(erreur);
    return;
  }
  // Mise à jour locale de listeIssuesResultats (sans refetch réseau, via le
  // pont — cette liste appartient à la fonctionnalité « liste des issues »,
  // toujours dans app.js), puis re-rendu du panneau d'actions.
  appelerAncien('actualiserLabelIssueLocal', nom, numero, label, actif);
  rendrePanneauLateralActions();
}

function afficherErreurNotifDiscrete(message) {
  const zone = dom.$('#pl-notif-erreur');
  if (!zone) return;
  zone.textContent = '⚠ ' + message;
  setTimeout(function() {
    if (zone.textContent === '⚠ ' + message) zone.textContent = '';
  }, 4000);
}

// ─── Relance directe (sans confirmation) d'un watcher CCL ──────────────────
// Depuis l'issue #954, le bouton de la ligne « Lancer »/« Redémarrer le
// watcher » appelle redemarrerWatcherAvecRelance (interruption_projet.js),
// qui dégénère lui-même en appel direct à /lancer-watcher quand il n'y a
// aucune issue en cours pour ce projet — ce qui couvre déjà le cas « Lancer
// un watcher éteint ». Cette fonction-ci ne reste donc exposée (window.*)
// que pour interrompreEtRelancer (static/js/app.js), dont le SEUL appelant
// restant (panneau Infrastructure, zone Actions) ne l'atteint plus que pour
// une issue for-windows (CCW délégué, hors périmètre de #954) — jamais pour
// CCL, où sidebarRelancerWatcherCCL n'est donc plus invoquée en pratique.
async function sidebarRelancerWatcherCCL(nom, btn) {
  const label = btn ? btn.textContent : null;
  if (btn) { btn.disabled = true; btn.textContent = 'Relance…'; }
  try {
    await api.post('/lancer-watcher', { projet: nom, relancer: true });
  } catch (e) { /* déjà signalé par api.post (toast) */ }
  if (btn) { btn.disabled = false; if (label !== null) btn.textContent = label; }
  await rafraichirPanneauLateralResultats();
}

// Arrêt immédiat d'un watcher CCL (issue #655) : jusqu'ici un watcher actif ne
// s'éteignait que par son délai d'auto-extinction (Configuration). Depuis
// l'issue #954, ce bouton interrompt proprement (#949) les issues en cours de
// CE projet AVANT d'arrêter le watcher (plus de `claude` laissé orphelin) —
// voir arreterWatcherProjet, interruption_projet.js, appelée directement par
// la délégation ci-dessous (installerDelegationPanneau).

async function sidebarRelancerTousEteints(btn) {
  if (btn) { btn.disabled = true; btn.textContent = 'Relance…'; }
  try {
    const liste = await api.get('/watchers', { silencieux: true });
    const watchersMap = {};
    (liste || []).forEach(w => { watchersMap[w.nom] = w; });
    const noms = appelerAncien('nomsProjetsDisponibles') || [];
    const eteints = noms.filter(n => !(watchersMap[n] && watchersMap[n].actif));
    for (const nom of eteints) {
      try {
        await api.post('/lancer-watcher', { projet: nom, relancer: true }, { silencieux: true });
      } catch (e) { /* une relance en échec ne doit pas bloquer les suivantes */ }
    }
  } catch (e) {
    toasts.erreur('Erreur réseau : ' + e.message);
  }
  if (btn) { btn.disabled = false; btn.textContent = '▶ Lancer les éteints'; }
  await rafraichirPanneauLateralResultats();
}

// « ↺ Relancer les allumés » (issue #753) : à la différence de « ▶ Lancer les
// éteints » (qui allume) et « ↺ Relancer tous les CCL » (qui relance TOUT, y
// compris les éteints — d'où leur mise en veille GitHub pendant 20 min pour
// rien), ce bouton ne touche QUE les watchers déjà actifs, et saute ceux qui
// ont une issue en cours (resumeProjetMonitoring, déjà en mémoire côté
// app.js — aucun fetch réseau supplémentaire ici, voir
// selectionnerWatchersActifsARelancer).
async function sidebarRelancerActifs(btn) {
  const label = btn ? btn.textContent : null;
  if (btn) { btn.disabled = true; btn.textContent = 'Relance…'; }
  let relances = [], ignores = [];
  try {
    const liste = await api.get('/watchers', { silencieux: true });
    const watchersMap = {};
    (liste || []).forEach(w => { watchersMap[w.nom] = w; });
    const noms = appelerAncien('nomsProjetsDisponibles') || [];
    const resumeParProjet = {};
    noms.forEach(function(nom) { resumeParProjet[nom] = appelerAncien('resumeProjetMonitoring', nom); });
    ({ relances, ignores } = selectionnerWatchersActifsARelancer(noms, watchersMap, resumeParProjet));
    await relancerSequentiellement(relances,
      nom => api.post('/lancer-watcher', { projet: nom, relancer: true }, { silencieux: true }));
    const resume = resumerRelanceActifs(relances, ignores);
    if (resume.type === 'avertissement') toasts.avertissement(resume.texte);
    else toasts.succes(resume.texte, false);
  } catch (e) {
    toasts.erreur('Erreur réseau : ' + e.message);
  }
  if (btn) { btn.disabled = false; if (label !== null) btn.textContent = label; }
  await rafraichirPanneauLateralResultats();
}

async function sidebarRelancerTousCCL(btn) {
  if (btn) { btn.disabled = true; btn.textContent = 'Relance…'; }
  try {
    const noms = appelerAncien('nomsProjetsDisponibles') || [];
    for (const nom of noms) {
      try {
        await api.post('/lancer-watcher', { projet: nom, relancer: true }, { silencieux: true });
      } catch (e) { /* une relance en échec ne doit pas bloquer les suivantes */ }
    }
  } catch (e) {
    toasts.erreur('Erreur réseau : ' + e.message);
  }
  if (btn) { btn.disabled = false; btn.textContent = '↺ Relancer tous les CCL'; }
  await rafraichirPanneauLateralResultats();
}

// ─── Délégation d'événements (remplace les onclick= inline, §6.7 étape 2) ──
function installerDelegationPanneau() {
  dom.surAction('[data-action="pl-toggle"]',     'click', () => basculerPanneauLateral());
  dom.surAction('[data-action="pl-son-plat"]',   'click', () => choisirSonActif('plat'));
  dom.surAction('[data-action="pl-son-cloche"]', 'click', () => choisirSonActif('cloche'));
  dom.surAction('[data-action="pl-tester-son"]', 'click', () => testerSonActif());

  // Issue #954 : « Lancer »/« Redémarrer le watcher » dégénère automatiquement
  // en lancement direct (comportement inchangé) quand le projet n'a aucune
  // issue en cours — redemarrerWatcherAvecRelance couvre les deux cas, voir
  // interruption_projet.js.
  dom.surAction('[data-action="pl-relancer-ccl"]', 'click',
    (e, el) => redemarrerWatcherAvecRelance(el.dataset.projet, el));
  dom.surAction('[data-action="pl-arreter-ccl"]', 'click',
    (e, el) => arreterWatcherProjet(el.dataset.projet, el));
  dom.surAction('[data-action="pl-tout-interrompre-projet"]', 'click',
    (e, el) => toutInterrompreProjet(el.dataset.projet, el));
  dom.surAction('[data-action="pl-relancer-eteints"]', 'click',
    (e, el) => sidebarRelancerTousEteints(el));
  dom.surAction('[data-action="pl-relancer-actifs"]', 'click',
    (e, el) => sidebarRelancerActifs(el));
  dom.surAction('[data-action="pl-relancer-tous-ccl"]', 'click',
    (e, el) => sidebarRelancerTousCCL(el));
  dom.surAction('[data-action="pl-charger-ccw"]', 'click',
    () => sidebarChargerCcw());

  dom.surAction('[data-action="pl-demarrer-watcher-inbox"]', 'click',
    (e, el) => sidebarDemarrerWatcherInbox(el));
  dom.surAction('[data-action="pl-arreter-watcher-inbox"]', 'click',
    (e, el) => sidebarArreterWatcherInbox(el));

  dom.surAction('[data-action="pl-avancement"]', 'click',
    (e, el) => ouvrirAvancement(el.dataset.projet, Number(el.dataset.numero), el.dataset.labels));
  dom.surAction('[data-action="pl-fermer-avancement"]', 'click',
    () => fermerAvancement());

  // Issue #954, point 3 : CCW (délégué, aucune visibilité locale) garde le
  // chemin historique (interrompreEtRelancer, static/js/app.js) ; CCL bascule
  // sur la même séquence que « Redémarrer le watcher » ci-dessus.
  dom.surAction('[data-action="pl-interrompre-relancer"]', 'click',
    (e, el) => (el.dataset.windows === '1'
      ? appelerAncien('interrompreEtRelancer', el.dataset.projet, Number(el.dataset.numero))
      : redemarrerWatcherAvecRelance(el.dataset.projet, el)));
  dom.surAction('[data-action="pl-ccw-relancer"]', 'click',
    (e, el) => ccwRedemarrerProjet(el.dataset.projet, el));
  dom.surAction('[data-action="pl-ccw-nettoyer"]', 'click',
    (e, el) => ccwNettoyerVerrous(el.dataset.projet, el));

  dom.surAction('[data-action="pl-notif-toggle"]', 'change',
    (e, el) => toggleLabelNotif(el.dataset.projet, Number(el.dataset.numero), el.dataset.label, el));
}

/** Point d'entrée, appelé une fois par index.js. */
export function initPanneauLateral() {
  installerDelegationPanneau();
  rafraichirWatchersPartages();
  setInterval(rafraichirWatchersPartages, 30000);

  // Démarrage/arrêt du panneau : abonnement direct au store (issue #632), à
  // la place de l'ancien appel via le pont depuis onglets.js (qui visait des
  // globales demarrerPanneauLateral/arreterPanneauLateral jamais publiées par
  // app.js — cf. rapport de clôture). Cet abonnement doit être posé AVANT que
  // index.js n'active l'onglet par défaut (voir onglets.js#activerOngletParDefaut).
  store.abonnerCle('ongletActif', (nom) => {
    if (nom === 'resultats') demarrerPanneauLateral(); else arreterPanneauLateral();
  });
  // Rafraîchissement à chaque transition d'issue /stream (issue #375) :
  // abonnement direct au store, remplace l'appel `appelerAncien` fait
  // auparavant par resultats.js (communication de module à module par le pont
  // — issue #632).
  store.abonnerCle('derniereNotifIssue', () => rafraichirPanneauLateralResultats());

  // Points d'entrée encore appelés par app.js (classique, ne peut pas
  // importer ce module) — exposés en globales, voir socle/pont.js §6.4 pour
  // le principe (ici dans le sens inverse : socle exposé à l'ancien).
  window.rafraichirPanneauLateralResultats = rafraichirPanneauLateralResultats;
  window.majBoutonTesterSonActif = majBoutonTesterSonActif;
  // Appelée par interrompreEtRelancer() (static/js/app.js) côté CCL.
  window.sidebarRelancerWatcherCCL = sidebarRelancerWatcherCCL;
}
