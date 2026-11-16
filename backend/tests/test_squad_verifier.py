import asyncio
import json

from tests.test_squad_decisions import server, detail, approve


def step(s, count):
    for _ in range(count):
        s.engine.step()
        s.squad_verifier.observe(s.engine.state)
    asyncio.run(s.after_ticks())


def apply(s):
    command = approve(s)
    s.engine, _ = s.squad_decisions.execute(command['id'], s.engine, s.run_id)
    asyncio.run(s.after_ticks())


def test_two_results_reach_resolved_only_after_task_finishes(server):
    apply(server)
    step(server, 9)
    assert not detail(server)['verification']['device_recovered']
    # Repeated wall-clock polls at the same tick cannot count as stability.
    for _ in range(15): server.collaboration_maintenance()
    assert not detail(server)['verification']['device_recovered']
    step(server, 1)
    assert detail(server)['verification']['device_recovered']
    assert detail(server)['status'] == 'VERIFYING'
    step(server, 1000)
    d = detail(server)
    assert d['status'] == 'RESOLVED'
    assert d['verification']['business_recovered']
    assert d['verification']['business_evidence']['tick'] == 934


def test_business_before_approval_and_after_task_pruning(server):
    step(server, 1100)
    d = detail(server)
    assert d['status'] == 'WAITING_APPROVAL'
    assert d['verification']['business_recovered']
    task_id = d['incident']['evidence']['replacement_task']['id']
    server.engine.state['tasks'].pop(task_id)
    apply(server)
    step(server, 10)
    assert detail(server)['status'] == 'RESOLVED'


def test_business_timeout_preserves_device_result_and_allows_reverify(server):
    apply(server)
    step(server, 10)
    d = detail(server)
    assert d['verification']['device_recovered']
    # Move only the simulation clock to test the budget boundary without sleeping.
    server.engine.state['sim']['tick'] = d['incident']['fault_tick'] + 6000
    server.squad_verifier.observe(server.engine.state)
    d = detail(server)
    assert d['status'] == 'BLOCKED'
    assert d['verification']['blocked_kind'] == 'BUSINESS_TIMEOUT'
    assert d['verification']['device_recovered']
    server.squad_verifier.retry(d['id'], server.engine.state)
    assert detail(server)['status'] == 'VERIFYING'


def test_repeated_failure_blocks_and_does_not_reapply_command(server):
    apply(server)
    step(server, 5)
    server.engine.inject({'kind': 'ROBOT_FAILURE', 'robot_id': 'R07'})
    step(server, 1)
    old = server.squads.list_squads(server.run_id)[-1]
    d = server.squads.detail(old['id'])
    assert d['status'] == 'BLOCKED'
    assert d['verification']['blocked_kind'] == 'REFAULT'
    assert len(d['commands']) == 1
    assert server.engine.state['robots']['R07']['fsm'] == 'OFFLINE'


def test_sparse_samples_do_not_fabricate_ten_stable_ticks(server):
    apply(server)
    server.engine.state['sim']['tick'] += 100
    server.squad_verifier.observe(server.engine.state)
    d = detail(server)
    assert d['status'] == 'BLOCKED'
    assert d['verification']['blocked_kind'] == 'DEVICE_TIMEOUT'
    assert not d['verification']['device_recovered']
