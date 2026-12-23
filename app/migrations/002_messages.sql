-- Incoming messages, conversations, refund requests and handovers.

CREATE TABLE events (
    tenant      text NOT NULL,
    event_id    text NOT NULL,
    phone       text NOT NULL,
    seq         integer NOT NULL,
    sent_at     timestamptz NOT NULL,
    text        text NOT NULL,
    state       text NOT NULL DEFAULT 'processing' CHECK (state IN ('processing', 'done')),
    lease_until timestamptz NOT NULL,  -- after this, another delivery may take over
    response    jsonb,
    received_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant, event_id)
);

CREATE TABLE conversations (
    tenant   text NOT NULL,
    phone    text NOT NULL,
    last_seq integer NOT NULL DEFAULT 0,
    PRIMARY KEY (tenant, phone)
);

CREATE TABLE refunds (
    id                 bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    tenant             text NOT NULL,
    order_id           text NOT NULL,
    amount_bdt         integer NOT NULL CHECK (amount_bdt > 0),
    state              text NOT NULL CHECK (state IN
        ('pending_approval', 'approved', 'sending', 'succeeded', 'rejected', 'needs_review')),
    reason             text NOT NULL,
    idempotency_key    text NOT NULL UNIQUE,
    attempts           integer NOT NULL DEFAULT 0,
    next_attempt_at    timestamptz,
    lease_until        timestamptz,
    provider_refund_id text,
    decided_by         text,
    policy_version     integer,
    event_id           text NOT NULL,
    created_at         timestamptz NOT NULL DEFAULT now(),
    UNIQUE (tenant, order_id),  -- one refund per order, ever
    FOREIGN KEY (tenant, order_id) REFERENCES orders
);

CREATE TABLE handovers (
    id          bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    tenant      text NOT NULL,
    phone       text NOT NULL,
    event_id    text NOT NULL,
    reason      text NOT NULL,
    created_at  timestamptz NOT NULL DEFAULT now(),
    resolved_at timestamptz
);

ALTER TABLE events ENABLE ROW LEVEL SECURITY;
ALTER TABLE events FORCE ROW LEVEL SECURITY;
ALTER TABLE conversations ENABLE ROW LEVEL SECURITY;
ALTER TABLE conversations FORCE ROW LEVEL SECURITY;
ALTER TABLE refunds ENABLE ROW LEVEL SECURITY;
ALTER TABLE refunds FORCE ROW LEVEL SECURITY;
ALTER TABLE handovers ENABLE ROW LEVEL SECURITY;
ALTER TABLE handovers FORCE ROW LEVEL SECURITY;

CREATE POLICY customer_own_events ON events TO agent_customer
    USING (tenant = current_setting('app.tenant', true)
           AND phone = current_setting('app.phone', true));
CREATE POLICY customer_own_conversation ON conversations TO agent_customer
    USING (tenant = current_setting('app.tenant', true)
           AND phone = current_setting('app.phone', true));
CREATE POLICY customer_own_handovers ON handovers TO agent_customer
    USING (tenant = current_setting('app.tenant', true)
           AND phone = current_setting('app.phone', true));

-- A refund belongs to whoever owns its order. The lookups in `orders` below are
-- themselves limited by row-level security to the current customer.
CREATE POLICY customer_reads_refunds ON refunds FOR SELECT TO agent_customer
    USING (EXISTS (SELECT 1 FROM orders o
                   WHERE o.tenant = refunds.tenant AND o.order_id = refunds.order_id));

-- The customer path may only ask for the order's own total, and may only create
-- a refund that needs no approval after its own cancellation, for a prepaid
-- order of at most BDT 2,000. The code decides the same; the database insists.
CREATE POLICY customer_requests_refunds ON refunds FOR INSERT TO agent_customer
    WITH CHECK (EXISTS (
        SELECT 1 FROM orders o
        WHERE o.tenant = refunds.tenant AND o.order_id = refunds.order_id
          AND o.total_bdt = refunds.amount_bdt
          AND (refunds.state = 'pending_approval'
               OR (refunds.state = 'approved'
                   AND o.cancelled_by_event IS NOT NULL
                   AND o.payment IN ('bKash', 'card')
                   AND o.total_bdt <= 2000
                   AND NOT ('total_sign_corrected' = ANY (o.review_reasons))))));

CREATE POLICY ops_events ON events FOR SELECT TO agent_ops USING (true);
CREATE POLICY ops_conversations ON conversations FOR SELECT TO agent_ops USING (true);
CREATE POLICY ops_refunds ON refunds FOR SELECT TO agent_ops USING (true);
CREATE POLICY ops_handovers ON handovers FOR SELECT TO agent_ops USING (true);

GRANT SELECT, INSERT ON events, conversations TO agent_customer;
GRANT UPDATE (state, lease_until, response) ON events TO agent_customer;
GRANT UPDATE (last_seq) ON conversations TO agent_customer;
GRANT SELECT ON refunds TO agent_customer;
GRANT INSERT (tenant, order_id, amount_bdt, state, reason, idempotency_key, policy_version, event_id)
    ON refunds TO agent_customer;
GRANT INSERT ON handovers TO agent_customer;
GRANT SELECT ON events, conversations, refunds, handovers TO agent_ops;

-- Rules the replies now need. A new database gets them from the seeds (which run
-- after migrations); this brings a database seeded earlier up to date.
UPDATE policy_versions SET rules = rules || '{"damaged_items_need_photo": true}'
    WHERE tenant = 'aurora' AND created_by = 'seed';
UPDATE policy_versions
    SET rules = rules || '{"never_state_warranty_duration": true, "suggest_return_after_shipping": true}'
    WHERE tenant = 'bytekart' AND created_by = 'seed';
