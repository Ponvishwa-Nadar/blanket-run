# Location services deployment handoff

Blanket Run was developed and deployed on AWS during **17–20 December 2026**;
all project work began on 17 December. Samyak Chhajed managed infrastructure and
deployment, including Amazon Location configuration. The deployed frontend is
[blanket-run.amplify.app](https://blanket-run.amplify.app). See [README.md](./README.md)
for team contributions, tools, development milestones and commit/branch status.

This guide is for Samyak, the infrastructure owner, when maintaining or redeploying
the location features. **Deployment, API-key creation and DynamoDB updates change
AWS resources. Review the account, environment, plan, permissions and rollback with
the team before running them.** This documentation update did not change AWS resources
or rerun live integration checks.

## 1. Feature and prerequisites

Authenticated volunteers see advisory straight-line distances and, for their own
eligible claims, can request a pickup-to-current-shelter car route. This is not live
tracking. Shelter maps show their own canonical location; the point directory also
shows other collection points and their available inventory and locations. Existing
records without coordinates and the address-based workflow remain usable. Places V2
geocoding is an administrative helper only; no registration endpoint was added.
The 14 Pune entries are illustrative fixtures, not verified organisations.

Use the intended AWS account and region (`ap-south-1` by default), AWS CLI v2,
Terraform >= 1.9, Python 3.12, uv, and a browser with WebGL. Run from PowerShell;
commands below start in the repository root. Install the exact locked
environment with `uv sync --locked`. Ensure credentials are configured outside source
control and the deployment operator has the necessary AWS permissions.

## 2. Build and review infrastructure

From the repository root:

```powershell
uv sync --locked
uv run python scripts/build_lambda.py
uv run pytest -q
uv run python scripts/test_auth_local.py
uv lock --check
uv run ruff check tests
Set-Location terraform
terraform init
terraform fmt -check
terraform validate
terraform plan -out=location.tfplan
```

The build writes `build/backend.zip` with Python 3.12 x86_64-targeted production
dependencies and checks imports and V2 models locally. Terraform hashes that ZIP for
both `api.handler` and `realtime.handler`; rebuild after any backend or lockfile change.
Inspect the plan, target account and workspace before proceeding: the protected
`GET /claims/{id}/route` and `POST /claims/{id}/eta/retry`, DynamoDB condition checks,
users-table scan permission, regional Places/Routes provider
permissions and Lambda code updates should be present. Watch for unexpected table,
API, JWT secret, endpoint, role, stream, or architecture changes. The plan may contain
sensitive values; keep it local and remove it using the owner's normal cleanup process.

**Deployment warning: the next command changes AWS and may write generated local
frontend configuration. Run it only after the infrastructure owner approves the plan.**

```powershell
terraform apply location.tfplan
terraform output http_api_url
terraform output ws_api_url
terraform output table_names
Set-Location ..
```

`terraform/outputs.tf` generates `frontend/js/config.js` with `API_URL` and `WS_URL`.
Verify they are the intended working endpoints after apply; do not substitute example
URLs. Amplify is managed manually, not by this Terraform configuration.

## 3. Create a Maps-only browser key

**AWS-change warning:** create the key only in the approved account and region.
Follow [AWS's API key instructions](https://docs.aws.amazon.com/location/latest/developerguide/using-apikeys.html)
and [CreateKey restriction reference](https://docs.aws.amazon.com/cli/latest/reference/location/create-key.html):

1. In Amazon Location Service, choose **API keys → Create API key** in `ap-south-1`.
2. Set an expiry and restrict the resource to `arn:aws:geo-maps:ap-south-1::provider/default`.
3. Allow `geo-maps:GetTile` for dynamic map tiles; do not grant Places or Routes
   actions or resources. AWS's API-key restriction reference lists exact supported
   action strings; `geo-maps:Get*` is not an enumerated value. If the console requires
   a broader Maps-only choice, review `geo-maps:*` with the owner and verify the key
   still has no Places/Routes access. Verify the Standard style, glyphs and sprites
   with the restricted key in the live checklist before release.
4. Add only approved application referrers and the approved local-development origin.
   Use the format accepted by the console; check the actual Referer sent by the browser.
5. Record expiry and ownership securely. Before expiry, create a replacement with the
   same restrictions, update the frontend package and verify it, then retire the old
   key. Monitor usage and cost. Browser API keys are visible to clients: never place
   AWS access credentials, JWT secrets, or unrestricted keys in frontend configuration.

## 4. Configure frontend

Copy `frontend/js/map-config.example.js` to `frontend/js/map-config.js` and edit the
copy with the actual restricted key:

```javascript
window.BLANKET_MAP_CONFIG = {
  region: "ap-south-1",
  style: "Standard",
  apiKey: "REPLACE_WITH_RESTRICTED_MAPS_KEY"
};
```

The populated file is Git-ignored and is intentionally included in the deployment
ZIP. `region` must match the key's region; allowed styles in the current module are
`Standard` and `Monochrome`. Preserve `frontend/js/config.js` and its existing endpoints.
The code appends the browser key only to HTTPS requests to that exact region's Maps
host under `/v2/`. Maps use pinned MapLibre GL JS/CSS 5.6.1 from unpkg and retain
provider attribution. A missing configuration, failed CDN, invalid key, or failed map
does not disable the existing address-based interface.

## 5. Optional demo location mapping

**Data-change warning:** inspect the correct users table, confirm that each selected
fixture is appropriate, and obtain authorization before adding locations. Never run
`seed.py` as a migration: it clears tables. It is appropriate only for a fresh isolated
environment after reviewing its destructive behavior.

Obtain the users table name from `terraform output table_names` above. To inspect only
the relevant existing keys and locations, replace `USERS_TABLE` below; the AWS CLI
automatically paginates a scan. This reads AWS but does not write:

```powershell
aws dynamodb scan --region ap-south-1 --table-name USERS_TABLE --projection-expression "email, entityId, organisationLocation"
```

Review the fixture IDs, roles and coordinates in `fixtures/pune_locations.json`, and
the existing account roles through the approved account inventory. Create a local JSON
mapping file, for example `mapping-one.json`, containing exactly one explicitly
reviewed mapping (replace the entity ID; do not assume a name match):

```json
{"CP-1": "EXISTING_POINT_ENTITY_ID"}
```

Dry run from the repository root, replacing the table name. This scans the users table and checks
the fixture, role, unique entity ID, valid coordinates and that no location exists;
it prints the area, coordinates and provenance without writing:

```powershell
uv run python scripts/map_demo_locations.py --mapping mapping-one.json --table USERS_TABLE --region ap-south-1
```

Review the printed proposal and the target account. **Only after explicit authorization
for that individual record**, run the same command with `--apply`:

```powershell
uv run python scripts/map_demo_locations.py --mapping mapping-one.json --table USERS_TABLE --region ap-south-1 --apply
```

The update is conditional on the email record still existing, matching the entity ID
and role, and having no `organisationLocation`; existing locations are never overwritten.
Use one mapping per invocation for individual approval. If a multi-entry file is used,
updates are not atomic and an error can leave earlier updates applied. Verify the result
using the projected scan above or the authorised organisation's own dashboard. If other
users are modified concurrently, coordinate with the owner and rescan for duplicates.

There are fewer existing organisation accounts than fixtures. Leave unmapped fixtures
unused. To eventually add more demo organisations, the owner can arrange a separately
reviewed, non-destructive account-provisioning process with unique IDs and credentials;
do not replace existing accounts or run a full seed on shared data. Registration and
account creation are outside this release.

## 6. Package and manually upload frontend

After reviewing the generated endpoints and adding the restricted map configuration,
run from the repository root:

```powershell
uv run python scripts/package_frontend.py
```

This writes `build/frontend.zip`, refuses to overwrite an existing archive, and uses an
explicit file allowlist with forward-slash paths. It requires `js/config.js` and
`js/map-config.js` and excludes Terraform state, credentials, `.env` files, and unrelated
files. Review the ZIP and verify it contains the intended configuration without sharing
its key publicly beyond the intended browser deployment. For a second package, use
`--output build/frontend-reviewed.zip` or choose another non-existing output path.

**Deployment warning:** manually upload the reviewed ZIP to the intended Amplify app
and branch only after coordinating the release. Confirm the application origin is in
both API CORS and the map key's allowed referrers. No upload is performed by the script.

## 7. Live verification and troubleshooting

Perform these checks only in an approved isolated environment with controlled test data:

- Verify sign-in, item-dependent sizes, stock, needs and claim lifecycle; test a record
  without coordinates and confirm no workflow depends on the map.
- Confirm pre-claim availability cards contain no exact coordinates or contacts and show
  advisory straight-line sorting; check shelter and point-directory location visibility
  matches the intended role-specific response.
- Select an owned active claim, inspect map attribution and markers, then compare route
  distance/ETA and current destination with the response. Confirm another volunteer
  cannot obtain the route. Exercise expiration, reroute, return and terminal states.
- Trigger an unrelated WebSocket refresh and confirm no redundant route request or map
  recreation. Test rapid selection, unavailable tiles, an expired key, missing locations,
  mobile layout and keyboard controls. Inspect network requests to confirm the key is sent
  only to the regional Maps endpoint and is not authorized for Places or Routes.
- Confirm a multi-item cart creates separate needs and bundle claims, and each pickup
  produces a claim-specific best-effort ETA. Test unavailable estimates, the receiving
  shelter's retry and cooldown, delivery, and reroute invalidation. A trip ID does not
  establish a shared physical leg, pickup time or ETA; no live GPS is collected.
- Confirm Places/Routes IAM scopes, Lambda logs and service quotas. Map tiles, route
  requests and persisted geocoding can incur separate charges; monitor usage.

| Symptom | Check |
| --- | --- |
| Login/route 401 or 403 | JWT/session, role, claim ownership, API authorizer and intended account. |
| Route 404 | Deployed protected route and claim/lot/need IDs; old backend may not have the route. |
| Route 409 | Claim state, expiry, concurrent reroute or absent/invalid canonical coordinates. |
| Route 503 | Regional Routes permissions, throttling, network, malformed response and Lambda logs. |
| Blank map or tile 403 | Key expiry, `geo-maps:GetTile`, Maps provider ARN, referrer, region, CDN/WebGL and browser network console. |
| Missing markers/distance | Verify projected organisation locations, role and unique `entityId`; old records can legitimately have none. |
| Stale frontend endpoints | Inspect generated `config.js`, Terraform outputs and the uploaded ZIP; never replace with placeholders. |

## 8. Rollback

Coordinate rollback of the frontend package, Lambda artifact, API route and IAM changes
as one release. Preserve prior known-good artifacts and configuration before deployment.
The optional organisation attributes need not be removed for the old application to
operate; do not delete or reset tables. Review any data reversal separately with the
owner. Terraform state and a plan must be reviewed for the intended target before
applying a rollback. Local source inspection and mocked tests are not proof of deployed
IAM, maps, routing, costs, or AWS runtime behavior.
