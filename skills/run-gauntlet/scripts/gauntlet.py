#!/usr/bin/env python3
"""Детерминированный реестр многоагентного исполнения Gauntlet."""

from __future__ import annotations

import argparse
import importlib.util
import hashlib
import json
import os
import re
import stat
import subprocess
import sys
import tempfile
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from typing import Any, Iterable


STANDARD_FILES = (".wayfinder/map.md", ".wayfinder/answer-key.md")
EXECUTOR_CHOICE_ROOT = ".wayfinder-runs/choices"
ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
SCHEMA_VERSION = 1
OUTPUT_LIMIT = 12_000
AUTOMATED_VERIFICATION_MODE = "automated"
ARTIFACT_VERIFICATION_MODES = {"manual", "inspection"}
MUTATING_COMMANDS = {
    "init", "prepare", "submit", "review-record", "accept", "integrate",
    "evidence-record", "finalize",
}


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
            encoding="utf-8" if text else None,
            errors="replace" if text else None,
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


@contextmanager
def registry_lock(repo: Path, run_id: str) -> Iterable[None]:
    """Не допустить одновременной записи одного запуска и всегда снять свою блокировку."""

    lock = manifest_path(repo, run_id).with_name("registry.lock")
    lock.parent.mkdir(parents=True, exist_ok=True)
    try:
        fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError as exc:
        raise GauntletError(f"Реестр запуска {run_id} уже изменяется другой командой") from exc
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as stream:
            stream.write(json.dumps({"pid": os.getpid(), "created_at": now()}, ensure_ascii=False))
            stream.flush()
            os.fsync(stream.fileno())
        yield
    finally:
        try:
            lock.unlink()
        except FileNotFoundError:
            pass


def manifest_path(repo: Path, run_id: str) -> Path:
    validate_id(run_id, "идентификатор запуска")
    return repo / ".gauntlet" / "runs" / run_id / "manifest.json"


def executor_choice_path(repo: Path, contract_sha256: str) -> Path:
    if not re.fullmatch(r"[0-9a-f]{64}", contract_sha256):
        raise GauntletError("Некорректный хеш контракта для выбора исполнителя")
    return repo / EXECUTOR_CHOICE_ROOT / contract_sha256 / "choice.json"


def _executor_choice(contract_sha256: str, executor: str) -> dict[str, Any]:
    if executor not in {"gauntlet", "unlazy"}:
        raise GauntletError(f"Неизвестный тип исполнителя: {executor}")
    return {
        "schema_version": 1,
        "contract_sha256": contract_sha256,
        "executor": executor,
    }


def _matches_executor_choice(actual: Any, expected: dict[str, Any]) -> bool:
    """Сравнить семантику JSON строго, не приравнивая bool к числу."""

    return (
        isinstance(actual, dict)
        and set(actual) == {"schema_version", "contract_sha256", "executor"}
        and type(actual["schema_version"]) is int
        and actual["schema_version"] == 1
        and isinstance(actual["contract_sha256"], str)
        and actual["contract_sha256"] == expected["contract_sha256"]
        and isinstance(actual["executor"], str)
        and actual["executor"] == expected["executor"]
    )


def _is_reparse_point(info: os.stat_result) -> bool:
    attributes = getattr(info, "st_file_attributes", 0)
    flag = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
    return bool(attributes & flag)


def _ensure_real_choice_directory(path: Path, *, create: bool) -> None:
    if not os.path.lexists(path):
        if not create:
            raise GauntletError(f"Отсутствует каталог выбора исполнителя: {path}")
        try:
            path.mkdir()
        except FileExistsError:
            pass
    info = os.lstat(path)
    if stat.S_ISLNK(info.st_mode) or _is_reparse_point(info) or not stat.S_ISDIR(info.st_mode):
        raise GauntletError(
            f"Каталог выбора исполнителя должен быть обычным каталогом, а не ссылкой: {path}"
        )


def _choice_directories(repo: Path, contract_sha256: str, *, create: bool) -> None:
    runs = repo / ".wayfinder-runs"
    choices = runs / "choices"
    contract = choices / contract_sha256
    for path in (runs, choices, contract):
        _ensure_real_choice_directory(path, create=create)


def assert_executor_choice(repo: Path, contract_sha256: str, executor: str) -> None:
    path = executor_choice_path(repo, contract_sha256)
    _choice_directories(repo, contract_sha256, create=False)
    try:
        info = os.lstat(path)
    except FileNotFoundError as exc:
        raise GauntletError(f"Отсутствует закреплённый выбор исполнителя: {path}") from exc
    if stat.S_ISLNK(info.st_mode) or _is_reparse_point(info) or not stat.S_ISREG(info.st_mode):
        raise GauntletError(f"Запись выбора исполнителя должна быть обычным файлом: {path}")
    expected = _executor_choice(contract_sha256, executor)
    actual = read_json(path)
    if not _matches_executor_choice(actual, expected):
        chosen = actual.get("executor") if isinstance(actual, dict) else None
        if chosen not in {"gauntlet", "unlazy"} or chosen == executor:
            raise GauntletError(
                "Некорректная запись выбора исполнителя; ожидается точный объект "
                "schema_version, contract_sha256 и executor. Не исправляйте выбор вручную."
            )
        raise GauntletError(
            "Для этой точной редакции стандарта уже выбран другой исполнитель"
            + (f": {chosen}" if chosen else "")
            + ". Для смены создайте и заново одобрите новую редакцию Wayfinder."
        )


def claim_executor_choice(repo: Path, contract_sha256: str, executor: str) -> None:
    """Атомарно и необратимо закрепить тип исполнителя за точным контрактом."""

    path = executor_choice_path(repo, contract_sha256)
    expected = _executor_choice(contract_sha256, executor)
    if path.exists():
        assert_executor_choice(repo, contract_sha256, executor)
        return
    _choice_directories(repo, contract_sha256, create=True)
    lock = path.with_suffix(".lock")
    try:
        fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError as exc:
        raise GauntletError("Выбор исполнителя уже фиксируется другим процессом") from exc
    try:
        if path.exists():
            assert_executor_choice(repo, contract_sha256, executor)
            return
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as stream:
            stream.write(json.dumps(expected, ensure_ascii=False, sort_keys=True))
            stream.flush()
            os.fsync(stream.fileno())
        fd = -1
        atomic_write_json(path, expected)
        assert_executor_choice(repo, contract_sha256, executor)
    finally:
        if isinstance(locals().get("fd"), int) and fd >= 0:
            os.close(fd)
        try:
            lock.unlink()
        except FileNotFoundError:
            pass


def validate_id(value: str, label: str) -> None:
    if not ID_RE.fullmatch(value):
        raise GauntletError(
            f"Некорректный {label}: {value!r}. Разрешены латинские буквы, цифры, точка, '_' и '-'."
        )


def normalize_role(value: str, label: str) -> str:
    normalized = value.strip()
    if not normalized:
        raise GauntletError(f"{label} не может быть пустым")
    return normalized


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
        ":(exclude).wayfinder-runs",
        ":(exclude).wayfinder-runs/**",
    )
    return result.stdout


def worktree_status(repo: Path) -> str:
    return git(repo, "status", "--porcelain=v2", "--untracked-files=all").stdout


def tree_fingerprint(repo: Path) -> str:
    """Снимок индекса, рабочего дерева и содержимого всех неотслеживаемых файлов."""

    digest = hashlib.sha256()
    for argv in (
        ("status", "--porcelain=v2", "-z", "--untracked-files=all"),
        ("diff", "--binary", "--no-ext-diff"),
        ("diff", "--cached", "--binary", "--no-ext-diff"),
    ):
        completed = git(repo, *argv, text=False)
        digest.update(completed.stdout)
        digest.update(b"\0")
    untracked = git(repo, "ls-files", "--others", "--exclude-standard", "-z").stdout
    for relative in sorted(item for item in untracked.split("\0") if item):
        path = repo / relative
        digest.update(relative.encode("utf-8"))
        digest.update(b"\0")
        if path.is_symlink():
            digest.update(os.readlink(path).encode("utf-8", "surrogateescape"))
        elif path.is_file():
            digest.update(path.read_bytes())
        digest.update(b"\0")
    return digest.hexdigest()


def assert_unchanged_after_commands(worktree: Path, before: str, label: str) -> None:
    after = tree_fingerprint(worktree)
    if after != before:
        raise GauntletError(f"{label} изменили индекс или рабочее дерево:\n{worktree_status(worktree)}")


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


def load_wayfinder_validator() -> Any:
    skills_root = Path(__file__).resolve().parents[2]
    validator_path = skills_root / "wayfinder-mini" / "scripts" / "validate_standard.py"
    if not validator_path.is_file():
        raise GauntletError(f"Не найден соседний валидатор Wayfinder Mini 2.0: {validator_path}")
    spec = importlib.util.spec_from_file_location("wayfinder_validate_standard", validator_path)
    if spec is None or spec.loader is None:
        raise GauntletError(f"Не удалось загрузить валидатор Wayfinder: {validator_path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def validate_frozen_standard(repo: Path) -> dict[str, Any]:
    module = load_wayfinder_validator()
    map_text = (repo / STANDARD_FILES[0]).read_text(encoding="utf-8-sig")
    key_text = (repo / STANDARD_FILES[1]).read_text(encoding="utf-8-sig")
    result = module.validate_standard(map_text, key_text)
    if not result.get("valid"):
        errors = "; ".join(
            f"{item.get('code')}: {item.get('message')}" for item in result.get("errors", [])
        )
        raise GauntletError("Стандарт Wayfinder невалиден или не подтверждён: " + errors)
    standard = result.get("manifest")
    if not isinstance(standard, dict):
        standard, error = module.extract_manifest(key_text)
        if error or not isinstance(standard, dict):
            raise GauntletError("Валидатор не вернул машинный манифест стандарта")
    return standard


def guard(repo: Path, manifest: dict[str, Any]) -> None:
    assert_executor_choice(repo, manifest["contract_sha256"], "gauntlet")
    head = git(repo, "rev-parse", "HEAD").stdout.strip()
    if head != manifest["run_baseline_sha"]:
        raise GauntletError(
            f"Изменился HEAD главного рабочего дерева: ожидался {manifest['run_baseline_sha']}, получен {head}"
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
    if normalized == ".wayfinder-runs/" or normalized.startswith(".wayfinder-runs/"):
        raise GauntletError(".wayfinder-runs зарезервирован выбором исполнителя")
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


def normalize_automation(value: Any, label: str) -> dict[str, Any]:
    """Проверить исполнительную команду без оболочки и вернуть независимую копию."""

    if not isinstance(value, dict):
        raise GauntletError(f"{label} должен быть объектом")
    unknown = set(value) - {"argv", "expected_exit_code", "stdout_contains", "stdout_regex"}
    if unknown:
        raise GauntletError(f"{label} содержит неизвестные поля: {sorted(unknown)}")
    argv = value.get("argv")
    commands = validate_commands([argv], f"{label}.argv")
    expected_exit_code = value.get("expected_exit_code")
    if not isinstance(expected_exit_code, int) or isinstance(expected_exit_code, bool):
        raise GauntletError(f"{label}.expected_exit_code должен быть целым числом")
    result: dict[str, Any] = {
        "argv": commands[0],
        "expected_exit_code": expected_exit_code,
    }
    for field in ("stdout_contains", "stdout_regex"):
        if field not in value:
            continue
        text = value[field]
        if not isinstance(text, str) or not text:
            raise GauntletError(f"{label}.{field} должен быть непустой строкой")
        result[field] = text
    if "stdout_regex" in result:
        try:
            re.compile(result["stdout_regex"])
        except re.error as exc:
            raise GauntletError(f"{label}.stdout_regex содержит некорректное выражение: {exc}") from exc
    return result


def automation_checks(record: dict[str, Any], automation: dict[str, Any]) -> dict[str, bool]:
    """Сопоставить фактический запуск со всеми замороженными ожиданиями."""

    return {
        "expected_exit_code": record["returncode"] == automation["expected_exit_code"],
        "stdout_contains": (
            "stdout_contains" not in automation
            or automation["stdout_contains"] in record["stdout"]
        ),
        "stdout_regex": (
            "stdout_regex" not in automation
            or re.search(automation["stdout_regex"], record["stdout"]) is not None
        ),
    }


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


def validate_plan(raw: Any, standard: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise GauntletError("Корень plan.json должен быть объектом")
    tests = validate_commands(raw.get("tests", []), "tests")
    timeout = raw.get("test_timeout_seconds", 600)
    if not isinstance(timeout, int) or isinstance(timeout, bool) or not 1 <= timeout <= 3600:
        raise GauntletError("test_timeout_seconds должен быть целым числом от 1 до 3600")

    criteria_raw = raw.get("criteria")
    if not isinstance(criteria_raw, list) or not criteria_raw:
        raise GauntletError("criteria должен быть непустым массивом")
    criteria: list[dict[str, Any]] = []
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
        plan_automation = item.get("automation")
        criteria.append(
            {
                "id": criterion_id,
                "description": description,
                "plan_automation": plan_automation,
            }
        )

    standard_criteria = standard.get("criteria")
    if not isinstance(standard_criteria, list):
        raise GauntletError("Валидный стандарт не содержит criteria")
    frozen_by_id = {item["id"]: item for item in standard_criteria if isinstance(item, dict) and "id" in item}
    if criterion_ids != set(frozen_by_id):
        raise GauntletError(
            "Множество критериев plan.json должно точно совпадать с answer-key manifest: "
            f"plan={sorted(criterion_ids)}, standard={sorted(frozen_by_id)}"
        )
    for criterion in criteria:
        frozen = frozen_by_id[criterion["id"]]
        statement = frozen.get("statement")
        if not isinstance(statement, str) or not statement.strip():
            raise GauntletError(f"Замороженный критерий {criterion['id']} не имеет statement")
        if criterion["description"] != statement:
            raise GauntletError(
                f"Описание критерия {criterion['id']} в plan.json не совпадает с замороженным statement"
            )
        polarity = frozen.get("polarity")
        if polarity not in {"must", "must_not"}:
            raise GauntletError(f"Замороженный критерий {criterion['id']} имеет неверную polarity")
        decision_ids = frozen.get("decision_ids", [])
        if not isinstance(decision_ids, list) or any(not isinstance(item, str) for item in decision_ids):
            raise GauntletError(f"Замороженный критерий {criterion['id']} имеет неверные decision_ids")
        verification = frozen.get("verification")
        if not isinstance(verification, dict):
            raise GauntletError(f"Замороженный критерий {criterion['id']} не имеет verification")
        mode = verification.get("mode")
        if mode not in {AUTOMATED_VERIFICATION_MODE, *ARTIFACT_VERIFICATION_MODES}:
            raise GauntletError(f"Замороженный критерий {criterion['id']} имеет неверный verification.mode")

        frozen_automation = verification.get("automation")
        plan_automation = criterion.pop("plan_automation")
        if frozen_automation is not None:
            automation = normalize_automation(
                frozen_automation, f"Стандарт {criterion['id']}.verification.automation"
            )
            if plan_automation is not None:
                raise GauntletError(
                    f"Критерий {criterion['id']} уже содержит automation в стандарте; "
                    "plan.json не должен задавать вторую команду"
                )
        elif plan_automation is not None:
            automation = normalize_automation(plan_automation, f"Критерий {criterion['id']}.automation")
        else:
            automation = None
        if mode == AUTOMATED_VERIFICATION_MODE and automation is None:
            raise GauntletError(
                f"Автоматизированный критерий {criterion['id']} требует automation "
                "в стандарте либо в plan.json"
            )
        if mode in ARTIFACT_VERIFICATION_MODES and automation is not None:
            raise GauntletError(
                f"Критерий {criterion['id']} с режимом {mode} не должен содержать automation"
            )

        criterion["description"] = statement
        criterion["statement"] = statement
        criterion["polarity"] = polarity
        criterion["decision_ids"] = list(decision_ids)
        criterion["verification"] = json.loads(json.dumps(verification, ensure_ascii=False))
        criterion["automation"] = automation

    if "exclusions" not in raw:
        raise GauntletError("plan.json обязан содержать exclusions")
    if "stop_conditions" not in raw:
        raise GauntletError("plan.json обязан содержать stop_conditions")
    exclusions = validate_string_list(raw["exclusions"], "exclusions")
    stop_conditions = validate_string_list(raw["stop_conditions"], "stop_conditions")
    if not stop_conditions:
        raise GauntletError("stop_conditions должен содержать хотя бы одно условие остановки")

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
        "exclusions": exclusions,
        "stop_conditions": stop_conditions,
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
    result = git(repo, "diff", "--no-renames", "--name-only", "-z", base, commit)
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
    standard = validate_frozen_standard(repo)
    plan_path = Path(args.plan).resolve()
    plan = validate_plan(read_json(plan_path), standard)
    claim_executor_choice(
        repo, standard["integrity"]["contract_sha256"], "gauntlet"
    )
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
        "discovery_sha": standard["source"]["git_sha"],
        "run_baseline_sha": head,
        "main_status": status,
        "standard_files": list(STANDARD_FILES),
        "standard_hash": standard_hash,
        "standard_id": standard["standard_id"],
        "revision": standard["revision"],
        "criteria": plan["criteria"],
        "standard_revision": standard["revision"],
        "standard_criteria": plan["criteria"],
        "contract": standard["contract"],
        "contract_sha256": standard["integrity"]["contract_sha256"],
        "approval_sha256": standard["integrity"]["approval_sha256"],
        "approval": standard["approval"],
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
    print(json.dumps({"run_id": args.run_id, "run_baseline_sha": head, "standard_hash": standard_hash}, ensure_ascii=False))


def cmd_status(args: argparse.Namespace) -> None:
    repo = discover_repo(args.repo)
    _, manifest = load_manifest(repo, args.run_id)
    guard(repo, manifest)
    summary = {
        "run_id": manifest["run_id"],
        "state": manifest["state"],
        "discovery_sha": manifest["discovery_sha"],
        "run_baseline_sha": manifest["run_baseline_sha"],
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
    builder = normalize_role(args.builder, "Имя создателя")
    if manifest["state"] != "active":
        raise GauntletError("Запуск уже закрыт для новых задач")
    task = task_by_id(manifest, args.task)
    if task["state"] != "ready":
        raise GauntletError(f"Задача {args.task} не готова, текущее состояние: {task['state']}")
    dependencies = [task_by_id(manifest, value) for value in task["spec"]["depends_on"]]
    if any(item["state"] != "integrated" for item in dependencies):
        raise GauntletError("Не все предшественники интегрированы")
    base = manifest["integration"]["head"] if dependencies else manifest["run_baseline_sha"]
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
            "builder": builder,
            "branch": branch,
            "worktree": str(worktree.resolve()),
            "task_base_sha": base,
            "prepared_at": now(),
        }
    )
    atomic_write_json(path, manifest)
    print(json.dumps({"task": task["id"], "branch": branch, "worktree": str(worktree), "task_base_sha": base}, ensure_ascii=False))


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
    if not is_ancestor(repo, task["task_base_sha"], commit):
        raise GauntletError("Кандидат не происходит от назначенного исходного SHA")
    if standard_hash_commit(repo, commit) != manifest["standard_hash"]:
        raise GauntletError("Кандидат изменяет замороженный стандарт .wayfinder")
    changed = changed_paths(repo, task["task_base_sha"], commit)
    if not changed:
        raise GauntletError("Кандидат не содержит изменений")
    forbidden = [
        item
        for item in changed
        if not any(path_allows(owner, item) for owner in task["spec"]["allowed_paths"])
    ]
    if forbidden:
        raise GauntletError(f"Кандидат вышел за разрешённые пути: {forbidden}")
    before_tests = tree_fingerprint(worktree)
    records = execute_tests(
        test_commands(manifest, task), worktree, manifest["plan"]["test_timeout_seconds"]
    )
    submission = {
        "sha": commit,
        "task_base_sha": task["task_base_sha"],
        "changed_paths": changed,
        "test_runs": records,
        "submitted_at": now(),
    }
    task["submissions"].append(submission)
    try:
        assert_unchanged_after_commands(worktree, before_tests, "Проверки кандидата")
    except GauntletError:
        submission["tree_mutated"] = True
        atomic_write_json(path, manifest)
        raise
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
    reviewer = normalize_role(args.reviewer, "Имя критика")
    critic_session = normalize_role(args.critic_session, "Идентификатор сеанса критика")
    if reviewer == task["builder"]:
        raise GauntletError("Создатель не может быть критиком собственной задачи")
    if critic_session in used_critic_sessions(manifest):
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
        "reviewer": reviewer,
        "critic_session": critic_session,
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


def assignment_payload(manifest: dict[str, Any], task: dict[str, Any]) -> dict[str, Any]:
    if not task.get("worktree") or not task.get("task_base_sha"):
        raise GauntletError("Сначала подготовьте рабочее дерево задачи")
    criteria = [
        criterion_by_id(manifest, criterion_id) for criterion_id in task["spec"]["criteria"]
    ]
    return {
        "run_id": manifest["run_id"],
        "task": task["id"],
        "worktree": str(Path(task["worktree"]).resolve()),
        "task_base_sha": task["task_base_sha"],
        "allowed_paths": task["spec"]["allowed_paths"],
        "contract": manifest["contract"],
        "contract_sha256": manifest["contract_sha256"],
        "criteria": criteria,
        "tests": test_commands(manifest, task),
        "exclusions": manifest["plan"]["exclusions"],
        "stop_conditions": manifest["plan"]["stop_conditions"],
    }


def cmd_assignment(args: argparse.Namespace) -> None:
    repo = discover_repo(args.repo)
    _, manifest = load_manifest(repo, args.run_id)
    guard(repo, manifest)
    print(json.dumps(assignment_payload(manifest, task_by_id(manifest, args.task)), ensure_ascii=False, indent=2))


def cmd_review_packet(args: argparse.Namespace) -> None:
    repo = discover_repo(args.repo)
    _, manifest = load_manifest(repo, args.run_id)
    guard(repo, manifest)
    task = task_by_id(manifest, args.task)
    if not task.get("submitted_sha"):
        raise GauntletError("У задачи ещё нет представленного SHA")
    payload = assignment_payload(manifest, task)
    payload.update(
        {
            "candidate_sha": task["submitted_sha"],
            "changed_paths": changed_paths(repo, task["task_base_sha"], task["submitted_sha"]),
            "diff": git(
                repo,
                "diff",
                "--no-renames",
                "--binary",
                task["task_base_sha"],
                task["submitted_sha"],
            ).stdout,
        }
    )
    print(json.dumps(payload, ensure_ascii=False, indent=2))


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
    git(repo, "worktree", "add", "-b", branch, str(worktree), manifest["run_baseline_sha"])
    integration["worktree"] = str(worktree.resolve())
    return worktree


def abort_merge(worktree: Path) -> None:
    git(worktree, "merge", "--abort", check=False)


def criterion_by_id(manifest: dict[str, Any], criterion_id: str) -> dict[str, Any]:
    for criterion in manifest["standard_criteria"]:
        if criterion["id"] == criterion_id:
            return criterion
    raise GauntletError(f"Неизвестный критерий: {criterion_id}")


def used_critic_sessions(manifest: dict[str, Any]) -> set[str]:
    sessions = {
        review["critic_session"].strip()
        for task in manifest["tasks"]
        for review in task["reviews"]
    }
    sessions.update(
        evidence["critic_session"].strip()
        for evidence in manifest["evidence"]
        if evidence.get("critic_session")
    )
    return sessions


def builder_names(manifest: dict[str, Any]) -> set[str]:
    return {task["builder"].strip() for task in manifest["tasks"] if task.get("builder")}


def reviewer_names(manifest: dict[str, Any]) -> set[str]:
    return {
        review["reviewer"].strip()
        for task in manifest["tasks"]
        for review in task.get("reviews", [])
        if review.get("reviewer")
    }


def safe_artifact(worktree: Path, value: str) -> tuple[str, Path]:
    relative = normalize_allowed_path(value)
    if relative.endswith("/"):
        raise GauntletError("Свидетельство должно указывать файл, а не каталог")
    candidate = worktree / PurePosixPath(relative)
    current = worktree
    for part in PurePosixPath(relative).parts:
        current = current / part
        if current.is_symlink():
            raise GauntletError(f"Артефакт или его родитель является символической ссылкой: {relative}")
    try:
        resolved = candidate.resolve(strict=True)
    except OSError as exc:
        raise GauntletError(f"Артефакт не найден: {relative}") from exc
    if os.path.commonpath((str(worktree.resolve()), str(resolved))) != str(worktree.resolve()):
        raise GauntletError("Артефакт выходит за пределы интеграционного рабочего дерева")
    if not resolved.is_file():
        raise GauntletError("Артефакт должен быть обычным файлом")
    return relative, resolved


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
    integrator = normalize_role(args.integrator, "Имя интегратора")
    builders = builder_names(manifest)
    reviewers = reviewer_names(manifest)
    if integrator in builders or integrator in reviewers:
        raise GauntletError("Интегратор должен отличаться от всех создателей и критиков запуска")
    integration = manifest["integration"]
    if integration["integrator"] not in (None, integrator):
        raise GauntletError(
            f"Интеграционной веткой владеет другой интегратор: {integration['integrator']}"
        )
    candidate_worktree = assert_task_worktree_clean(task)
    candidate_head = git(candidate_worktree, "rev-parse", "HEAD").stdout.strip()
    if candidate_head != task["submitted_sha"]:
        raise GauntletError("HEAD кандидата изменился после принятия; требуется новый submit и проверка")
    worktree = ensure_integration_worktree(repo, manifest)
    integration["integrator"] = integrator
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
    before_tests = tree_fingerprint(worktree)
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
    try:
        assert_unchanged_after_commands(worktree, before_tests, "Проверки после слияния")
    except GauntletError:
        attempt.update({"result": "tests_modified_tree", "finished_at": now()})
        task["integration_attempts"].append(attempt)
        abort_merge(worktree)
        atomic_write_json(path, manifest)
        raise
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
    criterion = criterion_by_id(manifest, args.criterion)
    recorded_by = normalize_role(args.recorded_by, "Имя финального критика")
    critic_session = normalize_role(args.critic_session, "Идентификатор сеанса критика")
    if critic_session in used_critic_sessions(manifest):
        raise GauntletError("Сеанс критика уже использовался; требуется уникальный свежий запуск")
    integration = manifest["integration"]
    integration_integrator = integration["integrator"]
    if (
        (integration_integrator and recorded_by == integration_integrator.strip())
        or recorded_by in builder_names(manifest)
    ):
        raise GauntletError("Финальный критик должен отличаться от интегратора и всех создателей запуска")
    if not integration["worktree"]:
        raise GauntletError("Интеграционная ветка ещё не создана")
    worktree = Path(integration["worktree"])
    current = git(worktree, "rev-parse", "HEAD").stdout.strip()
    if current != integration["head"]:
        raise GauntletError("Интеграционный SHA изменился вне реестра")
    status = worktree_status(worktree)
    if status:
        raise GauntletError("Интеграционное рабочее дерево не чисто:\n" + status)
    verification = criterion["verification"]
    mode = verification["mode"]
    evidence: dict[str, Any] = {
        "criterion": args.criterion,
        "mode": mode,
        "polarity": criterion["polarity"],
        "verification": verification,
        "recorded_by": recorded_by,
        "critic_session": critic_session,
        "sha": current,
        "recorded_at": now(),
    }
    if mode == AUTOMATED_VERIFICATION_MODE:
        automation = criterion.get("automation")
        if not isinstance(automation, dict):
            raise GauntletError(f"Для критерия {args.criterion} не настроена automation")
        before = tree_fingerprint(worktree)
        record = execute_tests(
            [automation["argv"]], worktree, manifest["plan"]["test_timeout_seconds"]
        )[0]
        evidence["execution"] = record
        checks = automation_checks(record, automation)
        evidence["automation"] = automation
        evidence["checks"] = checks
        evidence["valid"] = all(checks.values())
        try:
            assert_unchanged_after_commands(worktree, before, "Проверка свидетельства")
        except GauntletError:
            evidence["valid"] = False
            evidence["tree_mutated"] = True
            manifest["evidence"].append(evidence)
            atomic_write_json(path, manifest)
            raise
    elif mode in ARTIFACT_VERIFICATION_MODES:
        if not args.artifact:
            raise GauntletError(f"{mode} требует --artifact внутри интеграционного рабочего дерева")
        relative, artifact = safe_artifact(worktree, args.artifact)
        evidence["artifact"] = {
            "path": relative,
            "sha256": hashlib.sha256(artifact.read_bytes()).hexdigest(),
            "size": artifact.stat().st_size,
        }
        evidence["valid"] = True
    else:
        raise GauntletError(f"Неподдерживаемый режим проверки: {mode}")
    manifest["evidence"].append(evidence)
    atomic_write_json(path, manifest)
    if not evidence["valid"]:
        raise GauntletError("Машинная проверка критерия завершилась неуспешно")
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
    criteria = {item["id"] for item in manifest["standard_criteria"]}
    current_evidence = [
        item for item in manifest["evidence"] if item["sha"] == current and item.get("valid") is True
    ]
    sessions = [item.get("critic_session") for item in current_evidence]
    if any(not session for session in sessions) or len(sessions) != len(set(sessions)):
        raise GauntletError("Финальные свидетельства требуют уникальные свежие critic-session")
    for item in current_evidence:
        if item["mode"] in ARTIFACT_VERIFICATION_MODES:
            try:
                _, artifact = safe_artifact(worktree, item["artifact"]["path"])
            except GauntletError:
                item["valid"] = False
                atomic_write_json(path, manifest)
                raise
            digest = hashlib.sha256(artifact.read_bytes()).hexdigest()
            if digest != item["artifact"]["sha256"]:
                item["valid"] = False
                atomic_write_json(path, manifest)
                raise GauntletError(f"Артефакт свидетельства {item['criterion']} изменился")
    evidenced = {item["criterion"] for item in current_evidence if item.get("valid") is True}
    missing = criteria - evidenced
    if missing:
        raise GauntletError(f"На текущем SHA нет свидетельств для критериев: {sorted(missing)}")
    before_tests = tree_fingerprint(worktree)
    records = execute_tests(
        test_commands(manifest), worktree, manifest["plan"]["test_timeout_seconds"]
    )
    manifest["final_test_runs"] = records
    if not tests_pass(records):
        atomic_write_json(path, manifest)
        raise GauntletError("Финальные общие проверки не прошли")
    try:
        assert_unchanged_after_commands(worktree, before_tests, "Финальные проверки")
    except GauntletError:
        atomic_write_json(path, manifest)
        raise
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

    assignment = subparsers.add_parser("assignment", help="Выдать машиночитаемое назначение создателю")
    assignment.add_argument("--run-id", required=True)
    assignment.add_argument("--task", required=True)
    assignment.set_defaults(handler=cmd_assignment)

    submit = subparsers.add_parser("submit", help="Проверить кандидат создателя")
    submit.add_argument("--run-id", required=True)
    submit.add_argument("--task", required=True)
    submit.add_argument("--commit", required=True)
    submit.set_defaults(handler=cmd_submit)

    packet = subparsers.add_parser("review-packet", help="Выдать независимый пакет критику")
    packet.add_argument("--run-id", required=True)
    packet.add_argument("--task", required=True)
    packet.set_defaults(handler=cmd_review_packet)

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
    evidence.add_argument("--recorded-by", required=True)
    evidence.add_argument("--critic-session", required=True)
    evidence.add_argument("--artifact", help="Относительный путь файла для ручной проверки")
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
        if args.command in MUTATING_COMMANDS:
            repo = discover_repo(args.repo)
            with registry_lock(repo, args.run_id):
                args.handler(args)
        else:
            args.handler(args)
        return 0
    except GauntletError as exc:
        print(f"Ошибка Gauntlet: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
