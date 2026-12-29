# Aria agent team: design

Date: 2026-12-22. Status: approved 2026-12-24. Nothing here is built yet. Build plan:
`docs/plans/2026-12-24-agent-team.md`.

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
Project manager -> Architect -> Backend dev -> Frontend dev -> QA + Reviewer
                                     ^               ^              |
                                     +--- fixes, at most 2 rounds --+
   |
Pull request -> GitHub checks pass -> Jira: Needs You
   |
Owner tests on a phone and merges -> Done
```

The project manager drops the steps a ticket doesn't need. A typo in a label skips the architect
and the backend developer.

QA and the reviewer both finish before anything goes back, so one fix round covers all of their
findings. A fix can go to a developer the project manager skipped. In later rounds, the reviewer
checks the earlier findings and the new changes only, so the list can't keep growing.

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
| Backend developer | Server code and app logic, with unit tests | Sonnet 5.6 | `backend/`, `Services/`, `Managers/`, `Models/`, `Tests/`, `docs/` |
| Frontend developer | Screens, with unit tests | Sonnet 5.6 | `Views/`, `App/`, `Resources/`, `Tests/`, `docs/` |
| QA tester | Writes UI tests that use the app like a person, then judges the results and screenshots | Sonnet 5.6 | `UITests/` |
| Code reviewer | Reads the full change and lists the problems that must be fixed | Opus 5.6 | Nothing |

The stronger model goes where a mistake costs the most: the design and the final review. The
scorecard below will show whether that split is right.

**No agent gets a shell.** Each one can only read, search and, if the table allows it, edit files.
The runner does everything else: builds, tests, git, GitHub and Jira. In July an agent with a shell
left its folder, edited the real repo and removed a read-only lock, and Claude Code's own
documentation says its shell rules are not a security boundary.

When a build or unit test fails, the runner gives the errors to the same developer, who gets up to
three tries per step. Each try is a new run, not a continued chat. A test that fails and then passes with no code change is
unreliable: the runner stops in Needs You and names it, instead of calling it a pass.

## Files

The code lives in this repo, because the team is part of the LLMOps method and uses its cost
tracking:

```
team/
  run.py            the runner: step order, limits, restarts
  agent.py          starts one agent and reads its answer
  aria.py           the only file that knows about Aria: clone, checks, tests, simulator
  tickets.py        the only file that knows about Jira
  team.toml         step order and limits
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
`tickets.py`, which has five functions: list the tickets in Ready, read one, move one, add a
comment, create a draft.

Each ticket gets a folder on the Mac, outside every repo:

```
~/aria-team/ARIA-4/
  repo/             a separate clone of Aria
  ticket.md  plan.md  design.md  backend.md  frontend.md  qa.md  review.md
  screenshots/
  state.json        finished steps, cost, fix rounds, comments the runner posted
```

The Jira address, the private test address and the simulator name are in `~/aria-team/settings.toml`,
because this repo is public. The clone is deleted when the ticket is Done; the reports stay.

### What agents hand over

Every agent returns the same short form, which Claude Code checks against a schema:

- **status**: done or blocked. Only the findings say whether something needs fixing
- **summary**: a few sentences for the next agent and for the Jira comment
- **details**: the design, test report or review
- **findings**: for each problem, the file, what is wrong, whether it blocks, and who should fix it

The project manager also returns the steps to run, the final "Done when" checks, and any follow-up
tickets to draft. The runner saves each form as a markdown file. The next agent gets those files and
the code, not the earlier chat, so each run stays small. QA and the reviewer also get the full change
as a diff file, since they can't run git.

Problems that don't block the ticket become drafts in Backlog, at most three per ticket, so they
aren't lost and don't make the ticket grow.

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
  team continues on the same branch, with two new fix rounds.
- To drop the work: close the pull request. The runner moves the ticket back to Backlog.

The runner notices a merged or closed pull request the next time it runs.

The runner uses the owner's Jira token, so its comments appear under the owner's name. That has two
effects:

- Jira can't tell the runner's comments from the owner's. The runner saves the ID of every comment it
  posts, and treats any other new comment as the owner's. Each of its comments starts with the
  agent's role, such as "QA:".
- Jira doesn't email people about their own changes by default. The owner turns on **You make changes
  to work items** in Jira's personal notification settings. The runner also shows a Mac notification.

A ticket can also point to an existing pull request in the owner's repo. The team then starts from
that branch, usually with only QA and review, and adds any fixes as new commits. It never
force-pushes. If someone else has added commits, it takes those in first.

## Starting and continuing a ticket

- **Newest code.** The runner merges the latest `main` into the branch before the first step and
  before each round of QA and review, never after, so QA always sees the code that gets pushed. If
  they conflict, it stops in Needs You.
- **A healthy start.** The runner runs the test suites before the first agent. If they already fail,
  it stops, so the team doesn't spend money on a problem the ticket didn't cause.
- **A ticket that comes back.** The runner first removes the private test address from the clone. If
  the owner changed other files there, it saves those changes to a patch file and says so.
- **Restarts.** The runner commits after each finished step. After a crash, it discards the
  unfinished step and repeats it. Before opening a pull request or posting a comment, it checks
  whether that already happened.
- **Failures.** Every agent and test run has a time limit. An agent run counts as failed if Claude
  Code reports an error, even when the same answer also says "success". A signed-out Claude reports
  exactly that.
- **Sleep.** The runner keeps the Mac awake while it works.

## Checks the runner makes

The agents' word is not enough. The runner checks these itself:

1. **Right folders.** After each agent, every changed file must be in that agent's folders, including
   files git normally ignores. This runs before any of the new code does.
2. **Protected files.** These can't be changed even inside an allowed folder: the Xcode project,
   `Info.plist` files, `.github/`, and in `backend/` the Docker, service, setup, update and
   requirements files. A ticket that needs one stops in Needs You.
3. **Nothing private.** The code, commit messages, pull request text and Jira comments must not
   contain the private test address, a key or a token. Aria's pull requests are public.
4. **Tests.** The full app and backend test suites pass on the final version of the code. If a fix
   changes the code, QA and review run again.
5. **Real use.** QA's UI tests pass in the simulator, and QA has looked at the screenshots.
6. **What was tested is what gets pushed.** The runner saves the ID of the tested commit, checks that
   the tests didn't change any tracked files, and pushes that commit with git hooks off. It refuses to push
   to `main`.
7. **GitHub's checks.** The ticket moves to Needs You only after they pass. A failure counts as a fix
   round.
8. **The owner's repos.** The normal Aria checkout is the same as before the run. If it changed, the
   runner stops and asks, because the owner may have been working in it.

### How QA uses the app

A headless agent can't tap the simulator. QA works in three moves:

1. It writes Apple UI tests that tap, type, send the app to the background and take screenshots.
2. The runner runs them.
3. QA reads the results and images, and decides whether the app is wrong or its own test is. It gets
   up to three tries to fix its own tests. An app problem goes to a developer.

**Music.** The runner copies sample songs into the simulator, using the sample-import folder Aria
already has.

**Server.** The tests never use the real one. The runner starts a small fake server on the Mac and
points the app at it with a launch setting Aria already reads. Real YouTube searches stay part of the
owner's phone test.

**Finding controls.** Aria's screens have no test IDs yet. Tests use visible text and accessibility
labels, and the frontend developer adds an ID to each new control.

**Updates.** For changes to saved data, QA can ask for an update test: start with an empty
simulator, install the current version, add songs and playlists, install the new version over it, and
check that everything survived.

This needs a UI test target, which Aria doesn't have. Adding it is a small pull request of its own.
It gets its own scheme, so the existing test command and GitHub's checks don't become slower. The UI
tests stay in Aria, and run on this Mac only.

The team has its own simulator, with parallel test copies turned off, because the copies would lose
the saved data an update test needs.

### Changes to the server

The app and the server update separately, and testers use the live one. So a changed app must still
work with the server that is live now, and a changed server must still work with the app testers have.
The reviewer checks this against the version that is really deployed, which can be older than `main`.
The owner notes that version in `settings.toml` after each deploy. If a ticket changes the server, the Needs You comment gives the deploy
command and says whether to deploy before or after the merge.

## Safety

- Agents have no shell, no web access, no connectors, and none of the owner's personal Claude
  settings or saved memory. The runner starts them with a clean environment, so a stray API key
  can't switch the billing.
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

An agent never gets a larger limit than what is left for the ticket. Moving a ticket back to Ready
after it reached the cost limit gives it another $15.

Expected cost per ticket at current list prices:

| Ticket | Estimate |
|---|---|
| Check an existing pull request (QA and review) | about $2.50 |
| Normal change, one developer, no fix rounds | about $5 |
| Large change, both developers, two fix rounds | about $12.50 |

These are estimates from assumed run lengths, not measurements. The first two tickets will replace
them with real numbers. The runs use the owner's Claude login. Claude Code's documentation doesn't
say clearly whether headless runs count against the plan's limits, so check the usage page after the
first run.

A cheaper option is Sonnet for every agent, at about $4 for a normal change. Try it once there
are enough results to compare.

Every run goes into the existing cost ledger with its ticket and role. Three details matter:

- The ledger's price table is missing the newest Claude models, so it logs them as $0. Fix the table
  first, and make the runner refuse a model that isn't in it.
- The ledger drops a record that has the same ID as an earlier one. Each try needs its own ID, or
  retries would vanish from the totals.
- The runner's limits and scorecard use the cost Claude Code reports. The ledger uses its own table,
  so its reprice command keeps working.

## Earning more autonomy

The runner keeps a scorecard with each ticket's cost, fix rounds, and whether the owner found a bug
the team missed. A ticket is **clean** when it is merged without being sent back after "ready for a phone test". If a
bug turns up after the merge, the new ticket names the old one, and the old one changes to a miss.
Answering a question doesn't count against a ticket.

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
3. **Can QA and review catch a bug?** The team checks good code, then the same code with a bug put
   in, for three bugs like ones Aria really had: the import fix removed, an Import button that does
   nothing, and an equalizer change that doesn't apply. The unit test for each bug is removed too,
   because it would give the answer away. The team must reject all three and approve the good code.
   These runs never touch Jira or GitHub.

## Build order

1. Prove the risky parts: folder limits, no personal settings or memory in agent runs, UI tests in
   the simulator with sample songs and a fake server, the update test, what Claude Code reports when a run reaches its
   cost limit, and the Jira token. The simulator parts worked in a trial on 2026-12-24.
2. Add the UI test target and its scheme to Aria.
3. Fix the ledger's price table.
4. Build the runner and its tests. It sets up its own Python environment, since this Mac has none
   that can run the backend tests.
5. Write the six agent files.
6. Run the three planted bugs.
7. Run ARIA-4 (import fix), then ARIA-5 (saved tracks), which needs the update test. ARIA-4 must be
   merged before any other ticket: without its fix, the sample songs vanish when the app starts.
8. Run one small new ticket through all six agents.

If step 1 shows that something can't work, this design changes before more is built.

At first the owner starts each run with one command. A timer that watches Ready can come after
step 8.

The owner does three things before step 1: sign in to `claude` in the terminal, create a Jira token
and save it in the Keychain, and turn on the Jira notification setting. The build plan will include
the exact steps.

## Not included

- Tickets running in parallel
- Automatic merging, TestFlight uploads or server deploys
- Agents that talk to each other
- A dashboard, since Jira shows progress and the ledger shows cost
