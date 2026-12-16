from alembic import context

from app.extension_migrations import run_env

run_env(context, version_table="alembic_version_sample")
