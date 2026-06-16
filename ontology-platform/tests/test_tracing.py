from __future__ import annotations

from opentelemetry import trace
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from tests.test_smoke import BOB, client


def test_core_paths_emit_open_telemetry_spans() -> None:
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    previous_provider = trace.get_tracer_provider()
    trace.set_tracer_provider(provider)
    try:
        client.post("/objectsets/query", json={"base_type": "Asset", "pipeline": []}, headers=BOB)
        client.post(
            "/actions/risk.mark_false_positive/invoke",
            json={"input": {"finding_rid": "ri.riskfinding.rf1"}},
            headers=BOB,
        )
    finally:
        trace.set_tracer_provider(previous_provider)

    span_names = {span.name for span in exporter.get_finished_spans()}
    assert {"objectset.evaluate", "policy.decide", "action.invoke", "edit.apply"} <= span_names
