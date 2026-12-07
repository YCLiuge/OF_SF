CREATE TABLE IF NOT EXISTS of_native_messages (
    seq bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    kind int NOT NULL CHECK(kind BETWEEN 0 AND 2),
    room bigint NOT NULL, subroom bigint NOT NULL,
    sender bigint NOT NULL REFERENCES of_native_players(uid) ON DELETE CASCADE,
    sent bigint NOT NULL, body bytea NOT NULL, content text NOT NULL
);
ALTER TABLE of_native_players ADD COLUMN IF NOT EXISTS world_chat int NOT NULL DEFAULT 1;
ALTER TABLE of_native_messages ADD COLUMN IF NOT EXISTS expression bigint NOT NULL DEFAULT 0;
CREATE INDEX IF NOT EXISTS of_native_messages_stream ON of_native_messages(kind,room,subroom,seq DESC);
CREATE INDEX IF NOT EXISTS of_native_messages_sender ON of_native_messages(sender,kind,sent DESC);
CREATE TABLE IF NOT EXISTS of_native_chat_contacts (
    owner_uid bigint NOT NULL REFERENCES of_native_players(uid) ON DELETE CASCADE,
    peer_uid bigint NOT NULL REFERENCES of_native_players(uid) ON DELETE CASCADE,
    latest bigint NOT NULL, seen bigint NOT NULL,
    PRIMARY KEY(owner_uid,peer_uid)
);
CREATE INDEX IF NOT EXISTS of_native_chat_contacts_recent ON of_native_chat_contacts(owner_uid,latest DESC);
