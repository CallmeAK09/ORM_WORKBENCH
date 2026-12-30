from django.core.management.base import BaseCommand

from applications.compiler.services.session_db import cleanup_expired_session_dbs


class Command(BaseCommand):
    help = "Delete SQLite session database files belonging to expired or missing Django sessions."

    def add_arguments(self, parser):
        parser.add_argument(
            "--delete-expired-sessions",
            action="store_true",
            help="Also remove expired session records from the Django session table.",
        )

    def handle(self, *args, **options):
        result = cleanup_expired_session_dbs(
            delete_expired_sessions=options["delete_expired_sessions"]
        )
        self.stdout.write(
            self.style.SUCCESS(
                f"Session DB cleanup complete: "
                f"{len(result['deleted_files'])} deleted, "
                f"{len(result['kept_files'])} kept, "
                f"{len(result['errors'])} errors"
                + (
                    f", {result['expired_sessions_deleted']} expired session rows deleted."
                    if options["delete_expired_sessions"]
                    else "."
                )
            )
        )
        for error in result["errors"]:
            self.stderr.write(self.style.ERROR(f"Failed to remove {error['file']}: {error['error']}"))

