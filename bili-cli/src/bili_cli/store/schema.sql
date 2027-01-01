-- bili-cli schema v1
-- 约定：所有 ID 都是 TEXT；时间戳一律 epoch 毫秒（INTEGER）

CREATE TABLE IF NOT EXISTS schema_meta (
  key   TEXT PRIMARY KEY,
  value TEXT NOT NULL
);

-- 操作台账：一行一次写尝试，永久保留
CREATE TABLE IF NOT EXISTS audit_op (
  op_id        TEXT PRIMARY KEY,
  ts           INTEGER NOT NULL,
  account_mid  TEXT NOT NULL,
  action       TEXT NOT NULL,
  target_kind  TEXT NOT NULL,
  target_id    TEXT NOT NULL,
  cid          TEXT,
  root_id      TEXT,
  parent_id    TEXT,
  idem_key     TEXT UNIQUE,
  request_json TEXT,
  status       TEXT NOT NULL CHECK (status IN ('pending','confirmed','failed','uncertain')),
  code         INTEGER,
  message      TEXT,
  returned_ids TEXT,
  digest       TEXT,
  reconciled_at INTEGER,
  reconciled_by TEXT
);

CREATE INDEX IF NOT EXISTS ix_audit_target ON audit_op(target_kind, target_id);
CREATE INDEX IF NOT EXISTS ix_audit_status ON audit_op(status);

-- 最小上下文快照：回答「在哪、回谁、说了什么」
CREATE TABLE IF NOT EXISTS audit_ctx (
  op_id              TEXT PRIMARY KEY REFERENCES audit_op(op_id) ON DELETE CASCADE,
  video_title        TEXT,
  my_text            TEXT,
  parent_author_mid  TEXT,
  parent_author_name TEXT,
  parent_text        TEXT,
  target_name        TEXT          -- UP 昵称 / 动态作者等
);

-- 审批中间层：defer_to_approval=true 时落这里，等 CLI/UI 决定
CREATE TABLE IF NOT EXISTS approval_queue (
  approval_id TEXT PRIMARY KEY,
  op_payload  TEXT NOT NULL,
  created_at  INTEGER NOT NULL,
  expires_at  INTEGER,
  status      TEXT NOT NULL DEFAULT 'pending'
              CHECK (status IN ('pending','approved','rejected','expired')),
  decided_at  INTEGER,
  decided_by  TEXT
);

-- 读调用轻量日志：90 天滚动，用于还原浏览历史
CREATE TABLE IF NOT EXISTS call_log (
  id        INTEGER PRIMARY KEY AUTOINCREMENT,
  ts        INTEGER NOT NULL,
  tool      TEXT NOT NULL,
  kind      TEXT NOT NULL,          -- browse | search | read
  bvid      TEXT,
  cid       TEXT,
  page      INTEGER,
  args_hash TEXT,
  ok        INTEGER NOT NULL DEFAULT 1,
  ms        INTEGER NOT NULL DEFAULT 0,
  chars     INTEGER NOT NULL DEFAULT 0
);

CREATE INDEX IF NOT EXISTS ix_call_log_ts ON call_log(ts);
CREATE INDEX IF NOT EXISTS ix_call_log_bvid ON call_log(bvid);

-- 夜间 rollup：永久，原始日志过期后仍能还原「哪天看过哪个视频」
CREATE TABLE IF NOT EXISTS watch_daily (
  date     TEXT NOT NULL,
  bvid     TEXT NOT NULL,
  hits     INTEGER NOT NULL,
  first_ts INTEGER NOT NULL,
  last_ts  INTEGER NOT NULL,
  PRIMARY KEY (date, bvid)
);

-- 端点结果缓存：键已去掉 wts/w_rid 并按账号分桶
CREATE TABLE IF NOT EXISTS cache (
  key        TEXT PRIMARY KEY,
  value      TEXT NOT NULL,
  expires_at REAL NOT NULL
);

INSERT OR IGNORE INTO schema_meta(key, value) VALUES ('schema_version', '2');
