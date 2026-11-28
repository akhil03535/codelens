-- Apply once to the existing SQLAlchemy-managed PostgreSQL database before deploying.
ALTER TABLE users
    ALTER COLUMN hashed_password DROP NOT NULL,
    ADD COLUMN IF NOT EXISTS firebase_uid VARCHAR(255),
    ADD COLUMN IF NOT EXISTS profile_picture VARCHAR(2048),
    ADD COLUMN IF NOT EXISTS auth_provider VARCHAR(32) NOT NULL DEFAULT 'password';

ALTER TABLE users
    ALTER COLUMN firebase_uid DROP NOT NULL;

CREATE UNIQUE INDEX IF NOT EXISTS uq_users_firebase_uid
    ON users (firebase_uid);

CREATE TABLE IF NOT EXISTS auth_refresh_sessions (
    id VARCHAR(36) PRIMARY KEY,
    user_id VARCHAR(36) NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    token_hash VARCHAR(64) NOT NULL UNIQUE,
    expires_at TIMESTAMP WITH TIME ZONE NOT NULL,
    created_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT NOW(),
    revoked_at TIMESTAMP WITH TIME ZONE
);

CREATE INDEX IF NOT EXISTS ix_auth_refresh_sessions_user_id
    ON auth_refresh_sessions (user_id);

CREATE INDEX IF NOT EXISTS ix_auth_refresh_sessions_token_hash
    ON auth_refresh_sessions (token_hash);

CREATE TABLE IF NOT EXISTS auth_rate_limits (
    bucket_hash VARCHAR(64) PRIMARY KEY,
    window_started_at TIMESTAMP WITH TIME ZONE NOT NULL,
    request_count INTEGER NOT NULL DEFAULT 0
);
