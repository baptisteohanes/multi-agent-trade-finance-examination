"""Errors of the payload: the ``ops_runner`` classes (with their exit codes) when the job runs it, plain equivalents otherwise (unit tests that do not load the runner)."""

from __future__ import annotations

try:
    from ops_runner.context import ArgumentError, BlobError, DependencyError, OpsError, PayloadError, SqlError
except ImportError:                                            # pragma: no cover - the job image always has ops_runner on the path
    class OpsError(Exception):                                 # type: ignore[no-redef]
        exit_code = 1

    class ArgumentError(OpsError):                             # type: ignore[no-redef]
        exit_code = 2

    class DependencyError(OpsError):                           # type: ignore[no-redef]
        exit_code = 3

    class SqlError(OpsError):                                  # type: ignore[no-redef]
        exit_code = 4

    class BlobError(OpsError):                                 # type: ignore[no-redef]
        exit_code = 5

    class PayloadError(OpsError):                              # type: ignore[no-redef]
        exit_code = 6

__all__ = ["ArgumentError", "BlobError", "DependencyError", "OpsError", "PayloadError", "SqlError"]
