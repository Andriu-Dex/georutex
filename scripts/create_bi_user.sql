-- Read-only PostgreSQL role for Power BI (Alternative B).
-- Grants access only to the views in schema "bi"; Odoo tables stay private.
-- Idempotent. Run inside the PostgreSQL container as the database owner:
--   docker exec -i -e BI_DB_PASSWORD="..." georutex-postgres sh -c \
--     'psql -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB" -v pw="$BI_DB_PASSWORD"' \
--     < scripts/create_bi_user.sql

SELECT format('CREATE ROLE georutex_bi LOGIN PASSWORD %L', :'pw')
WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'georutex_bi')
\gexec

ALTER ROLE georutex_bi WITH LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE PASSWORD :'pw';
ALTER ROLE georutex_bi SET default_transaction_read_only = on;
ALTER ROLE georutex_bi SET statement_timeout = '60s';

SELECT format('GRANT CONNECT ON DATABASE %I TO georutex_bi', current_database())
\gexec

REVOKE ALL ON SCHEMA public FROM georutex_bi;
CREATE SCHEMA IF NOT EXISTS bi;
GRANT USAGE ON SCHEMA bi TO georutex_bi;
GRANT SELECT ON ALL TABLES IN SCHEMA bi TO georutex_bi;
-- Odoo recreates the views on every module update; keep them readable.
ALTER DEFAULT PRIVILEGES IN SCHEMA bi GRANT SELECT ON TABLES TO georutex_bi;
