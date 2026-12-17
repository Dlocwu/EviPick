ALTER TABLE conversation_sessions
    ADD CONSTRAINT fk_session_user FOREIGN KEY (user_id)
        REFERENCES users(user_id) ON DELETE SET NULL;

ALTER TABLE conversation_turns
    ADD CONSTRAINT fk_turn_user FOREIGN KEY (user_id)
        REFERENCES users(user_id) ON DELETE SET NULL;

ALTER TABLE user_memories
    MODIFY source_turn_id INT NULL;

ALTER TABLE user_memories
    ADD CONSTRAINT fk_memory_user FOREIGN KEY (user_id)
        REFERENCES users(user_id) ON DELETE CASCADE;

ALTER TABLE user_memories
    ADD CONSTRAINT fk_memory_source_turn
        FOREIGN KEY (source_session_id, source_turn_id)
        REFERENCES conversation_turns(session_id, turn_id)
        ON DELETE SET NULL;
