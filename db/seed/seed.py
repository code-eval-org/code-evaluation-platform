"""Load problems and their test cases into PostgreSQL.

Owner: Student 2. Reads the layout of the private code-evaluation-problems
repository:

    problems/<slug>/metadata.json, statement.md, sample.json, hidden.json

Every problem and test case has a fixed UUID, so running the script again
updates the same rows and never creates duplicates. The whole run is a single
transaction: if anything fails, the database is left untouched.

Usage (after `alembic upgrade head`):

    python db/seed/seed.py --problems-dir ../code-evaluation-problems/problems \\
        --database-url "$DATABASE_URL"
"""

import argparse
import json
import os
import sys
import uuid
from dataclasses import dataclass, field
from pathlib import Path

# db/seed/seed.py -> repository root, so `db` and `shared` import from any directory.
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from sqlalchemy import create_engine, exists, inspect, select  # noqa: E402
from sqlalchemy.engine import make_url  # noqa: E402
from sqlalchemy.exc import OperationalError, SQLAlchemyError  # noqa: E402
from sqlalchemy.orm import Session  # noqa: E402

from db.models import Problem, TestCase, TestResult  # noqa: E402
from db.urls import normalize_database_url  # noqa: E402
from shared.enums import OutputMode  # noqa: E402

REQUIRED_FILES = ("metadata.json", "statement.md", "sample.json", "hidden.json")
REQUIRED_TABLES = ("problems", "test_cases", "test_results")


class SeedError(Exception):
    """The problem content is invalid, or the database is not ready."""


@dataclass(frozen=True)
class CaseData:
    id: uuid.UUID
    stdin: str
    expected_stdout: str
    is_hidden: bool


@dataclass(frozen=True)
class ProblemData:
    slug: str
    id: uuid.UUID
    title: str
    description: str
    time_limit_ms: int
    memory_limit_mb: int
    output_mode: str
    test_cases: tuple[CaseData, ...]


@dataclass
class Counter:
    inserted: int = 0
    updated: int = 0
    unchanged: int = 0

    def __str__(self) -> str:
        return f"inserted {self.inserted}, updated {self.updated}, unchanged {self.unchanged}"


@dataclass
class SeedSummary:
    problems: Counter = field(default_factory=Counter)
    test_cases: Counter = field(default_factory=Counter)
    pruned: int = 0
    lines: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


# --------------------------------------------------------------------------
# Reading and validating the files (no database involved)
# --------------------------------------------------------------------------


def _label(path: Path) -> str:
    """Short name for messages: <problem folder>/<file>."""
    return f"{path.parent.name}/{path.name}"


def _read_json(path: Path, errors: list[str]):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        errors.append(f"{_label(path)}: invalid JSON ({exc})")
    except OSError as exc:
        errors.append(f"{_label(path)}: cannot read ({exc})")
    return None


def _parse_uuid(value, where: str, errors: list[str]) -> uuid.UUID | None:
    try:
        return uuid.UUID(str(value))
    except ValueError:
        errors.append(f"{where}: {value!r} is not a valid UUID")
        return None


def _positive_int(value) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def _load_cases(path: Path, expected_hidden: bool, errors: list[str]) -> list[CaseData]:
    data = _read_json(path, errors)
    if data is None:
        return []
    if not isinstance(data, list):
        errors.append(f"{_label(path)}: must contain a JSON array of test cases")
        return []
    cases = []
    for index, item in enumerate(data, start=1):
        where = f"{_label(path)}#{index}"
        if not isinstance(item, dict):
            errors.append(f"{where}: must be an object")
            continue
        missing = [k for k in ("id", "stdin", "expected_stdout") if k not in item]
        if missing:
            errors.append(f"{where}: missing {', '.join(missing)} (every test case needs a fixed id)")
            continue
        if not isinstance(item["stdin"], str) or not isinstance(item["expected_stdout"], str):
            errors.append(f"{where}: stdin and expected_stdout must be strings")
            continue
        if "is_hidden" in item and item["is_hidden"] is not expected_hidden:
            errors.append(f"{where}: is_hidden must be {str(expected_hidden).lower()} in {path.name}")
            continue
        case_id = _parse_uuid(item["id"], f"{where} id", errors)
        if case_id is None:
            continue
        cases.append(CaseData(case_id, item["stdin"], item["expected_stdout"], expected_hidden))
    return cases


def load_problems(problems_dir: Path) -> list[ProblemData]:
    """Read and validate every problem folder. Raises SeedError listing all problems found."""
    problems_dir = Path(problems_dir)
    if not problems_dir.is_dir():
        raise SeedError(f"{problems_dir} is not a directory")
    errors: list[str] = []
    problems: list[ProblemData] = []
    seen_problem_ids: dict[uuid.UUID, str] = {}
    seen_case_ids: dict[uuid.UUID, str] = {}

    folders = sorted(
        p for p in problems_dir.iterdir() if p.is_dir() and not p.name.startswith((".", "_"))
    )
    if not folders:
        raise SeedError(f"{problems_dir} contains no problem folders")

    for folder in folders:
        missing = [name for name in REQUIRED_FILES if not (folder / name).is_file()]
        if missing:
            errors.append(f"{folder.name}: missing file(s) {', '.join(missing)}")
            continue
        meta = _read_json(folder / "metadata.json", errors)
        if not isinstance(meta, dict):
            errors.append(f"{folder.name}/metadata.json: must be a JSON object")
            continue

        problem_id = _parse_uuid(meta.get("id"), f"{folder.name}/metadata.json id", errors)
        title = meta.get("title")
        if not isinstance(title, str) or not title.strip():
            errors.append(f"{folder.name}/metadata.json: title must be a non-empty string")
        for key in ("time_limit_ms", "memory_limit_mb"):
            if not _positive_int(meta.get(key)):
                errors.append(f"{folder.name}/metadata.json: {key} must be a positive integer")
        try:
            output_mode = OutputMode(meta.get("output_mode")).value
        except ValueError:
            allowed = ", ".join(m.value for m in OutputMode)
            errors.append(f"{folder.name}/metadata.json: output_mode must be one of: {allowed}")
            output_mode = None

        # Windows checkouts may use CRLF; store the text the same way everywhere.
        statement = (folder / "statement.md").read_text(encoding="utf-8")
        statement = statement.replace("\r\n", "\n").strip()
        if not statement:
            errors.append(f"{folder.name}/statement.md is empty")

        cases = _load_cases(folder / "sample.json", False, errors)
        cases += _load_cases(folder / "hidden.json", True, errors)
        if not any(c.is_hidden for c in cases):
            errors.append(f"{folder.name}: hidden.json has no test case (nothing to grade with)")

        if problem_id is not None:
            if problem_id in seen_problem_ids:
                errors.append(f"{folder.name}: problem id {problem_id} is already used by {seen_problem_ids[problem_id]}")
            seen_problem_ids[problem_id] = folder.name
        for case in cases:
            if case.id in seen_case_ids:
                errors.append(f"{folder.name}: test case id {case.id} is already used by {seen_case_ids[case.id]}")
            seen_case_ids[case.id] = folder.name

        if problem_id and title and output_mode and statement and _positive_int(meta.get("time_limit_ms")) and _positive_int(meta.get("memory_limit_mb")):
            problems.append(
                ProblemData(
                    slug=folder.name,
                    id=problem_id,
                    title=title.strip(),
                    description=statement,
                    time_limit_ms=meta["time_limit_ms"],
                    memory_limit_mb=meta["memory_limit_mb"],
                    output_mode=output_mode,
                    test_cases=tuple(cases),
                )
            )
    if errors:
        raise SeedError("\n".join(f"  - {e}" for e in errors))
    return problems



# --------------------------------------------------------------------------
# Writing to the database
# --------------------------------------------------------------------------


def _upsert(session: Session, model, key: uuid.UUID, values: dict, counter: Counter) -> object:
    """Insert the row or update changed columns. Counts what happened."""
    row = session.get(model, key)
    if row is None:
        row = model(id=key, **values)
        session.add(row)
        counter.inserted += 1
        return row
    changed = False
    for name, value in values.items():
        if getattr(row, name) != value:
            setattr(row, name, value)
            changed = True
    if changed:
        counter.updated += 1
    else:
        counter.unchanged += 1
    return row


def seed_problems(session: Session, problems: list[ProblemData], prune: bool = False) -> SeedSummary:
    """Upsert problems and test cases. The caller commits or rolls back."""
    summary = SeedSummary()
    for problem in problems:
        before = (summary.problems.inserted, summary.problems.updated)
        _upsert(
            session,
            Problem,
            problem.id,
            {
                "title": problem.title,
                "description": problem.description,
                "time_limit_ms": problem.time_limit_ms,
                "memory_limit_mb": problem.memory_limit_mb,
                "output_mode": problem.output_mode,
            },
            summary.problems,
        )
        status = (
            "inserted" if summary.problems.inserted > before[0]
            else "updated" if summary.problems.updated > before[1]
            else "unchanged"
        )
        session.flush()  # the problem row must exist before its test cases

        cases = Counter()
        for case in problem.test_cases:
            existing = session.get(TestCase, case.id)
            if existing is not None and existing.problem_id != problem.id:
                raise SeedError(
                    f"test case id {case.id} already belongs to another problem in the database"
                )
            _upsert(
                session,
                TestCase,
                case.id,
                {
                    "problem_id": problem.id,
                    "stdin": case.stdin,
                    "expected_stdout": case.expected_stdout,
                    "is_hidden": case.is_hidden,
                },
                cases,
            )
        session.flush()
        summary.test_cases.inserted += cases.inserted
        summary.test_cases.updated += cases.updated
        summary.test_cases.unchanged += cases.unchanged

        # Test cases that are in the database but no longer in the files keep
        # being graded, so they are reported (and removed with --prune).
        wanted = {case.id for case in problem.test_cases}
        orphans = session.scalars(
            select(TestCase).where(TestCase.problem_id == problem.id, TestCase.id.notin_(wanted))
        ).all()
        for orphan in orphans:
            in_use = session.scalar(select(exists().where(TestResult.test_case_id == orphan.id)))
            if prune and not in_use:
                session.delete(orphan)
                summary.pruned += 1
            elif in_use:
                summary.warnings.append(
                    f"{problem.slug}: test case {orphan.id} is not in the files but old results use it; kept"
                )
            else:
                summary.warnings.append(
                    f"{problem.slug}: test case {orphan.id} is not in the files; run with --prune to remove it"
                )
        n_hidden = sum(1 for c in problem.test_cases if c.is_hidden)
        summary.lines.append(
            f"  {problem.slug}: problem {status} | tests {len(problem.test_cases) - n_hidden} sample + {n_hidden} hidden "
            f"({cases})"
        )
    return summary


def ensure_schema(engine) -> None:
    inspector = inspect(engine)
    missing = [t for t in REQUIRED_TABLES if not inspector.has_table(t)]
    if missing:
        raise SeedError(
            f"table(s) missing: {', '.join(missing)}. Run `alembic upgrade head` first; the seed never creates tables."
        )


# --------------------------------------------------------------------------
# Command line
# --------------------------------------------------------------------------


def parse_args(argv=None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Load problems and test cases into PostgreSQL (idempotent).")
    parser.add_argument("--problems-dir", required=True, type=Path, help="path to code-evaluation-problems/problems")
    parser.add_argument("--database-url", default=os.environ.get("DATABASE_URL"),
                        help="SQLAlchemy URL (default: the DATABASE_URL environment variable)")
    parser.add_argument("--prune", action="store_true",
                        help="delete test cases that are in the database but no longer in the files (only if no result uses them)")
    parser.add_argument("--dry-run", action="store_true", help="show what would change, then roll everything back")
    return parser.parse_args(argv)


def main(argv=None) -> int:
    args = parse_args(argv)
    if not args.database_url:
        print("error: no database URL. Pass --database-url or set DATABASE_URL.", file=sys.stderr)
        return 2
    try:
        problems = load_problems(args.problems_dir)
    except SeedError as exc:
        print(f"Invalid problem content, nothing was written:\n{exc}", file=sys.stderr)
        return 2

    database_url = normalize_database_url(args.database_url)
    shown_url = make_url(database_url).render_as_string(hide_password=True)
    print(f"Seeding {len(problems)} problem(s) from {args.problems_dir} into {shown_url}")
    engine = create_engine(database_url, pool_pre_ping=True)
    session = None
    try:
        ensure_schema(engine)
        session = Session(engine)
        summary = seed_problems(session, problems, prune=args.prune)
        if args.dry_run:
            session.rollback()
        else:
            session.commit()
    except SeedError as exc:
        if session is not None:
            session.rollback()
        print(f"error: {exc}", file=sys.stderr)
        return 2
    except OperationalError as exc:
        print(f"error: cannot reach the database: {str(exc.orig).splitlines()[0] if exc.orig else exc}", file=sys.stderr)
        return 1
    except SQLAlchemyError as exc:
        if session is not None:
            session.rollback()
        print(f"error: database error, nothing was written: {exc.__class__.__name__}: {str(exc).splitlines()[0]}", file=sys.stderr)
        return 1
    finally:
        if session is not None:
            session.close()
        engine.dispose()

    for line in summary.lines:
        print(line)
    print("Summary")
    print(f"  problems:   {summary.problems}")
    print(f"  test cases: {summary.test_cases}" + (f", pruned {summary.pruned}" if args.prune else ""))
    for warning in summary.warnings:
        print(f"  warning: {warning}")
    print("DRY RUN: nothing was written." if args.dry_run else "Done.")
    return 0


if __name__ == "__main__":
    sys.exit(main())