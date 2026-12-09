'use strict';
/* Tests für server.js, ohne Abhängigkeiten: node --test tests/
   Startet server.js als eigenen Prozess gegen einen simulierten Anbieter, der hier im Test läuft.
   So kann jeder Test festlegen, wie der Anbieter antwortet (Fehler, kaputtes JSON, Ablehnung). */
const { test, before, after } = require('node:test');
const assert = require('node:assert/strict');
const http = require('node:http');
const path = require('node:path');
const { spawn } = require('node:child_process');

const ROOT = path.join(__dirname, '..');
const KEY = 'sk-test-GEHEIM-1234567890';
const PW = 'richtig-langes-passwort';

/* ---------- simulierter Anbieter ---------- */
let upstream = null, seen = [];
const ok = (res, text) => res.end(JSON.stringify({ choices: [{ message: { content: text } }] }));
const mock = http.createServer((req, res) => {
  let b = ''; req.on('data', c => { b += c; });
  req.on('end', () => {
    const body = (() => { try { return JSON.parse(b); } catch (e) { return null; } })();
    seen.push({ url: req.url, headers: req.headers, body });
    (upstream || ((q, r) => ok(r, '{"ok":true}')))(req, res, body);
  });
});

/* ---------- server.js starten ---------- */
const procs = [];
function freePort() {
  return new Promise(r => { const s = http.createServer().listen(0, () => { const p = s.address().port; s.close(() => r(p)); }); });
}
async function start(env) {
  const port = await freePort();
  const p = spawn(process.execPath, [path.join(ROOT, 'server.js')], {
    env: Object.assign({ PATH: process.env.PATH, PORT: String(port) }, env), stdio: ['ignore', 'pipe', 'pipe']
  });
  p.log = ''; p.stdout.on('data', d => { p.log += d; }); p.stderr.on('data', d => { p.log += d; });
  procs.push(p);
  const base = 'http://127.0.0.1:' + port;
  for (let i = 0; i < 100; i++) {
    try { await fetch(base + '/api/config'); return Object.assign(p, { base }); } catch (e) { await new Promise(r => setTimeout(r, 50)); }
  }
  throw new Error('server.js startet nicht:\n' + p.log);
}
let srv;
const MOCK = () => 'http://127.0.0.1:' + mock.address().port + '/v1';
const ENV = () => ({ APP_PASSWORD: PW, LLM_PROVIDER: 'compat', LLM_MODEL: 'modell-a', LLM_FAST_MODEL: 'modell-b',
  COMPAT_BASE_URL: MOCK(), COMPAT_API_KEY: KEY, RATE_LIMIT_PER_MIN: '1000', MAX_INPUT_CHARS: '2000', ALLOWED_ORIGINS: 'https://erlaubt.example' });

before(async () => { await new Promise(r => mock.listen(0, '127.0.0.1', r)); srv = await start(ENV()); });
after(() => { procs.forEach(p => p.kill()); mock.closeAllConnections(); mock.close(); });

/* ---------- Hilfen ---------- */
function llm(s, body, headers) {
  return fetch(s.base + '/api/llm', { method: 'POST', headers: Object.assign({ 'content-type': 'application/json', 'x-app-password': PW }, headers), body: JSON.stringify(body) });
}
// Pfade ohne Normalisierung durch fetch schicken, genau so, wie sie ein Angreifer schicken würde
function raw(s, rawPath, method = 'GET') {
  const u = new URL(s.base);
  return new Promise((resolve, reject) => {
    const req = http.request({ host: u.hostname, port: u.port, path: rawPath, method }, res => {
      let b = ''; res.on('data', c => { b += c; }); res.on('end', () => resolve({ status: res.statusCode, body: b }));
    });
    req.on('error', reject); req.end();
  });
}
const Q = { system: 'Regeln', user: 'Eine Frage' };

/* ---------- Ausliefern der Seite ---------- */
test('liefert die Seite aus', async () => {
  const r = await raw(srv, '/');
  assert.equal(r.status, 200);
  assert.match(r.body, /<!DOCTYPE html>/i);
});

test('kein Zugriff auf Dateien ausserhalb von public/', async () => {
  for (const p of ['/../server.js', '/%2e%2e/server.js', '/..%2fserver.js', '/%2e%2e%2f.env.example', '/..%5cserver.js', '/%2e%2e%2f%2e%2e%2fetc%2fpasswd']) {
    const r = await raw(srv, p);
    assert.notEqual(r.status, 200, p);
    assert.doesNotMatch(r.body, /use strict|APP_PASSWORD|root:/, p);
  }
});

test('kaputte Adresse bringt den Server nicht zu Fall', async () => {
  const r = await raw(srv, '/%E0%A4%A');
  assert.notEqual(r.status, 200);
  assert.equal((await raw(srv, '/')).status, 200);
});

test('nur Lesen erlaubt ausserhalb von /api/', async () => {
  assert.equal((await raw(srv, '/index.html', 'POST')).status, 405);
  assert.equal((await raw(srv, '/index.html', 'DELETE')).status, 405);
});

/* ---------- Zugang ---------- */
test('ohne oder mit falschem Passwort keine KI-Anfrage', async () => {
  const n = seen.length;
  assert.equal((await llm(srv, Q, { 'x-app-password': '' })).status, 401);
  assert.equal((await llm(srv, Q, { 'x-app-password': PW.replace(/.$/, 'X') })).status, 401);   // gleiche Länge
  assert.equal(seen.length, n, 'Anbieter darf nicht angefragt werden');
  assert.equal((await llm(srv, Q)).status, 200);
});

test('/api/config verrät weder Schlüssel noch Passwort', async () => {
  const r = await fetch(srv.base + '/api/config'), t = await r.text();
  assert.equal(r.status, 200);
  assert.ok(!t.includes(KEY) && !t.includes(PW));
  assert.equal(JSON.parse(t).password, true);
});

test('Passwort raten wird gebremst', async () => {
  const s = await start(Object.assign(ENV(), { RATE_LIMIT_PER_MIN: '3' }));
  const codes = [];
  for (let i = 0; i < 5; i++) codes.push((await llm(s, Q, { 'x-app-password': 'falsch' + i })).status);
  assert.equal(codes.at(-1), 429, String(codes));
});

/* ---------- Schutz vor Missbrauch und Kosten ---------- */
test('zu viele Anfragen ergeben 429, ohne den Anbieter zu fragen', async () => {
  const s = await start(Object.assign(ENV(), { RATE_LIMIT_PER_MIN: '3' }));
  const codes = [];
  for (let i = 0; i < 4; i++) codes.push((await llm(s, Q)).status);
  assert.deepEqual(codes, [200, 200, 200, 429]);
  const n = seen.length; await llm(s, Q); assert.equal(seen.length, n);
});

/* ---------- Absenderadresse für die Bremse ---------- */
// Wer bei jeder Anfrage eine andere Adresse vorgibt, darf die Bremse nicht umgehen.
const burst = async (s, n, hdr) => { const c = []; for (let i = 0; i < n; i++) c.push((await llm(s, Q, hdr(i))).status); return c; };

test('erfundene X-Forwarded-For umgeht die Bremse nicht', async () => {
  const s = await start(Object.assign(ENV(), { RATE_LIMIT_PER_MIN: '3' }));
  const c = await burst(s, 5, i => ({ 'x-forwarded-for': '10.0.0.' + i }));
  assert.equal(c.at(-1), 429, String(c));
});

test('erfundene X-Real-IP umgeht die Bremse nicht, wenn kein Proxy davorsteht', async () => {
  const s = await start(Object.assign(ENV(), { RATE_LIMIT_PER_MIN: '3' }));
  const c = await burst(s, 5, i => ({ 'x-real-ip': '10.0.0.' + i }));
  assert.equal(c.at(-1), 429, String(c));
});

test('auf Railway zählt die Adresse, die Railway in X-Real-IP setzt', async () => {
  // Railway setzt X-Real-IP selbst (docs.railway.com, Specs & Limits). Zwei Klassen an zwei Schulen bremsen sich nicht gegenseitig.
  const s = await start(Object.assign(ENV(), { RATE_LIMIT_PER_MIN: '3', RAILWAY_ENVIRONMENT_NAME: 'production' }));
  assert.deepEqual(await burst(s, 4, () => ({ 'x-real-ip': '198.51.100.1' })), [200, 200, 200, 429]);
  assert.equal((await llm(s, Q, { 'x-real-ip': '198.51.100.2' })).status, 200);
  const c = await burst(s, 3, i => ({ 'x-real-ip': '198.51.100.1', 'x-forwarded-for': '10.0.0.' + i }));
  assert.ok(c.every(x => x === 429), 'X-Forwarded-For darf auf Railway nichts ändern: ' + c);
});

test('IP_HEADER=x-forwarded-for: zählt der Eintrag des Proxys, nicht der vorangestellte', async () => {
  // Ein Proxy hängt die Adresse, die er sieht, hinten an. Was davor steht, kann der Client erfunden haben.
  const s = await start(Object.assign(ENV(), { RATE_LIMIT_PER_MIN: '3', IP_HEADER: 'x-forwarded-for' }));
  const c = await burst(s, 5, i => ({ 'x-forwarded-for': '10.0.0.' + i + ', 203.0.113.7' }));
  assert.equal(c.at(-1), 429, String(c));
  assert.equal((await llm(s, Q, { 'x-forwarded-for': '203.0.113.8' })).status, 200);
});

/* ---------- Bremse pro Browser, mit Obergrenze pro Adresse ---------- */
// Eine Klasse sitzt hinter einer Schuladresse. Jeder Browser hat sein eigenes Kontingent, die Adresse als Ganzes eine Obergrenze.
const cid = i => ({ 'x-dw-client': 'browser-' + String(i).padStart(4, '0') + '-abcdef' });

test('eine ganze Klasse hinter einer Adresse bremst sich nicht gegenseitig', async () => {
  const s = await start(Object.assign(ENV(), { RATE_LIMIT_PER_MIN: '3', RATE_LIMIT_PER_IP: '60' }));
  const c = [];
  for (let k = 0; k < 2; k++) for (let i = 0; i < 25; i++) c.push((await llm(s, Q, cid(i))).status);
  assert.ok(c.every(x => x === 200), String(c));
});

test('ein einzelner Browser wird trotzdem gebremst, die anderen nicht', async () => {
  const s = await start(Object.assign(ENV(), { RATE_LIMIT_PER_MIN: '3', RATE_LIMIT_PER_IP: '60' }));
  assert.deepEqual(await burst(s, 4, () => cid(1)), [200, 200, 200, 429]);
  assert.equal((await llm(s, Q, cid(2))).status, 200);
});

test('erfundene Kennungen enden an der Obergrenze der Adresse', async () => {
  const s = await start(Object.assign(ENV(), { RATE_LIMIT_PER_MIN: '3', RATE_LIMIT_PER_IP: '10' }));
  const c = await burst(s, 12, cid);
  assert.deepEqual(c.slice(-2), [429, 429], String(c));
  const n = seen.length; await llm(s, Q, cid(99)); assert.equal(seen.length, n, 'Anbieter trotz Obergrenze gefragt');
});

test('Passwort raten bleibt pro Adresse gebremst, auch mit wechselnden Kennungen', async () => {
  const s = await start(Object.assign(ENV(), { RATE_LIMIT_PER_MIN: '3', RATE_LIMIT_PER_IP: '100' }));
  const c = await burst(s, 6, i => Object.assign(cid(i), { 'x-app-password': 'falsch' + i }));
  assert.equal(c.at(-1), 429, String(c));
  assert.equal((await llm(s, Q, cid(50))).status, 429, 'nach dem Raten auch richtige Anfragen kurz gesperrt');
});

test('unbrauchbare Kennung zählt wie keine Kennung', async () => {
  const s = await start(Object.assign(ENV(), { RATE_LIMIT_PER_MIN: '3', RATE_LIMIT_PER_IP: '60' }));
  const c = await burst(s, 4, i => ({ 'x-dw-client': '<' + i + '>' }));
  assert.equal(c.at(-1), 429, String(c));
});

test('zu lange Eingabe wird abgelehnt, bevor sie den Anbieter kostet', async () => {
  const n = seen.length;
  assert.equal((await llm(srv, { system: 's', user: 'x'.repeat(2001) })).status, 400);
  assert.equal((await llm(srv, { system: 's', user: '' })).status, 400);
  assert.equal(seen.length, n);
});

test('sehr grosse Anfrage ergibt 413', async () => {
  let status;
  try { status = (await llm(srv, { system: 's', user: 'x'.repeat(50000) })).status; } catch (e) { status = 'Verbindung abgebrochen'; }
  assert.ok(status === 413 || status === 'Verbindung abgebrochen', String(status));
  assert.equal((await llm(srv, Q)).status, 200, 'Server läuft weiter');
});

test('ungültiges JSON ergibt 400', async () => {
  const r = await fetch(srv.base + '/api/llm', { method: 'POST', headers: { 'content-type': 'application/json', 'x-app-password': PW }, body: '{kaputt' });
  assert.equal(r.status, 400);
});

test('ohne ALLOW_MODEL_CHOICE bestimmt der Browser weder Anbieter noch Modell', async () => {
  seen = [];
  assert.equal((await llm(srv, Object.assign({ provider: 'compat', model: 'teures-modell' }, Q))).status, 200);
  assert.equal(seen.at(-1).body.model, 'modell-a');
});

test('fast wählt das schnelle Modell', async () => {
  seen = [];
  await llm(srv, Object.assign({ fast: true }, Q));
  assert.equal(seen.at(-1).body.model, 'modell-b');
});

test('CORS nur für erlaubte Herkunft', async () => {
  const a = await fetch(srv.base + '/api/config', { headers: { origin: 'https://erlaubt.example' } });
  assert.equal(a.headers.get('access-control-allow-origin'), 'https://erlaubt.example');
  const b = await fetch(srv.base + '/api/config', { headers: { origin: 'https://fremd.example' } });
  assert.equal(b.headers.get('access-control-allow-origin'), null);
  const c = await fetch(srv.base + '/api/llm', { method: 'OPTIONS', headers: { origin: 'https://erlaubt.example', 'access-control-request-method': 'POST' } });
  assert.equal(c.status, 204);
  assert.match(c.headers.get('access-control-allow-headers') || '', /x-app-password/);
});

/* ---------- Fehler beim Anbieter ---------- */
test('Anbieter-Fehler gibt 502 mit Meldung, aber nie den Schlüssel', async () => {
  // Manche Anbieter wiederholen Teile des Schlüssels in ihrer Fehlermeldung
  upstream = (q, res) => { res.writeHead(401); res.end(JSON.stringify({ error: { message: 'Invalid API key: ' + q.headers.authorization } })); };
  try {
    const r = await llm(srv, Q), t = await r.text();
    assert.equal(r.status, 502);
    assert.match(JSON.parse(t).error, /Anbieter-Fehler 401/);
    assert.ok(!t.includes(KEY), 'Schlüssel in der Antwort: ' + t);
    await new Promise(r => setTimeout(r, 100));
    assert.ok(!srv.log.includes(KEY), 'Schlüssel im Server-Log');
  } finally { upstream = null; }
});

test('Schlüssel wird auch nicht halb verraten, wenn die Meldung gekürzt wird', async () => {
  // Der Server kürzt Meldungen auf 300 Zeichen; der Schlüssel steht genau über dieser Grenze
  upstream = (q, res) => { res.writeHead(400); res.end(JSON.stringify({ error: { message: 'x'.repeat(290) + KEY } })); };
  try {
    const t = await (await llm(srv, Q)).text();
    assert.ok(!t.includes(KEY.slice(0, 10)), 'Teil des Schlüssels in der Antwort: ' + t.slice(-60));
  } finally { upstream = null; }
});

/* ---------- Anbieter antwortet nicht ---------- */
// Im Betrieb wartet der Server 180 s. Hier mit UPSTREAM_TIMEOUT_MS verkürzt, damit der Test schnell bleibt.
let srvT;
const startT = async () => srvT || (srvT = await start(Object.assign(ENV(), { UPSTREAM_TIMEOUT_MS: '400' })));
const hang = (q, res, body) => { if (!String(body && JSON.stringify(body)).includes('schnell')) return; ok(res, '{"ok":true}'); };

test('Anbieter schweigt: verständliche Meldung statt ewigem Warten', { timeout: 8000 }, async () => {
  const s = await startT();
  upstream = hang;
  try {
    const t0 = Date.now(), r = await llm(s, Q), t = await r.text();
    assert.ok(Date.now() - t0 < 4000, 'zu lange gewartet: ' + (Date.now() - t0) + ' ms');
    assert.equal(r.status, 504);
    assert.match(JSON.parse(t).error, /nicht rechtzeitig geantwortet/);
    assert.ok(!t.includes(KEY));
  } finally { upstream = null; }
});

test('Anbieter beginnt zu antworten und bleibt dann hängen: ebenfalls Abbruch', { timeout: 8000 }, async () => {
  const s = await startT();
  upstream = (q, res) => { res.writeHead(200, { 'content-type': 'application/json' }); res.write('{"choices":[{"mess'); };
  try {
    const r = await llm(s, Q);
    assert.equal(r.status, 504);
    assert.match((await r.json()).error, /nicht rechtzeitig geantwortet/);
  } finally { upstream = null; }
});

test('während eine Anfrage hängt, werden andere beantwortet', { timeout: 8000 }, async () => {
  const s = await startT();
  upstream = hang;
  try {
    const langsam = llm(s, Q);
    await new Promise(r => setTimeout(r, 50));
    const t0 = Date.now(), r = await llm(s, { system: 'Regeln', user: 'schnell bitte' });
    assert.equal(r.status, 200);
    assert.ok(Date.now() - t0 < 300, 'schnelle Anfrage musste warten');
    assert.equal((await langsam).status, 504);
  } finally { upstream = null; }
});

test('ohne UPSTREAM_TIMEOUT_MS wartet der Server länger als ein paar Sekunden', { timeout: 8000 }, async () => {
  // Gute Modelle brauchen für lange Texte oft über eine Minute. Die Vorgabe darf nicht zu knapp sein.
  upstream = hang;
  try {
    const r = await Promise.race([llm(srv, Q).then(r => r.status), new Promise(r => setTimeout(() => r('wartet noch'), 2500))]);
    assert.equal(r, 'wartet noch');
  } finally { upstream = null; }
});

test('kaputte Antwort des Anbieters ergibt 502, Server läuft weiter', async () => {
  upstream = (q, res) => res.end('<html>Bad Gateway</html>');
  try { assert.equal((await llm(srv, Q)).status, 502); } finally { upstream = null; }
  assert.equal((await llm(srv, Q)).status, 200);
});

test('Anbieter ohne JSON-Modus: zweiter Versuch ohne response_format', async () => {
  // So verhalten sich manche lokale Modelle und kleinere Anbieter
  seen = [];
  upstream = (q, res, body) => { if (body.response_format) { res.writeHead(400); return res.end('{"error":"response_format not supported"}'); } ok(res, '{"ok":1}'); };
  try {
    const r = await llm(srv, Q);
    assert.equal(r.status, 200);
    assert.equal((await r.json()).text, '{"ok":1}');
    assert.equal(seen.length, 2);
  } finally { upstream = null; }
});

test('Server ohne Anbieter meldet das verständlich', async () => {
  const s = await start({ APP_PASSWORD: PW });
  const cfg = await (await fetch(s.base + '/api/config')).json();
  assert.equal(cfg.provider, '');
  const r = await llm(s, Q);
  assert.equal(r.status, 500);
  assert.match((await r.json()).error, /LLM_PROVIDER/);
});
