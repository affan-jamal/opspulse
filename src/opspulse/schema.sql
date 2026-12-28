-- provider: the partner's system. OpsPulse only sees it through the API.
-- ops:      OpsPulse's own copy.
-- shortcut: creates what is missing and never alters a table. Move to Alembic before a deployed
-- database has to change without being rebuilt.
CREATE SCHEMA IF NOT EXISTS provider;
CREATE SCHEMA IF NOT EXISTS ops;

CREATE TABLE IF NOT EXISTS provider.orders (
    order_id                 text PRIMARY KEY,
    customer_id              text NOT NULL,
    purchase_at              timestamp NOT NULL,
    approved_at              timestamp,
    delivered_to_carrier_at  timestamp,
    delivered_to_customer_at timestamp,
    estimated_delivery_at    timestamp NOT NULL
);

-- What an order looked like from `at` until `next_at`.
CREATE TABLE IF NOT EXISTS provider.order_versions (
    order_id text NOT NULL REFERENCES provider.orders,
    at       timestamp NOT NULL,
    next_at  timestamp,
    status   text NOT NULL,
    PRIMARY KEY (at, order_id)
);

CREATE TABLE IF NOT EXISTS provider.order_items (
    order_id      text NOT NULL REFERENCES provider.orders,
    item_no       int NOT NULL,
    product_id    text NOT NULL,
    seller_id     text NOT NULL,
    price         numeric(10, 2) NOT NULL,
    freight_value numeric(10, 2) NOT NULL,
    PRIMARY KEY (order_id, item_no)
);

CREATE TABLE IF NOT EXISTS provider.payments (
    order_id      text NOT NULL REFERENCES provider.orders,
    payment_no    int NOT NULL,
    payment_type  text NOT NULL,
    installments  int NOT NULL,
    payment_value numeric(10, 2) NOT NULL,
    PRIMARY KEY (order_id, payment_no)
);

-- The partner's "now". One row, moved forward to let orders progress.
CREATE TABLE IF NOT EXISTS provider.clock (
    only_row bool PRIMARY KEY DEFAULT true CHECK (only_row),
    now_at   timestamp NOT NULL
);

-- What happens to an order without its date changing, so that no bookmark can notice it.
CREATE TABLE IF NOT EXISTS provider.trouble (
    order_id text PRIMARY KEY REFERENCES provider.orders,
    kind     text NOT NULL CHECK (kind IN ('deleted', 'corrected', 'broken'))
);
CREATE INDEX IF NOT EXISTS orders_purchase_at ON provider.orders (purchase_at);
CREATE INDEX IF NOT EXISTS order_versions_order_id ON provider.order_versions (order_id);

-- What the partner has to say at its present time.
CREATE OR REPLACE VIEW provider.current_orders AS
SELECT v.order_id, o.customer_id, v.status, o.purchase_at,  -- v, so that pages can use its index
       CASE WHEN o.approved_at <= v.at THEN o.approved_at END AS approved_at,
       CASE WHEN o.delivered_to_carrier_at <= v.at THEN o.delivered_to_carrier_at END AS delivered_to_carrier_at,
       CASE WHEN o.delivered_to_customer_at <= v.at THEN o.delivered_to_customer_at END AS delivered_to_customer_at,
       o.estimated_delivery_at, v.at AS updated_at
FROM provider.order_versions v
JOIN provider.orders o USING (order_id)
CROSS JOIN provider.clock c
WHERE v.at <= c.now_at AND (v.next_at IS NULL OR v.next_at > c.now_at)
  AND NOT EXISTS (SELECT FROM provider.trouble t WHERE t.order_id = o.order_id AND t.kind = 'deleted');

CREATE OR REPLACE VIEW provider.current_items AS
SELECT i.order_id, i.item_no, i.product_id, i.seller_id,
       CASE t.kind WHEN 'broken' THEN -i.price ELSE i.price END AS price,
       CASE t.kind WHEN 'corrected' THEN i.freight_value + 1 ELSE i.freight_value END AS freight_value
FROM provider.order_items i
LEFT JOIN provider.trouble t USING (order_id);

CREATE TABLE IF NOT EXISTS ops.orders (
    order_id                 text PRIMARY KEY,
    customer_id              text NOT NULL,
    status                   text NOT NULL,
    purchase_at              timestamp NOT NULL,
    approved_at              timestamp,
    delivered_to_carrier_at  timestamp,
    delivered_to_customer_at timestamp,
    estimated_delivery_at    timestamp NOT NULL,
    updated_at               timestamp NOT NULL
);

CREATE TABLE IF NOT EXISTS ops.order_items (
    order_id      text NOT NULL REFERENCES ops.orders,
    item_no       int NOT NULL,
    product_id    text NOT NULL,
    seller_id     text NOT NULL,
    price         numeric(10, 2) NOT NULL CHECK (price >= 0),
    freight_value numeric(10, 2) NOT NULL CHECK (freight_value >= 0),
    PRIMARY KEY (order_id, item_no)
);

CREATE TABLE IF NOT EXISTS ops.payments (
    order_id      text NOT NULL REFERENCES ops.orders,
    payment_no    int NOT NULL,
    payment_type  text NOT NULL,
    installments  int NOT NULL,
    payment_value numeric(10, 2) NOT NULL CHECK (payment_value >= 0),
    PRIMARY KEY (order_id, payment_no)
);

CREATE INDEX IF NOT EXISTS orders_purchase_at ON ops.orders (purchase_at);

-- Orders that break a rule of the tables above, as they came. They wait here until the partner
-- sends them right, and the rest goes on.
CREATE TABLE IF NOT EXISTS ops.set_aside (
    order_id text PRIMARY KEY,
    since    timestamptz NOT NULL DEFAULT now(),
    reason   text NOT NULL,
    payload  jsonb NOT NULL
);

-- How far the copy has got. The bookmark belongs to the partner: it is stored, never read.
CREATE TABLE IF NOT EXISTS ops.sync_state (
    only_row bool PRIMARY KEY DEFAULT true CHECK (only_row),
    bookmark text NOT NULL
);
-- The last change that a page has brought. Anything later is not missing, only still to come.
ALTER TABLE ops.sync_state ADD COLUMN IF NOT EXISTS read_up_to timestamp;
-- How far round the comparison has got. Empty means that the first month is next.
ALTER TABLE ops.sync_state ADD COLUMN IF NOT EXISTS compared_up_to date;

CREATE TABLE IF NOT EXISTS ops.sync_runs (
    run_id      bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    started_at  timestamptz NOT NULL DEFAULT now(),
    finished_at timestamptz,
    status      text NOT NULL DEFAULT 'running' CHECK (status IN ('running', 'done', 'failed', 'killed')),
    pages       int NOT NULL DEFAULT 0,
    orders      int NOT NULL DEFAULT 0,
    retries     int NOT NULL DEFAULT 0,
    error       text
);

-- Every comparison with the partner, and every order it put right.
CREATE TABLE IF NOT EXISTS ops.repairs (
    repair_id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    at        timestamptz NOT NULL DEFAULT now(),
    order_id  text NOT NULL,
    what      text NOT NULL CHECK (what IN ('added', 'removed', 'corrected'))
);

CREATE TABLE IF NOT EXISTS ops.audits (
    audit_id       bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    finished_at    timestamptz NOT NULL DEFAULT now(),
    days           int NOT NULL,
    days_different int NOT NULL
);
