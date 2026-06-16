from __future__ import annotations

from opentelemetry import trace

tracer = trace.get_tracer("ontology-platform")
