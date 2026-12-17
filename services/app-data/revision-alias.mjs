// Preserve v1 asset URLs for clients that reconstruct a compatibility tag.
// The caller owns the one timeout, concurrency slot and authenticated transport.
const BASE = 'https://github.com/yanniedog/AR-local/releases/download/';
const FILE = /^(core|details|search-index|history-banks|bank-history|bank-spread-history|rba-calendar|bank-rate-history-(?:catalogue|ready))-(\d{4}-\d{2}-\d{2})-([0-9a-f]{12})\.json\.gz$/;
const SHA = /^[0-9a-f]{64}$/;
const document = bytes => JSON.parse(new TextDecoder('utf-8', { fatal: true }).decode(bytes));
const hash = value => typeof value === 'string' && SHA.test(value);
const day = value => typeof value === 'string' && /^\d{4}-\d{2}-\d{2}$/.test(value) && !value.startsWith('0000-')
  && Number.isFinite(Date.parse(value)) && new Date(value).toISOString().slice(0, 10) === value;
const object = value => value !== null && typeof value === 'object' && !Array.isArray(value);

function requireMatch(condition) {
  if (!condition) throw new Error('Unverified compatibility asset');
}

async function selection(date, read) {
  // Only use metadata as a claim to check. It never supplies a fetch target.
  const index = document(await read(BASE + 'app-payload-latest/dates-index.json?_=' + crypto.randomUUID(), 1024 * 1024));
  const dates = index?.dates;
  requireMatch(index?.schema_version === 1 && index.revision_protocol === 1 && Array.isArray(dates)
    && dates.length === index.count && dates.includes(date) && dates[dates.length - 1] === index.latest_date
    && dates.every((d, i) => day(d) && (!i || dates[i - 1] < d)) && object(index.revision_heads));
  const head = index.revision_heads[date];
  requireMatch(object(head) && Number.isInteger(head.revision) && head.revision > 0 && head.revision <= 999999
    && hash(head.manifest_sha256) && hash(head.bundle_sha256) && head.generation_id === 'sha256-' + head.bundle_sha256);
  const tag = 'app-payload-' + date + '-r' + String(head.revision).padStart(6, '0');
  const base = BASE + tag + '/';
  requireMatch(head.manifest_url === base + 'manifest.json');
  return { tag, base, head };
}

function descriptor(manifest, selected, family, date, asset, prefix) {
  const { tag, base, head } = selected;
  const identity = manifest?.payload_revision;
  requireMatch(manifest?.repo === 'yanniedog/AR-local' && manifest.schema_version === 1
    && manifest.tag === tag && manifest.run_date === date && identity?.schema_version === 1
    && identity.revision === head.revision && identity.generation_id === head.generation_id
    && identity.bundle_sha256 === head.bundle_sha256 && object(manifest.files));
  const key = family.replaceAll('-', '_');
  const deferred = family.startsWith('bank-rate-history-');
  const entry = deferred ? manifest[key]?.file : manifest.files[key];
  const all = [...Object.values(manifest.files), manifest.bank_rate_history_catalogue?.file,
    manifest.bank_rate_history_ready?.file];
  requireMatch(all.filter(item => item?.name === asset).length === 1 && entry?.name === asset
    && (!deferred || manifest[key].schema_version === 1)
    && (entry.url === base + asset || (family === 'bank-rate-history-ready' && entry.url === undefined))
    && hash(entry.sha256) && entry.sha256.startsWith(prefix) && Number.isSafeInteger(entry.bytes) && entry.bytes > 0);
  return entry;
}

export async function selectedAsset(route, read, digest) {
  const match = FILE.exec(route.asset);
  requireMatch(match && !route.legacySha && day(match[2])
    && (route.tag === 'app-payload-latest' || route.tag === 'app-payload-' + match[2]));
  const [, family, date, prefix] = match;
  const selected = await selection(date, read);
  const manifest = await read(selected.base + 'manifest.json', 256 * 1024);
  requireMatch(await digest(manifest) === selected.head.manifest_sha256);
  const entry = descriptor(document(manifest), selected, family, date, route.asset, prefix);
  const plain = await read(selected.base + route.asset, entry.bytes);
  requireMatch(plain.length === entry.bytes && await digest(plain) === entry.sha256);
  const current = await selection(date, read);
  requireMatch(current.tag === selected.tag && current.head.manifest_sha256 === selected.head.manifest_sha256
    && current.head.bundle_sha256 === selected.head.bundle_sha256);
  return { plain, digest: entry.sha256 };
}
