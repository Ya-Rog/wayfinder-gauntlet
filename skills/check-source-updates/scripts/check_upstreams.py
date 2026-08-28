#!/usr/bin/env python3
"""Проверяет удалённые SHA источников без изменения файлов."""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Callable, Mapping, Sequence


SHA40_RE = re.compile(r"^[0-9a-f]{40}$")
ID_RE = re.compile(r"^[a-z][a-z0-9-]*$")
BRANCH_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]*$")
RELATIONSHIPS = {"semantic-port", "conceptual-derivative", "modified-code"}


class LockError(ValueError):
    """Некорректный единый реестр источников."""


@dataclass(frozen=True)
class Source:
    source_id: str
    display_name: str
    repository_url: str
    branch: str
    baseline_commit: str
    relationship: str
    tracked_paths: tuple[str, ...]
    local_targets: tuple[str, ...]
    lineage: tuple[tuple[str, str], ...]
    notice_or_license: str
    invariants: tuple[str, ...]


@dataclass(frozen=True)
class Result:
    source: Source
    status: str
    remote_commit: str | None = None
    error: str | None = None


def default_lock_path() -> Path:
    return Path(__file__).resolve().parents[3] / "upstreams.lock.json"


def _nonempty_string(value: object, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise LockError(f"поле {field} должно быть непустой строкой")
    return value


def _validate_paths(value: object, source_id: str, field: str) -> tuple[str, ...]:
    if not isinstance(value, list) or not value:
        raise LockError(f"{source_id}: {field} должен быть непустым списком")
    paths: list[str] = []
    for index, item in enumerate(value):
        path = _nonempty_string(item, f"{source_id}.{field}[{index}]")
        if Path(path).is_absolute() or ".." in Path(path).parts:
            raise LockError(f"{source_id}: недопустимый отслеживаемый путь {path!r}")
        paths.append(path.replace("\\", "/"))
    return tuple(paths)


def _validate_lineage(value: object, source_id: str) -> tuple[tuple[str, str], ...]:
    if not isinstance(value, list) or not value:
        raise LockError(f"{source_id}: lineage должен быть непустым списком")
    result: list[tuple[str, str]] = []
    for index, item in enumerate(value):
        if not isinstance(item, dict) or set(item) != {"path", "source_revision"}:
            raise LockError(
                f"{source_id}.lineage[{index}] должен содержать только path и source_revision"
            )
        path = _validate_paths([item.get("path")], source_id, f"lineage[{index}].path")[0]
        revision = _nonempty_string(
            item.get("source_revision"), f"{source_id}.lineage[{index}].source_revision"
        ).lower()
        if not SHA40_RE.fullmatch(revision):
            raise LockError(f"{source_id}.lineage[{index}]: source_revision должен быть полным SHA")
        result.append((path, revision))
    return tuple(result)


def _validate_invariants(value: object, source_id: str) -> tuple[str, ...]:
    if not isinstance(value, list) or not value:
        raise LockError(f"{source_id}: invariants должен быть непустым списком")
    return tuple(
        _nonempty_string(item, f"{source_id}.invariants[{index}]")
        for index, item in enumerate(value)
    )


def _validate_notice(value: object, source_id: str) -> str:
    reference = _nonempty_string(value, f"{source_id}.notice_or_license")
    if reference.startswith("https://"):
        return reference
    path = Path(reference)
    if path.is_absolute() or ".." in path.parts:
        raise LockError(f"{source_id}: notice_or_license должен быть безопасным относительным путём или HTTPS URL")
    return reference.replace("\\", "/")


def load_sources(lock_path: Path) -> list[Source]:
    try:
        raw = json.loads(lock_path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise LockError(f"единый реестр не найден: {lock_path}") from exc
    except (OSError, json.JSONDecodeError) as exc:
        raise LockError(f"не удалось прочитать единый реестр: {exc}") from exc

    if not isinstance(raw, dict) or raw.get("schema_version") != 1:
        raise LockError("поддерживается только schema_version = 1")
    if set(raw) != {"schema_version", "baseline_observed_at", "sources"}:
        raise LockError("корень реестра должен содержать только schema_version, baseline_observed_at и sources")
    observed = _nonempty_string(raw.get("baseline_observed_at"), "baseline_observed_at")
    try:
        if date.fromisoformat(observed).isoformat() != observed:
            raise ValueError
    except ValueError as exc:
        raise LockError("baseline_observed_at должен быть датой YYYY-MM-DD") from exc
    items = raw.get("sources")
    if not isinstance(items, list) or not items:
        raise LockError("sources должен быть непустым списком")

    sources: list[Source] = []
    seen: set[str] = set()
    for index, item in enumerate(items):
        if not isinstance(item, dict):
            raise LockError(f"sources[{index}] должен быть объектом")
        expected_fields = {
            "id", "display_name", "repository_url", "branch", "baseline_commit",
            "relationship", "tracked_paths", "local_targets", "lineage",
            "notice_or_license", "invariants",
        }
        if set(item) != expected_fields:
            missing = sorted(expected_fields - set(item))
            unknown = sorted(set(item) - expected_fields)
            raise LockError(
                f"sources[{index}]: неполный паспорт; отсутствуют {missing}, неизвестны {unknown}"
            )
        source_id = _nonempty_string(item.get("id"), f"sources[{index}].id")
        if not ID_RE.fullmatch(source_id):
            raise LockError(f"недопустимый id источника: {source_id!r}")
        if source_id in seen:
            raise LockError(f"повторяющийся id источника: {source_id}")
        seen.add(source_id)

        branch = _nonempty_string(item.get("branch"), f"{source_id}.branch")
        if not BRANCH_RE.fullmatch(branch) or ".." in branch or branch.endswith("/"):
            raise LockError(f"{source_id}: недопустимое имя ветки {branch!r}")

        baseline = _nonempty_string(
            item.get("baseline_commit"), f"{source_id}.baseline_commit"
        ).lower()
        if not SHA40_RE.fullmatch(baseline):
            raise LockError(f"{source_id}: baseline_commit должен быть полным SHA")

        relationship = _nonempty_string(
            item.get("relationship"), f"{source_id}.relationship"
        )
        if relationship not in RELATIONSHIPS:
            raise LockError(f"{source_id}: неизвестный тип связи {relationship!r}")

        url = _nonempty_string(item.get("repository_url"), f"{source_id}.repository_url")
        if not url.startswith("https://github.com/") or not url.endswith(".git"):
            raise LockError(f"{source_id}: ожидается HTTPS URL GitHub с окончанием .git")

        sources.append(
            Source(
                source_id=source_id,
                display_name=_nonempty_string(
                    item.get("display_name"), f"{source_id}.display_name"
                ),
                repository_url=url,
                branch=branch,
                baseline_commit=baseline,
                relationship=relationship,
                tracked_paths=_validate_paths(item.get("tracked_paths"), source_id, "tracked_paths"),
                local_targets=_validate_paths(item.get("local_targets"), source_id, "local_targets"),
                lineage=_validate_lineage(item.get("lineage"), source_id),
                notice_or_license=_validate_notice(item.get("notice_or_license"), source_id),
                invariants=_validate_invariants(item.get("invariants"), source_id),
            )
        )
    return sources


def fetch_remote_head(source: Source, timeout: float = 30.0) -> str:
    ref = f"refs/heads/{source.branch}"
    try:
        completed = subprocess.run(
            ["git", "ls-remote", "--exit-code", source.repository_url, ref],
            check=False,
            capture_output=True,
            text=True,
            timeout=timeout,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise RuntimeError(f"git ls-remote не выполнен: {exc}") from exc
    if completed.returncode != 0:
        detail = (completed.stderr or completed.stdout).strip()
        raise RuntimeError(detail or f"git ls-remote завершился с кодом {completed.returncode}")

    matches: list[str] = []
    for line in completed.stdout.splitlines():
        fields = line.split()
        if len(fields) == 2 and fields[1] == ref and SHA40_RE.fullmatch(fields[0].lower()):
            matches.append(fields[0].lower())
    if len(matches) != 1:
        raise RuntimeError(f"ожидался один полный SHA для {ref}, получено: {len(matches)}")
    return matches[0]


def check_sources(
    sources: Sequence[Source],
    fetcher: Callable[[Source], str],
) -> list[Result]:
    results: list[Result] = []
    for source in sources:
        try:
            remote = fetcher(source).lower()
            if not SHA40_RE.fullmatch(remote):
                raise RuntimeError("получен неполный или некорректный SHA")
            status = "current" if remote == source.baseline_commit else "update"
            results.append(Result(source=source, status=status, remote_commit=remote))
        except Exception as exc:  # Отчёт должен сохранить ошибки отдельных источников.
            results.append(Result(source=source, status="error", error=str(exc)))
    return results


def load_fixture_heads(path: Path) -> Mapping[str, str]:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise LockError(f"не удалось прочитать файл тестовых SHA: {exc}") from exc
    if not isinstance(raw, dict) or not all(
        isinstance(key, str) and isinstance(value, str) for key, value in raw.items()
    ):
        raise LockError("файл тестовых SHA должен быть объектом id -> SHA")
    return raw


def result_exit_code(results: Sequence[Result]) -> int:
    if any(item.status == "error" for item in results):
        return 3
    if any(item.status == "update" for item in results):
        return 2
    return 0


def render_text(results: Sequence[Result], lock_path: Path, source_kind: str) -> str:
    labels = {
        "current": "новых upstream-коммитов после просмотренной точки нет",
        "update": "есть новые upstream-коммиты",
        "error": "ошибка",
    }
    lines = [f"Единый реестр: {lock_path}", f"Источник SHA: {source_kind}"]
    for item in results:
        line = f"[{labels[item.status]}] {item.source.source_id}: {item.source.display_name}"
        if item.status == "current":
            line += (
                f" — просмотрено {item.source.baseline_commit}; "
                f"связь {item.source.relationship}"
            )
        elif item.status == "update":
            line += f" — {item.source.baseline_commit} -> {item.remote_commit}"
        else:
            line += f" — {item.error}"
        lines.append(line)
    updates = sum(item.status == "update" for item in results)
    errors = sum(item.status == "error" for item in results)
    lines.append(f"Итог: обновлений {updates}, ошибок {errors}.")
    if updates:
        lines.append("Новые SHA требуют просмотра tracked_paths; ничего не применено.")
    return "\n".join(lines)


def render_json(results: Sequence[Result], lock_path: Path, source_kind: str) -> str:
    payload = {
        "schema_version": 1,
        "lock_path": str(lock_path),
        "head_source": source_kind,
        "summary": {
            "current": sum(item.status == "current" for item in results),
            "updates": sum(item.status == "update" for item in results),
            "errors": sum(item.status == "error" for item in results),
        },
        "results": [
            {
                "id": item.source.source_id,
                "display_name": item.source.display_name,
                "relationship": item.source.relationship,
                "status": item.status,
                "baseline_commit": item.source.baseline_commit,
                "remote_commit": item.remote_commit,
                "tracked_paths": list(item.source.tracked_paths),
                "local_targets": list(item.source.local_targets),
                "lineage": [
                    {"path": path, "source_revision": revision}
                    for path, revision in item.source.lineage
                ],
                "notice_or_license": item.source.notice_or_license,
                "invariants": list(item.source.invariants),
                "error": item.error,
            }
            for item in results
        ],
        "mutation_performed": False,
    }
    return json.dumps(payload, ensure_ascii=False, indent=2)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Только читает единый реестр и проверяет SHA удалённых веток."
    )
    parser.add_argument("--lock", type=Path, default=default_lock_path())
    parser.add_argument("--json", action="store_true", help="вывести машинный отчёт")
    parser.add_argument("--timeout", type=float, default=30.0)
    parser.add_argument(
        "--heads",
        type=Path,
        help="взять SHA из локального файла id -> SHA вместо сети (для тестов и аудита)",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(encoding="utf-8")
    args = build_parser().parse_args(argv)
    if args.timeout <= 0:
        print("Ошибка: --timeout должен быть положительным", file=sys.stderr)
        return 3
    try:
        lock_path = args.lock.resolve()
        sources = load_sources(lock_path)
        if args.heads:
            heads = load_fixture_heads(args.heads)

            def fixture_fetcher(source: Source) -> str:
                try:
                    return heads[source.source_id]
                except KeyError as exc:
                    raise RuntimeError(f"нет тестового SHA для {source.source_id}") from exc

            fetcher = fixture_fetcher
            source_kind = f"локальный файл {args.heads.resolve()}"
        else:
            fetcher = lambda source: fetch_remote_head(source, args.timeout)
            source_kind = "git ls-remote"
        results = check_sources(sources, fetcher)
    except LockError as exc:
        print(f"Ошибка реестра: {exc}", file=sys.stderr)
        return 3

    output = (
        render_json(results, lock_path, source_kind)
        if args.json
        else render_text(results, lock_path, source_kind)
    )
    print(output)
    return result_exit_code(results)


if __name__ == "__main__":
    raise SystemExit(main())
