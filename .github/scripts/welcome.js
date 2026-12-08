function welcomeMessage(repository, isPullRequest) {
  const guide = `[CONTRIBUTING guide](https://github.com/${repository}/blob/main/CONTRIBUTING.md)`;
  return isPullRequest
    ? `Thanks for your first pull request to Wardrowbe! Please make sure you've read the ${guide}, especially the PR title format section. A maintainer will review this soon.`
    : `Thanks for opening your first issue in Wardrowbe! Please make sure you've checked the ${guide} and the deployment docs. A maintainer will take a look soon.`;
}

// actions/first-interaction greets anyone with no prior issues, so a maintainer with many PRs
// and no issues would be welcomed on every PR; this counts only items of the same kind.
async function welcomeIfFirst(
  { github, context, core },
  { number, author, isPullRequest },
) {
  const { owner, repo } = context.repo;
  const history = await github.paginate(github.rest.issues.listForRepo, {
    owner,
    repo,
    creator: author,
    state: "all",
    per_page: 100,
  });
  const earlier = history.filter(
    (item) =>
      item.number < number && Boolean(item.pull_request) === isPullRequest,
  );
  if (earlier.length > 0) {
    core.info(
      `#${number}: ${author} has ${earlier.length} earlier ${isPullRequest ? "PRs" : "issues"}, skipping.`,
    );
    return false;
  }

  const body = welcomeMessage(`${owner}/${repo}`, isPullRequest);
  const comments = await github.paginate(github.rest.issues.listComments, {
    owner,
    repo,
    issue_number: number,
    per_page: 100,
  });
  if (
    comments.some((comment) => comment.body && comment.body.trim() === body)
  ) {
    core.info(`#${number}: welcome comment already present, skipping.`);
    return false;
  }

  await github.rest.issues.createComment({
    owner,
    repo,
    issue_number: number,
    body,
  });
  core.info(`#${number}: welcomed ${author}.`);
  return true;
}

module.exports = welcomeIfFirst;
module.exports.welcomeMessage = welcomeMessage;
