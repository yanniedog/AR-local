import assert from 'node:assert/strict';
import { readReviewActivity } from './lib/pr-review-activity.mjs';

const connection = (nodes, cursor) => ({
  nodes, pageInfo: { hasNextPage: Boolean(cursor), endCursor: cursor || null },
});
const secondComment = { id: 'comment2', reactions: connection([], 'reaction-cursor') };
const pr = {
  id: 'pull', reactions: connection([], 'pull-cursor'),
  comments: connection([{ id: 'comment1', reactions: connection([]) }], 'comment-cursor'),
};
const reaction = { user: { login: 'reviewer' }, content: 'THUMBS_UP', createdAt: '2026-01-01T00:00:00Z' };
const pages = new Map([
  ['pull:comment-cursor', { comments: connection([secondComment]) }],
  ['pull:pull-cursor', { reactions: connection([reaction]) }],
  ['comment2:reaction-cursor', { reactions: connection([reaction]) }],
]);
const result = readReviewActivity('owner', 'repo', 1, (document, variables) => {
  if (!variables.id) {
    assert.match(document, /content:THUMBS_UP/);
    return { repository: { pullRequest: pr } };
  }
  const key = variables.id + ':' + variables.cursor;
  assert.ok(pages.has(key));
  const node = pages.get(key);
  pages.delete(key);
  return { node };
});
assert.equal(pages.size, 0);
assert.deepEqual(result.reactions.nodes, [reaction]);
assert.deepEqual(result.comments.nodes[1].reactions.nodes, [reaction]);
