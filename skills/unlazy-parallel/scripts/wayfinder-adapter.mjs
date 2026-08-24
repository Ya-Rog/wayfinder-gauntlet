#!/usr/bin/env node
// Перенести один проверенный нейтральный стандарт Wayfinder 2.0 в область Unlazy.
// Соседний валидатор Wayfinder остаётся единственным разборщиком и источником схемы.

import {
  closeSync, existsSync, lstatSync, mkdirSync, openSync, readFileSync, statSync,
  unlinkSync, writeFileSync,
} from "node:fs";
import { createHash, randomBytes } from "node:crypto";
import { spawnSync } from "node:child_process";
import { dirname, isAbsolute, join, relative, resolve, sep } from "node:path";
import { fileURLToPath } from "node:url";
import { parseGates, validateScopeId, writeAtomic } from "./lib/gates.mjs";

const HERE = dirname(fileURLToPath(import.meta.url));
const DEFAULT_VALIDATOR = resolve(HERE, "..", "..", "wayfinder-mini", "scripts", "validate_standard.py");
const ADAPTER_VERSION = "1.0.0";
const UPSTREAM_UNLAZY_SHA = "754d9a68109e39b836cc72a39fb9a823f9d6b613";
const HELP = `использование: wayfinder-adapter.mjs <create|verify> [параметры]

параметры:
  --root DIR          корень репозитория (по умолчанию текущий каталог)
  --scope ID          целевая область .unlazy/ID (обязательно)
  --map FILE          карта Wayfinder (по умолчанию .wayfinder/map.md)
  --answer-key FILE   ключ Wayfinder (по умолчанию .wayfinder/answer-key.md)
  --validator FILE    валидатор Wayfinder 2.0 (по умолчанию соседний скилл)
  --python COMMAND    исполняемый Python (по умолчанию PYTHON, затем python/python3)

create не перезаписывает существующую область. verify ничего не записывает.`;

function die(message, code = 2) {
  console.error("wayfinder-adapter: " + message);
  process.exit(code);
}

function parseArgs(argv) {
  const command = argv.shift();
  if (!command || !["create", "verify"].includes(command)) die(HELP);
  const options = {};
  const names = new Set(["--root", "--scope", "--map", "--answer-key", "--validator", "--python"]);
  while (argv.length) {
    const name = argv.shift();
    if (name === "--help" || name === "-h") { console.log(HELP); process.exit(0); }
    if (!names.has(name)) die("неизвестный параметр " + name + "\n\n" + HELP);
    if (options[name]) die("параметр повторён: " + name);
    const value = argv.shift();
    if (!value) die(name + " требует значение");
    options[name] = value;
  }
  return { command, options };
}

function asRegularFile(path, label) {
  try {
    if (!statSync(path).isFile()) die(label + " не является обычным файлом: " + path);
  } catch (error) {
    if (error.code === "ENOENT") die(label + " не существует: " + path);
    die("не удалось проверить " + label + ": " + error.message);
  }
}

function findPython(explicit) {
  const candidates = explicit ? [explicit] : [process.env.PYTHON, process.platform === "win32" ? "python" : "python3", "python"].filter(Boolean);
  for (const candidate of candidates) {
    const result = spawnSync(candidate, ["--version"], { encoding: "utf8", windowsHide: true, shell: false });
    if (!result.error && result.status === 0) return candidate;
  }
  die("Python не найден; передайте --python COMMAND");
}

function validateStandard(python, validator, mapPath, answerPath) {
  const result = spawnSync(python, [validator, mapPath, answerPath, "--json"], {
    encoding: "utf8", windowsHide: true, shell: false, maxBuffer: 4 * 1024 * 1024,
    env: { ...process.env, PYTHONIOENCODING: "utf-8" },
  });
  if (result.error) die("не удалось запустить валидатор Wayfinder: " + result.error.message);
  let value;
  try { value = JSON.parse(result.stdout); }
  catch { die("валидатор Wayfinder вернул не JSON: " + (result.stdout || result.stderr).slice(0, 500)); }
  if (result.status !== 0) {
    const details = Array.isArray(value.errors) ? value.errors.map((item) => item.code + ": " + item.message).join("; ") : JSON.stringify(value);
    die("стандарт Wayfinder не прошёл проверку: " + details, 1);
  }
  const manifest = value.manifest || value;
  const contractHash = value.contract_sha256 || manifest.integrity?.contract_sha256;
  if (manifest.schema_version !== "2.0" || manifest.status !== "ready") die("нужен стандарт Wayfinder схемы 2.0 со status=ready", 1);
  if (!/^[a-f0-9]{64}$/.test(contractHash || "")) die("валидатор не вернул корректный contract_sha256");
  if (manifest.integrity?.contract_sha256 !== contractHash || manifest.approval?.contract_sha256 !== contractHash) {
    die("хеши целостности и одобрения не совпадают с проверенным контрактом", 1);
  }
  if (!/^[a-f0-9]{64}$/.test(manifest.integrity?.approval_sha256 || "")) {
    die("валидатор не вернул корректный integrity.approval_sha256", 1);
  }
  return { manifest, contractHash };
}

function oneLine(value, label) {
  if (typeof value !== "string" || !value.trim() || /[\r\n]/.test(value)) die(label + " должен быть одной непустой строкой");
  if (value !== value.trim()) die(label + " не допускает начальные или конечные пробелы в формате ворот");
  return value;
}

function regexLiteral(source) {
  const value = oneLine(source, "stdout_regex");
  try { new RegExp(value, "u"); }
  catch (error) { die("stdout_regex несовместим с проверяющим Node.js: " + error.message); }
  return "/" + value.replace(/\//g, "\\/") + "/u";
}

function gateFor(criterion) {
  const id = oneLine(criterion.id, "идентификатор критерия");
  const statement = oneLine(criterion.statement, id + ": формулировка");
  const verification = criterion.verification;
  const lines = [
    `- [ ] ${id}: ${statement}`,
    "  MANDATORY: true",
    `  POLARITY: ${criterion.polarity}`,
  ];
  const automation = verification?.automation;
  if (automation) {
    lines.push("  CHECK-ARGV: " + JSON.stringify(automation.argv));
    lines.push("  EXIT: " + automation.expected_exit_code);
    if (automation.stdout_contains !== undefined) {
      lines.push("  EXPECT: " + oneLine(automation.stdout_contains, id + ": stdout_contains"));
    } else if (automation.stdout_regex !== undefined) {
      lines.push("  EXPECT: " + regexLiteral(automation.stdout_regex));
    } else {
      lines.push("  EXPECT: /^/u");
    }
  }
  lines.push("  EVIDENCE: pending");
  return lines.join("\n");
}

function normalizedCriteria(manifest) {
  return manifest.criteria.map((criterion) => ({
    id: criterion.id,
    polarity: criterion.polarity,
    statement: criterion.statement,
    decision_ids: criterion.decision_ids || [],
    verification: criterion.verification,
  }));
}

function integrityGate(scope, root, mapPath, answerPath, validator, python, contractHash, criteriaCount) {
  const argv = [
    process.execPath, resolve(HERE, "wayfinder-adapter.mjs"), "verify",
    "--root", root, "--scope", scope, "--map", mapPath,
    "--answer-key", answerPath, "--validator", validator, "--python", python,
  ];
  return [
    "- [ ] WF-INTEGRITY: Стандарт Wayfinder, его одобрение и покрытие плана не изменились",
    "  MANDATORY: true",
    "  POLARITY: must",
    "  CHECK-ARGV: " + JSON.stringify(argv),
    "  EXIT: 0",
    `  EXPECT: ПРОВЕРЕНО область=${scope} критериев=${criteriaCount} контракт=${contractHash}`,
    "  EVIDENCE: pending",
  ].join("\n");
}

function rootGates(manifest, contractHash, execution) {
  return `# Корневые ворота Wayfinder: ${manifest.standard_id}\n\n` +
    `Хеш-контракта: ${contractHash}\n` +
    `Источник: нейтральная схема Wayfinder 2.0, редакция ${manifest.revision}\n\n` +
    integrityGate(execution.scope, execution.root, execution.mapPath, execution.answerPath,
      execution.validator, execution.python, contractHash, manifest.criteria.length) + "\n\n" +
    normalizedCriteria(manifest).map(gateFor).join("\n\n") + "\n";
}

function lockDocument(manifest, contractHash, root, mapPath, answerPath, gatesText) {
  const portable = (path) => {
    const rel = relative(root, path);
    return rel && rel !== ".." && !rel.startsWith(".." + sep) && !isAbsolute(rel) ? rel.replace(/\\/g, "/") : path;
  };
  return {
    schema: 1,
    adapter: {
      name: "unlazy-parallel/wayfinder-2.0",
      version: ADAPTER_VERSION,
      upstream_unlazy_sha: UPSTREAM_UNLAZY_SHA,
    },
    standard_id: manifest.standard_id,
    revision: manifest.revision,
    contract_sha256: contractHash,
    approval: {
      approval_sha256: manifest.integrity.approval_sha256,
      value: manifest.approval.value,
      authority: manifest.approval.authority,
      revision: manifest.approval.revision,
      by: manifest.approval.by,
      at: manifest.approval.at,
      contract_sha256: manifest.approval.contract_sha256,
    },
    source: {
      map: portable(mapPath),
      answer_key: portable(answerPath),
      git_sha: manifest.source?.git_sha ?? null,
      dirty: manifest.source?.dirty ?? null,
      working_tree_sha256: manifest.source?.working_tree_sha256 ?? null,
    },
    criteria: normalizedCriteria(manifest),
    gates_sha256: createHash("sha256").update(gatesText).digest("hex"),
  };
}

function readJson(path, label) {
  try { return JSON.parse(readFileSync(path, "utf8")); }
  catch (error) { die("не удалось прочитать " + label + ": " + error.message, 1); }
}

function choiceRecord(contractHash, executor = "unlazy") {
  return { schema_version: 1, contract_sha256: contractHash, executor };
}

function choiceMatches(actual, contractHash, executor = "unlazy") {
  if (!actual || typeof actual !== "object" || Array.isArray(actual) || Object.getPrototypeOf(actual) !== Object.prototype) {
    return false;
  }
  const keys = Object.keys(actual).sort();
  if (keys.length !== 3 || keys[0] !== "contract_sha256" || keys[1] !== "executor" || keys[2] !== "schema_version") {
    return false;
  }
  return actual.schema_version === 1
    && typeof actual.schema_version === "number"
    && actual.contract_sha256 === contractHash
    && typeof actual.contract_sha256 === "string"
    && actual.executor === executor
    && typeof actual.executor === "string";
}

function choiceFileProblem(path) {
  try {
    const info = lstatSync(path);
    if (info.isSymbolicLink() || !info.isFile()) {
      return "choice.json должен быть обычным нессылочным файлом: " + path;
    }
    return null;
  } catch (error) {
    return "не удалось безопасно проверить choice.json: " + error.message;
  }
}

function ensureRealDirectory(path) {
  mkdirSync(path, { recursive: true, mode: 0o700 });
  const info = lstatSync(path);
  if (info.isSymbolicLink() || !info.isDirectory()) {
    die("каталог реестра должен быть обычным каталогом, а не ссылкой: " + path);
  }
}

const wait = (ms) => new Promise((done) => setTimeout(done, ms));

async function withChoiceLock(root, contractHash, body) {
  const runs = join(root, ".wayfinder-runs");
  const choices = join(runs, "choices");
  const directory = join(choices, contractHash);
  for (const path of [runs, choices, directory]) ensureRealDirectory(path);
  const lockPath = join(directory, "choice.lock");
  const deadline = Date.now() + 10000;
  const token = randomBytes(16).toString("hex");
  let descriptor = null;
  for (;;) {
    try { descriptor = openSync(lockPath, "wx", 0o600); break; }
    catch (error) {
      if (error.code !== "EEXIST") throw error;
      if (Date.now() >= deadline) throw new Error("истекло время ожидания блокировки " + lockPath);
      await wait(20);
    }
  }
  let identified = false;
  try {
    writeFileSync(descriptor, JSON.stringify({ token, pid: process.pid }) + "\n", "utf8");
    identified = true;
    return await body(directory);
  } finally {
    try { closeSync(descriptor); } catch { /* дескриптор уже закрыт */ }
    if (identified) {
      try {
        const owner = JSON.parse(readFileSync(lockPath, "utf8"));
        if (owner.token === token) unlinkSync(lockPath);
      } catch { /* не удалять чужую или уже исчезнувшую блокировку */ }
    }
  }
}

async function claimExecutorChoice(root, contractHash) {
  const expected = choiceRecord(contractHash);
  const result = await withChoiceLock(root, contractHash, async (directory) => {
    const path = join(directory, "choice.json");
    if (existsSync(path)) {
      const fileProblem = choiceFileProblem(path);
      if (fileProblem) return { path, created: false, error: fileProblem };
      let actual;
      try { actual = JSON.parse(readFileSync(path, "utf8")); }
      catch { return { path, created: false, conflict: "с некорректной записью" }; }
      if (!choiceMatches(actual, contractHash)) {
        const selected = actual && typeof actual.executor === "string" ? actual.executor : "неизвестный";
        return { path, created: false, conflict: selected };
      }
      return { path, created: false };
    }
    writeAtomic(path, JSON.stringify(expected, null, 2) + "\n");
    const fileProblem = choiceFileProblem(path);
    if (fileProblem) return { path, created: false, error: fileProblem };
    return { path, created: true };
  });
  if (result.error) die(result.error, 1);
  if (result.conflict) {
    die(`для контракта ${contractHash} уже выбран исполнитель ${result.conflict}; переключение на unlazy запрещено`, 1);
  }
  return result;
}

function verifyExecutorChoice(root, contractHash) {
  const path = join(root, ".wayfinder-runs", "choices", contractHash, "choice.json");
  if (!existsSync(path)) return "отсутствует закреплённый выбор исполнителя: " + path;
  const fileProblem = choiceFileProblem(path);
  if (fileProblem) return fileProblem;
  const actual = readJson(path, "выбор исполнителя");
  if (!choiceMatches(actual, contractHash)) {
    return "выбор исполнителя не совпадает с ожидаемым unlazy для этого контракта";
  }
  return null;
}

function planCoverage(planText, criteria, scopePath) {
  const known = new Set(criteria.map((criterion) => criterion.id));
  const covered = new Map(criteria.map((criterion) => [criterion.id, []]));
  const declaredTasks = new Set();
  const errors = [];
  const lines = String(planText).split(/\r?\n/);
  let fence = null;
  for (let index = 0; index < lines.length; index++) {
    const line = lines[index];
    const marker = line.match(/^( {0,3})(`{3,}|~{3,})/);
    if (marker) {
      if (!fence) fence = marker[2][0];
      else if (marker[2][0] === fence) fence = null;
      continue;
    }
    if (fence) continue;
    for (const declared of line.matchAll(/\bgates\/((?:leaf|node)-[A-Za-z0-9._-]+)\.md\b/g)) {
      declaredTasks.add(declared[1]);
    }
    const match = line.match(/^\s*-\s+((?:leaf|node)-[A-Za-z0-9._-]+)\s+COVERS:\s*(.*?)\s*$/);
    if (!match) continue;
    const task = match[1];
    if (!declaredTasks.has(task)) {
      errors.push(`PLAN, строка ${index + 1}: ${task} отсутствует в дереве как gates/${task}.md`);
    }
    const taskGates = join(scopePath, "gates", task + ".md");
    try {
      const info = lstatSync(taskGates);
      if (info.isSymbolicLink() || !info.isFile()) {
        errors.push(`PLAN, строка ${index + 1}: gates/${task}.md не является обычным файлом ворот`);
      }
    } catch (error) {
      if (error.code === "ENOENT") errors.push(`PLAN, строка ${index + 1}: файл gates/${task}.md не существует`);
      else errors.push(`PLAN, строка ${index + 1}: не удалось проверить gates/${task}.md: ${error.message}`);
    }
    const ids = match[2].split(",").map((item) => item.trim()).filter(Boolean);
    if (!ids.length) errors.push(`PLAN, строка ${index + 1}: у ${task} пустой COVERS`);
    if (ids.length !== new Set(ids).size) errors.push(`PLAN, строка ${index + 1}: ${task} повторяет критерий`);
    for (const id of ids) {
      if (!known.has(id)) errors.push(`PLAN, строка ${index + 1}: ${task} ссылается на неизвестный ${id}`);
      else covered.get(id).push(task);
    }
  }
  for (const [id, tasks] of covered) {
    if (!tasks.length) errors.push(`PLAN не покрывает ${id}; добавьте «- leaf-<id> COVERS: ${id}»`);
  }
  return { covered, errors };
}

const { command, options } = parseArgs(process.argv.slice(2));
const root = resolve(options["--root"] || process.cwd());
try { if (!statSync(root).isDirectory()) die("--root is not a directory: " + root); }
catch (error) { die("не удалось проверить --root: " + error.message); }
const scope = options["--scope"];
const scopeError = validateScopeId(scope);
if (scopeError) die(scopeError);
const mapPath = resolve(root, options["--map"] || ".wayfinder/map.md");
const answerPath = resolve(root, options["--answer-key"] || ".wayfinder/answer-key.md");
const validator = resolve(options["--validator"] || DEFAULT_VALIDATOR);
asRegularFile(mapPath, "карта");
asRegularFile(answerPath, "ключ ответа");
asRegularFile(validator, "валидатор");
const python = findPython(options["--python"]);
const { manifest, contractHash } = validateStandard(python, validator, mapPath, answerPath);
const gatesText = rootGates(manifest, contractHash, {
  scope, root, mapPath, answerPath, validator, python,
});
const generated = parseGates(gatesText);
if (generated.errors.length) die("критерии Wayfinder нельзя представить воротами Unlazy: " + generated.errors.join("; "));
const lock = lockDocument(manifest, contractHash, root, mapPath, answerPath, gatesText);
const scopePath = join(root, ".unlazy", scope);
const gatesPath = join(scopePath, "GATES.md");
const lockPath = join(scopePath, "wayfinder.lock.json");

if (command === "create") {
  if (existsSync(scopePath)) {
    const info = lstatSync(scopePath);
    if (info.isSymbolicLink()) die("область является символической ссылкой, запись запрещена: " + scopePath);
    die("область уже существует; выберите новую или проверьте существующую: " + scopePath, 1);
  }
  const choice = await claimExecutorChoice(root, contractHash);
  writeAtomic(gatesPath, gatesText, { root });
  writeAtomic(lockPath, JSON.stringify(lock, null, 2) + "\n", { root });
  console.log(`СОЗДАНО область=${scope} критериев=${lock.criteria.length} контракт=${contractHash}`);
  console.log((choice.created ? "ЗАКРЕПЛЁН" : "ПОДТВЕРЖДЁН") + " исполнитель=unlazy " + choice.path);
  console.log(gatesPath);
  console.log(lockPath);
  process.exit(0);
}

asRegularFile(gatesPath, "адаптированные корневые ворота");
asRegularFile(lockPath, "lock Wayfinder");
const planPath = join(scopePath, "PLAN.md");
asRegularFile(planPath, "план Unlazy");
const actualGates = readFileSync(gatesPath, "utf8");
const actualLock = readJson(lockPath, "lock Wayfinder");
const errors = [];
const choiceError = verifyExecutorChoice(root, contractHash);
if (choiceError) errors.push(choiceError);
const coverage = planCoverage(readFileSync(planPath, "utf8"), normalizedCriteria(manifest), scopePath);
errors.push(...coverage.errors);
if (JSON.stringify(actualLock) !== JSON.stringify(lock)) errors.push("wayfinder.lock.json разошёлся с проверенным стандартом");
const parsed = parseGates(actualGates);
errors.push(...parsed.errors.map((error) => "некорректный GATES.md: " + error));
const expected = parseGates(gatesText);
const frozen = (gate) => ({
  id: gate.id,
  title: gate.title,
  check: gate.check,
  checkArgv: gate.checkArgv,
  expect: gate.expect,
  expectedExitCode: gate.expectedExitCode,
  cwd: gate.cwd,
  mandatory: gate.mandatory,
  polarity: gate.polarity,
});
if (parsed.gates.length !== expected.gates.length) {
  errors.push(`в GATES.md ${parsed.gates.length} ворот; ожидалось ${expected.gates.length}`);
}
for (let index = 0; index < expected.gates.length; index++) {
  const wanted = expected.gates[index];
  const actual = parsed.gates[index];
  if (!actual || JSON.stringify(frozen(actual)) !== JSON.stringify(frozen(wanted))) {
    errors.push((actual?.id || wanted.id) + ": замороженный договор ворот разошёлся с проверенным стандартом");
  }
}
if (errors.length) {
  for (const error of errors) console.error("  ОШИБКА " + error);
  process.exit(1);
}
console.log(`ПРОВЕРЕНО область=${scope} критериев=${lock.criteria.length} контракт=${contractHash}`);
