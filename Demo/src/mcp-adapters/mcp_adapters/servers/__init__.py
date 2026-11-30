"""Registry of the server modules: all eight MCP servers and their 21 tools. A server is a ``servers/<name>.py`` with ``build(...) -> ServerModule``; add it to ``build_modules``."""

from __future__ import annotations

from datetime import datetime
from typing import Callable

from ..backends import CoreBankingClient, DocsClient, PaymentClient, ScreeningClient, TradeFinanceClient
from ..data import CaseStateStore, PresentationDirectory, RuleStore, RulebookStore, SqlReader
from . import examination, extraction, release, release_actions, screening, screening_actions, sharia, supervisor
from .base import ServerModule


def build_modules(
    *, docs: DocsClient, tf: TradeFinanceClient, scr: ScreeningClient, cbs: CoreBankingClient, pay: PaymentClient, reader: SqlReader,
    fulltext: bool = True, clock: Callable[[], datetime] | None = None,
) -> dict[str, ServerModule]:
    directory = PresentationDirectory(reader)
    rulebook_store = RulebookStore(reader, fulltext=fulltext)
    modules = [
        extraction.build(docs),
        examination.build(tf=tf, docs=docs, directory=directory, rulebook_store=rulebook_store),
        sharia.build(tf=tf, scr=scr, docs=docs, directory=directory, rules=RuleStore(reader), rulebook_store=rulebook_store),
        screening.build(scr),
        screening_actions.build(cbs),
        release.build(tf),
        release_actions.build(pay),
        supervisor.build(store=CaseStateStore(reader), docs=docs, clock=clock),
    ]
    return {m.server: m for m in modules}
