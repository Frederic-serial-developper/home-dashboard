// Tests des fonctions pures de web/js/lib.js — lancement : node --test 'tests_js/*.test.mjs'
import assert from 'node:assert/strict';
import { test } from 'node:test';

import * as L from '../web/js/lib.js';

const TZ = 'Europe/Paris';
// Mercredi 9 décembre 2026, 07:38:10 à Paris.
const NOW = Date.parse('2026-12-09T07:38:10+01:00');
const dep = (expected, extra = {}) => ({ id: expected, expected, aimed: expected, status: 'on_time', ...extra });

test('texte du délai', () => {
  assert.equal(L.departureLabel(dep('2026-12-09T07:42:30+01:00'), NOW).text, '4 min');
  assert.equal(L.departureLabel(dep('2026-12-09T07:42:00+01:00'), NOW).text, '3 min'); // arrondi vers le bas
  assert.equal(L.departureLabel(dep('2026-12-09T07:39:00+01:00'), NOW).text, 'Départ');
  assert.equal(L.departureLabel(dep('2026-12-09T07:37:30+01:00'), NOW).text, 'Départ');
  assert.equal(L.departureLabel(dep('2026-12-09T07:39:30+01:00', { at_stop: true }), NOW).text, 'À quai');
  assert.equal(L.departureLabel(dep('2026-12-09T07:50:00+01:00', { at_stop: true }), NOW).text, '11 min');
  assert.deepEqual(L.departureLabel(dep('2026-12-09T07:50:00+01:00', { status: 'cancelled' }), NOW),
    { text: 'Supprimé', kind: 'cancelled' });
  assert.equal(L.departureLabel(dep('2026-12-09T09:30:00+01:00'), NOW).text, '1 h 51');
});

test('départs passés écartés après une minute', () => {
  const deps = [dep('2026-12-09T07:36:00+01:00'), dep('2026-12-09T07:37:30+01:00'), dep('2026-12-09T07:45:00+01:00')];
  assert.deepEqual(L.visibleDepartures(deps, NOW).map((d) => d.id),
    ['2026-12-09T07:37:30+01:00', '2026-12-09T07:45:00+01:00']);
  const cancelled = dep('2026-12-09T07:40:00+01:00', { status: 'cancelled', aimed: '2026-12-09T07:30:00+01:00' });
  assert.equal(L.isPast(cancelled, NOW), true); // un train supprimé suit son heure prévue
});

test('formatage de date en français', () => {
  const d = new Date(NOW);
  assert.equal(L.formatLongDate(d, TZ), 'Mercredi 9 décembre');
  assert.equal(L.formatLongDate(new Date('2027-01-01T12:00:00+01:00'), TZ), 'Vendredi 1er janvier');
  assert.equal(L.formatDay('2026-12-09T23:30:00-05:00', TZ), '10 décembre');
  assert.equal(L.formatDay('n/a', TZ), '');
  assert.equal(L.formatHM(d, TZ), '07:38');
  assert.equal(L.formatHM('2026-12-09T06:42:00Z', TZ), '07:42');
  assert.deepEqual(L.clockParts(d, TZ), { hm: '07:38', ss: '10' });
  // L'horloge du Pi peut être en UTC : le fuseau configuré fait foi.
  assert.equal(L.formatHM(new Date('2026-07-01T12:00:00Z'), TZ), '14:00');
});

test('calcul « Partir dans X min »', () => {
  const deps = [
    dep('2026-12-09T07:41:00+01:00'),                         // 2 min 50 : raté avec 5 min de marche
    dep('2026-12-09T07:45:00+01:00', { status: 'cancelled' }), // supprimé : ignoré
    dep('2026-12-09T07:50:00+01:00'),                         // 11 min 50 - 5 = 6 min
  ];
  const r = L.reachability(deps, 5, NOW);
  assert.deepEqual([...r.missed], ['2026-12-09T07:41:00+01:00']);
  assert.equal(r.leaveIn, 6);
  assert.equal(L.leaveText(r.leaveIn), 'Partir dans 6 min');
  assert.equal(L.leaveText(0), 'Partez maintenant');
  assert.equal(L.leaveText(null), '');
  assert.deepEqual(L.reachability(deps, 0, NOW), { missed: new Set(), leaveIn: null });
});

test('détection du mode nuit', () => {
  const at = (iso) => new Date(iso);
  assert.equal(L.isNightTime(at('2026-12-09T23:00:00+01:00'), TZ, '23:00', '06:30'), true);
  assert.equal(L.isNightTime(at('2026-12-09T03:00:00+01:00'), TZ, '23:00', '06:30'), true);
  assert.equal(L.isNightTime(at('2026-12-09T06:30:00+01:00'), TZ, '23:00', '06:30'), false);
  assert.equal(L.isNightTime(at('2026-12-09T22:59:00+01:00'), TZ, '23:00', '06:30'), false);
  assert.equal(L.isNightTime(at('2026-12-09T13:00:00+01:00'), TZ, '12:00', '14:00'), true);
  assert.equal(L.inDailyRange(600, 600, 600), false);
  assert.ok(Number.isNaN(L.timeToMinutes('7h')));
});

test("choix du niveau d'alerte", () => {
  assert.deepEqual(L.trafficInfo('normal'), { cls: 'ok', text: 'Trafic normal' });
  assert.deepEqual(L.trafficInfo('info'), { cls: 'warn', text: 'Info trafic' });
  assert.deepEqual(L.trafficInfo('disrupted'), { cls: 'bad', text: 'Perturbé' });
  assert.equal(L.trafficInfo(undefined), null);
  const works = { start: '22:57', works: true, title: 'x', text: 'x', level: 'disrupted' };
  assert.deepEqual(L.trafficInfo('normal', [works]), { cls: 'warn', text: 'Travaux prévus à 22:57' });
  assert.deepEqual(L.trafficInfo('normal', [{ ...works, works: false }]),
    { cls: 'warn', text: 'Perturbation prévue à 22:57' });
  assert.deepEqual(L.trafficInfo('disrupted', [works]), { cls: 'bad', text: 'Perturbé' });
  assert.deepEqual(L.trafficInfo('normal', []), { cls: 'ok', text: 'Trafic normal' });
  // Le lendemain (fenêtre de 12 h) : « demain » évite de croire que c'est ce matin.
  assert.equal(L.upcomingText({ ...works, start: '05:00', tomorrow: true }), 'Travaux prévus demain à 05:00');
  assert.equal(L.upcomingText({ ...works, works: false, start: '05:00', tomorrow: true }),
    'Perturbation prévue demain à 05:00');
});

test('plage terminée plus tôt', () => {
  assert.equal(L.endedText({ name: 'Soir', ends_at: '21:00' }), 'Trains Soir terminés plus tôt');
  assert.equal(L.endedText(null), '');
});

test('rappel de la prochaine plage', () => {
  const now = new Date(NOW);
  const slot = (iso) => ({ name: 'X', starts_at: '', starts_at_iso: iso });
  assert.equal(L.nextSlotText(slot('2026-12-09T17:00:00+01:00'), now, TZ), 'Trains à partir de 17:00');
  assert.equal(L.nextSlotText(slot('2026-12-10T06:00:00+01:00'), now, TZ), 'Trains demain à partir de 06:00');
  assert.equal(L.nextSlotText(slot('2026-12-14T06:00:00+01:00'), now, TZ), 'Trains lundi à partir de 06:00');
  assert.equal(L.nextSlotText(null, now, TZ), '');
});

test('données anciennes', () => {
  assert.equal(L.isOlderThan('2026-12-09T07:20:00+01:00', NOW, L.TRAIN_DATA_MAX_AGE_MS), true);
  assert.equal(L.isOlderThan('2026-12-09T07:30:00+01:00', NOW, L.TRAIN_DATA_MAX_AGE_MS), false);
  assert.equal(L.isOlderThan(null, NOW, 1), false);
  assert.equal(L.staleText('2026-12-09T14:20:00+01:00', TZ), 'Données de 14:20');
});

test('températures, heures, échappement, ambiance', () => {
  assert.equal(L.formatTemp(8.4), '8°');
  assert.equal(L.formatTemp(-2.6), '−3°');
  assert.equal(L.formatTemp(-0.2), '0°');
  assert.equal(L.formatTemp(null), '–');
  assert.equal(L.hourLabel('08:00'), '08h');
  assert.equal(L.escapeHtml('<b>"A&B"</b>'), '&lt;b&gt;&quot;A&amp;B&quot;&lt;/b&gt;');
  assert.equal(L.skyTheme('rain', false), 'night-rain');
  assert.equal(L.skyTheme('clear-day', true), 'clear');
  assert.equal(L.skyTheme('storm', true), 'storm');
});

test('admin : heures, durées', () => {
  assert.equal(L.shiftTime('23:00', 'h', 1), '00:00');
  assert.equal(L.shiftTime('00:30', 'h', -1), '23:30');
  assert.equal(L.shiftTime('06:55', 'm', 1), '06:00');
  assert.equal(L.shiftTime('06:00', 'm', -1), '06:55');
  assert.equal(L.shiftTime('06:32', 'm', 1), '06:35');
  assert.equal(L.durationText(42), '42 s');
  assert.equal(L.durationText(12 * 60 + 5), '12 min');
  assert.equal(L.durationText(3 * 3600 + 5 * 60), '3 h 05');
  assert.equal(L.durationText(2 * 86400 + 4 * 3600), '2 j 4 h');
  assert.equal(L.agoText('2026-12-09T07:38:00+01:00', NOW), 'à l\'instant');
  assert.equal(L.agoText('2026-12-09T07:35:00+01:00', NOW), 'il y a 3 min');
  assert.equal(L.agoText(null, NOW), '—');
});

test('bascule de plage : une demande par borne, puis toutes les 10 s au plus', () => {
  const boundary = '2026-12-09T10:00:00+01:00';
  const at = Date.parse(boundary);
  assert.equal(L.boundaryDue(boundary, at - 1, null), false);
  assert.equal(L.boundaryDue(null, at, null), false);
  assert.equal(L.boundaryDue(boundary, at, null), true);
  // Le serveur annonce encore la même borne (horloge de l'appareil en avance) : pas de demande à chaque seconde.
  const attempt = { boundary, at };
  assert.equal(L.boundaryDue(boundary, at + 1_000, attempt), false);
  assert.equal(L.boundaryDue(boundary, at + 9_999, attempt), false);
  assert.equal(L.boundaryDue(boundary, at + L.BOUNDARY_RETRY_MS, attempt), true);
  // Nouvelle borne : demande immédiate.
  assert.equal(L.boundaryDue('2026-12-09T17:00:00+01:00', Date.parse('2026-12-09T17:00:00+01:00'), attempt), true);
});

test('rechargement quotidien : toute la minute de 3 h 30, une seule fois', () => {
  const hour = 3_600_000;
  assert.equal(L.isDailyReloadTime({ hour: 3, minute: 30, second: 0 }, 2 * hour), true);
  // Un tick retardé (seconde 0 sautée) recharge quand même.
  assert.equal(L.isDailyReloadTime({ hour: 3, minute: 30, second: 7 }, 2 * hour), true);
  assert.equal(L.isDailyReloadTime({ hour: 3, minute: 31, second: 0 }, 2 * hour), false);
  assert.equal(L.isDailyReloadTime({ hour: 15, minute: 30, second: 0 }, 2 * hour), false);
  // Page rechargée il y a moins d'une heure : pas de boucle de rechargements.
  assert.equal(L.isDailyReloadTime({ hour: 3, minute: 30, second: 20 }, 20_000), false);
});

test('requêtes : seule la plus récente compte', () => {
  const seq = L.createSequencer();
  const first = seq.next();
  const second = seq.next();
  assert.equal(seq.isLatest(first), false);
  assert.equal(seq.isLatest(second), true);
  const other = L.createSequencer();
  assert.equal(other.isLatest(other.next()), true);
});

test('éphéméride : un fait à la fois, en boucle', () => {
  const period = L.EPHEMERIS_ROTATE_MS;
  assert.equal(L.ephemerisIndex(0, NOW), -1);
  assert.equal(L.ephemerisIndex(undefined, NOW), -1);
  assert.equal(L.ephemerisIndex(1, NOW), 0);
  const start = Math.floor(NOW / period) * period;
  const i = L.ephemerisIndex(6, start);
  assert.equal(L.ephemerisIndex(6, start + period - 1), i); // même fait pendant toute la période
  assert.equal(L.ephemerisIndex(6, start + period), (i + 1) % 6);
  assert.equal(L.ephemerisIndex(6, start + 6 * period), i); // retour au même fait après un tour
  assert.equal(L.ephemerisIndex(3, 0, 1000), 0);
  assert.equal(L.ephemerisIndex(3, 2500, 1000), 2);
  assert.equal(L.ephemerisIndex(3, 3500, 1000), 0);
});

test('éphéméride : titre du jour', () => {
  assert.equal(L.ephemerisDay('2026-12-13'), '13 décembre');
  assert.equal(L.ephemerisDay('2027-01-01'), '1er janvier');
  assert.equal(L.ephemerisDay(null), '');
  assert.equal(L.ephemerisDay('2026-13-01'), '');
  assert.equal(L.ephemerisDay('demain'), '');
});

// ── Thème « Ciel » ──
// 14 décembre à Maurepas : lever 08:41, coucher 16:55.
const RISE = 8 * 60 + 41;
const SET = 16 * 60 + 55;
const hm = (h, m) => h * 60 + m;

test('moment du ciel selon le lever et le coucher du soleil', () => {
  assert.equal(L.skyPhase(hm(3, 0), RISE, SET), 'night');
  assert.equal(L.skyPhase(hm(7, 55), RISE, SET), 'night');
  assert.equal(L.skyPhase(hm(7, 56), RISE, SET), 'dawn');
  assert.equal(L.skyPhase(hm(9, 10), RISE, SET), 'dawn');
  assert.equal(L.skyPhase(hm(9, 11), RISE, SET), 'day');
  assert.equal(L.skyPhase(hm(15, 39), RISE, SET), 'day');
  assert.equal(L.skyPhase(hm(15, 40), RISE, SET), 'golden');
  assert.equal(L.skyPhase(hm(17, 4), RISE, SET), 'golden');
  assert.equal(L.skyPhase(hm(17, 5), RISE, SET), 'dusk');
  assert.equal(L.skyPhase(hm(17, 54), RISE, SET), 'dusk');
  assert.equal(L.skyPhase(hm(17, 55), RISE, SET), 'night');
  assert.equal(L.skyPhase(hm(23, 59), RISE, SET), 'night');
  // Météo pas encore reçue, ou heures incohérentes : nuit (le plus sobre).
  assert.equal(L.skyPhase(hm(12, 0), NaN, NaN), 'night');
  assert.equal(L.skyPhase(hm(12, 0), L.timeToMinutes(undefined), SET), 'night');
  assert.equal(L.skyPhase(hm(12, 0), SET, RISE), 'night');
});

test('course du soleil, puis de la lune', () => {
  assert.deepEqual(L.sunCourse(RISE, RISE, SET), { day: true, t: 0 });
  assert.equal(L.sunCourse(hm(12, 48), RISE, SET).t, 0.5);
  assert.deepEqual(L.sunCourse(SET, RISE, SET), { day: false, t: 0 });
  const night = 24 * 60 - SET + RISE;
  assert.equal(L.sunCourse(hm(23, 0), RISE, SET).t, (hm(23, 0) - SET) / night);
  // Après minuit, la nuit continue jusqu'au lever.
  const late = L.sunCourse(hm(2, 0), RISE, SET);
  assert.equal(late.day, false);
  assert.equal(late.t, (hm(2, 0) + 24 * 60 - SET) / night);
  assert.ok(L.sunCourse(RISE - 1, RISE, SET).t < 1);
  assert.equal(L.sunCourse(hm(12, 0), NaN, SET), null);
});

test('phase de la lune', () => {
  // Nouvelle lune du 9 décembre 2026 (≈ 01 h 52 UTC) ; pleine lune du 24 décembre 2026.
  const newMoon = L.moonPhase(Date.UTC(2026, 11, 9, 2, 0));
  assert.ok(newMoon < 0.02 || newMoon > 0.98, String(newMoon));
  const full = L.moonPhase(Date.UTC(2026, 11, 24, 2, 0));
  assert.ok(Math.abs(full - 0.5) < 0.03, String(full));
  assert.ok(L.moonPhase(Date.UTC(2026, 11, 14)) > 0 && L.moonPhase(Date.UTC(2026, 11, 14)) < 0.25);
});

test('tracé de la lune', () => {
  assert.equal(L.moonPath(0, 50, 50, 10), ''); // nouvelle lune : rien d'éclairé
  // Premier croissant : bord droit (sens horaire), terminateur côté droit.
  assert.equal(L.moonPath(0.125, 50, 50, 10), 'M50 40 A10 10 0 0 1 50 60 A7.07 10 0 0 0 50 40Z');
  // Pleine lune : deux demi-cercles.
  assert.equal(L.moonPath(0.5, 50, 50, 10), 'M50 40 A10 10 0 0 0 50 60 A10 10 0 0 0 50 40Z');
  // Dernier croissant : bord gauche.
  assert.equal(L.moonPath(0.875, 50, 50, 10), 'M50 40 A10 10 0 0 0 50 60 A7.07 10 0 0 1 50 40Z');
});

test('couverture du ciel et année en filigrane', () => {
  assert.equal(L.skyCover('clear'), 'clear');
  assert.equal(L.skyCover(undefined), 'clear');
  assert.equal(L.skyCover('partly'), 'partly');
  // Icônes envoyées par le serveur : le moment de la journée est précisé.
  assert.equal(L.skyCover('clear-night'), 'clear');
  assert.equal(L.skyCover('clear-day'), 'clear');
  assert.equal(L.skyCover('partly-night'), 'partly');
  for (const icon of ['cloudy', 'fog', 'drizzle', 'rain', 'snow', 'storm']) assert.equal(L.skyCover(icon), 'overcast');
  assert.equal(L.yearMark('1804'), '1804');
  assert.equal(L.yearMark('44 av. J.-C.'), '44');
  assert.equal(L.yearMark(''), '');
  assert.equal(L.yearMark(undefined), '');
});

test('Fenêtre : ce qui tombe derrière la vitre', () => {
  assert.equal(L.precipitation('rain'), 'rain');
  assert.equal(L.precipitation('drizzle'), 'rain');
  assert.equal(L.precipitation('snow'), 'snow');
  assert.equal(L.precipitation('storm'), 'storm');
  assert.equal(L.precipitation('fog'), 'fog');
  for (const icon of ['clear-day', 'partly-night', 'cloudy', undefined]) assert.equal(L.precipitation(icon), 'none');
});

test('tirage reproductible des décors', () => {
  const a = L.seededRandom(7);
  const b = L.seededRandom(7);
  const values = Array.from({ length: 5 }, () => a());
  assert.deepEqual(values, Array.from({ length: 5 }, () => b()));
  assert.ok(values.every((v) => v >= 0 && v < 1));
  assert.notDeepEqual(values, Array.from({ length: 5 }, L.seededRandom(8)));
});

test('Orbite : angles des anneaux', () => {
  // 15:02:30, lever 08:41, coucher 16:56.
  const a = L.orbitAngles({ hour: 15, minute: 2, second: 30 }, 521, 1016);
  assert.equal(a.day, 225.5);
  assert.equal(a.minute, 15);
  assert.equal(a.second, 180);
  assert.equal(a.rise, 130.25);
  assert.equal(a.set, 254);
  // Minuit en haut ; lever et coucher inconnus : 6 h et 18 h.
  const night = L.orbitAngles({ hour: 0, minute: 0, second: 0 }, NaN, NaN);
  assert.deepEqual(night, { day: 0, minute: 0, second: 0, rise: 90, set: 270 });
});

test('Palettes : volets qui basculent', () => {
  assert.deepEqual(L.flapChanges('15:03', '15:02').map((f) => f.flip), [false, false, false, false, true]);
  assert.equal(L.flapChanges('15:03', '15:02')[4].prev, '2');
  // Premier affichage : tout bascule depuis un blanc.
  assert.ok(L.flapChanges('09', '').every((f) => f.flip && f.prev === ' '));
  // Texte plus long que le précédent : les nouveaux caractères basculent.
  assert.deepEqual(L.flapChanges('ab', 'a').map((f) => f.flip), [false, true]);
});

test('adresse de l\'admin depuis un autre appareil', () => {
  const sys = { hostname: 'raspberry', port: 8080, pairing_address: 'http://raspberry.local:8080' };
  assert.equal(L.adminAddress({ ...sys, host: '0.0.0.0' }), 'http://raspberry.local:8080/admin');
  // Écoute IPv6 sur toutes les interfaces, ou sur une adresse du réseau local : joignable aussi.
  assert.equal(L.adminAddress({ ...sys, host: '::' }), 'http://raspberry.local:8080/admin');
  assert.equal(L.adminAddress({ ...sys, host: '192.168.1.20' }), 'http://raspberry.local:8080/admin');
  // Port 80 : pas de « :80 » dans l'adresse.
  assert.equal(L.adminAddress({ hostname: 'raspberry', port: 80, host: '0.0.0.0' }), 'http://raspberry.local/admin');
  for (const host of ['127.0.0.1', 'localhost', '::1']) {
    assert.equal(L.adminAddress({ ...sys, host }), `Écran du Pi seulement (${host})`);
  }
});

test('retour arrière automatique annoncé dans l\'admin', () => {
  assert.equal(L.rollbackText({ from: 'abc1234', to: 'def5678' }),
    'La version abc1234 ne démarrait pas : retour automatique à def5678.');
  assert.equal(L.rollbackText(null), '');
});

test('Palettes : cascade limitée pour les longs textes', () => {
  assert.deepEqual(L.splitCascade('LA PRISE DE LA BASTILLE'), { words: ['LA', 'PRISE', 'DE', 'LA', 'BASTILLE'], rest: '' });
  // 2 + 5 + 2 = 9 lettres ≤ 10 ; « LA » dépasserait : le reste apparaît d'un bloc, mots entiers.
  assert.deepEqual(L.splitCascade('LA PRISE DE LA BASTILLE', 10), { words: ['LA', 'PRISE', 'DE'], rest: 'LA BASTILLE' });
  // Un premier mot plus long que la limite reste animé (jamais de texte vide).
  assert.deepEqual(L.splitCascade('ANTICONSTITUTIONNELLEMENT OUI', 5), { words: ['ANTICONSTITUTIONNELLEMENT'], rest: 'OUI' });
  assert.deepEqual(L.splitCascade('', 5), { words: [''], rest: '' });
  // Accents comptés comme une lettre.
  assert.deepEqual(L.splitCascade('ÉTÉ ÉTÉ', 6), { words: ['ÉTÉ', 'ÉTÉ'], rest: '' });
});

/** Faux fetch : répond après `delayMs`, ou jamais ; respecte le signal d'annulation comme un navigateur. */
function fakeFetch(delayMs, body = '{"ok":true}', status = 200) {
  return (url, { signal } = {}) => new Promise((resolve, reject) => {
    if (signal?.aborted) {
      reject(signal.reason);
      return;
    }
    const timer = delayMs === null ? null : setTimeout(() => resolve({
      ok: status < 400, status, text: async () => body,
    }), delayMs);
    signal?.addEventListener('abort', () => {
      clearTimeout(timer);
      reject(signal.reason);
    }, { once: true });
  });
}

test('requête : réponse lue sous le délai', async () => {
  const saved = globalThis.fetch;
  globalThis.fetch = fakeFetch(5, '{"a":1}', 404);
  try {
    const response = await L.fetchWithTimeout('api/x', { timeoutMs: 1000 });
    assert.equal(response.ok, false);
    assert.equal(response.status, 404);
    assert.deepEqual(response.json(), { a: 1 });
  } finally {
    globalThis.fetch = saved;
  }
});

test('requête : un serveur bloqué ne bloque plus l\'écran', async () => {
  const saved = globalThis.fetch;
  globalThis.fetch = fakeFetch(null);
  try {
    await assert.rejects(L.fetchWithTimeout('api/x', { timeoutMs: 20 }), { name: 'TimeoutError' });
  } finally {
    globalThis.fetch = saved;
  }
});

test('requête : annulation par l\'appelant (télécommande)', async () => {
  const saved = globalThis.fetch;
  globalThis.fetch = fakeFetch(null);
  try {
    const controller = new AbortController();
    const pending = L.fetchWithTimeout('api/x', { timeoutMs: 5000, signal: controller.signal });
    controller.abort();
    await assert.rejects(pending, { name: 'AbortError' });
    // Déjà annulé avant l'envoi.
    await assert.rejects(L.fetchWithTimeout('api/x', { signal: controller.signal }), { name: 'AbortError' });
  } finally {
    globalThis.fetch = saved;
  }
});

test('signal de requête : done() arrête le délai', async () => {
  const request = L.requestSignal(10);
  request.done();
  await new Promise((resolve) => setTimeout(resolve, 30));
  assert.equal(request.signal.aborted, false);
});

test('clé du téléphone : complète si l\'adresse porte sa clé limitée', () => {
  assert.equal(L.phoneToken('limitee', 'complete', 'limitee'), 'complete');
  assert.equal(L.phoneToken('', 'complete', 'limitee'), 'complete');
  // Raccourci sans stockage partagé : la clé limitée seule.
  assert.equal(L.phoneToken('limitee', '', ''), 'limitee');
  // Ancienne adresse (clé complète), ou clé d'une autre association : celle de l'adresse.
  assert.equal(L.phoneToken('ancienne', 'complete', 'limitee'), 'ancienne');
  assert.equal(L.phoneToken('', '', ''), '');
});
