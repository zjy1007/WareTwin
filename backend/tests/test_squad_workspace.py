import asyncio
from fastapi.testclient import TestClient
from tests.test_squad_decisions import server, detail


def test_factory_leader_and_durable_websocket_replay(server, monkeypatch):
    import app.main as main
    monkeypatch.setattr(main, 'server', server)
    with TestClient(main.app) as client:
        d = detail(server)
        response = client.post('/api/v1/factory-leader', json={'question': '待审批事项'})
        assert response.status_code == 200
        answer = response.json()
        assert answer['run_id'] == server.run_id
        assert 'WAITING_APPROVAL' in answer['text']
        assert {'squad_id': d['id']} in answer['citations']
        assert {'robot_id': 'R07'} in answer['citations']
        with client.websocket_connect('/ws/squads?after_sequence=0') as ws:
            events = ws.receive_json()
            assert events['type'] == 'SQUAD_EVENTS'
            sequence = events['sequence']
            assert len({e['sequence'] for e in events['events']}) == len(events['events'])
        proposal = d['decisions'][-1]
        client.post(f"/api/v1/squads/{d['id']}/approve", json={'decision_id': proposal['id'], 'version': 1, 'approved': False})
        with client.websocket_connect(f'/ws/squads?after_sequence={sequence}') as ws:
            later = ws.receive_json()
            assert all(e['sequence'] > sequence for e in later['events'])
            assert any(e['type'] == 'APPROVAL_REJECTED' for e in later['events'])
        restored = client.get('/api/v1/squads/' + d['id']).json()
        assert restored['status'] == 'BLOCKED'
        assert len(restored['approvals']) == 1
