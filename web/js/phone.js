/**
 * Quai — page du téléphone (/telephone) : association, puis télécommande et admin.
 *
 * - Le QR code affiché sur l'écran du Pi mène à `/telephone#code=…` : la page demande
 *   un nom pour le téléphone, puis échange le code contre une **clé** d'accès.
 * - La clé est gardée dans le téléphone (stockage local) et jointe à chaque requête
 *   (en-tête `X-Quai-Phone`).
 * - L'adresse (`#cle=…`, jamais envoyée au serveur ni à un autre site) ne porte que la
 *   **clé limitée** : télécommande et réglages, ni redémarrage ni mise à jour. Un raccourci
 *   ajouté à l'écran d'accueil la retrouve, même sur iPhone où il ne partage pas le
 *   stockage de Safari ; une adresse partagée ou restée dans l'historique n'en dit pas plus.
 * - Sans clé valable, la page reste en lecture seule.
 * @module phone
 */

import { installAdmin, openAdmin } from './admin.js';
import { phoneToken, escapeHtml as esc, fetchWithTimeout } from './lib.js';

/** Clé complète du téléphone, et clé limitée qui lui correspond (celle de l'adresse). */
const STORAGE_KEY = 'quai.phone';
const REMOTE_STORAGE_KEY = 'quai.phone.remote';
const RESTART_POLL_MS = 2_000;

function stored(name) {
  try { return localStorage.getItem(name) || ''; } catch { return ''; }
}

function store(name, value) {
  try { localStorage.setItem(name, value); } catch { /* navigation privée : l'adresse suffit */ }
}

/** Retient une clé complète et sa clé limitée ; l'adresse ne garde que la seconde. */
function remember(full, remote) {
  store(STORAGE_KEY, full);
  store(REMOTE_STORAGE_KEY, remote);
  const hash = `#cle=${encodeURIComponent(remote)}`;
  if (window.location.hash !== hash) window.history.replaceState(null, '', `${window.location.pathname}${hash}`);
}

/** Nom proposé pour le téléphone, à partir du navigateur. */
export function guessName(userAgent) {
  if (/iPhone/.test(userAgent)) return 'iPhone';
  if (/iPad/.test(userAgent)) return 'iPad';
  if (/Android/.test(userAgent)) return /Mobile/.test(userAgent) ? 'Téléphone Android' : 'Tablette Android';
  return 'Téléphone';
}

const CHECK = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M5 12.5l4.5 4.5L19 7.5"/></svg>';

/** Écran « Presque terminé » : nom du téléphone, puis association. */
function showPairing(code) {
  const root = document.querySelector('.js-pairing');
  root.hidden = false;
  root.innerHTML = `
    <div class="pair-ph__hero">${CHECK}</div>
    <h1>Presque terminé</h1>
    <p class="pair-ph__lead">Ce téléphone pourra piloter l'écran Quai depuis le Wi-Fi de la maison.</p>
    <form class="pair-ph__form js-pair-form">
      <label for="pair-name">Nom de ce téléphone</label>
      <input id="pair-name" class="js-pair-name" maxlength="40" autocomplete="off" enterkeyhint="done"
        value="${esc(guessName(navigator.userAgent))}">
      <small>Affiché sur l'écran quand vous faites une action, et dans la liste des téléphones.</small>
      <button class="pair-ph__ok tap" type="submit">Associer</button>
      <p class="pair-ph__error js-pair-error" role="alert"></p>
    </form>
    <p class="pair-ph__tip">Ajoutez ensuite la page à l'écran d'accueil pour l'ouvrir comme une application.</p>`;
  const form = root.querySelector('.js-pair-form');
  form.addEventListener('submit', async (event) => {
    event.preventDefault();
    const button = form.querySelector('button');
    const error = root.querySelector('.js-pair-error');
    button.disabled = true;
    error.textContent = '';
    try {
      const response = await fetchWithTimeout('api/phone/pair', {
        method: 'POST',
        cache: 'no-store',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ code, name: root.querySelector('.js-pair-name').value }),
      });
      let data = {};
      try { data = response.json(); } catch { /* réponse vide */ }
      if (!response.ok) throw new Error(data.error || `Erreur ${response.status}`);
      remember(data.token, data.remote_token);
      root.hidden = true;
      showAdmin(data.token);
    } catch (e) {
      const offline = e instanceof TypeError || e.name === 'TimeoutError' || e.name === 'AbortError';
      error.textContent = offline ? 'Écran injoignable : êtes-vous sur le Wi-Fi de la maison ?' : e.message;
      button.disabled = false;
    }
  });
}

/** Le service redémarre : on attend le nouveau serveur, puis on recharge la page. */
function waitForRestart() {
  let instance = null;
  const started = Date.now();
  const poll = setInterval(async () => {
    if (Date.now() - started > 120_000) clearInterval(poll);
    try {
      const config = (await fetchWithTimeout('api/config', { cache: 'no-store', timeoutMs: 5_000 })).json();
      if (instance === null) instance = config.instance;
      else if (config.instance !== instance) window.location.reload();
    } catch { /* serveur en cours de redémarrage */ }
  }, RESTART_POLL_MS);
}

function showAdmin(token) {
  installAdmin({
    onSaved: () => {},
    // Le serveur renvoie la clé limitée quand la page a utilisé la clé complète : c'est elle
    // qui va dans l'adresse (ancienne adresse avec la clé complète : remplacée ici).
    onLoaded: (data) => { if (data.remote_token) remember(token, data.remote_token); },
    onRestart: waitForRestart,
    onRefresh: async () => {
      await fetchWithTimeout('api/refresh', {
        method: 'POST', cache: 'no-store', headers: { 'Content-Type': 'application/json' }, body: '{}',
      }).catch(() => {});
    },
  }, { mode: 'phone', token });
  openAdmin();
}

function start() {
  const hash = new URLSearchParams(window.location.hash.slice(1));
  const code = hash.get('code');
  if (code) showPairing(code);
  else showAdmin(phoneToken(hash.get('cle') || '', stored(STORAGE_KEY), stored(REMOTE_STORAGE_KEY)));
}

start();
