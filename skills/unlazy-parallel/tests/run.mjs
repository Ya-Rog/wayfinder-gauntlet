#!/usr/bin/env node
import assert from "node:assert/strict";
import {
  mkdtempSync, mkdirSync, readFileSync, rmSync, writeFileSync,
} from "node:fs";
import { tmpdir } from "node:os";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import { spawnSync } from "node:child_process";

const root = join(dirname(fileURLToPath(import.meta.url)), "..");
const gateCheck = join(root, "scripts", "gate-check.mjs");
const planQueue = join(root, "scripts", "plan-queue.mjs");
let passed = 0;

function run(script, args, cwd) {
  return spawnSync(process.execPath, [script, ...args], {
    cwd, encoding: "utf8", maxBuffer: 4 * 1024 * 1024,
  });
}

function command(...args) {
  return args.map(value => `"${String(value).replace(/"/g, '\\"')}"`).join(" ");
}

function gate(id, check, expect, checked = false, evidence = "pending") {
  return `- [${checked ? "x" : " "}] ${id}: fixture outcome\n` +
    `  CHECK: ${check}\n  EXPECT: ${expect}\n  EVIDENCE: ${evidence}\n`;
}

function plan(queue) {
  return `# Plan\n\n<!-- unlazy:queue:start -->\n\`\`\`json\n${JSON.stringify(queue, null, 2)}\n\`\`\`\n<!-- unlazy:queue:end -->\n`;
}

function test(name, body) {
  body();
  passed += 1;
  console.log(`ok ${passed} - ${name}`);
}

const scratch = mkdtempSync(join(tmpdir(), "unlazy-parallel-test-"));
try {
  const checker = join(scratch, "checker.mjs");
  writeFileSync(checker, `
    import { existsSync, readFileSync, writeFileSync } from "node:fs";
    const [counter, word] = process.argv.slice(2);
    const n = existsSync(counter) ? Number(readFileSync(counter, "utf8")) : 0;
    writeFileSync(counter, String(n + 1));
    console.log(word);
  `);

  test("bare checker refuses an accidental whole-tree run", () => {
    const dir = join(scratch, "safe-default");
    mkdirSync(join(dir, "gates"), { recursive: true });
    writeFileSync(join(dir, "gates", "a.md"), "- [ ] A: one\n  EVIDENCE: pending\n");
    writeFileSync(join(dir, "gates", "b.md"), "- [ ] B: two\n  EVIDENCE: pending\n");
    const result = run(gateCheck, [], dir);
    assert.equal(result.status, 2);
    assert.match(result.stderr, /multiple gate files found/);
  });

  test("an explicit leaf run does not touch its sibling", () => {
    const dir = join(scratch, "one-leaf");
    mkdirSync(join(dir, "gates"), { recursive: true });
    const counter = join(dir, "count.txt");
    const check = command(process.execPath, checker, counter, "LEAF OK");
    writeFileSync(join(dir, "gates", "a.md"), gate("A", check, "LEAF OK"));
    writeFileSync(join(dir, "gates", "b.md"), gate("B", check, "NEVER"));
    const result = run(gateCheck, ["gates/a.md"], dir);
    assert.equal(result.status, 0, result.stdout + result.stderr);
    assert.match(readFileSync(join(dir, "gates", "a.md"), "utf8"), /- \[x\] A/);
    assert.match(readFileSync(join(dir, "gates", "b.md"), "utf8"), /- \[ \] B/);
  });

  test("verify invalidates stale self-certified evidence", () => {
    const dir = join(scratch, "verify");
    mkdirSync(dir, { recursive: true });
    const counter = join(dir, "count.txt");
    const check = command(process.execPath, checker, counter, "ACTUAL NO");
    const file = join(dir, "GATES.md");
    writeFileSync(file, gate("G1", check, "EXPECTED YES", true, "old claim"));
    const result = run(gateCheck, ["--verify", "GATES.md"], dir);
    assert.equal(result.status, 1);
    const updated = readFileSync(file, "utf8");
    assert.match(updated, /- \[ \] G1/);
    assert.match(updated, /EVIDENCE: verification failed:/);
  });

  test("a deliberate whole-tree audit reuses identical checks", () => {
    const dir = join(scratch, "dedupe");
    mkdirSync(join(dir, "gates"), { recursive: true });
    const counter = join(dir, "count.txt");
    const check = command(process.execPath, checker, counter, "SHARED OK");
    writeFileSync(join(dir, "gates", "a.md"), gate("A", check, "SHARED OK"));
    writeFileSync(join(dir, "gates", "b.md"), gate("B", check, "SHARED OK"));
    const result = run(gateCheck, ["--all"], dir);
    assert.equal(result.status, 0, result.stdout + result.stderr);
    assert.equal(readFileSync(counter, "utf8"), "1");
    assert.match(result.stdout, /shared check reused/);
  });

  test("ready returns all dependency-ready work up to the cap", () => {
    const dir = join(scratch, "ready");
    mkdirSync(dir, { recursive: true });
    const queue = {
      parallelism: 3,
      tasks: [
        { id: "F", title: "foundation", kind: "foundation", dependsOn: [], owns: ["src/types/**"], gates: "gates/f.md", status: "verified" },
        { id: "A", title: "api", kind: "leaf", dependsOn: ["F"], owns: ["src/api/**"], gates: "gates/a.md", status: "pending" },
        { id: "B", title: "ui", kind: "leaf", dependsOn: ["F"], owns: ["src/ui/**"], gates: "gates/b.md", status: "pending" },
        { id: "I", title: "integrate", kind: "integration", dependsOn: ["A", "B"], owns: ["dist/**"], gates: "gates/i.md", status: "pending" }
      ]
    };
    writeFileSync(join(dir, "PLAN.md"), plan(queue));
    const result = run(planQueue, ["ready", "PLAN.md", "--cap", "2", "--json"], dir);
    assert.equal(result.status, 0, result.stderr);
    assert.deepEqual(JSON.parse(result.stdout).map(task => task.id), ["A", "B"]);
  });

  test("independent overlapping owners are rejected", () => {
    const dir = join(scratch, "overlap");
    mkdirSync(dir, { recursive: true });
    const queue = {
      parallelism: 2,
      tasks: [
        { id: "A", title: "a", kind: "leaf", dependsOn: [], owns: ["src/**"], gates: "a.md", status: "pending" },
        { id: "B", title: "b", kind: "leaf", dependsOn: [], owns: ["src/ui/**"], gates: "b.md", status: "pending" }
      ]
    };
    writeFileSync(join(dir, "PLAN.md"), plan(queue));
    const result = run(planQueue, ["validate", "PLAN.md"], dir);
    assert.equal(result.status, 2);
    assert.match(result.stderr, /ownership overlaps/);
  });

  test("ordered tasks may deliberately reuse a path", () => {
    const dir = join(scratch, "ordered");
    mkdirSync(dir, { recursive: true });
    const queue = {
      parallelism: 2,
      tasks: [
        { id: "A", title: "a", kind: "foundation", dependsOn: [], owns: ["src/shared/**"], gates: "a.md", status: "verified" },
        { id: "B", title: "b", kind: "integration", dependsOn: ["A"], owns: ["src/shared/index.js"], gates: "b.md", status: "pending" }
      ]
    };
    writeFileSync(join(dir, "PLAN.md"), plan(queue));
    const result = run(planQueue, ["validate", "PLAN.md"], dir);
    assert.equal(result.status, 0, result.stderr);
  });

  test("dependency cycles are rejected", () => {
    const dir = join(scratch, "cycle");
    mkdirSync(dir, { recursive: true });
    const queue = {
      parallelism: 2,
      tasks: [
        { id: "A", title: "a", kind: "leaf", dependsOn: ["B"], owns: ["a/**"], gates: "a.md", status: "pending" },
        { id: "B", title: "b", kind: "leaf", dependsOn: ["A"], owns: ["b/**"], gates: "b.md", status: "pending" }
      ]
    };
    writeFileSync(join(dir, "PLAN.md"), plan(queue));
    const result = run(planQueue, ["validate", "PLAN.md"], dir);
    assert.equal(result.status, 2);
    assert.match(result.stderr, /dependency cycle detected/);
  });

  test("status audits evidence without executing checks", () => {
    const dir = join(scratch, "status-only");
    mkdirSync(dir, { recursive: true });
    const counter = join(dir, "count.txt");
    const check = command(process.execPath, checker, counter, "OK");
    writeFileSync(join(dir, "GATES.md"), gate("G1", check, "OK"));
    const result = run(gateCheck, ["--status", "GATES.md"], dir);
    assert.equal(result.status, 1);
    assert.throws(() => readFileSync(counter, "utf8"), /ENOENT/);
  });

  test("checked with pending evidence remains unmet", () => {
    const dir = join(scratch, "pending-evidence");
    mkdirSync(dir, { recursive: true });
    writeFileSync(join(dir, "GATES.md"), "- [x] G1: claim only\n  EVIDENCE: pending\n");
    const result = run(gateCheck, ["--status", "GATES.md"], dir);
    assert.equal(result.status, 1);
    assert.match(result.stdout, /checked but EVIDENCE pending/);
  });

  test("an explicit abandonment is visible and resolved", () => {
    const dir = join(scratch, "abandon");
    mkdirSync(dir, { recursive: true });
    writeFileSync(join(dir, "GATES.md"), "- [ ] G1: unavailable dependency\n  EVIDENCE: pending\n\nABANDON: G1 upstream API is offline\n");
    const result = run(gateCheck, ["--status", "GATES.md"], dir);
    assert.equal(result.status, 0, result.stdout + result.stderr);
    assert.match(result.stdout, /1 abandoned/);
  });

  test("timeout parsing preserves the explicit first file", () => {
    const dir = join(scratch, "timeout-arg");
    mkdirSync(join(dir, "gates"), { recursive: true });
    const counter = join(dir, "count.txt");
    const check = command(process.execPath, checker, counter, "OK");
    writeFileSync(join(dir, "gates", "a.md"), gate("A", check, "OK"));
    writeFileSync(join(dir, "gates", "b.md"), gate("B", check, "NEVER"));
    const result = run(gateCheck, ["--timeout", "5", "gates/a.md"], dir);
    assert.equal(result.status, 0, result.stdout + result.stderr);
    assert.match(readFileSync(join(dir, "gates", "b.md"), "utf8"), /- \[ \] B/);
  });

  test("a blocked dependency produces an explicit deadlock", () => {
    const dir = join(scratch, "deadlock");
    mkdirSync(dir, { recursive: true });
    const queue = {
      parallelism: 2,
      tasks: [
        { id: "A", title: "blocked", kind: "foundation", dependsOn: [], owns: ["a/**"], gates: "a.md", status: "blocked" },
        { id: "B", title: "waiting", kind: "leaf", dependsOn: ["A"], owns: ["b/**"], gates: "b.md", status: "pending" }
      ]
    };
    writeFileSync(join(dir, "PLAN.md"), plan(queue));
    const result = run(planQueue, ["ready", "PLAN.md"], dir);
    assert.equal(result.status, 1);
    assert.match(result.stderr, /DEADLOCK/);
  });

  console.log(`1..${passed}`);
} finally {
  rmSync(scratch, { recursive: true, force: true });
}
