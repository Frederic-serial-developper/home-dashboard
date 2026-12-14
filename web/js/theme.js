/**
 * Thèmes de l'écran.
 *
 * - « Classique » : n'utilise rien de ce module (halo de `.sky`, géré par app.js).
 * - « Ciel » : fond aux couleurs du ciel du moment, étoiles les nuits dégagées, course du soleil
 *   (ou de la lune) au-dessus de l'horizon, et année de l'éphéméride en filigrane.
 * - « Aurore » : aurore boréale qui ondule sous les étoiles ; elle pâlit par temps couvert.
 * - « Fenêtre » : la ville floue derrière une vitre, avec la météo réelle (pluie, neige,
 *   brouillard, orage).
 * - « Palettes » : tableau de gare ; l'heure, la date et l'éphéméride sur des volets qui basculent.
 * - « Orbite » : l'heure en système planétaire (anneau du jour avec le vrai lever et coucher).
 * - « Néon » : soleil couchant rétro, sol quadrillé qui défile, heure en tube néon.
 *
 * Chaque thème a son calque décoratif (`.ciel`, `.fx--…`), invisible et immobile tant qu'il n'est
 * pas choisi : les animations ne sont déclarées que pour le thème actif, et seules transform et
 * opacity sont animées (fluide sur le Pi). Ces calques ne captent aucun toucher.
 * @module theme
 */

import * as L from './lib.js';

export const THEMES = ['classique', 'ciel', 'aurore', 'fenetre', 'palettes', 'orbite', 'neon'];

const STAR_COUNT = 110;
const TWINKLE_EVERY = 6;          // une étoile sur 6 scintille
const ARC_W = 1160;               // repère du dessin de l'arc (unités SVG)
const ARC_H = 400;                // hauteur de l'horizon dans ce repère
const LABEL_INSET = 70;           // libellés écartés des extrémités : l'astre ne les cache pas au lever

const sky = { built: false, arc: '', year: '' };

const $ = (sel) => document.querySelector(sel);

/** Applique le thème choisi dans la configuration (inconnu ou absent : « classique »). */
export function applyTheme(name) {
  const theme = THEMES.includes(name) ? name : 'classique';
  if (document.body.dataset.theme === theme) return;
  document.body.dataset.theme = theme;
  sky.arc = '';  // redessine l'arc au prochain rendu
  sky.year = '';
  // Couleurs du moment posées sans fondu au retour sur « Ciel » (le moment a pu changer entre-temps).
  $('.js-ciel')?.classList.remove('is-live');
  // Volets : tout bascule à l'arrivée sur « Palettes » ; anneaux d'« Orbite » posés sans glisser.
  flaps.clock = { key: '', hm: '', ss: '', html: '' };
  orbit.angles = null;
}

/** Thème actif (« classique » tant que la configuration n'est pas chargée). */
export const currentTheme = () => document.body.dataset.theme || 'classique';

/** Vrai si le thème « Ciel » est actif. */
export function isSkyTheme() {
  return document.body.dataset.theme === 'ciel';
}

/**
 * Met à jour le ciel. Appelé chaque seconde : le DOM n'est touché que si quelque chose change.
 * @param {{now: Date, timeZone: string, weather: any, yearLabel: string}} input
 *   `yearLabel` : année du fait de l'éphéméride affiché (vide si aucun)
 */
export function renderSky({ now, timeZone, weather, yearLabel }) {
  if (!isSkyTheme()) return;
  const root = $('.js-ciel');
  if (!root) return;
  const parts = L.zonedParts(now, timeZone);
  const nowMin = parts.hour * 60 + parts.minute;
  const sunrise = L.timeToMinutes(weather?.sun?.sunrise);
  const sunset = L.timeToMinutes(weather?.sun?.sunset);
  const phase = L.skyPhase(nowMin, sunrise, sunset);
  const cover = L.skyCover(weather?.current?.icon);
  if (root.dataset.phase !== phase) root.dataset.phase = phase;
  if (root.dataset.cover !== cover) root.dataset.cover = cover;
  if (!sky.built) buildStars(root.querySelector('.js-stars'));
  if (!root.classList.contains('is-live')) {
    // Premier rendu : couleurs posées sans fondu ; ensuite, fondu lent entre deux moments.
    requestAnimationFrame(() => requestAnimationFrame(() => root.classList.add('is-live')));
  }
  renderArc(root.querySelector('.js-arc'), nowMin, sunrise, sunset, now.getTime(), weather?.sun);
  renderYear(root.querySelector('.js-year'), L.yearMark(yearLabel));
}

/** Étoiles : placées une fois pour toutes (même tirage à chaque chargement). */
function buildStars(el) {
  if (!el) return;
  let seed = 7;
  const rnd = () => {
    seed = (seed * 16807) % 2147483647;
    return seed / 2147483647;
  };
  let html = '';
  for (let i = 0; i < STAR_COUNT; i += 1) {
    const r = rnd();
    const size = r < 0.1 ? 3 : r < 0.5 ? 2 : 1.4;
    const x = (rnd() * 100).toFixed(2);
    const y = (rnd() * 72).toFixed(2);
    const o = (0.25 + rnd() * 0.6).toFixed(2);
    const twinkle = i % TWINKLE_EVERY === 0;
    const delay = (rnd() * 6).toFixed(2);
    html += `<i${twinkle ? ' class="tw"' : ''} style="left:${x}%;top:${y}%;width:${size}px;height:${size}px;`
      + `--o:${o};${twinkle ? `animation-delay:-${delay}s;` : ''}"></i>`;
  }
  el.innerHTML = html;
  sky.built = true;
}

/** Arc du soleil (le jour) ou de la lune (la nuit), avec les heures de lever et de coucher. */
function renderArc(el, nowMin, sunrise, sunset, nowMs, sun) {
  if (!el) return;
  const course = L.sunCourse(nowMin, sunrise, sunset);
  if (!course) {
    if (sky.arc !== '') {
      el.innerHTML = '';
      sky.arc = '';
    }
    return;
  }
  // Position arrondie au millième : le dessin change environ une fois par minute.
  const t = Math.round(course.t * 1000) / 1000;
  const key = `${course.day}|${t}|${sun.sunrise}|${sun.sunset}`;
  if (key === sky.arc) return;
  sky.arc = key;
  const cx = ARC_W / 2;
  const cy = -ARC_H + 40;           // point de contrôle : sommet de l'arc vers y = 20
  const at = (u) => [
    (1 - u) * (1 - u) * 0 + 2 * (1 - u) * u * cx + u * u * ARC_W,
    (1 - u) * (1 - u) * ARC_H + 2 * (1 - u) * u * cy + u * u * ARC_H,
  ];
  const [x, y] = at(t).map((n) => Number(n.toFixed(1)));
  let body;
  if (course.day) {
    body = `<circle cx="${x}" cy="${y}" r="44" fill="url(#ciel-sun)"/><circle cx="${x}" cy="${y}" r="9" fill="#FFE3A8"/>`;
  } else {
    const lit = L.moonPath(L.moonPhase(nowMs), x, y, 14);
    body = `<circle cx="${x}" cy="${y}" r="30" fill="url(#ciel-moon)"/>`
      + `<circle cx="${x}" cy="${y}" r="14" fill="#E9ECF5" fill-opacity="0.08"/>`
      + (lit ? `<path d="${lit}" fill="#E9ECF5"/>` : '');
  }
  const [left, right] = course.day
    ? [`Lever ${sun.sunrise}`, `Coucher ${sun.sunset}`]
    : [`Coucher ${sun.sunset}`, `Lever ${sun.sunrise}`];
  el.innerHTML = `<svg viewBox="0 -20 ${ARC_W} ${ARC_H + 60}" preserveAspectRatio="xMidYMid meet">
    <defs>
      <radialGradient id="ciel-sun"><stop offset="0" stop-color="#FFD58A" stop-opacity=".9"/><stop offset="1" stop-color="#FFB547" stop-opacity="0"/></radialGradient>
      <radialGradient id="ciel-moon"><stop offset="0" stop-color="#C9D3FF" stop-opacity=".22"/><stop offset="1" stop-color="#C9D3FF" stop-opacity="0"/></radialGradient>
      <linearGradient id="ciel-path" x1="0" x2="1"><stop offset="0" stop-color="#fff" stop-opacity=".03"/><stop offset=".5" stop-color="#fff" stop-opacity=".24"/><stop offset="1" stop-color="#fff" stop-opacity=".03"/></linearGradient>
    </defs>
    <path d="M0 ${ARC_H} Q${cx} ${cy} ${ARC_W} ${ARC_H}" fill="none" stroke="url(#ciel-path)" stroke-width="1.5" stroke-dasharray="2 7" stroke-linecap="round"/>
    <line x1="-30" y1="${ARC_H}" x2="${ARC_W + 30}" y2="${ARC_H}" stroke="rgba(255,255,255,.08)"/>
    ${body}
    <text x="${LABEL_INSET}" y="${ARC_H - 12}" class="ciel__label">${L.escapeHtml(left)}</text>
    <text x="${ARC_W - LABEL_INSET}" y="${ARC_H - 12}" text-anchor="end" class="ciel__label">${L.escapeHtml(right)}</text>
  </svg>`;
}

/** Année du fait de l'éphéméride, en très grand et en simple contour ; fondu à chaque changement. */
function renderYear(el, year) {
  if (!el || year === sky.year) return;
  sky.year = year;
  el.innerHTML = year ? `<span>${L.escapeHtml(year)}</span>` : '';
}

// ───────────────────────────── Thèmes animés ─────────────────────────────

/** Décors déjà construits (étoiles, gouttes, flocons… placés une fois pour toutes). */
const built = new Set();
/** Dernier état des volets de l'horloge (« Palettes »). */
const flaps = { clock: { key: '', hm: '', ss: '', html: '' } };
/** Derniers angles des anneaux (« Orbite »). */
const orbit = { angles: null };

/**
 * Met à jour le thème actif. Appelé chaque seconde : le DOM n'est touché que si quelque chose change.
 * @param {{now: Date, timeZone: string, weather: any, yearLabel: string}} input
 */
export function renderThemes(input) {
  const theme = currentTheme();
  if (theme === 'ciel') renderSky(input);
  else if (theme === 'aurore') renderAurora(input.weather);
  else if (theme === 'fenetre') renderWindow(input.weather);
  else if (theme === 'orbite') renderOrbit(input);
}

/** Étoiles d'un décor (« Aurore », « Orbite »). */
function buildStarField(el, count, seed, maxTop) {
  const rnd = L.seededRandom(seed);
  let html = '';
  for (let i = 0; i < count; i += 1) {
    const size = (1 + rnd() * 1.6).toFixed(1);
    html += `<i style="left:${(rnd() * 100).toFixed(2)}%;top:${(rnd() * maxTop).toFixed(2)}%;`
      + `width:${size}px;height:${size}px;--o:${(0.3 + rnd() * 0.6).toFixed(2)};`
      + `animation-delay:-${(rnd() * 6).toFixed(2)}s"></i>`;
  }
  el.innerHTML = html;
}

/** Construit une fois le décor d'un thème. */
function buildOnce(theme, build) {
  if (built.has(theme)) return;
  build();
  built.add(theme);
}

/** « Aurore » : étoiles, et aurore pâlie par temps couvert. */
function renderAurora(weather) {
  const root = $('.js-fx-aurore');
  if (!root) return;
  buildOnce('aurore', () => buildStarField(root.querySelector('.js-fx-stars'), 60, 7, 70));
  const cover = L.skyCover(weather?.current?.icon);
  if (root.dataset.cover !== cover) root.dataset.cover = cover;
}

/** « Fenêtre » : lumières floues, gouttes, flocons ; ce qui tombe suit la météo réelle. */
function renderWindow(weather) {
  const root = $('.js-fx-fenetre');
  if (!root) return;
  buildOnce('fenetre', () => buildWindow(root));
  const precip = L.precipitation(weather?.current?.icon);
  const day = weather?.current?.is_day ? 'day' : 'night';
  if (root.dataset.precip !== precip) root.dataset.precip = precip;
  if (root.dataset.day !== day) root.dataset.day = day;
}

function buildWindow(root) {
  const rnd = L.seededRandom(11);
  const hues = ['255,176,90', '255,120,90', '120,200,220', '255,214,140', '200,140,255'];
  let bokeh = '';
  for (let i = 0; i < 18; i += 1) {
    const s = (2 + rnd() * 5.5).toFixed(2);
    const c = hues[Math.floor(rnd() * hues.length)];
    bokeh += `<i style="left:${(rnd() * 100).toFixed(1)}%;top:${(30 + rnd() * 66).toFixed(1)}%;width:${s}rem;height:${s}rem;`
      + `background:radial-gradient(circle,rgba(${c},.55) 0%,rgba(${c},.18) 55%,rgba(${c},0) 70%);`
      + `--d:${(5 + rnd() * 6).toFixed(1)}s;animation-delay:-${(rnd() * 6).toFixed(1)}s"></i>`;
  }
  let rain = '';
  for (let i = 0; i < 70; i += 1) {
    rain += `<i style="left:${(rnd() * 100).toFixed(1)}%;height:${(1.1 + rnd() * 1.4).toFixed(2)}rem;`
      + `--d:${(0.55 + rnd() * 0.4).toFixed(2)}s;animation-delay:-${rnd().toFixed(2)}s"></i>`;
  }
  let beads = '';
  for (let i = 0; i < 28; i += 1) {
    const s = (0.25 + rnd() * 0.55).toFixed(2);
    beads += `<i style="left:${(rnd() * 100).toFixed(1)}%;top:${(rnd() * 80).toFixed(1)}%;width:${s}rem;height:${(s * 1.15).toFixed(2)}rem;`
      + `--d:${(7 + rnd() * 9).toFixed(1)}s;animation-delay:-${(rnd() * 14).toFixed(1)}s"></i>`;
  }
  let snow = '';
  for (let i = 0; i < 80; i += 1) {
    const s = (2 + rnd() * 4).toFixed(1);
    snow += `<i style="left:${(rnd() * 100).toFixed(1)}%;width:${s}px;height:${s}px;--o:${(0.5 + rnd() * 0.5).toFixed(2)};`
      + `--d:${(7 + rnd() * 7).toFixed(1)}s;animation-delay:-${(rnd() * 14).toFixed(1)}s"></i>`;
  }
  root.querySelector('.js-fx-bokeh').innerHTML = bokeh;
  root.querySelector('.js-fx-rain').innerHTML = rain;
  root.querySelector('.js-fx-beads').innerHTML = beads;
  root.querySelector('.js-fx-snow').innerHTML = snow;
}

/** « Orbite » : étoiles qui tournent lentement, anneaux du jour, des minutes et des secondes. */
function renderOrbit({ now, timeZone, weather }) {
  const root = $('.js-fx-orbite');
  if (root) buildOnce('orbite', () => buildStarField(root.querySelector('.js-fx-stars'), 90, 23, 100));
  const ring = $('.js-orbit');
  if (!ring) return;
  const angles = L.orbitAngles(L.zonedParts(now, timeZone),
    L.timeToMinutes(weather?.sun?.sunrise), L.timeToMinutes(weather?.sun?.sunset));
  const prev = orbit.angles;
  for (const key of ['day', 'minute', 'second', 'rise', 'set']) {
    if (prev && prev[key] === angles[key]) continue;
    // Passage de 59 à 0 (ou premier affichage) : l'anneau se replace sans faire un tour à l'envers.
    const jump = !prev || angles[key] < prev[key];
    ring.classList.toggle(`is-jump-${key}`, jump);
    ring.style.setProperty(`--${key}`, `${angles[key]}deg`);
  }
  orbit.angles = angles;
}

// ───────────────────────────── Volets (« Palettes ») ─────────────────────────────

const esc = L.escapeHtml;

/** Volets d'un texte : ceux qui changent basculent, l'ancien caractère se rabattant vers le bas. */
function flapRow(text, previous, delayStep) {
  let n = 0;
  return L.flapChanges(text, previous).map(({ c, prev, flip }) => {
    if (c === ':') return '<span class="flap flap--sep">:</span>';
    const delay = flip ? ` style="--i:${n++ * delayStep}"` : '';
    return `<span class="flap${flip ? ' is-flip' : ''}"${flip ? ` data-prev="${esc(prev)}"` : ''}${delay}>${esc(c)}</span>`;
  }).join('');
}

/**
 * Contenu de l'horloge propre au thème, ou '' pour l'horloge ordinaire.
 * Le même contenu est rendu tant que l'heure ne change pas (le volet en mouvement n'est pas coupé).
 */
export function clockHtml(hm, ss, showSeconds) {
  if (currentTheme() !== 'palettes') return '';
  const state = flaps.clock;
  const key = `${hm}|${showSeconds ? ss : ''}`;
  if (state.key === key) return state.html;
  const seconds = showSeconds ? `<span class="clock__s">${flapRow(ss, state.ss, 1)}</span>` : '';
  state.html = `<span class="clock__hm">${flapRow(hm, state.hm, 1)}</span>${seconds}`;
  state.key = key;
  state.hm = hm;
  state.ss = showSeconds ? ss : '';
  return state.html;
}

/** Lettres animées au plus pour un fait de l'éphéméride (le reste apparaît d'un bloc). */
const EPHEMERIS_FLAP_LETTERS = 48;

/**
 * Lettres qui se retournent en cascade, mot par mot (un mot ne se coupe jamais en fin de ligne).
 * Au-delà de `limit` lettres, le texte restant apparaît d'un seul fondu.
 */
function cascade(text, cls, offset = 0, limit = Infinity) {
  let n = offset;
  const { words, rest } = L.splitCascade(text, limit);
  const animated = words.map((word) => `<span class="flapw">${[...word].map((c) =>
    `<span class="${cls}" style="--i:${n++}">${esc(c)}</span>`).join('')}</span>`).join(' ');
  return rest ? `${animated} <span class="flapr" style="--i:${n}">${esc(rest)}</span>` : animated;
}

/** Date propre au thème (lettres sur volets en « Palettes »), ou '' pour la date ordinaire. */
export function dateHtml(text) {
  if (currentTheme() !== 'palettes') return '';
  return cascade(text.toUpperCase(), 'flapc');
}

/** Fait de l'éphéméride propre au thème (« Palettes » : lettres en cascade), ou ''. */
export function ephemerisHtml(event) {
  if (currentTheme() !== 'palettes') return '';
  const year = String(event.year_label || '');
  return `<span class="ephem__item ephem__item--board">
    <span class="ephem__year">${cascade(year, 'flapl')}</span>
    <span class="ephem__text">${cascade(String(event.text || '').toUpperCase(), 'flapl', [...year].length,
    EPHEMERIS_FLAP_LETTERS)}</span>
  </span>`;
}
