#!/usr/bin/env python3
"""Безопасно преобразовать стандарт Wayfinder Mini 1.0 в черновик 2.0."""

from __future__ import annotations

import argparse
import copy
import json
import re
import sys
from pathlib import Path
from typing import Any

from validate_standard import (
    BEGIN_MARKER,
    END_MARKER,
    compute_contract_sha256,
    compute_approval_sha256,
    extract_manifest,
    parse_visible_criteria,
)


class MigrationError(ValueError):
    """Вход 1.0 неоднозначен либо не подходит для безопасной миграции."""


VERIFY_MODE = {
    "automated_test": "automated",
    "command": "automated",
    "static_analysis": "automated",
    "manual_observation": "manual",
    "artifact_inspection": "inspection",
}
GIT_SHA_RE = re.compile(r"^(?:[0-9a-fA-F]{40}|[0-9a-fA-F]{64})$")


def _nonempty(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _visible_criteria(answer_key_text: str) -> dict[str, str]:
    prose = answer_key_text.split(BEGIN_MARKER, 1)[0]
    headings, duplicates = parse_visible_criteria(prose)
    if duplicates:
        raise MigrationError(f"В видимой части повторяется критерий {duplicates[0]}")
    return headings


def _next_revision(revision: str) -> str:
    match = re.fullmatch(r"R-(\d+)", revision)
    if match:
        width = len(match.group(1))
        return f"R-{int(match.group(1)) + 1:0{width}d}"
    if re.fullmatch(r"R-[A-Z0-9][A-Z0-9._-]*", revision):
        return revision + "-V2"
    raise MigrationError("revision версии 1.0 не соответствует виду R-001")


def _validate_and_collect(manifest: dict[str, Any], answer_key_text: str) -> None:
    if manifest.get("schema_version") != "1.0":
        raise MigrationError("Мигратор принимает только schema_version 1.0")
    if not _nonempty(manifest.get("standard_id")):
        raise MigrationError("В версии 1.0 отсутствует standard_id")
    if not _nonempty(manifest.get("revision")):
        raise MigrationError("В версии 1.0 отсутствует revision")

    decisions = manifest.get("decisions")
    criteria = manifest.get("criteria")
    if not isinstance(decisions, list) or not decisions:
        raise MigrationError("decisions версии 1.0 должен быть непустым массивом")
    if not isinstance(criteria, list) or not criteria:
        raise MigrationError("criteria версии 1.0 должен быть непустым массивом")

    visible = _visible_criteria(answer_key_text)
    manifest_statements: dict[str, str] = {}
    for criterion in criteria:
        if not isinstance(criterion, dict):
            raise MigrationError("Каждый критерий версии 1.0 должен быть объектом")
        criterion_id = criterion.get("id")
        statement = criterion.get("statement")
        if not _nonempty(criterion_id) or not _nonempty(statement):
            raise MigrationError("У каждого критерия версии 1.0 нужны id и statement")
        if criterion_id in manifest_statements:
            raise MigrationError(f"В манифесте повторяется критерий {criterion_id}")
        manifest_statements[criterion_id] = statement

    if set(visible) != set(manifest_statements):
        missing = sorted(set(manifest_statements) - set(visible))
        extra = sorted(set(visible) - set(manifest_statements))
        details = []
        if missing:
            details.append("нет в видимой части: " + ", ".join(missing))
        if extra:
            details.append("нет в манифесте: " + ", ".join(extra))
        raise MigrationError("Наборы видимых и машинных критериев расходятся (" + "; ".join(details) + ")")
    for criterion_id, statement in manifest_statements.items():
        if visible[criterion_id] != statement:
            raise MigrationError(
                f"{criterion_id}: видимый заголовок и manifest.statement расходятся; "
                "миграция не может выбрать одну из версий"
            )

    decision_links: set[tuple[str, str]] = set()
    decision_ids: set[str] = set()
    for decision in decisions:
        if not isinstance(decision, dict) or not _nonempty(decision.get("id")):
            raise MigrationError("У каждого решения версии 1.0 нужен id")
        decision_id = decision["id"]
        if decision_id in decision_ids:
            raise MigrationError(f"В манифесте повторяется решение {decision_id}")
        decision_ids.add(decision_id)
        linked = decision.get("criterion_ids")
        if not isinstance(linked, list) or any(not _nonempty(item) for item in linked):
            raise MigrationError(f"{decision_id}: criterion_ids должен быть массивом строк")
        decision_links.update((decision_id, criterion_id) for criterion_id in linked)

    criterion_links: set[tuple[str, str]] = set()
    for criterion in criteria:
        criterion_id = criterion["id"]
        linked = criterion.get("decision_ids")
        if not isinstance(linked, list) or any(not _nonempty(item) for item in linked):
            raise MigrationError(f"{criterion_id}: decision_ids должен быть массивом строк")
        criterion_links.update((decision_id, criterion_id) for decision_id in linked)
    if decision_links != criterion_links:
        raise MigrationError("Двусторонние связи решений и критериев в версии 1.0 расходятся")

    contract = manifest.get("observable_contract")
    required = {
        "public_input_or_action", "result_shape", "failures",
        "environment_platforms", "constraints", "recovery",
    }
    if not isinstance(contract, dict) or any(not _nonempty(contract.get(field)) for field in required):
        raise MigrationError("observable_contract версии 1.0 заполнен не полностью")
    uncertainties = manifest.get("blocking_uncertainties")
    if not isinstance(uncertainties, list) or any(not _nonempty(item) for item in uncertainties):
        raise MigrationError("blocking_uncertainties версии 1.0 должен быть массивом строк")


def migrate_manifest_v1(manifest: dict[str, Any]) -> dict[str, Any]:
    """Преобразовать уже проверенный манифест; старое confirmed не переносится."""
    old = copy.deepcopy(manifest)
    contract = old["observable_contract"]
    uncertainties = list(old.get("blocking_uncertainties") or [])
    uncertainties.extend([
        "Граница «не входит» отсутствовала в схеме 1.0 и требует явного уточнения",
        "Преобразованные полярности и способы проверки требуют повторной сверки владельцем",
    ])

    source = old.get("source")
    if not isinstance(source, dict):
        raise MigrationError("source версии 1.0 должен быть объектом")
    git_sha, dirty = source.get("git_sha"), source.get("dirty")
    if dirty is True:
        if not _nonempty(git_sha) or not GIT_SHA_RE.fullmatch(git_sha):
            raise MigrationError("source.git_sha версии 1.0 должен быть полным SHA Git")
        new_source = {"git_sha": None, "dirty": None, "working_tree_sha256": None}
        uncertainties.append(
            "Старый стандарт ссылался на изменённое дерево без снимка; источник нужно зафиксировать заново"
        )
    elif dirty is False and _nonempty(git_sha):
        if not GIT_SHA_RE.fullmatch(git_sha):
            raise MigrationError("source.git_sha версии 1.0 должен быть полным SHA Git")
        new_source = {"git_sha": git_sha, "dirty": False, "working_tree_sha256": None}
    elif git_sha is None and dirty is None:
        new_source = {"git_sha": None, "dirty": None, "working_tree_sha256": None}
    else:
        raise MigrationError("Поля source.git_sha и source.dirty версии 1.0 противоречат друг другу")

    criteria = []
    for old_criterion in old["criteria"]:
        old_verification = old_criterion.get("verification")
        if not isinstance(old_verification, dict):
            raise MigrationError(f"{old_criterion['id']}: verification должен быть объектом")
        old_type = old_verification.get("type")
        mode = VERIFY_MODE.get(old_type)
        if mode is None:
            raise MigrationError(f"{old_criterion['id']}: неизвестный verification.type {old_type!r}")
        procedure = old_verification.get("procedure")
        expected = old_verification.get("expected")
        if not _nonempty(procedure) or not _nonempty(expected):
            raise MigrationError(f"{old_criterion['id']}: procedure и expected обязательны")
        if "shell" in old_verification:
            raise MigrationError(f"{old_criterion['id']}: поле shell версии 1.0 запрещено")
        verification: dict[str, Any] = {
            "mode": mode,
            "procedure": procedure,
            "expected": expected,
            "environment": contract["environment_platforms"],
        }
        if mode == "automated" and "argv" in old_verification:
            argv = old_verification["argv"]
            if not isinstance(argv, list) or not argv or any(
                not _nonempty(item) or "\0" in item for item in argv
            ):
                raise MigrationError(f"{old_criterion['id']}: argv должен быть непустым массивом строк")
            verification["automation"] = {"argv": argv, "expected_exit_code": 0}
        criteria.append({
            "id": old_criterion["id"],
            "polarity": "must",
            "statement": old_criterion["statement"],
            "decision_ids": list(old_criterion.get("decision_ids") or []),
            "verification": verification,
        })

    return {
        "schema_version": "2.0",
        "standard_id": old["standard_id"],
        "revision": _next_revision(old["revision"]),
        "status": "draft",
        "source": new_source,
        "contract": {
            "destination": contract["result_shape"],
            "in_scope": [contract["public_input_or_action"]],
            "out_of_scope": ["Не было зафиксировано в схеме 1.0; требуется уточнение"],
            "constraints": [contract["constraints"]],
            "failures": [contract["failures"]],
            "recovery": [contract["recovery"]],
            "environment": [contract["environment_platforms"]],
        },
        "decisions": [{"id": decision["id"]} for decision in old["decisions"]],
        "criteria": criteria,
        "blocking_uncertainties": list(dict.fromkeys(uncertainties)),
        "integrity": {"contract_sha256": "0" * 64, "approval_sha256": "0" * 64},
        "approval": {
            "value": False,
            "authority": None,
            "revision": _next_revision(old["revision"]),
            "by": None,
            "at": None,
            "contract_sha256": "0" * 64,
        },
    }


def migrate_documents(map_text: str, answer_key_text: str) -> tuple[str, str, dict[str, Any]]:
    manifest, error = extract_manifest(answer_key_text)
    if error or manifest is None:
        raise MigrationError(error or "Манифест не найден")
    _validate_and_collect(manifest, answer_key_text)
    migrated = migrate_manifest_v1(manifest)
    notice = (
        "> Миграция 1.0 → 2.0: это новый черновик. Старое `confirmed` не является "
        "одобрением этой редакции.\n\n"
    )
    new_map = notice + map_text.lstrip("\ufeff")
    before, remainder = answer_key_text.split(BEGIN_MARKER, 1)
    _, after = remainder.split(END_MARKER, 1)
    new_answer = (
        notice + before.lstrip("\ufeff") + BEGIN_MARKER + "\n```json\n"
        + json.dumps(migrated, ensure_ascii=False, indent=2) + "\n```\n"
        + END_MARKER + after
    )
    digest = compute_contract_sha256(new_map, new_answer, migrated)
    migrated["integrity"]["contract_sha256"] = digest
    migrated["approval"]["contract_sha256"] = digest
    migrated["integrity"]["approval_sha256"] = compute_approval_sha256(migrated["approval"])
    new_answer = (
        notice + before.lstrip("\ufeff") + BEGIN_MARKER + "\n```json\n"
        + json.dumps(migrated, ensure_ascii=False, indent=2) + "\n```\n"
        + END_MARKER + after
    )
    return new_map, new_answer, migrated


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(description="Создать новый черновик Wayfinder Mini 2.0 из стандарта 1.0")
    parser.add_argument("map", type=Path, help="Исходный map.md версии 1.0")
    parser.add_argument("answer_key", type=Path, help="Исходный answer-key.md версии 1.0")
    parser.add_argument(
        "--output-dir", type=Path,
        help="Новый каталог результата; по умолчанию <каталог answer-key>/migrated-v2",
    )
    args = parser.parse_args(argv)
    output_dir = args.output_dir or (args.answer_key.parent / "migrated-v2")
    output_map = output_dir / "map.md"
    output_answer = output_dir / "answer-key.md"
    try:
        source_map = args.map.resolve()
        source_answer = args.answer_key.resolve()
        if output_map.resolve() in {source_map, source_answer} or output_answer.resolve() in {source_map, source_answer}:
            raise MigrationError("Каталог результата не может указывать на исходные файлы")
        if output_map.exists() or output_answer.exists():
            raise MigrationError("Файлы результата уже существуют; мигратор их не перезаписывает")
        map_text = args.map.read_text(encoding="utf-8-sig")
        answer_text = args.answer_key.read_text(encoding="utf-8-sig")
        new_map, new_answer, manifest = migrate_documents(map_text, answer_text)
        output_dir.mkdir(parents=True, exist_ok=True)
        output_map.write_text(new_map, encoding="utf-8", newline="\n")
        output_answer.write_text(new_answer, encoding="utf-8", newline="\n")
    except (OSError, MigrationError) as exc:
        print(json.dumps({"migrated": False, "error": str(exc)}, ensure_ascii=False, indent=2))
        return 1
    print(json.dumps({
        "migrated": True,
        "status": "draft",
        "standard_id": manifest["standard_id"],
        "revision": manifest["revision"],
        "map": str(output_map.resolve()),
        "answer_key": str(output_answer.resolve()),
        "requires_new_approval": True,
    }, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
