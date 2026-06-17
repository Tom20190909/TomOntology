from __future__ import annotations

from unittest.mock import Mock

from app.api.deps import USERS
from app.core import policy


def test_policy_builds_visibility_predicate_for_permitted_actor() -> None:
    predicate = policy.object_visibility_predicate(USERS["alice"], "Asset")

    assert predicate.allowed is True
    assert predicate.max_classification_rank == policy.CLASSIFICATION_RANK["internal"]
    assert predicate.compartments == set()
    assert predicate.object_types == {"Asset"}


def test_policy_builds_deny_all_predicate_without_discretionary_grant() -> None:
    predicate = policy.object_visibility_predicate(USERS["carol"], "Asset")

    assert predicate.allowed is False
    assert predicate.to_sqlalchemy() is False


def test_policy_predicate_keeps_compartments_for_query_pushdown() -> None:
    predicate = policy.object_visibility_predicate(USERS["dave"], "Asset")

    assert predicate.allowed is True
    assert predicate.max_classification_rank == policy.CLASSIFICATION_RANK["secret"]
    assert predicate.compartments == set()


def test_policy_decision_cache_records_hit_metrics() -> None:
    policy.reset_policy_decision_cache()

    first = policy.object_visibility_predicate(USERS["alice"], "Asset")
    after_first = policy.policy_decision_cache_metrics()
    second = policy.object_visibility_predicate(USERS["alice"], "Asset")
    after_second = policy.policy_decision_cache_metrics()

    assert first is second
    assert after_first == {"hits": 0, "misses": 1, "size": 1}
    assert after_second == {"hits": 1, "misses": 1, "size": 1}


def test_policy_context_sets_postgres_rls_gucs() -> None:
    bind = Mock()
    bind.dialect.name = "postgresql"
    db = Mock()
    db.get_bind.return_value = bind

    policy.install_database_policy_context(db, USERS["bob"])

    assert db.execute.call_count == 3
    first_params = db.execute.call_args_list[0].args[1]
    second_params = db.execute.call_args_list[1].args[1]
    third_params = db.execute.call_args_list[2].args[1]
    assert first_params == {"clearance": str(policy.CLASSIFICATION_RANK["secret"])}
    assert second_params == {"compartments": '["project-x"]'}
    assert third_params == {"object_types": '["*"]'}


def test_policy_context_is_noop_for_sqlite() -> None:
    bind = Mock()
    bind.dialect.name = "sqlite"
    db = Mock()
    db.get_bind.return_value = bind

    policy.install_database_policy_context(db, USERS["bob"])

    db.execute.assert_not_called()
