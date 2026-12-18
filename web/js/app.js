/**
 * Quai — orchestration de l'interface : chargement des données, rendu, interactions.
 *
 * Principes :
 * - L'horloge et les décomptes sont recalculés chaque seconde côté écran,
 *   sans attendre le serveur.
 * - Le DOM n'est modifié que si le HTML produit a changé (aucune fuite, peu de travail).
 * - En cas de coupure, les dernières données restent affichées avec leur date.
 * @module app
 */

import * as L from './lib.js';
import { icon, installIcons } from './icons.js';
import { closeAdmin, installAdmin, isAdminOpen, openAdmin, refreshAdmin } from './admin.js';
import { applyTheme, clockHtml, dateHtml, ephemerisHtml, renderThemes } from './theme.js';

const WEATHER_POLL_MS = 60_000;      // le serveur garde la météo 10 min en cache
const EPHEMERIS_POLL_MS = 10 * 60_000; // les faits ne changent qu'avec la date (cache serveur)
const CONFIG_POLL_MS = 60_000;       // détecte un redémarrage du serveur (mise à jour)
const RETRY_MS = 5_000;
const SHEET_TIMEOUT_MS = 30_000;     // un panneau se referme seul après 30 s
const WAKE_MS = 60_000;              // un toucher en mode nuit rallume 60 s
const PEEK_MS = 30_000;              // aperçu des trains hors plage : 30 s
const SWIPE_CLOSE_PX = 70;
const LONG_PRESS_MS = 1_500;         // appui long sur l'heure : admin
const RESTART_POLL_MS = 2_000;       // après un redémarrage, attente du nouveau serveur
const REMOTE_RETRY_MS = 5_000;       // télécommande : nouvel essai si le serveur ne répond pas
const REMOTE_WAKE_MS = 10 * 60_000;  // « Rallumer » depuis le téléphone, en mode nuit : 10 min
const REMOTE_TOAST_MS = 4_000;       // message « Téléphone de Fred · Direction : Soir »
const REMOTE_TIMEOUT_MS = 40_000;    // le serveur répond au plus tard après 25 s (requête longue)

const state = {
  config: null,
  instance: null,
  weather: null,
  transport: null,
  ephemeris: null,
  /** Année du fait de l'éphéméride affiché (thème « Ciel »), vide si aucun. */
  yearLabel: '',
  /** Faux si le serveur local ne répond plus (le Pi lui-même a un souci). */
  serverOk: true,
  refreshing: false,
  /** @type {null | {type: 'weather'} | {type: 'ephemeris'} | {type: 'line', index: number}} */
  sheet: null,
  sheetTimer: 0,
  manualDim: false,
  /** Aperçu d'une plage hors de ses horaires : `{ slot: 'Soir', until: 1733… }`. */
  peek: null,
  wakeUntil: 0,
  /** Identifiants de départs déjà vus, et instant d'apparition des nouveaux (fondu). */
  seenDeps: new Set(),
  freshDeps: new Map(),
  /** Dernière demande faite parce qu'une borne de plage était passée : `{ boundary, at }`. */
  boundaryAttempt: null,
  bootedAt: Date.now(),
  /**
   * Télécommande : dernier événement reçu, requête en cours, état déjà transmis au serveur, et
   * identifiant de cette page (une nouvelle requête libère côté serveur celle qu'elle abandonne).
   */
  remote: { last: -1, controller: null, reported: '', toastTimer: 0, stopped: false,
    client: Math.random().toString(36).slice(2, 12) },
};

/** Seule la réponse de la requête la plus récente compte (voir L.createSequencer). */
const transportRequests = L.createSequencer();
const weatherRequests = L.createSequencer();
const ephemerisRequests = L.createSequencer();

const $ = (sel) => document.querySelector(sel);
const $$ = (sel) => Array.from(document.querySelectorAll(sel));
const tz = () => state.config?.timezone || Intl.DateTimeFormat().resolvedOptions().timeZone;
const esc = L.escapeHtml;

/** Remplace le contenu d'un élément seulement s'il a changé. */
function setHtml(el, html) {
  if (el && el.__html !== html) {
    el.innerHTML = html;
    el.__html = html;
  }
}

// ───────────────────────────── Données ─────────────────────────────

async function getJson(path, options = {}) {
  const response = await L.fetchWithTimeout(path, { cache: 'no-store', ...options });
  if (!response.ok) throw new Error(`HTTP ${response.status}`);
  return response.json();
}

async function loadConfig() {
  try {
    const config = await getJson('api/config');
    if (state.instance && config.instance !== state.instance) {
      // Le serveur a redémarré (mise à jour ou nouvelle configuration) : on recharge la page.
      window.location.reload();
      return;
    }
    state.instance = config.instance;
    state.config = config;
    document.body.classList.toggle('hide-cursor', !!config.hide_cursor);
    applyTheme(config.theme);
    renderTheme();
    state.serverOk = true;
  } catch {
    state.serverOk = false;
    if (!state.config) setTimeout(loadConfig, RETRY_MS);
  }
}

async function loadWeather() {
  const ticket = weatherRequests.next();
  try {
    const data = await getJson('api/weather');
    if (!weatherRequests.isLatest(ticket)) return;
    state.weather = data;
    state.serverOk = true;
  } catch {
    if (!weatherRequests.isLatest(ticket)) return;
    state.serverOk = false;
  }
  renderWeather();
  renderTheme();
  renderStatus();
}

/** Éphéméride. Si Wikipédia ne répond plus, le serveur garde les faits du jour déjà reçus. */
async function loadEphemeris() {
  const ticket = ephemerisRequests.next();
  try {
    const data = await getJson('api/ephemeris');
    if (!ephemerisRequests.isLatest(ticket)) return;
    state.ephemeris = data;
  } catch {
    // Serveur injoignable : on garde l'affichage ; l'indicateur d'état le signale déjà.
  }
  renderEphemeris();
  if (state.sheet?.type === 'ephemeris') renderSheet();
}

async function loadTransport() {
  const { peek } = state;
  const ticket = transportRequests.next();
  try {
    const path = peek ? `api/transport?slot=${encodeURIComponent(peek.slot)}` : 'api/transport';
    const data = await getJson(path);
    // Une requête plus récente est partie entre-temps : sa réponse fera foi.
    if (!transportRequests.isLatest(ticket)) return;
    // L'aperçu a commencé ou fini pendant la requête : la réponse ne vaut plus.
    if (peek !== state.peek) return;
    // Retour sur la plage normale (ou plage inconnue) : l'aperçu n'a plus lieu d'être.
    if (peek && !data.slot?.preview) state.peek = null;
    trackNewDepartures(data);
    state.transport = data;
    state.serverOk = true;
  } catch {
    if (!transportRequests.isLatest(ticket)) return;
    state.serverOk = false;
  }
  renderAll();
}

/** Note les départs apparus depuis le dernier chargement, pour les faire apparaître en fondu. */
function trackNewDepartures(data) {
  const ids = (data.panels || []).flatMap((p) => p.departures.map((d) => `${p.line}|${d.id}`));
  const firstLoad = state.seenDeps.size === 0;
  const now = Date.now();
  for (const id of ids) {
    if (!state.seenDeps.has(id) && !firstLoad) state.freshDeps.set(id, now);
  }
  state.seenDeps = new Set(ids);
  for (const [id, at] of state.freshDeps) if (now - at > 5_000) state.freshDeps.delete(id);
}

/** Plage montrée par l'aperçu : celle de la configuration (`[preview] slot`), sinon la prochaine. */
function peekSlot() {
  return state.config?.preview_slot || state.transport?.next_slot?.name || '';
}

/** Affiche pendant 30 s les trains d'une plage (toucher sur « Trains à partir de… »). */
function startPeek() {
  const slot = peekSlot();
  if (!slot || !state.transport || state.transport.active) return;
  state.peek = { slot, until: Date.now() + PEEK_MS };
  loadTransport();
}

/** Bouton ⇄ : affiche pendant 30 s la plage suivante dans la liste (l'autre direction). */
function switchDirection() {
  const names = state.config?.slots || [];
  const current = state.transport?.slot?.name;
  if (names.length < 2 || !current) return;
  const slot = names[(names.indexOf(current) + 1) % names.length];
  state.peek = { slot, until: Date.now() + PEEK_MS };
  loadTransport();
}

/** Envoie une commande au serveur comme le ferait le téléphone (l'écran en reçoit l'écho). */
async function postRemote(action) {
  const response = await L.fetchWithTimeout('api/admin/remote', {
    method: 'POST', cache: 'no-store', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ action }),
  });
  if (!response.ok) throw new Error(`HTTP ${response.status}`);
}

/** Bouton « Terminer » (tout le monde est rentré) ou « Reprendre » : plage de trains finie plus tôt, ou pas. */
async function setSlotEnded(ended) {
  state.peek = null;
  try {
    await postRemote(ended ? 'end_slot' : 'resume_slot');
  } catch { /* plage déjà finie, ou serveur injoignable : le rechargement montre l'état réel */ }
  await loadTransport();
}

function endPeek() {
  if (!state.peek) return;
  state.peek = null;
  renderPeek();
  loadTransport();
}

async function forceRefresh() {
  if (state.refreshing) return;
  state.refreshing = true;
  renderStatus();
  try {
    await L.fetchWithTimeout('api/refresh', {
      method: 'POST', cache: 'no-store', headers: { 'Content-Type': 'application/json' }, body: '{}',
    });
  } catch { /* le statut affichera « Hors ligne » */ }
  await Promise.all([loadWeather(), loadTransport(), loadEphemeris()]);
  state.refreshing = false;
  renderStatus();
}

// ───────────────────────────── Télécommande ─────────────────────────────

/** État de l'écran transmis au serveur, que le téléphone affiche (« Écran d'accueil · trains à 17:00 »). */
function screenState() {
  const t = state.transport;
  const preview = state.peek && t?.slot?.preview;
  return {
    layout: t?.active ? 'commute' : 'ambient',
    dimmed: document.body.classList.contains('is-dimmed') ? '1' : '0',
    peek: preview ? t.slot.name : '',
    slot: t?.active && !preview ? (t.slot?.name || '') : '',
    hint: t && !t.active ? L.nextSlotText(t.next_slot, new Date(), tz()) : '',
    ended: t?.ended?.name || '',
  };
}

/**
 * Attend les commandes du téléphone (requête longue : le serveur répond dès qu'il y en a une).
 * Chaque requête transmet l'état de l'écran ; s'il change, la requête en cours est relancée.
 */
async function listenRemote() {
  const remote = state.remote;
  if (remote.stopped) return;
  const screen = screenState();
  remote.reported = JSON.stringify(screen);
  remote.controller = new AbortController();
  const params = new URLSearchParams({ after: String(remote.last), client: remote.client, ...screen });
  let retry = 0;
  try {
    const data = await getJson(`api/screen/events?${params}`,
      { signal: remote.controller.signal, timeoutMs: REMOTE_TIMEOUT_MS });
    if (!data.enabled) {
      // Page ouverte ailleurs que sur le Pi : elle n'exécute pas les commandes.
      remote.stopped = true;
      return;
    }
    const replay = remote.last >= 0;
    remote.last = data.last;
    if (replay) for (const event of data.events) onRemoteEvent(event);
  } catch (error) {
    if (error.name !== 'AbortError') retry = REMOTE_RETRY_MS;
  }
  setTimeout(listenRemote, retry);
}

/** Appelé chaque seconde : relance l'écoute si l'état de l'écran a changé. */
function reportScreen() {
  const remote = state.remote;
  if (remote.controller && JSON.stringify(screenState()) !== remote.reported) remote.controller.abort();
}

function onRemoteEvent(event) {
  if (event.type === 'command') {
    const text = runRemoteCommand(event.action, event.value);
    if (text) showRemoteToast(event.by, text);
  } else if (event.type === 'config') {
    // Réglages modifiés (depuis un téléphone ou l'admin) : on les applique tout de suite,
    // sauf ceux de l'admin de cette page, déjà appliqués à l'enregistrement (onSaved).
    if (event.client && event.client === state.remote.client) return;
    applySavedSettings();
    refreshAdmin();
    showRemoteToast(event.by, event.text);
  } else {
    // « paired », « notice » : un téléphone vient d'être associé, le service redémarre…
    refreshAdmin();
    showRemoteToast(event.by, event.text);
  }
}

/** Exécute une commande du téléphone ; renvoie le texte du message à afficher. */
function runRemoteCommand(action, value) {
  switch (action) {
    case 'peek':
      if (state.transport?.active) return '';
      startPeek();
      return state.peek ? `Trains ${state.peek.slot} · 30 s` : '';
    case 'unpeek':
      endPeek();
      return 'Retour à l\'affichage normal';
    case 'switch':
      // Pendant une plage (ou un aperçu) : l'autre sens ; sinon, l'aperçu de la plage choisie.
      if (state.transport?.active) switchDirection();
      else startPeek();
      return state.peek ? `Direction : ${state.peek.slot}` : '';
    case 'dim':
      if (value) {
        state.manualDim = true;
        state.wakeUntil = 0;
      } else {
        state.manualDim = false;
        state.wakeUntil = Date.now() + REMOTE_WAKE_MS;
      }
      updateNight();
      return value ? 'Écran assombri' : 'Écran rallumé';
    case 'refresh':
      forceRefresh();
      return 'Données rafraîchies';
    case 'end_slot':
      // Le serveur a déjà terminé la plage : l'écran n'a qu'à recharger les trains.
      state.peek = null;
      loadTransport();
      return 'Trains terminés pour cette plage';
    case 'resume_slot':
      state.peek = null;
      loadTransport();
      return 'Trains réaffichés';
    case 'reload':
      window.location.reload();
      return '';
    default:
      return '';
  }
}

/** Petit message discret : qui a agi depuis son téléphone, et quoi. Rien pour l'écran lui-même. */
function showRemoteToast(by, text) {
  if (!by || !text) return;
  const el = $('.js-remote-toast');
  setHtml(el, `<svg viewBox="0 0 24 24" aria-hidden="true"><rect x="6" y="2.5" width="12" height="19" rx="2.5"/>
    <path d="M10.5 18.5h3"/></svg><span><b>${esc(by)}</b><span>${esc(text)}</span></span>`);
  el.classList.add('is-shown');
  clearTimeout(state.remote.toastTimer);
  state.remote.toastTimer = setTimeout(() => el.classList.remove('is-shown'), REMOTE_TOAST_MS);
}

/** Recharge la configuration et les données qui en dépendent (après un changement de réglage). */
async function applySavedSettings() {
  await loadConfig();
  await Promise.all([loadTransport(), loadEphemeris()]);
  updateNight();
}

// ───────────────────────────── Rendu ─────────────────────────────

function renderAll() {
  renderLayout();
  renderClock();
  renderWeather();
  renderEphemeris();
  renderLines();
  renderHint();
  renderPeek();
  renderStatus();
  renderSheet();
}

function renderLayout() {
  const active = !!state.transport?.active;
  $('.app').dataset.layout = active ? 'commute' : 'ambient';
  document.body.dataset.layout = active ? 'commute' : 'ambient';
}

function renderClock() {
  const now = new Date();
  const { hm, ss } = L.clockParts(now, tz());
  const showSeconds = state.config?.show_seconds !== false;
  const seconds = showSeconds ? `<span class="clock__s">${ss}</span>` : '';
  // Thème « Palettes » : chiffres sur volets ; sinon l'horloge ordinaire.
  const clock = clockHtml(hm, ss, showSeconds) || `<span class="clock__hm">${hm}</span>${seconds}`;
  for (const el of $$('.js-clock')) setHtml(el, clock);
  const date = L.formatLongDate(now, tz());
  const dateMarkup = dateHtml(date) || esc(date);
  for (const el of $$('.js-date')) setHtml(el, dateMarkup);
}

function weatherPlaceholder() {
  if (!state.weather) return '<div class="placeholder">Chargement…</div>';
  return `<div class="placeholder placeholder--warn">${esc(state.weather.error || 'Connexion indisponible')}</div>`;
}

function renderWeather() {
  const w = state.weather;
  const ready = w && w.current;
  document.body.dataset.sky = ready ? L.skyTheme(w.current.icon, w.current.is_day) : 'night';

  // Disposition Trajet : conditions actuelles + 6 prochaines heures.
  setHtml($('.js-wx'), ready ? `
    <div>
      <div class="wx__now">
        ${icon(w.current.icon)}
        <div class="wx__temp">${L.formatTemp(w.current.temp)}</div>
        <div>
          <div class="wx__label">${esc(w.current.label)}</div>
          <div class="wx__feels">Ressenti ${L.formatTemp(w.current.feels_like)}</div>
        </div>
      </div>
      <div class="wx__meta">
        <span>Vent <b>${esc(w.current.wind_kmh ?? '–')} km/h</b></span>
        <span>Humidité <b>${esc(w.current.humidity ?? '–')} %</b></span>
        <span>Pluie <b>${esc(w.current.rain_prob ?? '–')} %</b></span>
      </div>
    </div>
    ${w.today ? `<div class="wx__today">
      <span>Aujourd'hui <b>${L.formatTemp(w.today.max)}</b> / ${L.formatTemp(w.today.min)}</span>
      ${w.sun ? `<span>Coucher <b>${esc(w.sun.sunset)}</b></span>` : ''}
    </div>` : ''}
    <div class="hours">${w.hourly.slice(0, 6).map((h) => `
      <div class="hour">
        <span class="hour__t">${esc(L.hourLabel(h.time))}</span>
        ${icon(h.icon)}
        <span class="hour__v">${L.formatTemp(h.temp)}</span>
      </div>`).join('')}
    </div>` : weatherPlaceholder());

  // Disposition Ambiance : conditions actuelles + 5 jours.
  setHtml($('.js-forecast'), ready ? `
    <div class="forecast__now">
      ${icon(w.current.icon)}
      <div class="forecast__temp">${L.formatTemp(w.current.temp)}</div>
      <div class="forecast__label">${esc(w.current.label)}</div>
    </div>
    <div class="forecast__days">${w.daily.slice(0, 5).map((d) => `
      <div class="fday">
        <span class="fday__d">${esc(d.weekday)}</span>
        ${icon(d.icon)}
        <span class="fday__t">${L.formatTemp(d.max)} <small>${L.formatTemp(d.min)}</small></span>
      </div>`).join('')}
    </div>` : weatherPlaceholder());
}

/** Faits du jour à afficher (vide si l'éphéméride est désactivée ou indisponible). */
function ephemerisEvents() {
  const e = state.ephemeris;
  return e?.enabled ? e.events || [] : [];
}

/** Disposition Ambiance : un fait à la fois sous la date, qui change toutes les 20 s en fondu. */
function renderEphemeris() {
  const el = $('.js-ephem');
  const events = ephemerisEvents();
  const index = L.ephemerisIndex(events.length, Date.now());
  el.hidden = index < 0;
  state.yearLabel = index < 0 ? '' : events[index].year_label || '';
  if (index < 0) {
    setHtml(el, '');
    return;
  }
  const event = events[index];
  // Le contenu n'est remplacé qu'au changement de fait : l'animation d'apparition rejoue alors.
  setHtml(el, ephemerisHtml(event) || `<span class="ephem__item">
    <span class="ephem__year">${esc(event.year_label)}</span>
    <span class="ephem__text">${esc(event.text)}</span>
  </span>`);
}

/** Décor du thème actif : ciel du moment, météo derrière la vitre, anneaux… (sans effet en Classique). */
function renderTheme() {
  renderThemes({ now: new Date(), timeZone: tz(), weather: state.weather, yearLabel: state.yearLabel });
}

function renderHint() {
  const t = state.transport;
  const hint = $('.js-hint');
  if (t && !t.active && t.ended) {
    // Plage terminée plus tôt : on peut la reprendre (erreur, quelqu'un repart…).
    hint.hidden = false;
    hint.dataset.action = 'resume-slot';
    hint.setAttribute('aria-label', 'Réafficher les trains');
    setHtml(hint, `<span>${esc(L.endedText(t.ended))}</span><span class="ambient__cta">Reprendre</span>`);
    return;
  }
  const text = t && !t.active ? L.nextSlotText(t.next_slot, new Date(), tz()) : '';
  hint.hidden = !text;
  hint.dataset.action = 'peek';
  hint.setAttribute('aria-label', 'Afficher les trains pendant 30 secondes');
  const cta = state.config?.preview_slot ? `Voir ${esc(state.config.preview_slot)}` : 'Voir';
  setHtml(hint, text ? `<span>${esc(text)}</span><span class="ambient__cta">${cta}</span>` : '');
}

/** Bouton « Retour · 24 s » pendant un aperçu (disposition Trajet). */
function renderPeek() {
  const el = $('.js-peek');
  const preview = state.peek && state.transport?.slot?.preview;
  el.hidden = !preview;
  el.closest('.side__foot').classList.toggle('is-peek', !!preview);
  const left = preview ? Math.max(0, Math.ceil((state.peek.until - Date.now()) / 1000)) : 0;
  setHtml(el, preview ? `<span>Aperçu ${esc(state.transport.slot.name)}</span><b>Retour · ${left} s</b>` : '');
  $('.js-switch').hidden = !state.transport?.active || (state.config?.slots || []).length < 2;
  // « Terminer » : seulement sur la vraie plage en cours (ni aperçu, ni plage forcée au démarrage).
  const slot = state.transport?.active ? state.transport.slot : null;
  $('.js-end').hidden = !slot || slot.preview || slot.forced || !!state.peek;
}

/** Indicateur global : vert « À jour », orange « Données de 14:20 », rouge « Hors ligne ». */
function renderStatus() {
  let cls = 'ok';
  let text = 'À jour';
  if (state.refreshing) {
    cls = 'busy';
    text = 'Mise à jour…';
  } else if (!state.serverOk) {
    cls = 'bad';
    text = 'Hors ligne';
  } else {
    const staleTimes = [];
    if (state.weather?.stale) staleTimes.push(state.weather.updated_at);
    for (const p of state.transport?.panels || []) if (p.stale) staleTimes.push(p.updated_at);
    if (staleTimes.length) {
      cls = 'warn';
      text = L.staleText(staleTimes.sort()[0], tz());
    } else if (!state.weather && !state.transport) {
      cls = 'busy';
      text = 'Chargement…';
    }
  }
  for (const el of $$('.js-status')) setHtml(el, `<i></i><span>${esc(text)}</span>`);
  for (const el of $$('.js-status')) el.className = `status tap js-status status--${cls}`;
}

/**
 * HTML des lignes de départ d'une carte.
 * @param {object} panel carte renvoyée par /api/transport
 * @param {number} limit nombre de départs
 */
function departuresHtml(panel, limit, nowMs) {
  const deps = L.visibleDepartures(panel.departures, nowMs).slice(0, limit);
  const { missed } = L.reachability(deps, panel.walk_minutes, nowMs);
  // Données trop anciennes : on n'ose plus de décompte, seulement les heures.
  const timeOnly = L.isOlderThan(panel.updated_at, nowMs, L.TRAIN_DATA_MAX_AGE_MS);
  return deps.map((d, i) => {
    const label = L.departureLabel(d, nowMs);
    const hm = L.formatHM(d.expected, tz());
    const late = d.status === 'delayed' && d.aimed;
    const classes = ['dep', `dep--${label.kind}`];
    if (i === 0) classes.push('dep--first');
    if (late) classes.push('dep--late');
    if (d.status === 'cancelled') classes.push('dep--cancelled');
    if (missed.has(d.id)) classes.push('dep--missed');
    if (timeOnly && d.status !== 'cancelled') classes.push('dep--timeonly');
    const fresh = state.freshDeps.get(`${panel.line}|${d.id}`);
    if (fresh && nowMs - fresh < 1_000) classes.push('is-new');

    const wait = timeOnly && d.status !== 'cancelled' ? hm : label.text;
    const time = d.status === 'cancelled'
      ? L.formatHM(d.aimed || d.expected, tz())
      : late ? `<s>${L.formatHM(d.aimed, tz())}</s><span>${hm}</span>` : (timeOnly ? '' : hm);
    const extras = [
      late ? `<span class="chip chip--late">+${esc(d.delay_min)} min</span>` : '',
      d.platform ? `<span class="chip">Voie ${esc(d.platform)}</span>` : '',
      d.mission ? `<span class="mission">${esc(d.mission)}</span>` : '',
    ].join('');
    return `<li class="${classes.join(' ')}">
      <span class="dep__wait">${esc(wait)}</span>
      <span class="dep__time">${time}</span>
      <span class="dep__extra">${extras}</span>
    </li>`;
  }).join('');
}

function trafficHtml(panel) {
  const info = L.trafficInfo(panel.traffic?.level, panel.traffic?.upcoming);
  return info ? `<span class="traffic traffic--${esc(info.cls)}"><i></i>${esc(info.text)}</span>` : '';
}

/** Contenu d'une carte de ligne (disposition Trajet). */
function cardHtml(panel, nowMs, limit) {
  const head = `
    <header class="line__head">
      <span class="badge">${esc(panel.line)}</span>
      <div class="line__dir">
        <div class="line__to">vers ${esc(panel.direction)}</div>
        <div class="line__from">depuis ${esc(panel.station)}</div>
      </div>
      ${trafficHtml(panel)}
    </header>`;
  if (panel.error) {
    return `${head}<div class="placeholder placeholder--bad">${esc(panel.error)}</div>`;
  }
  if (!panel.updated_at) return `${head}<div class="placeholder">Chargement…</div>`;
  const visible = L.visibleDepartures(panel.departures, nowMs);
  if (!visible.length) return `${head}<div class="placeholder">Aucun départ prévu dans l'heure</div>`;
  const { leaveIn } = L.reachability(visible, panel.walk_minutes, nowMs);
  const leave = leaveIn !== null ? `<div class="line__leave">${esc(L.leaveText(leaveIn))}</div>` : '';
  const stale = panel.stale || !state.serverOk;
  const notes = [stale ? L.staleText(panel.updated_at, tz()) : '', panel.notice || ''].filter(Boolean);
  const note = notes.length ? `<div class="line__note">${esc(notes.join(' · '))}</div>` : '';
  return `${head}${leave}<ol class="deps">${departuresHtml(panel, limit, nowMs)}</ol>${note}`;
}

function renderLines() {
  const container = $('.js-lines');
  const panels = state.transport?.active ? state.transport.panels : [];
  // Les cartes restent les mêmes éléments (l'effet d'appui n'est pas interrompu).
  while (container.children.length > panels.length) container.lastElementChild.remove();
  while (container.children.length < panels.length) {
    const card = document.createElement('div');
    card.className = 'card line tap';
    card.setAttribute('role', 'button');
    card.dataset.action = 'line';
    container.append(card);
  }
  const nowMs = Date.now();
  // Moins de place par carte quand il y en a plus de deux.
  const limit = panels.length > 2 ? 2 : 3;
  panels.forEach((panel, index) => {
    const card = container.children[index];
    card.dataset.index = String(index);
    card.style.setProperty('--line', panel.color);
    setHtml(card, cardHtml(panel, nowMs, limit));
  });
}

// ───────────────────────────── Panneaux ─────────────────────────────

function weatherSheetHtml() {
  const w = state.weather;
  if (!w?.current) return `<div class="sheet-title"><h2>Météo</h2></div>${weatherPlaceholder()}`;
  const loc = w.location ? ` — ${esc(w.location)}` : '';
  return `
    <div class="sheet-title"><h2>Météo${loc}</h2></div>
    <div class="wxd-now">
      ${icon(w.current.icon)}
      <div class="wx__temp">${L.formatTemp(w.current.temp)}</div>
      <div>
        <div class="wx__label">${esc(w.current.label)}</div>
        <div class="wx__feels">Ressenti ${L.formatTemp(w.current.feels_like)}</div>
      </div>
      <div class="wxd-now__meta">
        <span>Vent<b>${esc(w.current.wind_kmh ?? '–')} km/h</b></span>
        <span>Humidité<b>${esc(w.current.humidity ?? '–')} %</b></span>
        <span>Pluie<b>${esc(w.current.rain_prob ?? '–')} %</b></span>
      </div>
    </div>
    <h3 class="section-title">Prochaines heures</h3>
    <div class="wxd-hours">${w.hourly.slice(0, 12).map((h) => `
      <div class="hour">
        <span class="hour__t">${esc(L.hourLabel(h.time))}</span>
        ${icon(h.icon)}
        <span class="hour__v">${L.formatTemp(h.temp)}</span>
        <span class="rain">${h.rain_prob ? `${esc(h.rain_prob)} %` : ''}</span>
      </div>`).join('')}
    </div>
    <h3 class="section-title">Prochains jours</h3>
    <div class="wxd-days">${w.daily.slice(0, 6).map((d) => `
      <div class="wxd-day">
        <span class="wxd-day__d">${esc(d.weekday)}</span>
        ${icon(d.icon)}
        <span class="fday__t">${L.formatTemp(d.max)} <small>${L.formatTemp(d.min)}</small></span>
        <span class="rain">${d.rain_prob ? `${esc(d.rain_prob)} %` : ''}</span>
      </div>`).join('')}
    </div>
    ${w.sun ? `<div class="wxd-sun"><span>Lever du soleil <b>${esc(w.sun.sunrise)}</b></span>
      <span>Coucher du soleil <b>${esc(w.sun.sunset)}</b></span></div>` : ''}`;
}

function ephemerisSheetHtml() {
  const e = state.ephemeris;
  const events = ephemerisEvents();
  const day = L.ephemerisDay(e?.date);
  const title = `<div class="sheet-title"><h2>Éphéméride${day ? ` — ${esc(day)}` : ''}</h2></div>`;
  if (!events.length) {
    return `${title}<div class="placeholder">${esc(e?.error || 'Aucun fait pour aujourd\'hui')}</div>`;
  }
  return `${title}
    <ol class="ephd">${events.map((ev) => `
      <li class="ephd__item">
        <span class="ephd__year">${esc(ev.year_label)}</span>
        <span class="ephd__text">${esc(ev.text)}</span>
      </li>`).join('')}
    </ol>
    <p class="ephd__source">Source : ${esc(e.source || 'Wikipédia')}</p>`;
}

function lineSheetHtml(panel) {
  const nowMs = Date.now();
  const messages = [
    ...(panel.traffic?.messages || []),
    ...(panel.traffic?.upcoming || []).map((u) => ({ ...u, title: `${L.upcomingText(u)} — ${u.title}` })),
  ];
  const title = `
    <div class="sheet-title" style="--line:${esc(panel.color)}">
      <span class="badge">${esc(panel.line)}</span>
      <div><h2>vers ${esc(panel.direction)}</h2><p>depuis ${esc(panel.station)} · ${esc(panel.label)}</p></div>
      ${trafficHtml(panel)}
    </div>`;
  let deps;
  if (panel.error) deps = `<div class="placeholder placeholder--bad">${esc(panel.error)}</div>`;
  else if (!L.visibleDepartures(panel.departures, nowMs).length) {
    deps = '<div class="placeholder">Aucun départ prévu dans l\'heure</div>';
  } else deps = `<ol class="deps">${departuresHtml(panel, 8, nowMs)}</ol>`;
  const msgs = messages.map((m) => `
    <div class="msg msg--${esc(m.level)}">
      <h3>${esc(m.title)}</h3>
      ${m.text && m.text !== m.title ? `<p>${esc(m.text)}</p>` : ''}
    </div>`).join('');
  const columns = messages.length
    ? `<div class="lined lined--msgs"><div>${deps}</div><div><h3 class="section-title">Info trafic</h3>${msgs}</div></div>`
    : `<div class="lined"><div>${deps}</div></div>`;
  return title + columns;
}

function renderSheet() {
  const open = state.sheet !== null;
  let html = '';
  if (state.sheet?.type === 'weather') html = weatherSheetHtml();
  if (state.sheet?.type === 'ephemeris') html = ephemerisSheetHtml();
  if (state.sheet?.type === 'line') {
    const panel = state.transport?.active && state.transport.panels[state.sheet.index];
    if (!panel) {
      closeSheet();
      return;
    }
    html = lineSheetHtml(panel);
  }
  if (open) setHtml($('.js-sheet-body'), html);
}

function openSheet(sheet) {
  state.sheet = sheet;
  $('.js-sheet-body').scrollTop = 0;
  renderSheet();
  document.body.classList.add('sheet-open');
  $('.js-sheet').setAttribute('aria-hidden', 'false');
  armSheetTimer();
}

function closeSheet() {
  state.sheet = null;
  clearTimeout(state.sheetTimer);
  document.body.classList.remove('sheet-open');
  $('.js-sheet').setAttribute('aria-hidden', 'true');
}

function armSheetTimer() {
  clearTimeout(state.sheetTimer);
  if (state.sheet) state.sheetTimer = setTimeout(closeSheet, SHEET_TIMEOUT_MS);
}

/** Glisser vers le bas pour fermer : au doigt (touch) ou à la souris (développement). */
function installSwipe() {
  const sheet = $('.js-sheet');
  const body = $('.js-sheet-body');
  let startY = null;
  let dy = 0;

  const start = (y) => {
    startY = body.scrollTop <= 0 ? y : null;
    dy = 0;
  };
  const move = (y, event) => {
    if (startY === null) return;
    dy = Math.max(0, y - startY);
    if (dy > 0) {
      sheet.classList.add('is-dragging');
      sheet.style.setProperty('--drag', `${dy}px`);
      if (event.cancelable) event.preventDefault();
    }
  };
  const end = () => {
    if (startY === null) return;
    sheet.classList.remove('is-dragging');
    sheet.style.removeProperty('--drag');
    if (dy > SWIPE_CLOSE_PX) closeSheet();
    startY = null;
  };

  sheet.addEventListener('touchstart', (e) => start(e.touches[0].clientY), { passive: true });
  sheet.addEventListener('touchmove', (e) => move(e.touches[0].clientY, e), { passive: false });
  sheet.addEventListener('touchend', end);
  sheet.addEventListener('touchcancel', end);
  sheet.addEventListener('mousedown', (e) => start(e.clientY));
  window.addEventListener('mousemove', (e) => move(e.clientY, e));
  window.addEventListener('mouseup', end);
}

// ───────────────────────────── Mode nuit ─────────────────────────────

function updateNight() {
  const night = state.config?.night_mode;
  const auto = !!night?.enabled && L.isNightTime(new Date(), tz(), night.start, night.end);
  // Jamais assombri pendant l'admin : on règle l'écran, on doit le voir.
  const dimmed = !isAdminOpen() && (state.manualDim || (auto && Date.now() > state.wakeUntil));
  document.body.classList.toggle('is-dimmed', dimmed);
}

function wake(event) {
  // Le toucher qui réveille l'écran ne déclenche rien d'autre.
  event.preventDefault();
  event.stopPropagation();
  if (state.manualDim) state.manualDim = false;
  else state.wakeUntil = Date.now() + WAKE_MS;
  updateNight();
}

// ───────────────────────────── Interactions ─────────────────────────────

// ───────────────────────────── Admin ─────────────────────────────

const longPress = { timer: 0, fired: false };

/** Appui long (1,5 s) sur l'heure : ouvre l'admin, sans déclencher la luminosité. */
function installLongPress() {
  const cancel = () => {
    clearTimeout(longPress.timer);
    for (const el of $$('.js-clock')) el.classList.remove('is-pressing');
  };
  document.addEventListener('pointerdown', (event) => {
    // Nouveau toucher : un éventuel appui long précédent sans « clic » ne compte plus.
    longPress.fired = false;
    const clock = event.target.closest('.js-clock');
    if (!clock) return;
    clock.classList.add('is-pressing');
    longPress.timer = setTimeout(() => {
      cancel();
      longPress.fired = true;
      closeSheet();
      openAdmin();
      updateNight();
    }, LONG_PRESS_MS);
  });
  document.addEventListener('pointerup', cancel);
  document.addEventListener('pointercancel', cancel);
}

/** Le serveur redémarre : on attend le nouveau, puis loadConfig recharge la page. */
function waitForRestart() {
  const started = Date.now();
  const poll = setInterval(() => {
    if (Date.now() - started > 120_000) clearInterval(poll);
    loadConfig();
  }, RESTART_POLL_MS);
}

function onAction(event) {
  // Le « clic » qui suit un appui long ne compte pas. On l'oublie même s'il ne vise aucun
  // bouton (à la souris, il arrive sur l'admin qui vient de s'ouvrir) : sinon le toucher
  // suivant serait perdu.
  const afterLongPress = longPress.fired;
  longPress.fired = false;
  const target = event.target.closest('[data-action]');
  if (!target || afterLongPress) return;
  switch (target.dataset.action) {
    case 'weather': openSheet({ type: 'weather' }); break;
    case 'ephemeris': openSheet({ type: 'ephemeris' }); break;
    case 'line': openSheet({ type: 'line', index: Number(target.dataset.index) }); break;
    case 'dim':
      state.manualDim = !state.manualDim;
      state.wakeUntil = 0;
      updateNight();
      break;
    case 'refresh': forceRefresh(); break;
    case 'peek': startPeek(); break;
    case 'unpeek': endPeek(); break;
    case 'switch': switchDirection(); break;
    case 'end-slot': setSlotEnded(true); break;
    case 'resume-slot': setSlotEnded(false); break;
    case 'close': closeSheet(); break;
    default: break;
  }
}

function installInteractions() {
  document.addEventListener('click', onAction);
  // Toute interaction repousse la fermeture automatique du panneau.
  document.addEventListener('pointerdown', armSheetTimer, { passive: true });
  // Pas de menu contextuel, pas de zoom, pas de « tirer pour recharger ».
  document.addEventListener('contextmenu', (e) => e.preventDefault());
  document.addEventListener('wheel', (e) => { if (e.ctrlKey) e.preventDefault(); }, { passive: false });
  document.addEventListener('gesturestart', (e) => e.preventDefault());
  document.addEventListener('keydown', (e) => {
    if (e.key === 'Escape') {
      closeSheet();
      closeAdmin();
      updateNight();
    }
  });
  installLongPress();
  installAdmin({
    onSaved: applySavedSettings,
    onRestart: waitForRestart,
    onRefresh: forceRefresh,
  }, { client: state.remote.client });
  const veil = $('.js-veil');
  veil.addEventListener('pointerdown', wake);
  veil.addEventListener('click', (e) => { e.preventDefault(); e.stopPropagation(); });
  installSwipe();
}

// ───────────────────────────── Boucle principale ─────────────────────────────

function tick() {
  const now = new Date();
  if (state.peek && now.getTime() >= state.peek.until) endPeek();
  renderClock();
  renderEphemeris();
  renderTheme();
  renderLines();
  renderHint();
  renderPeek();
  updateNight();
  reportScreen();
  if (state.sheet?.type === 'line') renderSheet();

  // Basculer à l'heure exacte de début ou de fin de plage, sans attendre le prochain appel.
  const t = state.transport;
  const boundary = t?.active ? t.slot?.ends_at_iso : t?.next_slot?.starts_at_iso;
  if (L.boundaryDue(boundary, now.getTime(), state.boundaryAttempt)) {
    state.boundaryAttempt = { boundary, at: now.getTime() };
    loadTransport();
  }

  // Un rechargement quotidien (3 h 30) évite toute dérive mémoire du navigateur.
  if (L.isDailyReloadTime(L.zonedParts(now, tz()), Date.now() - state.bootedAt)) {
    window.location.reload();
    return;
  }

  // Prochaine exécution calée sur le changement de seconde.
  setTimeout(tick, 1000 - (Date.now() % 1000) + 5);
}

/** Paramètre `?sheet=weather`, `?sheet=ephemeris` ou `?sheet=line0` : ouvre un panneau (captures d'écran). */
function openFromUrl() {
  const sheet = new URLSearchParams(window.location.search).get('sheet');
  if (sheet === 'weather') openSheet({ type: 'weather' });
  if (sheet === 'ephemeris') openSheet({ type: 'ephemeris' });
  const match = /^line(\d)$/.exec(sheet || '');
  if (match) openSheet({ type: 'line', index: Number(match[1]) });
}

async function start() {
  installIcons();
  installInteractions();
  renderAll();
  tick();
  await loadConfig();
  await Promise.all([loadWeather(), loadTransport(), loadEphemeris()]);
  openFromUrl();
  if (window.location.pathname.endsWith('/admin')) openAdmin();
  const transportMs = (state.config?.refresh?.transport_s || 30) * 1000;
  setInterval(loadTransport, transportMs);
  setInterval(loadWeather, WEATHER_POLL_MS);
  setInterval(loadEphemeris, EPHEMERIS_POLL_MS);
  setInterval(loadConfig, CONFIG_POLL_MS);
  listenRemote();
}

start();
