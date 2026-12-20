# Blanket Run deployment handoff

Blanket Run was developed and deployed on AWS during **17–20 December 2026**, with all work starting on 17 December. Samyak Chhajed managed AWS infrastructure and deployment. The frontend is hosted at [blanket-run.amplify.app](https://blanket-run.amplify.app). See [README.md](./README.md) for team responsibilities, tools, development milestones and commit/branch status.

This guide documents maintenance and subsequent deployment procedures. Coordinate account, region, state, plan, data access and rollback with the infrastructure owner before changing AWS resources. See [LOCATION_DEPLOYMENT.md](./LOCATION_DEPLOYMENT.md) for detailed location, Maps key and route procedures.

## Architecture and prerequisites

Static role dashboards are hosted on Amplify. The API Gateway HTTP API uses a Lambda JWT authorizer and Python API Lambda; DynamoDB stores users, lots, needs and claims. DynamoDB Streams invoke the realtime Lambda, which sends WebSocket refresh notifications using the connections table. SSM Parameter Store holds the JWT secret. Amazon Location Maps V2 supplies browser maps and Routes V2 supplies server-side road routes. Terraform defines the AWS resources; Amplify upload is manual.

Use Python 3.12, [uv](https://docs.astral.sh/uv/), Terraform >= 1.9, AWS CLI and an approved account/region with the necessary permissions. The default region is `ap-south-1`; confirm actual environment and configuration rather than substituting example endpoints. Protect Terraform state and plans, which can contain sensitive data. Do not commit credentials, populated frontend configuration, state or archives.

## Local checks and Lambda package

From the **repository root**:

```powershell
uv sync --locked
uv run --offline pytest -q
uv run --offline python scripts/test_auth_local.py
uv lock --check --offline
uv run --offline ruff check tests
uv run python scripts/build_lambda.py
```

The team-reported release baseline at integrated main commit `33edf45` is 220 passing offline tests plus passing local authentication checks; these were not rerun during this documentation update. The build exports locked production dependencies and creates `build/backend.zip` for Python 3.12 x86_64 Linux, then checks imports and Location V2 SDK models locally. Terraform uses this archive for both handlers; rebuild after backend or lockfile changes. A local build does not establish deployed runtime behavior. The build may need package-index access.

## Review and apply infrastructure

From the repository root:

```powershell
Set-Location terraform
terraform init
terraform fmt -check
terraform validate
terraform plan -out=release.tfplan
```

Review the account, workspace and plan, including table and stream changes, HTTP and WebSocket routes, Lambda artifact, JWT parameter, and least-privilege IAM. Confirm the claim route and ETA retry route use the existing HTTP authorizer. ETA persistence uses condition checks on users, lots and needs; the API also needs the configured regional Routes and Places permissions. Review unexpected changes to endpoints, CORS, secrets or data before proceeding.

**The following commands change AWS resources and local generated configuration. Run only after the owner approves the reviewed plan:**

```powershell
terraform apply release.tfplan
terraform output http_api_url
terraform output ws_api_url
terraform output table_names
Set-Location ..
```

Terraform writes the Git-ignored `frontend/js/config.js` with the resulting HTTP and WebSocket endpoints. Check these are the intended values. Protect and dispose of the plan through the owner's normal process. Do not use a destructive seed as an update or migration.

## Maps, frontend package and Amplify

Copy [map-config.example.js](./frontend/js/map-config.example.js) to the Git-ignored `frontend/js/map-config.js` and configure the approved region, style and restricted, expiring Maps-only browser key. It is visible to browsers, not an AWS access key or JWT secret. Restrict it to the appropriate Maps provider and approved referrers; do not grant Places or Routes access. MapLibre GL JS/CSS 5.6.1 loads from unpkg and attribution remains enabled. See [LOCATION_DEPLOYMENT.md](./LOCATION_DEPLOYMENT.md) for key rotation, endpoint and privacy checks.

With both generated configuration files present, run from the repository root:

```powershell
uv run python scripts/package_frontend.py
```

The allowlisted package is `build/frontend.zip`; the script refuses to overwrite an existing output. Supply `--output build/frontend-reviewed.zip` for a new path. Review ZIP contents and configuration before manually uploading it to the intended Amplify app. Coordinate the application origin with HTTP CORS and the Maps key's referrer restrictions; do not change working endpoints or origins without review.

## Data safeguards

**`backend/seed.py` clears all five application tables.** Use it only in a fresh, disposable environment with explicit authorization; never use it for deployment updates or migration of existing data. The optional [location mapping utility](./scripts/map_demo_locations.py) reads the target users table by default and changes records only with `--apply`; each mapping must be reviewed and authorized. A multi-entry apply is not atomic and may leave earlier updates in place after a failure. Live integration and race scripts can mutate data and belong only in an explicitly authorized isolated environment.

Organisation coordinates and the Pune fixture are optional and illustrative, not verified addresses. Existing records without location or ETA metadata remain usable. Duplicate entity IDs are not resolved automatically. Availability results omit exact pre-claim contacts and coordinates; active owned claims may expose their route endpoints, and the point directory can show other collection points' location and inventory. Review role-specific responses in live verification.

## Cart, trip and ETA operation

Batch need creation stores individual item/size needs with an optional `requestGroupId`; a bundle reservation creates individual claims with a `tripId`. Pickup and delivery are per claim. The shared identifier does not establish a single physical leg or shared pickup time, so estimates are independent and similar journeys can cause repeated route requests.

After pickup commits, the API makes a bounded best-effort route request and conditionally stores distance, duration and arrival per claim. Missing coordinates, routing failures or persistence conflicts do not reverse pickup. Only the receiving shelter can retry an eligible unavailable ETA through the protected claim-scoped endpoint; retries preserve pickup time and have a 60-second cooldown. Legacy claims without provenance and post-pickup reroutes are not eligible. Old estimates are suppressed when claim state, destination, version or relevant coordinates change. These estimates are not live GPS tracking.

## Live verification and troubleshooting

Use an approved isolated environment and controlled test data. Verify login and role ownership, multi-item carts and partial reservations, idempotent retry and expiry, per-claim pickup/ETA/retry, delivery, rejection, rerouting and physical return. Check WebSocket refresh, mobile layout, map fallback, tile attribution and restricted-key usage. Confirm configured routes, IAM, Lambda logs, quotas and the contents of both packages. Routing and Maps usage may incur charges.

For login or route errors, inspect the intended generated endpoints, JWT and role, deployed authorizer, claim state and Lambda logs. For missing map tiles, check CDN/WebGL availability, key expiry, region, referrer and Maps permissions. For missing ETA, check canonical coordinates, claim provenance, Routes permissions and cooldown; do not assume a successful pickup was rolled back.

## Rollback

Keep prior known-good frontend and Lambda artifacts and configuration. Coordinate rollback of the frontend, Lambda artifact, API routes, IAM and Terraform revision as one release; review the target state and plan first. Do not reset or delete tables. Optional location and ETA attributes need not be removed for older records; review any data reversal separately with the owner.
