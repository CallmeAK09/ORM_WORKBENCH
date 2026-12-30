import ast


BANNED_FUNCTIONS = [
    'open', 'eval', '__import__', 'exec', 'getattr', 'setattr',
    'globals', 'locals', 'compile', 'input', 'breakpoint',
]

BANNED_ATTRIBUTES = {'using'}

BANNED_IMPORT_PREFIXES = (
    'django.db.connections',
    'django.conf',
    'django.contrib.sessions',
    'applications.compiler.services',
)


class SecurityException(Exception):
    pass


class ASTValidator(ast.NodeVisitor):
    def visit_Import(self, node):
        for alias in node.names:
            if not alias.name.startswith("django"):
                raise SecurityException("Importing modules other than 'django' is not allowed.")
            if any(alias.name == p or alias.name.startswith(p + ".") for p in BANNED_IMPORT_PREFIXES):
                raise SecurityException(f"Importing '{alias.name}' is not allowed.")

    def visit_ImportFrom(self, node):
        if not node.module or (
            not node.module.startswith("django") and not node.module.startswith("applications.")
        ):
            raise SecurityException("Importing modules other than 'django' or app packages is not allowed.")
        if any(node.module == p or node.module.startswith(p + ".") for p in BANNED_IMPORT_PREFIXES):
            raise SecurityException(f"Importing from '{node.module}' is not allowed.")
        for alias in node.names:
            full_name = f"{node.module}.{alias.name}"
            if any(full_name == p or full_name.startswith(p + ".") for p in BANNED_IMPORT_PREFIXES):
                raise SecurityException(f"Importing '{alias.name}' from '{node.module}' is not allowed.")

    def visit_Call(self, node):
        if isinstance(node.func, ast.Name):
            if node.func.id in BANNED_FUNCTIONS:
                raise SecurityException(f"The use of {node.func.id} function is blocked.")
        self.generic_visit(node)

    def visit_Attribute(self, node):
        if node.attr.startswith("__"):
            raise SecurityException("Unable to use dunder(magic) methods.")
        if node.attr in BANNED_FUNCTIONS:
            raise SecurityException(f"The use of the '{node.attr}' method is blocked to prevent raw SQL execution.")
        if node.attr in BANNED_ATTRIBUTES:
            raise SecurityException(f"The use of the '{node.attr}' method is blocked to preserve session isolation.")
        self.generic_visit(node)


def validate_code(code_string):
    try:
        tree = ast.parse(code_string)
        validator = ASTValidator()
        validator.visit(tree)
        return True, ""
    except SyntaxError as e:
        return False, f"Syntax error : {e}"
    except SecurityException as e:
        return False, f"Security error : {e}"
    except Exception as e:
        return False, f"Exception : {e}"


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
