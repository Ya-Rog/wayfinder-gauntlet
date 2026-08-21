# Plan: <task>

Depth: tree <N>   Mode: orchestrated
Budget note: <what a competent single pass would take; context, not arithmetic>
Parallelism cap: <highest useful number supported by the harness>
Isolation: <git-worktree | shared-disjoint | read-only>

## Contract

Decided BEFORE fan-out. Everything a leaf could get wrong about its neighbors:

- Interfaces: <function signatures, file formats, API shapes>
- Data ownership: <which leaf owns which files; no two leaves share a file>
- Naming and conventions: <casing, folder layout, error handling style>
- Integration order: <how verified commits or artifacts compose>

## Tree

- 1 <task>
  - 1.1 <branch> .......... gates/node-1.1.md
    - 1.1.1 <leaf> ........ gates/leaf-1.1.1.md
    - 1.1.2 <leaf> ........ gates/leaf-1.1.2.md
  - 1.2 <branch> .......... gates/node-1.2.md
    - 1.2.1 <leaf> ........ gates/leaf-1.2.1.md
    - 1.2.2 <leaf> ........ gates/leaf-1.2.2.md

## Work queue

This JSON block is the machine-readable source for readiness. Keep it valid and
run `plan-queue.mjs validate PLAN.md` after every dependency or ownership
change. Statuses: `pending`, `running`, `verified`, `blocked`.

<!-- unlazy:queue:start -->
```json
{
  "parallelism": 4,
  "tasks": [
    {
      "id": "1.1.1",
      "title": "foundation leaf",
      "kind": "foundation",
      "dependsOn": [],
      "owns": ["src/contracts/**"],
      "gates": "gates/leaf-1.1.1.md",
      "status": "pending",
      "agent": null,
      "branch": null
    },
    {
      "id": "1.1.2",
      "title": "dependent leaf",
      "kind": "leaf",
      "dependsOn": ["1.1.1"],
      "owns": ["src/feature/**"],
      "gates": "gates/leaf-1.1.2.md",
      "status": "pending",
      "agent": null,
      "branch": null
    }
  ]
}
```
<!-- unlazy:queue:end -->

## Status log

Append-only. One line per event: leaf started, leaf verified, gate abandoned.
Never rewrite lines above; appending keeps the file cheap to re-read and diff.

- <timestamp or step> plan written, contract fixed
- <timestamp> <task id> running agent=<session> branch=<branch/worktree>
- <timestamp> <task id> verified commit=<sha> gates=<path>
