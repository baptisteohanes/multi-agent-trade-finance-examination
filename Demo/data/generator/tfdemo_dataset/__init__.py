"""Synthetic dataset generator for the CS22 trade-finance demo (P11).

Everything here is deterministic for a given run date: reference tables, scenario packs and PDF files. Nothing calls Azure.
Public entry points: ``tfdemo_dataset.seedtables.build_seed_tables``, ``tfdemo_dataset.packs.build_pack`` / ``write_packs`` and the CLI
``python -m tfdemo_dataset``.
"""

__version__ = "1.0.0"
