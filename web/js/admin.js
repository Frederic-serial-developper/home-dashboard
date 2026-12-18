/**
 * Quai — interface d'admin, pensée pour le doigt : réglages simples et état du serveur.
 *
 * Deux usages :
 * - **écran** (mode `screen`) : sur le Pi, par un appui long sur l'heure (ou à l'adresse /admin).
 *   Se referme seule après 3 minutes sans toucher l'écran. L'onglet « Téléphones » associe
 *   un téléphone par QR code et liste les téléphones associés.
 *   L'onglet « Thème » choisit l'apparence de l'écran dans un carrousel de vignettes qu'on fait
 *   défiler d'un glissement du doigt (ou avec les flèches et les points).
 * - **téléphone** (mode `phone`) : page /telephone, avec une télécommande de l'écran.
 *
 * Chaque changement est appliqué tout de suite et enregistré dans config.toml
 * (regroupé après un court délai, pour les appuis répétés sur + / −).
 * @module admin
 */

import * as L from './lib.js';
import { qrSvg } from './qr.js';

const SAVE_DELAY_MS = 700;
const IDLE_MS = 180_000;
const HEALTH_POLL_MS = 5_000;
const CONFIRM_MS = 4_000;
const PAIRING_POLL_MS = 1_500;
const REMOTE_RELOAD_MS = 1_500;   // l'écran signale son nouvel état en moins d'une seconde
const PHONE_POLL_MS = 3_000;      // téléphone : l'état de l'écran reste à jour
/** Délais maximaux des opérations longues : git fetch (30 s), tests de la mise à jour (120 s). */
const SLOW_TIMEOUT_MS = { 'api/admin/update/check': 60_000, 'api/admin/update/install': 240_000 };

const esc = L.escapeHtml;

/** Actions refusées quand l'admin est ouverte depuis un appareil non associé. */
const WRITE_ACTIONS = new Set(['toggle', 'choice', 'time', 'restart', 'kiosk', 'update-check', 'update-install',
  'remote', 'pair-start', 'revoke']);
const READ_ONLY_TEXT = 'Lecture seule : associez ce téléphone depuis l\'écran du Pi (Admin › Téléphones).';

/** Vrai si l'admin est consultée depuis un appareil non associé (le serveur refuse alors les modifications). */
const readOnly = () => !!admin.data?.system?.read_only;
/** Vrai sur la page du téléphone (et non sur l'écran du Pi). */
const isPhone = () => admin.mode === 'phone';

const ICONS = {
  phone: '<rect x="6" y="2.5" width="12" height="19" rx="2.5"/><path d="M10.5 18.5h3"/>',
  remote: '<rect x="7" y="2.5" width="10" height="19" rx="3"/><circle cx="12" cy="8" r="2"/><path d="M10 14h.01M14 14h.01M10 17h.01M14 17h.01"/>',
  settings: '<path d="M4 7h10M18 7h2M4 17h4M12 17h8"/><circle cx="16" cy="7" r="2"/><circle cx="10" cy="17" r="2"/>',
  status: '<path d="M3 12h4l3-7 4 14 3-7h4"/>',
  maintenance: '<path d="M14.7 6.3a4 4 0 0 0-5.4 5.4L3 18l3 3 6.3-6.3a4 4 0 0 0 5.4-5.4l-2.5 2.5-2.4-.6-.6-2.4z"/>',
  train: '<rect x="5" y="3" width="14" height="14" rx="3"/><path d="M5 11h14M9 21l-2-4M15 21l2-4"/><circle cx="9" cy="14" r=".6"/><circle cx="15" cy="14" r=".6"/>',
  back: '<path d="M9 14l-5-5 5-5"/><path d="M4 9h10a6 6 0 0 1 0 12h-3"/>',
  switch: '<path d="M4 8h14l-4-4M20 16H6l4 4"/>',
  home: '<path d="M3 11.5L12 4l9 7.5M5.5 9.5V20h13V9.5"/>',
  sun: '<path d="M12 3v2M12 19v2M4.2 4.2l1.4 1.4M18.4 18.4l1.4 1.4M3 12h2M19 12h2M4.2 19.8l1.4-1.4M18.4 5.6l1.4-1.4"/><circle cx="12" cy="12" r="4"/>',
  moon: '<path d="M20 14.5A8 8 0 0 1 9.5 4a8 8 0 1 0 10.5 10.5z"/>',
  refresh: '<path d="M20 11a8 8 0 1 0-2.3 5.7M20 5v6h-6"/>',
  screen: '<rect x="3" y="4" width="18" height="13" rx="2"/><path d="M8 21h8M12 17v4"/>',
};
const svg = (name) => `<svg viewBox="0 0 24 24" aria-hidden="true">${ICONS[name]}</svg>`;

const admin = {
  el: null,
  hooks: null,
  /** `screen` (écran du Pi) ou `phone` (page /telephone). */
  mode: 'screen',
  /** Clé du téléphone associé, jointe à chaque requête (en-tête X-Quai-Phone). */
  token: '',
  /** Identifiant de la page de l'écran : l'écho de ses propres réglages (événement « config ») est ignoré. */
  client: '',
  open: false,
  tab: 'settings',
  data: null,
  /** Météo actuelle, pour le résumé de la télécommande (téléphone). */
  weather: null,
  error: '',
  /** Réglages modifiés à l'écran mais pas encore envoyés au serveur. */
  pending: {},
  saving: false,
  saveTimer: 0,
  idleTimer: 0,
  pollTimer: 0,
  toastTimer: 0,
  /** Bouton qui attend un second toucher pour confirmer (`restart`, `kiosk`), et jusqu'à quand. */
  confirm: { action: '', until: 0 },
  restarting: false,
  /** Mise à jour : `busy` ('' | 'check' | 'install'), dernier résultat de recherche, dernière erreur. */
  update: { busy: '', result: null, error: '', details: '' },
  restartText: '',
  /** QR code d'association affiché sur l'écran : `{ url, svg, error }` ou `null`. */
  pairing: null,
  pairingTimer: 0,
  /** Commande de télécommande en cours d'envoi. */
  sending: '',
  /** Défilement du carrousel des thèmes, gardé d'un rendu à l'autre (null : sur le thème choisi). */
  themeScroll: null,
};

/**
 * @param {{onSaved: () => void, onRestart: () => void, onRefresh: () => Promise<void>,
 *   onReload?: () => void}} hooks
 * @param {{mode?: 'screen' | 'phone', token?: string, client?: string}} [options]
 */
export function installAdmin(hooks, { mode = 'screen', token = '', client = '' } = {}) {
  admin.hooks = hooks;
  admin.mode = mode;
  admin.token = token;
  admin.client = client;
  admin.el = document.querySelector('.js-admin');
  admin.el.addEventListener('click', onClick);
  admin.el.addEventListener('pointerdown', armIdle, { passive: true });
}

export const isAdminOpen = () => admin.open;

/** Dernières données reçues (`/api/admin`), ou `null`. */
export const adminData = () => admin.data;

/** Recharge les données si l'admin est ouverte (réglages changés depuis un téléphone…). */
export function refreshAdmin() {
  if (admin.open) load();
}

export function openAdmin() {
  if (admin.open) return;
  admin.open = true;
  admin.tab = isPhone() ? 'remote' : 'settings';
  admin.confirm.until = 0;
  admin.themeScroll = null;
  admin.update = { busy: '', result: null, error: '', details: '' };
  admin.el.hidden = false;
  admin.el.setAttribute('aria-hidden', 'false');
  // Une image plus tard, pour que la transition d'ouverture se joue.
  requestAnimationFrame(() => document.body.classList.add('admin-open'));
  render();
  load();
  armIdle();
  clearInterval(admin.pollTimer);
  admin.pollTimer = setInterval(() => { if (admin.tab !== 'settings') load(); }, isPhone() ? PHONE_POLL_MS : HEALTH_POLL_MS);
}

export function closeAdmin() {
  if (!admin.open || isPhone()) return;
  if (Object.keys(admin.pending).length) save();
  if (admin.pairing) cancelPairing();
  admin.open = false;
  clearTimeout(admin.idleTimer);
  clearInterval(admin.pollTimer);
  document.body.classList.remove('admin-open');
  admin.el.setAttribute('aria-hidden', 'true');
  setTimeout(() => { if (!admin.open) admin.el.hidden = true; }, 300);
}

function armIdle() {
  clearTimeout(admin.idleTimer);
  if (admin.open && !isPhone()) admin.idleTimer = setTimeout(closeAdmin, IDLE_MS);
}

// ───────────────────────────── Échanges avec le serveur ─────────────────────────────

function authHeaders(extra = {}) {
  return admin.token ? { ...extra, 'X-Quai-Phone': admin.token } : extra;
}

async function postJson(path, payload) {
  const response = await L.fetchWithTimeout(path, {
    method: 'POST',
    cache: 'no-store',
    headers: authHeaders({ 'Content-Type': 'application/json' }),
    body: JSON.stringify(payload),
    timeoutMs: SLOW_TIMEOUT_MS[path] || L.REQUEST_TIMEOUT_MS,
  }).catch((error) => {
    // Délai dépassé (« AbortError » sur les navigateurs qui ignorent la raison de l'annulation).
    const timeout = error.name === 'TimeoutError' || error.name === 'AbortError';
    throw new Error(timeout ? 'Le Pi ne répond pas' : 'Serveur injoignable');
  });
  let data = {};
  try { data = response.json(); } catch { /* réponse vide ou non JSON */ }
  if (!response.ok) throw Object.assign(new Error(data.error || `HTTP ${response.status}`), { details: data.details || '' });
  return data;
}

async function load() {
  try {
    const response = await L.fetchWithTimeout('api/admin', { cache: 'no-store', headers: authHeaders() });
    if (!response.ok) throw new Error(`HTTP ${response.status}`);
    admin.data = response.json();
    admin.error = '';
    if (isPhone()) {
      admin.weather = await L.fetchWithTimeout('api/weather', { cache: 'no-store' })
        .then((r) => r.json()).catch(() => admin.weather);
    }
    checkPaired();
  } catch {
    admin.error = 'Serveur injoignable';
  }
  render();
}

function change(key, value) {
  admin.pending[key] = value;
  render();
  clearTimeout(admin.saveTimer);
  admin.saveTimer = setTimeout(save, SAVE_DELAY_MS);
}

async function save() {
  clearTimeout(admin.saveTimer);
  const changes = admin.pending;
  if (!Object.keys(changes).length) return;
  admin.pending = {};
  admin.saving = true;
  render();
  try {
    const result = await postJson('api/admin/settings', admin.client ? { changes, client: admin.client } : { changes });
    if (admin.data) admin.data.settings = { values: result.values, slots: result.slots };
    toast(result.saved ? 'Enregistré' : 'Appliqué (mode démo : non enregistré)', 'ok');
    admin.hooks.onSaved();
  } catch (error) {
    toast(error.message || 'Échec de l\'enregistrement', 'bad');
    load();
  }
  admin.saving = false;
  render();
}

/** Ferme le navigateur plein écran : l'écran revient au bureau (relance : `kiosk.sh start`). */
async function closeKiosk() {
  try {
    await postJson('api/admin/close-kiosk', {});
    // Si l'admin est ouverte depuis un autre appareil, la page reste là : on le dit.
    toast('Affichage fermé', 'ok');
  } catch (error) {
    toast(error.message || 'Fermeture impossible', 'bad');
  }
}

/** Premier toucher : arme la confirmation ; second toucher dans les 4 s : agit. */
function confirmThen(action, run) {
  if (admin.confirm.action === action && Date.now() < admin.confirm.until) {
    admin.confirm.until = 0;
    render();
    run();
  } else {
    admin.confirm = { action, until: Date.now() + CONFIRM_MS };
    render();
    setTimeout(render, CONFIRM_MS + 50);
  }
}

/** Étape 1 : `git fetch` et liste des nouveautés (rien n'est modifié). */
async function checkUpdate() {
  admin.update = { busy: 'check', result: null, error: '', details: '' };
  render();
  try {
    admin.update.result = await postJson('api/admin/update/check', {});
  } catch (error) {
    admin.update.error = error.message || 'Recherche impossible';
    admin.update.details = error.details || '';
  }
  admin.update.busy = '';
  render();
}

/** Étape 2 : installation, tests, puis redémarrage (ou retour arrière si les tests échouent). */
async function installUpdate() {
  admin.update.busy = 'install';
  admin.update.error = '';
  render();
  try {
    const result = await postJson('api/admin/update/install', {});
    admin.restarting = true;
    admin.restartText = result.deploy_changed
      ? `Mise à jour installée (${result.current}). Redémarrage… Pensez à lancer ./deploy/update.sh en SSH.`
      : `Mise à jour installée (${result.current}). Redémarrage… l'écran se rechargera tout seul.`;
    render();
    admin.hooks.onRestart();
  } catch (error) {
    admin.update = { busy: '', result: null, error: error.message || 'Mise à jour impossible', details: error.details || '' };
    render();
  }
}

async function restart() {
  admin.restarting = true;
  admin.restartText = '';
  render();
  try {
    await postJson('api/admin/restart', {});
    admin.hooks.onRestart();
  } catch (error) {
    admin.restarting = false;
    toast(error.message || 'Redémarrage impossible', 'bad');
    render();
  }
}

// ───────────────────────────── Téléphones (écran du Pi) ─────────────────────────────

/** Affiche un nouveau QR code d'association (valable 2 minutes, usage unique). */
async function startPairing() {
  admin.pairing = { url: '', svg: '', error: '' };
  render();
  try {
    const result = await postJson('api/admin/pair/start', {});
    admin.pairing = { url: result.url, svg: qrSvg(result.url), error: '' };
    if (admin.data) admin.data.pairing = result;
    admin.pairing.deadline = Date.now() + result.expires_in * 1000;
    admin.pairing.total = result.expires_in;
  } catch (error) {
    admin.pairing = { url: '', svg: '', error: error.message || 'Association impossible' };
  }
  clearInterval(admin.pairingTimer);
  admin.pairingTimer = setInterval(() => {
    if (!admin.pairing) return;
    render();
    load();
  }, PAIRING_POLL_MS);
  render();
}

function cancelPairing() {
  clearInterval(admin.pairingTimer);
  if (admin.pairing?.url) postJson('api/admin/pair/cancel', {}).catch(() => {});
  admin.pairing = null;
  render();
}

/** Le téléphone a envoyé le code : on ferme le QR code et on l'annonce. */
function checkPaired() {
  const paired = admin.data?.pairing?.paired;
  if (admin.pairing?.url && paired) {
    clearInterval(admin.pairingTimer);
    admin.pairing = null;
    toast(`« ${paired} » associé`, 'ok');
  }
}

async function revoke(id) {
  try {
    const result = await postJson('api/admin/phones/revoke', { id });
    if (admin.data) admin.data.phones = result.phones;
    toast('Téléphone retiré', 'ok');
  } catch (error) {
    toast(error.message || 'Retrait impossible', 'bad');
  }
  render();
}

// ───────────────────────────── Télécommande (téléphone) ─────────────────────────────

const REMOTE_DONE = {
  peek: 'Trains affichés sur l\'écran', unpeek: 'Retour à l\'affichage normal', switch: 'Direction changée',
  refresh: 'Données rafraîchies', reload: 'Écran rechargé',
  end_slot: 'Trains terminés, écran d\'accueil', resume_slot: 'Trains réaffichés',
};

async function sendRemote(action, value) {
  if (admin.sending) return;
  admin.sending = action;
  render();
  try {
    const result = await postJson('api/admin/remote', value === undefined ? { action } : { action, value });
    if (admin.data) admin.data.screen = result.screen;
    toast(action === 'dim' ? (value ? 'Écran assombri' : 'Écran rallumé') : REMOTE_DONE[action], 'ok');
  } catch (error) {
    toast(error.message || 'Commande impossible', 'bad');
  }
  admin.sending = '';
  render();
  // L'écran met à jour son état (aperçu, luminosité) : on le relit un instant plus tard.
  setTimeout(load, REMOTE_RELOAD_MS);
}

function toast(text, kind) {
  const el = admin.el.querySelector('.js-admin-toast');
  el.textContent = text;
  el.className = `adm-toast adm-toast--${kind} is-shown js-admin-toast`;
  clearTimeout(admin.toastTimer);
  admin.toastTimer = setTimeout(() => el.classList.remove('is-shown'), 2500);
}

// ───────────────────────────── Interactions ─────────────────────────────

function onClick(event) {
  const target = event.target.closest('[data-adm]');
  if (!target || target.disabled) return;
  const { adm, key, value, step, action } = target.dataset;
  if (readOnly() && WRITE_ACTIONS.has(adm)) {
    toast(READ_ONLY_TEXT, 'bad');
    return;
  }
  const values = currentValues();
  switch (adm) {
    case 'close': closeAdmin(); break;
    case 'tab':
      admin.tab = value;
      admin.confirm.until = 0;
      admin.themeScroll = null;
      render();
      if (value !== 'settings') load();
      if (isPhone()) window.scrollTo(0, 0);
      break;
    case 'toggle': change(key, !values[key]); break;
    case 'choice': change(key, value); break;
    case 'themes-step': scrollThemes(target, Number(value)); break;
    case 'themes-go': scrollThemes(target, 0, Number(value)); break;
    case 'time': {
      const [part, delta] = step.split(':');
      change(key, L.shiftTime(values[key], part, Number(delta)));
      break;
    }
    case 'refresh':
      target.disabled = true;
      admin.hooks.onRefresh().then(() => { toast('Données mises à jour', 'ok'); load(); });
      break;
    case 'reload':
      // Depuis le téléphone, c'est l'écran du Pi qu'on recharge.
      if (isPhone()) sendRemote('reload');
      else window.location.reload();
      break;
    case 'remote': sendRemote(action, value === undefined ? undefined : value === 'true'); break;
    case 'pair-start': startPairing(); break;
    case 'pair-cancel': cancelPairing(); break;
    case 'revoke': confirmThen(`revoke:${value}`, () => revoke(value)); break;
    case 'restart': confirmThen('restart', restart); break;
    case 'kiosk': confirmThen('kiosk', closeKiosk); break;
    case 'update-check': if (!admin.update.busy) checkUpdate(); break;
    case 'update-install': if (!admin.update.busy) confirmThen('update-install', installUpdate); break;
    default: break;
  }
}

function currentValues() {
  return { ...(admin.data?.settings?.values || {}), ...admin.pending };
}

// ───────────────────────────── Rendu ─────────────────────────────

/** Onglets : identifiant, libellé, rendu. */
function tabList() {
  if (isPhone()) {
    return [['remote', 'Télécommande', remoteHtml], ['settings', 'Réglages', settingsHtml],
      ['status', 'État', statusHtml], ['maintenance', 'Maintenance', maintenanceHtml]];
  }
  const tabs = [['settings', 'Réglages', settingsHtml], ['theme', 'Thème', themeTabHtml], ['status', 'État', statusHtml]];
  // Associer un téléphone ne se fait que sur l'écran du Pi.
  if (admin.data?.system?.role !== 'viewer') tabs.push(['phones', 'Téléphones', phonesHtml]);
  tabs.push(['maintenance', 'Maintenance', maintenanceHtml]);
  return tabs;
}

function render() {
  if (!admin.el) return;
  const list = tabList();
  if (!list.some(([id]) => id === admin.tab)) admin.tab = list[0][0];
  const tabs = list.map(([id, label]) => `
    <button class="adm-tab tap${admin.tab === id ? ' is-active' : ''}" data-adm="tab" data-value="${id}"
      role="tab" aria-selected="${admin.tab === id}">${isPhone() ? svg(id) : ''}<span>${label}</span></button>`).join('');
  let content;
  if (admin.restarting) content = restartingHtml();
  else if (admin.update.busy === 'install') content = busyHtml('Installation de la mise à jour… vérification par les tests.');
  else if (!admin.data) content = `<div class="adm-empty">${esc(admin.error || 'Chargement…')}</div>`;
  else content = list.find(([id]) => id === admin.tab)[2]();
  const html = isPhone() ? `
    <header class="adm-head adm-head--phone">${phoneHeadHtml(list)}</header>
    <div class="adm-body">${content}</div>
    <nav class="adm-tabbar" role="tablist">${tabs}</nav>` : `
    <header class="adm-head">
      <h2>Admin</h2>
      <div class="adm-tabs" role="tablist">${tabs}</div>
      <button class="adm-close tap" data-adm="close" aria-label="Fermer">
        <svg viewBox="0 0 24 24" aria-hidden="true"><path d="M6 6l12 12M18 6L6 18"/></svg>
      </button>
    </header>
    <div class="adm-body">${content}</div>${admin.pairing ? pairingHtml() : ''}`;
  const root = admin.el.querySelector('.js-admin-root');
  if (root.__html !== html) {
    const scroll = root.querySelector('.adm-body')?.scrollTop || 0;
    root.innerHTML = html;
    root.__html = html;
    const body = root.querySelector('.adm-body');
    if (body) body.scrollTop = scroll;
    setupCarousel(root);
  }
}

function toggleHtml(key, label, hint, values) {
  const on = !!values[key];
  return `
    <button class="adm-row adm-row--toggle tap" data-adm="toggle" data-key="${key}" role="switch" aria-checked="${on}"${readOnly() ? ' disabled' : ''}>
      <span class="adm-row__text"><b>${esc(label)}</b>${hint ? `<small>${esc(hint)}</small>` : ''}</span>
      <span class="adm-switch${on ? ' is-on' : ''}" aria-hidden="true"><i></i></span>
    </button>`;
}

function timeHtml(key, label, values, disabled) {
  const [h, m] = (values[key] || '00:00').split(':');
  const btn = (step, sign, aria) => `<button class="adm-step tap" data-adm="time" data-key="${key}"
    data-step="${step}" aria-label="${aria}"${disabled ? ' disabled' : ''}>${sign}</button>`;
  return `
    <div class="adm-row${disabled ? ' is-disabled' : ''}">
      <span class="adm-row__text"><b>${esc(label)}</b></span>
      <span class="adm-time">
        ${btn('h:-1', '−', 'Une heure de moins')}<span class="adm-time__v">${h}</span>${btn('h:1', '+', 'Une heure de plus')}
        <span class="adm-time__sep">:</span>
        ${btn('m:-1', '−', '5 minutes de moins')}<span class="adm-time__v">${m}</span>${btn('m:1', '+', '5 minutes de plus')}
      </span>
    </div>`;
}

function choiceHtml(key, label, hint, options, values) {
  const buttons = options.map(([value, text]) => `
    <button class="adm-seg tap${values[key] === value ? ' is-active' : ''}" data-adm="choice" data-key="${key}"
      data-value="${esc(value)}" aria-pressed="${values[key] === value}"${readOnly() ? ' disabled' : ''}>${esc(text)}</button>`).join('');
  return `
    <div class="adm-row adm-row--stack">
      <span class="adm-row__text"><b>${esc(label)}</b>${hint ? `<small>${esc(hint)}</small>` : ''}</span>
      <span class="adm-segs">${buttons}</span>
    </div>`;
}

/** Thèmes proposés : identifiant, nom, description (noms identiques à THEME_NAMES de quai/config.py). */
const THEME_CHOICES = [
  ['classique', 'Classique', 'Fond sombre, halo aux couleurs de la météo'],
  ['ciel', 'Ciel', 'Couleurs du ciel du moment, étoiles la nuit, course du soleil, année de l\'éphéméride'],
  ['aurore', 'Aurore', 'Aurore boréale qui ondule sous les étoiles ; elle pâlit par temps couvert'],
  ['fenetre', 'Fenêtre', 'La ville derrière une vitre, avec la météo réelle : pluie, neige, brouillard, orage'],
  ['palettes', 'Palettes', 'Tableau de gare : l\'heure, la date et l\'éphéméride sur des volets qui basculent'],
  ['orbite', 'Orbite', 'L\'heure en orbite : le soleil sur l\'anneau du jour, du vrai lever au vrai coucher'],
  ['neon', 'Néon', 'Soleil couchant rétro, sol quadrillé qui défile, heure en tube néon'],
];

const CHEVRON = {
  prev: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M15 5l-7 7 7 7"/></svg>',
  next: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M9 5l7 7-7 7"/></svg>',
};

/** Vignette d'un thème, dessinée en CSS (voir .adm-theme__preview--…). */
function themePreviewHtml(id) {
  const time = id === 'palettes'
    ? '<b class="adm-theme__flaps"><span>1</span><span>6</span><em>:</em><span>3</span><span>1</span></b>'
    : '<b>16:31</b>';
  return `<i class="adm-theme__arc"></i><i class="adm-theme__sun"></i>`
    + `<i class="adm-theme__fx adm-theme__fx--1"></i><i class="adm-theme__fx adm-theme__fx--2"></i>${time}`;
}

/**
 * Carrousel des thèmes : une carte par thème avec sa vignette (toute la carte est la cible tactile).
 * On le parcourt en glissant le doigt vers la gauche ou la droite, ou avec les flèches et les points.
 */
function themeCardsHtml(values, title) {
  const current = values['general.theme'] || 'classique';
  const cards = THEME_CHOICES.map(([id, name, hint]) => `
    <button class="adm-theme tap${current === id ? ' is-active' : ''}" data-adm="choice" data-key="general.theme"
      data-value="${id}" aria-pressed="${current === id}"${readOnly() ? ' disabled' : ''}>
      <span class="adm-theme__preview adm-theme__preview--${id}" aria-hidden="true">${themePreviewHtml(id)}</span>
      <span class="adm-theme__text"><b>${esc(name)}</b><small>${esc(hint)}</small></span>
      <span class="adm-theme__check" aria-hidden="true"></span>
    </button>`).join('');
  const dots = THEME_CHOICES.map(([id, name], i) => `<button class="adm-dot tap${current === id ? ' is-current' : ''}"
    data-adm="themes-go" data-value="${i}" aria-label="Voir le thème ${esc(name)}"><i></i></button>`).join('');
  return `
    <div class="adm-carousel">
      <div class="adm-carousel__head">
        <h3>${esc(title)}</h3>
        <div class="adm-carousel__nav">
          <button class="adm-step adm-arrow tap" data-adm="themes-step" data-value="-1" aria-label="Thèmes précédents">${CHEVRON.prev}</button>
          <span class="adm-dots">${dots}</span>
          <button class="adm-step adm-arrow tap" data-adm="themes-step" data-value="1" aria-label="Thèmes suivants">${CHEVRON.next}</button>
        </div>
      </div>
      <div class="adm-themes js-themes">${cards}</div>
    </div>`;
}

// ───────────────────────────── Carrousel des thèmes ─────────────────────────────

/** Écart entre deux cartes (largeur d'une carte et de l'espace qui la suit), en pixels. */
function carouselStep(el) {
  const cards = el.children;
  return cards.length > 1 ? cards[1].offsetLeft - cards[0].offsetLeft : el.clientWidth;
}

/** Après un rendu : position conservée (ou carte du thème choisi), points et flèches à jour, glisser. */
function setupCarousel(root) {
  const el = root.querySelector('.js-themes');
  if (!el) return;
  if (admin.themeScroll === null) {
    const index = [...el.children].findIndex((card) => card.classList.contains('is-active'));
    el.scrollLeft = Math.max(0, index) * carouselStep(el);
  } else {
    el.scrollLeft = admin.themeScroll;
  }
  admin.themeScroll = el.scrollLeft;
  syncCarousel(el);
  el.addEventListener('scroll', () => {
    admin.themeScroll = el.scrollLeft;
    syncCarousel(el);
  }, { passive: true });
  installDrag(el);
}

/** Points des cartes visibles mis en avant ; flèches inactives aux extrémités. */
function syncCarousel(el) {
  const box = el.closest('.adm-carousel');
  const left = el.scrollLeft;
  const width = el.clientWidth;
  const dots = box.querySelectorAll('.adm-dot');
  [...el.children].forEach((card, i) => {
    const start = card.offsetLeft - left;
    const visible = start > -card.offsetWidth / 2 && start + card.offsetWidth / 2 < width;
    dots[i]?.classList.toggle('is-visible', visible);
  });
  const [prev, next] = box.querySelectorAll('.adm-arrow');
  prev.disabled = left <= 1;
  next.disabled = left >= el.scrollWidth - width - 1;
}

/** Flèches : d'une page (les cartes visibles) ; point : jusqu'à la carte de ce thème. */
function scrollThemes(target, delta, index) {
  const el = target.closest('.adm-carousel')?.querySelector('.js-themes');
  if (!el) return;
  const step = carouselStep(el);
  const page = Math.max(1, Math.floor((el.clientWidth + 1) / step));
  const at = Math.round(el.scrollLeft / step);
  const to = index === undefined ? at + delta * page : index;
  const max = el.scrollWidth - el.clientWidth;
  el.scrollTo({ left: Math.max(0, Math.min(max, to * step)), behavior: 'smooth' });
}

/**
 * Glisser à la souris (ou avec un écran tactile vu comme une souris) : le doigt sur l'écran tactile
 * fait défiler nativement. Un glissement ne choisit pas le thème sous le doigt.
 */
function installDrag(el) {
  let drag = null;
  el.addEventListener('pointerdown', (event) => {
    if (event.pointerType === 'touch' || event.button !== 0) return;
    drag = { x: event.clientX, left: el.scrollLeft, moved: false, id: event.pointerId };
  });
  el.addEventListener('pointermove', (event) => {
    if (!drag) return;
    const dx = event.clientX - drag.x;
    if (!drag.moved && Math.abs(dx) < 8) return;
    if (!drag.moved) {
      drag.moved = true;
      el.classList.add('is-dragging');
      try { el.setPointerCapture(drag.id); } catch { /* pointeur déjà relâché */ }
    }
    el.scrollLeft = drag.left - dx;
  });
  const end = (event) => {
    if (!drag) return;
    const { moved, x, left } = drag;
    drag = null;
    if (!moved) return;
    el.classList.remove('is-dragging');
    el.__dragged = true;
    setTimeout(() => { el.__dragged = false; }, 400);
    const step = carouselStep(el);
    const dx = event.clientX - x;
    const from = Math.round(left / step);
    let to = Math.round(el.scrollLeft / step);
    // Un petit geste suffit pour passer à la carte suivante.
    if (to === from && Math.abs(dx) > step * 0.12) to = from + (dx < 0 ? 1 : -1);
    const max = el.scrollWidth - el.clientWidth;
    el.scrollTo({ left: Math.max(0, Math.min(max, to * step)), behavior: 'smooth' });
  };
  el.addEventListener('pointerup', end);
  el.addEventListener('pointercancel', () => {
    drag = null;
    el.classList.remove('is-dragging');
  });
  el.addEventListener('click', (event) => {
    if (!el.__dragged) return;
    el.__dragged = false;
    event.preventDefault();
    event.stopPropagation();
  }, true);
}

/** Onglet Thème de l'écran du Pi. */
function themeTabHtml() {
  const v = currentValues();
  const status = readOnly() ? READ_ONLY_TEXT
    : admin.saving ? 'Enregistrement…' : (Object.keys(admin.pending).length ? 'Modifié' : '');
  return `
    <section class="adm-group">
      ${themeCardsHtml(v, 'Thème de l\'écran')}
    </section>
    <p class="adm-foot">${esc(status) || 'Le thème change tout de suite, sur l\'écran et pour tous les téléphones.'}</p>`;
}

/** En-tête de la page du téléphone : titre de l'onglet et état de la connexion. */
function phoneHeadHtml(list) {
  const title = admin.tab === 'remote' ? 'Quai' : list.find(([id]) => id === admin.tab)[1];
  const system = admin.data?.system;
  const screen = admin.data?.screen;
  let dot = 'ok';
  let text;
  if (!admin.data) {
    dot = admin.error ? 'bad' : 'busy';
    text = admin.error || 'Connexion…';
  } else if (system.read_only) {
    dot = 'warn';
    text = 'Lecture seule';
  } else {
    if (!screen?.connected) dot = 'warn';
    text = `${system.device || 'Écran du Pi'} · ${screen?.connected ? 'écran connecté' : 'écran injoignable'}`;
  }
  return `<h1>${esc(title)}</h1><p class="adm-sub adm-sub--${dot}"><i></i>${esc(text)}</p>`;
}

/** Onglet Télécommande du téléphone : état de l'écran et commandes. */
function remoteHtml() {
  const { screen, system, settings } = admin.data;
  const values = currentValues();
  const off = readOnly() || !screen?.connected;
  const commute = screen?.layout === 'commute';
  let mode;
  if (!screen?.connected) mode = 'Écran injoignable : vérifiez qu\'il est allumé';
  else if (screen.peek) mode = `Aperçu ${screen.peek} · 30 s`;
  else if (screen.ended) mode = `Écran d'accueil · trains ${screen.ended} terminés plus tôt`;
  else if (commute) mode = `Trajet${screen.slot ? ` · ${screen.slot}` : ''}`;
  else mode = `Écran d'accueil${screen.hint ? ` · ${screen.hint.toLowerCase()}` : ''}`;
  const w = admin.weather?.current;
  const pill = w ? `<span class="rc-now__pill">${esc(L.formatTemp(w.temp))} ${esc(w.label)}</span>` : '';
  const btn = (action, icon, label, hint, { cls = '', value, disabled = false } = {}) => `
    <button class="rc-btn tap${cls}" data-adm="remote" data-action="${action}"${value === undefined ? '' : ` data-value="${value}"`}
      ${off || disabled || admin.sending ? 'disabled' : ''}>${svg(icon)}<span>${esc(label)}<small>${esc(hint)}</small></span></button>`;
  const wide = { cls: ' rc-btn--wide rc-btn--hot' };
  let main;
  if (screen?.peek) {
    main = btn('unpeek', 'back', 'Revenir à l\'affichage normal', `Fin de l'aperçu ${screen.peek}`, wide);
  } else if (commute) {
    // Tout le monde est rentré : écran d'accueil jusqu'à la fin de la plage.
    main = btn('end_slot', 'home', 'Terminer les trains',
      `Écran d'accueil jusqu'à la fin de la plage${screen.slot ? ` ${screen.slot}` : ''}`, wide);
  } else if (screen?.ended) {
    main = btn('resume_slot', 'train', 'Reprendre les trains', `Réaffiche la plage ${screen.ended}`, wide);
  } else {
    main = btn('peek', 'train', 'Voir les trains', 'Affiche la plage choisie pendant 30 s', wide);
  }
  const slots = settings.slots || [];
  const lock = readOnly() ? `<div class="adm-lock"><b>Ce téléphone n'est pas associé</b>
    Sur l'écran du Pi : appui long sur l'heure, puis <b>Admin › Téléphones › Associer un téléphone</b>,
    et scannez le QR code.</div>` : '';
  return `
    ${lock}
    <div class="rc-now">
      <div><b>${esc(L.formatHM(new Date(), system.timezone))}</b><small>${esc(mode)}</small></div>${pill}
    </div>
    <section class="adm-group${readOnly() ? ' is-locked' : ''}">
      <h3>Télécommande</h3>
      <div class="rc-grid">
        ${main}
        ${btn('switch', 'switch', 'Direction', commute ? 'Autre sens pendant 30 s' : 'Aperçu de la prochaine plage')}
        ${btn('dim', screen?.dimmed ? 'sun' : 'moon', screen?.dimmed ? 'Rallumer' : 'Assombrir',
    screen?.dimmed ? 'L\'écran est assombri' : 'L\'écran est allumé', { value: !screen?.dimmed })}
        ${btn('refresh', 'refresh', 'Rafraîchir', 'Météo et trains')}
        ${btn('reload', 'screen', 'Recharger', 'La page de l\'écran')}
      </div>
    </section>
    <section class="adm-group">
      ${themeCardsHtml(values, 'Thème de l\'écran')}
    </section>
    <section class="adm-group">
      ${choiceHtml('preview.slot', 'Plage du bouton « Voir »', '', [['', 'Prochaine'], ...slots.map((s) => [s, s])], values)}
    </section>`;
}

/** Onglet Téléphones de l'écran du Pi : téléphones associés, et association d'un nouveau. */
function phonesHtml() {
  const phones = admin.data.phones || [];
  const nowMs = Date.now();
  const tz = admin.data.system.timezone;
  const rows = phones.map((p) => {
    const confirming = admin.confirm.action === `revoke:${p.id}` && nowMs < admin.confirm.until;
    return `
    <div class="adm-row adm-phone">
      ${svg('phone')}
      <span class="adm-row__text"><b>${esc(p.name)}</b>
        <small>Associé le ${esc(L.formatDay(p.created_at, tz))} · actif ${esc(L.agoText(p.last_seen, nowMs))}</small></span>
      <button class="adm-btn adm-btn--danger adm-btn--small tap${confirming ? ' is-confirm' : ''}" data-adm="revoke"
        data-value="${esc(p.id)}">${confirming ? 'Confirmer' : 'Retirer'}</button>
    </div>`;
  }).join('');
  return `
    <div class="adm-grid">
      <section class="adm-group">
        <h3>Téléphones associés</h3>
        ${rows || '<div class="adm-row"><span class="adm-row__text"><b>Aucun téléphone</b><small>Associez-en un avec le bouton à droite.</small></span></div>'}
        <p class="adm-foot">Un téléphone retiré repasse en lecture seule immédiatement.</p>
      </section>
      <section class="adm-group">
        <h3>Ajouter</h3>
        <button class="adm-btn adm-btn--primary tap" data-adm="pair-start">Associer un téléphone</button>
        <p class="adm-foot">Un QR code s'affiche 2 minutes ; le téléphone doit être sur le même Wi-Fi.
          Un téléphone associé peut modifier les réglages, piloter l'écran, redémarrer le service et
          installer une mise à jour.</p>
        <p class="adm-foot">Adresse : ${esc(admin.data.system.pairing_address)}/telephone</p>
      </section>
    </div>`;
}

/** Fenêtre du QR code d'association, par-dessus l'onglet Téléphones. */
function pairingHtml() {
  const p = admin.pairing;
  let body;
  if (p.error) {
    body = `<div class="pair__text"><h2>Association impossible</h2><p class="pair__error">${esc(p.error)}</p>
      <div class="pair__btns"><button class="adm-btn tap" data-adm="pair-cancel">Fermer</button></div></div>`;
  } else if (!p.url) {
    body = '<div class="pair__text"><h2>Préparation du code…</h2></div>';
  } else {
    const left = Math.max(0, Math.round((p.deadline - Date.now()) / 1000));
    const expired = left === 0;
    const clock = `${Math.floor(left / 60)}:${L.pad2(left % 60)}`;
    body = `
      <div class="pair__qr${expired ? ' is-expired' : ''}">${p.svg}</div>
      <div class="pair__text">
        <h2>Associer un téléphone</h2>
        <ol>
          <li>Ouvrez l'<b>appareil photo</b> du téléphone</li>
          <li>Visez ce code et touchez le lien</li>
          <li>Donnez un <b>nom</b> au téléphone</li>
        </ol>
        <div class="pair__timer">${expired ? '<span class="pair__expired">Code expiré</span>'
    : `<span class="pair__bar"><i style="transform:scaleX(${(left / (p.total || 120)).toFixed(3)})"></i></span>${clock}`}</div>
        <p class="pair__url">${esc(p.url.split('#')[0])} · usage unique</p>
        <div class="pair__btns">
          <button class="adm-btn tap" data-adm="pair-start">Nouveau code</button>
          <button class="adm-btn tap" data-adm="pair-cancel">Annuler</button>
        </div>
      </div>`;
  }
  return `<div class="pair"><div class="pair__card">${body}</div></div>`;
}

function settingsHtml() {
  const v = currentValues();
  const slots = admin.data.settings.slots || [];
  const nightOff = !v['night_mode.enabled'] || readOnly();
  const status = readOnly() ? READ_ONLY_TEXT
    : admin.saving ? 'Enregistrement…' : (Object.keys(admin.pending).length ? 'Modifié' : '');
  // Sur le téléphone (page qui défile), le thème est en tête des réglages ; l'écran a son onglet.
  const theme = isPhone() ? `<section class="adm-group">${themeCardsHtml(v, 'Thème')}</section>` : '';
  return `
    <div class="adm-grid">
      ${theme}
      <section class="adm-group">
        <h3>Mode nuit</h3>
        ${toggleHtml('night_mode.enabled', 'Assombrir la nuit', 'Un toucher rallume l\'écran 60 s', v)}
        ${timeHtml('night_mode.start', 'Début', v, nightOff)}
        ${timeHtml('night_mode.end', 'Fin', v, nightOff)}
        <h3 class="adm-subhead">Écran d'accueil</h3>
        ${toggleHtml('ephemeris.enabled', 'Éphéméride',
    'Faits marquants du jour sous l\'heure (Wikipédia)', v)}
      </section>
      <section class="adm-group">
        <h3>Affichage</h3>
        ${toggleHtml('general.show_seconds', 'Afficher les secondes', '', v)}
        ${toggleHtml('traffic.only_delays', 'Info trafic : retards et suppressions',
    'Masque les travaux et les simples informations', v)}
        ${toggleHtml('schedule.weekdays_only', 'Trains en semaine seulement',
    'Le samedi et le dimanche, l\'écran affiche l\'heure', v)}
        ${choiceHtml('preview.slot', 'Bouton « Voir » hors plage', 'Trains affichés 30 s depuis l\'écran d\'accueil',
    [['', 'Prochaine'], ...slots.map((s) => [s, s])], v)}
      </section>
    </div>
    <p class="adm-foot">${esc(status) || 'Les changements sont appliqués et enregistrés immédiatement.'}</p>`;
}

function statusHtml() {
  const { health, labels, system } = admin.data;
  const nowMs = Date.now();
  const sources = Object.entries(health.sources || {});
  const failing = sources.filter(([, s]) => s.last_error);
  const summary = failing.length
    ? `<div class="adm-summary adm-summary--bad"><i></i><span><b>${failing.length === 1 ? 'Une source en erreur' : `${failing.length} sources en erreur`}</b>
        <small>${esc(failing.map(([k]) => labels[k] || k).join(', '))}</small></span></div>`
    : `<div class="adm-summary adm-summary--ok"><i></i><span><b>Tout fonctionne</b>
        <small>Dernière vérification ${esc(L.agoText(health.now, nowMs))}</small></span></div>`;
  const rows = sources.map(([key, s]) => `
    <li class="adm-src${s.last_error ? ' adm-src--bad' : ''}">
      <span class="adm-src__name">${esc(labels[key] || key)}</span>
      <span class="adm-src__state">${s.last_error ? esc(s.last_error) : `OK · ${esc(L.agoText(s.last_success, nowMs))}`}</span>
    </li>`).join('');
  const address = L.adminAddress(system);
  // Un appareil non associé ne reçoit ni la version de Python, ni le fichier de configuration.
  const info = [
    ['Version', `${health.version}${system.commit ? ` · ${system.commit}` : ''}${health.demo ? ' · démo' : ''}`],
    ['En marche depuis', L.durationText(health.uptime_s)],
    ['Clé PRIM', health.prim_key ? 'Renseignée' : 'Absente'],
    ['Adresse', address],
    ['Python', system.python],
    ['Configuration', readOnly() ? null : system.config_file || 'en mémoire (démo)'],
  ].filter(([, v]) => v !== null && v !== undefined && v !== '')
    .map(([k, v]) => `<div class="adm-info__row"><span>${esc(k)}</span><b>${esc(v)}</b></div>`).join('');
  return `
    <div class="adm-grid adm-grid--fill">
      <section class="adm-group adm-group--fill">
        <h3>Sources de données</h3>
        ${summary}
        <ul class="adm-srcs">${rows || '<li class="adm-src"><span class="adm-src__name">Aucune requête pour l\'instant</span></li>'}</ul>
        <p class="adm-note">Les trains ne sont interrogés que pendant les plages horaires.</p>
      </section>
      <section class="adm-group">
        <h3>Système</h3>
        <div class="adm-info">${info}</div>
      </section>
    </div>`;
}

/** Onglet Maintenance : actions à gauche, mise à jour à droite (boutons toujours visibles en bas). */
function maintenanceHtml() {
  const { system } = admin.data;
  const confirming = (action) => admin.confirm.action === action && Date.now() < admin.confirm.until;
  const dangerBtn = (action, label, enabled) => `
          <button class="adm-btn adm-btn--danger tap${confirming(action) ? ' is-confirm' : ''}" data-adm="${action}"
            ${enabled && !readOnly() ? '' : 'disabled'}>${confirming(action) ? 'Toucher encore pour confirmer' : label}</button>`;
  return `
    <div class="adm-grid adm-grid--fill">
      <section class="adm-group">
        <h3>Actions</h3>
        <div class="adm-actions">
          <button class="adm-btn tap" data-adm="refresh">Rafraîchir les données</button>
          <button class="adm-btn tap" data-adm="reload">Recharger l'écran</button>
          ${dangerBtn('restart', 'Redémarrer le service', system.can_restart)}
          ${isPhone() ? '' : dangerBtn('kiosk', 'Fermer l\'affichage', system.can_close_kiosk)}
        </div>
        <p class="adm-note">${readOnly() ? esc(READ_ONLY_TEXT) : 'Les actions en rouge demandent un second toucher.'}</p>
        ${isPhone() && !readOnly() ? '<p class="adm-note">« Fermer l\'affichage » n\'est possible que sur l\'écran du Pi.</p>' : ''}
      </section>
      <section class="adm-group adm-group--fill">
        <h3>Mise à jour</h3>
        ${updateHtml(system, confirming)}
      </section>
    </div>`;
}

function restartingHtml() {
  return busyHtml(admin.restartText || 'Redémarrage du service… l\'écran se rechargera tout seul.');
}

function busyHtml(text) {
  return `<div class="adm-empty"><span class="adm-spinner" aria-hidden="true"></span>${esc(text)}</div>`;
}

/** Nombre de nouveautés listées : la liste doit laisser les boutons visibles. */
const UPDATE_LIST_MAX = 5;

/** Panneau « Mise à jour » de l'onglet Maintenance : contenu en haut, boutons collés en bas. */
function updateHtml(system, confirming) {
  if (!system.can_update) {
    return `<div class="adm-upd"><p class="adm-upd__msg">Mise à jour depuis l'écran indisponible :
      lancez ./deploy/update.sh en SSH.</p></div>`;
  }
  const u = admin.update;
  const r = u.result;
  let warning = system.deploy_pending ? 'Une mise à jour attend l\'installation : lancez ./deploy/update.sh en SSH.' : '';
  // La dernière version installée ne démarrait pas : le Pi est revenu tout seul à la précédente.
  const back = system.rolled_back;
  if (back && !warning) warning = L.rollbackText(back);
  let head;
  let body = '';
  if (u.busy === 'check') {
    head = '<p class="adm-upd__head"><span class="adm-spinner adm-spinner--s" aria-hidden="true"></span>Recherche…</p>';
  } else if (u.error) {
    head = `<p class="adm-upd__head adm-upd__head--bad">${esc(u.error)}</p>`;
    if (u.details) body = `<pre class="adm-upd__details">${esc(u.details)}</pre>`;
  } else if (r && !r.available) {
    head = `<p class="adm-upd__head adm-upd__head--ok">À jour <small>${esc(r.current)}</small></p>`;
  } else if (r) {
    if (r.deploy_changed) warning = 'Touche l\'installation (deploy/) : il faudra aussi lancer ./deploy/update.sh en SSH.';
    head = `<p class="adm-upd__head">${r.available === 1 ? 'Une nouveauté' : `${r.available} nouveautés`}
      <small>depuis ${esc(r.current)}</small></p>`;
    const max = UPDATE_LIST_MAX - (warning ? 1 : 0);
    const shown = r.commits.length > max ? max - 1 : max;
    const list = r.commits.slice(0, shown).map((c) => `
      <li><b>${esc(c.title)}</b><small>${esc(c.sha)} · ${esc(L.formatDay(c.date, system.timezone))}</small></li>`).join('');
    const more = r.commits.length > shown ? `<li class="adm-upd__more">… et ${r.commits.length - shown} autres</li>` : '';
    body = `<ul class="adm-upd__list">${list}${more}</ul>`;
  } else {
    head = `<p class="adm-upd__head">Version ${esc(system.commit || '?')}</p>`;
    body = '<p class="adm-upd__msg">Cherche les nouveautés sur git. Rien n\'est installé sans votre confirmation.</p>';
  }
  const warn = warning ? `<p class="adm-upd__msg adm-upd__msg--warn">${esc(warning)}</p>` : '';
  const checkLabel = r || u.error ? 'Revérifier' : 'Rechercher une mise à jour';
  const install = r && r.available ? `
      <button class="adm-btn adm-btn--danger adm-btn--wide tap${confirming('update-install') ? ' is-confirm' : ''}" data-adm="update-install">
        ${confirming('update-install') ? 'Toucher encore pour confirmer' : 'Installer'}</button>` : '';
  return `
    <div class="adm-upd">
      ${head}
      ${warn}
      <div class="adm-upd__body">${body}</div>
      <div class="adm-upd__bar">
        <button class="adm-btn tap" data-adm="update-check" ${u.busy || readOnly() ? 'disabled' : ''}>${checkLabel}</button>
        ${install}
      </div>
    </div>`;
}
