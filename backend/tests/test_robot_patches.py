"""Robot delta delivery must preserve nested changes seen by a browser."""
import json

from app.main import TwinServer


def test_reset_r07_pickup_and_delivery_reach_browser(tmp_path):
    server = TwinServer(seed=42, db_path=str(tmp_path / "patches.db"))
    server.reset()
    browser = json.loads(json.dumps(server.full_message()))["state"]["robots"]
    server._robot_patch()
    picked_up = False
    for _ in range(3000):
        server.engine.step()
        patch = json.loads(json.dumps(server._robot_patch()))
        for robot_id, fields in patch.items():
            browser[robot_id].update(fields)
        robot = server.engine.state["robots"]["R07"]
        assert browser["R07"]["load"] == robot["load"], (
            server.engine.state["sim"]["tick"], robot["fsm"], patch.get("R07")
        )
        if robot["load"]["current"] > 0:
            picked_up = True
        elif picked_up and robot["fsm"] == "COMPLETED":
            assert browser["R07"]["load"]["current"] == 0
            break
    else:
        raise AssertionError("R07 did not complete pickup and delivery")


def test_nested_robot_snapshot_does_not_change_with_engine(tmp_path):
    server = TwinServer(seed=42, db_path=str(tmp_path / "snapshot.db"))
    server._robot_patch()
    robot = server.engine.state["robots"]["R07"]
    robot["load"]["current"] = 1
    robot["path"].append([52, 63])
    patch = server._robot_patch()["R07"]
    assert patch["load"]["current"] == 1
    assert patch["path"] == [[52, 63]]
    assert server._robot_patch() == {}
