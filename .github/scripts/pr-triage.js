const welcomeIfFirst = require("./welcome.js");

const RECENT_DAYS = 14;

module.exports = async ({ github, context, core }) => {
  const { owner, repo } = context.repo;
  const since = Date.now() - RECENT_DAYS * 24 * 60 * 60 * 1000;
  const pulls = await github.paginate(github.rest.pulls.list, {
    owner,
    repo,
    state: "open",
    per_page: 100,
  });

  for (const pull of pulls) {
    const author = pull.user.login;
    if (
      pull.user.type === "Bot" ||
      author === owner ||
      Date.parse(pull.created_at) < since
    ) {
      continue;
    }
    if (pull.assignees.length === 0) {
      await github.rest.issues.addAssignees({
        owner,
        repo,
        issue_number: pull.number,
        assignees: [owner],
      });
      core.info(`#${pull.number}: assigned ${owner}.`);
    }
    await welcomeIfFirst(
      { github, context, core },
      { number: pull.number, author, isPullRequest: true },
    );
  }

  const recentlyUpdated = pulls.filter(
    (pull) => Date.parse(pull.updated_at) >= since,
  );
  core.info(
    `Labelling ${recentlyUpdated.length} PRs updated in the last ${RECENT_DAYS} days.`,
  );
  core.setOutput(
    "numbers",
    recentlyUpdated.map((pull) => pull.number).join("\n"),
  );
};
