CREATE TABLE IF NOT EXISTS squad_incidents (
  id TEXT PRIMARY KEY, run_id TEXT NOT NULL, robot_id TEXT NOT NULL, cycle INTEGER NOT NULL,
  source_event_id TEXT NOT NULL, fault_tick INTEGER NOT NULL, evidence TEXT NOT NULL,
  recovery TEXT, UNIQUE(run_id,robot_id,cycle)
);
CREATE TABLE IF NOT EXISTS squads (
  id TEXT PRIMARY KEY, incident_id TEXT NOT NULL UNIQUE REFERENCES squad_incidents(id),
  run_id TEXT NOT NULL, status TEXT NOT NULL, leader TEXT NOT NULL DEFAULT 'INCIDENT_LEADER',
  created_at REAL NOT NULL, updated_at REAL NOT NULL, reason TEXT
);
CREATE INDEX IF NOT EXISTS ix_squads_run ON squads(run_id);
CREATE TABLE IF NOT EXISTS squad_fault_cycles (
  run_id TEXT NOT NULL, robot_id TEXT NOT NULL, cycle INTEGER NOT NULL, active INTEGER NOT NULL,
  PRIMARY KEY(run_id,robot_id)
);
CREATE TABLE IF NOT EXISTS squad_source_events (
  run_id TEXT NOT NULL, event_id TEXT NOT NULL, event TEXT NOT NULL, PRIMARY KEY(run_id,event_id)
);
CREATE TABLE IF NOT EXISTS squad_tasks (
  id TEXT PRIMARY KEY, squad_id TEXT NOT NULL REFERENCES squads(id), role TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'PENDING', attempt_count INTEGER NOT NULL DEFAULT 0,
  retry_generation INTEGER NOT NULL DEFAULT 0, lease_token TEXT, lease_until REAL,
  available_at REAL NOT NULL DEFAULT 0, result TEXT, error TEXT, UNIQUE(squad_id,role)
);
CREATE TABLE IF NOT EXISTS squad_attempts (
  token TEXT PRIMARY KEY, task_id TEXT NOT NULL REFERENCES squad_tasks(id), number INTEGER NOT NULL,
  started_at REAL NOT NULL, lease_until REAL NOT NULL, finished_at REAL, status TEXT NOT NULL,
  error TEXT, result TEXT, UNIQUE(task_id,number)
);
CREATE TABLE IF NOT EXISTS squad_evidence (
  id TEXT PRIMARY KEY, squad_id TEXT NOT NULL REFERENCES squads(id), task_id TEXT,
  run_id TEXT NOT NULL, tick INTEGER NOT NULL, kind TEXT NOT NULL, body TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS squad_comments (
  id TEXT PRIMARY KEY, squad_id TEXT NOT NULL REFERENCES squads(id), author TEXT NOT NULL,
  created_at REAL NOT NULL, text TEXT NOT NULL, event_sequence INTEGER NOT NULL
);
-- Each row is a committed business event and an outbox entry. REST can replay it
-- by sequence; M5's websocket publisher will use the same cursor.
CREATE TABLE IF NOT EXISTS squad_events (
  sequence INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT NOT NULL, squad_id TEXT NOT NULL,
  type TEXT NOT NULL, created_at REAL NOT NULL, payload TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS squad_decisions (
  id TEXT PRIMARY KEY, squad_id TEXT NOT NULL REFERENCES squads(id), version INTEGER NOT NULL,
  run_id TEXT NOT NULL, cycle INTEGER NOT NULL, action TEXT NOT NULL,
  status TEXT NOT NULL, basis TEXT NOT NULL, created_at REAL NOT NULL,
  UNIQUE(squad_id,version)
);
CREATE TABLE IF NOT EXISTS squad_approvals (
  decision_id TEXT PRIMARY KEY REFERENCES squad_decisions(id), version INTEGER NOT NULL,
  approved INTEGER NOT NULL, actor TEXT NOT NULL, created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS squad_commands (
  id TEXT PRIMARY KEY, decision_id TEXT NOT NULL UNIQUE REFERENCES squad_decisions(id),
  squad_id TEXT NOT NULL, run_id TEXT NOT NULL, cycle INTEGER NOT NULL,
  idempotency_key TEXT NOT NULL UNIQUE, status TEXT NOT NULL,
  applied_tick INTEGER, receipt TEXT, created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS squad_verifications (
  squad_id TEXT PRIMARY KEY REFERENCES squads(id), progress TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS squad_task_completions (
  run_id TEXT NOT NULL, task_id TEXT NOT NULL, tick INTEGER NOT NULL, event TEXT NOT NULL,
  PRIMARY KEY(run_id,task_id)
);

CREATE TABLE IF NOT EXISTS squad_messages (
  id TEXT PRIMARY KEY, sequence INTEGER NOT NULL UNIQUE, run_id TEXT NOT NULL,
  squad_id TEXT NOT NULL, sender_type TEXT NOT NULL, sender_id TEXT NOT NULL,
  kind TEXT NOT NULL, text TEXT NOT NULL, payload TEXT NOT NULL,
  robot_id TEXT, task_id TEXT, source_event_id TEXT, reply_to TEXT,
  created_at REAL NOT NULL, tick INTEGER NOT NULL, dedup_key TEXT NOT NULL,
  UNIQUE(squad_id,dedup_key)
);
CREATE INDEX IF NOT EXISTS ix_messages_squad_sequence ON squad_messages(squad_id,sequence);
CREATE TABLE IF NOT EXISTS squad_dispatch_proposals (
  id TEXT PRIMARY KEY, squad_id TEXT NOT NULL, run_id TEXT NOT NULL,
  task_id TEXT NOT NULL, robot_id TEXT NOT NULL, version INTEGER NOT NULL,
  status TEXT NOT NULL, candidates TEXT NOT NULL, created_tick INTEGER NOT NULL,
  client_message_id TEXT NOT NULL, UNIQUE(squad_id,version), UNIQUE(squad_id,client_message_id)
);
CREATE TABLE IF NOT EXISTS squad_dispatch_commands (
  id TEXT PRIMARY KEY, proposal_id TEXT NOT NULL UNIQUE, squad_id TEXT NOT NULL,
  run_id TEXT NOT NULL, status TEXT NOT NULL, receipt TEXT NOT NULL,
  applied_tick INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS squad_leader_reviews (
  squad_id TEXT PRIMARY KEY REFERENCES squads(id), run_id TEXT NOT NULL,
  phase TEXT NOT NULL, body TEXT NOT NULL
);
