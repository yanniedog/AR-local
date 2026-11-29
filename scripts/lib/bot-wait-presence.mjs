import { spawnSync } from 'node:child_process';
import {
  allKnownBotLogins,
  formatRequiredKeys,
  missingRequiredKeys,
  resolveRequiredKeys,
} from './bot-wait-config.mjs';
import { gitRepoRoot, readBotWaitStateFile } from './bot-wait-state.mjs';

export function readBotWaitState(prNumber, cwd) {
  return readBotWaitStateFile(prNumber, cwd || gitRepoRoot());
}

/** Resolve anchor ISO; fall back to fallbackIso when anchor is missing/invalid. */
export function resolveAnchorIso(anchorIso, fallbackIso) {
  const ms = new Date(anchorIso).getTime();
  if (Number.isFinite(ms)) return new Date(ms).toISOString();
  const fbMs = new Date(fallbackIso).getTime();
  if (Number.isFinite(fbMs)) return new Date(fbMs).toISOString();
  throw new Error(`Invalid anchor time: ${anchorIso ?? '(none)'}`);
}

const COMMENTS_QUERY =
  'query($owner:String!,$name:String!,$num:Int!){repository(owner:$owner,name:$name){pullRequest(number:$num){createdAt reactions(last:100){nodes{user{login}content createdAt}}comments(last:100){nodes{author{login}body createdAt reactions(last:100){nodes{user{login}content createdAt}}}}reviews(last:30){nodes{author{login}body submittedAt}}reviewThreads(last:100){nodes{comments(last:10){nodes{author{login}body createdAt}}}}}}}';

const GEMINI_ACTION_MARKER = '<!-- gemini-code-review -->';

export function normalizeBotEventLogin(login, body) {
  if (
    ['github-actions', 'github-actions[bot]'].includes(String(login || '').toLowerCase()) &&
    String(body || '').trimStart().startsWith(GEMINI_ACTION_MARKER)
  ) {
    return 'google-github-actions-bot[bot]';
  }
  return login;
}

function ghGraphql(owner, name, prNumber) {
  const r = spawnSync(
    'gh',
    [
      'api',
      'graphql',
      '-f',
      `query=${COMMENTS_QUERY}`,
      '-F',
      `owner=${owner}`,
      '-F',
      `name=${name}`,
      '-F',
      `num=${prNumber}`,
    ],
    { encoding: 'utf8' },
  );
  if (r.status !== 0) {
    throw new Error((r.stderr || r.stdout || 'gh api graphql failed').trim());
  }
  try {
    return JSON.parse(r.stdout || '{}');
  } catch (e) {
    throw new Error(`Invalid JSON from gh api graphql: ${e.message}`);
  }
}

export function collectBotEvents(prPayload, knownBots, anchorIso, fallbackIso) {
  const anchorMs = new Date(resolveAnchorIso(anchorIso, fallbackIso)).getTime();
  const events = [];
  // A thumbs-up is how some bots report a review with no findings; wait_for_bots.mjs
  // already accepts it, so the shared presence gate must count it too.
  const pushReactions = (reactions) => {
    for (const r of reactions?.nodes || []) {
      if (r.content === 'THUMBS_UP' && r.user?.login && r.createdAt) {
        events.push({ login: normalizeBotEventLogin(r.user.login, ''), at: r.createdAt });
      }
    }
  };
  for (const c of prPayload.comments?.nodes || []) {
    if (c.author?.login && c.createdAt) {
      events.push({ login: normalizeBotEventLogin(c.author.login, c.body), at: c.createdAt });
    }
    pushReactions(c.reactions);
  }
  pushReactions(prPayload.reactions);
  for (const rev of prPayload.reviews?.nodes || []) {
    if (rev.author?.login && rev.submittedAt) {
      events.push({ login: normalizeBotEventLogin(rev.author.login, rev.body), at: rev.submittedAt });
    }
  }
  for (const t of prPayload.reviewThreads?.nodes || []) {
    for (const c of t.comments?.nodes || []) {
      if (c.author?.login && c.createdAt) {
        events.push({ login: normalizeBotEventLogin(c.author.login, c.body), at: c.createdAt });
      }
    }
  }
  events.sort((a, b) => new Date(a.at) - new Date(b.at));
  const filtered = events.filter(
    (e) => knownBots.has(e.login.toLowerCase()) && new Date(e.at).getTime() >= anchorMs,
  );
  filtered.sort((a, b) => new Date(a.at) - new Date(b.at));
  return filtered;
}

export function checkRequiredBotsOnPr(owner, name, prNumber, { requiredKeys, anchorIso, repoRoot } = {}) {
  const state = readBotWaitState(prNumber, repoRoot);
  const keys =
    Array.isArray(requiredKeys) ? requiredKeys : resolveRequiredKeys();
  if (!keys.length) return { requiredKeys: [], anchor: anchorIso || state?.anchor || null, missing: [], botsSeen: [], ok: true, detail: 'Reviewers are advisory' };
  const knownBots = allKnownBotLogins(keys);
  const data = ghGraphql(owner, name, prNumber);
  const pr = data?.data?.repository?.pullRequest;
  if (!pr) throw new Error('GraphQL: pull request not found');
  const anchor = resolveAnchorIso(anchorIso || state?.anchor, pr.createdAt);
  const events = collectBotEvents(pr, knownBots, anchor, pr.createdAt);
  const seenLogins = [...new Set(events.map((e) => e.login))];
  const missing = missingRequiredKeys(keys, seenLogins);
  return {
    requiredKeys: keys,
    anchor,
    missing,
    botsSeen: seenLogins,
    ok: missing.length === 0,
    detail: formatRequiredKeys(keys),
  };
}
