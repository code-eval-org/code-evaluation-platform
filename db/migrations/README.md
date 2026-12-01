# Database migrations (Alembic)

Owner: Student 2. The configuration is written by hand in this directory (no `alembic init`):
`alembic.ini`, `env.py`, `script.py.mako` and `versions/`.

## Commands
Run them from the repository root. `ALEMBIC_CONFIG` tells Alembic where `alembic.ini` is, so the plain
commands work:

```powershell
$env:DATABASE_URL = "postgresql+psycopg://codeeval:codeeval@localhost:5432/codeeval"
$env:ALEMBIC_CONFIG = "db/migrations/alembic.ini"
alembic upgrade head          # build or update the schema
alembic current               # expected: 0001 (head)
alembic check                 # the models and the database agree
alembic downgrade -1          # undo the last revision
alembic upgrade head --sql    # print the SQL without touching the database
```
`DATABASE_URL` is read from the environment by `env.py` (no credentials in committed files). Plain
`postgresql://` URLs are accepted.

## Revisions
| Revision | Content |
|---|---|
| `0001` | `problems`, `test_cases`, `submissions`, `test_results`, required indexes and constraints |

## Adding a change
1. Edit `db/models.py`.
2. `alembic revision --autogenerate --rev-id 000N -m "short description"`
3. Read the generated file in `versions/`, then run `alembic upgrade head` and `alembic check`.

## Rules
- Every schema change needs a new revision; never edit an applied revision.
- Revisions contain explicit values (no imports of application code): they are frozen snapshots.
- Do not store hidden tests in migration files; load them with `db/seed/seed.py`.
- Coordinate changes to columns used by `shared/store_contracts.py` with Student 1 before merging.
- `db/tests/test_migration.py` runs `alembic check`: the models and the migrations cannot drift apart.