"""Seed payload of the CS22 demo (P11-T04): the code the ``ops-runner`` job runs for the modes ``seed``, ``reset`` and ``sync-user-directory``.

Entry point: ``main(mode, args)`` (``Demo/docs/architecture/interfaces.md`` section 20.5). The job puts this folder on ``sys.path`` as ``/payload/seed``, the generator as
``/payload/generator`` and the dataset as ``/payload/dataset``; SQL and Blob access come only from ``ops_runner.context`` (the job identity, private endpoints).

* ``seed``                 reference data and scenario data for a run date (idempotent upserts), the simulator switches at their defaults, and the scenario packs in the ``scenario-packs`` container.
                           With ``operation`` it runs one scenario hook instead (``set-switch``, ``restore-switches``, ``list-update``, ``restore-lists``, ``expire-fee-quote``).
* ``reset``                deletes the demo runtime data (never a ledger table), restores switches and lists, and re-seeds the relative dates.
* ``sync-user-directory``  writes ``dir.user_directory`` from the non-secret user list the operator machine read from Entra.

Returns ``{"status": "ok", "counts": {...}}`` (names and counts only); a failure is raised as an ``ops_runner`` error with an exit code.
"""

from __future__ import annotations

from typing import Any, Mapping

__version__ = "1.0"

MODES = ("seed", "reset", "sync-user-directory")


def main(mode: str, args: Mapping[str, Any]) -> dict[str, Any]:
    from . import directory, resetting, seeding
    from .errors import ArgumentError

    if mode == "seed":
        return seeding.run_seed(args)
    if mode == "reset":
        return resetting.run_reset(args)
    if mode == "sync-user-directory":
        return directory.run_sync(args)
    raise ArgumentError(f"unknown seed payload mode '{mode}'")
