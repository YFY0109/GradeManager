-- 与在线审计保留相同的事件 ID，归档不生成新 ID。
DO $$
BEGIN
    IF (SELECT count(*) FROM pg_attribute
        WHERE attrelid = to_regclass('audit_logs') AND NOT attisdropped
          AND ((attname = 'login_hour' AND atttypid = 'timestamptz'::regtype)
            OR (attname = 'login_key' AND atttypid = 'bytea'::regtype))) <> 2 THEN
        RAISE EXCEPTION '请先执行 db/007_login_audit_rollups.sql，再执行 db/008_audit_archive.sql';
    END IF;
END $$;

CREATE TABLE IF NOT EXISTS audit_logs_archive (LIKE audit_logs INCLUDING CONSTRAINTS, PRIMARY KEY (id));
ALTER TABLE audit_logs_archive ADD COLUMN IF NOT EXISTS login_hour TIMESTAMPTZ;
ALTER TABLE audit_logs_archive ADD COLUMN IF NOT EXISTS login_key BYTEA;
CREATE INDEX IF NOT EXISTS idx_audit_archive_created ON audit_logs_archive (created_at DESC);
