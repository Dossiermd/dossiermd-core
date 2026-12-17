// Tests for the CLA check: node --test .github/scripts/cla.test.cjs
const test = require("node:test");
const assert = require("node:assert/strict");
const cla = require("./cla.cjs");

const alice = { id: 1, login: "alice", type: "User" };
const bob = { id: 2, login: "bob", type: "User" };
const maint = { id: 3, login: "maint", type: "User" };
const bot = { id: 9, login: "dependabot[bot]", type: "Bot" };
const commit = (author, name = "Someone") => ({ author, commit: { author: { name } } });

test("only the exact phrase signs, surrounding whitespace aside", () => {
  assert.equal(cla.isSigningComment(`  ${cla.SIGN_PHRASE}\n`), true);
  assert.equal(cla.isSigningComment(`${cla.SIGN_PHRASE} Thanks!`), false);
  assert.equal(cla.isSigningComment("I agree"), false);
  assert.equal(cla.isSigningComment(undefined), false);
});

test("the pull request author and each commit author are needed once; bots never", () => {
  const { people, unlinked } = cla.requiredSigners(alice, [commit(alice), commit(bob), commit(bob), commit(bot)]);
  assert.deepEqual(people.map((p) => p.login), ["alice", "bob"]);
  assert.deepEqual(unlinked, []);
});

test("the owners' coding agent account needs no signature, by id not login", () => {
  const agent = { id: 81847, login: "claude", type: "User" };
  const impostor = { id: 4, login: "claude-helper", type: "User" };
  const { people } = cla.requiredSigners(alice, [commit(agent), commit({ ...agent, login: "renamed" }), commit(impostor)]);
  assert.deepEqual(people.map((p) => p.login), ["alice", "claude-helper"]);
});

test("a commit with no linked account is listed by its author name", () => {
  const { unlinked } = cla.requiredSigners(alice, [commit(null, "Pat Example"), commit(null, "Pat Example")]);
  assert.deepEqual(unlinked, ["Pat Example"]);
});

test("a signature is kept once per user id", () => {
  let file = cla.addSignature(undefined, alice, 7, 70, "2026-12-13T00:00:00Z");
  file = cla.addSignature(file, { ...alice, login: "alice-renamed" }, 8, 80, "2026-12-14T00:00:00Z");
  assert.equal(file.signatures.length, 1);
  assert.equal(file.signatures[0].pull_request, 7);
  assert.equal(cla.signedIds(file).has(1), true);
});

test("the comment names who must sign and gives the phrase", () => {
  const body = cla.commentBody([bob], ["Pat Example"], "https://example.test/CLA.md");
  assert.ok(body.startsWith(cla.MARKER));
  assert.ok(body.includes(cla.SIGN_PHRASE));
  assert.ok(body.includes("- `@bob`"));
  assert.ok(!/(^|[^`])@bob/.test(body), "a login is never a live mention");
  assert.ok(body.includes("Pat Example"));
  assert.ok(cla.commentBody([], [], "u").includes("has signed"));
});

// A fake GitHub API holding one pull request, its comments, statuses and the signatures branch.
function fakeGithub({ prAuthor, commits, admins = [], writers = [], prState = "open", big = false, prCommits = commits.length, openPulls = [] }) {
  const state = { branch: null, comments: [], statuses: [], files: new Map() };
  const notFound = () => Object.assign(new Error("Not Found"), { status: 404 });
  const rest = {
    pulls: {
      get: async () => ({ data: { state: prState, user: prAuthor, commits: prCommits, head: { sha: "head1" }, base: { repo: { default_branch: "main" } } } }),
      listCommits: "listCommits",
      list: "list",
    },
    issues: {
      listComments: "listComments",
      createComment: async ({ body }) => { state.comments.push({ id: state.comments.length + 1, user: { login: "github-actions[bot]", type: "Bot" }, body }); },
      updateComment: async ({ comment_id, body }) => { state.comments.find((c) => c.id === comment_id).body = body; },
    },
    repos: {
      getContent: async ({ path, ref }) => {
        if (path === "CLA.md") {
          assert.equal(ref, "main");
          return { data: { encoding: "base64", content: "", sha: "cla-blob-1" } };
        }
        if (!state.files.has(path)) throw notFound();
        const content = state.files.get(path);
        // Past 1 MB GitHub sends no content, only the blob's SHA.
        if (big) return { data: { encoding: "none", content: "", sha: `sha-${content.length}` } };
        return { data: { encoding: "base64", content: Buffer.from(content).toString("base64"), sha: `sha-${content.length}` } };
      },
      createOrUpdateFileContents: async ({ path, content }) => { state.files.set(path, Buffer.from(content, "base64").toString("utf8")); },
      getCollaboratorPermissionLevel: async ({ username }) => ({
        data: { permission: admins.includes(username) ? "admin" : writers.includes(username) ? "write" : "read" },
      }),
      createCommitStatus: async (s) => { state.statuses.push(s); },
    },
    git: {
      getRef: async () => { if (!state.branch) throw notFound(); return { data: {} }; },
      createTree: async ({ tree }) => { state.files.set(tree[0].path, tree[0].content); return { data: { sha: "t" } }; },
      createCommit: async ({ parents }) => { assert.deepEqual(parents, []); return { data: { sha: "c" } }; },
      createRef: async ({ ref }) => { state.branch = ref; },
      getBlob: async ({ file_sha }) => {
        const content = state.files.get("signatures.json");
        assert.equal(file_sha, `sha-${content.length}`);
        return { data: { encoding: "base64", content: Buffer.from(content).toString("base64") } };
      },
    },
  };
  const github = {
    rest,
    paginate: async (method) => (method === "listCommits" ? commits : method === "list" ? openPulls : state.comments),
  };
  return { github, state };
}

const context = (eventName, payload) => ({ eventName, payload, repo: { owner: "o", repo: "r" } });
const core = { info: () => {} };

test("an unsigned contributor gets a failing status and one comment", async () => {
  const { github, state } = fakeGithub({ prAuthor: alice, commits: [commit(alice)] });
  await cla.run({ github, context: context("pull_request_target", { pull_request: { number: 5 } }), core });
  await cla.run({ github, context: context("pull_request_target", { pull_request: { number: 5 } }), core });
  assert.equal(state.statuses.at(-1).state, "failure");
  assert.equal(state.statuses.at(-1).sha, "head1");
  assert.equal(state.comments.length, 1);
});

test("signing records the id on a parentless branch and turns the status green", async () => {
  const { github, state } = fakeGithub({ prAuthor: alice, commits: [commit(alice)] });
  await cla.run({ github, context: context("pull_request_target", { pull_request: { number: 5 } }), core });
  const sign = { issue: { number: 5, pull_request: {} }, comment: { id: 77, body: cla.SIGN_PHRASE, user: alice } };
  await cla.run({ github, context: context("issue_comment", sign), core });
  assert.equal(state.branch, `refs/heads/${cla.SIGNATURES_BRANCH}`);
  const [signature] = JSON.parse(state.files.get("signatures.json")).signatures;
  assert.equal(signature.id, 1);
  // The exact CLA text agreed to: CLA.md's blob on the default branch.
  assert.equal(signature.cla_sha, "cla-blob-1");
  assert.equal(state.statuses.at(-1).state, "success");
  assert.ok(state.comments[0].body.includes("has signed"));
});

test("an admin and a bot need no signature, and a green PR gets no comment", async () => {
  const { github, state } = fakeGithub({ prAuthor: maint, commits: [commit(maint), commit(bot)], admins: ["maint"] });
  await cla.run({ github, context: context("pull_request_target", { pull_request: { number: 6 } }), core });
  assert.equal(state.statuses.at(-1).state, "success");
  assert.equal(state.comments.length, 0);
});

test("other comments, and comments on plain issues, do nothing", async () => {
  const { github, state } = fakeGithub({ prAuthor: alice, commits: [commit(alice)] });
  await cla.run({ github, context: context("issue_comment", { issue: { number: 5, pull_request: {} }, comment: { id: 1, body: "LGTM", user: bob } }), core });
  await cla.run({ github, context: context("issue_comment", { issue: { number: 4 }, comment: { id: 2, body: cla.SIGN_PHRASE, user: bob } }), core });
  assert.equal(state.statuses.length, 0);
  assert.equal(state.files.size, 0);
});

test("a commit author's name is shown as inline code, never a mention or a link", () => {
  assert.equal(cla.codeName("Pat Example"), "`Pat Example`");
  assert.equal(cla.codeName("@everyone [x](https://evil.example)"), "`@everyone [x](https://evil.example)`");
  assert.equal(cla.codeName("a`b`\n@c"), "`ab@c`");
  assert.equal(cla.codeName("``"), "`unknown author`");
  assert.equal(cla.codeName("x".repeat(300)).length, 102);
  const body = cla.commentBody([], ["@maint"], "u");
  assert.ok(body.includes("- `@maint`"));
  assert.ok(!/(^|[^`])@maint/.test(body));
});

test("only a person the pull request needs can sign on it", async () => {
  const { github, state } = fakeGithub({ prAuthor: alice, commits: [commit(alice)] });
  const sign = { issue: { number: 5, pull_request: {} }, comment: { id: 78, body: cla.SIGN_PHRASE, user: bob } };
  await cla.run({ github, context: context("issue_comment", sign), core });
  assert.equal(state.files.size, 0);
  assert.equal(state.statuses.length, 0);
});

test("a signature on a closed pull request is not recorded", async () => {
  const { github, state } = fakeGithub({ prAuthor: alice, commits: [commit(alice)], prState: "closed" });
  const sign = { issue: { number: 5, pull_request: {} }, comment: { id: 79, body: cla.SIGN_PHRASE, user: alice } };
  await cla.run({ github, context: context("issue_comment", sign), core });
  assert.equal(state.files.size, 0);
  assert.equal(state.statuses.length, 0);
});

test("maySign needs an open pull request and a required signer", () => {
  assert.equal(cla.maySign({ state: "open" }, [alice], alice), true);
  assert.equal(cla.maySign({ state: "open" }, [alice], bob), false);
  assert.equal(cla.maySign({ state: "closed" }, [alice], alice), false);
  assert.equal(cla.maySign({ state: "open" }, [alice], undefined), false);
});

test("write or maintain access alone does not exempt anyone", async () => {
  const { github, state } = fakeGithub({ prAuthor: maint, commits: [commit(maint)], writers: ["maint"] });
  await cla.run({ github, context: context("pull_request_target", { pull_request: { number: 6 } }), core });
  assert.equal(state.statuses.at(-1).state, "failure");
});

test("signatures past the contents API's 1 MB limit are read through the blob", async () => {
  const { github, state } = fakeGithub({ prAuthor: alice, commits: [commit(alice)], big: true });
  state.files.set("signatures.json", JSON.stringify({ signatures: [{ id: 1, login: "alice" }] }));
  await cla.run({ github, context: context("pull_request_target", { pull_request: { number: 5 } }), core });
  assert.equal(state.statuses.at(-1).state, "success");
});

test("a pull request with more commits than GitHub lists fails without a comment", async () => {
  const { github, state } = fakeGithub({ prAuthor: maint, commits: [commit(maint)], admins: ["maint"], prCommits: 251 });
  await cla.run({ github, context: context("pull_request_target", { pull_request: { number: 6 } }), core });
  assert.equal(state.statuses.at(-1).state, "failure");
  assert.match(state.statuses.at(-1).description, /Too many commits/);
  assert.equal(state.comments.length, 0);
});

test("a failure is not written over a head commit another open pull request shares", async () => {
  const openPulls = [{ number: 5, head: { sha: "head1" } }, { number: 7, head: { sha: "head1" } }];
  const { github, state } = fakeGithub({ prAuthor: bob, commits: [commit(alice)], openPulls });
  await cla.run({ github, context: context("pull_request_target", { pull_request: { number: 7 } }), core });
  assert.equal(state.statuses.length, 0);
  assert.equal(state.comments.length, 1, "the unsigned author is still told");
});
