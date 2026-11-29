#!/usr/bin/env node
/**
 * PR closeout monitor.
 *
 * Audits merged and closed pull requests for:
 *   - red or unfinished checks on the head that was merged
 *   - review feedback that arrived after the PR closed (late reviews)
 *
 * A red merge is addressed by a later merged PR that references it, or by the
 * failed checks being re-run green. A late review is addressed by a merged
 * follow-up PR that links the comment (discussion_r<id> / pullrequestreview-<id>),
 * or by a trusted in-thread disposition reply (implemented in / deferred — /
 * declined —). Outstanding items persist in one tracking issue until addressed.
 * The job fails when an item becomes overdue (no follow-up after the grace
 * period) or the default branch head is red; known items stay in the issue.
 *
 * Env: GITHUB_TOKEN, GITHUB_REPOSITORY, LOOKBACK_DAYS (default 2), PR_NUMBER,
 *      GRACE_HOURS (default 1), TRUSTED_LOGINS, IGNORE_CHECKS (+ _EXTRA), DRY_RUN (report only:
 *      no issue writes, exit 0).
 */

const LABEL = 'pr-closeout-monitor';
const ISSUE_TITLE = 'PR closeout monitor: red merges and late reviews';
const STATE_RE = /<!-- closeout-state:([A-Za-z0-9+/=]*) -->/;
const OK_CONCLUSIONS = new Set(['SUCCESS', 'NEUTRAL', 'SKIPPED']);
// A trusted reply that opens with a disposition verb and gives a reason or reference.
const DISPOSITION_RE = /^\s*(?:\*\*)?(implemented|fixed|addressed|resolved|declined|deferred|superseded|not applicable|won'?t fix|wontfix|duplicate|already (?:fixed|handled|addressed))\b[\s\S]{8,}/i;
const NOISE_RE = /rate.?limit|quota|usage limit|review (was )?skipped|reviews? paused|out of credits|actionable comments posted: 0|no actionable comments/i;
const BUILTIN_IGNORED_CHECKS = ['PR closeout monitor'];

export function config(env = process.env) {
  const [owner, repo] = String(env.GITHUB_REPOSITORY || '/').split('/');
  const list = (v) => String(v || '').split(',').map((s) => s.trim()).filter(Boolean);
  return {
    owner, repo,
    lookbackDays: Number(env.LOOKBACK_DAYS || 2),
    graceHours: Number(env.GRACE_HOURS ?? 1),
    prNumber: env.PR_NUMBER ? Number(env.PR_NUMBER) : null,
    trusted: new Set([owner, 'claude', ...list(env.TRUSTED_LOGINS)].map((s) => s.toLowerCase())),
    ignoredChecks: new Set([...BUILTIN_IGNORED_CHECKS, ...list(env.IGNORE_CHECKS), ...list(env.IGNORE_CHECKS_EXTRA)]),
    dryRun: /^(1|true|yes)$/i.test(env.DRY_RUN || ''),
  };
}

const login = (a) => String(a?.login || '').toLowerCase();
const isBotAutomation = (l) => l === 'github-actions' || l === 'github-actions[bot]';

const okRun = (c) => c.status === 'COMPLETED' && OK_CONCLUSIONS.has(c.conclusion);
const resultOf = (c) => (c.status !== 'COMPLETED' ? c.status : String(c.conclusion)).toLowerCase();

/**
 * Red checks on a head: the latest run per name is not green and no newer run
 * of that name succeeded. Only GitHub Actions check runs and commit statuses
 * count (vendor review apps are advisory). With `mergedAt`, each red check is
 * labelled `at merge` (its latest run started by the merge was red) or `after
 * merge` (it went red in a run that started later, e.g. a post-merge job).
 */
export function redChecks(contexts, ignored, mergedAt = null) {
  const byName = new Map();
  for (const raw of contexts) {
    let c = raw;
    if (raw.__typename === 'StatusContext') {
      c = { name: raw.context, status: 'COMPLETED', conclusion: raw.state, startedAt: raw.createdAt || '', detailsUrl: raw.targetUrl };
    } else if (raw.__typename === 'CheckRun') {
      if ((raw.checkSuite?.app?.slug || '') !== 'github-actions') continue;
    } else continue;
    if (ignored.has(c.name)) continue;
    if (!byName.has(c.name)) byName.set(c.name, []);
    byName.get(c.name).push(c);
  }
  const red = [];
  for (const [name, runs] of byName) {
    runs.sort((x, y) => String(x.startedAt || '').localeCompare(String(y.startedAt || '')));
    const last = runs.at(-1);
    if (okRun(last)) continue;
    const atMerge = mergedAt ? runs.filter((r) => !r.startedAt || r.startedAt <= mergedAt).at(-1) : null;
    const phase = !mergedAt ? null : atMerge && !okRun(atMerge) ? 'at merge' : 'after merge';
    red.push({ name, result: resultOf(last), url: last.detailsUrl, phase });
  }
  return red;
}

function followUps(pr) {
  return (pr.timelineItems?.nodes || [])
    .map((n) => n?.source)
    .filter((s) => s && s.number && s.number !== pr.number && s.url?.includes('/pull/'));
}

/** Pure evaluation of one closed PR. Returns outstanding items with their status. */
export function evaluatePr(pr, cfg, now = new Date()) {
  const items = [];
  const closedAt = pr.closedAt;
  if (!closedAt) return items;
  const refs = followUps(pr);
  const graceMs = cfg.graceHours * 3600e3;
  const followUpFor = (needles, after) => {
    const hits = refs.filter((s) => s.createdAt > after && needles.some((n) => mentions(s.body, n)));
    const merged = hits.find((s) => s.merged);
    if (merged) return { state: 'addressed', by: merged.number };
    const open = hits.find((s) => s.state === 'OPEN');
    return open ? { state: 'in-progress', by: open.number } : null;
  };

  if (pr.merged) {
    const contexts = pr.allRuns || pr.commits?.nodes?.[0]?.commit?.statusCheckRollup?.contexts?.nodes || [];
    const red = redChecks(contexts, cfg.ignoredChecks, pr.mergedAt);
    if (red.length) {
      const f = followUpFor([`#${pr.number}`, pr.url], pr.mergedAt);
      items.push({ key: `red:${pr.number}`, kind: 'red-merge', pr: pr.number, url: pr.url, at: pr.mergedAt,
        detail: red.map((c) => `${c.name} (${c.result}${c.phase ? `, ${c.phase}` : ''})`).join(', '), followUp: f });
    }
  }

  for (const thread of pr.reviewThreads?.nodes || []) {
    const comments = thread.comments?.nodes || [];
    const late = comments.find((c) => c.createdAt > closedAt && !cfg.trusted.has(login(c.author))
      && !isBotAutomation(login(c.author)) && !NOISE_RE.test(c.body || ''));
    if (!late) continue;
    const disposed = comments.some((c) => c.createdAt > late.createdAt && cfg.trusted.has(login(c.author))
      && DISPOSITION_RE.test(c.body || ''));
    if (disposed) continue;
    const root = comments[0];
    const f = followUpFor([`discussion_r${late.databaseId}`, `discussion_r${root.databaseId}`], late.createdAt);
    if (f?.state === 'addressed') continue;
    items.push({ key: `late:${pr.number}:${late.databaseId}`, kind: 'late-review', pr: pr.number, url: late.url,
      at: late.createdAt, author: login(late.author), detail: oneLine(late.body), followUp: f });
  }

  for (const r of pr.reviews?.nodes || []) {
    if (r.state !== 'CHANGES_REQUESTED' || !(r.submittedAt > closedAt)) continue;
    if (cfg.trusted.has(login(r.author)) || NOISE_RE.test(r.body || '')) continue;
    const f = followUpFor([`pullrequestreview-${r.databaseId}`], r.submittedAt);
    if (f?.state === 'addressed') continue;
    items.push({ key: `review:${pr.number}:${r.databaseId}`, kind: 'late-review', pr: pr.number, url: r.url,
      at: r.submittedAt, author: login(r.author), detail: oneLine(r.body) || 'changes requested', followUp: f });
  }

  return items
    .filter((i) => i.followUp?.state !== 'addressed')
    .map((i) => ({ ...i, overdue: !i.followUp && now - new Date(i.at) > graceMs }));
}

/** Whole-token mention: `#7` or `.../pull/7` must not match `#70`, `discussion_r1` not `discussion_r12`. */
export function mentions(text, needle) {
  const esc = needle.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
  return new RegExp(`${esc}(?![0-9A-Za-z_])`).test(String(text || ''));
}

const oneLine = (s) => String(s || '').replace(/<[^>]+>/g, ' ').replace(/\s+/g, ' ').trim().slice(0, 140);

export function renderIssue(items, mainRed, cfg, runUrl) {
  const esc = (t) => String(t || '').replace(/\|/g, '\\|').slice(0, 90);
  const groups = new Map();
  for (const i of items) {
    if (!groups.has(i.pr)) groups.set(i.pr, []);
    groups.get(i.pr).push(i);
  }
  const lines = [
    `Maintained by \`.github/workflows/pr-closeout-monitor.yml\`. Last run: ${runUrl || 'local'}.`,
    '',
    'An item clears when a **merged follow-up PR links it** (late review: the comment URL; red merge: `#<pr>`), the failed checks re-run green, or a trusted in-thread reply opens with a disposition (`Implemented in <sha>`, `Deferred to #<pr> …`, `Declined — <reason>`).',
    '',
  ];
  if (mainRed.length) lines.push('### Default branch head is red', '', ...mainRed.map((c) => `- ${c.name} (${c.result}) ${c.url || ''}`), '');
  if (items.length) {
    const overdue = items.filter((i) => i.overdue).length;
    lines.push(`### Outstanding: ${items.length} item(s) on ${groups.size} PR(s), ${overdue} overdue without follow-up`, '',
      '| PR | Red checks on merged head | Late reviews | Follow-up |', '|---|---|---|---|');
    const rows = [...groups.entries()].map(([pr, list]) => {
      const red = list.find((i) => i.kind === 'red-merge');
      const late = list.filter((i) => i.kind === 'late-review');
      const fu = [...new Set(list.filter((i) => i.followUp).map((i) => `#${i.followUp.by} ${i.followUp.state}`))].join(', ');
      const links = late.slice(0, 3).map((i, k) => `[${k + 1}](${i.url})`).join(' ');
      return `| #${pr} | ${red ? esc(red.detail) : ''} | ${late.length ? `${late.length}: ${esc(late[0].author)} ${links}${late.length > 3 ? ' …' : ''}` : ''} | ${fu || (list.some((i) => i.overdue) ? '**none**' : 'in grace')} |`;
    });
    lines.push(...rows.slice(0, 300));
    if (rows.length > 300) lines.push('', `…and ${rows.length - 300} more PRs (see run log).`);
  } else lines.push('All merged and closed PRs in scope are clear.');
  const state = Buffer.from(JSON.stringify(items.map((i) => i.key))).toString('base64');
  lines.push('', `<!-- closeout-state:${state} -->`);
  return lines.join('\n');
}

export function carriedState(body) {
  const keys = JSON.parse(Buffer.from(body?.match(STATE_RE)?.[1] || 'W10=', 'base64').toString());
  return { keys: new Set(keys.map(String)), prs: [...new Set(keys.map((k) => Number(String(k).split(':')[1] ?? k)).filter(Boolean))] };
}

// ---------- GitHub I/O ----------

async function api(path, { method = 'GET', body } = {}) {
  const res = await fetch(`https://api.github.com${path}`, {
    method,
    headers: { authorization: `Bearer ${process.env.GITHUB_TOKEN}`, accept: 'application/vnd.github+json',
      'x-github-api-version': '2022-11-28', ...(body ? { 'content-type': 'application/json' } : {}) },
    body: body ? JSON.stringify(body) : undefined,
  });
  if (!res.ok) throw new Error(`${method} ${path}: ${res.status} ${(await res.text()).slice(0, 300)}`);
  return res.status === 204 ? null : res.json();
}

const PR_QUERY = `query($owner:String!,$name:String!,$n:Int!){repository(owner:$owner,name:$name){pullRequest(number:$n){
 number title url state merged mergedAt closedAt
 commits(last:1){nodes{commit{oid statusCheckRollup{contexts(first:100){nodes{__typename
  ... on CheckRun{name status conclusion startedAt detailsUrl checkSuite{app{slug}}}
  ... on StatusContext{context state targetUrl createdAt}}}}}}}
 reviewThreads(first:100){nodes{isResolved comments(first:40){nodes{databaseId author{login} body createdAt url}}}}
 reviews(last:40){nodes{databaseId author{login} state body submittedAt url}}
 timelineItems(itemTypes:[CROSS_REFERENCED_EVENT],last:60){nodes{... on CrossReferencedEvent{source{
  ... on PullRequest{number url state merged createdAt body}}}}}}}}`;

async function fetchPr(cfg, n) {
  const res = await api('/graphql', { method: 'POST', body: { query: PR_QUERY, variables: { owner: cfg.owner, name: cfg.repo, n } } });
  if (res.errors) throw new Error(`PR #${n}: ${JSON.stringify(res.errors).slice(0, 300)}`);
  return res.data.repository.pullRequest;
}

async function allRuns(cfg, sha) {
  const out = [];
  for (let page = 1; page <= 5; page += 1) {
    const res = await api(`/repos/${cfg.owner}/${cfg.repo}/commits/${sha}/check-runs?filter=all&per_page=100&page=${page}`);
    out.push(...res.check_runs.map((c) => ({ __typename: 'CheckRun', name: c.name, status: c.status.toUpperCase(),
      conclusion: String(c.conclusion || '').toUpperCase(), startedAt: c.started_at, detailsUrl: c.html_url,
      checkSuite: { app: { slug: c.app?.slug } } })));
    if (res.check_runs.length < 100) break;
  }
  return out;
}

async function candidatePrs(cfg, carried) {
  const set = new Set(carried);
  if (cfg.prNumber) { set.add(cfg.prNumber); return [...set]; }
  const cutoff = new Date(Date.now() - cfg.lookbackDays * 86400e3).toISOString();
  for (let page = 1; page <= 30; page += 1) {
    const prs = await api(`/repos/${cfg.owner}/${cfg.repo}/pulls?state=closed&sort=updated&direction=desc&per_page=100&page=${page}`);
    for (const p of prs) if (p.updated_at >= cutoff) set.add(p.number);
    if (prs.length < 100 || prs.at(-1).updated_at < cutoff) break;
  }
  return [...set];
}

async function mainRedChecks(cfg) {
  const repo = await api(`/repos/${cfg.owner}/${cfg.repo}`);
  const runs = await api(`/repos/${cfg.owner}/${cfg.repo}/commits/${repo.default_branch}/check-runs?filter=latest&per_page=100`);
  const contexts = runs.check_runs.map((c) => ({ __typename: 'CheckRun', name: c.name, status: c.status.toUpperCase(),
    conclusion: String(c.conclusion || '').toUpperCase(), startedAt: c.started_at, detailsUrl: c.html_url, checkSuite: { app: { slug: c.app?.slug } } }));
  return redChecks(contexts, cfg.ignoredChecks).filter((c) => !['queued', 'in_progress', 'waiting', 'pending', 'requested'].includes(c.result));
}

async function findIssue(cfg) {
  const issues = await api(`/repos/${cfg.owner}/${cfg.repo}/issues?labels=${LABEL}&state=all&per_page=10&sort=created&direction=desc`);
  return issues.find((i) => !i.pull_request) || null;
}

async function main() {
  const cfg = config();
  const issue = await findIssue(cfg);
  const prior = carriedState(issue?.body);
  const carried = prior.prs;
  const numbers = await candidatePrs(cfg, carried);
  console.log(`Auditing ${numbers.length} closed PR(s) (lookback ${cfg.lookbackDays}d, carried ${carried.length}).`);

  const items = [];
  for (const n of numbers) {
    try {
      const pr = await fetchPr(cfg, n);
      if (!pr || pr.state === 'OPEN') continue;
      if (pr.merged) {
        const rollup = pr.commits?.nodes?.[0]?.commit?.statusCheckRollup?.contexts?.nodes || [];
        // The rollup is a cheap filter; confirm against every run with merge-time ordering.
        if (redChecks(rollup, cfg.ignoredChecks).length) {
          const statuses = rollup.filter((c) => c.__typename === 'StatusContext');
          pr.allRuns = [...(await allRuns(cfg, pr.commits.nodes[0].commit.oid)), ...statuses];
        }
      }
      items.push(...evaluatePr(pr, cfg));
    } catch (err) {
      console.log(`::warning::${err.message}`);
      if (carried.includes(n)) items.push({ key: `err:${n}`, kind: 'unreadable', pr: n, url: `https://github.com/${cfg.owner}/${cfg.repo}/pull/${n}`, detail: 'could not re-check this run', at: new Date().toISOString(), followUp: { state: 'retrying', by: n } });
    }
  }
  items.sort((a, b) => b.pr - a.pr || String(a.at).localeCompare(String(b.at)));
  const mainRed = await mainRedChecks(cfg).catch((e) => { console.log(`::warning::${e.message}`); return []; });

  const runUrl = process.env.GITHUB_RUN_ID
    ? `${process.env.GITHUB_SERVER_URL}/${cfg.owner}/${cfg.repo}/actions/runs/${process.env.GITHUB_RUN_ID}` : '';
  const body = renderIssue(items, mainRed, cfg, runUrl);
  const overdue = items.filter((i) => i.overdue);
  const fresh = overdue.filter((i) => !prior.keys.has(i.key));
  for (const i of items) console.log(`${i.overdue ? '::error::' : ''}#${i.pr} ${i.kind}: ${i.detail} ${i.url} follow-up=${i.followUp ? `#${i.followUp.by} ${i.followUp.state}` : 'none'}`);
  for (const c of mainRed) console.log(`::error::default branch head: ${c.name} ${c.result} ${c.url || ''}`);

  const summary = process.env.GITHUB_STEP_SUMMARY;
  if (summary) (await import('node:fs')).appendFileSync(summary, `${body}\n`);

  if (!cfg.dryRun) {
    const dirty = items.length > 0 || mainRed.length > 0;
    if (issue) {
      const state = dirty ? 'open' : 'closed';
      if (issue.body !== body || issue.state !== state) {
        await api(`/repos/${cfg.owner}/${cfg.repo}/issues/${issue.number}`, { method: 'PATCH', body: { body, state } });
      }
    } else if (dirty) {
      await api(`/repos/${cfg.owner}/${cfg.repo}/labels`, { method: 'POST', body: { name: LABEL, color: 'b60205' } }).catch(() => {});
      await api(`/repos/${cfg.owner}/${cfg.repo}/issues`, { method: 'POST', body: { title: ISSUE_TITLE, body, labels: [LABEL] } });
    }
  }

  console.log(`Outstanding ${items.length}, overdue without follow-up ${overdue.length} (new this run ${fresh.length}), default-branch red ${mainRed.length}.`);
  // Fail on newly overdue items or a red default branch; known items stay tracked in the issue
  // without turning every scheduled run red.
  if (!cfg.dryRun && (fresh.length || mainRed.length)) process.exitCode = 1;
}

if (import.meta.url === `file://${process.argv[1]}`) {
  main().catch((err) => { console.error(err); process.exitCode = 1; });
}
