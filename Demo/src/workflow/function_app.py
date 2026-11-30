"""CS22 workflow Function app (Flex Consumption, Python v2 programming model, Durable Functions on the Durable Task Scheduler).

Thin registration only: the logic lives in ``tf_workflow`` and ``runtime`` and is tested without the host. All HTTP triggers are ``ANONYMOUS`` BEHIND Easy Auth (layer 1) plus the
in-code validation of ``tfdemo_common`` (layer 2); no function key, system key or master key is ever a credential, and the Durable built-in webhook endpoints have no caller
(Easy Auth ``allowedApplications`` excludes every identity from them).

App settings (written by Bicep): ``DURABLE_TASK_SCHEDULER_CONNECTION_STRING`` and ``TASKHUB_NAME`` (named in host.json), ``AzureWebJobsStorage__*`` (identity-based host storage),
plus the ``TF_*`` keys of interfaces section 14.
"""

from __future__ import annotations

import json
import logging
from typing import Any
from urllib.parse import urlparse

import azure.durable_functions as df
import azure.functions as func

from tf_workflow.activities import names
from tf_workflow.api.routes import HEALTH
from tf_workflow.orchestration.presentation import presentation_orchestrator as _presentation_flow

app = df.DFApp(http_auth_level=func.AuthLevel.ANONYMOUS)
_LOG = logging.getLogger("tfdemo.func")


def _container():
    from tf_workflow.container import get_container

    return get_container()


# ------------------------------------------------------------------------------------------------------------------ orchestrator
@app.function_name(name=names.ORCHESTRATOR)
@app.orchestration_trigger(context_name="context")
def presentation_orchestrator(context: df.DurableOrchestrationContext):
    result = yield from _presentation_flow(context)
    return result


# ------------------------------------------------------------------------------------------------------------------ activities
def _register_activity(name: str, method: str) -> None:
    """Register one activity; its logic is a method of ``WorkflowActivities`` (tested without the host)."""

    def activity(payload: dict) -> Any:
        return getattr(_container().activities, method)(payload)

    activity.__name__ = name
    app.function_name(name=name)(app.activity_trigger(input_name="payload")(activity))


for _name, _method in names.ACTIVITIES:
    _register_activity(_name, _method)


# ------------------------------------------------------------------------------------------------------------------ HTTP API
def _json(status: int, body: dict) -> func.HttpResponse:
    return func.HttpResponse(json.dumps(body), status_code=status, mimetype="application/json", headers={"Cache-Control": "no-store"})


@app.function_name(name="http_api")
@app.route(route="{*rest}", methods=["GET", "POST"])
@app.durable_client_input(client_name="client")
async def http_api(req: func.HttpRequest, client: df.DurableOrchestrationClient) -> func.HttpResponse:
    path = urlparse(req.url).path
    if req.method == "GET" and path.rstrip("/") == HEALTH:
        return _json(200, {"status": "ok"})                      # anonymous, from memory: no SQL, no downstream, no container
    try:
        container = _container()
    except Exception:
        _LOG.exception("container_not_available")
        return _json(503, {"error": "NOT_CONFIGURED"})
    result = container.api.handle(req.method, path, dict(req.headers), req.get_body())
    if result.start_input is not None:                            # a registered presentation: make sure its orchestration exists (a retried start repairs a failed one)
        ref = result.start_input["presentation_ref"]
        try:
            existing = await client.get_status(ref)
            if existing is None or getattr(existing, "runtime_status", None) is None:
                await client.start_new(names.ORCHESTRATOR, instance_id=ref, client_input=result.start_input)
        except Exception:
            _LOG.exception("orchestration_start_failed")
            return _json(502, {"error": "ORCHESTRATION_START_FAILED", "presentation_ref": ref})
    for instance_id, event_name, payload in result.raise_events:   # a decision that passed verification: tell the orchestration (an instance that is gone or not started yet is not an error of the caller)
        try:
            # ``payload`` is always a dict. azure-functions-durable 1.7.0 json.dumps() it and aiohttp encodes it again, so the orchestrator receives a JSON string: orchestration/clocks.py
            # (``decode_event_data``) is the one place that undoes it. Sending anything else would not help: the client encodes whatever it is given.
            await client.raise_event(instance_id, event_name, payload)
        except Exception:
            _LOG.exception("raise_event_failed")
            if len(result.raise_events) == 1:
                return _json(502, {"error": "EVENT_RAISE_FAILED", "retry": True})              # the same token may be sent again: the API answers duplicate and raises again
    return _json(result.status, result.body)
