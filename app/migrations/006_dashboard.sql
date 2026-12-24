-- When a message was answered, for the dashboard's answer times.
ALTER TABLE events ADD COLUMN finished_at timestamptz;
GRANT UPDATE (finished_at) ON events TO agent_customer;
