#!/usr/bin/env node
import assert from "node:assert/strict";
import {
  mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync,
} from "node:fs";
import { tmpdir } from "node:os";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import { spawnSync } from "node:child_process";

const skillRoot = join(dirname(fileURLToPath(import.meta.url)), "..");
const gateCheck = join(skillRoot, "scripts", "gate-check.mjs");
const planQueue = join(skillRoot, "scripts", "plan-queue.mjs");

function execute(program, args, cwd, expected = 0) {
  const result = spawnSync(program, args, {
    cwd, encoding: "utf8", maxBuffer: 4 * 1024 * 1024,
  });
  assert.equal(
    result.status, expected,
    `${program} ${args.join(" ")}\n${result.stdout}\n${result.stderr}`
  );
  return result.stdout.trim();
}

function git(cwd, ...args) {
  return execute("git", args, cwd);
}

function quote(value) {
  return `"${String(value).replace(/"/g, '\\"')}"`;
}

function gate(id, file, expected) {
  const check = [quote(process.execPath), "check.mjs", quote(file), expected].join(" ");
  return `# Gates: ${id}\n\n- [ ] ${id}: ${file} contains ${expected}\n` +
    `  CHECK: ${check}\n  EXPECT: PROOF ${expected}\n  EVIDENCE: pending\n`;
}

function plan(statusA, statusB) {
  const queue = {
    parallelism: 2,
    tasks: [
      { id: "A", title: "API leaf", kind: "leaf", dependsOn: [], owns: ["src/api.txt"], gates: "gates/a.md", status: statusA },
      { id: "B", title: "UI leaf", kind: "leaf", dependsOn: [], owns: ["src/ui.txt"], gates: "gates/b.md", status: statusB },
      { id: "I", title: "integration", kind: "integration", dependsOn: ["A", "B"], owns: ["gates/root.md"], gates: "gates/root.md", status: "pending" }
    ]
  };
  return `# Dry run plan\n\n<!-- unlazy:queue:start -->\n\`\`\`json\n${JSON.stringify(queue, null, 2)}\n\`\`\`\n<!-- unlazy:queue:end -->\n`;
}

const scratch = mkdtempSync(join(tmpdir(), "unlazy-parallel-dry-run-"));
try {
  const repo = join(scratch, "repo");
  const worktreeA = join(scratch, "worktree-a");
  const worktreeB = join(scratch, "worktree-b");
  const integration = join(scratch, "integration");
  const planPath = join(scratch, "PLAN.md");
  mkdirSync(repo, { recursive: true });

  git(repo, "init", "-b", "main");
  git(repo, "config", "user.name", "Unlazy Dry Run");
  git(repo, "config", "user.email", "unlazy@example.invalid");
  writeFileSync(join(repo, "README.md"), "# fixture\n");
  writeFileSync(join(repo, "check.mjs"), `
    import { readFileSync } from "node:fs";
    const [path, expected] = process.argv.slice(2);
    const actual = readFileSync(path, "utf8").trim();
    if (actual !== expected) process.exit(1);
    console.log("PROOF " + expected);
  `);
  git(repo, "add", "--", "README.md", "check.mjs");
  git(repo, "commit", "-m", "Создать основу сухого прогона");
  const baseline = git(repo, "rev-parse", "HEAD");

  writeFileSync(planPath, plan("pending", "pending"));
  execute(process.execPath, [planQueue, "validate", planPath], scratch);
  const firstReady = JSON.parse(execute(
    process.execPath, [planQueue, "ready", planPath, "--json"], scratch
  ));
  assert.deepEqual(firstReady.map(task => task.id), ["A", "B"]);

  git(repo, "worktree", "add", "-b", "unlazy/A", worktreeA, baseline);
  git(repo, "worktree", "add", "-b", "unlazy/B", worktreeB, baseline);

  function completeLeaf(worktree, id, relativeFile, expected, gateName) {
    mkdirSync(join(worktree, "src"), { recursive: true });
    mkdirSync(join(worktree, "gates"), { recursive: true });
    writeFileSync(join(worktree, relativeFile), `${expected}\n`);
    writeFileSync(join(worktree, "gates", gateName), gate(id, relativeFile, expected));
    execute(process.execPath, [gateCheck, `gates/${gateName}`], worktree);
    git(worktree, "add", "--", relativeFile, `gates/${gateName}`);
    git(worktree, "commit", "-m", `Завершить лист ${id}`);
    execute(process.execPath, [gateCheck, "--verify", `gates/${gateName}`], worktree);
    assert.equal(git(worktree, "status", "--porcelain"), "");
    return git(worktree, "rev-parse", "HEAD");
  }

  const candidateA = completeLeaf(worktreeA, "A", "src/api.txt", "API_OK", "a.md");
  const candidateB = completeLeaf(worktreeB, "B", "src/ui.txt", "UI_OK", "b.md");

  writeFileSync(planPath, plan("verified", "verified"));
  const secondReady = JSON.parse(execute(
    process.execPath, [planQueue, "ready", planPath, "--json"], scratch
  ));
  assert.deepEqual(secondReady.map(task => task.id), ["I"]);

  git(repo, "worktree", "add", "-b", "integration/dry-run", integration, baseline);
  git(integration, "cherry-pick", candidateA);
  git(integration, "cherry-pick", candidateB);
  mkdirSync(join(integration, "gates"), { recursive: true });
  const rootCheck = [
    quote(process.execPath), "-e",
    quote("const fs=require('fs');const ok=fs.readFileSync('src/api.txt','utf8').trim()==='API_OK'&&fs.readFileSync('src/ui.txt','utf8').trim()==='UI_OK';if(!ok)process.exit(1);console.log('ROOT OK')")
  ].join(" ");
  writeFileSync(join(integration, "gates", "root.md"),
    `# Gates: root\n\n- [ ] R1: both verified leaves compose\n  CHECK: ${rootCheck}\n  EXPECT: ROOT OK\n  EVIDENCE: pending\n`
  );
  execute(process.execPath, [gateCheck, "gates/root.md"], integration);
  execute(process.execPath, [gateCheck, "--verify", "gates/root.md"], integration);
  git(integration, "add", "--", "gates/root.md");
  git(integration, "commit", "-m", "Подтвердить интеграционные ворота");
  const finalSha = git(integration, "rev-parse", "HEAD");

  assert.equal(git(repo, "rev-parse", "main"), baseline);
  assert.equal(git(integration, "status", "--porcelain"), "");
  assert.match(readFileSync(join(integration, "gates", "root.md"), "utf8"), /- \[x\] R1/);

  console.log(`DRY RUN PASS baseline=${baseline.slice(0, 8)} candidateA=${candidateA.slice(0, 8)} candidateB=${candidateB.slice(0, 8)} final=${finalSha.slice(0, 8)} main_unchanged=true`);
} finally {
  rmSync(scratch, { recursive: true, force: true });
}
