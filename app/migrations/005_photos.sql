-- Photos of damaged items, and refunds that should not be approved without one.

CREATE TABLE photos (
    id         bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    tenant     text NOT NULL,
    order_id   text NOT NULL,
    event_id   text NOT NULL,
    picture    bytea NOT NULL,  -- a JPEG we made, without the original's hidden data
    sha256     text NOT NULL,   -- of the file the customer sent
    verdict    jsonb,           -- what a vision model reported; null if none could
    checked_by text,            -- that model
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (tenant, event_id),
    FOREIGN KEY (tenant, order_id) REFERENCES orders
);
CREATE INDEX photos_by_order ON photos (tenant, order_id);

ALTER TABLE photos ENABLE ROW LEVEL SECURITY;
ALTER TABLE photos FORCE ROW LEVEL SECURITY;

-- A customer may add a photo to their own order and count them, never read one
-- back. The lookups in `orders` are themselves limited to the current customer.
CREATE POLICY customer_adds_photos ON photos FOR INSERT TO agent_customer
    WITH CHECK (EXISTS (SELECT 1 FROM orders o
                        WHERE o.tenant = photos.tenant AND o.order_id = photos.order_id));
CREATE POLICY customer_counts_photos ON photos FOR SELECT TO agent_customer
    USING (EXISTS (SELECT 1 FROM orders o
                   WHERE o.tenant = photos.tenant AND o.order_id = photos.order_id));
CREATE POLICY ops_reads_photos ON photos FOR SELECT TO agent_ops USING (true);

GRANT SELECT (tenant, order_id) ON photos TO agent_customer;
GRANT INSERT (tenant, order_id, event_id, picture, sha256, verdict, checked_by) ON photos TO agent_customer;
GRANT SELECT ON photos TO agent_ops;

-- Set for a damaged item where the brand's policy asks for a photo.
ALTER TABLE refunds ADD COLUMN needs_photo boolean NOT NULL DEFAULT false;
GRANT INSERT (needs_photo) ON refunds TO agent_customer;
UPDATE refunds SET needs_photo = true
    WHERE state = 'pending_approval' AND reason LIKE '%photo needed%';
