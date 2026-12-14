/**
 * Thème « Ciel » : fond aux couleurs du ciel du moment, étoiles les nuits dégagées, course du
 * soleil (ou de la lune) au-dessus de l'horizon, et année de l'éphéméride en filigrane.
 *
 * Le thème « Classique » n'utilise rien de ce module : le calque `.ciel` reste invisible et
 * aucune animation ne tourne. Les calques de couleur passent de l'un à l'autre par un fondu
 * d'opacité (seule propriété animée, fluide sur le Pi).
 * @module theme
 */

import * as L from './lib.js';

export const THEMES = ['classique', 'ciel'];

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
}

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
