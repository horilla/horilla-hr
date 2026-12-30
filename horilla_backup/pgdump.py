import logging
import os
import subprocess

logger = logging.getLogger(__name__)


def dump_command(db_name, username, host="localhost", port=5432):
    """
    The pg_dump call, without the password: a command line is visible to all.
    Without a host it uses the local socket, as Django does.
    """
    return [
        "pg_dump",
        *(["-h", host] if host else []),
        "-p",
        str(port or 5432),
        "-U",
        username,
        "-F",
        "c",  # Custom format
        db_name,
    ]


def child_environment(**values):
    """The environment of one child process; this process keeps its own."""
    return {**os.environ, **{name: value for name, value in values.items() if value}}


def dump_postgres_db(
    db_name, username, output_file, password=None, host="localhost", port=5432
):
    # Only the owner of the process may read a copy of the database.
    descriptor = os.open(output_file, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with open(descriptor, "wb") as target:
        try:
            subprocess.run(
                dump_command(db_name, username, host, port),
                check=True,
                stdout=target,
                stderr=subprocess.PIPE,
                env=child_environment(PGPASSWORD=password),
            )
        except subprocess.CalledProcessError as e:
            # Swallowing this uploaded whatever stale backupdb.dump was on disk (or
            # crashed on a missing file) while the job logged success.
            logger.error(
                "pg_dump failed (exit %s): %s",
                e.returncode,
                (e.stderr or b"").decode("utf-8", "replace"),
            )
            raise
