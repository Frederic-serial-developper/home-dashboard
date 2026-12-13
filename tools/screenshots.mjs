// ─────────────────────────────────────────────────────────────
//  Captures d'écran automatiques en mode démo (poste de développement).
//
//    node tools/screenshots.mjs [--browser CHEMIN] [--python CHEMIN] [--out DOSSIER]
//
//  Lance deux serveurs de démo (disposition « Trajet » et « Ambiance »),
//  un navigateur Chromium sans fenêtre, puis enregistre, en 800×480 et
//  1280×720 : les deux dispositions, le détail météo, celui d'une ligne, l'éphéméride
//  et les trois onglets de l'admin.
//  Nécessite Python 3.11+ et un navigateur basé sur Chromium.
// ─────────────────────────────────────────────────────────────
import { spawn, spawnSync } from 'node:child_process';
import { existsSync, mkdirSync, mkdtempSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

const ROOT = resolve(dirname(fileURLToPath(import.meta.url)), '..');
const args = Object.fromEntries(process.argv.slice(2).reduce((acc, v, i, a) =>
  (v.startsWith('--') ? [...acc, [v.slice(2), a[i + 1]]] : acc), []));

const CANDIDATES = [
  'chromium', 'chromium-browser', 'google-chrome',
  '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome',
  '/Applications/Chromium.app/Contents/MacOS/Chromium',
  '/Applications/Brave Browser.app/Contents/MacOS/Brave Browser',
];
// Un nom sans chemin n'est retenu que s'il est réellement installé (dans le PATH).
const installed = (c) => (c.startsWith('/') ? existsSync(c) : spawnSync('which', [c]).status === 0);
const browserPath = args.browser || CANDIDATES.find(installed);
const python = args.python || 'python3';
const outDir = resolve(args.out || join(ROOT, 'screenshots'));
const DEBUG_PORT = 9339;
const SERVERS = { commute: { port: 8791, slot: 'Matin' }, ambient: { port: 8792, slot: 'aucune' } };

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const children = [];

function start(cmd, cmdArgs) {
  const child = spawn(cmd, cmdArgs, { cwd: ROOT, stdio: 'ignore' });
  children.push(child);
  return child;
}

async function waitFor(url, label) {
  for (let i = 0; i < 60; i += 1) {
    try { if ((await fetch(url)).ok) return; } catch { /* pas encore prêt */ }
    await sleep(250);
  }
  throw new Error(`${label} ne répond pas (${url})`);
}

/** Petit client du protocole DevTools (WebSocket natif de Node ≥ 22). */
async function openTab() {
  const target = await (await fetch(`http://127.0.0.1:${DEBUG_PORT}/json/new?about:blank`, { method: 'PUT' })).json();
  const ws = new WebSocket(target.webSocketDebuggerUrl);
  const pending = new Map();
  let id = 0;
  ws.onmessage = (m) => {
    const data = JSON.parse(m.data);
    pending.get(data.id)?.(data);
    pending.delete(data.id);
  };
  await new Promise((r) => { ws.onopen = r; });
  const send = (method, params = {}) => new Promise((r) => {
    id += 1;
    pending.set(id, r);
    ws.send(JSON.stringify({ id, method, params }));
  });
  return { send, close: () => ws.close() };
}

async function main() {
  if (!browserPath) throw new Error('Aucun navigateur Chromium trouvé : précisez-le avec --browser CHEMIN');
  mkdirSync(outDir, { recursive: true });
  for (const { port, slot } of Object.values(SERVERS)) {
    start(python, ['-m', 'quai', '--demo', '--force-slot', slot, '--port', String(port)]);
  }
  const profile = mkdtempSync(join(tmpdir(), 'quai-shots-'));
  start(browserPath, ['--headless=new', `--remote-debugging-port=${DEBUG_PORT}`, `--user-data-dir=${profile}`,
    '--no-first-run', '--hide-scrollbars', '--force-device-scale-factor=1']);

  for (const { port } of Object.values(SERVERS)) await waitFor(`http://127.0.0.1:${port}/api/health`, 'Serveur de démo');
  await waitFor(`http://127.0.0.1:${DEBUG_PORT}/json/version`, 'Navigateur');

  const tab = await openTab();
  await tab.send('Page.enable');
  const shots = [
    ['trajet', SERVERS.commute.port, ''],
    ['ambiance', SERVERS.ambient.port, ''],
    ['detail-meteo', SERVERS.commute.port, '?sheet=weather'],
    ['detail-ligne', SERVERS.commute.port, '?sheet=line1'],
    ['detail-ephemeride', SERVERS.ambient.port, '?sheet=ephemeris'],
    ['admin-reglages', SERVERS.ambient.port, 'admin'],
    ['admin-etat', SERVERS.ambient.port, 'admin', 'status'],
    ['admin-maintenance', SERVERS.ambient.port, 'admin', 'maintenance'],
  ];
  // Onglet de l'admin : toucher simulé sur son bouton.
  const showAdminTab = (id) => tab.send('Runtime.evaluate', {
    expression: `document.querySelector('[data-adm="tab"][data-value="${id}"]')?.click()`,
  });
  for (const [w, h] of [[800, 480], [1280, 720]]) {
    await tab.send('Emulation.setDeviceMetricsOverride', { width: w, height: h, deviceScaleFactor: 1, mobile: false });
    for (const [name, port, query, adminTab] of shots) {
      await tab.send('Page.navigate', { url: `http://127.0.0.1:${port}/${query}` });
      await sleep(2500); // données chargées + fin des animations
      if (adminTab) {
        await showAdminTab(adminTab);
        await sleep(1500);
      }
      const { result } = await tab.send('Page.captureScreenshot', { format: 'png' });
      const file = join(outDir, `${name}-${w}x${h}.png`);
      writeFileSync(file, Buffer.from(result.data, 'base64'));
      console.log('✓', file);
    }
  }
  tab.close();
  return profile;
}

let profileDir = null;
main()
  .then((profile) => { profileDir = profile; })
  .catch((error) => { console.error(error.message); process.exitCode = 1; })
  .finally(async () => {
    for (const child of children) child.kill();
    await sleep(500);
    if (profileDir) rmSync(profileDir, { recursive: true, force: true });
  });
