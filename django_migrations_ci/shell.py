import logging
import os
import shlex
import subprocess

logger = logging.getLogger(__name__)


class MigrateCIShellException(Exception):
    pass


def exec(args, env=None, *, stdin=None):
    """Run a command and return its stdout.

    It fails on a non-zero exit status. Anything the command writes to stderr
    when it succeeds, like a warning, is logged. `stdin` is a file for the
    command to read, which reads nothing without it.
    """
    args = [str(arg) for arg in args]
    logger.info(f"Running shell command {shlex.join(args)}")

    subprocess_env = os.environ.copy()
    if env:
        subprocess_env.update(env)

    try:
        process = subprocess.run(  # noqa: S603
            args,
            stdin=subprocess.DEVNULL if stdin is None else stdin,
            capture_output=True,
            env=subprocess_env,
            # What it does without this argument, which a linter wants here.
            check=False,  # pragma: no mutate
        )
    except FileNotFoundError as e:
        msg = f"{args[0]}: command not found"
        raise MigrateCIShellException(msg) from e

    stderr = process.stderr.decode(errors="replace").strip()
    if process.returncode:
        msg = stderr or f"{args[0]} exited with status {process.returncode}"
        raise MigrateCIShellException(msg)
    if stderr:
        logger.warning(stderr)
    return process.stdout


def exec_client(connection, executable, *, options=(), parameters=(), stdin=None):
    """Run a database client with the connection args `manage.py dbshell` uses.

    Django leaves out empty settings, like HOST for a Unix socket, and passes
    the password and other options through the environment. `options` go right
    after the executable and `parameters` at the end, after the database name.
    """
    args, env = connection.client.settings_to_cmd_args_env(
        connection.settings_dict,
        [],
    )
    return exec([executable, *options, *args[1:], *parameters], env, stdin=stdin)
