-- Run in a dedicated, migrated database as its owner after creating the login.
GRANT USAGE ON SCHEMA public TO podcast_runtime;
GRANT SELECT ON alembic_version TO podcast_runtime;
GRANT SELECT, INSERT ON transcripts, summaries TO podcast_runtime;
GRANT SELECT, INSERT, UPDATE(title, show) ON episodes TO podcast_runtime;
GRANT SELECT, INSERT, UPDATE(manifest, objects, projection) ON publications TO podcast_runtime;
