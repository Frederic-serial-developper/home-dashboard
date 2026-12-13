/**
 * Quai — interface d'admin, pensée pour le doigt : réglages simples et état du serveur.
 *
 * - S'ouvre par un appui long sur l'heure (ou à l'adresse /admin).
 * - Chaque changement est appliqué tout de suite et enregistré dans config.toml
 *   (regroupé après un court délai, pour les appuis répétés sur + / −).
 * - Se referme seule après 3 minutes sans toucher l'écran.
 * @module admin
 */

import * as L from './lib.js';

const SAVE_DELAY_MS = 700;
const IDLE_MS = 180_000;
const HEALTH_POLL_MS = 5_000;
const CONFIRM_MS = 4_000;

const esc = L.escapeHtml;

/** Actions refusées quand l'admin est ouverte depuis un autre appareil que le Pi. */
const WRITE_ACTIONS = new Set(['toggle', 'choice', 'time', 'restart', 'kiosk', 'update-check', 'update-install']);
const READ_ONLY_TEXT = 'Lecture seule : les modifications se font sur l\'écran du Pi.';

/** Vrai si l'admin est consultée depuis un autre appareil (le serveur refuse alors les modifications). */
const readOnly = () => !!admin.data?.system?.read_only;

const admin = {
  el: null,
  hooks: null,
  open: false,
  tab: 'settings',
  data: null,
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
};

/**
 * @param {{onSaved: () => void, onRestart: () => void, onRefresh: () => Promise<void>}} hooks
 */
export function installAdmin(hooks) {
  admin.hooks = hooks;
  admin.el = document.querySelector('.js-admin');
  admin.el.addEventListener('click', onClick);
  admin.el.addEventListener('pointerdown', armIdle, { passive: true });
}

export const isAdminOpen = () => admin.open;

export function openAdmin() {
  if (admin.open) return;
  admin.open = true;
  admin.tab = 'settings';
  admin.confirm.until = 0;
  admin.update = { busy: '', result: null, error: '', details: '' };
  admin.el.hidden = false;
  admin.el.setAttribute('aria-hidden', 'false');
  // Une image plus tard, pour que la transition d'ouverture se joue.
  requestAnimationFrame(() => document.body.classList.add('admin-open'));
  render();
  load();
  armIdle();
  clearInterval(admin.pollTimer);
  admin.pollTimer = setInterval(() => { if (admin.tab !== 'settings') load(); }, HEALTH_POLL_MS);
}

export function closeAdmin() {
  if (!admin.open) return;
  if (Object.keys(admin.pending).length) save();
  admin.open = false;
  clearTimeout(admin.idleTimer);
  clearInterval(admin.pollTimer);
  document.body.classList.remove('admin-open');
  admin.el.setAttribute('aria-hidden', 'true');
  setTimeout(() => { if (!admin.open) admin.el.hidden = true; }, 300);
}

function armIdle() {
  clearTimeout(admin.idleTimer);
  if (admin.open) admin.idleTimer = setTimeout(closeAdmin, IDLE_MS);
}

// ───────────────────────────── Échanges avec le serveur ─────────────────────────────

async function postJson(path, payload) {
  const response = await fetch(path, {
    method: 'POST',
    cache: 'no-store',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  });
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw Object.assign(new Error(data.error || `HTTP ${response.status}`), { details: data.details || '' });
  return data;
}

async function load() {
  try {
    const response = await fetch('api/admin', { cache: 'no-store' });
    if (!response.ok) throw new Error(`HTTP ${response.status}`);
    admin.data = await response.json();
    admin.error = '';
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
    const result = await postJson('api/admin/settings', { changes });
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
  const { adm, key, value, step } = target.dataset;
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
      render();
      if (value !== 'settings') load();
      break;
    case 'toggle': change(key, !values[key]); break;
    case 'choice': change(key, value); break;
    case 'time': {
      const [part, delta] = step.split(':');
      change(key, L.shiftTime(values[key], part, Number(delta)));
      break;
    }
    case 'refresh':
      target.disabled = true;
      admin.hooks.onRefresh().then(() => { toast('Données mises à jour', 'ok'); load(); });
      break;
    case 'reload': window.location.reload(); break;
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

function render() {
  if (!admin.el) return;
  const tabs = [['settings', 'Réglages'], ['status', 'État'], ['maintenance', 'Maintenance']].map(([id, label]) => `
    <button class="adm-tab tap${admin.tab === id ? ' is-active' : ''}" data-adm="tab" data-value="${id}"
      role="tab" aria-selected="${admin.tab === id}">${label}</button>`).join('');
  let content;
  if (admin.restarting) content = restartingHtml();
  else if (admin.update.busy === 'install') content = busyHtml('Installation de la mise à jour… vérification par les tests.');
  else if (!admin.data) content = `<div class="adm-empty">${esc(admin.error || 'Chargement…')}</div>`;
  else content = { settings: settingsHtml, status: statusHtml, maintenance: maintenanceHtml }[admin.tab]();
  const html = `
    <header class="adm-head">
      <h2>Admin</h2>
      <div class="adm-tabs" role="tablist">${tabs}</div>
      <button class="adm-close tap" data-adm="close" aria-label="Fermer">
        <svg viewBox="0 0 24 24" aria-hidden="true"><path d="M6 6l12 12M18 6L6 18"/></svg>
      </button>
    </header>
    <div class="adm-body">${content}</div>`;
  const root = admin.el.querySelector('.js-admin-root');
  if (root.__html !== html) {
    const scroll = root.querySelector('.adm-body')?.scrollTop || 0;
    root.innerHTML = html;
    root.__html = html;
    const body = root.querySelector('.adm-body');
    if (body) body.scrollTop = scroll;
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

function settingsHtml() {
  const v = currentValues();
  const slots = admin.data.settings.slots || [];
  const nightOff = !v['night_mode.enabled'] || readOnly();
  const status = readOnly() ? READ_ONLY_TEXT
    : admin.saving ? 'Enregistrement…' : (Object.keys(admin.pending).length ? 'Modifié' : '');
  return `
    <div class="adm-grid">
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
  const address = system.host === '0.0.0.0'
    ? `http://${system.hostname}.local:${system.port}/admin`
    : `Écran du Pi seulement (${system.host})`;
  const info = [
    ['Version', `${health.version}${system.commit ? ` · ${system.commit}` : ''}${health.demo ? ' · démo' : ''}`],
    ['En marche depuis', L.durationText(health.uptime_s)],
    ['Clé PRIM', health.prim_key ? 'Renseignée' : 'Absente'],
    ['Adresse', address],
    ['Python', system.python],
    ['Configuration', system.config_file || 'en mémoire (démo)'],
  ].map(([k, v]) => `<div class="adm-info__row"><span>${esc(k)}</span><b>${esc(v)}</b></div>`).join('');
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
          ${dangerBtn('kiosk', 'Fermer l\'affichage', system.can_close_kiosk)}
        </div>
        <p class="adm-note">${readOnly() ? esc(READ_ONLY_TEXT) : 'Les actions en rouge demandent un second toucher.'}</p>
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
