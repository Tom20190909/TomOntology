from __future__ import annotations

from tests.test_smoke import ALICE, BOB, client


def test_agent_tool_list_is_constrained_by_action_permissions() -> None:
    alice_response = client.get("/ai/tools", headers=ALICE)
    bob_response = client.get("/ai/tools", headers=BOB)
    carol_response = client.get("/ai/tools", headers={"X-Actor-Id": "carol"})

    assert alice_response.status_code == 200
    assert bob_response.status_code == 200
    assert carol_response.status_code == 200

    alice_tools = alice_response.json()["tools"]
    bob_tools = bob_response.json()["tools"]
    carol_tools = carol_response.json()["tools"]

    alice_keys = {tool["key"] for tool in alice_tools}
    bob_keys = {tool["key"] for tool in bob_tools}

    assert {"access.request_review", "risk.mark_false_positive"} <= alice_keys
    assert "asset.revoke_access" not in alice_keys
    assert "source.register" not in alice_keys
    assert "asset.revoke_access" in bob_keys
    assert carol_tools == []

    revoke_tool = next(tool for tool in bob_tools if tool["key"] == "asset.revoke_access")
    assert revoke_tool["binding_type"] == "action"
    assert revoke_tool["bound_to"] == "asset.revoke_access"
    assert revoke_tool["autonomy_tier"] == "T1"
    assert revoke_tool["risk_tier"] == "high"
    assert revoke_tool["input_schema"] == {
        "person_rid": "Person",
        "asset_rid": "Asset",
        "reason": "string",
    }
