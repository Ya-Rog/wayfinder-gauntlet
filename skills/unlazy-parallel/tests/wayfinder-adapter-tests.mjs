#!/usr/bin/env node
import assert from "node:assert/strict";
import {
  existsSync, mkdirSync, mkdtempSync, readFileSync, rmSync, symlinkSync, writeFileSync,
} from "node:fs";
import { tmpdir } from "node:os";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import { spawnSync } from "node:child_process";

const ROOT = join(dirname(fileURLToPath(import.meta.url)), "..");
const ADAPTER = join(ROOT, "scripts", "wayfinder-adapter.mjs");
const GATE_CHECK = join(ROOT, "scripts", "gate-check.mjs");
const scratch = mkdtempSync(join(tmpdir(), "unlazy-wayfinder-adapter-"));
const approvals = join(scratch, "approvals");
let passed = 0;

function run(program, args, cwd, env = {}) {
  return spawnSync(program, args, {
    cwd, encoding: "utf8", maxBuffer: 4 * 1024 * 1024,
    env: { ...process.env, UNLAZY_APPROVAL_DIR: approvals, ...env },
  });
}

function test(name, body) {
  body();
  passed++;
  console.log(`ok ${passed} - ${name}`);
}

const manifest = {
  schema_version: "2.0",
  standard_id: "wf-adapter-test",
  revision: 3,
  status: "ready",
  source: { git_sha: "1".repeat(40), dirty: true, working_tree_sha256: "2".repeat(64) },
  integrity: { contract_sha256: "a".repeat(64), approval_sha256: "c".repeat(64) },
  approval: {
    value: true, authority: "human", revision: 3, by: "Ярослав",
    at: "2026-08-24T12:00:00+05:00", contract_sha256: "a".repeat(64),
  },
  criteria: [
    {
      id: "C-001", polarity: "must", statement: "Аргумент передаётся без оболочки",
      decision_ids: ["D-001"],
      verification: {
        mode: "automated", procedure: "Запустить проверку", expected: "Напечатан маркер",
        environment: "Node.js 16+",
        automation: {
          argv: [process.execPath, "-e", "console.log(process.argv[1])", "SAFE; echo NOT_A_SHELL"],
          expected_exit_code: 0,
          stdout_contains: "SAFE; echo NOT_A_SHELL",
        },
      },
    },
    {
      id: "C-002", polarity: "must_not", statement: "Обязательный критерий нельзя бросить",
      decision_ids: [],
      verification: {
        mode: "inspection", procedure: "Проверить запись", expected: "Есть доказательство",
        environment: "Любая среда",
      },
    },
  ],
};

function writeValidator(validator, value = manifest, exit = 0) {
  const output = JSON.stringify({ manifest: value, contract_sha256: value.integrity.contract_sha256 });
  writeFileSync(validator,
    "import sys\n" +
    `print(${JSON.stringify(output)})\n` +
    `sys.exit(${exit})\n`
  );
}

function fixture(name, value = manifest, exit = 0) {
  const dir = join(scratch, name);
  mkdirSync(join(dir, ".wayfinder"), { recursive: true });
  writeFileSync(join(dir, ".wayfinder", "map.md"), "# Map\n");
  writeFileSync(join(dir, ".wayfinder", "answer-key.md"), "# Key\n");
  const validator = join(dir, "validator.py");
  writeValidator(validator, value, exit);
  return { dir, validator };
}

function writePlan(dir, scope, criteria = ["C-001", "C-002"]) {
  const lines = criteria.map((id, index) => `- ${index ? "node-review" : "leaf-build"} COVERS: ${id}`);
  const gatesDir = join(dir, ".unlazy", scope, "gates");
  mkdirSync(gatesDir, { recursive: true });
  writeFileSync(join(gatesDir, "leaf-build.md"), "- [ ] L1: build\n  EVIDENCE: pending\n");
  writeFileSync(join(gatesDir, "node-review.md"), "- [ ] N1: review\n  EVIDENCE: pending\n");
  writeFileSync(join(dir, ".unlazy", scope, "PLAN.md"),
    "# Plan\n\n## Tree\n\n" +
    "- 1.1 build ........ gates/leaf-build.md .... State: READY\n" +
    "- 1.2 review ....... gates/node-review.md ... State: OPEN\n\n" +
    "## Criterion coverage\n\n" + lines.join("\n") + "\n"
  );
}

function createFileSymlink(target, path) {
  try {
    symlinkSync(target, path, "file");
    return true;
  } catch (error) {
    if (["EPERM", "EACCES", "ENOTSUP", "EINVAL"].includes(error.code)) {
      console.log("# пропуск: среда не разрешает создать символическую ссылку на файл");
      return false;
    }
    throw error;
  }
}

try {
  test("create produces a locked scope and exact mandatory criteria", () => {
    const { dir, validator } = fixture("create");
    const result = run(process.execPath, [ADAPTER, "create", "--scope", "feature-a", "--validator", validator], dir);
    assert.equal(result.status, 0, result.stdout + result.stderr);
    const gates = readFileSync(join(dir, ".unlazy", "feature-a", "GATES.md"), "utf8");
    const lock = JSON.parse(readFileSync(join(dir, ".unlazy", "feature-a", "wayfinder.lock.json"), "utf8"));
    assert.match(gates, /- \[ \] C-001: Аргумент передаётся без оболочки/);
    assert.match(gates, /CHECK-ARGV: \[/);
    assert.match(gates, /POLARITY: must_not/);
    assert.equal((gates.match(/MANDATORY: true/g) || []).length, 3);
    assert.match(gates, /WF-INTEGRITY/);
    assert.equal(lock.contract_sha256, "a".repeat(64));
    assert.equal(lock.approval.approval_sha256, "c".repeat(64));
    assert.equal(lock.approval.by, "Ярослав");
    assert.equal(lock.adapter.version, "1.0.0");
    assert.equal(lock.adapter.upstream_unlazy_sha, "754d9a68109e39b836cc72a39fb9a823f9d6b613");
    assert.equal(lock.source.git_sha, "1".repeat(40));
    assert.equal(lock.source.dirty, true);
    assert.equal(lock.source.working_tree_sha256, "2".repeat(64));
    assert.deepEqual(lock.criteria.map((item) => item.id), ["C-001", "C-002"]);
    const choice = JSON.parse(readFileSync(join(
      dir, ".wayfinder-runs", "choices", "a".repeat(64), "choice.json"
    ), "utf8"));
    assert.deepEqual(choice, {
      schema_version: 1, contract_sha256: "a".repeat(64), executor: "unlazy",
    });
  });

  test("verify detects no drift immediately after create", () => {
    const { dir, validator } = fixture("verify-clean");
    assert.equal(run(process.execPath, [ADAPTER, "create", "--scope", "clean", "--validator", validator], dir).status, 0);
    writePlan(dir, "clean");
    const result = run(process.execPath, [ADAPTER, "verify", "--scope", "clean", "--validator", validator], dir);
    assert.equal(result.status, 0, result.stdout + result.stderr);
    assert.match(result.stdout, /ПРОВЕРЕНО область=clean критериев=2/);
  });

  test("direct argv gate runs without interpreting shell metacharacters", () => {
    const { dir, validator } = fixture("argv");
    assert.equal(run(process.execPath, [ADAPTER, "create", "--scope", "argv", "--validator", validator], dir).status, 0);
    writePlan(dir, "argv");
    const result = run(process.execPath, [GATE_CHECK, "--scope", "argv", "--approve"], dir);
    assert.equal(result.status, 1, result.stdout + result.stderr);
    assert.match(result.stdout, /PASS GATES:C-001/);
    assert.match(result.stdout, /argv=\[/);
    assert.equal(existsSync(join(dir, "echo")), false);
    const verified = run(process.execPath, [ADAPTER, "verify", "--scope", "argv", "--validator", validator], dir);
    assert.equal(verified.status, 0, verified.stdout + verified.stderr);
  });

  test("ABANDON does not resolve a mandatory imported criterion", () => {
    const { dir, validator } = fixture("mandatory");
    assert.equal(run(process.execPath, [ADAPTER, "create", "--scope", "must", "--validator", validator], dir).status, 0);
    const gatesPath = join(dir, ".unlazy", "must", "GATES.md");
    writeFileSync(gatesPath, readFileSync(gatesPath, "utf8") + "\nABANDON: C-002 no reviewer\n");
    const result = run(process.execPath, [GATE_CHECK, "--scope", "must", "--status"], dir);
    assert.equal(result.status, 1, result.stdout + result.stderr);
    assert.match(result.stdout, /mandatory gate cannot be abandoned/);
  });

  test("ordinary non-mandatory gates retain upstream ABANDON behavior", () => {
    const dir = join(scratch, "ordinary-abandon");
    mkdirSync(dir, { recursive: true });
    writeFileSync(join(dir, "GATES.md"), "- [ ] G1: unavailable\n  EVIDENCE: pending\n\nABANDON: G1 reason\n");
    const result = run(process.execPath, [GATE_CHECK, "--status", "GATES.md"], dir);
    assert.equal(result.status, 0, result.stdout + result.stderr);
    assert.match(result.stdout, /1 abandoned/);
  });

  test("CHECK-ARGV honors an explicitly declared nonzero exit", () => {
    const dir = join(scratch, "argv-exit");
    mkdirSync(dir, { recursive: true });
    writeFileSync(join(dir, "GATES.md"),
      "- [ ] G1: exact exit\n" +
      `  CHECK-ARGV: ${JSON.stringify([process.execPath, "-e", "process.exit(7)"])}\n` +
      "  EXIT: 7\n  EXPECT: /^/u\n  EVIDENCE: pending\n"
    );
    const result = run(process.execPath, [GATE_CHECK, "--approve", "GATES.md"], dir);
    assert.equal(result.status, 0, result.stdout + result.stderr);
    assert.match(result.stdout, /exit=7; EXPECT=matched; expected-exit=7/);
  });

  test("verify rejects gate drift", () => {
    const { dir, validator } = fixture("verify-drift");
    assert.equal(run(process.execPath, [ADAPTER, "create", "--scope", "drift", "--validator", validator], dir).status, 0);
    writePlan(dir, "drift");
    const gatesPath = join(dir, ".unlazy", "drift", "GATES.md");
    writeFileSync(gatesPath, readFileSync(gatesPath, "utf8").replace("MANDATORY: true", "MANDATORY: false"));
    const result = run(process.execPath, [ADAPTER, "verify", "--scope", "drift", "--validator", validator], dir);
    assert.equal(result.status, 1);
    assert.match(result.stderr, /замороженный договор ворот разошёлся/);
  });

  test("executor choice is idempotent for repeated Unlazy creation", () => {
    const { dir, validator } = fixture("choice-idempotent");
    const first = run(process.execPath, [ADAPTER, "create", "--scope", "first", "--validator", validator], dir);
    assert.equal(first.status, 0, first.stdout + first.stderr);
    const choicePath = join(dir, ".wayfinder-runs", "choices", "a".repeat(64), "choice.json");
    const before = readFileSync(choicePath, "utf8");
    const second = run(process.execPath, [ADAPTER, "create", "--scope", "second", "--validator", validator], dir);
    assert.equal(second.status, 0, second.stdout + second.stderr);
    assert.match(second.stdout, /ПОДТВЕРЖДЁН исполнитель=unlazy/);
    assert.equal(readFileSync(choicePath, "utf8"), before);
  });

  test("executor choice accepts the same three fields in another key order", () => {
    const { dir, validator } = fixture("choice-reordered");
    const choiceDir = join(dir, ".wayfinder-runs", "choices", "a".repeat(64));
    mkdirSync(choiceDir, { recursive: true });
    const reordered = JSON.stringify({
      executor: "unlazy", schema_version: 1, contract_sha256: "a".repeat(64),
    }, null, 2) + "\n";
    const choicePath = join(choiceDir, "choice.json");
    writeFileSync(choicePath, reordered);
    const result = run(process.execPath, [ADAPTER, "create", "--scope", "reordered", "--validator", validator], dir);
    assert.equal(result.status, 0, result.stdout + result.stderr);
    assert.match(result.stdout, /ПОДТВЕРЖДЁН исполнитель=unlazy/);
    assert.equal(readFileSync(choicePath, "utf8"), reordered);
  });

  test("executor choice refuses an otherwise matching object with an extra field", () => {
    const { dir, validator } = fixture("choice-extra");
    const choiceDir = join(dir, ".wayfinder-runs", "choices", "a".repeat(64));
    mkdirSync(choiceDir, { recursive: true });
    writeFileSync(join(choiceDir, "choice.json"), JSON.stringify({
      schema_version: 1, contract_sha256: "a".repeat(64), executor: "unlazy", extra: true,
    }, null, 2) + "\n");
    const result = run(process.execPath, [ADAPTER, "create", "--scope", "extra", "--validator", validator], dir);
    assert.equal(result.status, 1, result.stdout + result.stderr);
    assert.match(result.stderr, /переключение на unlazy запрещено/);
    assert.equal(existsSync(join(dir, ".unlazy", "extra")), false);
  });

  test("create refuses a contract already assigned to Gauntlet", () => {
    const { dir, validator } = fixture("choice-gauntlet");
    const choiceDir = join(dir, ".wayfinder-runs", "choices", "a".repeat(64));
    mkdirSync(choiceDir, { recursive: true });
    writeFileSync(join(choiceDir, "choice.json"), JSON.stringify({
      schema_version: 1, contract_sha256: "a".repeat(64), executor: "gauntlet",
    }, null, 2) + "\n");
    const result = run(process.execPath, [ADAPTER, "create", "--scope", "blocked", "--validator", validator], dir);
    assert.equal(result.status, 1, result.stdout + result.stderr);
    assert.match(result.stderr, /уже выбран исполнитель gauntlet/);
    assert.equal(existsSync(join(dir, ".unlazy", "blocked")), false);
    assert.equal(existsSync(join(choiceDir, "choice.lock")), false);
  });

  test("verify refuses a missing or changed executor choice", () => {
    const { dir, validator } = fixture("choice-verify");
    assert.equal(run(process.execPath, [ADAPTER, "create", "--scope", "choice", "--validator", validator], dir).status, 0);
    writePlan(dir, "choice");
    const choicePath = join(dir, ".wayfinder-runs", "choices", "a".repeat(64), "choice.json");
    writeFileSync(choicePath, JSON.stringify({
      schema_version: 1, contract_sha256: "a".repeat(64), executor: "gauntlet",
    }, null, 2) + "\n");
    const changed = run(process.execPath, [ADAPTER, "verify", "--scope", "choice", "--validator", validator], dir);
    assert.equal(changed.status, 1);
    assert.match(changed.stderr, /выбор исполнителя не совпадает/);
    rmSync(choicePath);
    const missing = run(process.execPath, [ADAPTER, "verify", "--scope", "choice", "--validator", validator], dir);
    assert.equal(missing.status, 1);
    assert.match(missing.stderr, /отсутствует закреплённый выбор исполнителя/);
  });

  test("create refuses a symlink in place of choice.json", () => {
    const { dir, validator } = fixture("choice-symlink-create");
    const choiceDir = join(dir, ".wayfinder-runs", "choices", "a".repeat(64));
    mkdirSync(choiceDir, { recursive: true });
    const target = join(dir, "external-choice.json");
    writeFileSync(target, JSON.stringify({
      schema_version: 1, contract_sha256: "a".repeat(64), executor: "unlazy",
    }, null, 2) + "\n");
    if (!createFileSymlink(target, join(choiceDir, "choice.json"))) return;
    const result = run(process.execPath, [ADAPTER, "create", "--scope", "linked", "--validator", validator], dir);
    assert.equal(result.status, 1, result.stdout + result.stderr);
    assert.match(result.stderr, /choice\.json должен быть обычным нессылочным файлом/);
    assert.equal(existsSync(join(dir, ".unlazy", "linked")), false);
    assert.equal(existsSync(join(choiceDir, "choice.lock")), false);
  });

  test("verify refuses a symlink in place of choice.json", () => {
    const { dir, validator } = fixture("choice-symlink-verify");
    assert.equal(run(process.execPath, [ADAPTER, "create", "--scope", "linked", "--validator", validator], dir).status, 0);
    writePlan(dir, "linked");
    const choicePath = join(dir, ".wayfinder-runs", "choices", "a".repeat(64), "choice.json");
    const target = join(dir, "external-choice.json");
    writeFileSync(target, readFileSync(choicePath, "utf8"));
    rmSync(choicePath);
    if (!createFileSymlink(target, choicePath)) return;
    const result = run(process.execPath, [ADAPTER, "verify", "--scope", "linked", "--validator", validator], dir);
    assert.equal(result.status, 1, result.stdout + result.stderr);
    assert.match(result.stderr, /choice\.json должен быть обычным нессылочным файлом/);
  });

  test("verify requires every criterion to be covered by an explicit plan task", () => {
    const { dir, validator } = fixture("coverage");
    assert.equal(run(process.execPath, [ADAPTER, "create", "--scope", "coverage", "--validator", validator], dir).status, 0);
    writePlan(dir, "coverage", ["C-001"]);
    const result = run(process.execPath, [ADAPTER, "verify", "--scope", "coverage", "--validator", validator], dir);
    assert.equal(result.status, 1);
    assert.match(result.stderr, /PLAN не покрывает C-002/);
  });

  test("verify rejects a PLAN task without a real gates file", () => {
    const { dir, validator } = fixture("coverage-file");
    assert.equal(run(process.execPath, [ADAPTER, "create", "--scope", "coverage-file", "--validator", validator], dir).status, 0);
    writePlan(dir, "coverage-file");
    rmSync(join(dir, ".unlazy", "coverage-file", "gates", "leaf-build.md"));
    const result = run(process.execPath, [ADAPTER, "verify", "--scope", "coverage-file", "--validator", validator], dir);
    assert.equal(result.status, 1);
    assert.match(result.stderr, /файл gates\/leaf-build\.md не существует/);
  });

  test("mandatory integrity gate catches a newly approved but different standard", () => {
    const { dir, validator } = fixture("integrity-change");
    assert.equal(run(process.execPath, [ADAPTER, "create", "--scope", "changed", "--validator", validator], dir).status, 0);
    writePlan(dir, "changed");
    const changed = JSON.parse(JSON.stringify(manifest));
    changed.integrity.contract_sha256 = "b".repeat(64);
    changed.integrity.approval_sha256 = "d".repeat(64);
    changed.approval.contract_sha256 = "b".repeat(64);
    writeValidator(validator, changed);
    const result = run(process.execPath, [GATE_CHECK, "--scope", "changed", "--approve"], dir);
    assert.equal(result.status, 1, result.stdout + result.stderr);
    assert.match(result.stdout, /FAIL GATES:WF-INTEGRITY/);
  });

  test("verify catches changed approval metadata for the same contract", () => {
    const { dir, validator } = fixture("approval-change");
    assert.equal(run(process.execPath, [ADAPTER, "create", "--scope", "approval", "--validator", validator], dir).status, 0);
    writePlan(dir, "approval");
    const changed = JSON.parse(JSON.stringify(manifest));
    changed.approval.authority = "delegated";
    changed.approval.by = "Самоназначенный AI";
    changed.integrity.approval_sha256 = "e".repeat(64);
    writeValidator(validator, changed);
    const result = run(process.execPath, [ADAPTER, "verify", "--scope", "approval", "--validator", validator], dir);
    assert.equal(result.status, 1);
    assert.match(result.stderr, /wayfinder\.lock\.json разошёлся/);
  });

  test("create refuses to overwrite an existing scope", () => {
    const { dir, validator } = fixture("no-overwrite");
    assert.equal(run(process.execPath, [ADAPTER, "create", "--scope", "same", "--validator", validator], dir).status, 0);
    const result = run(process.execPath, [ADAPTER, "create", "--scope", "same", "--validator", validator], dir);
    assert.equal(result.status, 1);
    assert.match(result.stderr, /область уже существует/);
  });

  console.log(`1..${passed}`);
} finally {
  rmSync(scratch, { recursive: true, force: true });
}
