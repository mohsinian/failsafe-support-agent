-- Paying refunds and approving them: who may approve, and what may change.

CREATE TABLE approvers (
    name       text PRIMARY KEY,
    token_hash text NOT NULL,  -- SHA-256 of a long random token
    brands     text[] NOT NULL,
    is_admin   boolean NOT NULL DEFAULT false  -- may publish policy versions
);

ALTER TABLE refunds
    ADD COLUMN decided_at timestamptz,
    ADD COLUMN note text;  -- the last problem, for whoever looks at it

ALTER TABLE approvers ENABLE ROW LEVEL SECURITY;
ALTER TABLE approvers FORCE ROW LEVEL SECURITY;
CREATE POLICY ops_reads_approvers ON approvers FOR SELECT TO agent_ops USING (true);
GRANT SELECT ON approvers TO agent_ops;

-- The operations role may move a refund along. It cannot change which order it
-- is for, the amount or the idempotency key.
CREATE POLICY ops_updates_refunds ON refunds FOR UPDATE TO agent_ops USING (true) WITH CHECK (true);
GRANT UPDATE (state, attempts, next_attempt_at, lease_until, provider_refund_id,
              decided_by, decided_at, note) ON refunds TO agent_ops;

-- The only moves a refund can make, whatever the code does. In particular a paid
-- or rejected refund can never be moved again.
CREATE FUNCTION check_refund_move() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF NEW.state = OLD.state OR (OLD.state, NEW.state) IN (
        ('pending_approval', 'approved'),
        ('pending_approval', 'rejected'),
        ('approved', 'sending'),
        ('sending', 'succeeded'),
        ('sending', 'needs_review'),
        ('needs_review', 'approved')
    ) THEN
        RETURN NEW;
    END IF;
    RAISE EXCEPTION 'refund % cannot go from % to %', OLD.id, OLD.state, NEW.state;
END $$;

CREATE TRIGGER refunds_only_allowed_moves BEFORE UPDATE ON refunds
    FOR EACH ROW EXECUTE FUNCTION check_refund_move();
