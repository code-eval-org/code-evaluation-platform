"""The seed script: idempotent loading of problems and test cases."""

import json
import uuid

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

from db.seed.seed import SeedError, ensure_schema, load_problems, main, seed_problems

PROBLEM_1 = "00000000-0000-0000-0000-000000000001"
PROBLEM_2 = "00000000-0000-0000-0000-000000000002"
SECRET = "SECRET-HIDDEN-ANSWER"


def case(problem_number, n, stdin, expected, hidden):
    return {
        "id": f"00000000-0000-0000-{problem_number:04d}-{n:012d}",
        "stdin": stdin,
        "expected_stdout": expected,
        "is_hidden": hidden,
    }


def write_json(path, data):
    path.write_text(json.dumps(data, indent=2), encoding="utf-8", newline="")


def write_problem(root, slug="double-it", number=1, title="Double It", output_mode="normalized",
                  statement="# Double It\n\nPrint twice n.\n", samples=None, hiddens=None):
    folder = root / slug
    folder.mkdir(parents=True, exist_ok=True)
    write_json(folder / "metadata.json", {
        "id": f"00000000-0000-0000-0000-{number:012d}",
        "title": title,
        "time_limit_ms": 5000,
        "memory_limit_mb": 256,
        "output_mode": output_mode,
    })
    (folder / "statement.md").write_text(statement, encoding="utf-8", newline="")
    write_json(folder / "sample.json", samples if samples is not None else [
        case(number, 1, "2\n", "4\n", False),
        case(number, 2, "-3\n", "-6\n", False),
    ])
    write_json(folder / "hidden.json", hiddens if hiddens is not None else [
        case(number, 101, "7\n", f"{SECRET}-1\n", True),
        case(number, 102, "8\n", f"{SECRET}-2\n", True),
        case(number, 103, "9\n", f"{SECRET}-3\n", True),
    ])
    return folder


@pytest.fixture
def problems_dir(tmp_path):
    root = tmp_path / "problems"
    write_problem(root)
    return root


def run_seed(engine, directory, **options):
    with Session(engine) as session:
        summary = seed_problems(session, load_problems(directory), **options)
        session.commit()
    return summary


def count(query, table):
    return query(f"SELECT count(*) FROM {table}")[0][0]


# ------------------------------------------------------------ what gets stored


def test_first_run_inserts_the_problem_and_all_test_cases(engine, problems_dir, query):
    summary = run_seed(engine, problems_dir)
    assert (summary.problems.inserted, summary.problems.updated, summary.problems.unchanged) == (1, 0, 0)
    assert (summary.test_cases.inserted, summary.test_cases.updated, summary.test_cases.unchanged) == (5, 0, 0)
    assert count(query, "problems") == 1
    assert count(query, "test_cases") == 5


def test_stored_values_match_the_files(engine, problems_dir, query):
    run_seed(engine, problems_dir)
    title, limit, memory, mode, description = query(
        "SELECT title, time_limit_ms, memory_limit_mb, output_mode, description FROM problems")[0]
    assert (title, limit, memory, mode) == ("Double It", 5000, 256, "normalized")
    assert description == "# Double It\n\nPrint twice n."


def test_the_hidden_flag_comes_from_the_file(engine, problems_dir, query):
    run_seed(engine, problems_dir)
    assert query("SELECT count(*) FROM test_cases WHERE is_hidden")[0][0] == 3
    assert query("SELECT count(*) FROM test_cases WHERE NOT is_hidden")[0][0] == 2


def test_the_problem_and_test_case_ids_are_the_ones_in_the_files(engine, problems_dir, query):
    run_seed(engine, problems_dir)
    assert query("SELECT id FROM problems")[0][0] == uuid.UUID(PROBLEM_1)
    ids = {row[0] for row in query("SELECT id FROM test_cases")}
    assert uuid.UUID("00000000-0000-0000-0001-000000000101") in ids


# ----------------------------------------------------------------- idempotency


def test_a_second_run_changes_nothing(engine, problems_dir, query):
    run_seed(engine, problems_dir)
    summary = run_seed(engine, problems_dir)
    assert (summary.problems.inserted, summary.problems.updated, summary.problems.unchanged) == (0, 0, 1)
    assert (summary.test_cases.inserted, summary.test_cases.updated, summary.test_cases.unchanged) == (0, 0, 5)
    assert count(query, "problems") == 1
    assert count(query, "test_cases") == 5


def test_changed_files_update_the_same_rows(engine, problems_dir, query):
    run_seed(engine, problems_dir)
    ids_before = {row[0] for row in query("SELECT id FROM test_cases")}
    write_problem(problems_dir, title="Double It!", hiddens=[
        case(1, 101, "7\n", "changed\n", True),
        case(1, 102, "8\n", f"{SECRET}-2\n", True),
        case(1, 103, "9\n", f"{SECRET}-3\n", True),
    ])
    summary = run_seed(engine, problems_dir)
    assert summary.problems.updated == 1
    assert (summary.test_cases.inserted, summary.test_cases.updated, summary.test_cases.unchanged) == (0, 1, 4)
    assert {row[0] for row in query("SELECT id FROM test_cases")} == ids_before
    assert query("SELECT title FROM problems")[0][0] == "Double It!"
    assert query("SELECT expected_stdout FROM test_cases WHERE id = '00000000-0000-0000-0001-000000000101'")[0][0] == "changed\n"


def test_a_new_test_case_is_added(engine, problems_dir, query):
    run_seed(engine, problems_dir)
    write_problem(problems_dir, hiddens=[
        case(1, 101, "7\n", f"{SECRET}-1\n", True),
        case(1, 102, "8\n", f"{SECRET}-2\n", True),
        case(1, 103, "9\n", f"{SECRET}-3\n", True),
        case(1, 104, "10\n", f"{SECRET}-4\n", True),
    ])
    summary = run_seed(engine, problems_dir)
    assert summary.test_cases.inserted == 1
    assert count(query, "test_cases") == 6


def test_windows_line_endings_in_the_statement_are_stored_as_plain_newlines(engine, problems_dir, query):
    run_seed(engine, problems_dir)
    write_problem(problems_dir, statement="# Double It\r\n\r\nPrint twice n.\r\n")
    summary = run_seed(engine, problems_dir)
    assert summary.problems.unchanged == 1
    assert "\r" not in query("SELECT description FROM problems")[0][0]


# ------------------------------------------------------- tests removed from files


def remove_last_hidden(directory):
    write_problem(directory, hiddens=[
        case(1, 101, "7\n", f"{SECRET}-1\n", True),
        case(1, 102, "8\n", f"{SECRET}-2\n", True),
    ])


def test_a_test_case_removed_from_the_files_is_reported_but_kept(engine, problems_dir, query):
    run_seed(engine, problems_dir)
    remove_last_hidden(problems_dir)
    summary = run_seed(engine, problems_dir)
    assert any("--prune" in warning for warning in summary.warnings)
    assert count(query, "test_cases") == 5


def test_prune_deletes_a_test_case_removed_from_the_files(engine, problems_dir, query):
    run_seed(engine, problems_dir)
    remove_last_hidden(problems_dir)
    summary = run_seed(engine, problems_dir, prune=True)
    assert summary.pruned == 1
    assert summary.warnings == []
    assert count(query, "test_cases") == 4


def test_prune_keeps_a_test_case_that_old_results_use(engine, problems_dir, query):
    run_seed(engine, problems_dir)
    with engine.begin() as connection:
        connection.execute(text(
            "INSERT INTO submissions (id, problem_id, code) VALUES ('11111111-1111-1111-1111-111111111111', :p, 'x')"
        ), {"p": PROBLEM_1})
        connection.execute(text(
            "INSERT INTO test_results (id, submission_id, test_case_id, status) VALUES "
            "(:id, '11111111-1111-1111-1111-111111111111', '00000000-0000-0000-0001-000000000103', 'passed')"
        ), {"id": uuid.uuid4()})
    remove_last_hidden(problems_dir)
    summary = run_seed(engine, problems_dir, prune=True)
    assert summary.pruned == 0
    assert any("old results use it" in warning for warning in summary.warnings)
    assert count(query, "test_cases") == 5


def test_a_test_case_id_cannot_move_to_another_problem(engine, problems_dir, query):
    run_seed(engine, problems_dir)
    moved = case(1, 103, "9\n", f"{SECRET}-3\n", True)  # an id that belongs to problem 1
    remove_last_hidden(problems_dir)
    write_problem(problems_dir, slug="other", number=2, title="Other", hiddens=[moved])
    with pytest.raises(SeedError, match="already belongs to another problem"):
        run_seed(engine, problems_dir)
    assert count(query, "problems") == 1  # the failed run wrote nothing
    assert count(query, "test_cases") == 5


# ------------------------------------------------------------ invalid content


def edit_json(path, change):
    data = json.loads(path.read_text(encoding="utf-8"))
    change(data)
    write_json(path, data)


def break_duplicate_id_in_file(root):
    edit_json(root / "double-it" / "hidden.json", lambda d: d[1].update(id=d[0]["id"]))


def break_duplicate_id_across_problems(root):
    write_problem(root, slug="other", number=2, title="Other",
                  hiddens=[case(1, 101, "7\n", "x\n", True)])  # id used by double-it


def break_missing_id(root):
    edit_json(root / "double-it" / "hidden.json", lambda d: d[0].pop("id"))


def break_invalid_uuid(root):
    edit_json(root / "double-it" / "hidden.json", lambda d: d[0].update(id="not-a-uuid"))


def break_wrong_flag_in_sample(root):
    edit_json(root / "double-it" / "sample.json", lambda d: d[0].update(is_hidden=True))


def break_wrong_flag_in_hidden(root):
    edit_json(root / "double-it" / "hidden.json", lambda d: d[0].update(is_hidden=False))


def break_output_mode(root):
    edit_json(root / "double-it" / "metadata.json", lambda d: d.update(output_mode="loose"))


def break_time_limit(root):
    edit_json(root / "double-it" / "metadata.json", lambda d: d.update(time_limit_ms=0))


def break_memory_limit_type(root):
    edit_json(root / "double-it" / "metadata.json", lambda d: d.update(memory_limit_mb="256"))


def break_problem_id(root):
    edit_json(root / "double-it" / "metadata.json", lambda d: d.update(id="123"))


def break_json_syntax(root):
    (root / "double-it" / "sample.json").write_text("[ {broken", encoding="utf-8")


def break_missing_file(root):
    (root / "double-it" / "statement.md").unlink()


def break_empty_statement(root):
    (root / "double-it" / "statement.md").write_text("  \n", encoding="utf-8")


def break_no_hidden_tests(root):
    write_json(root / "double-it" / "hidden.json", [])


def break_stdin_type(root):
    edit_json(root / "double-it" / "sample.json", lambda d: d[0].update(stdin=2))


@pytest.mark.parametrize("breaker, message", [
    (break_duplicate_id_in_file, "already used"),
    (break_duplicate_id_across_problems, "already used"),
    (break_missing_id, "missing id"),
    (break_invalid_uuid, "not a valid UUID"),
    (break_wrong_flag_in_sample, "is_hidden must be false in sample.json"),
    (break_wrong_flag_in_hidden, "is_hidden must be true in hidden.json"),
    (break_output_mode, "output_mode must be one of: exact, normalized"),
    (break_time_limit, "time_limit_ms must be a positive integer"),
    (break_memory_limit_type, "memory_limit_mb must be a positive integer"),
    (break_problem_id, "not a valid UUID"),
    (break_json_syntax, "invalid JSON"),
    (break_missing_file, "missing file"),
    (break_empty_statement, "statement.md is empty"),
    (break_no_hidden_tests, "no test case"),
    (break_stdin_type, "must be strings"),
])
def test_invalid_content_is_refused_with_a_clear_message(problems_dir, breaker, message):
    breaker(problems_dir)
    with pytest.raises(SeedError, match=message):
        load_problems(problems_dir)


def test_all_errors_are_reported_together(problems_dir):
    break_output_mode(problems_dir)
    break_time_limit(problems_dir)
    break_invalid_uuid(problems_dir)
    with pytest.raises(SeedError) as error:
        load_problems(problems_dir)
    message = str(error.value)
    assert "output_mode" in message and "time_limit_ms" in message and "not a valid UUID" in message


def test_a_missing_directory_is_refused(tmp_path):
    with pytest.raises(SeedError, match="not a directory"):
        load_problems(tmp_path / "nope")


def test_a_directory_without_problems_is_refused(tmp_path):
    with pytest.raises(SeedError, match="no problem folders"):
        load_problems(tmp_path)


def test_hidden_folders_and_files_are_ignored(problems_dir):
    (problems_dir / ".git").mkdir()
    (problems_dir / "README.md").write_text("notes", encoding="utf-8")
    assert [p.slug for p in load_problems(problems_dir)] == ["double-it"]


def test_two_valid_problems_are_loaded_in_name_order(problems_dir):
    write_problem(problems_dir, slug="add-them", number=2, title="Add Them")
    assert [p.slug for p in load_problems(problems_dir)] == ["add-them", "double-it"]


# ------------------------------------------------------------ the database side


def test_missing_tables_give_a_clear_message(database_url):
    engine = create_engine(database_url, connect_args={"options": "-csearch_path=seed_empty_schema"})
    with create_engine(database_url).begin() as connection:
        connection.execute(text("CREATE SCHEMA IF NOT EXISTS seed_empty_schema"))
    try:
        with pytest.raises(SeedError, match="alembic upgrade head"):
            ensure_schema(engine)
    finally:
        engine.dispose()
        with create_engine(database_url).begin() as connection:
            connection.execute(text("DROP SCHEMA seed_empty_schema CASCADE"))


def test_the_existing_schema_is_accepted(engine):
    ensure_schema(engine)


# ------------------------------------------------------------ the command line


def test_main_seeds_the_database_and_reports_it(database_url, problems_dir, query, capsys):
    assert main(["--problems-dir", str(problems_dir), "--database-url", database_url]) == 0
    output = capsys.readouterr().out
    assert "problem inserted" in output and "Done." in output
    assert count(query, "test_cases") == 5


def test_main_hides_the_password(database_url, problems_dir, capsys):
    main(["--problems-dir", str(problems_dir), "--database-url", database_url])
    output = capsys.readouterr().out
    assert "***" in output


def test_main_never_prints_hidden_test_content(database_url, problems_dir, capsys):
    main(["--problems-dir", str(problems_dir), "--database-url", database_url])
    captured = capsys.readouterr()
    assert SECRET not in captured.out + captured.err


def test_main_twice_reports_unchanged(database_url, problems_dir, capsys):
    main(["--problems-dir", str(problems_dir), "--database-url", database_url])
    capsys.readouterr()
    assert main(["--problems-dir", str(problems_dir), "--database-url", database_url]) == 0
    assert "problem unchanged" in capsys.readouterr().out


def test_dry_run_writes_nothing(database_url, problems_dir, query, capsys):
    assert main(["--problems-dir", str(problems_dir), "--database-url", database_url, "--dry-run"]) == 0
    assert "DRY RUN" in capsys.readouterr().out
    assert count(query, "problems") == 0
    assert count(query, "test_cases") == 0


def test_main_refuses_invalid_content_and_writes_nothing(database_url, problems_dir, query, capsys):
    break_output_mode(problems_dir)
    assert main(["--problems-dir", str(problems_dir), "--database-url", database_url]) == 2
    assert "nothing was written" in capsys.readouterr().err
    assert count(query, "problems") == 0


def test_main_rolls_back_everything_when_one_step_fails(database_url, engine, problems_dir, query, capsys):
    run_seed(engine, problems_dir)
    remove_last_hidden(problems_dir)
    write_problem(problems_dir, title="Changed title", slug="double-it",
                  hiddens=[case(1, 101, "7\n", "x\n", True)])
    write_problem(problems_dir, slug="other", number=2, title="Other",
                  hiddens=[case(1, 102, "8\n", "x\n", True)])  # steals a test id of problem 1
    assert main(["--problems-dir", str(problems_dir), "--database-url", database_url]) == 2
    assert query("SELECT title FROM problems WHERE id = :i", i=PROBLEM_1)[0][0] == "Double It"
    assert count(query, "problems") == 1


def test_main_needs_a_database_url(problems_dir, monkeypatch, capsys):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    assert main(["--problems-dir", str(problems_dir)]) == 2
    assert "no database URL" in capsys.readouterr().err


def test_main_reports_an_unreachable_database(problems_dir, capsys):
    url = "postgresql+psycopg://nobody:nopass@localhost:1/none?connect_timeout=3"
    assert main(["--problems-dir", str(problems_dir), "--database-url", url]) == 1
    assert "cannot reach the database" in capsys.readouterr().err