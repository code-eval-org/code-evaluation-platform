"""Plain postgresql:// URLs (as in the Kubernetes secrets) work everywhere."""

import pytest
from alembic import command
from sqlalchemy.engine import URL, make_url

from db.adapters import SqlAlchemySubmissionStore
from db.seed.seed import main
from db.tests.helpers import alembic_config
from db.urls import normalize_database_url


@pytest.mark.parametrize("url, expected", [
    ("postgresql://u:p@db:5432/codeeval", "postgresql+psycopg://u:p@db:5432/codeeval"),
    ("postgres://u:p@db:5432/codeeval", "postgresql+psycopg://u:p@db:5432/codeeval"),
    ("postgresql+psycopg://u:p@db:5432/codeeval", "postgresql+psycopg://u:p@db:5432/codeeval"),
    ("postgresql+psycopg2://u:p@db:5432/codeeval", "postgresql+psycopg2://u:p@db:5432/codeeval"),
    ("postgresql://u:p@db/codeeval?sslmode=require", "postgresql+psycopg://u:p@db/codeeval?sslmode=require"),
])
def test_urls_are_rewritten_to_the_psycopg_driver(url, expected):
    assert normalize_database_url(url) == expected


def test_special_characters_in_the_password_survive():
    original = URL.create("postgresql", username="u", password="p@ss/w:rd#1", host="db", database="d")
    url = original.render_as_string(hide_password=False)
    assert make_url(normalize_database_url(url)).password == "p@ss/w:rd#1"


def plain(url: str) -> str:
    return url.replace("postgresql+psycopg://", "postgresql://")


def test_the_store_works_with_a_plain_postgresql_url(database_url, problem):
    store = SqlAlchemySubmissionStore(plain(database_url))
    try:
        store.ping()
        assert len(store.list_problems()) == 1
    finally:
        store.close()


def test_alembic_works_with_a_plain_postgresql_url(database_url, engine):
    with alembic_config(plain(database_url)) as config:
        command.check(config)


def test_the_seed_script_works_with_a_plain_postgresql_url(database_url, tmp_path, capsys):
    from db.tests.test_seed import write_problem

    root = tmp_path / "problems"
    write_problem(root)
    assert main(["--problems-dir", str(root), "--database-url", plain(database_url)]) == 0
    assert "problem inserted" in capsys.readouterr().out