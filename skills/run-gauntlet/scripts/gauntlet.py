#!/usr/bin/env python3
"""Детерминированный реестр многоагентного исполнения Gauntlet."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from typing import Any, Iterable


STANDARD_FILES = (".wayfinder/map.md", ".wayfinder/answer-key.md")
ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
SCHEMA_VERSION = 1
OUTPUT_LIMIT = 12_000


class GauntletError(RuntimeError):
    """Ожидаемая ошибка инварианта или входных данных."""


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


def run_process(
    argv: list[str],
    *,
    cwd: Path,
    check: bool = True,
    timeout: int | None = None,
    text: bool = True,
) -> subprocess.CompletedProcess[Any]:
    try:
        completed = subprocess.run(
            argv,
            cwd=str(cwd),
            check=False,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=text,
            shell=False,
            timeout=timeout,
        )
    except FileNotFoundError as exc:
        raise GauntletError(f"Команда не найдена: {argv[0]}") from exc
    except subprocess.TimeoutExpired as exc:
        raise GauntletError(f"Превышено время выполнения: {argv!r}") from exc
    if check and completed.returncode != 0:
        stderr = completed.stderr if text else completed.stderr.decode("utf-8", "replace")
        stdout = completed.stdout if text else completed.stdout.decode("utf-8", "replace")
        detail = (stderr or stdout).strip()
        raise GauntletError(
            f"Команда завершилась с кодом {completed.returncode}: {argv!r}"
            + (f"\n{detail}" if detail else "")
        )
    return completed


def git(repo: Path, *args: str, check: bool = True, text: bool = True) -> subprocess.CompletedProcess[Any]:
    return run_process(["git", "-C", str(repo), *args], cwd=repo, check=check, text=text)


def discover_repo(path: str | None) -> Path:
    candidate = Path(path or os.getcwd()).resolve()
    result = run_process(
        ["git", "-C", str(candidate), "rev-parse", "--show-toplevel"],
        cwd=candidate,
        check=False,
    )
    if result.returncode != 0:
        raise GauntletError(f"Не найден Git-репозиторий для {candidate}")
    return Path(result.stdout.strip()).resolve()


def read_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise GauntletError(f"Файл не найден: {path}") from exc
    except json.JSONDecodeError as exc:
        raise GauntletError(f"Некорректный JSON {path}: {exc}") from exc


def atomic_write_json(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    fd, temporary = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as stream:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def manifest_path(repo: Path, run_id: str) -> Path:
    validate_id(run_id, "идентификатор запуска")
    return repo / ".gauntlet" / "runs" / run_id / "manifest.json"


def validate_id(value: str, label: str) -> None:
    if not ID_RE.fullmatch(value):
        raise GauntletError(
            f"Некорректный {label}: {value!r}. Разрешены латинские буквы, цифры, точка, '_' и '-'."
        )


def load_manifest(repo: Path, run_id: str) -> tuple[Path, dict[str, Any]]:
    path = manifest_path(repo, run_id)
    value = read_json(path)
    if not isinstance(value, dict) or value.get("schema_version") != SCHEMA_VERSION:
        raise GauntletError(f"Неподдерживаемая версия манифеста: {path}")
    return path, value


def main_status(repo: Path) -> str:
    # Реестр и управляемые worktree изменяются штатно; пользовательские файлы — нет.
    result = git(
        repo,
        "status",
        "--porcelain=v1",
        "--untracked-files=all",
        "--",
        ".",
        ":(exclude).gauntlet",
        ":(exclude).gauntlet/**",
    )
    return result.stdout


def hash_parts(parts: Iterable[tuple[str, bytes]]) -> str:
    digest = hashlib.sha256()
    digest.update(b"GAUNTLET-STANDARD-v1\0")
    for name, content in parts:
        digest.update(name.encode("utf-8"))
        digest.update(b"\0")
        digest.update(str(len(content)).encode("ascii"))
        digest.update(b"\0")
        digest.update(content)
        digest.update(b"\0")
    return digest.hexdigest()


def standard_hash_worktree(repo: Path) -> str:
    parts: list[tuple[str, bytes]] = []
    for relative in STANDARD_FILES:
        path = repo / relative
        if not path.is_file():
            raise GauntletError(f"Отсутствует файл стандарта: {relative}")
        # hash-object применяет те же фильтры Git (включая нормализацию EOL),
        # поэтому один стандарт получает одинаковый хеш на Windows и Unix.
        result = git(repo, "hash-object", "--path", relative, "--", relative)
        parts.append((relative, result.stdout.strip().encode("ascii")))
    return hash_parts(parts)


def standard_hash_commit(repo: Path, sha: str) -> str:
    parts: list[tuple[str, bytes]] = []
    for relative in STANDARD_FILES:
        result = git(repo, "rev-parse", "--verify", f"{sha}:{relative}", check=False)
        if result.returncode != 0:
            raise GauntletError(f"В коммите {sha} отсутствует {relative}")
        parts.append((relative, result.stdout.strip().encode("ascii")))
    return hash_parts(parts)


def assert_clean_standard_at_init(repo: Path, head: str) -> str:
    for relative in STANDARD_FILES:
        tracked = git(repo, "ls-files", "--error-unmatch", "--", relative, check=False)
        if tracked.returncode != 0:
            raise GauntletError(f"Файл стандарта не закоммичен: {relative}")
    current = standard_hash_worktree(repo)
    committed = standard_hash_commit(repo, head)
    if current != committed:
        raise GauntletError("Текущие файлы .wayfinder отличаются от исходного коммита")
    return current


def guard(repo: Path, manifest: dict[str, Any]) -> None:
    head = git(repo, "rev-parse", "HEAD").stdout.strip()
    if head != manifest["baseline_sha"]:
        raise GauntletError(
            f"Изменился HEAD главного рабочего дерева: ожидался {manifest['baseline_sha']}, получен {head}"
        )
    current_hash = standard_hash_worktree(repo)
    if current_hash != manifest["standard_hash"]:
        raise GauntletError("Замороженный стандарт .wayfinder был изменён")
    status = main_status(repo)
    if status != manifest["main_status"]:
        raise GauntletError("Изменился снимок главного рабочего дерева вне .gauntlet:\n" + status)
    if standard_hash_commit(repo, head) != manifest["standard_hash"]:
        raise GauntletError("Исходный коммит больше не соответствует стандарту запуска")


def normalize_allowed_path(value: Any) -> str:
    if not isinstance(value, str) or not value.strip():
        raise GauntletError("allowed_paths должен содержать непустые строки")
    value = value.strip().replace("\\", "/")
    is_directory = value.endswith("/")
    raw = value[:-1] if is_directory else value
    path = PurePosixPath(raw)
    if path.is_absolute() or raw in ("", ".") or ".." in path.parts:
        raise GauntletError(f"Опасный или неоднозначный путь владения: {value!r}")
    normalized = path.as_posix() + ("/" if is_directory else "")
    if normalized == ".wayfinder/" or normalized.startswith(".wayfinder/"):
        raise GauntletError(".wayfinder не может принадлежать исполнительной задаче")
    if normalized == ".gauntlet/" or normalized.startswith(".gauntlet/"):
        raise GauntletError(".gauntlet зарезервирован реестром")
    return normalized


def path_allows(owner: str, changed: str) -> bool:
    return changed.startswith(owner) if owner.endswith("/") else changed == owner


def paths_overlap(first: str, second: str) -> bool:
    if first.endswith("/"):
        return second.startswith(first) or (second.endswith("/") and first.startswith(second))
    if second.endswith("/"):
        return first.startswith(second)
    return first == second


def validate_commands(value: Any, label: str) -> list[list[str]]:
    if not isinstance(value, list):
        raise GauntletError(f"{label} должен быть массивом массивов аргументов")
    result: list[list[str]] = []
    for index, command in enumerate(value):
        if not isinstance(command, list) or not command:
            raise GauntletError(f"{label}[{index}] должен быть непустым массивом")
        if any(not isinstance(part, str) or not part or "\0" in part for part in command):
            raise GauntletError(f"{label}[{index}] содержит недопустимый аргумент")
        result.append(command)
    return result


def validate_string_list(value: Any, label: str) -> list[str]:
    if not isinstance(value, list) or any(not isinstance(item, str) or not item for item in value):
        raise GauntletError(f"{label} должен быть массивом непустых строк")
    if len(value) != len(set(value)):
        raise GauntletError(f"{label} содержит повторы")
    return list(value)


def reachable(tasks: dict[str, dict[str, Any]], source: str, target: str) -> bool:
    todo = list(tasks[source]["depends_on"])
    visited: set[str] = set()
    while todo:
        current = todo.pop()
        if current == target:
            return True
        if current not in visited:
            visited.add(current)
            todo.extend(tasks[current]["depends_on"])
    return False


def validate_plan(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise GauntletError("Корень plan.json должен быть объектом")
    tests = validate_commands(raw.get("tests", []), "tests")
    timeout = raw.get("test_timeout_seconds", 600)
    if not isinstance(timeout, int) or isinstance(timeout, bool) or not 1 <= timeout <= 3600:
        raise GauntletError("test_timeout_seconds должен быть целым числом от 1 до 3600")

    criteria_raw = raw.get("criteria")
    if not isinstance(criteria_raw, list) or not criteria_raw:
        raise GauntletError("criteria должен быть непустым массивом")
    criteria: list[dict[str, str]] = []
    criterion_ids: set[str] = set()
    for item in criteria_raw:
        if not isinstance(item, dict):
            raise GauntletError("Каждый критерий должен быть объектом")
        criterion_id = item.get("id")
        description = item.get("description")
        if not isinstance(criterion_id, str):
            raise GauntletError("Критерий не имеет строкового id")
        validate_id(criterion_id, "id критерия")
        if criterion_id in criterion_ids:
            raise GauntletError(f"Повтор критерия: {criterion_id}")
        if not isinstance(description, str) or not description.strip():
            raise GauntletError(f"Критерий {criterion_id} не имеет описания")
        criterion_ids.add(criterion_id)
        criteria.append({"id": criterion_id, "description": description.strip()})

    tasks_raw = raw.get("tasks")
    if not isinstance(tasks_raw, list) or not tasks_raw:
        raise GauntletError("tasks должен быть непустым массивом")
    tasks: dict[str, dict[str, Any]] = {}
    for item in tasks_raw:
        if not isinstance(item, dict):
            raise GauntletError("Каждая задача должна быть объектом")
        task_id = item.get("id")
        if not isinstance(task_id, str):
            raise GauntletError("Задача не имеет строкового id")
        validate_id(task_id, "id задачи")
        if task_id in tasks:
            raise GauntletError(f"Повтор задачи: {task_id}")
        description = item.get("description")
        if not isinstance(description, str) or not description.strip():
            raise GauntletError(f"Задача {task_id} не имеет описания")
        dependencies = validate_string_list(item.get("depends_on"), f"{task_id}.depends_on")
        task_criteria = validate_string_list(item.get("criteria"), f"{task_id}.criteria")
        if not task_criteria:
            raise GauntletError(f"Задача {task_id} не связана ни с одним критерием")
        unknown_criteria = set(task_criteria) - criterion_ids
        if unknown_criteria:
            raise GauntletError(f"Задача {task_id} ссылается на неизвестные критерии: {sorted(unknown_criteria)}")
        paths_raw = item.get("allowed_paths")
        if not isinstance(paths_raw, list) or not paths_raw:
            raise GauntletError(f"{task_id}.allowed_paths должен быть непустым массивом")
        allowed_paths = [normalize_allowed_path(value) for value in paths_raw]
        if len(allowed_paths) != len(set(allowed_paths)):
            raise GauntletError(f"{task_id}.allowed_paths содержит повторы")
        tasks[task_id] = {
            "id": task_id,
            "description": description.strip(),
            "depends_on": dependencies,
            "criteria": task_criteria,
            "allowed_paths": allowed_paths,
            "interface_ownership": validate_string_list(
                item.get("interface_ownership"), f"{task_id}.interface_ownership"
            ),
            "resource_ownership": validate_string_list(
                item.get("resource_ownership"), f"{task_id}.resource_ownership"
            ),
            "tests": validate_commands(item.get("tests", []), f"{task_id}.tests"),
        }

    for task_id, task in tasks.items():
        unknown = set(task["depends_on"]) - set(tasks)
        if unknown:
            raise GauntletError(f"Задача {task_id} зависит от неизвестных задач: {sorted(unknown)}")
        if task_id in task["depends_on"]:
            raise GauntletError(f"Задача {task_id} зависит от себя")

    visiting: set[str] = set()
    visited: set[str] = set()

    def visit(task_id: str) -> None:
        if task_id in visiting:
            raise GauntletError(f"Обнаружен цикл зависимостей около {task_id}")
        if task_id in visited:
            return
        visiting.add(task_id)
        for dependency in tasks[task_id]["depends_on"]:
            visit(dependency)
        visiting.remove(task_id)
        visited.add(task_id)

    for task_id in tasks:
        visit(task_id)

    assigned = {criterion for task in tasks.values() for criterion in task["criteria"]}
    missing = criterion_ids - assigned
    if missing:
        raise GauntletError(f"Критерии не назначены задачам: {sorted(missing)}")

    task_ids = list(tasks)
    for index, first_id in enumerate(task_ids):
        for second_id in task_ids[index + 1 :]:
            if reachable(tasks, first_id, second_id) or reachable(tasks, second_id, first_id):
                continue
            first = tasks[first_id]
            second = tasks[second_id]
            for first_path in first["allowed_paths"]:
                for second_path in second["allowed_paths"]:
                    if paths_overlap(first_path, second_path):
                        raise GauntletError(
                            f"Параллельные задачи {first_id} и {second_id} имеют пересекающиеся пути: "
                            f"{first_path!r} и {second_path!r}"
                        )
            for field in ("interface_ownership", "resource_ownership"):
                overlap = set(first[field]) & set(second[field])
                if overlap:
                    raise GauntletError(
                        f"Параллельные задачи {first_id} и {second_id} делят {field}: {sorted(overlap)}"
                    )

    return {
        "tests": tests,
        "test_timeout_seconds": timeout,
        "criteria": criteria,
        "tasks": [tasks[task_id] for task_id in tasks],
    }


def task_by_id(manifest: dict[str, Any], task_id: str) -> dict[str, Any]:
    for task in manifest["tasks"]:
        if task["id"] == task_id:
            return task
    raise GauntletError(f"Неизвестная задача: {task_id}")


def test_commands(manifest: dict[str, Any], task: dict[str, Any] | None = None) -> list[list[str]]:
    commands = list(manifest["plan"]["tests"])
    if task is not None:
        commands.extend(task["spec"]["tests"])
    result: list[list[str]] = []
    seen: set[tuple[str, ...]] = set()
    for command in commands:
        key = tuple(command)
        if key not in seen:
            seen.add(key)
            result.append(command)
    return result


def execute_tests(commands: list[list[str]], cwd: Path, timeout: int) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    for command in commands:
        started = now()
        try:
            completed = run_process(command, cwd=cwd, check=False, timeout=timeout)
            record = {
                "argv": command,
                "started_at": started,
                "finished_at": now(),
                "returncode": completed.returncode,
                "stdout": completed.stdout[-OUTPUT_LIMIT:],
                "stderr": completed.stderr[-OUTPUT_LIMIT:],
            }
        except GauntletError as exc:
            record = {
                "argv": command,
                "started_at": started,
                "finished_at": now(),
                "returncode": -1,
                "stdout": "",
                "stderr": str(exc),
            }
        records.append(record)
        if record["returncode"] != 0:
            break
    return records


def tests_pass(records: list[dict[str, Any]]) -> bool:
    return all(record["returncode"] == 0 for record in records)


def is_ancestor(repo: Path, ancestor: str, descendant: str) -> bool:
    return git(repo, "merge-base", "--is-ancestor", ancestor, descendant, check=False).returncode == 0


def resolve_commit(repo: Path, value: str) -> str:
    result = git(repo, "rev-parse", "--verify", f"{value}^{{commit}}", check=False)
    if result.returncode != 0:
        raise GauntletError(f"Не найден коммит: {value}")
    return result.stdout.strip()


def assert_task_worktree_clean(task: dict[str, Any]) -> Path:
    worktree = Path(task["worktree"])
    if not worktree.is_dir():
        raise GauntletError(f"Рабочее дерево задачи отсутствует: {worktree}")
    status = git(worktree, "status", "--porcelain=v1", "--untracked-files=all").stdout
    if status:
        raise GauntletError(f"Рабочее дерево задачи {task['id']} содержит незакоммиченные изменения:\n{status}")
    return worktree


def changed_paths(repo: Path, base: str, commit: str) -> list[str]:
    result = git(repo, "diff", "--name-only", "-z", base, commit)
    return [item for item in result.stdout.split("\0") if item]


def update_ready(manifest: dict[str, Any]) -> None:
    states = {task["id"]: task["state"] for task in manifest["tasks"]}
    for task in manifest["tasks"]:
        if task["state"] == "pending" and all(states[dependency] == "integrated" for dependency in task["spec"]["depends_on"]):
            task["state"] = "ready"
            task["ready_at"] = now()


def cmd_init(args: argparse.Namespace) -> None:
    repo = discover_repo(args.repo)
    path = manifest_path(repo, args.run_id)
    if path.exists():
        raise GauntletError(f"Запуск уже существует: {args.run_id}")
    status = main_status(repo)
    if status:
        raise GauntletError("Главное рабочее дерево должно быть чистым вне .gauntlet:\n" + status)
    head = git(repo, "rev-parse", "HEAD").stdout.strip()
    standard_hash = assert_clean_standard_at_init(repo, head)
    plan_path = Path(args.plan).resolve()
    plan = validate_plan(read_json(plan_path))
    plan_hash = hashlib.sha256(
        json.dumps(plan, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    tasks: list[dict[str, Any]] = []
    for spec in plan["tasks"]:
        tasks.append(
            {
                "id": spec["id"],
                "spec": spec,
                "state": "ready" if not spec["depends_on"] else "pending",
                "reviews": [],
                "submissions": [],
                "integration_attempts": [],
            }
        )
    manifest = {
        "schema_version": SCHEMA_VERSION,
        "run_id": args.run_id,
        "state": "active",
        "created_at": now(),
        "repo": str(repo),
        "baseline_sha": head,
        "main_status": status,
        "standard_files": list(STANDARD_FILES),
        "standard_hash": standard_hash,
        "plan_hash": plan_hash,
        "plan": plan,
        "tasks": tasks,
        "integration": {
            "branch": f"integration/{args.run_id}",
            "worktree": None,
            "integrator": None,
            "head": head,
            "integrated_tasks": [],
        },
        "evidence": [],
        "final_test_runs": [],
    }
    atomic_write_json(path, manifest)
    print(json.dumps({"run_id": args.run_id, "baseline_sha": head, "standard_hash": standard_hash}, ensure_ascii=False))


def cmd_status(args: argparse.Namespace) -> None:
    repo = discover_repo(args.repo)
    _, manifest = load_manifest(repo, args.run_id)
    guard(repo, manifest)
    summary = {
        "run_id": manifest["run_id"],
        "state": manifest["state"],
        "baseline_sha": manifest["baseline_sha"],
        "standard_hash": manifest["standard_hash"],
        "integration": manifest["integration"],
        "tasks": [{"id": task["id"], "state": task["state"]} for task in manifest["tasks"]],
        "current_evidence": sum(
            1 for item in manifest["evidence"] if item["sha"] == manifest["integration"]["head"]
        ),
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2))


def cmd_prepare(args: argparse.Namespace) -> None:
    repo = discover_repo(args.repo)
    path, manifest = load_manifest(repo, args.run_id)
    guard(repo, manifest)
    if manifest["state"] != "active":
        raise GauntletError("Запуск уже закрыт для новых задач")
    task = task_by_id(manifest, args.task)
    if task["state"] != "ready":
        raise GauntletError(f"Задача {args.task} не готова, текущее состояние: {task['state']}")
    dependencies = [task_by_id(manifest, value) for value in task["spec"]["depends_on"]]
    if any(item["state"] != "integrated" for item in dependencies):
        raise GauntletError("Не все предшественники интегрированы")
    base = manifest["integration"]["head"] if dependencies else manifest["baseline_sha"]
    for dependency in dependencies:
        if not is_ancestor(repo, dependency["integration_sha"], base):
            raise GauntletError(f"Исходный SHA не содержит предшественника {dependency['id']}")
    branch = f"gauntlet/{args.run_id}/{task['id']}"
    worktree = repo / ".gauntlet" / "worktrees" / args.run_id / task["id"]
    if worktree.exists():
        raise GauntletError(f"Путь рабочего дерева уже существует: {worktree}")
    if git(repo, "show-ref", "--verify", "--quiet", f"refs/heads/{branch}", check=False).returncode == 0:
        raise GauntletError(f"Ветка уже существует: {branch}")
    worktree.parent.mkdir(parents=True, exist_ok=True)
    git(repo, "worktree", "add", "-b", branch, str(worktree), base)
    task.update(
        {
            "state": "working",
            "builder": args.builder,
            "branch": branch,
            "worktree": str(worktree.resolve()),
            "base_sha": base,
            "prepared_at": now(),
        }
    )
    atomic_write_json(path, manifest)
    print(json.dumps({"task": task["id"], "branch": branch, "worktree": str(worktree), "base_sha": base}, ensure_ascii=False))


def cmd_submit(args: argparse.Namespace) -> None:
    repo = discover_repo(args.repo)
    path, manifest = load_manifest(repo, args.run_id)
    guard(repo, manifest)
    task = task_by_id(manifest, args.task)
    if task["state"] not in {"working", "submitted", "reviewed", "review_failed"}:
        raise GauntletError(f"Нельзя представить задачу из состояния {task['state']}")
    worktree = assert_task_worktree_clean(task)
    commit = resolve_commit(repo, args.commit)
    branch_head = git(worktree, "rev-parse", "HEAD").stdout.strip()
    if branch_head != commit:
        raise GauntletError(f"Коммит {commit} не является HEAD рабочего дерева задачи ({branch_head})")
    if not is_ancestor(repo, task["base_sha"], commit):
        raise GauntletError("Кандидат не происходит от назначенного исходного SHA")
    if standard_hash_commit(repo, commit) != manifest["standard_hash"]:
        raise GauntletError("Кандидат изменяет замороженный стандарт .wayfinder")
    changed = changed_paths(repo, task["base_sha"], commit)
    if not changed:
        raise GauntletError("Кандидат не содержит изменений")
    forbidden = [
        item
        for item in changed
        if not any(path_allows(owner, item) for owner in task["spec"]["allowed_paths"])
    ]
    if forbidden:
        raise GauntletError(f"Кандидат вышел за разрешённые пути: {forbidden}")
    records = execute_tests(
        test_commands(manifest, task), worktree, manifest["plan"]["test_timeout_seconds"]
    )
    submission = {
        "sha": commit,
        "base_sha": task["base_sha"],
        "changed_paths": changed,
        "test_runs": records,
        "submitted_at": now(),
    }
    task["submissions"].append(submission)
    if not tests_pass(records):
        atomic_write_json(path, manifest)
        raise GauntletError("Проверки кандидата не прошли")
    task["submitted_sha"] = commit
    task["state"] = "submitted"
    task["submitted_at"] = now()
    atomic_write_json(path, manifest)
    print(json.dumps({"task": task["id"], "sha": commit, "changed_paths": changed}, ensure_ascii=False))


def validate_findings(value: Any) -> list[dict[str, str]]:
    if not isinstance(value, list):
        raise GauntletError("Файл находок должен содержать JSON-массив")
    result: list[dict[str, str]] = []
    for item in value:
        if not isinstance(item, dict):
            raise GauntletError("Каждая находка должна быть объектом")
        normalized: dict[str, str] = {}
        for field in ("id", "severity", "summary", "evidence"):
            raw = item.get(field)
            if not isinstance(raw, str) or not raw.strip():
                raise GauntletError(f"Находка не имеет непустого поля {field}")
            normalized[field] = raw.strip()
        result.append(normalized)
    return result


def cmd_review_record(args: argparse.Namespace) -> None:
    repo = discover_repo(args.repo)
    path, manifest = load_manifest(repo, args.run_id)
    guard(repo, manifest)
    task = task_by_id(manifest, args.task)
    if task["state"] not in {"submitted", "review_failed"}:
        raise GauntletError(f"Задача не ожидает проверки: {task['state']}")
    if args.reviewer == task["builder"]:
        raise GauntletError("Создатель не может быть критиком собственной задачи")
    used_sessions = {review["critic_session"] for item in manifest["tasks"] for review in item["reviews"]}
    if args.critic_session in used_sessions:
        raise GauntletError("Сеанс критика уже использовался; требуется свежий сеанс")
    worktree = assert_task_worktree_clean(task)
    if git(worktree, "rev-parse", "HEAD").stdout.strip() != task["submitted_sha"]:
        raise GauntletError("HEAD задачи изменился после submit; требуется новый submit")
    if standard_hash_commit(repo, task["submitted_sha"]) != manifest["standard_hash"]:
        raise GauntletError("Проверяемый SHA не соответствует стандарту")
    findings = validate_findings(read_json(Path(args.findings).resolve())) if args.findings else []
    if args.verdict == "pass" and findings:
        raise GauntletError("Успешный вердикт не может содержать открытые находки")
    if args.verdict == "fail" and not findings:
        raise GauntletError("Провальный вердикт должен содержать хотя бы одну находку")
    review = {
        "sha": task["submitted_sha"],
        "reviewer": args.reviewer,
        "critic_session": args.critic_session,
        "verdict": args.verdict,
        "findings": findings,
        "recorded_at": now(),
    }
    task["reviews"].append(review)
    task["state"] = "reviewed" if args.verdict == "pass" else "review_failed"
    atomic_write_json(path, manifest)
    print(json.dumps({"task": task["id"], "sha": task["submitted_sha"], "verdict": args.verdict}, ensure_ascii=False))


def cmd_accept(args: argparse.Namespace) -> None:
    repo = discover_repo(args.repo)
    path, manifest = load_manifest(repo, args.run_id)
    guard(repo, manifest)
    task = task_by_id(manifest, args.task)
    if task["state"] != "reviewed" or not task["reviews"]:
        raise GauntletError("Задача не имеет успешной независимой проверки")
    latest = task["reviews"][-1]
    if latest["sha"] != task["submitted_sha"] or latest["verdict"] != "pass":
        raise GauntletError("Успешная проверка относится не к текущему SHA")
    worktree = assert_task_worktree_clean(task)
    if git(worktree, "rev-parse", "HEAD").stdout.strip() != task["submitted_sha"]:
        raise GauntletError("SHA изменился после проверки")
    task["state"] = "accepted"
    task["accepted_at"] = now()
    atomic_write_json(path, manifest)
    print(json.dumps({"task": task["id"], "sha": task["submitted_sha"], "state": "accepted"}, ensure_ascii=False))


def ensure_integration_worktree(repo: Path, manifest: dict[str, Any]) -> Path:
    integration = manifest["integration"]
    if integration["worktree"]:
        worktree = Path(integration["worktree"])
        if not worktree.is_dir():
            raise GauntletError(f"Интеграционное рабочее дерево отсутствует: {worktree}")
        return worktree
    worktree = repo / ".gauntlet" / "worktrees" / manifest["run_id"] / "integration"
    if worktree.exists():
        raise GauntletError(f"Путь интеграционного дерева уже существует: {worktree}")
    branch = integration["branch"]
    if git(repo, "show-ref", "--verify", "--quiet", f"refs/heads/{branch}", check=False).returncode == 0:
        raise GauntletError(f"Интеграционная ветка уже существует вне реестра: {branch}")
    worktree.parent.mkdir(parents=True, exist_ok=True)
    git(repo, "worktree", "add", "-b", branch, str(worktree), manifest["baseline_sha"])
    integration["worktree"] = str(worktree.resolve())
    return worktree


def abort_merge(worktree: Path) -> None:
    git(worktree, "merge", "--abort", check=False)


def cmd_integrate(args: argparse.Namespace) -> None:
    repo = discover_repo(args.repo)
    path, manifest = load_manifest(repo, args.run_id)
    guard(repo, manifest)
    task = task_by_id(manifest, args.task)
    if task["state"] != "accepted":
        raise GauntletError(f"Интегрировать можно только принятую задачу, сейчас: {task['state']}")
    for dependency_id in task["spec"]["depends_on"]:
        dependency = task_by_id(manifest, dependency_id)
        if dependency["state"] != "integrated":
            raise GauntletError(f"Предшественник {dependency_id} ещё не интегрирован")
    integration = manifest["integration"]
    if integration["integrator"] not in (None, args.integrator):
        raise GauntletError(
            f"Интеграционной веткой владеет другой интегратор: {integration['integrator']}"
        )
    worktree = ensure_integration_worktree(repo, manifest)
    integration["integrator"] = args.integrator
    current = git(worktree, "rev-parse", "HEAD").stdout.strip()
    if current != integration["head"]:
        raise GauntletError(f"Интеграционный SHA изменился вне реестра: {current}")
    status = git(worktree, "status", "--porcelain=v1", "--untracked-files=all").stdout
    if status:
        raise GauntletError("Интеграционное рабочее дерево не чисто:\n" + status)
    source = task["submitted_sha"]
    if standard_hash_commit(repo, source) != manifest["standard_hash"]:
        raise GauntletError("Принятый SHA больше не соответствует стандарту")
    if is_ancestor(repo, source, current):
        raise GauntletError("Коммит задачи уже входит в интеграционную ветку вне учёта реестра")
    attempt: dict[str, Any] = {"source_sha": source, "base_sha": current, "started_at": now()}
    merge = git(worktree, "merge", "--no-ff", "--no-commit", source, check=False)
    if merge.returncode != 0:
        attempt.update({"result": "conflict", "finished_at": now(), "stderr": merge.stderr[-OUTPUT_LIMIT:]})
        task["integration_attempts"].append(attempt)
        abort_merge(worktree)
        atomic_write_json(path, manifest)
        raise GauntletError("Слияние конфликтует; интегратор не должен исправлять смысловой конфликт")
    records = execute_tests(
        test_commands(manifest, task), worktree, manifest["plan"]["test_timeout_seconds"]
    )
    attempt["test_runs"] = records
    if not tests_pass(records):
        attempt.update({"result": "tests_failed", "finished_at": now()})
        task["integration_attempts"].append(attempt)
        abort_merge(worktree)
        atomic_write_json(path, manifest)
        raise GauntletError("Проверки после слияния не прошли; попытка отменена")
    unstaged = git(worktree, "diff", "--name-only").stdout.strip()
    untracked = git(worktree, "ls-files", "--others", "--exclude-standard").stdout.strip()
    if unstaged or untracked:
        attempt.update({"result": "tests_modified_tree", "finished_at": now()})
        task["integration_attempts"].append(attempt)
        abort_merge(worktree)
        atomic_write_json(path, manifest)
        raise GauntletError("Проверки изменили интеграционное рабочее дерево; требуется разбор")
    commit = git(
        worktree,
        "-c",
        "user.name=Gauntlet Integrator",
        "-c",
        "user.email=gauntlet@local.invalid",
        "commit",
        "-m",
        f"Интегрировать задачу {task['id']}",
    )
    new_head = git(worktree, "rev-parse", "HEAD").stdout.strip()
    if standard_hash_commit(repo, new_head) != manifest["standard_hash"]:
        raise GauntletError("Интеграционный коммит изменил стандарт")
    attempt.update({"result": "integrated", "finished_at": now(), "integration_sha": new_head})
    task["integration_attempts"].append(attempt)
    task["state"] = "integrated"
    task["integration_sha"] = new_head
    task["integrated_at"] = now()
    integration["head"] = new_head
    integration["integrated_tasks"].append(task["id"])
    update_ready(manifest)
    atomic_write_json(path, manifest)
    print(json.dumps({"task": task["id"], "integration_sha": new_head, "branch": integration["branch"]}, ensure_ascii=False))


def cmd_evidence_record(args: argparse.Namespace) -> None:
    repo = discover_repo(args.repo)
    path, manifest = load_manifest(repo, args.run_id)
    guard(repo, manifest)
    criterion_ids = {item["id"] for item in manifest["plan"]["criteria"]}
    if args.criterion not in criterion_ids:
        raise GauntletError(f"Неизвестный критерий: {args.criterion}")
    if not args.summary.strip() or not args.reference.strip() or not args.recorded_by.strip():
        raise GauntletError("Свидетельство требует summary, reference и recorded-by")
    integration = manifest["integration"]
    if not integration["worktree"]:
        raise GauntletError("Интеграционная ветка ещё не создана")
    worktree = Path(integration["worktree"])
    current = git(worktree, "rev-parse", "HEAD").stdout.strip()
    if current != integration["head"]:
        raise GauntletError("Интеграционный SHA изменился вне реестра")
    evidence = {
        "criterion": args.criterion,
        "kind": args.kind,
        "summary": args.summary.strip(),
        "reference": args.reference.strip(),
        "recorded_by": args.recorded_by.strip(),
        "sha": current,
        "recorded_at": now(),
    }
    manifest["evidence"].append(evidence)
    atomic_write_json(path, manifest)
    print(json.dumps(evidence, ensure_ascii=False))


def cmd_finalize(args: argparse.Namespace) -> None:
    repo = discover_repo(args.repo)
    path, manifest = load_manifest(repo, args.run_id)
    guard(repo, manifest)
    if manifest["state"] != "active":
        raise GauntletError(f"Запуск уже находится в состоянии {manifest['state']}")
    incomplete = [task["id"] for task in manifest["tasks"] if task["state"] != "integrated"]
    if incomplete:
        raise GauntletError(f"Не все задачи интегрированы: {incomplete}")
    integration = manifest["integration"]
    if not integration["worktree"]:
        raise GauntletError("Нет интеграционного рабочего дерева")
    worktree = Path(integration["worktree"])
    current = git(worktree, "rev-parse", "HEAD").stdout.strip()
    if current != integration["head"]:
        raise GauntletError("Интеграционная ветка изменилась после последней учтённой операции")
    if git(worktree, "status", "--porcelain=v1", "--untracked-files=all").stdout:
        raise GauntletError("Интеграционное рабочее дерево не чисто")
    if standard_hash_commit(repo, current) != manifest["standard_hash"]:
        raise GauntletError("Финальный SHA не соответствует замороженному стандарту")
    criteria = {item["id"] for item in manifest["plan"]["criteria"]}
    evidenced = {item["criterion"] for item in manifest["evidence"] if item["sha"] == current}
    missing = criteria - evidenced
    if missing:
        raise GauntletError(f"На текущем SHA нет свидетельств для критериев: {sorted(missing)}")
    records = execute_tests(
        test_commands(manifest), worktree, manifest["plan"]["test_timeout_seconds"]
    )
    manifest["final_test_runs"] = records
    if not tests_pass(records):
        atomic_write_json(path, manifest)
        raise GauntletError("Финальные общие проверки не прошли")
    if git(worktree, "status", "--porcelain=v1", "--untracked-files=all").stdout:
        atomic_write_json(path, manifest)
        raise GauntletError("Финальные проверки изменили рабочее дерево")
    manifest["state"] = "awaiting_human_approval"
    manifest["finalized_at"] = now()
    manifest["final_sha"] = current
    atomic_write_json(path, manifest)
    print(
        json.dumps(
            {
                "run_id": manifest["run_id"],
                "state": manifest["state"],
                "branch": integration["branch"],
                "sha": current,
                "main_merged": False,
            },
            ensure_ascii=False,
        )
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Реестр исполнения Gauntlet")
    parser.add_argument("--repo", help="Путь внутри главного рабочего дерева Git; по умолчанию текущий каталог")
    subparsers = parser.add_subparsers(dest="command", required=True)

    init = subparsers.add_parser("init", help="Создать запуск и проверить план")
    init.add_argument("--run-id", required=True)
    init.add_argument("--plan", required=True)
    init.set_defaults(handler=cmd_init)

    status = subparsers.add_parser("status", help="Показать проверенное состояние запуска")
    status.add_argument("--run-id", required=True)
    status.set_defaults(handler=cmd_status)

    prepare = subparsers.add_parser("prepare", help="Создать ветку и рабочее дерево готовой задачи")
    prepare.add_argument("--run-id", required=True)
    prepare.add_argument("--task", required=True)
    prepare.add_argument("--builder", required=True)
    prepare.set_defaults(handler=cmd_prepare)

    submit = subparsers.add_parser("submit", help="Проверить кандидат создателя")
    submit.add_argument("--run-id", required=True)
    submit.add_argument("--task", required=True)
    submit.add_argument("--commit", required=True)
    submit.set_defaults(handler=cmd_submit)

    review = subparsers.add_parser("review-record", help="Записать независимую проверку")
    review.add_argument("--run-id", required=True)
    review.add_argument("--task", required=True)
    review.add_argument("--reviewer", required=True)
    review.add_argument("--critic-session", required=True)
    review.add_argument("--verdict", choices=("pass", "fail"), required=True)
    review.add_argument("--findings", help="JSON-массив находок для verdict=fail")
    review.set_defaults(handler=cmd_review_record)

    accept = subparsers.add_parser("accept", help="Принять независимо проверенный SHA")
    accept.add_argument("--run-id", required=True)
    accept.add_argument("--task", required=True)
    accept.set_defaults(handler=cmd_accept)

    integrate = subparsers.add_parser("integrate", help="Последовательно интегрировать принятую задачу")
    integrate.add_argument("--run-id", required=True)
    integrate.add_argument("--task", required=True)
    integrate.add_argument("--integrator", required=True)
    integrate.set_defaults(handler=cmd_integrate)

    evidence = subparsers.add_parser("evidence-record", help="Привязать свидетельство к текущему SHA")
    evidence.add_argument("--run-id", required=True)
    evidence.add_argument("--criterion", required=True)
    evidence.add_argument("--kind", required=True, choices=("test", "manual", "measurement", "artifact", "review"))
    evidence.add_argument("--summary", required=True)
    evidence.add_argument("--reference", required=True)
    evidence.add_argument("--recorded-by", required=True)
    evidence.set_defaults(handler=cmd_evidence_record)

    finalize = subparsers.add_parser("finalize", help="Проверить целое и ждать разрешения человека")
    finalize.add_argument("--run-id", required=True)
    finalize.set_defaults(handler=cmd_finalize)
    return parser


def main(argv: list[str] | None = None) -> int:
    # Стабильный машинно-читаемый вывод независимо от кодовой страницы Windows.
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        args.handler(args)
        return 0
    except GauntletError as exc:
        print(f"Ошибка Gauntlet: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
