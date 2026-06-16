"""Ontology Platform — reference implementation scaffold.

Implements the V3 core abstractions in a runnable form:
  - Ontology metamodel (ObjectType / PropertyType / LinkType / ActionType)
  - Object instances backed by an event-sourced Edit log (System of Record)
  - ObjectSet evaluation with policy-internal filtering (markings x grants + high-water)
  - Action -> Function -> Edits -> Apply pipeline with simulation, approval, audit
"""

__version__ = "0.1.0"
