import ast


MAX_CODE_LENGTH = 50_000

BANNED_FUNCTIONS = frozenset({
    'open', 'eval', '__import__', 'exec', 'getattr', 'setattr', 'delattr',
    'globals', 'locals', 'vars', 'dir', 'type', 'compile', 'input',
    'breakpoint', 'memoryview', 'exit', 'quit', 'help',
})

BANNED_ATTRIBUTES = frozenset({
    # Database & sandbox escape vectors
    'using', 'raw', 'extra', 'cursor', 'execute', 'executemany',
    'executescript', 'schema_editor', 'connections', 'settings_dict',
    'save_base', 'get_compiler', 'set_authorizer', 'load_extension',
    'enable_load_extension', 'create_function', 'create_aggregate',
    'create_collation',
    # String format dunder traversal
    'format', 'format_map',
    # Frame, generator, coroutine, traceback & MRO introspection
    'f_globals', 'f_builtins', 'f_locals', 'f_back', 'f_code',
    'gi_frame', 'gi_code', 'cr_frame', 'cr_code', 'ag_frame', 'ag_code',
    'tb_frame', 'tb_next', 'func_globals', 'im_func', 'mro',
})

ALLOWED_IMPORT_PREFIXES = (
    'django.db.models',
    'django.core.exceptions',
    'django.utils.timezone',
    'applications.compiler.models',
)

# Specific `from <module> import <name>` pairs permitted outside ALLOWED_IMPORT_PREFIXES
ALLOWED_FROM_IMPORTS = {
    'django.db': frozenset({'models', 'IntegrityError', 'DatabaseError', 'DataError'}),
}


def is_import_allowed(module_name: str, imported_name: str | None = None) -> bool:
    """
    Shared allowlist check used by both AST validation and the restricted runtime
    __import__ wrapper.
    """
    if not module_name:
        return False
    if any(module_name == p or module_name.startswith(p + ".") for p in ALLOWED_IMPORT_PREFIXES):
        return True
    if imported_name and module_name in ALLOWED_FROM_IMPORTS:
        return imported_name in ALLOWED_FROM_IMPORTS[module_name]
    return False


class SecurityException(Exception):
    pass


class ASTValidator(ast.NodeVisitor):
    def visit_Import(self, node):
        for alias in node.names:
            if not is_import_allowed(alias.name):
                raise SecurityException(f"Importing '{alias.name}' is not allowed.")

    def visit_ImportFrom(self, node):
        if node.level and node.level > 0:
            raise SecurityException("Relative imports are not allowed.")
        module = node.module or ""
        for alias in node.names:
            if alias.name == "*":
                raise SecurityException("Wildcard imports are not allowed.")
            if not is_import_allowed(module, alias.name):
                raise SecurityException(
                    f"Importing '{alias.name}' from '{module}' is not allowed."
                )

    def visit_Call(self, node):
        if isinstance(node.func, ast.Name):
            if node.func.id in BANNED_FUNCTIONS:
                raise SecurityException(f"The use of {node.func.id} function is blocked.")
        self.generic_visit(node)

    def visit_Attribute(self, node):
        if node.attr.startswith("__"):
            raise SecurityException("Unable to use dunder(magic) methods.")
        if node.attr in BANNED_FUNCTIONS:
            raise SecurityException(
                f"The use of the '{node.attr}' method is blocked to prevent unauthorized operations."
            )
        if node.attr in BANNED_ATTRIBUTES:
            raise SecurityException(
                f"The use of the '{node.attr}' attribute/method is blocked to preserve sandbox and session isolation."
            )
        self.generic_visit(node)


def validate_code(code_string):
    if not isinstance(code_string, str):
        return False, "Input error : Code must be a string."
    if len(code_string) > MAX_CODE_LENGTH:
        return False, f"Input error : Code exceeds maximum allowed length ({MAX_CODE_LENGTH} characters)."
    try:
        tree = ast.parse(code_string)
        validator = ASTValidator()
        validator.visit(tree)
        return True, ""
    except SyntaxError as e:
        return False, f"Syntax error : {e}"
    except SecurityException as e:
        return False, f"Security error : {e}"
    except (RecursionError, MemoryError):
        return False, "Input error : Code structure is too deeply nested or large to validate."
    except Exception as e:
        return False, f"Validation failed : {type(e).__name__}: {e}"


def format_validation_error(e):
    """
    To format ValidationError into a human readable string.
    Also handle field specific errors and __all__ errors like UniqueConstraint.
    """
    error_msg = "Validation Error : \n"
    if hasattr(e, 'message_dict'):
        for field, error in e.message_dict.items():
            field_display = "Constraint/General" if field == "__all__" else field
            error_msg += f"- {field_display}: {', '.join(error)}\n"
    else:
        error_msg += f"- {str(e)}"

    return error_msg
