// The CLA check for pull requests (.github/workflows/cla.yml), run by actions/github-script.
//
// Every author of a pull request's commits, and the pull request's own author, must have signed
// CLA.md once, unless they administer the repository, are a bot or are the owners' coding agent
// account (AGENT_ACCOUNT_IDS). Write or maintain access alone exempts nobody: a contractor or
// community maintainer signs like anyone else. A person signs by commenting SIGN_PHRASE on any
// pull request; the signature is kept by GitHub user id in signatures.json on the
// SIGNATURES_BRANCH branch, so it holds for their later pull requests and survives a rename. Each signature records the git blob SHA of the CLA.md it agreed to. The result is the commit status "CLA" on the pull request's head commit,
// with one comment that lists who still has to sign.
//
// The workflow never checks out or runs a pull request's code: this file is read from the
// default branch.

const SIGN_PHRASE = "I have read the DossierMD CLA and I agree to it.";
const SIGNATURES_BRANCH = "cla-signatures";
const SIGNATURES_PATH = "signatures.json";
const STATUS_CONTEXT = "CLA";
const MARKER = "<!-- cla-check -->";
const CLA_PATH = "CLA.md";
// Only repository administrators (the project's owners) need no signature.
const EXEMPT_PERMISSIONS = new Set(["admin"]);

function isSigningComment(body) {
  return typeof body === "string" && body.trim() === SIGN_PHRASE;
}

function isBot(user) {
  return Boolean(user) && (user.type === "Bot" || /\[bot\]$/.test(user.login));
}

// The coding agent the owners work through commits under its own GitHub account (`claude`).
// Those commits are the owners' work, and an agent cannot sign an agreement, so the account
// needs no signature. Kept by user id, which survives a rename.
const AGENT_ACCOUNT_IDS = new Set([81847]);

function needsNoSignature(user) {
  return isBot(user) || AGENT_ACCOUNT_IDS.has(user.id);
}

// The people a pull request needs: its author and every commit author with a linked account,
// once each by user id. A commit whose author email is linked to no account is listed by name.
function requiredSigners(prAuthor, commits) {
  const people = new Map();
  const unlinked = new Set();
  for (const user of [prAuthor, ...commits.map((c) => c.author)]) {
    if (user && !needsNoSignature(user)) people.set(user.id, { id: user.id, login: user.login });
  }
  for (const c of commits) {
    if (!c.author) unlinked.add(c.commit?.author?.name || "unknown author");
  }
  return { people: [...people.values()], unlinked: [...unlinked].sort() };
}

function signedIds(file) {
  return new Set((file?.signatures ?? []).map((s) => s.id));
}

function addSignature(file, user, pullRequest, commentId, now, claSha) {
  const signatures = [...(file?.signatures ?? [])];
  if (!signatures.some((s) => s.id === user.id)) {
    signatures.push({
      id: user.id,
      login: user.login,
      pull_request: pullRequest,
      comment_id: commentId,
      signed_at: now,
      cla_sha: claSha,
    });
  }
  return { signatures };
}

// A commit author's name is whatever the commit says, so it goes into the comment as inline
// code: no @-mention, link or formatting. Backticks and line breaks are dropped so it cannot
// close the code span, and a long name is cut.
function codeName(name) {
  const plain = String(name).replace(/[`\r\n]/g, "").trim().slice(0, 100);
  return `\`${plain || "unknown author"}\``;
}

function commentBody(missing, unlinked, claUrl) {
  if (missing.length === 0 && unlinked.length === 0) {
    return `${MARKER}\nEveryone on this pull request has signed the [CLA](${claUrl}). Thank you.`;
  }
  const lines = [
    MARKER,
    `Thank you for your contribution. Before it can be merged, each person below must sign the [Contributor License Agreement](${claUrl}).`,
    "",
  ];
  if (missing.length > 0) {
    lines.push("To sign, read the CLA, then post this comment on this pull request:", "");
    lines.push("```", SIGN_PHRASE, "```", "");
    // In inline code: the comment never @-mentions (and so never notifies) anyone.
    lines.push("Still to sign:", ...missing.map((p) => `- ${codeName(`@${p.login}`)}`), "");
  }
  if (unlinked.length > 0) {
    lines.push(
      "These commit authors use an email address that is linked to no GitHub account. Add the address to the account, or amend the commits, then push again:",
      ...unlinked.map((name) => `- ${codeName(name)}`),
      "",
    );
  }
  lines.push("You only sign once; later pull requests find your signature.");
  return lines.join("\n");
}

async function readSignatures(github, owner, repo) {
  try {
    const { data } = await github.rest.repos.getContent({
      owner, repo, path: SIGNATURES_PATH, ref: SIGNATURES_BRANCH,
    });
    // Past 1 MB the contents API answers without the content: read the blob itself (to 100 MB).
    const content = data.encoding === "base64" && data.content
      ? data.content
      : (await github.rest.git.getBlob({ owner, repo, file_sha: data.sha })).data.content;
    return { file: JSON.parse(Buffer.from(content, "base64").toString("utf8")), sha: data.sha };
  } catch (error) {
    if (error.status === 404) return { file: { signatures: [] }, sha: undefined };
    throw error;
  }
}

// The branch holds only signatures.json: it starts as a commit with no parent.
async function ensureBranch(github, owner, repo) {
  try {
    await github.rest.git.getRef({ owner, repo, ref: `heads/${SIGNATURES_BRANCH}` });
    return;
  } catch (error) {
    if (error.status !== 404) throw error;
  }
  const content = JSON.stringify({ signatures: [] }, null, 2) + "\n";
  const { data: tree } = await github.rest.git.createTree({
    owner, repo, tree: [{ path: SIGNATURES_PATH, mode: "100644", type: "blob", content }],
  });
  const { data: commit } = await github.rest.git.createCommit({
    owner, repo, message: "Start the CLA signatures", tree: tree.sha, parents: [],
  });
  await github.rest.git.createRef({ owner, repo, ref: `refs/heads/${SIGNATURES_BRANCH}`, sha: commit.sha });
}

// The git blob SHA of CLA.md on the default branch: the exact text a person signs.
async function claBlobSha(github, owner, repo, ref) {
  const { data } = await github.rest.repos.getContent({ owner, repo, path: CLA_PATH, ref });
  return data.sha;
}

async function recordSignature(github, owner, repo, user, pullRequest, commentId, claSha) {
  await ensureBranch(github, owner, repo);
  for (let attempt = 0; attempt < 3; attempt += 1) {
    const { file, sha } = await readSignatures(github, owner, repo);
    if (signedIds(file).has(user.id)) return;
    const next = addSignature(file, user, pullRequest, commentId, new Date().toISOString(), claSha);
    try {
      await github.rest.repos.createOrUpdateFileContents({
        owner, repo, path: SIGNATURES_PATH, branch: SIGNATURES_BRANCH, sha,
        message: `CLA signed by ${user.login} (pull request ${pullRequest})`,
        content: Buffer.from(JSON.stringify(next, null, 2) + "\n").toString("base64"),
      });
      return;
    } catch (error) {
      if (error.status !== 409 && error.status !== 422) throw error;
    }
  }
  throw new Error("could not record the signature after three attempts");
}

// A signing comment counts only on an open pull request, from a person that pull request
// needs: anyone else commenting the phrase (on a closed pull request, or on someone else's)
// records nothing.
function maySign(pr, people, commenter) {
  return pr.state === "open" && people.some((p) => p.id === commenter?.id);
}

async function isExempt(github, owner, repo, login) {
  try {
    const { data } = await github.rest.repos.getCollaboratorPermissionLevel({ owner, repo, username: login });
    return EXEMPT_PERMISSIONS.has(data.permission);
  } catch (error) {
    if (error.status === 404) return false;
    throw error;
  }
}

async function upsertComment(github, owner, repo, number, body, create) {
  const comments = await github.paginate(github.rest.issues.listComments, {
    owner, repo, issue_number: number, per_page: 100,
  });
  const mine = comments.find((c) => isBot(c.user) && c.body?.startsWith(MARKER));
  if (mine) {
    if (mine.body !== body) await github.rest.issues.updateComment({ owner, repo, comment_id: mine.id, body });
  } else if (create) {
    await github.rest.issues.createComment({ owner, repo, issue_number: number, body });
  }
}

async function sharesHead(github, owner, repo, pr, number) {
  const open = await github.paginate(github.rest.pulls.list, { owner, repo, state: "open", per_page: 100 });
  return open.some((other) => other.number !== number && other.head?.sha === pr.head.sha);
}

async function run({ github, context, core }) {
  const { owner, repo } = context.repo;
  const payload = context.payload;
  let number;
  const signing = context.eventName === "issue_comment";
  if (context.eventName === "pull_request_target") {
    number = payload.pull_request.number;
  } else if (signing && payload.issue?.pull_request) {
    number = payload.issue.number;
    if (!isSigningComment(payload.comment.body)) return;
    if (isBot(payload.comment.user)) return;
  } else {
    return;
  }

  const { data: pr } = await github.rest.pulls.get({ owner, repo, pull_number: number });
  const commits = await github.paginate(github.rest.pulls.listCommits, {
    owner, repo, pull_number: number, per_page: 100,
  });
  const { people, unlinked } = requiredSigners(pr.user, commits);
  if (signing) {
    if (!maySign(pr, people, payload.comment.user)) return;
    const claSha = await claBlobSha(github, owner, repo, pr.base.repo.default_branch);
    await recordSignature(github, owner, repo, payload.comment.user, number, payload.comment.id, claSha);
  }
  const { file } = await readSignatures(github, owner, repo);
  const signed = signedIds(file);
  const missing = [];
  for (const person of people) {
    if (signed.has(person.id)) continue;
    if (await isExempt(github, owner, repo, person.login)) continue;
    missing.push(person);
  }

  const claUrl = `https://github.com/${owner}/${repo}/blob/${pr.base.repo.default_branch}/CLA.md`;
  // GitHub lists at most 250 commits of a pull request, however it is paged. Authors past that
  // would go unchecked, so such a pull request fails until it is squashed or split.
  const tooMany = pr.commits > commits.length;
  const ok = !tooMany && missing.length === 0 && unlinked.length === 0;
  // The status belongs to the commit, not the pull request. Another open pull request with the
  // same head commit (someone can open one from a fork of a contributor's branch) must not turn
  // that contributor's green check red, so a failure is not written over a shared head commit.
  const shared = !ok && (await sharesHead(github, owner, repo, pr, number));
  if (!shared) {
    await github.rest.repos.createCommitStatus({
      owner, repo, sha: pr.head.sha, context: STATUS_CONTEXT, target_url: claUrl,
      state: ok ? "success" : "failure",
      description: ok
        ? "Everyone has signed the CLA"
        : tooMany
          ? "Too many commits to check; squash or split the pull request"
          : "The CLA is not yet signed by everyone",
    });
  }
  if (tooMany) {
    core.info(`CLA: ${pr.commits} commits, only ${commits.length} readable`);
    return;
  }
  await upsertComment(github, owner, repo, number, commentBody(missing, unlinked, claUrl), !ok);
  if (!ok) core.info(`CLA missing: ${missing.map((p) => p.login).concat(unlinked).join(", ")}`);
}

module.exports = {
  SIGN_PHRASE,
  SIGNATURES_BRANCH,
  MARKER,
  isSigningComment,
  isBot,
  requiredSigners,
  signedIds,
  addSignature,
  codeName,
  commentBody,
  maySign,
  run,
};
