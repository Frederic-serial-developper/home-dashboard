/**
 * Fonctions pures de l'interface : formatage, calculs de délais, mode nuit.
 * Aucune dépendance au DOM : elles sont testées avec `node --test` (dossier tests_js/).
 * @module lib
 */

/** Durée pendant laquelle un départ reste affiché après son heure (« Départ »). */
export const PAST_TOLERANCE_MS = 60_000;
/** Au-delà de cet âge, les données de trains ne sont plus fiables pour un décompte. */
export const TRAIN_DATA_MAX_AGE_MS = 10 * 60_000;
/** Si le serveur n'a pas encore changé de plage à l'heure prévue, on redemande au plus toutes les 10 s. */
export const BOUNDARY_RETRY_MS = 10_000;
/** Durée d'affichage de chaque fait de l'éphéméride avant de passer au suivant. */
export const EPHEMERIS_ROTATE_MS = 20_000;
/** Rechargement quotidien de la page (évite toute dérive mémoire du navigateur). */
export const DAILY_RELOAD = { hour: 3, minute: 30 };

const WEEKDAYS_LONG = ['dimanche', 'lundi', 'mardi', 'mercredi', 'jeudi', 'vendredi', 'samedi'];
const MONTHS = ['janvier', 'février', 'mars', 'avril', 'mai', 'juin', 'juillet', 'août',
  'septembre', 'octobre', 'novembre', 'décembre'];

/** @type {Map<string, Intl.DateTimeFormat>} formateurs réutilisés (leur création est coûteuse). */
const formatters = new Map();

function formatterFor(timeZone) {
  let fmt = formatters.get(timeZone);
  if (!fmt) {
    fmt = new Intl.DateTimeFormat('en-GB', {
      timeZone, hourCycle: 'h23', year: 'numeric', month: 'numeric', day: 'numeric',
      hour: 'numeric', minute: 'numeric', second: 'numeric', weekday: 'short',
    });
    formatters.set(timeZone, fmt);
  }
  return fmt;
}

const SHORT_DAYS = { Sun: 0, Mon: 1, Tue: 2, Wed: 3, Thu: 4, Fri: 5, Sat: 6 };

/**
 * Décompose une date dans un fuseau horaire donné (l'horloge du Pi peut être en UTC).
 * @param {Date} date
 * @param {string} timeZone ex. "Europe/Paris"
 * @returns {{year:number, month:number, day:number, weekday:number, hour:number, minute:number, second:number}}
 *   `weekday` : 0 = dimanche (comme Date#getDay), `month` : 1 à 12.
 */
export function zonedParts(date, timeZone) {
  const out = {};
  for (const part of formatterFor(timeZone).formatToParts(date)) {
    if (part.type === 'weekday') out.weekday = SHORT_DAYS[part.value];
    else if (part.type !== 'literal') out[part.type] = Number(part.value);
  }
  return out;
}

/** @param {number} n @returns {string} nombre sur deux chiffres */
export const pad2 = (n) => String(n).padStart(2, '0');

/** Heure « HH:MM » dans le fuseau donné. @param {Date|string} date @param {string} timeZone */
export function formatHM(date, timeZone) {
  const p = zonedParts(date instanceof Date ? date : new Date(date), timeZone);
  return `${pad2(p.hour)}:${pad2(p.minute)}`;
}

/** « 9 décembre » : date d'un commit dans l'admin (chaîne ISO). Vide si illisible. */
export function formatDay(iso, timeZone) {
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return '';
  const p = zonedParts(date, timeZone);
  return `${p.day === 1 ? '1er' : p.day} ${MONTHS[p.month - 1]}`;
}

/** Date longue en français : « Mercredi 9 décembre ». */
export function formatLongDate(date, timeZone) {
  const p = zonedParts(date, timeZone);
  const weekday = WEEKDAYS_LONG[p.weekday];
  return `${weekday[0].toUpperCase()}${weekday.slice(1)} ${p.day === 1 ? '1er' : p.day} ${MONTHS[p.month - 1]}`;
}

/** Heures, minutes et secondes affichées par l'horloge. */
export function clockParts(date, timeZone) {
  const p = zonedParts(date, timeZone);
  return { hm: `${pad2(p.hour)}:${pad2(p.minute)}`, ss: pad2(p.second) };
}

/** « HH:MM » → minutes depuis minuit (NaN si invalide). */
export function timeToMinutes(text) {
  const m = /^(\d{1,2}):(\d{2})$/.exec(text || '');
  return m ? Number(m[1]) * 60 + Number(m[2]) : NaN;
}

/**
 * Vrai si `minutes` est dans [start, end[ ; gère les plages qui passent minuit.
 * @param {number} minutes @param {number} start @param {number} end
 */
export function inDailyRange(minutes, start, end) {
  if (start === end) return false;
  return start < end ? minutes >= start && minutes < end : minutes >= start || minutes < end;
}

/** Vrai si l'heure courante tombe dans la plage du mode nuit (« 23:00 » → « 06:30 »). */
export function isNightTime(date, timeZone, start, end) {
  const p = zonedParts(date, timeZone);
  return inDailyRange(p.hour * 60 + p.minute, timeToMinutes(start), timeToMinutes(end));
}

/** Minutes entières (arrondi vers le bas) entre maintenant et un instant ISO. */
export function minutesUntil(iso, nowMs) {
  return Math.floor((Date.parse(iso) - nowMs) / 60_000);
}

/** Instant de référence d'un départ : heure prévue pour un train supprimé, réelle sinon. */
function referenceMs(dep) {
  return Date.parse(dep.status === 'cancelled' && dep.aimed ? dep.aimed : dep.expected);
}

/** Vrai si le départ est passé depuis plus de `PAST_TOLERANCE_MS`. */
export function isPast(dep, nowMs) {
  return referenceMs(dep) < nowMs - PAST_TOLERANCE_MS;
}

/** Départs encore à afficher (les trains partis disparaissent sans attendre le serveur). */
export function visibleDepartures(departures, nowMs) {
  return (departures || []).filter((d) => !isPast(d, nowMs));
}

/**
 * Texte du délai d'un départ.
 * @returns {{text: string, kind: 'cancelled'|'at_stop'|'now'|'soon'}}
 */
export function departureLabel(dep, nowMs) {
  if (dep.status === 'cancelled') return { text: 'Supprimé', kind: 'cancelled' };
  const minutes = minutesUntil(dep.expected, nowMs);
  if (dep.at_stop && minutes <= 2) return { text: 'À quai', kind: 'at_stop' };
  if (minutes <= 0) return { text: 'Départ', kind: 'now' };
  if (minutes >= 100) return { text: `${Math.floor(minutes / 60)} h ${pad2(minutes % 60)}`, kind: 'soon' };
  return { text: `${minutes} min`, kind: 'soon' };
}

/**
 * Trains atteignables compte tenu du temps de marche jusqu'à la gare.
 * @param {Array} departures départs visibles, triés
 * @param {number} walkMinutes 0 = fonction désactivée
 * @returns {{missed: Set<string>, leaveIn: number|null}} identifiants des trains
 *   qu'on ne peut plus attraper, et minutes avant de partir pour le prochain train atteignable.
 */
export function reachability(departures, walkMinutes, nowMs) {
  const missed = new Set();
  if (!walkMinutes) return { missed, leaveIn: null };
  let leaveIn = null;
  for (const dep of departures) {
    if (dep.status === 'cancelled') continue;
    const marginMs = Date.parse(dep.expected) - nowMs - walkMinutes * 60_000;
    if (marginMs < 0) missed.add(dep.id);
    else if (leaveIn === null) leaveIn = Math.floor(marginMs / 60_000);
  }
  return { missed, leaveIn };
}

/** « Partir dans 3 min » / « Partez maintenant ». */
export function leaveText(leaveIn) {
  if (leaveIn === null || leaveIn === undefined) return '';
  return leaveIn <= 0 ? 'Partez maintenant' : `Partir dans ${leaveIn} min`;
}

/**
 * Libellé et classe CSS de l'indicateur de trafic. Un trafic normal laisse la place
 * à la prochaine perturbation annoncée : « Travaux prévus à 22:57 ».
 */
export function trafficInfo(level, upcoming = []) {
  switch (level) {
    case 'disrupted': return { cls: 'bad', text: 'Perturbé' };
    case 'info': return { cls: 'warn', text: 'Info trafic' };
    case 'normal': {
      const next = upcoming?.[0];
      if (next) return { cls: 'warn', text: upcomingText(next) };
      return { cls: 'ok', text: 'Trafic normal' };
    }
    default: return null;
  }
}

/** « Travaux prévus à 22:57 » / « Perturbation prévue demain à 05:00 ». */
export function upcomingText(upcoming) {
  const when = upcoming.tomorrow ? 'demain à' : 'à';
  return `${upcoming.works ? 'Travaux prévus' : 'Perturbation prévue'} ${when} ${upcoming.start}`;
}

/**
 * Rappel de la prochaine plage : « Trains à partir de 17:00 », « Trains demain à partir de 06:00 »,
 * « Trains lundi à partir de 06:00 ».
 */
export function nextSlotText(nextSlot, now, timeZone) {
  if (!nextSlot) return '';
  const start = new Date(nextSlot.starts_at_iso);
  const a = zonedParts(now, timeZone);
  const b = zonedParts(start, timeZone);
  const days = Math.round((Date.UTC(b.year, b.month - 1, b.day) - Date.UTC(a.year, a.month - 1, a.day)) / 86_400_000);
  const hm = `${pad2(b.hour)}:${pad2(b.minute)}`;
  if (days <= 0) return `Trains à partir de ${hm}`;
  if (days === 1) return `Trains demain à partir de ${hm}`;
  return `Trains ${WEEKDAYS_LONG[b.weekday]} à partir de ${hm}`;
}

/** Plage terminée plus tôt : « Trains Soir terminés plus tôt ». */
export function endedText(ended) {
  return ended ? `Trains ${ended.name} terminés plus tôt` : '';
}

/** Vrai si une donnée datée de `iso` a plus de `maxAgeMs`. */
export function isOlderThan(iso, nowMs, maxAgeMs) {
  return !!iso && nowMs - Date.parse(iso) > maxAgeMs;
}

/** « Données de 14:20 ». */
export function staleText(iso, timeZone) {
  return iso ? `Données de ${formatHM(iso, timeZone)}` : '';
}

/** Température arrondie : « 8° », « −3° » (vrai signe moins, pas de « -0° »). */
export function formatTemp(value) {
  if (value === null || value === undefined || Number.isNaN(Number(value))) return '–';
  const rounded = Math.round(Number(value));
  return `${rounded < 0 ? '−' : ''}${Math.abs(rounded)}°`;
}

/** « 08:00 » → « 08h ». */
export function hourLabel(hhmm) {
  return `${(hhmm || '').slice(0, 2)}h`;
}

/** Ambiance du fond (halo) selon l'icône météo et le moment de la journée. */
export function skyTheme(icon, isDay) {
  if (!icon) return isDay ? 'day' : 'night';
  if (icon === 'storm') return 'storm';
  if (icon === 'snow') return 'snow';
  if (icon === 'rain' || icon === 'drizzle') return isDay ? 'rain' : 'night-rain';
  if (icon === 'fog' || icon === 'cloudy') return isDay ? 'cloudy' : 'night';
  return isDay ? 'clear' : 'night';
}

// ───────────────────────────── Thème « Ciel » ─────────────────────────────

const DAY_MIN = 24 * 60;
/** Durée moyenne d'une lunaison, en jours. */
export const SYNODIC_DAYS = 29.530588853;
/** Une nouvelle lune de référence : 6 janvier 2000, 18 h 14 UTC. */
const NEW_MOON_MS = Date.UTC(2000, 0, 6, 18, 14);

/** Heures de lever et de coucher utilisables (connues, et le lever avant le coucher). */
function validSun(sunriseMin, sunsetMin) {
  return Number.isFinite(sunriseMin) && Number.isFinite(sunsetMin) && sunriseMin < sunsetMin;
}

/**
 * Moment du ciel, d'après les heures de lever et de coucher du soleil (en minutes depuis minuit).
 * - `dawn` : aube, de 45 min avant le lever à 30 min après ;
 * - `day` : journée ;
 * - `golden` : lumière dorée, de 75 min avant le coucher à 10 min après ;
 * - `dusk` : heure bleue, jusqu'à 1 h après le coucher ;
 * - `night` : le reste du temps.
 * Sans heures de lever ou de coucher (météo pas encore reçue) : `night`, le plus sobre.
 * @param {number} nowMin @param {number} sunriseMin @param {number} sunsetMin (NaN si inconnues)
 * @returns {'night'|'dawn'|'day'|'golden'|'dusk'}
 */
export function skyPhase(nowMin, sunriseMin, sunsetMin) {
  if (!validSun(sunriseMin, sunsetMin)) return 'night';
  if (nowMin >= sunriseMin - 45 && nowMin < sunriseMin + 30) return 'dawn';
  if (nowMin >= sunriseMin + 30 && nowMin < sunsetMin - 75) return 'day';
  if (nowMin >= sunsetMin - 75 && nowMin < sunsetMin + 10) return 'golden';
  if (nowMin >= sunsetMin + 10 && nowMin < sunsetMin + 60) return 'dusk';
  return 'night';
}

/**
 * Avancement de l'astre visible sur son arc : le soleil du lever au coucher, la nuit la lune
 * du coucher au lever suivant. Null sans heures de lever et de coucher.
 * @param {number} nowMin @param {number} sunriseMin @param {number} sunsetMin (NaN si inconnues)
 * @returns {null | {day: boolean, t: number}} `t` de 0 (début de l'arc) à 1 (fin)
 */
export function sunCourse(nowMin, sunriseMin, sunsetMin) {
  if (!validSun(sunriseMin, sunsetMin)) return null;
  if (nowMin >= sunriseMin && nowMin < sunsetMin) {
    return { day: true, t: (nowMin - sunriseMin) / (sunsetMin - sunriseMin) };
  }
  const night = DAY_MIN - sunsetMin + sunriseMin;
  const elapsed = nowMin >= sunsetMin ? nowMin - sunsetMin : nowMin + DAY_MIN - sunsetMin;
  return { day: false, t: elapsed / night };
}

/**
 * Âge de la lune dans sa lunaison, de 0 (nouvelle lune) à 1 ; 0,5 = pleine lune.
 * @param {number} nowMs
 */
export function moonPhase(nowMs) {
  const days = (nowMs - NEW_MOON_MS) / 86_400_000;
  const age = days / SYNODIC_DAYS;
  return age - Math.floor(age);
}

/**
 * Tracé SVG de la partie éclairée de la lune (vue de l'hémisphère nord : croissante à droite).
 * @param {number} phase de 0 à 1 (voir {@link moonPhase})
 * @param {number} cx @param {number} cy @param {number} r
 * @returns {string} attribut `d`, vide à la nouvelle lune
 */
export function moonPath(phase, cx, cy, r) {
  const p = phase - Math.floor(phase);
  const e = Math.cos(2 * Math.PI * p) * r; // > 0 : croissant ; < 0 : gibbeuse
  if (Math.abs(e) > r * 0.995 && e > 0) return '';
  const waxing = p < 0.5;
  const f = (n) => Number(n.toFixed(2));
  const top = `${f(cx)} ${f(cy - r)}`;
  const bottom = `${f(cx)} ${f(cy + r)}`;
  // Bord éclairé (demi-cercle), puis terminateur (demi-ellipse) pour revenir en haut.
  const outerSweep = waxing ? 1 : 0;
  const innerSweep = (e > 0) === waxing ? 0 : 1;
  return `M${top} A${f(r)} ${f(r)} 0 0 ${outerSweep} ${bottom} A${f(Math.abs(e))} ${f(r)} 0 0 ${innerSweep} ${top}Z`;
}

/**
 * Couverture du ciel d'après l'icône météo : `clear` (étoiles visibles), `partly` (quelques
 * étoiles) ou `overcast` (ciel voilé, pas d'étoiles).
 * @param {string|undefined} icon
 */
export function skyCover(icon) {
  // Le serveur précise le moment : « clear-day », « clear-night », « partly-night »…
  if (!icon || icon.startsWith('clear')) return 'clear';
  if (icon.startsWith('partly')) return 'partly';
  return 'overcast';
}

// ───────────────────────────── Thèmes animés ─────────────────────────────

/**
 * Ce qui tombe derrière la vitre (thème « Fenêtre ») d'après l'icône météo.
 * @param {string|undefined} icon
 * @returns {'rain'|'snow'|'storm'|'fog'|'none'}
 */
export function precipitation(icon) {
  if (icon === 'rain' || icon === 'drizzle') return 'rain';
  if (icon === 'snow' || icon === 'storm' || icon === 'fog') return icon;
  return 'none';
}

/**
 * Tirage pseudo-aléatoire reproductible (même décor à chaque chargement).
 * @param {number} seed entier > 0
 * @returns {() => number} nombres dans [0, 1[
 */
export function seededRandom(seed) {
  let s = seed;
  return () => {
    s = (s * 16807) % 2147483647;
    return s / 2147483647;
  };
}

/**
 * Angles des anneaux du thème « Orbite », en degrés (0 = en haut, sens des aiguilles d'une montre).
 * - `day` : l'heure sur l'anneau de 24 h (minuit en haut) ;
 * - `minute` : la minute (un tour par heure) ; `second` : la seconde (un tour par minute) ;
 * - `rise`, `set` : lever et coucher du soleil sur l'anneau de 24 h (6 h et 18 h s'ils sont inconnus).
 * @param {{hour: number, minute: number, second: number}} parts
 * @param {number} sunriseMin @param {number} sunsetMin (NaN si inconnues)
 */
export function orbitAngles(parts, sunriseMin, sunsetMin) {
  const r = (n) => Math.round(n * 100) / 100;
  const known = validSun(sunriseMin, sunsetMin);
  return {
    day: r(((parts.hour * 60 + parts.minute) / DAY_MIN) * 360),
    minute: r((parts.minute + parts.second / 60) * 6),
    second: parts.second * 6,
    rise: r(((known ? sunriseMin : 360) / DAY_MIN) * 360),
    set: r(((known ? sunsetMin : 1080) / DAY_MIN) * 360),
  };
}

/**
 * Volets du thème « Palettes » : chaque caractère, et celui qu'il remplace s'il vient de changer.
 * Sans texte précédent (premier affichage), tous les volets basculent depuis un blanc.
 * @param {string} text @param {string} previous
 * @returns {{c: string, prev: string, flip: boolean}[]}
 */
export function flapChanges(text, previous) {
  return [...text].map((c, i) => {
    const prev = previous ? [...previous][i] ?? ' ' : ' ';
    return { c, prev, flip: !previous || prev !== c };
  });
}

/**
 * Découpe d'un texte en cascade de volets (« Palettes ») : les mots dont toutes les lettres
 * tiennent dans les `limit` premières basculent une à une ; les suivants apparaissent d'un bloc.
 * Un long fait de l'éphéméride ne crée plus des centaines d'éléments animés sur le Pi.
 * @param {string} text @param {number} limit nombre maximal de lettres animées
 * @returns {{words: string[], rest: string}} mots animés, puis le reste (vide s'il n'y en a pas)
 */
export function splitCascade(text, limit = Infinity) {
  const all = String(text ?? '').split(' ');
  const words = [];
  let used = 0;
  for (const [i, word] of all.entries()) {
    const size = [...word].length;
    if (used + size > limit && words.length) return { words, rest: all.slice(i).join(' ') };
    words.push(word);
    used += size;
  }
  return { words, rest: '' };
}

/** Année de l'éphéméride affichée en filigrane : ses chiffres (« 44 av. J.-C. » → « 44 »). */
export function yearMark(label) {
  const match = /\d+/.exec(label || '');
  return match ? match[0] : '';
}

/**
 * Vrai s'il faut redemander les départs parce que l'heure de début ou de fin de plage est passée.
 * Une seule demande par borne, puis au plus une toutes les {@link BOUNDARY_RETRY_MS} tant que le
 * serveur annonce la même borne (horloge de l'appareil en avance sur celle du serveur).
 * @param {string|null|undefined} boundaryIso borne annoncée par le serveur
 * @param {number} nowMs
 * @param {{boundary: string, at: number}|null} lastAttempt dernière demande faite pour une borne
 */
export function boundaryDue(boundaryIso, nowMs, lastAttempt) {
  if (!boundaryIso || nowMs < Date.parse(boundaryIso)) return false;
  return !lastAttempt || lastAttempt.boundary !== boundaryIso || nowMs - lastAttempt.at >= BOUNDARY_RETRY_MS;
}

/**
 * Vrai pendant la minute du rechargement quotidien (3 h 30), si la page tourne depuis plus d'une heure.
 * Toute la minute compte : un tick retardé ne fait pas sauter le rechargement d'un jour.
 * @param {{hour: number, minute: number}} parts heure locale (voir {@link zonedParts})
 * @param {number} uptimeMs depuis le chargement de la page
 */
export function isDailyReloadTime(parts, uptimeMs) {
  return parts.hour === DAILY_RELOAD.hour && parts.minute === DAILY_RELOAD.minute && uptimeMs > 3_600_000;
}

/**
 * Fait de l'éphéméride à montrer : on passe au suivant toutes les `periodMs`, en boucle.
 * Calculé depuis l'horloge (pas de compteur) : le même fait reste affiché d'une seconde à
 * l'autre, et un rechargement de la page ne fait pas revenir au premier.
 * @param {number} count nombre de faits
 * @param {number} nowMs
 * @param {number} [periodMs]
 * @returns {number} indice, ou -1 s'il n'y a aucun fait
 */
export function ephemerisIndex(count, nowMs, periodMs = EPHEMERIS_ROTATE_MS) {
  if (!count || count < 1) return -1;
  return Math.floor(nowMs / periodMs) % count;
}

/** Titre du panneau de l'éphéméride : « 13 décembre » (date ISO « 2026-12-13 »). Vide si illisible. */
export function ephemerisDay(isoDate) {
  const match = /^\d{4}-(\d{2})-(\d{2})$/.exec(isoDate || '');
  if (!match) return '';
  const month = Number(match[1]);
  const day = Number(match[2]);
  if (month < 1 || month > 12 || day < 1 || day > 31) return '';
  return `${day === 1 ? '1er' : day} ${MONTHS[month - 1]}`;
}

/**
 * Numérote des requêtes pour ne garder que la réponse de la plus récente : une réponse lente
 * arrivée après une plus récente est ignorée au lieu d'écraser des données plus fraîches.
 * @returns {{next: () => number, isLatest: (ticket: number) => boolean}}
 */
export function createSequencer() {
  let last = 0;
  return { next: () => ++last, isLatest: (ticket) => ticket === last };
}

/** Délai maximal d'une requête ordinaire au serveur du Pi. */
export const REQUEST_TIMEOUT_MS = 15_000;

/**
 * Signal d'annulation d'une requête : au bout de `ms` (erreur `TimeoutError`), ou quand
 * `signal` est annulé (erreur `AbortError`). Sans délai, un serveur bloqué laisserait
 * l'écran sur « Mise à jour… » ou la télécommande muette pour toujours.
 * @param {number} ms
 * @param {AbortSignal} [signal] annulation demandée par l'appelant
 * @returns {{signal: AbortSignal, done: () => void}} `done` à appeler une fois la réponse lue
 */
export function requestSignal(ms, signal) {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(new DOMException('Délai dépassé', 'TimeoutError')), ms);
  const forward = () => controller.abort(signal.reason ?? new DOMException('Annulé', 'AbortError'));
  if (signal?.aborted) forward();
  else signal?.addEventListener('abort', forward, { once: true });
  return {
    signal: controller.signal,
    done: () => {
      clearTimeout(timer);
      signal?.removeEventListener('abort', forward);
    },
  };
}

/** `fetch` avec un délai maximal (voir {@link requestSignal}) ; `timeoutMs` et `signal` en options. */
export async function fetchWithTimeout(url, { timeoutMs = REQUEST_TIMEOUT_MS, signal, ...options } = {}) {
  const request = requestSignal(timeoutMs, signal);
  try {
    const response = await fetch(url, { ...options, signal: request.signal });
    // Le corps est lu ici, sous le même délai : un serveur peut bloquer en plein envoi.
    const body = await response.text();
    return { ok: response.ok, status: response.status, body, json: () => JSON.parse(body) };
  } finally {
    request.done();
  }
}

const HTML_ESCAPES = { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' };

/** Échappe un texte avant de l'insérer dans du HTML. */
export function escapeHtml(text) {
  return String(text ?? '').replace(/[&<>"']/g, (c) => HTML_ESCAPES[c]);
}

// ───────────────────────────── Admin ─────────────────────────────

/**
 * Avance une heure « HH:MM » d'un pas, en faisant le tour du cadran.
 * @param {string} hm ex. "23:00"
 * @param {'h'|'m'} part heures (pas de 1 h) ou minutes (pas de 5 min, calées sur 5)
 * @param {number} delta +1 ou -1
 */
export function shiftTime(hm, part, delta) {
  const minutes = timeToMinutes(hm) || 0; // NaN (heure illisible) → minuit
  let h = Math.floor(minutes / 60);
  let m = minutes % 60;
  if (part === 'h') h = (h + delta + 24) % 24;
  else m = ((Math.round(m / 5) * 5 + delta * 5) % 60 + 60) % 60;
  return `${pad2(h)}:${pad2(m)}`;
}

/**
 * Adresse de l'admin depuis un autre appareil, ou la raison pour laquelle il n'y en a pas.
 * Le serveur la calcule (`pairing_address` : « http://raspberry.local », sans « :80 ») ;
 * elle n'est joignable que s'il écoute sur toutes les interfaces (0.0.0.0, ::) ou sur une
 * adresse du réseau local.
 * @param {{host: string, hostname: string, port: number, pairing_address?: string}} system
 */
export function adminAddress(system) {
  const host = String(system?.host ?? '');
  if (['127.0.0.1', 'localhost', '::1'].includes(host) || host.startsWith('127.')) {
    return `Écran du Pi seulement (${host})`;
  }
  const port = Number(system.port) === 80 ? '' : `:${system.port}`;
  const base = system.pairing_address || `http://${system.hostname}.local${port}`;
  return `${base}/admin`;
}

/**
 * Page du téléphone : clé à joindre aux requêtes. La clé complète gardée dans le téléphone si
 * l'adresse porte sa clé limitée (ou rien) ; sinon la clé de l'adresse (raccourci de l'écran
 * d'accueil qui ne partage pas le stockage, ou ancienne adresse qui portait la clé complète).
 * @param {string} fromUrl clé de l'adresse (`#cle=…`)
 * @param {string} full clé complète gardée
 * @param {string} remote clé limitée gardée avec elle
 */
export function phoneToken(fromUrl, full, remote) {
  if (fromUrl && fromUrl !== remote) return fromUrl;
  return full || fromUrl || '';
}

/** Mise à jour annulée au démarrage : « La version abc1234 ne démarrait pas : retour à def5678. » */
export function rollbackText(back) {
  if (!back) return '';
  return `La version ${back.from || '?'} ne démarrait pas : retour automatique à ${back.to || '?'}.`;
}

/** Durée lisible : « 45 s », « 12 min », « 3 h 05 », « 2 j 4 h ». */
export function durationText(seconds) {
  const s = Math.max(0, Math.floor(seconds));
  if (s < 60) return `${s} s`;
  const min = Math.floor(s / 60);
  if (min < 60) return `${min} min`;
  const h = Math.floor(min / 60);
  if (h < 24) return `${h} h ${pad2(min % 60)}`;
  return `${Math.floor(h / 24)} j ${h % 24} h`;
}

/** « à l'instant », « il y a 3 min », « il y a 2 h 10 » ; tiret si jamais. */
export function agoText(iso, nowMs) {
  if (!iso) return '—';
  const seconds = (nowMs - Date.parse(iso)) / 1000;
  return seconds < 30 ? 'à l\'instant' : `il y a ${durationText(seconds)}`;
}
