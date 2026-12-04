import { execFileSync } from 'node:child_process';

const pageInfo = 'pageInfo { hasNextPage endCursor }';
const reactions = (after = '') => `reactions(first:100, content:THUMBS_UP ${after}) {
  ${pageInfo} nodes { user { login } content createdAt }
}`;
const comments = (after = '') => `comments(first:100 ${after}) {
  ${pageInfo} nodes { id author { login } body createdAt ${reactions()} }
}`;
const firstPage = `query($owner:String!, $name:String!, $num:Int!) {
  repository(owner:$owner, name:$name) { pullRequest(number:$num) {
    id createdAt headRefOid ${reactions()} ${comments()}
    reviews(last:30) { nodes { author { login } body submittedAt } }
    reviewThreads(last:100) { nodes { comments(last:10) { nodes { author { login } body createdAt } } } }
  } }
}`;

function graphql(document, variables) {
  const response = JSON.parse(execFileSync('gh', ['api', 'graphql', '--input', '-'], {
    input: JSON.stringify({ query: document, variables }), encoding: 'utf8', maxBuffer: 32 * 1024 * 1024,
  }));
  if (response.errors?.length) throw new Error(response.errors[0].message);
  return response.data;
}

export function readReviewActivity(owner, name, number, query = graphql) {
  const pr = query(firstPage, { owner, name, num: number })?.repository?.pullRequest;
  if (!pr) throw new Error('GraphQL: pull request not found');

  function readRemaining(parent, key, type, selection) {
    const connection = parent[key];
    let page = connection;
    const visited = new Set();
    while (page.pageInfo.hasNextPage) {
      const cursor = page.pageInfo.endCursor;
      if (!cursor || visited.has(cursor)) throw new Error(`Invalid ${key} pagination cursor`);
      visited.add(cursor);
      const document = `query($id:ID!, $cursor:String!) {
        node(id:$id) { ... on ${type} { ${selection('after:$cursor')} } }
      }`;
      page = query(document, { id: parent.id, cursor })?.node?.[key];
      if (!Array.isArray(page?.nodes)) throw new Error(`Missing ${key} page`);
      connection.nodes.push(...page.nodes);
    }
    connection.pageInfo = page.pageInfo;
  }

  readRemaining(pr, 'comments', 'PullRequest', comments);
  for (const node of [pr, ...pr.comments.nodes]) {
    readRemaining(node, 'reactions', 'Reactable', reactions);
  }
  return pr;
}
