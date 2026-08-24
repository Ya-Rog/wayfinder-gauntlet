#!/usr/bin/env python3
"""Проверить нейтральный стандарт Wayfinder Mini без внешних зависимостей."""

from __future__ import annotations

import argparse
import copy
import hashlib
import json
import os
import re
import sys
import tempfile
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any

SCHEMA_VERSION = "2.0"
BEGIN_MARKER = "<!-- WAYFINDER-MANIFEST:BEGIN -->"
END_MARKER = "<!-- WAYFINDER-MANIFEST:END -->"
DECISION_ID_RE = re.compile(r"^D-\d{3,}$")
CRITERION_ID_RE = re.compile(r"^C-\d{3,}$")
STANDARD_ID_RE = re.compile(r"^WF-[A-Z0-9][A-Z0-9._-]{2,63}$")
REVISION_RE = re.compile(r"^R-[A-Z0-9][A-Z0-9._-]*$")
GIT_SHA_RE = re.compile(r"^(?:[0-9a-fA-F]{40}|[0-9a-fA-F]{64})$")
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
STATUSES = {"draft", "ready", "needs-full-wayfinder"}
POLARITIES = {"must", "must_not"}
VERIFICATION_MODES = {"automated", "manual", "inspection"}
APPROVAL_AUTHORITIES = {"human", "delegated"}
CONTRACT_FIELDS = (
    "destination", "in_scope", "out_of_scope", "constraints",
    "failures", "recovery", "environment",
)
EXECUTOR_FIELDS = {
    "executor", "gauntlet", "unlazy", "execution", "implementation_plan",
    "tasks", "gates", "worktrees",
}
ROOT_FIELDS = {
    "schema_version", "standard_id", "revision", "status", "source",
    "contract", "decisions", "criteria", "blocking_uncertainties",
    "integrity", "approval",
}


def _error(errors: list[dict[str, str]], code: str, message: str) -> None:
    errors.append({"code": code, "message": message})


def _nonempty_string(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _nonempty_string_list(value: Any) -> bool:
    return isinstance(value, list) and bool(value) and all(_nonempty_string(x) for x in value)


def _normalise_text(text: str) -> str:
    return text.lstrip("\ufeff").replace("\r\n", "\n").replace("\r", "\n")


def extract_manifest(answer_key_text: str) -> tuple[dict[str, Any] | None, str | None]:
    """Извлечь ровно один JSON-манифест из текста ключа."""
    if answer_key_text.count(BEGIN_MARKER) != 1 or answer_key_text.count(END_MARKER) != 1:
        return None, "Ключ должен содержать ровно одну пару маркеров манифеста"
    before, remainder = answer_key_text.split(BEGIN_MARKER, 1)
    raw, after = remainder.split(END_MARKER, 1)
    if END_MARKER in before or BEGIN_MARKER in after:
        return None, "Маркеры манифеста расположены неверно"
    raw = raw.strip()
    fenced = re.fullmatch(r"```(?:json)?\s*(.*?)\s*```", raw, flags=re.DOTALL)
    if fenced:
        raw = fenced.group(1).strip()
    try:
        manifest = json.loads(raw)
    except json.JSONDecodeError as exc:
        return None, f"Манифест не является корректным JSON: {exc.msg} (строка {exc.lineno})"
    if not isinstance(manifest, dict):
        return None, "Корень манифеста должен быть объектом JSON"
    return manifest, None


def answer_key_without_manifest(answer_key_text: str) -> str:
    if answer_key_text.count(BEGIN_MARKER) != 1 or answer_key_text.count(END_MARKER) != 1:
        return answer_key_text
    before, remainder = answer_key_text.split(BEGIN_MARKER, 1)
    _, after = remainder.split(END_MARKER, 1)
    return before + after


def compute_contract_sha256(map_text: str, answer_key_text: str, manifest: dict[str, Any]) -> str:
    """Хешировать содержание без самоссылочных полей целостности и одобрения."""
    contract_manifest = copy.deepcopy(manifest)
    contract_manifest.pop("integrity", None)
    contract_manifest.pop("approval", None)
    canonical = json.dumps(contract_manifest, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    payload = "".join((
        "WAYFINDER-MINI-CONTRACT\n", "map.md\n", _normalise_text(map_text),
        "\nanswer-key.md\n", _normalise_text(answer_key_without_manifest(answer_key_text)),
        "\nmanifest.json\n", canonical, "\n",
    ))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def compute_approval_sha256(approval: dict[str, Any]) -> str:
    """Зафиксировать запись одобрения отдельно от одобренного содержания."""
    canonical = json.dumps(
        approval,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(("WAYFINDER-MINI-APPROVAL\n" + canonical + "\n").encode("utf-8")).hexdigest()


def _markdown_headings(text: str, id_pattern: str) -> list[tuple[str, str]]:
    """Найти заголовки третьего уровня вне ограждённых блоков кода."""
    headings: list[tuple[str, str]] = []
    fence_char: str | None = None
    fence_length = 0
    heading = re.compile(rf"^###\s+({id_pattern})\s+[—-]\s+(.+?)\s*$")
    for line in _normalise_text(text).split("\n"):
        marker = re.match(r"^ {0,3}(`{3,}|~{3,})(.*)$", line)
        if marker:
            run = marker.group(1)
            remainder = marker.group(2)
            if fence_char is None:
                fence_char, fence_length = run[0], len(run)
                continue
            if run[0] == fence_char and len(run) >= fence_length and not remainder.strip():
                fence_char, fence_length = None, 0
                continue
        if fence_char is not None:
            continue
        match = heading.fullmatch(line)
        if match:
            headings.append((match.group(1), match.group(2)))
    return headings


def parse_visible_criteria(answer_prose: str) -> tuple[dict[str, str], list[str]]:
    visible: dict[str, str] = {}
    duplicates: list[str] = []
    for criterion_id, statement in _markdown_headings(answer_prose, r"C-\d{3,}"):
        if criterion_id in visible:
            duplicates.append(criterion_id)
        visible[criterion_id] = statement
    return visible, duplicates


def parse_visible_decisions(map_text: str) -> tuple[set[str], list[str]]:
    visible: set[str] = set()
    duplicates: list[str] = []
    for decision_id, _ in _markdown_headings(map_text, r"D-\d{3,}"):
        if decision_id in visible:
            duplicates.append(decision_id)
        visible.add(decision_id)
    return visible, duplicates


def _validate_automation(criterion_id: str, automation: Any, errors: list[dict[str, str]]) -> None:
    if not isinstance(automation, dict):
        _error(errors, "verification.automation", f"{criterion_id}: automation должен быть объектом")
        return
    argv = automation.get("argv")
    if not isinstance(argv, list) or not argv or any(not isinstance(x, str) or not x or "\0" in x for x in argv):
        _error(errors, "verification.argv", f"{criterion_id}: argv должен быть непустым массивом строк")
    expected_exit_code = automation.get("expected_exit_code")
    if not isinstance(expected_exit_code, int) or isinstance(expected_exit_code, bool):
        _error(errors, "verification.exit_code", f"{criterion_id}: expected_exit_code должен быть целым числом")
    for field in ("stdout_contains", "stdout_regex"):
        if field in automation and not _nonempty_string(automation[field]):
            _error(errors, f"verification.{field}", f"{criterion_id}: {field} должен быть непустой строкой")
    if "stdout_contains" in automation and "stdout_regex" in automation:
        _error(
            errors,
            "verification.stdout_exclusive",
            f"{criterion_id}: задайте только stdout_contains либо stdout_regex",
        )
    if _nonempty_string(automation.get("stdout_regex")):
        try:
            re.compile(automation["stdout_regex"])
        except re.error:
            _error(errors, "verification.stdout_regex", f"{criterion_id}: stdout_regex некорректен")
    if "shell" in automation:
        _error(errors, "verification.shell", f"{criterion_id}: поле shell запрещено")
    unknown = sorted(set(automation) - {"argv", "expected_exit_code", "stdout_contains", "stdout_regex"})
    if unknown:
        _error(errors, "verification.automation_unknown", f"{criterion_id}: неизвестные поля automation: {', '.join(unknown)}")


def validate_standard(map_text: str, answer_key_text: str) -> dict[str, Any]:
    """Вернуть машиночитаемый итог проверки двух текстов."""
    errors: list[dict[str, str]] = []
    manifest, extraction_error = extract_manifest(answer_key_text)
    if extraction_error:
        _error(errors, "manifest.extract", extraction_error)
        return {"valid": False, "ready": False, "schema_version": None,
                "standard_id": None, "revision": None, "contract_sha256": None,
                "counts": {"decisions": 0, "criteria": 0, "errors": len(errors)}, "errors": errors}

    assert manifest is not None
    schema_version = manifest.get("schema_version")
    standard_id = manifest.get("standard_id")
    revision = manifest.get("revision")
    status = manifest.get("status")
    if schema_version != SCHEMA_VERSION:
        _error(errors, "schema.version", f"schema_version должен быть равен {SCHEMA_VERSION!r}")
    if not _nonempty_string(standard_id) or not STANDARD_ID_RE.fullmatch(standard_id):
        _error(errors, "standard.id", "standard_id должен соответствовать виду WF-NAME-001")
    if not _nonempty_string(revision) or not REVISION_RE.fullmatch(revision):
        _error(errors, "standard.revision", "revision должен соответствовать виду R-001")
    if status not in STATUSES:
        _error(errors, "standard.status", "status должен быть draft, ready или needs-full-wayfinder")
    elif status != "ready":
        _error(errors, "standard.not_ready", f"Стандарт ещё не готов к исполнению: {status}")
    executor_fields = sorted(EXECUTOR_FIELDS & set(manifest))
    if executor_fields:
        _error(errors, "manifest.executor_fields", "Исполнительные поля запрещены: " + ", ".join(executor_fields))
    unknown_root = sorted(set(manifest) - ROOT_FIELDS)
    if unknown_root and not executor_fields:
        _error(errors, "manifest.unknown", "Неизвестные корневые поля: " + ", ".join(unknown_root))

    source = manifest.get("source")
    if not isinstance(source, dict):
        _error(errors, "source.type", "source должен быть объектом")
    else:
        if set(source) != {"git_sha", "dirty", "working_tree_sha256"}:
            _error(errors, "source.fields", "source должен содержать только git_sha, dirty и working_tree_sha256")
        git_sha, dirty, fingerprint = source.get("git_sha"), source.get("dirty"), source.get("working_tree_sha256")
        if git_sha is None or dirty is None:
            if not (git_sha is None and dirty is None and fingerprint is None):
                _error(errors, "source.pair", "Вне Git git_sha, dirty и working_tree_sha256 должны быть null")
        else:
            if not isinstance(git_sha, str) or not GIT_SHA_RE.fullmatch(git_sha):
                _error(errors, "source.git_sha", "source.git_sha должен быть полным SHA Git")
            if not isinstance(dirty, bool):
                _error(errors, "source.dirty", "source.dirty должен быть логическим значением")
            elif dirty and (not isinstance(fingerprint, str) or not SHA256_RE.fullmatch(fingerprint)):
                _error(errors, "source.working_tree", "Изменённое дерево требует working_tree_sha256")
            elif dirty is False and fingerprint is not None:
                _error(errors, "source.working_tree", "Чистое дерево не должно иметь working_tree_sha256")

    contract = manifest.get("contract")
    if not isinstance(contract, dict):
        _error(errors, "contract.type", "contract должен быть объектом")
    else:
        if not _nonempty_string(contract.get("destination")):
            _error(errors, "contract.destination", "contract.destination должен быть непустой строкой")
        for field in CONTRACT_FIELDS[1:]:
            if not _nonempty_string_list(contract.get(field)):
                _error(errors, f"contract.{field}", f"contract.{field} должен быть непустым массивом строк")
        unknown = sorted(set(contract) - set(CONTRACT_FIELDS))
        if unknown:
            _error(errors, "contract.unknown", "Неизвестные поля contract: " + ", ".join(unknown))

    raw_decisions, raw_criteria = manifest.get("decisions"), manifest.get("criteria")
    decisions = raw_decisions if isinstance(raw_decisions, list) else []
    criteria = raw_criteria if isinstance(raw_criteria, list) else []
    if not isinstance(raw_decisions, list) or not decisions:
        _error(errors, "decisions.type", "decisions должен быть непустым массивом")
    if not isinstance(raw_criteria, list) or not criteria:
        _error(errors, "criteria.type", "criteria должен быть непустым массивом")
    decision_ids: list[str] = []
    criterion_ids: list[str] = []
    for index, decision in enumerate(decisions):
        if not isinstance(decision, dict):
            _error(errors, "decision.type", f"decisions[{index}] должен быть объектом")
            continue
        decision_id = decision.get("id")
        if not isinstance(decision_id, str) or not DECISION_ID_RE.fullmatch(decision_id):
            _error(errors, "decision.id", f"Некорректный идентификатор решения в decisions[{index}]")
        else:
            decision_ids.append(decision_id)
        if set(decision) != {"id"}:
            _error(errors, "decision.fields", f"decisions[{index}] допускает только поле id")

    visible_criteria, visible_duplicates = parse_visible_criteria(answer_key_without_manifest(answer_key_text))
    for duplicate in visible_duplicates:
        _error(errors, "criterion.visible_duplicate", f"В видимой части повторяется {duplicate}")
    known_decisions = set(decision_ids)
    for index, criterion in enumerate(criteria):
        if not isinstance(criterion, dict):
            _error(errors, "criterion.type", f"criteria[{index}] должен быть объектом")
            continue
        criterion_id = criterion.get("id")
        if not isinstance(criterion_id, str) or not CRITERION_ID_RE.fullmatch(criterion_id):
            _error(errors, "criterion.id", f"Некорректный идентификатор критерия в criteria[{index}]")
            continue
        criterion_ids.append(criterion_id)
        allowed_criterion = {"id", "polarity", "statement", "decision_ids", "verification"}
        unknown_criterion = sorted(set(criterion) - allowed_criterion)
        if unknown_criterion:
            _error(errors, "criterion.unknown", f"{criterion_id}: неизвестные поля: {', '.join(unknown_criterion)}")
        statement = criterion.get("statement")
        if not _nonempty_string(statement):
            _error(errors, "criterion.statement", f"{criterion_id}: statement должен быть непустой строкой")
        elif visible_criteria.get(criterion_id) != statement:
            _error(errors, "criterion.visible_mismatch", f"{criterion_id}: видимая формулировка не совпадает с statement")
        if criterion.get("polarity") not in POLARITIES:
            _error(errors, "criterion.polarity", f"{criterion_id}: polarity должен быть must или must_not")
        linked = criterion.get("decision_ids", [])
        if not isinstance(linked, list) or any(not isinstance(x, str) for x in linked):
            _error(errors, "criterion.links", f"{criterion_id}: decision_ids должен быть массивом строк")
        else:
            if len(linked) != len(set(linked)):
                _error(errors, "criterion.links_duplicate", f"{criterion_id}: decision_ids содержит повторы")
            for decision_id in linked:
                if decision_id not in known_decisions:
                    _error(errors, "criterion.link_unknown", f"{criterion_id}: неизвестное решение {decision_id}")
        verification = criterion.get("verification")
        if not isinstance(verification, dict):
            _error(errors, "verification.type", f"{criterion_id}: verification должен быть объектом")
            continue
        mode = verification.get("mode")
        if mode not in VERIFICATION_MODES:
            _error(errors, "verification.mode", f"{criterion_id}: неизвестный mode {mode!r}")
        for field in ("procedure", "expected", "environment"):
            if not _nonempty_string(verification.get(field)):
                _error(errors, f"verification.{field}", f"{criterion_id}: не заполнено поле {field}")
        if "automation" in verification:
            if mode != "automated":
                _error(errors, "verification.automation_mode", f"{criterion_id}: automation разрешён только при mode=automated")
            _validate_automation(criterion_id, verification["automation"], errors)
        unknown = sorted(set(verification) - {"mode", "procedure", "expected", "environment", "automation"})
        if unknown:
            _error(errors, "verification.unknown", f"{criterion_id}: неизвестные поля verification: {', '.join(unknown)}")

    for duplicate in sorted({x for x in decision_ids if decision_ids.count(x) > 1}):
        _error(errors, "decision.duplicate", f"Повторяется идентификатор решения {duplicate}")
    for duplicate in sorted({x for x in criterion_ids if criterion_ids.count(x) > 1}):
        _error(errors, "criterion.duplicate", f"Повторяется идентификатор критерия {duplicate}")
    visible_decisions, visible_decision_duplicates = parse_visible_decisions(map_text)
    for duplicate in visible_decision_duplicates:
        _error(errors, "decision.visible_duplicate", f"В map.md повторяется {duplicate}")
    for decision_id in set(decision_ids) - visible_decisions:
        _error(errors, "decision.missing_in_map", f"{decision_id} отсутствует в map.md")
    for decision_id in visible_decisions - set(decision_ids):
        _error(errors, "decision.visible_unknown", f"Видимый {decision_id} отсутствует в манифесте")
    for criterion_id in set(visible_criteria) - set(criterion_ids):
        _error(errors, "criterion.visible_unknown", f"Видимый {criterion_id} отсутствует в манифесте")

    blocking = manifest.get("blocking_uncertainties")
    if not isinstance(blocking, list):
        _error(errors, "uncertainties.type", "blocking_uncertainties должен быть массивом")
    elif blocking:
        _error(errors, "uncertainties.open", "Остались открытые блокирующие неопределённости")

    computed_hash = compute_contract_sha256(map_text, answer_key_text, manifest)
    integrity = manifest.get("integrity")
    if not isinstance(integrity, dict) or integrity.get("contract_sha256") != computed_hash:
        _error(errors, "integrity.hash", "integrity.contract_sha256 не совпадает с содержанием стандарта")
    elif set(integrity) != {"contract_sha256", "approval_sha256"}:
        _error(errors, "integrity.fields", "integrity должен содержать contract_sha256 и approval_sha256")
    approval = manifest.get("approval")
    if not isinstance(approval, dict):
        _error(errors, "approval.type", "approval должен быть объектом")
    else:
        allowed_approval = {"value", "authority", "revision", "by", "at", "contract_sha256"}
        if set(approval) != allowed_approval:
            _error(errors, "approval.fields", "approval содержит неполный или неизвестный набор полей")
        if approval.get("value") is not True:
            _error(errors, "approval.value", "Стандарт не одобрен явно")
        if approval.get("authority") not in APPROVAL_AUTHORITIES:
            _error(errors, "approval.authority", "authority должен быть human или delegated")
        if approval.get("revision") != revision:
            _error(errors, "approval.revision", "approval.revision не совпадает с revision")
        if approval.get("contract_sha256") != computed_hash:
            _error(errors, "approval.hash", "Одобрение относится к другому содержанию")
        if not _nonempty_string(approval.get("by")):
            _error(errors, "approval.by", "Не указан субъект одобрения")
        approved_at = approval.get("at")
        if not _nonempty_string(approved_at):
            _error(errors, "approval.at", "Не указано время одобрения")
        else:
            try:
                datetime.fromisoformat(approved_at.replace("Z", "+00:00"))
            except ValueError:
                _error(errors, "approval.at", "Время одобрения должно быть в формате ISO 8601")
        approval_hash = compute_approval_sha256(approval)
        if not isinstance(integrity, dict) or integrity.get("approval_sha256") != approval_hash:
            _error(errors, "approval.integrity", "Запись одобрения изменилась без повторной фиксации")

    return {
        "valid": not errors, "ready": status == "ready" and not errors,
        "schema_version": schema_version, "standard_id": standard_id,
        "revision": revision, "status": status, "contract_sha256": computed_hash,
        "manifest": manifest,
        "counts": {"decisions": len(decision_ids), "criteria": len(criterion_ids), "errors": len(errors)},
        "errors": errors,
    }


def seal_standard(map_text: str, answer_key_text: str) -> tuple[str, str]:
    """Зафиксировать черновик и всегда сбросить прежнее одобрение."""
    manifest, error = extract_manifest(answer_key_text)
    if error or manifest is None:
        raise ValueError(error or "Манифест не найден")
    manifest["status"] = "draft"
    digest = compute_contract_sha256(map_text, answer_key_text, manifest)
    manifest.setdefault("integrity", {})["contract_sha256"] = digest
    manifest["approval"] = {
        "value": False,
        "authority": None,
        "revision": manifest.get("revision"),
        "by": None,
        "at": None,
        "contract_sha256": digest,
    }
    manifest["integrity"]["approval_sha256"] = compute_approval_sha256(manifest["approval"])
    return _replace_manifest(map_text, answer_key_text, manifest)


def approve_standard(
    map_text: str,
    answer_key_text: str,
    *,
    authority: str,
    approved_by: str,
    approved_at: str,
) -> tuple[str, str]:
    """Создать новую запись одобрения для текущего содержания и редакции."""
    manifest, error = extract_manifest(answer_key_text)
    if error or manifest is None:
        raise ValueError(error or "Манифест не найден")
    if authority not in APPROVAL_AUTHORITIES:
        raise ValueError("authority должен быть human или delegated")
    if not _nonempty_string(approved_by):
        raise ValueError("by должен быть непустой строкой")
    try:
        datetime.fromisoformat(approved_at.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError("at должен быть временем ISO 8601") from exc
    manifest["status"] = "ready"
    digest = compute_contract_sha256(map_text, answer_key_text, manifest)
    manifest.setdefault("integrity", {})["contract_sha256"] = digest
    manifest["approval"] = {
        "value": True,
        "authority": authority,
        "revision": manifest.get("revision"),
        "by": approved_by.strip(),
        "at": approved_at,
        "contract_sha256": digest,
    }
    manifest["integrity"]["approval_sha256"] = compute_approval_sha256(manifest["approval"])
    return _replace_manifest(map_text, answer_key_text, manifest)


def _replace_manifest(
    map_text: str, answer_key_text: str, manifest: dict[str, Any]
) -> tuple[str, str]:
    replacement = "\n```json\n" + json.dumps(manifest, ensure_ascii=False, indent=2) + "\n```\n"
    before, remainder = answer_key_text.split(BEGIN_MARKER, 1)
    _, after = remainder.split(END_MARKER, 1)
    return map_text, before + BEGIN_MARKER + replacement + END_MARKER + after


@contextmanager
def _exclusive_write_lock(path: Path):
    """Не дать двум процессам одновременно заменить один answer-key."""
    lock_path = path.with_name(f".{path.name}.lock")
    descriptor: int | None = None
    try:
        descriptor = os.open(lock_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        os.write(descriptor, str(os.getpid()).encode("ascii"))
        yield
    except FileExistsError as exc:
        raise OSError(f"Файл уже изменяет другой процесс: {lock_path}") from exc
    finally:
        if descriptor is not None:
            os.close(descriptor)
            try:
                lock_path.unlink()
            except FileNotFoundError:
                pass


def _atomic_write_text(path: Path, text: str) -> None:
    """Записать UTF-8 через fsync и атомарную замену в том же каталоге."""
    path = Path(path)
    temporary_path: Path | None = None
    with _exclusive_write_lock(path):
        try:
            descriptor, temporary_name = tempfile.mkstemp(
                dir=path.parent,
                prefix=f".{path.name}.",
                suffix=".tmp",
            )
            temporary_path = Path(temporary_name)
            if path.exists():
                os.chmod(temporary_path, path.stat().st_mode)
            with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as stream:
                stream.write(text)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary_path, path)
            temporary_path = None
        finally:
            if temporary_path is not None:
                try:
                    temporary_path.unlink()
                except FileNotFoundError:
                    pass


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(description="Проверить .wayfinder/map.md и .wayfinder/answer-key.md")
    parser.add_argument("map", type=Path, help="Путь к map.md")
    parser.add_argument("answer_key", type=Path, help="Путь к answer-key.md")
    actions = parser.add_mutually_exclusive_group()
    actions.add_argument("--seal", action="store_true", help="Зафиксировать черновик и сбросить одобрение")
    actions.add_argument("--approve", action="store_true", help="Создать новую запись одобрения")
    parser.add_argument("--authority", choices=sorted(APPROVAL_AUTHORITIES))
    parser.add_argument("--by", dest="approved_by")
    parser.add_argument("--at", dest="approved_at")
    parser.add_argument("--json", action="store_true", help="При успехе вывести manifest и contract_sha256")
    args = parser.parse_args(argv)
    try:
        map_text = args.map.read_text(encoding="utf-8-sig")
        answer_key_text = args.answer_key.read_text(encoding="utf-8-sig")
    except OSError as exc:
        print(json.dumps({"valid": False, "ready": False, "errors": [{"code": "file.read", "message": str(exc)}]}, ensure_ascii=False, indent=2))
        return 2
    if args.seal or args.approve:
        try:
            if args.approve:
                if not args.authority or not args.approved_by:
                    raise ValueError("--approve требует --authority и --by")
                approved_at = args.approved_at or datetime.now().astimezone().isoformat()
                map_text, answer_key_text = approve_standard(
                    map_text,
                    answer_key_text,
                    authority=args.authority,
                    approved_by=args.approved_by,
                    approved_at=approved_at,
                )
            else:
                if args.authority or args.approved_by or args.approved_at:
                    raise ValueError("--authority, --by и --at применимы только с --approve")
                map_text, answer_key_text = seal_standard(map_text, answer_key_text)
            _atomic_write_text(args.answer_key, answer_key_text)
        except (OSError, ValueError) as exc:
            print(json.dumps({"valid": False, "ready": False, "errors": [{"code": "seal", "message": str(exc)}]}, ensure_ascii=False, indent=2))
            return 2
    result = validate_standard(map_text, answer_key_text)
    if args.json and result["valid"]:
        output = {"manifest": result["manifest"], "contract_sha256": result["contract_sha256"]}
    else:
        output = result
    print(json.dumps(output, ensure_ascii=False, indent=2))
    return 0 if result["valid"] else 1


if __name__ == "__main__":
    sys.exit(main())
