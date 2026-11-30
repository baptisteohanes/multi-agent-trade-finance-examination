"""Foundry access of the runtime: Responses with ``agent_reference`` in the agent's own project, using the Function app's user-assigned managed identity.

One Foundry project per agent (ADR-001), so the endpoint is looked up per agent (``TF_PROJECT_ENDPOINT_<AGENT>``). The caller is ``id-workflow`` with *Cognitive Services
User* on the Foundry account (the narrowest data-plane role PR-04 proved; interfaces 12.2). The SDK is imported lazily so the rest of the app loads without it.

The gateway is a small protocol: the step runner is tested with a fake that returns SDK-shaped objects (``output`` items with ``type``, ``status``, ``output_text``, ``usage``).
"""

from __future__ import annotations

import time
from typing import Any, Callable, Mapping, Protocol

from .errors import OUTPUT_RUNAWAY, STREAM_DEADLINE, FoundryStepError

DEFAULT_STREAM_DEADLINE_S = 480.0       # TF_AGENT_STREAM_DEADLINE_S: wall time of ONE streamed model call (above the slowest healthy examination, about 90 s; below the e2e runner's 1020 s wait)
RUNAWAY_FACTOR = 4                      # a call may stream this many times the agent's max_output_tokens (reasoning tokens count against the cap but are not streamed as text, so visible text stays far below it)
CHARS_PER_TOKEN = 4                     # generous characters per token for the volume cap (strict JSON is about 3 to 4)
DEFAULT_MAX_OUTPUT_CHARS = 256_000      # the volume cap when the agent's max_output_tokens is not known (4 x 16,000 tokens x 4 characters)


def output_char_budget(max_output_tokens: int | None) -> int:
    """Characters of streamed text after which a call counts as a runaway: ``RUNAWAY_FACTOR`` x the agent's cap x ``CHARS_PER_TOKEN`` (a cap of 36,000 tokens: 576,000 characters)."""
    if isinstance(max_output_tokens, int) and not isinstance(max_output_tokens, bool) and max_output_tokens > 0:
        return RUNAWAY_FACTOR * max_output_tokens * CHARS_PER_TOKEN
    return DEFAULT_MAX_OUTPUT_CHARS


class FoundryGateway(Protocol):
    def create_conversation(self, agent_short: str) -> str: ...
    def create_response(self, agent_short: str, conversation_id: str, items: list[dict[str, Any]], agent_reference: dict[str, Any], *, max_output_tokens: int | None = None,
                        volume_cap_tokens: int | None = None) -> Any: ...
    def delete_conversation(self, agent_short: str, conversation_id: str) -> None: ...


class ProjectFoundryGateway:
    def __init__(self, endpoints: Mapping[str, str], *, client_id: str | None, credential: Any = None, client_factory: Any = None, sdk_max_retries: int | None = 0,
                 stream_deadline_s: float | None = DEFAULT_STREAM_DEADLINE_S, monotonic: Callable[[], float] = time.monotonic) -> None:
        """``sdk_max_retries``: the OpenAI SDK's own retries (default 2, which retry a 429 after a short wait). 0 leaves the retry of a 429 to ONE place, the step runner's back-off (RC-2); a 5xx
        or a connection error then reaches Durable's retry directly. ``None`` keeps the SDK default.

        ``stream_deadline_s``: the wall-time bound of ONE streamed call (SC-10), checked on every event with ``monotonic`` (activity code, never the orchestrator's clock), and the read timeout of
        the HTTP request (the SDK default is 600 s), so a stream that goes silent is cut by the same number. ``None`` turns both off (the SDK's own timeout applies)."""
        self._endpoints = dict(endpoints)
        self._client_id = client_id
        self._credential = credential
        self._factory = client_factory
        self._sdk_max_retries = sdk_max_retries
        self._stream_deadline_s = stream_deadline_s
        self._monotonic = monotonic
        self._clients: dict[str, Any] = {}

    def _client(self, agent_short: str) -> Any:
        if agent_short in self._clients:
            return self._clients[agent_short]
        endpoint = self._endpoints.get(agent_short)
        if not endpoint:
            raise FoundryStepError(f"no project endpoint is configured for agent {agent_short} (TF_PROJECT_ENDPOINT_{agent_short.upper()})")
        if self._factory is not None:
            client = self._factory(endpoint)
        else:
            from azure.ai.projects import AIProjectClient
            from azure.identity import ManagedIdentityCredential

            credential = self._credential or ManagedIdentityCredential(client_id=self._client_id)       # a user-assigned token request needs the client id (G0 D16)
            client = AIProjectClient(endpoint=endpoint, credential=credential).get_openai_client(**self._http_client_kwargs())
        with_options = getattr(client, "with_options", None)
        if self._sdk_max_retries is not None and callable(with_options):
            client = with_options(max_retries=self._sdk_max_retries)
        self._clients[agent_short] = client
        return client

    @staticmethod
    def keepalive_socket_options() -> list[tuple[int, int, int]]:
        """TCP keep-alive socket options (RJ-9, second safeguard): probe an idle connection after 60 s, every 30 s, give up after 4 misses. The probes keep the L4 flow of the platform's outbound
        SNAT alive. Only the options the platform defines are set (``TCP_KEEPIDLE`` and friends are missing on some systems)."""
        import socket

        options = [(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)]
        for name, value in (("TCP_KEEPIDLE", 60), ("TCP_KEEPINTVL", 30), ("TCP_KEEPCNT", 4)):
            if hasattr(socket, name):
                options.append((socket.IPPROTO_TCP, getattr(socket, name), value))
        return options

    @classmethod
    def _http_client_kwargs(cls) -> dict[str, Any]:
        """``get_openai_client(http_client=...)`` (the SDK passes keyword arguments to the OpenAI constructor and honours ``http_client``) with the SDK's default client settings plus a transport
        that sets the keep-alive options. Falls back to the SDK's own client when the HTTP library or the transport option is not there."""
        try:
            import httpx2
            from openai import DefaultHttpxClient

            return {"http_client": DefaultHttpxClient(transport=httpx2.HTTPTransport(socket_options=cls.keepalive_socket_options()))}
        except Exception:
            return {}

    @staticmethod
    def _error_fields(exc: Exception) -> tuple[str | None, str | None]:
        """``(code, message)`` of the Foundry error body as the OpenAI SDK exposes it (``body`` is the ``error`` object or the whole payload; ``code`` and ``message`` are attributes)."""
        body = getattr(exc, "body", None)
        if isinstance(body, Mapping) and isinstance(body.get("error"), Mapping):
            body = body["error"]
        code = getattr(exc, "code", None)
        message = getattr(exc, "message", None)
        if isinstance(body, Mapping):
            code = body.get("code") or code
            message = body.get("message") or message
        code = str(code)[:80] if isinstance(code, (str, int)) and str(code) else None
        message = " ".join(str(message).split())[:200] if isinstance(message, str) and message.strip() else None
        return code, message

    @staticmethod
    def _retry_after(exc: Exception) -> float | None:
        headers = getattr(getattr(exc, "response", None), "headers", None)
        if headers is None:
            return None
        try:
            raw = headers.get("retry-after-ms")
            if raw is not None:
                return max(0.0, float(raw) / 1000.0)
            raw = headers.get("retry-after")
            return max(0.0, float(raw)) if raw is not None else None
        except (TypeError, ValueError, AttributeError):                 # an HTTP-date form is not honoured; the caller falls back to its own backoff
            return None

    @staticmethod
    def _wrap(exc: Exception) -> FoundryStepError:
        status = getattr(exc, "status_code", None)
        status = status if isinstance(status, int) else None
        code, detail = ProjectFoundryGateway._error_fields(exc)
        parts = [type(exc).__name__] + ([] if status is None else [f"HTTP {status}"]) + ([] if code is None else [code])
        text = f"Foundry call failed ({', '.join(parts)})" + ("" if detail is None else f": {detail}")
        return FoundryStepError(text, status=status, code=code, detail=detail, retry_after=ProjectFoundryGateway._retry_after(exc))

    def create_conversation(self, agent_short: str) -> str:
        try:
            return self._client(agent_short).conversations.create().id
        except FoundryStepError:
            raise
        except Exception as exc:
            raise self._wrap(exc) from None

    # Events that end a streamed response. ``response.completed``, ``response.incomplete`` and ``response.failed`` carry the final Response object: the very object a non-streamed call returns,
    # so the step runner reads ``id``, ``output``, ``status``, ``output_text``, ``usage`` and ``agent`` exactly as before (a failed or incomplete status is its decision, not the gateway's).
    _TERMINAL = frozenset({"response.completed", "response.incomplete", "response.failed"})
    _RATE_LIMIT_CODES = frozenset({"rate_limit_exceeded", "too_many_requests", "429"})

    @staticmethod
    def _is_timeout(exc: Exception) -> bool:
        return "timeout" in type(exc).__name__.lower()          # the SDK's APITimeoutError (httpx read / connect timeout)

    def _request_timeout(self) -> Any:
        """The per-request timeout: connect 5 s as the SDK's default, and a READ timeout (the longest silence between two bytes of the stream) equal to the stream deadline, instead of the SDK's
        600 s, so that a silent stream is cut at the same bound as a chatty one. ``None`` when the deadline is off."""
        deadline = self._stream_deadline_s
        if deadline is None:
            return None
        try:
            import httpx2

            return httpx2.Timeout(connect=5.0, read=float(deadline), write=60.0, pool=60.0)
        except Exception:                                       # no HTTP library to build the object: a plain number bounds every phase
            return float(deadline)

    def create_response(self, agent_short: str, conversation_id: str, items: list[dict[str, Any]], agent_reference: dict[str, Any], *, max_output_tokens: int | None = None,
                        volume_cap_tokens: int | None = None) -> Any:
        """One Responses call, STREAMED (RJ-9). A single non-streamed request that carries no bytes for about 4 minutes (a long examination) is cut on the network path between the Function app and
        Foundry before the answer arrives; a stream keeps events (tool calls, reasoning, text) flowing, so the connection is never idle. The final Response is returned as before. HTTP errors
        that precede the stream (429 with ``Retry-After``, 4xx, 5xx) are raised by the SDK before the first event and are mapped by ``_wrap`` as before.

        SC-10: the call is bounded. ``max_output_tokens`` (the agent's configured cap) is sent in the request when given (the Agent Service did not apply the definition's cap on its own); the request
        carries none when it is ``None`` (``TF_AGENT_SEND_MAX_OUTPUT_TOKENS`` false, used while caps are re-measured). ``volume_cap_tokens`` is the cap that sizes the volume bound of the stream and is
        independent of what is sent: it falls back to ``max_output_tokens`` and, when both are ``None``, to ``DEFAULT_MAX_OUTPUT_CHARS``. The stream is cut with a retryable ``STREAM_DEADLINE`` or
        ``OUTPUT_RUNAWAY`` error when it runs past ``stream_deadline_s`` or streams far more text than the cap allows."""
        kwargs: dict[str, Any] = {"conversation": conversation_id, "input": items, "extra_body": agent_reference, "stream": True}
        if max_output_tokens is not None:
            kwargs["max_output_tokens"] = int(max_output_tokens)
        volume_cap = volume_cap_tokens if volume_cap_tokens is not None else max_output_tokens
        timeout = self._request_timeout()
        if timeout is not None:
            kwargs["timeout"] = timeout
        try:
            stream = self._client(agent_short).responses.create(**kwargs)
        except FoundryStepError:
            raise
        except Exception as exc:
            wrapped = self._wrap(exc)
            if self._is_timeout(exc):                           # accepted but no answer within the bound: the conversation may hold the unanswered request
                raise FoundryStepError(f"{wrapped} (no response within {self._stream_deadline_s:.0f} s)", status=wrapped.status, code=STREAM_DEADLINE, detail=wrapped.detail, discard_conversation=True) from None
            raise wrapped from None
        return self._final_response(stream, deadline_s=self._stream_deadline_s, max_chars=output_char_budget(volume_cap), monotonic=self._monotonic)

    @classmethod
    def _final_response(cls, stream: Any, *, deadline_s: float | None = None, max_chars: int | None = None, monotonic: Callable[[], float] = time.monotonic) -> Any:
        run_id: str | None = None
        started = monotonic()
        chars = 0
        try:
            for event in stream:
                kind = getattr(event, "type", None)
                if kind in cls._TERMINAL:
                    response = event.response
                    error = getattr(response, "error", None)
                    code = getattr(error, "code", None) if kind == "response.failed" else None
                    if isinstance(code, str) and code.lower() in cls._RATE_LIMIT_CODES:       # the 429 of a streamed call arrives as a failed response, after the HTTP 200: the one 429 path
                        detail = " ".join(str(getattr(error, "message", "") or "").split())[:200] or None
                        raise FoundryStepError(f"Foundry call failed (HTTP 429, {code})" + ("" if detail is None else f": {detail}"), status=429, code=code[:80], detail=detail,
                                               run_id=getattr(response, "id", None) or run_id)
                    return response
                if kind == "response.created":
                    run_id = getattr(getattr(event, "response", None), "id", None) or run_id
                elif kind == "error":
                    code = getattr(event, "code", None)
                    code = str(code)[:80] if isinstance(code, (str, int)) and str(code) else None
                    detail = " ".join(str(getattr(event, "message", "") or "").split())[:200] or None
                    limited = code is not None and code.lower() in cls._RATE_LIMIT_CODES
                    raise FoundryStepError("Foundry call failed (" + ("HTTP 429, " if limited else "stream error, ") + (code or "no code") + ")" + ("" if detail is None else f": {detail}"),
                                           status=429 if limited else None, code=code, detail=detail, run_id=run_id, discard_conversation=not limited)
                # the bounds (SC-10), after the terminal check: a response that has completed is never thrown away. A streamed delta (text, refusal, reasoning summary, tool arguments) is counted.
                delta = getattr(event, "delta", None)
                if isinstance(kind, str) and kind.endswith(".delta") and isinstance(delta, str):
                    chars += len(delta)
                if deadline_s is not None and monotonic() - started > deadline_s:
                    raise FoundryStepError(f"the response stream ran past the {deadline_s:.0f} s deadline ({chars} characters streamed); it was cut so the step can retry in a fresh conversation",
                                           code=STREAM_DEADLINE, run_id=run_id, discard_conversation=True)
                if max_chars is not None and chars > max_chars:
                    raise FoundryStepError(f"the response stream produced {chars} characters, past the {max_chars} allowed by the agent's output cap (runaway output); it was cut so the step can retry in a fresh conversation",
                                           code=OUTPUT_RUNAWAY, run_id=run_id, discard_conversation=True)
        except FoundryStepError:
            raise
        except Exception as exc:                          # the connection dropped mid-stream (the SDK raises APIConnectionError / APITimeoutError): a retryable connection error, as for a plain call
            wrapped = ProjectFoundryGateway._wrap(exc)
            timed_out = ProjectFoundryGateway._is_timeout(exc)       # no event for the whole read timeout (= the deadline): the same bound, the same reason
            raise FoundryStepError(f"{wrapped} (while streaming the response)", status=wrapped.status, run_id=run_id, code=STREAM_DEADLINE if timed_out else wrapped.code, detail=wrapped.detail,
                                   retry_after=wrapped.retry_after, discard_conversation=True) from None
        finally:
            close = getattr(stream, "close", None)
            if callable(close):
                try:
                    close()
                except Exception:                         # already closed or the connection is gone: nothing to release
                    pass
        raise FoundryStepError("the response stream ended without a terminal event (the connection was closed before the final response)", run_id=run_id, discard_conversation=True)

    def delete_conversation(self, agent_short: str, conversation_id: str) -> None:
        try:
            self._client(agent_short).conversations.delete(conversation_id)
        except FoundryStepError:
            raise
        except Exception as exc:
            raise self._wrap(exc) from None
