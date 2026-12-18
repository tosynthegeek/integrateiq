-- Additive setup for both existing and newly initialized local accounting volumes.
BEGIN;
CREATE TABLE IF NOT EXISTS accounting.customers (
    organization_id uuid NOT NULL,
    partition varchar(64) NOT NULL,
    customer_id varchar(64) NOT NULL,
    updated_at bigint NOT NULL CHECK (updated_at >= 0),
    name varchar(120) NOT NULL,
    PRIMARY KEY (organization_id, partition, customer_id)
);
CREATE INDEX IF NOT EXISTS customers_by_change
    ON accounting.customers (organization_id, partition, updated_at, customer_id COLLATE "C");
CREATE TABLE IF NOT EXISTS accounting.shipments (
    organization_id uuid NOT NULL,
    order_id varchar(64) NOT NULL,
    customer_name varchar(120) NOT NULL,
    erp_reference varchar(64) NOT NULL,
    ledger_reference uuid NOT NULL,
    PRIMARY KEY (organization_id, order_id)
);
ALTER TABLE accounting.customers ENABLE ROW LEVEL SECURITY;
ALTER TABLE accounting.shipments ENABLE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS tenant_rows ON accounting.customers;
CREATE POLICY tenant_rows ON accounting.customers TO ledger_writer
    USING (organization_id = nullif(current_setting('integrateiq.tenant', true), '')::uuid);
DROP POLICY IF EXISTS tenant_rows ON accounting.shipments;
CREATE POLICY tenant_rows ON accounting.shipments TO ledger_writer
    USING (organization_id = nullif(current_setting('integrateiq.tenant', true), '')::uuid);
GRANT SELECT, INSERT ON accounting.customers, accounting.shipments TO ledger_writer;
GRANT UPDATE (updated_at, name) ON accounting.customers TO ledger_writer;
COMMIT;
