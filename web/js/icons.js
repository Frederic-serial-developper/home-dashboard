/**
 * Icônes météo SVG dessinées pour Quai.
 *
 * Toutes les formes et dégradés sont définis une seule fois dans un « sprite »
 * inséré dans la page ; chaque icône n'est ensuite qu'un `<use>`. Cela évite
 * les identifiants de dégradés en double et allège le DOM.
 * @module icons
 */

/** Nuage de base (zone ≈ 8–56 × 16–50 dans une grille 64 × 64). */
const CLOUD = 'M20 50H46a10 10 0 0 0 1.5-19.9A14 14 0 0 0 21 27a11.5 11.5 0 0 0-1 23z';
const MOON = 'M38 9A22 22 0 1 0 55 41A19 19 0 0 1 38 9Z';

const RAYS = Array.from({ length: 8 }, (_, i) => {
  const a = (i * Math.PI) / 4;
  const p = (r) => `${(32 + r * Math.cos(a)).toFixed(1)} ${(32 + r * Math.sin(a)).toFixed(1)}`;
  return `M${p(17)}L${p(23)}`;
}).join('');

const sun = (t = '') => `<g ${t}><path d="${RAYS}" stroke="#FFC861" stroke-width="3.2" stroke-linecap="round"/>`
  + '<circle cx="32" cy="32" r="12" fill="url(#qg-sun)"/></g>';
const moon = (t = '') => `<g ${t}><path d="${MOON}" fill="url(#qg-moon)"/></g>`;
const cloud = (t = '', fill = 'qg-cloud') => `<use href="#q-cloud" fill="url(#${fill})" ${t}/>`;
const drops = (shape) => [18, 30, 42].map((x, i) => shape(x, i)).join('');

const SYMBOLS = {
  'clear-day': sun(),
  'clear-night': moon('transform="translate(2 0)"'),
  'partly-day': sun('transform="translate(-6 -6) scale(.82)"') + cloud('transform="translate(6 6) scale(.86)"'),
  'partly-night': moon('transform="translate(-4 -6) scale(.78)"') + cloud('transform="translate(6 6) scale(.86)"'),
  cloudy: cloud('transform="translate(14 -4) scale(.72)"', 'qg-cloud-dark') + cloud('transform="translate(-2 4)"'),
  fog: cloud('transform="translate(0 -8)"', 'qg-cloud-dark')
    + '<path d="M12 50H52M18 57H46" stroke="#AEB7C7" stroke-width="3.4" stroke-linecap="round"/>',
  drizzle: cloud('transform="translate(0 -9)"')
    + drops((x, i) => `<circle cx="${x + 2}" cy="${50 + (i % 2) * 6}" r="2.4" fill="url(#qg-drop)"/>`),
  rain: cloud('transform="translate(0 -9)"', 'qg-cloud-dark')
    + drops((x, i) => `<path d="M${x + 4} ${46 + (i % 2) * 3}l-4 10" stroke="url(#qg-drop)" stroke-width="3.4" stroke-linecap="round"/>`),
  snow: cloud('transform="translate(0 -9)"')
    + drops((x, i) => {
      const y = 50 + (i % 2) * 6;
      return `<path d="M${x + 2} ${y - 4}v8M${x - 1.5} ${y - 2}l7 4M${x - 1.5} ${y + 2}l7-4" stroke="#E6F1FF" stroke-width="2" stroke-linecap="round"/>`;
    }),
  storm: cloud('transform="translate(0 -9)"', 'qg-cloud-storm')
    + '<path d="M34 38l-9 13h7l-4 11 12-15h-7l4-9z" fill="url(#qg-bolt)"/>',
};

const DEFS = `
  <linearGradient id="qg-sun" x1="0" y1="0" x2="1" y2="1"><stop offset="0" stop-color="#FFE38F"/><stop offset="1" stop-color="#FFA53D"/></linearGradient>
  <linearGradient id="qg-moon" x1="0" y1="0" x2="1" y2="1"><stop offset="0" stop-color="#F7F3E6"/><stop offset="1" stop-color="#B9C2D8"/></linearGradient>
  <linearGradient id="qg-cloud" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="#F6F8FC"/><stop offset="1" stop-color="#B6C0D3"/></linearGradient>
  <linearGradient id="qg-cloud-dark" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="#C3CBDA"/><stop offset="1" stop-color="#7E899E"/></linearGradient>
  <linearGradient id="qg-cloud-storm" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="#9AA3B6"/><stop offset="1" stop-color="#596277"/></linearGradient>
  <linearGradient id="qg-drop" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="#8FD0FF"/><stop offset="1" stop-color="#3D8BFF"/></linearGradient>
  <linearGradient id="qg-bolt" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="#FFE38F"/><stop offset="1" stop-color="#FFB547"/></linearGradient>
  <path id="q-cloud" d="${CLOUD}"/>`;

/** Noms d'icônes disponibles (identiques à ceux renvoyés par le serveur). */
export const ICON_NAMES = Object.keys(SYMBOLS);

/** Insère le sprite dans la page (une seule fois). Il ne doit pas être en `display:none`. */
export function installIcons(doc = document) {
  if (doc.getElementById('quai-icons')) return;
  const symbols = Object.entries(SYMBOLS)
    .map(([name, body]) => `<symbol id="qi-${name}" viewBox="0 0 64 64">${body}</symbol>`).join('');
  const holder = doc.createElement('div');
  holder.innerHTML = `<svg id="quai-icons" width="0" height="0" style="position:absolute" aria-hidden="true"><defs>${DEFS}</defs>${symbols}</svg>`;
  doc.body.prepend(holder.firstChild);
}

/**
 * Code HTML d'une icône.
 * @param {string} name ex. "partly-day" ; inconnu → nuage
 * @param {string} [cls] classes CSS supplémentaires (la taille se règle en CSS)
 */
export function icon(name, cls = '') {
  const id = SYMBOLS[name] ? name : 'cloudy';
  return `<svg class="ico ${cls}" viewBox="0 0 64 64" aria-hidden="true"><use href="#qi-${id}"/></svg>`;
}
