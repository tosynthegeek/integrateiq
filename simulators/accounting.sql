-- Local external accounting system. The integration role cannot modify existing entries.
CREATE ROLE ledger_writer LOGIN PASSWORD 'ledger-local-only';
REVOKE ALL ON DATABASE accounting FROM PUBLIC;
GRANT CONNECT ON DATABASE accounting TO ledger_writer;
CREATE SCHEMA accounting;
CREATE TABLE accounting.order_ledger (
    organization_id uuid NOT NULL,
    order_id varchar(64) NOT NULL CHECK (order_id ~ '^[A-Za-z0-9_-]+$'),
    payment_id varchar(128) NOT NULL CHECK (payment_id ~ '^[A-Za-z0-9_-]+$'),
    amount_minor bigint NOT NULL CHECK (amount_minor BETWEEN 0 AND 999999999999999999),
    currency varchar(3) NOT NULL CHECK (currency = 'USD'),
    erp_reference varchar(64) NOT NULL CHECK (erp_reference ~ '^[A-Za-z0-9_-]+$'),
    operation_key uuid NOT NULL,
    reference uuid NOT NULL DEFAULT gen_random_uuid(),
    PRIMARY KEY (organization_id, order_id),
    UNIQUE (organization_id, operation_key),
    UNIQUE (reference)
);
ALTER TABLE accounting.order_ledger ENABLE ROW LEVEL SECURITY;
CREATE POLICY tenant_rows ON accounting.order_ledger TO ledger_writer
    USING (organization_id = nullif(current_setting('integrateiq.tenant', true), '')::uuid);
GRANT USAGE ON SCHEMA accounting TO ledger_writer;
GRANT SELECT, INSERT (organization_id, order_id, payment_id, amount_minor, currency,
                      erp_reference, operation_key)
    ON accounting.order_ledger TO ledger_writer;
