-- 与在线审计保留相同的事件 ID，归档不生成新 ID。
CREATE TABLE IF NOT EXISTS audit_logs_archive (LIKE audit_logs INCLUDING CONSTRAINTS, PRIMARY KEY (id));
CREATE INDEX IF NOT EXISTS idx_audit_archive_created ON audit_logs_archive (created_at DESC);
