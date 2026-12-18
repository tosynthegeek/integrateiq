-- Synthetic data and a restricted application login on the local Docker network.
IF DB_ID('reporting') IS NULL CREATE DATABASE reporting;
GO
IF SUSER_ID('report_writer') IS NULL
    CREATE LOGIN report_writer WITH PASSWORD = 'Local!Reports2026';
GO
USE reporting;
GO
IF USER_ID('report_writer') IS NULL CREATE USER report_writer FOR LOGIN report_writer;
IF OBJECT_ID('dbo.customers', 'U') IS NULL
    CREATE TABLE dbo.customers (
        organization_id uniqueidentifier NOT NULL,
        partition_id varchar(64) COLLATE Latin1_General_100_BIN2 NOT NULL,
        customer_id varchar(64) COLLATE Latin1_General_100_BIN2 NOT NULL,
        updated_at bigint NOT NULL CHECK (updated_at >= 0),
        name nvarchar(240) NOT NULL,
        PRIMARY KEY (organization_id, partition_id, customer_id)
    );
GO
IF OBJECT_ID('dbo.for_tenant') IS NULL
    EXEC('CREATE FUNCTION dbo.for_tenant(@id uniqueidentifier)
          RETURNS TABLE WITH SCHEMABINDING AS RETURN
          SELECT 1 AS allowed WHERE @id =
              TRY_CONVERT(uniqueidentifier, SESSION_CONTEXT(N''organization_id''))');
GO
IF NOT EXISTS (SELECT 1 FROM sys.security_policies WHERE name = 'tenant_policy')
    CREATE SECURITY POLICY dbo.tenant_policy
        ADD FILTER PREDICATE dbo.for_tenant(organization_id) ON dbo.customers,
        ADD BLOCK PREDICATE dbo.for_tenant(organization_id) ON dbo.customers AFTER INSERT,
        ADD BLOCK PREDICATE dbo.for_tenant(organization_id) ON dbo.customers AFTER UPDATE
        WITH (STATE = ON);
GO
GRANT SELECT, INSERT ON dbo.customers TO report_writer;
GRANT UPDATE ON dbo.customers (updated_at, name) TO report_writer;
GO
