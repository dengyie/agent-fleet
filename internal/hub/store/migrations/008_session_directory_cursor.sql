CREATE TABLE session_directory (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id TEXT NOT NULL UNIQUE
);
INSERT INTO session_directory(session_id)
SELECT id FROM sessions ORDER BY created_at ASC, id ASC;

CREATE TRIGGER sessions_directory_insert AFTER INSERT ON sessions BEGIN
    INSERT INTO session_directory(session_id) VALUES (new.id);
END;
CREATE TRIGGER sessions_directory_delete AFTER DELETE ON sessions BEGIN
    DELETE FROM session_directory WHERE session_id = old.id;
END;

CREATE TABLE directory_metadata (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    cursor_generation TEXT NOT NULL
);
INSERT INTO directory_metadata(id, cursor_generation) VALUES (1, 'directory-v7-initial');
CREATE INDEX idx_session_directory_id ON session_directory(session_id, seq);
