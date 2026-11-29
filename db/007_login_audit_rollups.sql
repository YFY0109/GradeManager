ALTER TABLE audit_logs ADD COLUMN IF NOT EXISTS login_hour TIMESTAMPTZ;
ALTER TABLE audit_logs ADD COLUMN IF NOT EXISTS login_key BYTEA;

CREATE UNIQUE INDEX IF NOT EXISTS ux_login_audit_hour
    ON audit_logs (login_hour, login_key)
    WHERE action = 'auth.login.failed' AND login_hour IS NOT NULL;
