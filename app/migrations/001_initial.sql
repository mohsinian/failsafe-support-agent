-- Two roles for the running app. Neither owns a table or may bypass row-level
-- security. Roles are shared by every database on a server, so "already there"
-- is not an error. Their passwords are set by app/setup_db.py.
DO $$ BEGIN CREATE ROLE agent_customer LOGIN;
EXCEPTION WHEN duplicate_object OR unique_violation THEN NULL; END $$;

DO $$ BEGIN CREATE ROLE agent_ops LOGIN;
EXCEPTION WHEN duplicate_object OR unique_violation THEN NULL; END $$;

CREATE TABLE orders (
    tenant             text NOT NULL,
    order_id           text NOT NULL,  -- unique only within a brand
    phone              text NOT NULL,  -- +8801XXXXXXXXX
    item               text,
    qty                integer,
    total_bdt          integer,        -- whole taka
    order_date         date,
    status             text,
    payment            text,
    review_reasons     text[] NOT NULL DEFAULT '{}',
    address            text,
    cancelled_by_event text,
    PRIMARY KEY (tenant, order_id)
);
CREATE INDEX orders_by_customer ON orders (tenant, phone);

CREATE TABLE policy_versions (
    tenant         text NOT NULL,
    version        integer NOT NULL,
    effective_from date NOT NULL,
    text           text NOT NULL,    -- what the model reads
    rules          jsonb NOT NULL,   -- what the code obeys
    created_by     text NOT NULL,
    created_at     timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant, version)
);

CREATE TABLE audit_log (
    id             bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    at             timestamptz NOT NULL DEFAULT now(),
    tenant         text NOT NULL,
    event_id       text,
    refund_id      bigint,
    actor          text NOT NULL,
    action         text NOT NULL,
    inputs         jsonb NOT NULL DEFAULT '{}',
    outcome        text NOT NULL,
    policy_version integer
);

-- Row-level security. FORCE applies it to the table owner as well.
ALTER TABLE orders ENABLE ROW LEVEL SECURITY;
ALTER TABLE orders FORCE ROW LEVEL SECURITY;
ALTER TABLE policy_versions ENABLE ROW LEVEL SECURITY;
ALTER TABLE policy_versions FORCE ROW LEVEL SECURITY;
ALTER TABLE audit_log ENABLE ROW LEVEL SECURITY;
ALTER TABLE audit_log FORCE ROW LEVEL SECURITY;

-- The customer role sees one customer of one brand: the one named by the two
-- settings, which the app sets for the length of a transaction. With neither
-- set, the comparisons are never true and no row is visible.
CREATE POLICY customer_own_orders ON orders TO agent_customer
    USING (tenant = current_setting('app.tenant', true)
           AND phone = current_setting('app.phone', true));
CREATE POLICY customer_brand_policy ON policy_versions FOR SELECT TO agent_customer
    USING (tenant = current_setting('app.tenant', true));
CREATE POLICY customer_writes_audit ON audit_log FOR INSERT TO agent_customer
    WITH CHECK (tenant = current_setting('app.tenant', true));

-- The operations role (approvals, workers, admin) works across brands. Which
-- brands a person may see is checked in code.
CREATE POLICY ops_orders ON orders TO agent_ops USING (true);
CREATE POLICY ops_policies ON policy_versions TO agent_ops USING (true) WITH CHECK (true);
CREATE POLICY ops_reads_audit ON audit_log FOR SELECT TO agent_ops USING (true);
CREATE POLICY ops_writes_audit ON audit_log FOR INSERT TO agent_ops WITH CHECK (true);

-- Grants: only what each role needs. The customer role cannot change an amount
-- or an owner, and nobody can change or delete an audit record or a policy.
GRANT SELECT ON orders TO agent_customer, agent_ops;
GRANT UPDATE (status, address, cancelled_by_event) ON orders TO agent_customer;
GRANT SELECT ON policy_versions TO agent_customer;
GRANT SELECT, INSERT ON policy_versions TO agent_ops;
GRANT INSERT ON audit_log TO agent_customer;
GRANT SELECT, INSERT ON audit_log TO agent_ops;
