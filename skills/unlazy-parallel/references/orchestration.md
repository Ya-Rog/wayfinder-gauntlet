# Orchestrated mode: a rolling pool of fresh agents

Use this mode for tree depth 4+ or any build clearly beyond one sitting. The
core insight is unchanged: the stall-at-80-percent failure is an
end-of-long-context disease. The important correction is that independent
leaves must not wait for one another. The driver keeps every safe execution
slot occupied and verifies completed work as soon as it returns.

## Roles

- **Driver:** owns the plan, dependency graph, dispatch decisions and final
  claims. It does not implement ordinary leaves.
- **Leaf agent:** receives one contract slice, one owned path set and one gates
  file. It implements only that unit.
- **Verifier:** the driver or a fresh strong-model agent that re-runs the
  leaf's checks. A builder's own report is never proof.
- **Integrator:** applies verified commits in dependency order and runs branch
  gates. In a small run the driver may integrate; under Gauntlet this is a
  separate role.

## Before fan-out

1. Write `PLAN.md` from the template. Fix interfaces, naming, error behavior,
   file ownership and the dependency graph before dispatch.
2. Put the machine-readable queue between the `unlazy:queue` markers. Validate
   it:

   ```
   node <skill-dir>/scripts/plan-queue.mjs validate PLAN.md
   ```

3. Give every task exactly one gates file. Leaf gates contain only checks for
   that leaf. Whole-project checks belong to the nearest branch/root gates and
   run once after the required children are verified.
4. Identify foundation work: shared types, interfaces, migrations, design
   tokens or generated contracts. Foundation tasks run first only where later
   leaves truly depend on them. Do not serialize unrelated work behind a fake
   foundation.
5. Choose the highest useful cap the harness and repository can support. The
   cap is not a caution dial: ten independent leaves may use ten agents. It is
   bounded by available agent slots, integration capacity and actual path
   independence.

## Isolation and ownership

For a Git repository, use one branch and worktree per writing leaf by default.
The leaf returns a commit SHA; the integrator applies verified commits in
dependency order. Worktrees remove accidental cross-agent edits and preserve a
clean audit trail.

A shared working tree is acceptable only when the harness genuinely shares one
filesystem, every writing leaf owns disjoint paths, and no tool generates files
outside those paths. Read-only leaves may always run together.

No two independent tasks may own overlapping paths. Sequentially dependent
tasks may touch the same path because the dependency creates an ordering.
Integration tasks may own the composed surface after their children finish.
Run `plan-queue.mjs validate` after every ownership or dependency change.

## The rolling driver loop

Do not dispatch one leaf and wait in lockstep. Maintain a rolling pool:

1. Ask the queue for ready work:

   ```
   node <skill-dir>/scripts/plan-queue.mjs ready PLAN.md --cap <free-slots>
   ```

2. Mark those tasks `running`, record agent/session and branch/worktree in the
   append-only status log, then dispatch all of them without waiting between
   launches.
3. Wait for **any** running task to return, not for the batch in launch order.
4. Re-run that task's runnable gates from the verifier's environment:

   ```
   node <skill-dir>/scripts/gate-check.mjs --verify gates/leaf-x.md
   ```

   Always name the file. A bare command in a multi-file run is rejected so one
   leaf cannot accidentally re-run the whole tree.
5. If verification passes, mark the task `verified`, record its commit/evidence
   and integrate it when its branch barrier is ready. If it fails, return the
   exact failed gates to the same leaf or a fresh repair agent. Do not block
   unrelated running work.
6. Immediately fill the released slot with newly ready work. A completed leaf
   can unblock its dependents while other earlier leaves are still running.
7. When all children of a branch are verified and integrated, run that branch's
   gates once. The branch then unblocks its parent.
8. Stop only when root gates pass or every unresolved gate has an explicit
   `ABANDON` reason in the final report.

Pseudo-code:

```text
while root not verified:
  launch ready tasks until pool is full
  if nothing is running and root is not verified: report graph deadlock
  result = wait for any running task
  independently verify result's one gates file
  integrate verified result at its branch barrier
  append status; recompute ready tasks
```

## Leaf brief

A leaf receives only:

- the relevant contract fragment and dependency outputs/commit SHAs;
- its task description and owned paths;
- its gates file verbatim;
- branch/worktree and commands needed to test;
- the four-pass instruction and the honest `ABANDON` escape.

It does not receive the driver's transcript, unrelated gates or the entire
project history. Fresh context is the resource this mode is buying.

## Verification hierarchy

1. **Leaf self-check:** catches honest incompleteness.
2. **Independent re-run with `--verify`:** re-executes every runnable gate even
   if the leaf already checked it. This catches stale or fabricated evidence.
3. **Branch gates:** catch integration failures and sibling regressions.
4. **Stop hook (Claude Code, optional):** blocks the driver from ending while
   ledgers remain unmet.

`--status` is an audit of recorded state; it is not independent verification.
Use `--verify` before accepting a result.

## Model and effort tiering

The driver, verifier and integration work stay on the strongest available
model. A cheaper model or lower effort is allowed only for mechanical leaves
whose contracts and checks fully determine the result. If no model router is
available, run every role on the strong model. Cost routing must never weaken
verification.

## When not to orchestrate

Below roughly half an hour of real work, subagent setup costs more than the
attention reset buys. Stay solo with one `GATES.md`. Parallel mode is for real
independent work, not for manufacturing agent count.
