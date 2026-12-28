#!/usr/bin/env node
/**
 * PR closeout monitor.
 *
 * Audits merged and closed pull requests for:
 *   - red or unfinished GitHub Actions checks / commit statuses on the merged
 *     PR head and on the resulting merge commit (push runs)
 *   - review feedback that arrived after the PR closed (late reviews)
 *
 * A red merge clears when the failed checks re-run green or a follow-up PR that
 * mentions `#<pr>` merges afterwards. A late review clears when a follow-up PR in
 * this repository linking the comment (`discussion_r<id>`, `pullrequestreview-<id>`,
 * `issuecomment-<id>`) merges afterwards, or a trusted reply after it opens with
 * a disposition verb (and, for inline threads, the thread is resolved).
 * Outstanding items persist in one labelled tracking issue. The run fails when
 * an item first becomes overdue (no follow-up after the grace period) or the
 * audit could not read something it needed.
 *
 * Env: GITHUB_TOKEN, GITHUB_REPOSITORY, LOOKBACK_HOURS (default 3),
 *      REFRESH_CARRIED (re-check every tracked PR), PR_NUMBER (that PR plus PRs
 *      it references), GRACE_HOURS (default 1), TRUSTED_LOGINS, IGNORE_CHECKS
 *      and IGNORE_CHECKS_EXTRA (workflow names, job names or "workflow/job"),
 *      DRY_RUN (report only: no issue writes, exit 0).
 */
import { deflateRawSync, inflateRawSync } from 'node:zlib';
import { appendFileSync } from 'node:fs';

const LABEL = 'pr-closeout-monitor';
const ISSUE_TITLE = 'PR closeout monitor: red merges and late reviews';
const STATE_RE = /<!-- closeout-state:v3:([A-Za-z0-9+/=]*) -->/;
const GEMINI_MARKER = '<!-- gemini-code-review -->';
// Review bodies that only summarise their inline threads.
const SUMMARY_RE = /\bsummary:|\bi (?:also )?found (?:one|two|three|several|multiple|\d+)\b|found \d+ issues?|automated review suggestions|reviewed your changes|actionable comments posted|prompt for ai agents|reviewer'?s guide|codex-review-receipt/i;
const OK_CONCLUSIONS = new Set(['SUCCESS', 'NEUTRAL', 'SKIPPED']);
const TRUSTED_ASSOCIATIONS = new Set(['OWNER', 'MEMBER', 'COLLABORATOR']);
// A trusted reply that opens with a disposition verb and carries a reason or reference.
const DISPOSITION_RE = /^\s*(?:\*\*)?(implemented|fixed|addressed|resolved|declined|deferred|superseded|not applicable|won'?t fix|wontfix|duplicate|already (?:fixed|handled|addressed))\b[\s\S]{8,}/i;
// Bot service notices and acknowledgements; only applied to short bot comments.
const NOISE_RE = /rate.?limit|quota|usage limit|review (?:was )?skipped|reviews? paused|out of credits|actionable comments posted: 0|no actionable comments|didn'?t find any (?:major )?issues|no issues found|looks? great|lgtm|useful\? react|^(?:thanks|thank you|ok|okay|done|noted|great|nice)\b|^[\p{Extended_Pictographic}\s!.]+$/iu;
const NOISE_MAX = 400;
// Whole-body bot verdicts with nothing to act on: approvals and confirmations of an earlier fix.
const BOT_CLEAR_RE = /^\W*(?:#+\s*)?(?:staff review\W+)?verdict:?\W*(?:approve|pass)\b|^\W*hey - i'?ve reviewed your changes and they look great|^\W*#*\s*sourcery assessment\W+approved|^\W*(?:`?@[\w-]+`?,?\s*)(?:thank you|thanks|confirmed|understood)\b|^\W*>?\s*skipped: comment is from another github bot/i;
// Contrastive or defect phrasing after a clearing prefix keeps the comment tracked.
const ACTIONABLE_RE = /\b(?:however|separately|unresolved|nevertheless|that said|(?<!no )request(?:ed)? changes|one (?:remaining )?(?:issue|concern|problem))\b|\bbut (?:the |this |it )?(?:still|remains|does not|doesn'?t|is not|isn'?t)\b|\bstill (?:deletes|fails|breaks|drops|ignores|accepts|allows|loses|misses|returns|throws|crashes)\b|\bP[0-3]\b|[\u{1F534}\u{1F7E0}\u{1F7E1}]/iu;
// A body that is only a verdict line, used to skip review summaries that sit above inline threads.
const VERDICT_ONLY_RE = /^\W*(?:#+\s*)?(?:staff review\W+)?verdict:?\s*(?:approved?|pass(?:ed)?|fail(?:ed)?|request(?:ed)? changes|changes requested|comment(?:ed)?|needs? (?:changes|work))(?:\s*\/\s*follow-up required)?[.!]?\s*$/i;
// Review bots that GitHub can report as unsuffixed User logins.
const KNOWN_BOTS = new Set(['cursor', 'coderabbitai', 'sourcery-ai', 'gemini-code-assist', 'chatgpt-codex-connector', 'copilot', 'copilot-pull-request-reviewer', 'qodo-merge-pro', 'greptile-apps']);
// Acknowledgement-only replies from anyone, humans included.
const ACK_RE = /^(?:thanks|thank you|thx|ty|lgtm|looks good(?: to me)?|nice|great|cool|ok|okay|done|noted|merged|\+1|[\p{Extended_Pictographic}])(?:[\s!.,]|[\p{Extended_Pictographic}])*$/iu;
const BUILTIN_IGNORED = ['pr-closeout-monitor'];
const BUDGET_FLOOR = 150;

export function config(env = process.env) {
  const [owner, repo] = String(env.GITHUB_REPOSITORY || '/').split('/');
  const list = (v) => String(v || '').split(',').map((s) => s.trim()).filter(Boolean);
  const num = (name, v, dflt, { int = false, zero = false } = {}) => {
    if (v === undefined || v === '') return dflt;
    const n = Number(v);
    if (!Number.isFinite(n) || n < 0 || (n === 0 && !zero) || (int && !Number.isInteger(n))) throw new Error(`Invalid ${name}: ${v}`);
    return n;
  };
  const flag = (v) => /^(1|true|yes)$/i.test(String(v || ''));
  return {
    owner, repo,
    lookbackHours: num('LOOKBACK_HOURS', env.LOOKBACK_HOURS, 3),
    graceHours: num('GRACE_HOURS', env.GRACE_HOURS, 1, { zero: true }),
    prNumber: num('PR_NUMBER', env.PR_NUMBER, null, { int: true }),
    refreshCarried: flag(env.REFRESH_CARRIED),
    trusted: new Set([owner, 'claude', ...list(env.TRUSTED_LOGINS)].map((s) => s.toLowerCase())),
    ignored: new Set([...BUILTIN_IGNORED, ...list(env.IGNORE_CHECKS), ...list(env.IGNORE_CHECKS_EXTRA)]),
    dryRun: flag(env.DRY_RUN),
  };
}

const login = (a) => String(a?.login || '').toLowerCase();
const isBot = (a) => a?.__typename === 'Bot' || /\[bot\]$/.test(login(a)) || KNOWN_BOTS.has(login(a));
const plain = (s) => String(s || '').replace(/<!--[\s\S]*?-->/g, ' ').replace(/<[^>]+>/g, ' ').replace(/\s+/g, ' ').trim();
const isTrusted = (node, cfg) => cfg.trusted.has(login(node.author)) || TRUSTED_ASSOCIATIONS.has(node.authorAssociation);
const isAutomation = (node) => ['github-actions', 'github-actions[bot]', 'github-advanced-security', 'github-advanced-security[bot]'].includes(login(node.author))
  && !String(node.body || '').trimStart().startsWith(GEMINI_MARKER);
// Findings come from anyone except the configured trusted logins (owner, claude, ...) and automation.
// Collaborators' findings are tracked; their disposition replies still count.
const isFinding = (node, cfg) => !cfg.trusted.has(login(node.author)) && !isAutomation(node) && !isNoise(node)
  && !(TRUSTED_ASSOCIATIONS.has(node.authorAssociation) && DISPOSITION_RE.test(node.body || ''));
const isAutomationGemini = (node) => String(node.body || '').trimStart().startsWith(GEMINI_MARKER);
const isDisposition = (node, cfg) => isTrusted(node, cfg) && DISPOSITION_RE.test(node.body || '');

// The verdict line itself ("request changes") is not an independent finding.
const withoutVerdict = (body) => plain(String(body || '').replace(/^\W*(?:#+\s*)?(?:staff review\W+)?verdict:?\s*(?:approved?|pass(?:ed)?|fail(?:ed)?|request(?:ed)? changes|changes requested|comment(?:ed)?|needs? (?:changes|work))(?:\s*\/\s*follow-up required)?\b[.!]?/i, ' '));

// Restrict quote removal to Sourcery's generated prompt. Additional paragraphs stay findings.
const SOURCERY_PROMPT = /^Hey - I've found (\d+) issues?(?:, and left some high[ -]level feedback)?[.!]?\s*<details>\s*<summary>Prompt for AI Agents<\/summary>\s*/i;
const SOURCERY_FENCE = /^~~~markdown[ \t]*\n\s*Please address the comments from this code review:\s*## Individual Comments\s*/i;
const SOURCERY_COMMENT = /^### Comment (\d+)\s*<location [^\n>]*\/>\s*(?:<code_context>[\s\S]*?<\/code_context>\s*)?/i;
const SOURCERY_ISSUE = /^<issue_to_address>\s*([\s\S]*?)\s*<\/issue_to_address>\s*/i;
const SOURCERY_FOOTER = /<details>\s*<summary>Sourcery is free for open source[^\n]*<\/summary>\s*(?:- \[[^\n]+\]\(https:\/\/[^\n]+\)\s*)+<\/details>\s*$/i;
const SOURCERY_ASSESSMENT = /^### Sourcery assessment\s*\n+\*\*(?:Needs a human reviewer|Approval pending|Approved)\.\*\*[^\n]*(?:\s*\nBlocking findings: [^\n]+)?\s*\n\*\*\*$/i;

function sourceryCopiesOnly(body, inlineBodies) {
  const header = SOURCERY_PROMPT.exec(body);
  if (!header || Number(header[1]) < 1) return false;
  let rest = body.slice(header[0].length);
  const fence = SOURCERY_FENCE.exec(rest);
  if (fence) rest = rest.slice(fence[0].length);

  // Consume whole issue quotes first: a quoted closing details tag is content.
  for (let index = 1; index <= Number(header[1]); index++) {
    if (fence) {
      const comment = SOURCERY_COMMENT.exec(rest);
      if (!comment || Number(comment[1]) !== index) return false;
      rest = rest.slice(comment[0].length);
    }
    const issue = SOURCERY_ISSUE.exec(rest);
    if (!issue || !issue[1]) return false;
    const quote = issue[1];
    // Sourcery escapes literal closing details tags in the inline Markdown copy.
    const escaped = quote.replace(/<\/details>/gi, '&lt;/details&gt;');
    if (!inlineBodies.some((text) => text.includes(quote) || text.includes(escaped))) return false;
    rest = rest.slice(issue[0].length);
  }
  const close = (fence ? /^~~~[ \t]*\n\s*<\/details>/i : /^<\/details>/i).exec(rest);
  if (!close) return false;
  const assessment = rest.slice(close[0].length).trim()
    .replace(/^\[Fix all in Cursor\]\(https:\/\/cursor\.com\/link\/prompt\?text=[^\s)]+\)\s*/i, '')
    .replace(/<!--\s*<agent_instructions>[\s\S]*?<\/agent_instructions>\s*-->\s*$/i, '')
    .replace(SOURCERY_FOOTER, '').trim();
  return !assessment || (SOURCERY_ASSESSMENT.test(assessment) && !ACTIONABLE_RE.test(withoutVerdict(assessment)));
}

function reviewSummaryOnly(review, inlineBodies) {
  const body = (review.body || '').replace(/\r\n/g, '\n');
  if (VERDICT_ONLY_RE.test(plain(body))) return true;
  if (!isBot(review.author)) return false;
  if (/^sourcery-ai(?:\[bot\])?$/.test(login(review.author)) && /<issue_to_address>/i.test(body)) {
    return sourceryCopiesOnly(body, inlineBodies);
  }
  return SUMMARY_RE.test(body) && !ACTIONABLE_RE.test(withoutVerdict(body));
}

/** Short bot service notice or acknowledgement; never a human or substantive comment. */
export function isNoise(node) {
  const text = plain(node.body);
  if (!text) return true;
  if (text.length <= 60 && ACK_RE.test(text)) return true;
  if (isBot(node.author)) {
    const clear = BOT_CLEAR_RE.exec(text);
    // Sourcery's fixed assessment section is a revert-risk note, not a finding.
    const rest = text.slice(clear?.index + clear?.[0].length).replace(/sourcery assessment\W+(?:approved|needs a human reviewer)\W*(?:[^*]*\*\*\*)?/i, ' ');
    if (clear && !ACTIONABLE_RE.test(rest)) return true;
  }
  return isBot(node.author) && text.length <= NOISE_MAX && NOISE_RE.test(text);
}

/** Whole-token mention: `#7` or `.../pull/7` must not match `#70`, `discussion_r1` not `discussion_r12`. */
export function mentions(text, needle) {
  const esc = needle.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
  return new RegExp(`${esc}(?![0-9A-Za-z_])`).test(String(text || ''));
}

const okRun = (c) => c.status === 'COMPLETED' && OK_CONCLUSIONS.has(c.conclusion);
const resultOf = (c) => (c.status !== 'COMPLETED' ? c.status : String(c.conclusion)).toLowerCase();
// Newest run: check-run ids are monotonic, so a never-started run sorts correctly;
// without ids, a run with no start time yet (queued) is treated as newest.
const newer = (a, b) => (a.databaseId != null && b.databaseId != null ? a.databaseId - b.databaseId
  : String(a.startedAt || '9999').localeCompare(String(b.startedAt || '9999')));

/**
 * Flatten a commit's check suites and statuses into runs tagged with workflow
 * name. Only GitHub Actions suites count (vendor review apps are advisory);
 * `events` limits suites by triggering event (e.g. push for a merge commit).
 */
export function commitRuns(commit, { events = null } = {}) {
  const runs = [];
  for (const suite of commit?.checkSuites?.nodes || []) {
    if (suite?.app?.slug !== 'github-actions') continue;
    const event = suite.workflowRun?.event || '';
    if (events && !events.includes(event)) continue;
    const workflow = suite.workflowRun?.workflow?.name || '';
    for (const r of suite.checkRuns?.nodes || []) runs.push({ ...r, workflow, event });
  }
  for (const s of commit?.status?.contexts || []) {
    runs.push({ name: s.context, workflow: 'status', status: 'COMPLETED', conclusion: s.state, startedAt: s.createdAt, detailsUrl: s.targetUrl });
  }
  return runs;
}

/**
 * Red checks: the newest run per workflow/job is not green (no newer run of it
 * succeeded). With `mergedAt`, each is labelled `at merge` (its newest run
 * started by the merge was red) or `after merge`.
 */
export function redChecks(runs, ignored, mergedAt = null) {
  const byKey = new Map();
  for (const r of runs) {
    if (ignored.has(r.name) || ignored.has(r.workflow) || ignored.has(`${r.workflow}/${r.name}`)) continue;
    const key = `${r.workflow}/${r.name}`;
    if (!byKey.has(key)) byKey.set(key, []);
    byKey.get(key).push(r);
  }
  const red = [];
  for (const list of byKey.values()) {
    list.sort(newer);
    const last = list.at(-1);
    if (okRun(last)) continue;
    const atMerge = mergedAt ? list.filter((r) => r.startedAt && r.startedAt <= mergedAt).at(-1) : null;
    const phase = !mergedAt ? null : atMerge && !okRun(atMerge) ? 'at merge' : 'after merge';
    const label = last.workflow && last.workflow !== 'status' ? `${last.workflow} / ${last.name}` : last.name;
    red.push({ name: label, result: resultOf(last), url: last.detailsUrl, phase });
  }
  return red;
}

/** Cross-referencing PRs from the audited repository only (fork or other-repo PRs never land here). */
function followUps(pr) {
  const repo = String(pr.url || '').match(/github\.com\/([^/]+\/[^/]+)\/pull\//)?.[1]?.toLowerCase();
  return (pr.timelineItems?.nodes || []).map((n) => n?.source)
    .filter((s) => s?.number && s.number !== pr.number && String(s.url || '').includes('/pull/')
      && String(s.repository?.nameWithOwner || '').toLowerCase() === repo);
}

/** Pure evaluation of one closed PR. `checks` = { head, merge } commits when fetched. */
export function evaluatePr(pr, cfg, checks = null) {
  const items = [];
  const closedAt = pr.closedAt;
  if (!closedAt || pr.state === 'OPEN') return items;
  const refs = followUps(pr);
  const followUpFor = (needles, after) => {
    const hits = refs.filter((s) => needles.some((n) => mentions(`${s.title || ''}\n${s.body || ''}`, n)));
    // A repair counts only once it reaches the audited PR's base or the default branch.
    const lands = (s) => !s.baseRefName || [pr.baseRefName, s.repository?.defaultBranchRef?.name].includes(s.baseRefName);
    const merged = hits.find((s) => s.merged && s.mergedAt > after && lands(s));
    if (merged) return { state: 'addressed', by: merged.number };
    const open = hits.find((s) => s.state === 'OPEN');
    return open ? { state: 'in-progress', by: open.number } : null;
  };

  if (pr.merged && checks) {
    const red = [
      ...redChecks(commitRuns(checks.head), cfg.ignored, pr.mergedAt),
      ...(checks.merge && checks.merge.oid !== checks.head?.oid
        ? redChecks(commitRuns(checks.merge, { events: ['push'] }), cfg.ignored).map((c) => ({ ...c, phase: 'merge commit' }))
        : []),
    ];
    if (red.length) {
      const f = followUpFor([`#${pr.number}`, pr.url], pr.mergedAt);
      if (f?.state !== 'addressed') {
        items.push({ key: `red:${pr.number}`, kind: 'red', pr: pr.number, at: pr.mergedAt, url: pr.url,
          detail: red.map((c) => `${c.name} (${c.result}, ${c.phase})`).join('; '), followUp: f });
      }
    }
  }

  const inlineBodies = new Map();
  // A drafted review comment becomes visible when its review is submitted, not when it was typed.
  const shownAt = (c) => (c.pullRequestReview?.submittedAt > c.createdAt ? c.pullRequestReview.submittedAt : c.createdAt);
  for (const thread of pr.reviewThreads?.nodes || []) {
    const comments = [...(thread.comments?.nodes || [])].map((c) => ({ ...c, createdAt: shownAt(c) }))
      .sort((a, b) => a.createdAt.localeCompare(b.createdAt));
    for (const c of comments) {
      const id = c.pullRequestReview?.databaseId;
      if (!id) continue;
      if (!inlineBodies.has(id)) inlineBodies.set(id, []);
      inlineBodies.get(id).push(c.body.replace(/\r\n/g, '\n'));
    }
    const lastDisposition = comments.filter((c) => isDisposition(c, cfg)).at(-1);
    const late = comments.filter((c) => c.createdAt > closedAt && isFinding(c, cfg));
    const open = late.filter((c) => !(lastDisposition && c.createdAt < lastDisposition.createdAt));
    if (!late.length) continue;
    if (!open.length) {
      // Disposed; the ship bar also requires the thread to be resolved.
      if (thread.isResolved) continue;
      const c = late[0];
      items.push({ key: `late:${pr.number}:${c.databaseId}`, kind: 'late', pr: pr.number, at: c.createdAt, author: login(c.author),
        url: c.url, detail: plain(c.body).slice(0, 120), count: 1, followUp: { state: 'unresolved', by: pr.number } });
      continue;
    }
    // Each finding needs its own linked follow-up; one linking the thread root covers the thread.
    const root = `discussion_r${comments[0].databaseId}`;
    for (const c of open) {
      const f = followUpFor([root, `discussion_r${c.databaseId}`], c.createdAt);
      if (f?.state === 'addressed') continue;
      items.push({ key: `late:${pr.number}:${c.databaseId}`, kind: 'late', pr: pr.number, at: c.createdAt, author: login(c.author),
        url: c.url, detail: plain(c.body).slice(0, 120), count: 1, followUp: f });
    }
  }

  const prComments = pr.comments?.nodes || [];
  for (const r of pr.reviews?.nodes || []) {
    if (!(r.submittedAt > closedAt) || !['COMMENTED', 'CHANGES_REQUESTED', 'APPROVED'].includes(r.state)) continue;
    if (!isFinding(r, cfg)) continue;
    // A body that only summarises its inline threads is covered by those threads.
    if (inlineBodies.has(r.databaseId) && reviewSummaryOnly(r, inlineBodies.get(r.databaseId))) continue;
    const link = `pullrequestreview-${r.databaseId}`;
    const disposed = prComments.some((c) => c.createdAt > r.submittedAt && isDisposition(c, cfg) && mentions(c.body, link));
    if (disposed) continue;
    const f = followUpFor([link], r.submittedAt);
    if (f?.state === 'addressed') continue;
    items.push({ key: `review:${pr.number}:${r.databaseId}`, kind: 'late', pr: pr.number, at: r.submittedAt,
      author: login(r.author), url: r.url, detail: plain(r.body).slice(0, 120), count: 1, followUp: f });
  }

  // Late findings posted as PR conversation comments (humans, and Gemini's workflow-posted reviews).
  for (const c of prComments) {
    if (!(c.createdAt > closedAt) || !isFinding(c, cfg)) continue;
    if (isBot(c.author) && !isAutomationGemini(c)) continue;
    const link = `issuecomment-${c.databaseId}`;
    const disposed = prComments.some((d) => d.createdAt > c.createdAt && isDisposition(d, cfg) && mentions(d.body, link));
    if (disposed) continue;
    const f = followUpFor([link], c.createdAt);
    if (f?.state === 'addressed') continue;
    items.push({ key: `comment:${pr.number}:${c.databaseId}`, kind: 'late', pr: pr.number, at: c.createdAt,
      author: login(c.author), url: c.url, detail: plain(c.body).slice(0, 120), count: 1, followUp: f });
  }
  return items;
}

/** Overdue = no follow-up and older than the grace period. */
export function markOverdue(items, cfg, now = new Date(), refreshedCheckPrs = null) {
  return items.map((i) => ({ ...i, overdue: i.kind === 'red' && refreshedCheckPrs && !refreshedCheckPrs.has(i.pr)
    ? Boolean(i.overdue)
    : !i.followUp && now - new Date(i.at) > cfg.graceHours * 3600e3 }));
}

/** Refresh carried red records still in grace before their first overdue
 * assessment. Include those that can cross the grace boundary during this run;
 * a successful current check read, not the carried snapshot, resolves a red item. */
export function carriedRedRefreshPrs(prior) {
  return [...new Set(prior.filter((i) => i.kind === 'red' && !i.overdue && !i.followUp).map((i) => i.pr))];
}

// ---------- tracking-issue state ----------

const FIELDS = ['key', 'kind', 'pr', 'at', 'author', 'url', 'detail', 'count', 'fu', 'overdue'];

export function encodeState(items, pending = []) {
  const rows = items.map((i) => [i.key, i.kind, i.pr, i.at, i.author || '', i.url || '', (i.detail || '').slice(0, 120),
    i.count || 0, i.followUp ? `${i.followUp.state}:${i.followUp.by}` : '', i.overdue ? 1 : 0]);
  return deflateRawSync(Buffer.from(JSON.stringify({ i: rows, p: pending }))).toString('base64');
}

/** Tracked items plus PR numbers a budget-limited run left unaudited. */
export function decodeState(body) {
  const m = String(body || '').match(STATE_RE);
  if (!m) return { items: [], pending: [] };
  const data = JSON.parse(inflateRawSync(Buffer.from(m[1], 'base64')).toString());
  const items = (data.i || []).map((row) => {
    const o = Object.fromEntries(FIELDS.map((f, k) => [f, row[k]]));
    const [state, by] = String(o.fu || '').split(':');
    return { key: o.key, kind: o.kind, pr: o.pr, at: o.at, author: o.author, url: o.url, detail: o.detail, count: o.count,
      followUp: state ? { state, by: Number(by) } : null, overdue: Boolean(o.overdue) };
  });
  return { items, pending: (data.p || []).map(Number) };
}

export function renderIssue(items, cfg, notes = [], pending = [], awaitingRedRefresh = new Set()) {
  const esc = (t, n = 90) => String(t || '').slice(0, n).replace(/\\/g, '\\\\').replace(/\|/g, '\\|').replace(/[\r\n]+/g, ' ');
  const prUrl = (n) => `https://github.com/${cfg.owner}/${cfg.repo}/pull/${n}`;
  const groups = new Map();
  for (const i of items) {
    if (!groups.has(i.pr)) groups.set(i.pr, []);
    groups.get(i.pr).push(i);
  }
  const lines = ['Maintained by `.github/workflows/pr-closeout-monitor.yml`. Clear an item with a merged follow-up PR that links it, a green re-run, or a trusted disposition reply.', ''];
  for (const n of notes) lines.push(`> ${n}`);
  if (notes.length) lines.push('');
  if (!items.length) lines.push(notes.length || pending.length ? 'No outstanding findings recorded; audit incomplete.' : 'All merged and closed PRs in scope are clear.');
  else {
    const overdue = items.filter((i) => i.overdue).length;
    lines.push(`**${items.length}** item(s) on **${groups.size}** PR(s); **${overdue}** overdue without follow-up.`, '',
      '| PR | Red checks | Late reviews | Follow-up |', '|---|---|---|---|');
    const rows = [...groups.entries()].sort((a, b) => b[0] - a[0]).map(([pr, list]) => {
      const red = list.find((i) => i.kind === 'red');
      const late = list.filter((i) => i.kind === 'late');
      const total = late.reduce((s, i) => s + (i.count || 1), 0);
      const links = late.slice(0, 3).map((i, k) => `[${k + 1}](${i.url})`).join(' ');
      const fu = [...new Set(list.filter((i) => i.followUp).map((i) => `#${i.followUp.by} ${i.followUp.state}`))].join(', ');
      return `| [#${pr}](${prUrl(pr)}) | ${red ? esc(red.detail, 160) : ''} | ${late.length ? `${total} (${esc(late[0].author, 30)}) ${links}${late.length > 3 ? ' â€¦' : ''}` : ''} | ${fu || (list.some((i) => i.overdue) ? '**none**' : awaitingRedRefresh.has(pr) ? 'check refresh pending' : 'in grace')} |`;
    });
    lines.push(...rows.slice(0, 250));
    if (rows.length > 250) lines.push('', `â€¦and ${rows.length - 250} more PRs (see the run summary).`);
  }
  if (pending.length) lines.push('', `${pending.length} PR(s) queued for the next run (budget or incomplete read).`);
  lines.push('', `<!-- closeout-state:v3:${encodeState(items, pending)} -->`);
  return lines.join('\n');
}

/** Merge re-evaluated PRs into the carried state; PRs not re-checked keep their items. */
export function mergeState(prior, fresh, checkedPrs) {
  const keep = prior.filter((i) => !checkedPrs.has(i.pr));
  return [...keep, ...fresh].sort((a, b) => b.pr - a.pr || String(a.at).localeCompare(String(b.at)));
}

export function referencedPrs(text, repoSlug = null) {
  const out = new Set();
  const s = String(text || '');
  for (const m of s.matchAll(/(?:^|[^\w/&])#(\d+)\b/g)) out.add(Number(m[1]));
  for (const m of s.matchAll(/(?:https?:\/\/github\.com\/([^/\s]+\/[^/\s]+))?\/pull\/(\d+)\b/gi)) {
    if (m[1] && repoSlug && m[1].toLowerCase() !== repoSlug.toLowerCase()) continue;
    out.add(Number(m[2]));
  }
  return out;
}

export function followUpTargetsForPr(pr, prior, cfg) {
  const repoSlug = cfg?.owner && cfg?.repo ? `${cfg.owner}/${cfg.repo}` : null;
  const refs = referencedPrs(`${pr.title || ''}\n${pr.body || ''}`, repoSlug);
  const out = new Set(pr.number === cfg?.prNumber ? refs : []);
  for (const item of prior || []) {
    if (item.followUp?.by === pr.number || (pr.merged && refs.has(item.pr))) out.add(item.pr);
  }
  out.delete(pr.number);
  return [...out];
}

// ---------- GitHub I/O ----------

let budget = Infinity;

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

async function graphql(query, variables) {
  const res = await api('/graphql', { method: 'POST', body: { query, variables } });
  if (res.errors) throw new Error(JSON.stringify(res.errors).slice(0, 300));
  if (res.data?.rateLimit) budget = res.data.rateLimit.remaining;
  return res.data;
}

const PR_QUERY = `query($owner:String!,$name:String!,$n:Int!,$after:String){rateLimit{remaining}
 repository(owner:$owner,name:$name){issueOrPullRequest(number:$n){__typename ... on PullRequest{
 id number title body url state merged mergedAt closedAt headRefOid baseRefName mergeCommit{oid}
 reviewThreads(first:100,after:$after){totalCount pageInfo{hasNextPage endCursor} nodes{id isResolved comments(first:100){pageInfo{hasNextPage}
  nodes{databaseId author{__typename login} authorAssociation body createdAt url pullRequestReview{databaseId submittedAt}}}}}
 reviews(last:100){pageInfo{hasPreviousPage startCursor} nodes{databaseId author{__typename login} authorAssociation state body submittedAt url}}
 comments(last:100){pageInfo{hasPreviousPage startCursor} nodes{databaseId url author{__typename login} authorAssociation body createdAt}}
 timelineItems(itemTypes:[CROSS_REFERENCED_EVENT],last:100){pageInfo{hasPreviousPage startCursor} nodes{... on CrossReferencedEvent{source{
  ... on PullRequest{number url title state merged mergedAt body baseRefName repository{nameWithOwner defaultBranchRef{name}}}}}}}}}}}`;


// Re-read the complete, lightweight ordered thread inventory after all PR detail pages.
const THREAD_INVENTORY_QUERY = `query($owner:String!,$name:String!,$n:Int!,$after:String){rateLimit{remaining}
 repository(owner:$owner,name:$name){issueOrPullRequest(number:$n){__typename ... on PullRequest{
 id number state merged mergedAt closedAt headRefOid baseRefName mergeCommit{oid}
 reviewThreads(first:100,after:$after){totalCount pageInfo{hasNextPage endCursor} nodes{id isResolved}}}}}}`;

function prIdentity(pr, n) {
  if (pr?.__typename !== 'PullRequest' || pr.number !== n || typeof pr.id !== 'string' || !pr.id
      || typeof pr.headRefOid !== 'string' || !pr.headRefOid
      || !['OPEN', 'CLOSED', 'MERGED'].includes(pr.state) || typeof pr.merged !== 'boolean'
      || typeof pr.baseRefName !== 'string' || !pr.baseRefName
      || ![pr.mergedAt, pr.closedAt].every((v) => v === null || typeof v === 'string')
      || !(pr.mergeCommit === null || (typeof pr.mergeCommit?.oid === 'string' && pr.mergeCommit.oid))) {
    throw new Error('incomplete PR identity; not evaluated, previous items kept');
  }
  return JSON.stringify([pr.id, pr.number, pr.headRefOid, pr.baseRefName, pr.state, pr.merged,
    pr.mergedAt, pr.closedAt, pr.mergeCommit?.oid ?? null]);
}

function readThreadPage(page, expectedIdentity, n, inventory) {
  if (prIdentity(page, n) !== expectedIdentity) {
    throw new Error('PR identity or state changed during review thread read; not evaluated, previous items kept');
  }
  const threads = page.reviewThreads;
  const info = threads?.pageInfo;
  if (!Number.isSafeInteger(threads?.totalCount) || threads.totalCount < 0
      || typeof info?.hasNextPage !== 'boolean' || !Array.isArray(threads.nodes)
      || (inventory.total !== null && threads.totalCount !== inventory.total)) {
    throw new Error('incomplete or changed review thread count; not evaluated, previous items kept');
  }
  inventory.total = threads.totalCount;
  for (const t of threads.nodes) {
    if (typeof t?.id !== 'string' || !t.id || typeof t.isResolved !== 'boolean' || inventory.ids.has(t.id)) {
      throw new Error('incomplete or duplicate review thread identity; not evaluated, previous items kept');
    }
    inventory.ids.add(t.id);
    inventory.order.push([t.id, t.isResolved]);
  }
  if (inventory.ids.size > inventory.total
      || (info.hasNextPage && (!threads.nodes.length || inventory.ids.size >= inventory.total))
      || (!info.hasNextPage && inventory.ids.size !== inventory.total)) {
    throw new Error('review thread count does not match pagination; not evaluated, previous items kept');
  }
  if (!info.hasNextPage) return null;
  const cursor = info.endCursor;
  if (typeof cursor !== 'string' || !cursor || inventory.cursors.has(cursor)) {
    throw new Error('incomplete review thread pagination; not evaluated, previous items kept');
  }
  inventory.cursors.add(cursor);
  return cursor;
}

const newThreadInventory = () => ({ total: null, ids: new Set(), order: [], cursors: new Set() });

// Older pages of the PR-level connections (each fetched only when a PR has over 100 entries).
const PAGE_FIELDS = {
  reviews: 'databaseId author{__typename login} authorAssociation state body submittedAt url',
  comments: 'databaseId url author{__typename login} authorAssociation body createdAt',
  timelineItems: '... on CrossReferencedEvent{source{... on PullRequest{number url title state merged mergedAt body baseRefName repository{nameWithOwner defaultBranchRef{name}}}}}',
};
const pageQuery = (conn) => `query($owner:String!,$name:String!,$n:Int!,$before:String){rateLimit{remaining}
 repository(owner:$owner,name:$name){pullRequest(number:$n){${conn}(last:100,before:$before${conn === 'timelineItems' ? ',itemTypes:[CROSS_REFERENCED_EVENT]' : ''}){
 pageInfo{hasPreviousPage startCursor} nodes{${PAGE_FIELDS[conn]}}}}}}`;

const CHECK_RUN_FIELDS = 'pageInfo{hasNextPage endCursor} nodes{databaseId name status conclusion startedAt detailsUrl}';
const COMMIT_QUERY = `query($owner:String!,$name:String!,$oid:GitObjectID!,$after:String){rateLimit{remaining}
 repository(owner:$owner,name:$name){object(oid:$oid){... on Commit{oid status{contexts{context state targetUrl createdAt}}
 checkSuites(first:50,after:$after){pageInfo{hasNextPage endCursor} nodes{id app{slug} workflowRun{event workflow{name}}
  checkRuns(first:50,filterBy:{checkType:ALL}){${CHECK_RUN_FIELDS}}}}}}}}`;
const RUNS_QUERY = `query($id:ID!,$after:String!){rateLimit{remaining} node(id:$id){... on CheckSuite{id commit{oid}
 checkRuns(first:100,after:$after,filterBy:{checkType:ALL}){${CHECK_RUN_FIELDS}}}}}`;

export async function fetchPr(cfg, n, warn, query = graphql) {
  let pr = null, after = null, expectedIdentity = null;
  const inventory = newThreadInventory();
  while (true) {
    const data = await query(PR_QUERY, { owner: cfg.owner, name: cfg.repo, n, after });
    const page = data?.repository?.issueOrPullRequest;
    if (page === null || page?.__typename === 'Issue') {
      if (!pr) return null;
      throw new Error('PR disappeared during review thread pagination; not evaluated, previous items kept');
    }
    if (!pr) expectedIdentity = prIdentity(page, n);
    after = readThreadPage(page, expectedIdentity, n, inventory);
    if (!pr) pr = page;
    else pr.reviewThreads.nodes.push(...page.reviewThreads.nodes);
    if (after === null) break;
  }
  if (pr.reviewThreads.nodes.some((t) => t.comments.pageInfo.hasNextPage)) throw new Error(`a review thread has over 100 comments; not evaluated, previous items kept`);
  for (const conn of Object.keys(PAGE_FIELDS)) {
    let info = pr[conn].pageInfo;
    for (let guard = 0; info.hasPreviousPage && guard < 20; guard += 1) {
      const page = (await query(pageQuery(conn), { owner: cfg.owner, name: cfg.repo, n, before: info.startCursor })).repository.pullRequest[conn];
      pr[conn].nodes.unshift(...page.nodes);
      info = page.pageInfo;
    }
    if (info.hasPreviousPage) throw new Error(`over 2,000 ${conn}; not evaluated, previous items kept`);
  }
  const finalInventory = newThreadInventory();
  do {
    const data = await query(THREAD_INVENTORY_QUERY, { owner: cfg.owner, name: cfg.repo, n, after });
    after = readThreadPage(data?.repository?.issueOrPullRequest, expectedIdentity, n, finalInventory);
  } while (after !== null);
  if (inventory.total !== finalInventory.total || JSON.stringify(inventory.order) !== JSON.stringify(finalInventory.order)) {
    throw new Error('review thread inventory changed during read; not evaluated, previous items kept');
  }
  return pr;
}

/** Every check suite on a commit; a truncated result is an error so prior items are kept and retried. */
export async function fetchCommit(cfg, oid, query = graphql) {
  let commit = null, after = null;
  const suiteCursors = new Set();
  while (true) {
    const page = (await query(COMMIT_QUERY, { owner: cfg.owner, name: cfg.repo, oid, after })).repository.object;
    if (page?.oid !== oid) throw new Error(`could not read check suites for ${oid}`);
    for (const suite of page.checkSuites.nodes) {
      const cursors = new Set();
      while (suite.checkRuns.pageInfo.hasNextPage) {
        const cursor = suite.checkRuns.pageInfo.endCursor;
        if (!cursor || cursors.has(cursor)) throw new Error(`incomplete check runs for suite ${suite.id}`);
        cursors.add(cursor);
        const next = (await query(RUNS_QUERY, { id: suite.id, after: cursor })).node;
        if (next?.id !== suite.id || next.commit?.oid !== oid) throw new Error(`check suite identity changed for ${oid}`);
        suite.checkRuns.nodes.push(...next.checkRuns.nodes);
        suite.checkRuns.pageInfo = next.checkRuns.pageInfo;
      }
    }
    if (!commit) commit = page;
    else commit.checkSuites.nodes.push(...page.checkSuites.nodes);
    if (!page.checkSuites.pageInfo.hasNextPage) return commit;
    after = page.checkSuites.pageInfo.endCursor;
    if (!after || suiteCursors.has(after)) throw new Error(`incomplete check suites for ${oid}`);
    suiteCursors.add(after);
  }
}

async function fetchChecks(cfg, pr) {
  const head = await fetchCommit(cfg, pr.headRefOid);
  const merge = pr.mergeCommit?.oid && pr.mergeCommit.oid !== pr.headRefOid ? await fetchCommit(cfg, pr.mergeCommit.oid) : head;
  return { head, merge };
}

async function closedPrsSince(cfg, sinceIso) {
  const out = [];
  for (let page = 1; page <= 50; page += 1) {
    const prs = await api(`/repos/${cfg.owner}/${cfg.repo}/pulls?state=closed&sort=updated&direction=desc&per_page=100&page=${page}`);
    out.push(...prs.filter((p) => p.updated_at >= sinceIso));
    if (prs.length < 100 || prs.at(-1).updated_at < sinceIso) break;
  }
  return out;
}

async function findIssue(cfg) {
  const issues = [];
  for (let page = 1; page <= 10; page += 1) {
    const batch = await api(`/repos/${cfg.owner}/${cfg.repo}/issues?labels=${LABEL}&state=all&per_page=100&page=${page}&sort=created&direction=asc`);
    issues.push(...batch.filter((i) => !i.pull_request));
    if (batch.length < 100) break;
  }
  return issues.find((i) => i.state === 'open') || issues.at(-1) || null;
}

async function main() {
  const cfg = config();
  const problems = [];
  const warn = (m) => { problems.push(m); console.log(`::warning::${m}`); };
  const issue = await findIssue(cfg);
  const { items: prior, pending: priorPending } = decodeState(issue?.body);

  let queue;
  // A missing GraphQL PR must never clear a known actual carried/pending or explicitly requested PR.
  const knownPrs = new Set([...prior.map((i) => i.pr), ...priorPending]);
  if (cfg.prNumber) { knownPrs.add(cfg.prNumber); queue = [cfg.prNumber]; }
  else {
    const since = new Date(Date.now() - cfg.lookbackHours * 3600e3).toISOString();
    const set = new Set((await closedPrsSince(cfg, since)).map((p) => p.number));
    for (const n of set) knownPrs.add(n);
    if (cfg.refreshCarried) for (const i of prior) set.add(i.pr);
    else for (const n of carriedRedRefreshPrs(prior)) set.add(n);
    // Resume PRs a budget-limited run left unaudited before new work.
    queue = [...new Set([...priorPending, ...set])];
  }
  const seen = new Set(queue);
  const checkSince = new Date(Date.now() - Math.max(cfg.lookbackHours, 48) * 3600e3).toISOString();
  console.log(`Auditing ${queue.length} closed PR(s); ${prior.length} carried item(s).`);

  const checked = new Set();
  // A PR/read result alone is not evidence of its current full check history.
  const refreshedCheckPrs = new Set();
  const fresh = [];
  let pending = [];
  for (let k = 0; k < queue.length; k += 1) {
    const n = queue[k];
    if (budget < BUDGET_FLOOR) {
      pending.push(...queue.slice(k));
      warn(`GraphQL budget low (${budget}); ${pending.length} PR(s) queued for the next run`);
      break;
    }
    try {
      const pr = await fetchPr(cfg, n, warn);
      if (!pr) {
        if (knownPrs.has(n)) throw new Error('could not read known carried, pending, closed or explicitly requested PR; previous findings kept');
        checked.add(n); continue;
      }
      if (pr.state === 'OPEN') { checked.add(n); continue; }
      for (const ref of followUpTargetsForPr(pr, prior, cfg)) {
        if (!seen.has(ref)) { seen.add(ref); queue.push(ref); }
      }
      const priorRed = prior.some((i) => i.pr === n && i.kind === 'red');
      // A PR carried over from an interrupted run keeps the full check audit it was queued for.
      const wantChecks = pr.merged && (pr.mergedAt >= checkSince || priorRed || cfg.refreshCarried
        || n === cfg.prNumber || priorPending.includes(n));
      const checks = wantChecks ? await fetchChecks(cfg, pr) : null;
      const items = evaluatePr(pr, cfg, checks);
      // Without a check fetch, a carried red item for this PR stays as it was.
      if (!checks) items.push(...prior.filter((i) => i.pr === n && i.kind === 'red'));
      fresh.push(...items);
      checked.add(n);
      if (checks) refreshedCheckPrs.add(n);
    } catch (err) {
      warn(`#${n}: ${err.message}`);
      pending.push(n); // retried first next run; its previous items are kept meanwhile
    }
  }

  const priorOverdue = new Set(prior.filter((i) => i.overdue).map((i) => i.key));
  // Keep the saved backlog that this run did not reach (e.g. a single-PR run).
  pending = [...new Set([...pending, ...priorPending.filter((n) => !checked.has(n))])];
  const items = markOverdue(mergeState(prior, fresh, checked), cfg, new Date(), refreshedCheckPrs);
  const awaitingRedRefresh = new Set(carriedRedRefreshPrs(items).filter((n) => !refreshedCheckPrs.has(n)));
  // Retry only PRs admitted to this run; a single-PR audit must not expand its own scope.
  pending = [...new Set([...pending, ...[...awaitingRedRefresh].filter((n) => seen.has(n))])];
  const newlyOverdue = items.filter((i) => i.overdue && !priorOverdue.has(i.key));
  const notes = problems.length ? [`Last run could not read everything (${problems.length} problem(s)); unread PRs keep their previous items.`] : [];
  if (items.some((i) => i.kind === 'red' && !refreshedCheckPrs.has(i.pr))) {
    notes.push('Carried red checks without a successful full current check read retain their previous overdue status; check refresh pending is unverified.');
  }
  const body = renderIssue(items, cfg, notes, pending, awaitingRedRefresh);

  for (const i of items) console.log(`${i.overdue ? '::error::' : ''}#${i.pr} ${i.kind}: ${i.detail} ${i.url || ''} follow-up=${i.followUp ? `#${i.followUp.by} ${i.followUp.state}` : 'none'}`);
  if (process.env.GITHUB_STEP_SUMMARY) appendFileSync(process.env.GITHUB_STEP_SUMMARY, `${body.replace(STATE_RE, '')}\n`);

  if (!cfg.dryRun) {
    const dirty = items.length > 0 || pending.length > 0 || problems.length > 0;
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

  console.log(`Outstanding ${items.length}; overdue ${items.filter((i) => i.overdue).length} (newly ${newlyOverdue.length}); read problems ${problems.length}.`);
  if (problems.length || (!cfg.dryRun && newlyOverdue.length)) process.exitCode = 1;
}

if (import.meta.url === `file://${process.argv[1]}`) {
  main().catch((err) => { console.error(err); process.exitCode = 1; });
}
