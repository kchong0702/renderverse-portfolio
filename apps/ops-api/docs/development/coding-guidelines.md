# Coding guidelines

These rules apply to all code in ops-api.

## Migrations

- Generate every migration with `alembic revision --autogenerate`. Keep the file as Alembic writes it, its comments included.
- `env.py` and `script.py.mako` come from `alembic init -t async`. Leave `script.py.mako` as Alembic's template. Change `env.py` only where the app needs it, such as its database URL, engine, metadata, autogenerate plugins and renderers. It also takes a Postgres advisory lock so containers starting together migrate one at a time, and an upgrade to head leaves a database that is already at a newer revision as it is, so a rollback to an older image can start. Write each migration so the previous release still works on the new schema.
- When autogenerate misses something, fix the model so that it generates it. Don't edit the migration.
- If a migration needs a line autogenerate can't write, list each such line in the PR and say why. For example, a foreign key between two tables that reference each other (`use_alter=True`) must be added with `op.create_foreign_key` after both tables exist.

## Repositories

- Start every repository method's name with the CRUD verb for what it does: `create_*` inserts, `get_*` returns one row or None, `list_*` returns many, `update_*` changes rows and `delete_*` removes them.
- When a method does two of these, join the verbs, such as `get_or_create_*` or `create_or_update_*`.
- Use another verb only for an operation that is not plain CRUD, such as `lock`, `count_*`, `claim_*`, `has_*` or `flush`.

## Models

- Give every Pydantic model `use_attribute_docstrings=True` in its `model_config`, or inherit it, and a docstring under each field, so OpenAPI describes every field. `tests/test_model_docstrings.py` checks this.
