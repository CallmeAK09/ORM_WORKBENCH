import ast
import logging

from django.db import models, connection

from applications.compiler.serializers.serializer import get_field_names, get_record_dict
from applications.compiler.models import Author, Book, Library
from .database import NON_CUSTOM_TABLES
from .session_db import get_current_session_connection

logger = logging.getLogger(__name__)


def _is_model_base(base_node) -> bool:
    if isinstance(base_node, ast.Name) and base_node.id == "Model":
        return True
    if isinstance(base_node, ast.Attribute) and base_node.attr == "Model":
        return True
    return False


def _set_meta_app_label(class_node: ast.ClassDef, app_label: str) -> None:
    meta_node = None
    for stmt in class_node.body:
        if isinstance(stmt, ast.ClassDef) and stmt.name == "Meta":
            meta_node = stmt
            break

    app_label_assign = ast.Assign(
        targets=[ast.Name(id="app_label", ctx=ast.Store())],
        value=ast.Constant(value=app_label),
    )

    if meta_node is None:
        meta_node = ast.ClassDef(
            name="Meta",
            bases=[],
            keywords=[],
            body=[app_label_assign],
            decorator_list=[],
        )
        class_node.body.append(meta_node)
        return

    # Replace any existing app_label assignment inside Meta, or append one.
    # Also prevent custom models from targeting default or SQLite internal tables.
    replaced = False
    for idx, stmt in enumerate(meta_node.body):
        if isinstance(stmt, ast.Assign):
            for target in stmt.targets:
                if isinstance(target, ast.Name) and target.id == "app_label":
                    meta_node.body[idx] = app_label_assign
                    replaced = True
                elif isinstance(target, ast.Name) and target.id == "db_table":
                    if (
                        isinstance(stmt.value, ast.Constant)
                        and isinstance(stmt.value.value, str)
                    ):
                        requested_table = stmt.value.value.strip().lower()
                        if requested_table in NON_CUSTOM_TABLES or requested_table.startswith("sqlite_"):
                            raise ValueError(
                                f"Reserved table name '{stmt.value.value}' cannot be used by a custom model."
                            )
                    else:
                        raise ValueError("Meta.db_table must be a string literal.")

    if not replaced:
        meta_node.body.append(app_label_assign)


def inject_app_label(code: str, app_label: str = "compiler") -> str:
    """
    Ensure every Django model class defined in `code` carries
    `Meta.app_label = app_label`, overriding any user-specified app_label so
    dynamic models remain strictly scoped to the current session.
    """
    if not code or not code.strip():
        return code

    try:
        tree = ast.parse(code)
    except SyntaxError:
        # Leave syntactically invalid code untouched so validator reports the real error
        return code

    modified = False
    for node in tree.body:
        if isinstance(node, ast.ClassDef) and any(_is_model_base(b) for b in node.bases):
            _set_meta_app_label(node, app_label)
            modified = True

    if not modified:
        return code

    ast.fix_missing_locations(tree)
    return ast.unparse(tree)


def _resolve_connection(conn=None):
    if conn is not None:
        return conn
    session_conn = get_current_session_connection()
    if session_conn is not None:
        return session_conn
    return connection


def get_tables_data(env=None, conn=None):
    conn = _resolve_connection(conn)
    alias = conn.alias
    tables_data = []

    for model in (Author, Book, Library):
        instances = (
            model.objects.using(alias)
            .select_related()
            .prefetch_related(*[f.name for f in model._meta.many_to_many])
            .all()[:10]
        )

        tables_data.append({
            'name': model.__name__,
            'fields': get_field_names(model),
            'records': [get_record_dict(inst, model) for inst in instances],
        })

    if env:
        existing_tables = set(conn.introspection.table_names())
        for name, obj in env.items():
            if obj in (Author, Book, Library):
                continue
            if not (isinstance(obj, type) and issubclass(obj, models.Model) and obj is not models.Model):
                continue
            if obj._meta.abstract:
                continue

            table_name = obj._meta.db_table

            if table_name not in existing_tables:
                with conn.schema_editor() as schema_editor:
                    schema_editor.create_model(obj)
                existing_tables.add(table_name)
            else:
                with conn.cursor() as cursor:
                    description = conn.introspection.get_table_description(cursor, table_name)
                    existing_columns = {col.name for col in description}

                for field in obj._meta.fields:
                    if field.column not in existing_columns:
                        with conn.schema_editor() as schema_editor:
                            try:
                                schema_editor.add_field(obj, field)
                            except Exception as exc:
                                logger.warning(
                                    "Failed to add column '%s' to table '%s': %s",
                                    field.column,
                                    table_name,
                                    exc,
                                )

            try:
                instances = (
                    obj.objects.using(alias)
                    .select_related()
                    .prefetch_related(*[f.name for f in obj._meta.many_to_many])
                    .all()[:10]
                )

                records = [get_record_dict(inst, obj) for inst in instances]
            except Exception as exc:
                logger.warning("Failed to fetch records for model '%s': %s", name, exc)
                records = []

            tables_data.append({
                'name': name + '(Custom)',
                'fields': get_field_names(obj),
                'records': records,
            })

    return tables_data
