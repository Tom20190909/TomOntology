from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class PolicyCoverageCase:
    object_type: str
    property_key: str
    rid: str
    permit_actor: str
    forbid_actor: str


def mvp_policy_coverage_cases() -> tuple[PolicyCoverageCase, ...]:
    return (
        PolicyCoverageCase("Person", "name", "ri.person.zhangwei", "alice", "carol"),
        PolicyCoverageCase("Person", "email", "ri.person.zhangwei", "alice", "carol"),
        PolicyCoverageCase("Person", "status", "ri.person.zhangwei", "alice", "carol"),
        PolicyCoverageCase("Person", "department", "ri.person.zhangwei", "alice", "carol"),
        PolicyCoverageCase("Person", "salaryBand", "ri.person.zhangwei", "bob", "alice"),
        PolicyCoverageCase("Person", "riskScore", "ri.person.zhangwei", "bob", "alice"),
        PolicyCoverageCase("Asset", "name", "ri.asset.wiki", "alice", "carol"),
        PolicyCoverageCase("Asset", "system", "ri.asset.wiki", "alice", "carol"),
        PolicyCoverageCase("Asset", "classification", "ri.asset.wiki", "alice", "carol"),
        PolicyCoverageCase("Asset", "owner", "ri.asset.wiki", "alice", "carol"),
        PolicyCoverageCase("RiskFinding", "severity", "ri.riskfinding.rf1", "carol", "mallory"),
        PolicyCoverageCase("RiskFinding", "status", "ri.riskfinding.rf1", "carol", "mallory"),
        PolicyCoverageCase("RiskFinding", "reason", "ri.riskfinding.rf1", "carol", "mallory"),
    )
