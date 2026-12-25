-- Every message from one number is counted now, not only those with a file.
DROP INDEX events_files_by_sender;
CREATE INDEX events_by_sender ON events (tenant, phone, received_at);
