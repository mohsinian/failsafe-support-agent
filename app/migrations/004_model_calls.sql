-- One row per request to a language model: what it cost and how long it took.
-- It holds no message text, answer or phone number.

CREATE TABLE llm_calls (
    id            bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    at            timestamptz NOT NULL DEFAULT now(),
    tenant        text NOT NULL,
    event_id      text NOT NULL,
    provider      text NOT NULL,
    model         text NOT NULL,
    input_tokens  integer NOT NULL,
    output_tokens integer NOT NULL,
    cost_usd      numeric(14, 8) NOT NULL,
    latency_ms    integer NOT NULL,
    result        text NOT NULL  -- "ok", or why the answer was not used
);
CREATE INDEX llm_calls_by_time ON llm_calls (at);

ALTER TABLE llm_calls ENABLE ROW LEVEL SECURITY;
ALTER TABLE llm_calls FORCE ROW LEVEL SECURITY;

-- Handling a message may add rows for its own brand and read nothing. The daily
-- budget is added up by the operations role.
CREATE POLICY customer_writes_model_calls ON llm_calls FOR INSERT TO agent_customer
    WITH CHECK (tenant = current_setting('app.tenant', true));
CREATE POLICY ops_reads_model_calls ON llm_calls FOR SELECT TO agent_ops USING (true);

GRANT INSERT ON llm_calls TO agent_customer;
GRANT SELECT ON llm_calls TO agent_ops;
