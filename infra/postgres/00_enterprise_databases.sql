-- Idempotent: safe during initdb and when explicitly re-run on an existing volume.
-- The entrypoint runs this as POSTGRES_USER, which owns both databases.
SELECT format('CREATE DATABASE %I OWNER %I', 'keycloak', current_user)
WHERE NOT EXISTS (SELECT 1 FROM pg_database WHERE datname = 'keycloak')
\gexec

SELECT format('CREATE DATABASE %I OWNER %I', 'langfuse', current_user)
WHERE NOT EXISTS (SELECT 1 FROM pg_database WHERE datname = 'langfuse')
\gexec
