#!/usr/bin/env node
// plan-queue.mjs : validate PLAN.md's machine-readable queue and list ready work.
// Zero dependencies. Node 16+.
//
// Usage:
//   node plan-queue.mjs validate PLAN.md
//   node plan-queue.mjs ready PLAN.md [--cap N] [--json]
//
// The queue lives between <!-- unlazy:queue:start --> and
// <!-- unlazy:queue:end --> as a fenced JSON object. The script is deliberately
// read-only: the driver remains responsible for status changes and for appending
// those changes to PLAN.md's status log.

import { readFileSync } from "node:fs";

const VALID_STATUS = new Set(["pending", "running", "verified", "blocked"]);
const VALID_KIND = new Set(["foundation", "leaf", "branch", "integration"]);

function die(message) {
  console.error(`plan-queue: ${message}`);
  process.exit(2);
}

function readQueue(path) {
  let text;
  try { text = readFileSync(path, "utf8"); }
  catch (error) { die(`cannot read ${path}: ${error.message}`); }

  const match = text.match(
    /<!--\s*unlazy:queue:start\s*-->([\s\S]*?)<!--\s*unlazy:queue:end\s*-->/i
  );
  if (!match) die(`${path} has no unlazy queue markers`);

  const raw = match[1].trim()
    .replace(/^```(?:json)?\s*/i, "")
    .replace(/\s*```$/, "");
  try { return JSON.parse(raw); }
  catch (error) { die(`${path} queue is not valid JSON: ${error.message}`); }
}

function normalizeOwnPath(value) {
  const normalized = value.replace(/\\/g, "/").replace(/^\.\//, "");
  const wildcard = normalized.search(/[?*\[]/);
  const base = (wildcard === -1 ? normalized : normalized.slice(0, wildcard))
    .replace(/\/+$/, "");
  return base || ".";
}

function pathsOverlap(a, b) {
  const left = normalizeOwnPath(a);
  const right = normalizeOwnPath(b);
  return left === "." || right === "." || left === right ||
    left.startsWith(`${right}/`) || right.startsWith(`${left}/`);
}

function validate(queue) {
  const errors = [];
  if (!queue || typeof queue !== "object" || Array.isArray(queue)) {
    return ["queue root must be an object"];
  }
  if (!Number.isInteger(queue.parallelism) || queue.parallelism < 1) {
    errors.push("parallelism must be a positive integer");
  }
  if (!Array.isArray(queue.tasks) || queue.tasks.length === 0) {
    errors.push("tasks must be a non-empty array");
    return errors;
  }

  const byId = new Map();
  for (const [index, task] of queue.tasks.entries()) {
    const label = task?.id || `tasks[${index}]`;
    if (!task || typeof task !== "object" || Array.isArray(task)) {
      errors.push(`${label}: task must be an object`);
      continue;
    }
    if (typeof task.id !== "string" || !task.id.trim()) {
      errors.push(`${label}: id must be a non-empty string`);
    } else if (byId.has(task.id)) {
      errors.push(`${task.id}: duplicate id`);
    } else {
      byId.set(task.id, task);
    }
    if (typeof task.title !== "string" || !task.title.trim()) {
      errors.push(`${label}: title must be a non-empty string`);
    }
    if (!VALID_KIND.has(task.kind)) {
      errors.push(`${label}: kind must be foundation, leaf, branch, or integration`);
    }
    if (!VALID_STATUS.has(task.status)) {
      errors.push(`${label}: invalid status ${JSON.stringify(task.status)}`);
    }
    if (!Array.isArray(task.dependsOn) || task.dependsOn.some(x => typeof x !== "string")) {
      errors.push(`${label}: dependsOn must be an array of ids`);
    }
    if (!Array.isArray(task.owns) || task.owns.some(x => typeof x !== "string" || !x.trim())) {
      errors.push(`${label}: owns must be an array of non-empty path patterns`);
    }
    if (typeof task.gates !== "string" || !task.gates.trim()) {
      errors.push(`${label}: gates must name exactly one gates file`);
    }
  }

  for (const task of queue.tasks) {
    if (!task || typeof task.id !== "string" || !Array.isArray(task.dependsOn)) continue;
    for (const dependency of task.dependsOn) {
      if (!byId.has(dependency)) errors.push(`${task.id}: unknown dependency ${dependency}`);
      if (dependency === task.id) errors.push(`${task.id}: task cannot depend on itself`);
    }
  }

  const visiting = new Set();
  const visited = new Set();
  const visit = id => {
    if (visiting.has(id)) { errors.push(`${id}: dependency cycle detected`); return; }
    if (visited.has(id) || !byId.has(id)) return;
    visiting.add(id);
    for (const dependency of byId.get(id).dependsOn || []) visit(dependency);
    visiting.delete(id);
    visited.add(id);
  };
  for (const id of byId.keys()) visit(id);

  const dependsTransitively = (from, target, seen = new Set()) => {
    if (seen.has(from) || !byId.has(from)) return false;
    seen.add(from);
    for (const dependency of byId.get(from).dependsOn || []) {
      if (dependency === target || dependsTransitively(dependency, target, seen)) return true;
    }
    return false;
  };

  for (let i = 0; i < queue.tasks.length; i++) {
    const a = queue.tasks[i];
    if (!a?.id || !Array.isArray(a.owns)) continue;
    for (let j = i + 1; j < queue.tasks.length; j++) {
      const b = queue.tasks[j];
      if (!b?.id || !Array.isArray(b.owns)) continue;
      const ordered = dependsTransitively(a.id, b.id) || dependsTransitively(b.id, a.id);
      if (ordered) continue;
      for (const left of a.owns) {
        for (const right of b.owns) {
          if (pathsOverlap(left, right)) {
            errors.push(
              `${a.id} and ${b.id}: independent ownership overlaps (${left} <> ${right})`
            );
          }
        }
      }
    }
  }
  return [...new Set(errors)];
}

function readyTasks(queue, cap) {
  const byId = new Map(queue.tasks.map(task => [task.id, task]));
  const running = queue.tasks.filter(task => task.status === "running");
  return queue.tasks.filter(task => {
    if (task.status !== "pending") return false;
    if (!task.dependsOn.every(id => byId.get(id)?.status === "verified")) return false;
    return !running.some(active =>
      task.owns.some(left => active.owns.some(right => pathsOverlap(left, right)))
    );
  }).slice(0, cap);
}

const args = process.argv.slice(2);
const command = args[0];
const path = args[1];
if (!command || !path || !["validate", "ready"].includes(command)) {
  die("usage: plan-queue.mjs <validate|ready> PLAN.md [--cap N] [--json]");
}
const queue = readQueue(path);
const errors = validate(queue);
if (errors.length) {
  for (const error of errors) console.error(`  INVALID ${error}`);
  process.exit(2);
}

if (command === "validate") {
  console.log(`PLAN VALID (${queue.tasks.length} tasks, cap ${queue.parallelism})`);
  process.exit(0);
}

const capIndex = args.indexOf("--cap");
const cap = capIndex === -1 ? queue.parallelism : Number(args[capIndex + 1]);
if (!Number.isInteger(cap) || cap < 1) die("--cap must be a positive integer");
const ready = readyTasks(queue, cap);
if (args.includes("--json")) {
  console.log(JSON.stringify(ready, null, 2));
} else {
  console.log(`READY ${ready.length}/${cap}`);
  for (const task of ready) {
    console.log(`  ${task.id}: ${task.title} | gates=${task.gates} | owns=${task.owns.join(",") || "read-only"}`);
  }
}
const unresolved = queue.tasks.filter(task => task.status === "pending");
const running = queue.tasks.filter(task => task.status === "running");
if (!ready.length && unresolved.length && !running.length) {
  console.error(`DEADLOCK: ${unresolved.length} pending task(s), none ready or running`);
  process.exit(1);
}
