"""Read-only factory tools; deterministic answers cite current run objects."""
def answer(store, state, question: str) -> dict:
    squads = store.list_squads(store.active_run)
    refs = []
    offline = [r['id'] for r in state['robots'].values() if r['fsm'] == 'OFFLINE']
    lines = [f"运行 {store.active_run}，Tick {state['sim']['tick']}；机器人 {len(state['robots'])} 台，离线 {len(offline)} 台。",
             f"当前小队 {len(squads)} 个，待审批 {sum(s['status'] == 'WAITING_APPROVAL' for s in squads)} 个。"]
    for squad in squads:
        d = store.detail(squad['id'])
        v = d['verification'] or {}
        robot = state['robots'][squad['robot_id']]
        refs.extend([{'squad_id': squad['id']}, {'robot_id': robot['id']}, {'event_id': d['incident']['source_event_id']}])
        task = d['incident']['evidence'].get('replacement_task')
        if task:
            current = state['tasks'].get(task['id'], task)
            task_state = 'COMPLETED' if v.get('business_recovered') else current['status']
            lines.append(f"{robot['id']} 当前 {robot['fsm']}，小队 {squad['id']}：{squad['status']}；设备验证 {'通过' if v.get('device_recovered') else '未通过'}；替代任务 {task['id']} {task_state}。")
            refs.append({'task_id': task['id']})
        else:
            lines.append(f"{robot['id']} 当前 {robot['fsm']}，小队 {squad['id']}：{squad['status']}；本次故障无原任务，仅验证设备恢复。")
        if squad['reason']:
            lines.append(squad['reason'])
    return {'text': '\n'.join(lines), 'citations': refs, 'run_id': store.active_run,
            'tick': state['sim']['tick'], 'model': 'factory-rules', 'question': question,
            'tools': ['warehouse_summary', 'squad_progress', 'pending_approvals']}
