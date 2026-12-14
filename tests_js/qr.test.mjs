// Tests du générateur de QR codes (web/js/qr.js) — lancement : node --test 'tests_js/*.test.mjs'
import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import { test } from 'node:test';

import { dataCapacity, qrMatrix, qrSvg } from '../web/js/qr.js';

const URL = 'http://quai.local:8080/telephone#code=AbCdEfGhIjKlMnOpQrStUvWx';

/** Lit les 15 bits de format autour du repère en haut à gauche. */
function formatBits(m) {
  const at = (x, y) => (m[y][x] ? 1 : 0);
  const bits = [];
  for (let i = 0; i <= 5; i += 1) bits[i] = at(8, i);
  bits[6] = at(8, 7);
  bits[7] = at(8, 8);
  bits[8] = at(7, 8);
  for (let i = 9; i < 15; i += 1) bits[i] = at(14 - i, 8);
  return bits.reduce((acc, b, i) => acc | (b << i), 0);
}

test('capacités du niveau M (norme ISO 18004)', () => {
  assert.deepEqual([1, 2, 3, 4, 5, 6, 7, 8, 9, 10].map(dataCapacity), [16, 28, 44, 64, 86, 108, 124, 154, 182, 216]);
});

test('version choisie selon la longueur', () => {
  assert.equal(qrMatrix('A').version, 1);
  assert.equal(qrMatrix('x'.repeat(14)).version, 1); // 4 + 8 + 14×8 = 124 bits ≤ 128
  assert.equal(qrMatrix('x'.repeat(15)).version, 2);
  assert.equal(qrMatrix(URL).version, 4);
  assert.equal(qrMatrix('é'.repeat(50)).version, 6); // UTF-8 : deux octets par caractère
  assert.throws(() => qrMatrix('x'.repeat(300)), RangeError);
});

test('motifs de repérage, de synchronisation et module sombre', () => {
  for (const text of ['A', URL, 'y'.repeat(150)]) {
    const { size, version, modules: m } = qrMatrix(text);
    assert.equal(size, version * 4 + 17);
    for (const [x0, y0] of [[0, 0], [size - 7, 0], [0, size - 7]]) {
      for (let d = 0; d < 7; d += 1) {
        assert.equal(m[y0][x0 + d], true); // bord du repère
        assert.equal(m[y0 + 3][x0 + 3], true); // centre
      }
      assert.equal(m[y0 + 1][x0 + 1], false);
    }
    for (let i = 8; i < size - 8; i += 1) {
      assert.equal(m[6][i], i % 2 === 0);
      assert.equal(m[i][6], i % 2 === 0);
    }
    assert.equal(m[size - 8][8], true);
  }
});

test('bits de format : niveau M et masque retenu, code BCH valable', () => {
  for (let mask = 0; mask < 8; mask += 1) {
    const { modules } = qrMatrix(URL, mask);
    const bits = formatBits(modules) ^ 0x5412;
    assert.equal(bits >>> 10, mask); // niveau M = 00, puis le masque
    let rem = bits;
    for (let i = 14; i >= 10; i -= 1) if ((rem >>> i) & 1) rem ^= 0x537 << (i - 10);
    assert.equal(rem, 0);
  }
});

test('non-régression : QR code vérifié avec un vrai lecteur (zxing)', () => {
  const { version, mask, modules } = qrMatrix(URL);
  const rows = modules.map((row) => row.map((b) => (b ? 1 : 0)).join('')).join('\n');
  assert.deepEqual([version, mask], [4, 2]);
  assert.equal(createHash('sha256').update(rows).digest('hex'),
    'e939f76b20a8f0d788a5ee1a24dc30a8b7869155d14797279f1f9505ebabfe1d');
});

test('SVG avec sa marge blanche', () => {
  const svg = qrSvg('A');
  assert.match(svg, /^<svg [^>]*viewBox="0 0 29 29"/); // 21 modules + 2 × 4
  assert.match(svg, /<path d="M4 4h1v1h-1z/); // premier module sombre, décalé de la marge
});
