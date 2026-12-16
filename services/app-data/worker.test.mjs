import test from 'node:test';
import { readFileSync } from 'node:fs';
import { gzipSync, gunzipSync } from 'node:zlib';
import assert from 'node:assert/strict';
import { MAX_ACTIVE, MAX_BYTES, PAYLOAD, decodeRelease, handleRequest, releaseRoute } from './worker.mjs';

const keyBytes = new Uint8Array(32).fill(31);
const hex = b => Buffer.from(b).toString('hex');
const id = hex(await crypto.subtle.digest('SHA-256', Buffer.concat([Buffer.from('ar-local-payload-key:'), keyBytes]))).slice(0, 32);
const secret = JSON.stringify({ [id]: hex(keyBytes) });
const key = await crypto.subtle.importKey('raw', keyBytes, 'AES-GCM', false, ['encrypt']);
const content = Buffer.from('verified domain bytes');
async function envelope(plain = content, legacy = false) {
  const nonce = crypto.getRandomValues(new Uint8Array(12));
  const head = legacy ? Buffer.from('ARE1') : Buffer.alloc(44);
  if (!legacy) { head.write('ARE2'); head.write(id, 4); head.writeUInt32BE(plain.length, 40); }
  const body = await crypto.subtle.encrypt({ name: 'AES-GCM', iv: nonce, additionalData: head }, key, plain);
  return new Uint8Array(Buffer.concat([head, nonce, Buffer.from(body)]));
}
const wire = await envelope();
const url = 'https://service.example/v1/release/app-payload-2026-09-19-r000003/core-2026-09-19-123456789abc.json.gz';
const env = { RELEASE_KEYS: secret, RATE_LIMITER: { limit: async () => ({ success: true }) } };
const context = { waitUntil: promise => promise };
const request = (target = url, method = 'GET') => new Request(target, { method });
const fetcher = async () => new Response(wire);

test('asset allowlist matches the producer encryption classification contract', () => {
  const source = readFileSync(new URL('../../app_payload_secure_upload.py', import.meta.url), 'utf8');
  const block = source.split('ASSET = re.compile(')[1].split(/\r?\n\)/)[0];
  const pattern = [...block.matchAll(/r"([^"]*)"/g)].map(match => match[1]).join('');
  assert.ok(pattern.length > 100);
  assert.equal(PAYLOAD.source, new RegExp(`^${pattern}$`).source);
});

test('mutable aliases bypass stale upstream redirects while revisions remain stable', async () => {
  const seen = [];
  const origin = async target => { seen.push(new URL(target)); return new Response(wire); };
  for (const tag of ['app-payload-latest', 'app-payload-2026-09-19', 'app-payload-2026-09-19-r000003']) {
    assert.equal((await handleRequest(request(url.replace('app-payload-2026-09-19-r000003', tag)), env, context, origin, null)).status, 200);
  }
  assert.match(seen[0].searchParams.get('_'), /^\d+$/);
  assert.match(seen[1].searchParams.get('_'), /^\d+$/);
  assert.equal(seen[2].search, '');
});

test('legacy decode has distinct cache identities and downstream Vary in both directions', async () => {
  const legacy = await envelope(content, true);
  const wrapped = await envelope(legacy);
  const digest = hex(await crypto.subtle.digest('SHA-256', legacy));
  const entries = new Map();
  let calls = 0;
  const cache = { match: async key => entries.get(key)?.clone(), put: async (key, value) => { entries.set(key, value); } };
  const origin = async () => { calls++; return new Response(wrapped); };
  for (const decode of [false, true, false, true]) {
    const req = new Request(url, { headers: decode ? { 'X-AR-Legacy-SHA256': digest } : {} });
    const response = await handleRequest(req, env, context, origin, cache);
    assert.equal(response.status, 200);
    assert.equal(response.headers.get('vary'), 'X-AR-Legacy-SHA256');
    assert.deepEqual(Buffer.from(await response.arrayBuffer()), decode ? content : Buffer.from(legacy));
  }
  assert.equal(calls, 2);
  assert.equal(entries.size, 2);
  for (const key of entries.keys()) assert.equal(new URL(key).searchParams.get('__delivery'), '2');
});

test('authenticates source and emits exact domain bytes without key material', async () => {
  const response = await handleRequest(request(), env, context, fetcher, null);
  assert.equal(response.status, 200);
  assert.deepEqual(Buffer.from(await response.arrayBuffer()), content);
  assert.equal(response.headers.get('content-encoding'), null);
  assert.equal(response.headers.get('access-control-allow-origin'), '*');
  assert.equal(JSON.stringify([...response.headers]).includes(hex(keyBytes)), false);
});
test('current and historical aliases are accepted; cache-busting is normalized', () => {
  for (const tag of ['app-payload-latest', 'app-payload-2026-09-18', 'app-payload-2026-09-18-r000002']) {
    const value = releaseRoute(request(`https://service.example/v1/release/${tag}/manifest.json?_=123`));
    assert.equal(value.canonical.includes('?'), false);
    assert.equal(value.upstream, `https://github.com/yanniedog/AR-local/releases/download/${tag}/manifest.json`);
  }
});
test('historical encrypted suffix and every approved producer payload family route', () => {
  for (const stem of ['core', 'details', 'bank-history', 'bank-rate-history-catalogue', 'bank-rate-history-catalogue-packed', 'bank-rate-history-ready', 'bank-spread-history', 'history-banks',
    'rba-calendar', 'search-index', 'v2-economic-outlook', 'v2-product-history', 'terms-index', 'terms_shard_001', 'executable-index', 'executable_shard_001', 'executable_v2_index', 'executable_v2_shard_000', 'monetary_v3_mortgage_index', 'monetary_v4_savings_activity_shard_000']) {
    for (const suffix of ['.json.gz', '.json.gz.enc']) {
      assert.equal(releaseRoute(request(url.replace('core-2026-09-19-123456789abc.json.gz', `${stem}-2026-09-19-123456789abc${suffix}`))).asset,
        `${stem}-2026-09-19-123456789abc${suffix}`);
    }
  }
});
for (const family of ['bank-rate-history-catalogue', 'bank-rate-history-catalogue-packed', 'bank-rate-history-ready']) test(`${family} route authenticates and preserves exact envelope bytes`, async () => {
  const target = url.replace('core-2026-09-19-123456789abc.json.gz',
    `${family}-2026-09-19-123456789abc.json.gz`);
  const response = await handleRequest(request(target), env, context, fetcher, null);
  assert.equal(response.status, 200);
  assert.deepEqual(Buffer.from(await response.arrayBuffer()), content);
  assert.equal((await handleRequest(request(target), env, context,
    async () => new Response(content), null)).status, 502);
});

for (const family of ['bank-rate-history-catalogue-packed', 'bank-rate-history-ready']) for (const legacy of [false, true]) test(`${family} gzip receipt survives encrypted service delivery (legacy=${legacy})`, async () => {
  const fixture = JSON.parse(readFileSync(new URL('../../tests/fixtures/history-dag-v1-interoperability.json', import.meta.url), 'utf8'));
  const innerValue = family === 'bank-rate-history-ready' ? JSON.parse(readFileSync(new URL('../../tests/fixtures/history-ready-real.json', import.meta.url), 'utf8')) : fixture.packed;
  const inner = Buffer.from(JSON.stringify(innerValue));
  const receipt = { schema_version: 1, run_date: '2026-09-19', core_sha256: '1'.repeat(64), catalogue: {
    sha256: hex(await crypto.subtle.digest('SHA-256', inner)), bytes: inner.length,
    gzip_base64: gzipSync(inner).toString('base64'),
  } };
  const compressed = gzipSync(Buffer.from(JSON.stringify(receipt)));
  // New uploads use ARE2 directly. ARE1 coverage verifies the existing frozen
  // migration path, which must preserve its ciphertext digest before decoding.
  const domain = legacy ? Buffer.from(await envelope(compressed, true)) : compressed;
  const sourceHash = hex(await crypto.subtle.digest('SHA-256', domain));
  const target = url.replace('core-2026-09-19-123456789abc.json.gz',
    `${family}-2026-09-19-${sourceHash.slice(0, 12)}.json.gz${legacy ? '.enc' : ''}`);
  const source = await envelope(domain);
  const origin = async () => new Response(source);
  const response = await handleRequest(request(target), env, context, origin, null);
  assert.equal(response.status, 200);
  assert.deepEqual(Buffer.from(await response.arrayBuffer()), domain);
  assert.equal(response.headers.get('etag'), `"${sourceHash}"`);
  const delivered = legacy ? await handleRequest(new Request(target, { headers: { 'X-AR-Legacy-SHA256': sourceHash } }), env, context, origin, null)
    : await handleRequest(request(target), env, context, origin, null);
  assert.equal(delivered.status, 200);
  const verified = JSON.parse(gunzipSync(Buffer.from(await delivered.arrayBuffer())));
  assert.deepEqual(verified, receipt);
  const unpackedBytes = gunzipSync(Buffer.from(verified.catalogue.gzip_base64, 'base64'));
  assert.equal(unpackedBytes.length, verified.catalogue.bytes);
  assert.equal(hex(await crypto.subtle.digest('SHA-256', unpackedBytes)), verified.catalogue.sha256);
  assert.deepEqual(JSON.parse(unpackedBytes), innerValue);
  const tampered = source.slice(); tampered[tampered.length - 1] ^= 1;
  assert.equal((await handleRequest(request(target), env, context, async () => new Response(tampered), null)).status, 502);
  if (legacy) assert.equal((await handleRequest(new Request(target, { headers: { 'X-AR-Legacy-SHA256': '0'.repeat(64) } }), env, context, origin, null)).status, 502);
});
for (const path of ['/v1/release/app-payload-latest/../key.json', '/v1/release/other/key.json',
  '/v1/release/app-payload-latest/source.zip', '/v1/release/app-payload-latest/a%2Fb.json',
  '/v1/release/app-payload-latest/..secret.json', '/v1/release/app-payload-latest/a.json?url=http://localhost',
  '/v1/release/app-payload-latest/a.json?legacy_sha256=no',
  '/v1/release/app-payload-latest/key.json', '/v1/release/app-payload-latest/preservation.json',
  '/v1/release/app-payload-latest/publication-provenance.json', '/v1/release/app-payload-latest/core-secret.json.gz',
  ...['core.json.gz', 'core-2026-09-19.json.gz', 'core-2026-09-19-12345678.json.gz',
    `core-2026-09-19-${'a'.repeat(64)}.json.gz`].map(name => `/v1/release/app-payload-latest/${name}`)]) {
  test(`rejects unsafe request ${path}`, async () => {
    let calls = 0;
    assert.equal((await handleRequest(request('https://service.example' + path), env, context, async () => { calls++; }, null)).status, 400);
    assert.equal(calls, 0);
  });
}
test('method and preflight handling do not fetch data', async () => {
  assert.equal((await handleRequest(request(url, 'POST'), env, context, fetcher, null)).status, 405);
  assert.equal((await handleRequest(request(url, 'OPTIONS'), env, context, fetcher, null)).status, 204);
});
test('rate limiting is mandatory and fails closed', async () => {
  assert.equal((await handleRequest(request(), { RELEASE_KEYS: secret }, context, fetcher, null)).status, 429);
  assert.equal((await handleRequest(request(), { ...env, RATE_LIMITER: { limit: async () => ({ success: false }) } }, context, fetcher, null)).status, 429);
});
test('missing, wrong, malformed and unknown keys never fall back to plaintext', async () => {
  for (const value of [undefined, '{}', 'bad', JSON.stringify({ [id]: 'ff'.repeat(32) })]) {
    const response = await handleRequest(request(), { ...env, RELEASE_KEYS: value }, context, fetcher, null);
    assert.equal(response.status, 502);
    assert.equal(await response.text(), 'Data service temporarily unavailable.');
  }
});
test('rejects tampering, plaintext and oversized declared sizes', async () => {
  const tampered = wire.slice(); tampered[tampered.length - 1] ^= 1;
  const oversized = wire.slice(); new DataView(oversized.buffer).setUint32(40, MAX_BYTES + 1);
  for (const input of [tampered, content, oversized]) await assert.rejects(decodeRelease(input, secret));
});
test('rejects nested ARE2 and verifies frozen ARE1 hash before server decode', async () => {
  await assert.rejects(decodeRelease(await envelope(wire), secret));
  const legacy = await envelope(content, true);
  const wrapped = await envelope(legacy);
  assert.deepEqual(Buffer.from(await decodeRelease(wrapped, secret)), Buffer.from(legacy));
  const digest = hex(await crypto.subtle.digest('SHA-256', legacy));
  assert.deepEqual(Buffer.from(await decodeRelease(wrapped, secret, digest)), content);
  await assert.rejects(decodeRelease(wrapped, secret, '0'.repeat(64)));
});
test('unsafe redirects and redirect loops fail before following unsafe hosts', async () => {
  let calls = 0;
  const response = await handleRequest(request(), env, context, async () => {
    calls++; return new Response(null, { status: 302, headers: { location: 'http://127.0.0.1/private' } });
  }, null);
  assert.equal(response.status, 502); assert.equal(calls, 1);
  calls = 0;
  const loop = await handleRequest(request(), env, context, async () => {
    calls++; return new Response(null, { status: 302, headers: { location: 'https://release-assets.githubusercontent.com/again' } });
  }, null);
  assert.equal(loop.status, 502); assert.equal(calls, 3);
});
test('bounded stream rejects missing or dishonest length before decrypting', async () => {
  for (const declared of [false, true]) {
    const body = new ReadableStream({ start(controller) { controller.enqueue(new Uint8Array(MAX_BYTES + 73)); controller.close(); } });
    const response = await handleRequest(request(), env, context, async () => new Response(body,
      { headers: declared ? { 'content-length': String(MAX_BYTES + 73) } : {} }), null);
    assert.equal(response.status, 502);
  }
});
test('only successful authenticated responses enter cache with correct lifetime', async () => {
  const saved = [];
  const cache = { match: async () => null, put: async (key, value) => { saved.push([key, value]); } };
  await handleRequest(request(), env, context, fetcher, cache);
  assert.match(saved[0][1].headers.get('cache-control'), /immutable/);
  await handleRequest(request(url.replace('-2026-09-19-r000003', '-latest')), env, context, fetcher, cache);
  assert.equal(saved[1][1].headers.get('cache-control'), 'public, max-age=30');
  await handleRequest(request(), env, context, async () => new Response(content), cache);
  assert.equal(saved.length, 2);
});
test('successful cache bypasses origin but still requires rate limit', async () => {
  const response = await handleRequest(request(), env, context, () => { throw new Error('must not fetch'); },
    { match: async () => new Response(content) });
  assert.equal(response.status, 200);
});

// Transport controls only: these bytes are not an observed-population data fixture.
const observedPrefix = 'https://service.example/v1/capabilities/observed-population-v1/release/';
const observedTag = 'app-payload-observed-v1-2026-11-02-r000001';
const observedIndex = `${observedPrefix}app-payload-observed-v1-candidate/dates-index.json`;
const observedManifest = `${observedPrefix}${observedTag}/manifest.json`;

test('explicit capability admits only its index and immutable approved assets', () => {
  assert.equal(releaseRoute(request(observedIndex)).tag, 'app-payload-observed-v1-candidate');
  for (const asset of ['manifest.json', 'core-2026-11-02-123456789abc.json.gz',
    'details-2026-11-02-123456789abc.json.gz', 'bank-history-2026-11-02-123456789abc.json.gz']) {
    const target = `${observedPrefix}${observedTag}/${asset}`;
    const route = releaseRoute(request(target));
    assert.equal(route.canonical, target);
    assert.equal(route.legacySha, null);
    assert.equal(route.upstream, `https://github.com/yanniedog/AR-local/releases/download/${observedTag}/${asset}`);
  }
  assert.equal(releaseRoute(request(observedManifest.replace('2026-11-02-r000001', '2024-02-29-r999999'))).tag,
    'app-payload-observed-v1-2024-02-29-r999999');
  for (const day of ['0001-01-01', '9999-12-31']) {
    assert.equal(releaseRoute(request(observedManifest.replace('2026-11-02', day))).tag,
      `app-payload-observed-v1-${day}-r000001`);
  }
  // Fetch's Request rejects credentials itself; verify the parser independently too.
  assert.throws(() => releaseRoute({ url: observedManifest.replace('service.example', 'user:password@service.example'),
    headers: new Headers() }), /Invalid capability route/);
});

const invalidObserved = [
  `${observedPrefix}app-payload-observed-v1-candidate/manifest.json`,
  `${observedPrefix}app-payload-observed-v1-candidate/core-2026-11-02-123456789abc.json.gz`,
  `${observedPrefix}app-payload-latest/manifest.json`,
  `${observedPrefix}app-payload-2026-11-02-r000001/manifest.json`,
  observedManifest.replace('observed-population-v1', 'observed-population-v2'),
  observedManifest.replace('observed-population-v1', 'unknown'),
  observedManifest.replace('/capabilities/observed-population-v1', ''),
  observedIndex.replace('/capabilities/observed-population-v1', ''),
  observedManifest.replace('-r000001', '-r000000'),
  observedManifest.replace('-r000001', '-r1'),
  observedManifest.replace('-r000001', '-r1000000'),
  observedManifest.replace('2026-11-02', '0000-01-01'),
  observedManifest.replace('2026-11-02', '0000-02-29'),
  observedManifest.replace('2026-11-02', '2026-02-30'),
  observedManifest.replace('2026-11-02', '2026-13-02'),
  observedManifest.replace('-r000001', ''),
  ...['manifest-v2.json', 'dates-index.json', 'revision-delta.json', 'base-manifest.json', 'source-manifest.json']
    .map(name => observedManifest.replace('manifest.json', name)),
  observedManifest.replace('manifest.json', 'details-2026-11-02-123456789abc.json.gz.enc'),
  observedManifest.replace('manifest.json', 'key.json'),
  observedManifest.replace('manifest.json', 'publication-provenance.json'),
  observedManifest.replace('manifest.json', 'preservation.json'),
  observedManifest.replace('manifest.json', 'core-secret.json.gz'),
  observedManifest.replace('manifest.json', 'core-2026-11-02-xyz.json.gz'),
  observedManifest.replace('manifest.json', 'a%2Fb.json'),
  observedManifest.replace('manifest.json', '%6danifest.json'),
  observedManifest.replace('manifest.json', '../manifest.json'),
  observedManifest.replace('manifest.json', 'manifest.json/extra'),
  observedManifest.replace('https:', 'http:'),
  ...['?_=123', '?legacy_sha256=' + 'a'.repeat(64), '?url=https://example.org', '?', '#fragment', '#']
    .map(suffix => observedManifest + suffix),
];
for (const target of invalidObserved) test(`capability rejects invalid or cross-channel request ${target}`, async () => {
  let calls = 0;
  const forbidden = async () => { calls++; throw new Error('must reject before dependencies'); };
  const response = await handleRequest(request(target), { RATE_LIMITER: { limit: forbidden } }, context,
    forbidden, { match: forbidden, put: forbidden });
  assert.equal(response.status, 400);
  assert.equal(calls, 0);
});

test('capability does not negotiate with version headers or legacy decode hints', async () => {
  const rejected = new Request(observedManifest, { headers: { 'X-AR-Legacy-SHA256': 'a'.repeat(64) } });
  assert.equal((await handleRequest(rejected, env, context, fetcher, null)).status, 400);
  for (const version of ['', '1', 'observed-population-v1']) {
    const req = new Request(url, { headers: { 'X-App-Version': version, 'X-AR-Capability': version } });
    assert.equal(releaseRoute(req).upstream, releaseRoute(request(url)).upstream);
    assert.equal((await handleRequest(req, env, context, fetcher, null)).status, 200);
    for (const target of [observedManifest, observedIndex]) {
      const versioned = new Request(target, { headers: { 'X-App-Version': version, 'X-AR-Capability': version } });
      assert.deepEqual(releaseRoute(versioned), releaseRoute(request(target)));
      const response = await handleRequest(versioned, env, context, fetcher, null);
      const plain = await handleRequest(request(target), env, context, fetcher, null);
      assert.equal(response.status, 200);
      assert.equal(response.status, plain.status);
      assert.deepEqual(Buffer.from(await response.arrayBuffer()), Buffer.from(await plain.arrayBuffer()));
      assert.equal(response.headers.get('cache-control'), plain.headers.get('cache-control'));
    }
  }
});

for (const reverse of [false, true]) test(`legacy/capability cold and warm cache isolation (reverse=${reverse})`, async () => {
  const legacyIndex = 'https://service.example/v1/release/app-payload-latest/dates-index.json';
  const legacyManifest = 'https://service.example/v1/release/app-payload-2026-11-02-r000001/manifest.json';
  const targets = [legacyIndex, observedIndex, legacyManifest, observedManifest];
  if (reverse) targets.reverse();
  const domain = new Map(targets.map(target => [target, Buffer.from('isolated protocol control: ' + target)]));
  const encrypted = new Map(await Promise.all(targets.map(async target => [releaseRoute(request(target)).upstream, await envelope(domain.get(target))])));
  const entries = new Map();
  const calls = [];
  const pending = [];
  const cache = { match: async key => entries.get(key)?.clone(), put: async (key, value) => { entries.set(key, value); } };
  const origin = async target => {
    calls.push(target);
    const upstream = new URL(target); upstream.search = '';
    assert.ok(encrypted.has(upstream.toString()));
    return new Response(encrypted.get(upstream.toString()));
  };
  for (let pass = 0; pass < 2; pass++) for (const target of targets) {
    const response = await handleRequest(request(target), env, { waitUntil: p => pending.push(p) }, origin, cache);
    assert.equal(response.status, 200);
    assert.equal(response.headers.get('location'), null);
    assert.deepEqual(Buffer.from(await response.arrayBuffer()), domain.get(target));
    assert.equal(response.headers.get('etag'), `"${hex(await crypto.subtle.digest('SHA-256', domain.get(target)))}"`);
    assert.equal(response.headers.get('content-encoding'), null);
    assert.equal(response.headers.get('cache-control'), target.includes('r000001') ? 'public, max-age=31536000, immutable'
      : target.includes('candidate') ? 'no-store' : 'public, max-age=30');
    await Promise.all(pending);
  }
  // The mutable observed index is fetched on every pass and never stored.
  assert.equal(calls.length, 5);
  assert.equal(entries.size, 3);
  assert.deepEqual(new Set([...entries.keys()].map(k => new URL(k).pathname)),
    new Set(targets.filter(k => !k.includes('candidate')).map(k => new URL(k).pathname)));
  for (const target of calls) assert.equal(new URL(target).searchParams.has('_'), target.includes('latest') || target.includes('candidate'));
  for (const bad of [observedManifest.replace('/capabilities/observed-population-v1', ''),
    observedManifest.replace(observedTag, 'app-payload-2026-11-02-r000001'),
    observedManifest.replace('observed-population-v1', 'unknown')]) {
    assert.equal((await handleRequest(request(bad), env, context, origin, cache)).status, 400);
  }
  assert.equal(calls.length, 5);
});

test('older candidate index fetch can never overwrite a newer one', async () => {
  const puts = [];
  const cache = { match: async () => { throw new Error('candidate index must not be read from cache'); },
    put: async key => { puts.push(key); } };
  const response = await handleRequest(request(observedIndex), env, context, fetcher, cache);
  assert.equal(response.status, 200);
  assert.equal(response.headers.get('cache-control'), 'no-store');
  assert.deepEqual(puts, []);
});

test('caps align with dual-schema details and parallel cold-start headroom', () => {
  assert.equal(MAX_BYTES, 12 * 1024 * 1024);
  assert.equal(MAX_ACTIVE, 8);
});

test('per-isolate concurrency saturates at MAX_ACTIVE with 503', async () => {
  let releaseGate;
  const gate = new Promise(resolve => { releaseGate = resolve; });
  let started = 0;
  let released = false;
  let earlyError = null;
  const blockedOrigin = async () => {
    started++;
    await gate;
    return new Response(wire);
  };
  const inFlight = Array.from({ length: MAX_ACTIVE }, () =>
    handleRequest(request(), env, context, blockedOrigin, null));
  for (const pending of inFlight) {
    pending.then(response => {
      if (!released) earlyError = new Error(`request settled early status=${response.status}`);
    }, err => { earlyError = err; });
  }
  const deadline = Date.now() + 2000;
  while (started < MAX_ACTIVE) {
    if (earlyError) { released = true; releaseGate(); throw earlyError; }
    if (Date.now() > deadline) {
      released = true;
      releaseGate();
      assert.fail(`only ${started}/${MAX_ACTIVE} upstreams started before deadline`);
    }
    await new Promise(resolve => setTimeout(resolve, 5));
  }
  const saturated = await handleRequest(request(), env, context, blockedOrigin, null);
  assert.equal(saturated.status, 503);
  assert.equal(saturated.headers.get('retry-after'), '2');
  assert.equal(started, MAX_ACTIVE);
  released = true;
  releaseGate();
  const results = await Promise.all(inFlight);
  assert.deepEqual(results.map(response => response.status), Array(MAX_ACTIVE).fill(200));
});

test('capability retains encrypted, redirect, rate, size and secret boundaries', async () => {
  let calls = 0;
  const redirected = await handleRequest(request(observedManifest), env, context, async target => {
    calls++;
    if (calls === 1) {
      assert.equal(target, releaseRoute(request(observedManifest)).upstream);
      return new Response(null, { status: 302, headers: { location: 'https://release-assets.githubusercontent.com/controlled' } });
    }
    assert.equal(target, 'https://release-assets.githubusercontent.com/controlled');
    return new Response(wire);
  }, null);
  assert.equal(redirected.status, 200); assert.equal(calls, 2);
  assert.deepEqual(Buffer.from(await redirected.arrayBuffer()), content);
  assert.equal(redirected.headers.get('location'), null);
  assert.equal(JSON.stringify([...redirected.headers]).includes(hex(keyBytes)), false);
  const tampered = wire.slice(); tampered[tampered.length - 1] ^= 1;
  for (const upstream of [() => new Response(content), () => new Response(tampered),
    () => new Response(null, { status: 404 }),
    () => new Response(null, { status: 302, headers: { location: url } }),
    () => new Response(wire, { headers: { 'content-length': String(MAX_BYTES + 73) } })]) {
    assert.equal((await handleRequest(request(observedManifest), env, context, upstream, null)).status, 502);
  }
  assert.equal((await handleRequest(request(observedManifest), { RELEASE_KEYS: secret }, context, fetcher, null)).status, 429);
  let denied = 0;
  const deniedEnv = { ...env, RATE_LIMITER: { limit: async () => ({ success: false }) } };
  const neverOrigin = async () => { denied++; throw new Error('denied request must not fetch'); };
  const neverCache = { match: async () => { denied++; throw new Error('denied request must not read cache'); }, put: neverOrigin };
  assert.equal((await handleRequest(request(observedManifest), deniedEnv, context, neverOrigin, neverCache)).status, 429);
  assert.equal(denied, 0);
  assert.equal((await handleRequest(request(observedManifest), { ...env, RELEASE_KEYS: '{}' }, context, fetcher, null)).status, 502);
});

// Simulate transport errors only. The payload is the retained history receipt.
async function aliasSource({ family = 'core', status = 404, mutate = () => {}, changeHead = false,
  badDigest = false, badWire = false } = {}) {
  const date = '2026-09-19', tag = 'app-payload-' + date + '-r000003';
  const prefix = 'https://github.com/yanniedog/AR-local/releases/download/';
  const base = prefix + tag + '/';
  const sha = async bytes => hex(await crypto.subtle.digest('SHA-256', bytes));
  const raw = gzipSync(readFileSync(new URL('../../tests/fixtures/history-ready-real.json', import.meta.url)));
  const digest = await sha(raw);
  const name = family + '-' + date + '-' + digest.slice(0, 12) + '.json.gz';
  const descriptor = { sha256: digest, bytes: raw.length, name, url: base + name };
  const bundle = await sha(content);
  const revision = { revision: 3, bundle_sha256: bundle, generation_id: 'sha256-' + bundle };
  const manifest = { schema_version: 1, repo: 'yanniedog/AR-local', tag, run_date: date,
    payload_revision: { ...revision, schema_version: 1 }, files: {} };
  if (family.startsWith('bank-rate-history-')) {
    if (family === 'bank-rate-history-ready') delete descriptor.url;
    manifest[family.replaceAll('-', '_')] = { schema_version: 1, file: descriptor };
  } else manifest.files[family.replaceAll('-', '_')] = descriptor;
  const head = { ...revision, manifest_url: base + 'manifest.json' };
  const index = { schema_version: 1, revision_protocol: 1, dates: [date], latest_date: date,
    count: 1, revision_heads: { [date]: head } };
  mutate({ index, head, manifest, descriptor });
  const encoded = Buffer.from(JSON.stringify(manifest));
  head.manifest_sha256 = badDigest ? bundle : await sha(encoded);
  const data = await envelope(raw);
  if (badWire) data[data.length - 1] ^= 1;
  const seen = [];
  let reads = 0;
  const origin = async (target, options) => {
    assert.equal(options.redirect, 'manual');
    seen.push(target);
    if (seen.length === 1) return new Response(null, { status });
    if (target.startsWith(prefix + 'app-payload-latest/dates-index.json?_=')) {
      if (++reads === 2 && changeHead) head.manifest_sha256 = bundle;
      return new Response(await envelope(Buffer.from(JSON.stringify(index))));
    }
    if (target === base + 'manifest.json') return new Response(await envelope(encoded));
    if (target === base + name) return new Response(data);
    throw new Error('unexpected target');
  };
  const path = 'https://service.example/v1/release/app-payload-latest/' + name;
  return { path, raw, origin, seen, digest, prefix };
}

test('missing compatibility files resolve through the selected edition only, without alias cache writes', async () => {
  for (const family of ['core', 'details', 'search-index', 'history-banks', 'bank-history', 'bank-spread-history',
    'rba-calendar', 'bank-rate-history-catalogue', 'bank-rate-history-ready']) {
    for (const status of [404, 410]) {
      const f = await aliasSource({ family, status });
      const target = status === 404 ? f.path : f.path.replace('latest', '2026-09-19');
      let writes = 0;
      const result = await handleRequest(request(target), env, context, f.origin, {
        match: async () => undefined, put: async () => { writes++; },
      });
      assert.equal(result.status, 200, family);
      assert.equal(result.headers.get('ETag'), '"' + f.digest + '"');
      assert.equal(result.headers.get('Cache-Control'), 'no-store');
      assert.deepEqual(Buffer.from(await result.arrayBuffer()), f.raw);
      assert.equal(writes, 0);
      assert.equal(f.seen.length, 5);
      assert.ok(f.seen.every(u => u.startsWith(f.prefix)));
    }
  }
});

test('index recheck bypasses a cached selection even in the same millisecond', async t => {
  t.mock.method(Date, 'now', () => 1797400000000);
  const f = await aliasSource({ changeHead: true });
  const cached = new Map();
  const origin = async (target, options) => {
    if (!cached.has(target)) cached.set(target, await f.origin(target, options));
    return cached.get(target).clone();
  };
  assert.equal((await handleRequest(request(f.path), env, context, origin, null)).status, 502);
  const checks = f.seen.filter(u => u.includes('/dates-index.json?'));
  assert.equal(checks.length, 2);
  assert.notEqual(checks[0], checks[1]);
});

test('alias resolution rejects unbound, switched, ambiguous and malformed evidence', async () => {
  for (const options of [
    { badDigest: true }, { badWire: true }, { changeHead: true },
    { mutate: ({ head }) => { head.manifest_url = 'https://example.org/manifest.json'; } },
    { mutate: ({ head }) => { head.revision = 0; } },
    { mutate: ({ index }) => { index.dates.push(index.latest_date); index.count++; } },
    { mutate: ({ manifest }) => { manifest.payload_revision.revision++; } },
    { mutate: ({ manifest }) => { manifest.payload_revision.generation_id += '0'; } },
    { mutate: ({ manifest }) => { manifest.run_date = '2026-09-18'; } },
    { mutate: ({ manifest, descriptor }) => { manifest.files.details = descriptor; } },
    { mutate: ({ descriptor }) => { descriptor.url = 'https://example.org/asset'; } },
    { mutate: ({ descriptor }) => { descriptor.sha256 = descriptor.sha256.slice(0, 12) + '0'.repeat(52); } },
    { mutate: ({ descriptor }) => { descriptor.bytes++; } },
    { mutate: ({ descriptor }) => { descriptor.bytes--; } },
    { mutate: ({ descriptor }) => { descriptor.bytes = MAX_BYTES + 1; } },
  ]) {
    const f = await aliasSource(options);
    assert.equal((await handleRequest(request(f.path), env, context, f.origin, null)).status, 502);
    assert.ok(f.seen.every(u => u.startsWith(f.prefix)));
  }
});

test('no alternate lookup for other routes, redirected misses, errors or failed authentication', async () => {
  const { path } = await aliasSource();
  for (const target of [path.replace('latest', '2026-09-19-r000003'), path.replace('latest', '2026-09-18'),
    path.replace('core-', 'v2-product-history-'), path.replace('core-', 'terms-index-'),
    path + '.enc', path + '?legacy_sha256=' + 'a'.repeat(64), path.replace(/core-.+$/, 'manifest.json'),
    path.replace('2026-09-19', '2026-02-30')]) {
    let calls = 0;
    const origin = async () => { calls++; return new Response(null, { status: 404 }); };
    assert.equal((await handleRequest(request(target), env, context, origin, null)).status, 502);
    assert.equal(calls, 1);
  }
  for (const status of [200, 302, 401, 403, 429, 503]) {
    let calls = 0;
    const origin = async () => {
      calls++;
      return new Response(content, { status: calls > 1 ? 404 : status, headers: {
        Location: 'https://release-assets.githubusercontent.com/asset',
      } });
    };
    assert.equal((await handleRequest(request(path), env, context, origin, null)).status, 502);
    assert.equal(calls, status === 302 ? 2 : 1);
  }
});
