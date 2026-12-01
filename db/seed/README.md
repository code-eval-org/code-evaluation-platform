# Seed script

Owner: Student 2. `seed.py` loads problems and test cases from the private `code-evaluation-problems`
repository into PostgreSQL. Problem data is never copied into the API or worker images.

## Input format
```text
problems/<slug>/metadata.json   id, title, time_limit_ms, memory_limit_mb, output_mode
problems/<slug>/statement.md    public statement
problems/<slug>/sample.json     public examples (is_hidden false)
problems/<slug>/hidden.json     grading tests (is_hidden true)
```
Every test case needs a fixed `id`:
```json
{ "id": "00000000-0000-0000-0001-000000000001", "stdin": "2\n", "expected_stdout": "4\n", "is_hidden": false }
```
The id rules are in `problems/README.md` of the problems repository.

## Command (after `alembic upgrade head`)
```powershell
python db/seed/seed.py --problems-dir ../code-evaluation-problems/problems --database-url $env:DATABASE_URL
```
`--database-url` defaults to the `DATABASE_URL` environment variable. Options: `--dry-run` (show what would
change, write nothing) and `--prune` (delete test cases removed from the files, unless old results use them).

## Behaviour
- Idempotent: rows are matched by their fixed UUID; a second run reports `unchanged`.
- Validates everything first and reports all errors at once; it is one transaction, so nothing is written on error.
- Never creates tables; it refuses to run before the migration.
- The `is_hidden` flag comes from the file name (`sample.json` or `hidden.json`).
- Never prints test content. Exit codes: 0 success, 1 database problem, 2 invalid content or arguments.
- Tested in `db/tests/test_seed.py`.