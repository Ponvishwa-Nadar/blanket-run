# Blanket Run — AWS Deployment Guide

## Dashboard map deployment checklist

MapLibre GL JS and CSS are pinned to 5.6.1 and loaded from unpkg. The shared map
module uses the Maps V2 Standard style descriptor in the configured region. It adds
the browser key only to HTTPS requests for that exact regional Maps host and its
`/v2/` paths, including style, tiles, glyphs and sprites. Provider attribution is
left enabled. The Maps-only key is browser-visible and must be restricted and expiring;
it is not an AWS access key or a signing secret.

For the frontend package, copy `frontend/js/map-config.example.js` to the Git-ignored
`frontend/js/map-config.js` and fill in `region`, `style` and the restricted key.
Keep the current Terraform-generated HTTP and WebSocket entries in `config.js`.
Manually verify the deployment package contains both files; do not commit the key.

In an isolated environment, verify approved production and local referrers, tile and
attribution rendering, key rotation/expiry, and a selected owned claim with both
locations. Check road distance and ETA against the route response; after rerouting,
select again and confirm the old line is gone. Confirm terminal claims show no route,
coordinator maps show only their own location, and sign-in, inventory and claims
work with map configuration removed. Inspect mobile layout and keyboard controls.
Do not conduct these live checks against shared data without authorization.

## Location V2 deployment handoff

Build first from `aws/` with `uv run python scripts/build_lambda.py`. It exports the
locked production dependencies and installs Python 3.12 x86_64 Linux wheels into an
isolated temporary staging directory, then writes `build/backend.zip`. Terraform reads
and hashes this archive for both handlers; rebuild after backend or lockfile changes.
The configured Lambda architecture is x86_64. The archive excludes development
dependencies and is ignored by Git. Check the package in an isolated Lambda before
deployment; local packaging is not a deployed-runtime test.

The API execution role requires `geo-places:Geocode` and
`geo-routes:CalculateRoutes` on their respective regional `provider/default` ARNs.
AWS's Places authorization reference lists Geocode as the action for the operation;
stored results additionally require `IntendedUse=Storage` in the request. The future
geocoding helper returns a candidate requiring human review and does not write it.

For the later frontend, manually provision an expiring Maps-only API key restricted
to `geo-maps:GetTile`, the regional Maps provider resource, and
the approved deployed and local referrers. Do not grant Places or Routes access.
Provide its value through the frontend deployment process, not committed source;
rotate by issuing a replacement before expiry, updating the static deployment, then
retiring the old key. Review actual origins and request usage. Terraform currently
generates only the existing HTTP and WebSocket values in `frontend/js/config.js`;
this phase does not modify that workflow or insert a key.

`GET /claims/{id}/route` is an on-demand fixed pickup-to-current-shelter car route
for the owning volunteer, not live tracking. It returns 409 for missing coordinates,
ineligible or changed claims and 503 on routing failure. The existing address interface
remains the fallback. Each request incurs Routes usage; stored geocoding and map tiles
incur separate charges. Monitor quotas, request volume and key usage.

Before a coordinated rollout, test IAM, route geometry, errors, expiry and reroutes
in an isolated AWS environment, and verify the packaged handlers on Python 3.12 x86_64.
For rollback, redeploy the previous Lambda artifact and Terraform revision together;
coordinate API route and permission removal with the frontend release. Do not run
live tests or migrations against shared data without authorization.

## Optional illustrative locations

User records for point and shelter roles may have an `organisationLocation` map
containing `area`, numeric `latitude`, numeric `longitude` and `source`; `address`
may be present if independently supplied. The Pune fixture contains no verified
street addresses or affiliations. Existing identities and address fields remain valid.

`GET /available` returns a nullable `straightLineKm`; `sort=distance` ranks known
distances first. It never returns exact coordinates or contact details. Owned active
claims can return exact pickup and destination coordinates; point and shelter views
receive their own coordinates only. Reroute distance measures original pickup to
candidate shelter, not a volunteer's current position. It is not a road distance.

Location-aware requests scan the users table with a narrow projection and pagination;
this is suitable for a small demo but grows in cost and latency with user count.
Duplicate organisation identities are deliberately unresolved.

For a future isolated environment, create a JSON object mapping fixture IDs to existing
entity IDs, such as `{"CP-1":"your-existing-point-id"}`. After reviewing the target,
run `uv run python scripts/map_demo_locations.py --mapping mapping.json --table TABLE --region REGION`
for a dry run. It reads the target table but does not write by default. Add `--apply`
only when authorized: updates are conditional on the existing identity, role and absence
of a location. A failure can leave earlier updates applied; review the target before retrying.
Never run the destructive seed script against shared data.

## Prerequisites
- AWS CLI configured (`aws configure`) with permissions for DynamoDB, Lambda, API Gateway, IAM, SSM, and Amplify
- Terraform `>= 1.9`
- Python `3.12` + `uv` (for seeding and local tests)

---

## 1. Deploy Backend & Generate Frontend Config

Terraform provisions DynamoDB tables, SSM JWT secret, HTTP + WebSocket API Gateways, Lambdas, and writes `aws/frontend/js/config.js` with the live API/WS URLs. Run from the root directory.

```powershell
cd aws\terraform
terraform init
terraform fmt -check
terraform validate
terraform plan
terraform apply
```

> **Note:** `amplify.tf` and `amplify_url` were removed from Terraform so Amplify is managed manually.

---

## 2. Package `frontend/` for Amplify (Windows)

Windows `Compress-Archive` writes backslashes (`\`) into zip paths, which causes `/js/api.js` and `/js/config.js` to return **404** on Amplify (Linux). Use Python `zipfile` so all paths use forward slashes (`/`), and exclude `terraform.tfstate`:

```powershell
cd D:\Projects\aws-wemakedevs-hackathon\wemakedevs-winterhacks-project\aws
python -c "import pathlib, zipfile; root = pathlib.Path('frontend'); z = zipfile.ZipFile('frontend.zip', 'w', zipfile.ZIP_DEFLATED); [z.write(p, p.relative_to(root).as_posix()) for p in root.rglob('*') if p.is_file() and p.name != 'terraform.tfstate']; z.close()"
```

---

## 3. Deploy Frontend Manually on AWS Amplify

1. Open **AWS Amplify Console** → **Create new app** → **Deploy without Git provider**.
2. Upload `aws/frontend.zip` and deploy.
3. Copy the deployed Amplify URL from the browser (e.g., `https://blanket-run.amplify.app` — **no trailing slash**).

---

## 4. Update CORS & Re-apply Terraform

Add your Amplify origin (without a trailing slash) to `allow_origins` in `aws/terraform/http_api.tf`:

```hcl
  cors_configuration {
    allow_origins = [
      "https://blanket-run.amplify.app",
      "http://localhost:8000",
    ]
    allow_methods = ["GET", "POST", "OPTIONS"]
    allow_headers = ["Authorization", "Content-Type", "Idempotency-Key"]
  }
```

Then apply the change using terraform commands.

---

## 5. Seed Demo Users & Data

> **Warning:** `seed.py` clears all 5 DynamoDB tables before inserting demo data. Only run this on a fresh or disposable environment.

```powershell
cd ..\aws
uv sync --locked
uv run python backend\seed.py <your-demo-password>
```

---

## 6. Local Verification (Optional)

Run offline tests from `aws/`:

```powershell
uv run pytest
uv run python scripts\test_auth_local.py
```

---

## Troubleshooting Quick Reference

| Error | Cause | Fix |
| --- | --- | --- |
| `The sign-in application could not load its API configuration` (`api.js` 404) | Zip created with Windows backslashes (`js\api.js`) or wrapper folder | Recreate `frontend.zip` using the Python command in Step 2 |
| `blocked by CORS policy` | Amplify origin missing or has a trailing `/` in `http_api.tf` | Add exact origin without `/` to `allow_origins` in `http_api.tf` and run `terraform apply` |
| `{"code":"invalid_credential","message":"No apikey was sent..."}` | Hitting a Supabase URL instead of AWS API Gateway | Verify `aws/frontend/js/config.js` has your `execute-api.*.amazonaws.com` URL |

---

## 7. Incremental Update (On Top of `vishwa/backend-reliability`)

If `vishwa/backend-reliability` is already deployed, you only need to apply the Terraform diff and re-upload the frontend bundle:

1. **Pull and switch to the new branch:**
   ```powershell
   git fetch
   git checkout feat/filters-reject-item-sizes
   ```

2. **Apply only the backend & API Gateway updates** (from `aws/terraform`):
   ```powershell
   cd aws\terraform
   terraform plan
   terraform apply
   ```
   - Updates the API Lambda (`backend/api.py`) and adds the `POST /claims/{id}/reject` route in `http_api.tf`.
   - Preserves existing DynamoDB tables/data, JWT secret, API/WS URLs, and CORS config, and keeps `aws/frontend/js/config.js` populated with your live endpoints.
   - **Do not run `backend/seed.py`** unless you want to wipe and re-seed all DynamoDB tables.

3. **Re-zip and re-upload `frontend/` to your existing AWS Amplify app** (from `aws/`):
   ```powershell
   cd ..
   python -c "import pathlib, zipfile; root = pathlib.Path('frontend'); z = zipfile.ZipFile('frontend.zip', 'w', zipfile.ZIP_DEFLATED); [z.write(p, p.relative_to(root).as_posix()) for p in root.rglob('*') if p.is_file() and p.name != 'terraform.tfstate']; z.close()"
   ```
   Upload `aws/frontend.zip` to the existing Amplify app (no Amplify URL or CORS changes needed).
# Pickup-based delivery ETA handoff

Pickup records UTC epoch seconds atomically; a best-effort synchronous road
route runs after commit. A conditional transaction stores per-claim distance,
duration, arrival, calculation time, destination, source and pickup version,
checking the claim, need, lot and both organisation locations. The shelter
response exposes nullable estimate fields and never requests a route on read.
Reroute, return, delivery, version changes, or changed canonical coordinates
suppress an obsolete active estimate. Missing locations and routing failures
leave pickup successful and the ETA unavailable. The authenticated receiving
shelter can use `POST /claims/{id}/eta/retry`; an atomic per-claim reservation
enforces a 60-second cooldown and prevents competing retries. The server derives
both coordinates, preserves the pickup time, and rejects legacy claims without
pickup provenance and claims rerouted after pickup. Existing valid estimates are
not replaced. The shelter dashboard exposes this action only when eligible.
The synchronous route may add bounded latency. Terraform grants
`dynamodb:ConditionCheckItem` on users, lots and needs; apply this IAM change
and the protected retry API route through the normal deployment process. Verify deployed IAM, real routing, pickup
latency and realtime dashboard refresh after deployment.

Estimates describe travel from the pickup point, not live GPS. Future grouped
requests must display estimates per claim, and future navigation must use a new
source and an authorized current origin rather than reusing pickup coordinates.
# Cart and ETA integration

Batch need creation writes individual item/size needs with a request group ID;
bundle reservation writes individual claims with a shared trip ID. Shelter
responses expose these optional identifiers while retaining per-need quantities
and per-claim statuses and estimates. Point pickup and shelter delivery remain
individual claim operations: bundle membership alone does not establish a shared
physical route, pickup confirmation, or current volunteer position. Therefore
each confirmed claim independently invokes the existing best-effort ETA logic;
there is no grouped pickup endpoint or shared ETA cache. This can result in
duplicate route requests for similar legs and different estimates within a
bundle. Do not propagate an ETA to unconfirmed or rerouted claims. Old records
remain usable without a migration.
