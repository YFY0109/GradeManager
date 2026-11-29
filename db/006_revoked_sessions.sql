-- 仅保存已登出且尚未自然过期的会话摘要，包括升级前签发的 token。
CREATE TABLE IF NOT EXISTS revoked_sessions (
    digest BYTEA PRIMARY KEY,
    expires_at TIMESTAMPTZ NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_revoked_sessions_expiry ON revoked_sessions(expires_at);
