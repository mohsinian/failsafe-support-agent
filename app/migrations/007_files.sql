-- Which messages carried a voice recording or a photo, so that one sender's
-- files can be limited (app/pipeline.py). The index holds only those messages.
ALTER TABLE events ADD COLUMN has_file boolean NOT NULL DEFAULT false;
CREATE INDEX events_files_by_sender ON events (tenant, phone, received_at) WHERE has_file;
