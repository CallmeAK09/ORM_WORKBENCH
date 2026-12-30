import logging

from django.db import connection, transaction, IntegrityError

from applications.compiler.models import Author, Book, Library
from .session_db import get_current_session_connection

logger = logging.getLogger(__name__)

DEFAULT_TABLE_NAMES = (
    'compiler_library_books',
    'compiler_library',
    'compiler_book',
    'compiler_author',
)

NON_CUSTOM_TABLES = frozenset({
    'compiler_author',
    'compiler_book',
    'compiler_library',
    'compiler_library_books',
    'django_migrations',
    'django_content_type',
    'django_session',
    'auth_permission',
    'auth_group',
    'auth_group_permissions',
    'auth_user',
    'auth_user_groups',
    'auth_user_user_permissions',
    'django_admin_log',
})


def _resolve_connection(conn=None):
    if conn is not None:
        return conn
    session_conn = get_current_session_connection()
    if session_conn is not None:
        return session_conn
    return connection


def initialize_session_database(conn):
    """
    Create the default Author, Book, and Library tables in a new session SQLite
    database and seed sample data. Never overwrites an already-initialized
    session database.
    """
    default_models = (Author, Book, Library)
    existing_tables = set(conn.introspection.table_names())
    missing_models = [m for m in default_models if m._meta.db_table not in existing_tables]

    if not missing_models:
        return False

    with conn.schema_editor() as schema_editor:
        for model in missing_models:
            schema_editor.create_model(model)

    # Seed sample data only when initializing a fresh session database
    if len(missing_models) == len(default_models):
        reset_default_tables(conn=conn)
    return True


def reset_default_tables(env=None, conn=None):
    conn = _resolve_connection(conn)
    vendor = conn.vendor
    alias = conn.alias

    try:
        with transaction.atomic(using=alias):
            with conn.cursor() as cursor:
                if vendor == 'postgresql':
                    cursor.execute(
                        f"TRUNCATE TABLE {', '.join(DEFAULT_TABLE_NAMES)} RESTART IDENTITY CASCADE;"
                    )
                else:
                    existing_tables = set(conn.introspection.table_names(cursor))
                    for table in DEFAULT_TABLE_NAMES:
                        if table in existing_tables:
                            cursor.execute(f"DELETE FROM {conn.ops.quote_name(table)};")
                    if vendor == 'sqlite' and 'sqlite_sequence' in existing_tables:
                        placeholders = ', '.join(['%s'] * len(DEFAULT_TABLE_NAMES))
                        cursor.execute(
                            f"DELETE FROM sqlite_sequence WHERE name IN ({placeholders});",
                            list(DEFAULT_TABLE_NAMES),
                        )

            # Authors
            a1 = Author.objects.using(alias).create(
                name='J.K. Rowling',
                email='jk@example.com',
                bio='British author best known for the Harry Potter series.'
            )

            a2 = Author.objects.using(alias).create(
                name='George R.R. Martin',
                email='grrm@example.com',
                bio='American novelist famous for A Song of Ice and Fire.'
            )

            a3 = Author.objects.using(alias).create(
                name='J.R.R. Tolkien',
                email='jrrt@example.com',
                bio='English writer known for The Hobbit and The Lord of the Rings.'
            )

            a4 = Author.objects.using(alias).create(
                name='Stephen King',
                email='sking@example.com',
                bio='American author renowned for horror and supernatural fiction.'
            )

            a5 = Author.objects.using(alias).create(
                name='Agatha Christie',
                email='agatha@example.com',
                bio='English writer celebrated for her detective and mystery novels.'
            )

            # Books (FK -> Author)
            b1 = Book.objects.using(alias).create(
                title='Harry Potter', isbn='9780747532699', author=a1,
                pages=223, published_date='1997-06-26', language='English'
            )
            b2 = Book.objects.using(alias).create(
                title='Game of Thrones', isbn='9780553103540', author=a2,
                pages=694, published_date='1996-08-01', language='English'
            )
            b3 = Book.objects.using(alias).create(
                title='The Hobbit', isbn='9780261102217', author=a3,
                pages=310, published_date='1937-09-21', language='English'
            )
            b4 = Book.objects.using(alias).create(
                title='The Shining', isbn='9780385121675', author=a4,
                pages=447, published_date='1977-01-28', language='English'
            )
            b5 = Book.objects.using(alias).create(
                title='And Then There Were None', isbn='9780007136834', author=a5,
                pages=272, published_date='1939-11-06', language='English'
            )

            # Libraries (M2M <-> Book)
            l1 = Library.objects.using(alias).create(name='Central Library', location='New York', established_at='1895-03-15')
            l2 = Library.objects.using(alias).create(name='Community Library', location='London', established_at='1922-07-04')
            l3 = Library.objects.using(alias).create(name='University Library', location='Boston', established_at='1948-09-01')
            l4 = Library.objects.using(alias).create(name='State Library', location='Sydney', established_at='1869-11-20')
            l5 = Library.objects.using(alias).create(name='National Library', location='Toronto', established_at='1953-05-12')

            l1.books.set([b1, b2, b3])
            l2.books.set([b3, b5, b1])
            l3.books.set([b4, b1])
            l4.books.set([b2, b3])
            l5.books.set([b5, b4])
    except IntegrityError:
        logger.debug("Skipped duplicate default seed data for alias %s", alias, exc_info=True)


def drop_temp_tables(conn=None, app_label=None, is_session_db=False):
    conn = _resolve_connection(conn)
    vendor = conn.vendor
    is_session_sqlite = vendor == 'sqlite' and (is_session_db or conn.alias.startswith('session_'))

    with conn.cursor() as cursor:
        all_tables = conn.introspection.table_names(cursor)
        tables_to_drop = []
        for table in all_tables:
            if table in NON_CUSTOM_TABLES or table.startswith('sqlite_'):
                continue
            if is_session_sqlite:
                # Inside an isolated session SQLite DB, every non-default table is custom
                tables_to_drop.append(table)
            elif table.startswith('compiler_') or (app_label and table.startswith(f'{app_label}_')):
                tables_to_drop.append(table)

        if not tables_to_drop:
            return

        if vendor == 'sqlite':
            cursor.execute("PRAGMA foreign_keys = OFF;")
        try:
            for table in tables_to_drop:
                quoted = conn.ops.quote_name(table)
                if vendor == 'postgresql':
                    cursor.execute(f"DROP TABLE IF EXISTS {quoted} CASCADE;")
                else:
                    cursor.execute(f"DROP TABLE IF EXISTS {quoted};")
        finally:
            if vendor == 'sqlite':
                cursor.execute("PRAGMA foreign_keys = ON;")
