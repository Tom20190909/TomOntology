from __future__ import annotations

from app.core.policy_coverage import mvp_policy_coverage_cases
from app.seed.access_risk import PROPERTIES
from tests.test_smoke import client


def test_policy_coverage_matrix_has_permit_and_forbid_for_every_mvp_property() -> None:
    expected = {(object_type, property_key) for object_type, property_key, *_rest in PROPERTIES}
    coverage = {(case.object_type, case.property_key): case for case in mvp_policy_coverage_cases()}

    assert set(coverage) == expected
    assert all(case.permit_actor and case.forbid_actor for case in coverage.values())


def test_policy_coverage_cases_execute_against_public_object_api() -> None:
    for case in mvp_policy_coverage_cases():
        permit = client.get(f"/objects/{case.rid}", headers={"X-Actor-Id": case.permit_actor})
        assert permit.status_code == 200, case
        assert case.property_key in permit.json()["properties"], case

        forbid = client.get(f"/objects/{case.rid}", headers={"X-Actor-Id": case.forbid_actor})
        if forbid.status_code == 200:
            assert case.property_key not in forbid.json()["properties"], case
        else:
            assert forbid.status_code in {403, 404}, case
