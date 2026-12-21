# Private deployment and recovery

**Release status — blocked.** C5 has a local rehearsal. No managed provider, region, operator, price, retention agreement, actual subscriber data or external transfer is approved. The [publication workflow](PUBLICATION.md) remains opt-in. Offline recording, transcription, reading and export require no service.

## External AI Gateway

[ADR-003](AI_GATEWAY.md) uses an independently operated Gateway. The [local CLIProxyAPI project](../README.md#local-cliproxyapi) runs separately from the PostgreSQL-only development stack. Its container has outbound network access, access to its own client key and write access to its own OAuth state. The loopback publish limits host exposure. Do not attach untrusted containers to the project network. A local login does not establish upstream billing or retention policy. The local backend holds the Gateway credential. Neither the browser nor the read-only publication service needs it.

Before a G6 test or [supervised workspace request](../README.md#use-cliproxyapi-for-summaries), record the approved endpoint, version, model alias, actual upstream, account permissions, retention, logging, cost policy and allowed egress privately. Verify TLS for remote access. Check the route for automatic retries, credential rotation and fallback to other models or paid services. A single client request can cause several upstream calls. Stop if routing or billing is uncertain. Recheck after any route change.

For the local route, keep port 8317 on trusted loopback. The operator must check the native Compose policy and single account manually. Protect config.yaml, auth/ and the backend .env from other users. The client verifies its settings and the reported model. It cannot attest the listening process, changes to the account or upstream billing. Stop all clients before changing deployments, accounts or keys. Rotate the client key on account replacement and restart clients after verification. Protect inherited environment variables and never expose credentials to a browser.

A successful storage drill grants no inference permission. To withdraw Gateway access, disable the route, revoke its credential and reconcile unresolved requests before any further send.

## Release decisions

Record these in a private operations register. Keep credentials and private endpoints out of Git.

| Decision | Evidence needed before opening access |
|---|---|
| Operator and owner | Named primary and backup operator, on-call procedure and account recovery test |
| Destination | Approved private HTTPS origin, region, data residency and test owner UUID. Authorize the exact synthetic dataset first |
| Data stores | Managed PostgreSQL 17 with verified certificate chain, private routing and point-in-time recovery. A dedicated encrypted persistent filesystem for the current private object adapter, with versioned snapshots. A provider-native object API requires a separately tested adapter |
| Costs | Provider quotes in one currency, tax treatment, monthly ceiling, warning threshold and a tested publishing stop. Leave withdrawals available at the ceiling |
| Recovery | Owner-approved data loss and recovery time targets, snapshot frequency, retention, withdrawal deletion deadline and named person responsible for replaying withdrawals |
| Access | Separate migration and application roles, expiring writer and reader tokens, revocation process, a physical phone and desktop on the private network |

### Cost worksheet

Use decimal GB. Count physical publication copies, including re-published versions. Measure retained bytes before and after cleanup. Include the managed database minimum, indexes, backups, compute, network and private endpoint charges.

| Monthly component | Calculation |
|---|---|
| Fixed | API host + managed database baseline + private endpoint |
| Active data | billed database GB × rate + provisioned object volume GB × rate |
| Backups | billable snapshot GB × rate + database recovery retention charge |
| Traffic | monthly reads × mean response GB × egress rate + write and read operation fees |

For a planning scenario, 100 new episodes each month × 2 retained publications × 0.005 GB per publication × 12 months gives 12 GB of objects. At 2,000 full reads per month, delivery is about 10 GB per month. These are hypothetical workload inputs. Measure a representative set of consented episodes before selecting a plan.

Using [Amazon Lightsail public pricing](https://aws.amazon.com/lightsail/pricing/) as a cost reference only, the USD 12 Linux bundle plus USD 30 encrypted standard database, 20 GB additional block storage at USD 0.10/GB and 24 GB of billable snapshots at USD 0.05/GB total **USD 45.20/month** before tax. This assumes no traffic overage. Excludes private networking, independent backups, monitoring, redundancy and any additional recovery charges. The server price includes a public IPv4 address. Keep ingress private. This is neither a provider selection nor proof of regional PostgreSQL version, role, routing or recovery compatibility. Verify each requirement and reprice for the approved region. No cloud spend has been authorized.

## Provisioning checklist

1. Use a dedicated private database. As a migration owner, run Alembic from the checkout with an explicit SQLAlchemy PostgreSQL connection as shown by [the migration environment](../apps/backend/migrations/env.py). Take a matching backup first. Do not use the development socket migration for a hosted database. Verify `0002_publications`.
2. Create the dedicated login `podcast_runtime` with no administrative privileges, schema ownership or migration membership. Apply [runtime grants](../infrastructure/runtime-grants.sql) in that database after migration. Test denied migration changes and no delete or truncate permissions. Keep the migration credential off the API host.
3. Run the service as an unprivileged, dedicated OS account. Provision a private 0700 object directory outside the web assets, workspace and vault. Use a protected read-only CA bundle and build the reader following the [reader instructions](PUBLICATION.md#read-only-library). Restrict writes to the object volume. Keep credentials in a secret manager and mount a 0600 JSON file outside the checkout. Supply no ambient PG variables.
4. Use the [settings model](../apps/backend/autopodcast/storage/service.py) for the config. Required fields are `origin` (HTTPS origin without port or path), `host` (database hostname), `database`, `user`, `password`, absolute `ca`, `objects` and `reader` paths and `grants`. Database `port` defaults to 5432. Each grants key is the lowercase SHA-256 hex digest of a unique random base64url token issued from at least 32 bytes of randomness. Its value has `owner` (32 lowercase UUID hex digits), `role` (`publisher` or `reader`) and `expires` (UTC Unix seconds). Distribute raw credentials separately over approved channels. Rotate by replacing the config and restarting. Remove a grant and restart to revoke it.
5. After approval and isolated reconciliation, run the service behind a private TLS proxy on the same host. It binds loopback on port 8080. Require verified TLS at the client, restrict incoming hosts and network access, disable request/query/body logging, bound requests to 28 MiB and enforce rate and resource limits. Check that the API host can reach only the approved database and required infrastructure. Avoid exposing the app directly to other local users.
6. Verify anonymous, wrong-owner, expired and wrong-role denials, test certificate mismatch and rotation, and confirm that object paths cannot be retrieved directly. Publish only the approved synthetic versions. Disconnect the publishing computer. Check login, search, pagination, version changes, citation navigation and summary-only limits on both devices. Reconnect and withdraw, verify denial and record cleanup evidence.

The following commands describe the intended service account workflow after approval. Use the checked-out release and locked services group. Keep a separate restore config pointing only at an isolated recovery database and copied objects.

```sh
nix develop .#services
uv sync --locked --group services
uv run --locked --offline --group services python -m autopodcast.storage.service /run/secrets/restore.json --audit
uv run --locked --offline --group services python -m autopodcast.storage.service /run/secrets/service.json
```

## Backup, restore and rollback

- Freeze publishing and object cleanup. Capture a consistent database backup and matching immutable objects, object hash inventory, schema revision, latest operation IDs, snapshot time and count of visible versions. Keep independent encrypted backups of the private journal and subsequent withdrawal requests and receipts. Verify completeness before unfreezing. Never store the only revocation history in the database snapshot being restored.
- Restore to a clean private database and new object directory. Keep reader and publisher routes disabled. Reapply the restricted role. Verify the backup inventory against an independent trusted copy. Replay subsequent withdrawals in order and confirm matching receipts. For a missing predecessor or incomplete ledger, keep access closed and reconcile against the authoritative log. Replay or quarantine later publications only after checking their exact authorization.
- Run `--audit` against this isolated copy. It verifies visible manifests, raw object hashes and available citations and compares summary projections. Compare counts and identities against the inventory adjusted for revocations. If only derived projections differ, take a checkpoint and run the same command with `--rebuild-projections` instead of `--audit`. Verify again. Missing or damaged originals require a known-good object backup. Keep cleanup off until retention, withdrawal and access checks pass.
- Record elapsed time to verified reads, missing authorized versions and the newest recovered timestamp. Compare against approved targets. Recheck reader isolation and expired credentials. Permit cutover only after operator review. If a restore or deployment fails, close access, stop publication, retain withdrawal requests, preserve the last verified snapshot and continue offline. Do not downgrade a populated catalog or discard the journal.

## Reproduce the isolated drill

```sh
nix develop .#services
uv sync --locked --group services
uv run --locked --offline --group services pytest --force-enable-socket -m services -s tests/integration/test_service_recovery.py
```

The [drill](../tests/integration/test_service_recovery.py) creates a disposable PostgreSQL cluster with loopback TLS and a temporary certificate, restricted runtime login and separate database for restore. It snapshots two synthetic publications, withdraws one after backup, restores and verifies four copied objects, replays the withdrawal, repairs a missing projection and checks denial after corruption. Timing starts at restore and ends at verified reads. It excludes infrastructure provisioning and operator response. The test has no real cloud data, paid calls or external destination.
