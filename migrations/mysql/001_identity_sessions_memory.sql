CREATE TABLE IF NOT EXISTS users (
    user_id CHAR(36) PRIMARY KEY,
    status VARCHAR(32) NOT NULL DEFAULT 'active',
    created_at DATETIME NOT NULL,
    updated_at DATETIME NOT NULL,
    INDEX idx_users_status_updated (status, updated_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS user_identities (
    id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
    user_id CHAR(36) NOT NULL,
    provider VARCHAR(64) NOT NULL,
    external_subject VARCHAR(255) NOT NULL,
    created_at DATETIME NOT NULL,
    UNIQUE KEY uk_identity_provider_subject (provider, external_subject),
    INDEX idx_identity_user (user_id),
    CONSTRAINT fk_identity_user FOREIGN KEY (user_id)
        REFERENCES users(user_id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS conversation_sessions (
    session_id CHAR(32) PRIMARY KEY,
    user_id CHAR(36) NULL,
    phase VARCHAR(64) NOT NULL DEFAULT 'idle',
    context_json JSON NOT NULL,
    created_at DATETIME NOT NULL,
    updated_at DATETIME NOT NULL,
    expires_at DATETIME NULL,
    INDEX idx_sessions_user_updated (user_id, updated_at),
    INDEX idx_sessions_expires (expires_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS conversation_turns (
    id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
    session_id CHAR(32) NOT NULL,
    turn_id INT NOT NULL,
    user_id CHAR(36) NULL,
    user_text MEDIUMTEXT NOT NULL,
    assistant_text MEDIUMTEXT NOT NULL,
    intent VARCHAR(64) NOT NULL,
    created_at DATETIME NOT NULL,
    UNIQUE KEY uk_session_turn (session_id, turn_id),
    INDEX idx_turns_user_created (user_id, created_at),
    CONSTRAINT fk_turn_session FOREIGN KEY (session_id)
        REFERENCES conversation_sessions(session_id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS user_memories (
    memory_id CHAR(36) PRIMARY KEY,
    user_id CHAR(36) NOT NULL,
    memory_type VARCHAR(64) NOT NULL,
    category VARCHAR(255) NULL,
    attribute_name VARCHAR(255) NULL,
    content TEXT NOT NULL,
    structured_value_json JSON NOT NULL,
    polarity VARCHAR(16) NULL,
    confidence DECIMAL(5,4) NOT NULL,
    source_session_id CHAR(32) NULL,
    source_turn_id BIGINT NULL,
    status VARCHAR(32) NOT NULL DEFAULT 'active',
    created_at DATETIME NOT NULL,
    updated_at DATETIME NOT NULL,
    expires_at DATETIME NULL,
    INDEX idx_memory_user_category_status (user_id, category, status),
    INDEX idx_memory_user_updated (user_id, updated_at),
    INDEX idx_memory_source (source_session_id, source_turn_id),
    INDEX idx_memory_expires (expires_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
