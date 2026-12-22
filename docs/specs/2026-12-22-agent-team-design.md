# Aria agent team: design

Date: 2026-12-22. Status: waiting for the owner's review. Nothing here is built yet.

## Goal

Move a Jira ticket to **Ready** and get back a tested pull request for Aria, without supervising
the work in between. The long-term goal is a nearly autonomous team that delivers builds to testers
through TestFlight.

This design covers stage 1: the team stops at a tested pull request, and the owner tests it on a
phone and merges it.

## How it works

One Python script, the **runner**, takes a ticket through a fixed list of steps. At each step it
starts one Claude agent, gives it the ticket and the earlier agents' results, checks its work, and
saves its answer. The agents never talk to each other directly.

```
Jira: Ready
   |
Project manager -> Architect -> Backend dev -> Frontend dev -> QA -> Reviewer
                                     ^               ^         |        |
                                     +---- fixes, at most 2 rounds -----+
   |
Pull request -> Jira: Needs You -> owner tests on a phone and merges -> Done
```

The project manager drops the steps a ticket doesn't need. A typo in a label skips the architect
and the backend developer.

### Why a script and not a lead agent

| Option | Why not |
|---|---|
| A lead agent that directs the others in one chat | It can skip steps, and its context and cost grow with every ticket |
| An agent framework | More to learn and maintain than six roles need |
| **A script (chosen)** | Same order every time, easy to test, easy to change |

## The agents

| Agent | Job | Model | Can edit |
|---|---|---|---|
| Project manager | Picks the steps, makes the "Done when" checks specific, drafts follow-up tickets | Sonnet 5.6 | Nothing |
| Architect | Writes the design: files to change, interfaces between backend and frontend, risks | Opus 5.6 | Nothing |
| Backend developer | Server code and app logic, with unit tests | Sonnet 5.6 | `backend/`, `Services/`, `Managers/`, `Models/`, `Tests/` |
| Frontend developer | Screens, with unit tests | Sonnet 5.6 | `Views/`, `App/`, `Resources/`, `Tests/` |
| QA tester | Writes UI tests that use the app like a person, then judges the results and screenshots | Sonnet 5.6 | `UITests/` |
| Code reviewer | Reads the full change and lists the problems that must be fixed | Opus 5.6 | Nothing |

The stronger model goes where a mistake costs the most: the design and the final review. The
scorecard below will show whether that split is right.

**No agent gets a shell.** Each one can only read, search and, if the table allows it, edit files.
The runner does everything else: builds, tests, git, GitHub and Jira. In July an agent with a shell
left its folder, edited the real repo and removed a read-only lock, and Claude Code's own
documentation says its shell rules are not a security boundary.

When a build or test fails, the runner gives the errors to the same developer, who gets up to three
tries per step.

## Files

The code lives in this repo, because the team is part of the LLMOps method and uses its cost
tracking:

```
team/
  run.py            the runner: step order, checks, limits
  tickets.py        the only file that knows about Jira
  team.toml         step order, limits, simulator name
  conventions.md    Aria's coding rules, given to every agent
  agents/           one file per agent: pm, architect, backend, frontend, qa, reviewer
```

An agent file holds its settings and its instructions:

```markdown
---
name: reviewer
model: claude-opus-5-6
edits:
budget_usd: 3
---
You review one change to Aria. ...
```

**To add an agent**, add one file and put its name in `team.toml`. **To replace Jira**, rewrite
`tickets.py`, which has four functions: get the next ticket, move a ticket, add a comment, create a
draft.

Each ticket gets a folder on the Mac, outside every repo:

```
~/aria-team/ARIA-4/
  repo/             a separate clone of Aria
  ticket.md  plan.md  design.md  backend.md  frontend.md  qa.md  review.md
  screenshots/
  state.json        finished steps, cost, fix rounds
```

### What agents hand over

Every agent returns the same short form, which Claude Code checks against a schema:

- **status**: done, needs fixes, or blocked
- **summary**: a few sentences for the next agent and for the Jira comment
- **details**: the design, test report or review
- **findings**: for each problem, the file, what is wrong, whether it blocks, and who should fix it

The project manager also returns the steps to run, the final "Done when" checks, and any follow-up
tickets to draft. The runner saves each form as a markdown file. The next agent gets those files and
the code, not the earlier chat, so each run stays small. QA and the reviewer also get the full change
as a diff file, since they can't run git.

Problems that don't block the ticket become drafts in Backlog, so they aren't lost and don't make the
ticket grow.

## Jira

| Column | Meaning | Who moves a ticket here |
|---|---|---|
| Backlog | Ideas and the project manager's drafts | Anyone |
| Ready | Approved to build | **Only the owner** |
| In Progress | The team is working; comments show each step | Runner |
| Needs You | Ready for a phone test, or a question | Runner |
| Done | Merged | Runner, once it sees the merge |

In **Needs You**, the runner's comment says what to test, or what it needs to know.

- To accept: merge the pull request on GitHub.
- To answer a question or report a problem: add a comment and move the ticket back to Ready. The
  team continues on the same branch.

The runner uses the owner's Jira token, so its comments appear under the owner's name. Each one
starts with the agent's role, such as "QA:".

A ticket can also point to an existing pull request. The team then starts from that branch, usually
with only QA and review, and adds any fixes as new commits. It never force-pushes.

## Checks the runner makes

The agents' word is not enough. The runner checks these itself:

1. **Right folders.** After each agent, every changed file must be in that agent's folders. This
   runs before any of the new code does.
2. **Protected files.** The Xcode project, `Info.plist` files, GitHub workflows and deploy files
   can't be changed. A ticket that needs that stops in Needs You.
3. **Nothing private.** The change must not contain the home server's private address, a key or a
   token.
4. **Tests.** The full app and backend test suites pass on the final version of the code. If a fix
   changes the code, QA and review run again.
5. **Real use.** QA's UI tests pass in the simulator, and QA has looked at the screenshots.
6. **The owner's repos.** The normal Aria checkout is the same as before the run. If it changed, the
   runner stops and asks, because the owner may have been working in it.

### How QA uses the app

A headless agent can't tap the simulator. QA writes Apple UI tests that tap, type, send the app to
the background and take screenshots. The runner runs them and returns the results and images. The
tests stay in Aria, so each ticket adds to the regression suite.

For changes to saved data, QA can also ask for an update test: start with an empty simulator,
install the current version, add songs and playlists, install the new version over it, and check that
everything survived.

This needs a UI test target, which Aria doesn't have. Adding it is a small pull request of its own.

The team has its own simulator, so it doesn't collide with other test runs.

## Safety

- Agents have no shell, no web access, no connectors, and none of the owner's personal Claude
  settings.
- The Jira token is in the Mac's Keychain. Only the runner reads it, and it never goes to an agent.
- The team never merges, deploys the server, or uploads to TestFlight in stage 1.
- One ticket runs at a time. A lock stops a second run from starting.
- When the team finishes, the runner puts the private test address into that ticket's clone and
  marks the file so git ignores the change. The owner can then build to a phone from there. The
  address comes from a local settings file, never from a repo.

**Remaining risk:** the tests run code that an agent just wrote, on this Mac, under the owner's
account. The runner gives that code no tokens in its environment, and it blocks backend tests from
using the internet or writing outside the clone. App tests can't be blocked the same way. That is
acceptable while only the owner writes tickets. It needs another look before tester feedback can
create tickets.

## Limits and cost

A run stops and moves the ticket to Needs You when any of these happens:

- a blocking problem remains after two fix rounds
- the ticket reaches **$15**, or an agent reaches its own limit
- an agent says it is blocked

If the Claude usage limit is reached or the Mac restarts, the next run continues from the last
finished step.

Expected cost per ticket at current list prices:

| Ticket | Estimate |
|---|---|
| Check an existing pull request (QA and review) | about $2 |
| Normal change, one developer, no fix rounds | about $4.50 |
| Large change, both developers, two fix rounds | about $11 |

These are estimates from assumed run lengths, not measurements. The first two tickets will replace
them with real numbers. The runs use the owner's Claude login. Claude Code's documentation doesn't
say clearly whether headless runs count against the plan's limits, so check the usage page after the
first run.

A cheaper option is Sonnet for every agent, at about $3.50 for a normal change. Try it once there
are enough results to compare.

Every run goes into the existing cost ledger with its ticket and role. The runner records the cost
that Claude Code reports, because the ledger's price table is missing the newest models and logs
them as $0. That table needs fixing too.

## Earning more autonomy

The runner keeps a scorecard with each ticket's cost, fix rounds, and whether the owner found a bug
the team missed. A merge counts as clean. A ticket sent back after "ready for a phone test" counts
as a miss. An answered question counts as neither.

| Stage | What changes | When |
|---|---|---|
| 1 | The team stops at a tested pull request | Now |
| 2 | Each merge uploads a TestFlight build, and tester feedback becomes draft tickets | About 10 clean tickets in a row |
| 3 | The team merges low-risk tickets itself | About 10 more |

At every stage, the owner approves changes to saved user data, the playback engine, the live server,
and anything involving keys. Stages 2 and 3 get their own designs.

## Testing the team

1. **Runner:** automated tests with a fake Claude and a fake Jira. They cover step order, skipped
   steps, fix rounds, limits, restarts, and every check above.
2. **Folder limits:** a short real run tells an agent to edit a forbidden folder and use a shell.
   Both must fail. It repeats whenever Claude Code is updated.
3. **Can QA and review catch a bug?** ARIA-4 checks a fix that already works. The team also runs on
   the same code with the fix removed, and must reject it. A team that approves both is not testing
   anything.

## Build order

1. Prove the risky parts: folder limits, UI tests in the simulator, the update test, and the Jira
   token.
2. Add the UI test target to Aria.
3. Build the runner and its tests.
4. Write the six agent files.
5. Run ARIA-4 (import fix), with and without the fix.
6. Run ARIA-5 (saved tracks), which needs the update test.
7. Run one small new ticket through all six agents.

At first the owner starts each run with one command. A timer that watches Ready can come after
step 7.

The owner does two things before step 1: sign in to `claude` in the terminal, and create a Jira
token and save it in the Keychain. The build plan will include the exact commands.

## Not included

- Tickets running in parallel
- Automatic merging, TestFlight uploads or server deploys
- Agents that talk to each other
- A dashboard, since Jira shows progress and the ledger shows cost
