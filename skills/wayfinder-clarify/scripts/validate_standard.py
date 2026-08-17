#!/usr/bin/env python3
"""Проверить согласованность стандарта Wayfinder без внешних зависимостей."""

from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import datetime
from pathlib import Path
from typing import Any


SCHEMA_VERSION = "1.0"
BEGIN_MARKER = "<!-- WAYFINDER-MANIFEST:BEGIN -->"
END_MARKER = "<!-- WAYFINDER-MANIFEST:END -->"
DECISION_ID_RE = re.compile(r"^D-\d{3,}$")
CRITERION_ID_RE = re.compile(r"^C-\d{3,}$")
STANDARD_ID_RE = re.compile(r"^WF-[A-Z0-9][A-Z0-9._-]{2,63}$")
REVISION_RE = re.compile(r"^R-[A-Z0-9][A-Z0-9._-]*$")
GIT_SHA_RE = re.compile(r"^(?:[0-9a-fA-F]{40}|[0-9a-fA-F]{64})$")
VERIFICATION_TYPES = {
    "automated_test",
    "command",
    "static_analysis",
    "manual_observation",
    "artifact_inspection",
}
MACHINE_VERIFICATION_TYPES = {"automated_test", "command", "static_analysis"}
OBSERVABLE_CONTRACT_FIELDS = (
    "public_input_or_action",
    "result_shape",
    "failures",
    "environment_platforms",
    "constraints",
    "recovery",
)


def _error(errors: list[dict[str, str]], code: str, message: str) -> None:
    errors.append({"code": code, "message": message})


def _nonempty_string(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _id_is_visible(text: str, item_id: str) -> bool:
    return re.search(
        rf"(?<![A-Z0-9-]){re.escape(item_id)}(?![A-Z0-9-])", text
    ) is not None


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


def _answer_key_without_manifest(answer_key_text: str) -> str:
    if answer_key_text.count(BEGIN_MARKER) != 1 or answer_key_text.count(END_MARKER) != 1:
        return answer_key_text
    before, remainder = answer_key_text.split(BEGIN_MARKER, 1)
    _, after = remainder.split(END_MARKER, 1)
    return before + after


def validate_standard(map_text: str, answer_key_text: str) -> dict[str, Any]:
    """Вернуть машиночитаемый итог проверки двух текстов."""

    errors: list[dict[str, str]] = []
    manifest, extraction_error = extract_manifest(answer_key_text)
    if extraction_error:
        _error(errors, "manifest.extract", extraction_error)
        return {
            "valid": False,
            "schema_version": None,
            "standard_id": None,
            "revision": None,
            "counts": {"decisions": 0, "criteria": 0, "errors": len(errors)},
            "errors": errors,
        }

    assert manifest is not None
    schema_version = manifest.get("schema_version")
    standard_id = manifest.get("standard_id")
    revision = manifest.get("revision")

    if schema_version != SCHEMA_VERSION:
        _error(
            errors,
            "schema.version",
            f"schema_version должен быть равен {SCHEMA_VERSION!r}",
        )
    if not _nonempty_string(standard_id) or not STANDARD_ID_RE.fullmatch(standard_id):
        _error(errors, "standard.id", "standard_id должен соответствовать виду WF-NAME-001")
    if not _nonempty_string(revision) or not REVISION_RE.fullmatch(revision):
        _error(errors, "standard.revision", "revision должен соответствовать виду R-001")

    confirmed = manifest.get("confirmed")
    if not isinstance(confirmed, dict):
        _error(errors, "confirmed.type", "confirmed должен быть объектом")
    else:
        if confirmed.get("value") is not True:
            _error(errors, "confirmed.value", "Стандарт не подтверждён явно")
        if confirmed.get("revision") != revision:
            _error(errors, "confirmed.revision", "confirmed.revision не совпадает с revision")
        if not _nonempty_string(confirmed.get("by")):
            _error(errors, "confirmed.by", "Не указан подтвердивший стандарт")
        confirmed_at = confirmed.get("at")
        if not _nonempty_string(confirmed_at):
            _error(errors, "confirmed.at", "Не указано время подтверждения")
        else:
            try:
                datetime.fromisoformat(confirmed_at.replace("Z", "+00:00"))
            except ValueError:
                _error(errors, "confirmed.at", "Время подтверждения должно быть в формате ISO 8601")

    source = manifest.get("source")
    if not isinstance(source, dict):
        _error(errors, "source.type", "source должен быть объектом")
    else:
        if "git_sha" not in source:
            _error(errors, "source.git_sha", "В source отсутствует поле git_sha")
        if "dirty" not in source:
            _error(errors, "source.dirty", "В source отсутствует поле dirty")
        git_sha = source.get("git_sha")
        dirty = source.get("dirty")
        if git_sha is None or dirty is None:
            if not (git_sha is None and dirty is None):
                _error(
                    errors,
                    "source.pair",
                    "Для проекта вне Git поля source.git_sha и source.dirty должны быть null одновременно",
                )
        else:
            if not isinstance(git_sha, str) or not GIT_SHA_RE.fullmatch(git_sha):
                _error(errors, "source.git_sha", "source.git_sha должен быть полным SHA Git")
            if not isinstance(dirty, bool):
                _error(errors, "source.dirty", "source.dirty должен быть логическим значением")

    observable_contract = manifest.get("observable_contract")
    if not isinstance(observable_contract, dict):
        _error(errors, "observable_contract.type", "observable_contract должен быть объектом")
    else:
        for field in OBSERVABLE_CONTRACT_FIELDS:
            if not _nonempty_string(observable_contract.get(field)):
                _error(
                    errors,
                    f"observable_contract.{field}",
                    f"observable_contract.{field} должен быть непустой строкой",
                )

    raw_decisions = manifest.get("decisions")
    raw_criteria = manifest.get("criteria")
    decisions = raw_decisions if isinstance(raw_decisions, list) else []
    criteria = raw_criteria if isinstance(raw_criteria, list) else []
    if not isinstance(raw_decisions, list) or not decisions:
        _error(errors, "decisions.type", "decisions должен быть непустым массивом")
    if not isinstance(raw_criteria, list) or not criteria:
        _error(errors, "criteria.type", "criteria должен быть непустым массивом")

    decision_ids: list[str] = []
    criterion_ids: list[str] = []
    decision_pairs: set[tuple[str, str]] = set()
    criterion_pairs: set[tuple[str, str]] = set()

    for index, decision in enumerate(decisions):
        if not isinstance(decision, dict):
            _error(errors, "decision.type", f"decisions[{index}] должен быть объектом")
            continue
        decision_id = decision.get("id")
        if not isinstance(decision_id, str) or not DECISION_ID_RE.fullmatch(decision_id):
            _error(errors, "decision.id", f"Некорректный идентификатор решения в decisions[{index}]")
            continue
        decision_ids.append(decision_id)
        linked = decision.get("criterion_ids")
        if not isinstance(linked, list) or not linked:
            _error(errors, "decision.coverage", f"{decision_id} не связан ни с одним критерием")
            continue
        if len(linked) != len(set(item for item in linked if isinstance(item, str))):
            _error(errors, "decision.links_duplicate", f"{decision_id} содержит повторные criterion_ids")
        for criterion_id in linked:
            if not isinstance(criterion_id, str) or not CRITERION_ID_RE.fullmatch(criterion_id):
                _error(errors, "decision.link", f"{decision_id} ссылается на некорректный criterion_id")
                continue
            decision_pairs.add((decision_id, criterion_id))

    answer_prose = _answer_key_without_manifest(answer_key_text)
    for index, criterion in enumerate(criteria):
        if not isinstance(criterion, dict):
            _error(errors, "criterion.type", f"criteria[{index}] должен быть объектом")
            continue
        criterion_id = criterion.get("id")
        if not isinstance(criterion_id, str) or not CRITERION_ID_RE.fullmatch(criterion_id):
            _error(errors, "criterion.id", f"Некорректный идентификатор критерия в criteria[{index}]")
            continue
        criterion_ids.append(criterion_id)
        if not _nonempty_string(criterion.get("statement")):
            _error(
                errors,
                "criterion.statement",
                f"{criterion_id}: statement должен быть непустой замороженной формулировкой критерия",
            )
        linked = criterion.get("decision_ids")
        if not isinstance(linked, list) or not linked:
            _error(errors, "criterion.coverage", f"{criterion_id} не связан ни с одним решением")
        else:
            if len(linked) != len(set(item for item in linked if isinstance(item, str))):
                _error(errors, "criterion.links_duplicate", f"{criterion_id} содержит повторные decision_ids")
            for decision_id in linked:
                if not isinstance(decision_id, str) or not DECISION_ID_RE.fullmatch(decision_id):
                    _error(errors, "criterion.link", f"{criterion_id} ссылается на некорректный decision_id")
                    continue
                criterion_pairs.add((decision_id, criterion_id))

        verification = criterion.get("verification")
        if not isinstance(verification, dict):
            _error(errors, "verification.type", f"{criterion_id}: verification должен быть объектом")
        else:
            verification_type = verification.get("type")
            if verification_type not in VERIFICATION_TYPES:
                _error(
                    errors,
                    "verification.kind",
                    f"{criterion_id}: неизвестный verification.type {verification_type!r}",
                )
            if not _nonempty_string(verification.get("procedure")):
                _error(errors, "verification.procedure", f"{criterion_id}: не указана процедура проверки")
            if not _nonempty_string(verification.get("expected")):
                _error(errors, "verification.expected", f"{criterion_id}: не указано ожидаемое свидетельство")
            if verification_type in MACHINE_VERIFICATION_TYPES:
                argv = verification.get("argv")
                if (
                    not isinstance(argv, list)
                    or not argv
                    or any(not isinstance(part, str) or not part or "\0" in part for part in argv)
                ):
                    _error(
                        errors,
                        "verification.argv",
                        f"{criterion_id}: машинная проверка требует argv как непустой массив строк",
                    )
                if "shell" in verification:
                    _error(
                        errors,
                        "verification.shell",
                        f"{criterion_id}: поле shell запрещено; argv выполняется напрямую",
                    )

    for duplicate in sorted({item for item in decision_ids if decision_ids.count(item) > 1}):
        _error(errors, "decision.duplicate", f"Повторяется идентификатор решения {duplicate}")
    for duplicate in sorted({item for item in criterion_ids if criterion_ids.count(item) > 1}):
        _error(errors, "criterion.duplicate", f"Повторяется идентификатор критерия {duplicate}")

    for decision_id in sorted(set(decision_ids)):
        if not _id_is_visible(map_text, decision_id):
            _error(errors, "decision.missing_in_map", f"{decision_id} отсутствует в map.md")
    for criterion_id in sorted(set(criterion_ids)):
        if not _id_is_visible(answer_prose, criterion_id):
            _error(errors, "criterion.missing_in_key", f"{criterion_id} отсутствует в видимой части answer-key.md")

    for pair in sorted(decision_pairs - criterion_pairs):
        _error(errors, "coverage.decision_only", f"Связь {pair[0]} -> {pair[1]} не отражена в критерии")
    for pair in sorted(criterion_pairs - decision_pairs):
        _error(errors, "coverage.criterion_only", f"Связь {pair[1]} -> {pair[0]} не отражена в решении")

    blocking = manifest.get("blocking_uncertainties")
    if not isinstance(blocking, list):
        _error(errors, "uncertainties.type", "blocking_uncertainties должен быть массивом")
    elif blocking:
        _error(errors, "uncertainties.open", "Остались открытые блокирующие неопределённости")

    return {
        "valid": not errors,
        "schema_version": schema_version,
        "standard_id": standard_id,
        "revision": revision,
        "manifest": manifest,
        "counts": {
            "decisions": len(decision_ids),
            "criteria": len(criterion_ids),
            "errors": len(errors),
        },
        "errors": errors,
    }


def main(argv: list[str] | None = None) -> int:
    # Включить UTF-8 до argparse, поскольку сам argparse может печатать справку и ошибки.
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(
        description="Проверить .wayfinder/map.md и .wayfinder/answer-key.md"
    )
    parser.add_argument("map", type=Path, help="Путь к map.md")
    parser.add_argument("answer_key", type=Path, help="Путь к answer-key.md")
    args = parser.parse_args(argv)

    try:
        map_text = args.map.read_text(encoding="utf-8-sig")
        answer_key_text = args.answer_key.read_text(encoding="utf-8-sig")
    except OSError as exc:
        result = {
            "valid": False,
            "schema_version": None,
            "standard_id": None,
            "revision": None,
            "counts": {"decisions": 0, "criteria": 0, "errors": 1},
            "errors": [{"code": "file.read", "message": str(exc)}],
        }
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 2

    result = validate_standard(map_text, answer_key_text)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result["valid"] else 1


if __name__ == "__main__":
    sys.exit(main())
