"""Database URL helpers."""

from sqlalchemy.engine import make_url


def normalize_database_url(url: str) -> str:
    """Make a plain PostgreSQL URL use the psycopg 3 driver this project installs.

    The Kubernetes secrets hold ``postgresql://...``. SQLAlchemy would send that
    to psycopg2, which is not installed, so ``postgresql://`` and ``postgres://``
    are rewritten to ``postgresql+psycopg://``. A URL that already names a driver
    (``postgresql+psycopg://``, ``postgresql+psycopg2://``) is left as it is.
    """
    parsed = make_url(url)
    if parsed.drivername in ("postgres", "postgresql"):
        parsed = parsed.set(drivername="postgresql+psycopg")
    return parsed.render_as_string(hide_password=False)