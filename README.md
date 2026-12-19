# Blanket Run — AWS implementation

## 1. Project overview

Winter clothing and blankets often need to move from several donation collection points to shelters with changing needs. Blanket Run helps coordinate those handoffs: collection points publish available stock, shelters request items, and volunteers reserve matching items for delivery.

- **Collection points** add stock, confirm pickups and confirm physical returns.
- **Shelters** manage needs, reject unsuitable deliveries and confirm receipt.
- **Volunteers** claim matching stock, collect it and deliver it, reroute when a shelter's need changes, or return items to the collection point.

A claim begins as `CLAIMED`. An uncollected claim can expire or be released, restoring stock and freeing demand. After a point confirms pickup, it becomes `PICKED_UP`; the shelter can confirm delivery. A changed need can put an in-transit claim into `NEEDS_REROUTE`, where the volunteer can select another eligible shelter or return the items. A return is complete only when the collection point confirms receipt.

This directory contains the AWS implementation. The original [Next.js/Supabase implementation](../nextjs-supabase/) is separate.

## 2. Architecture

The static HTML, CSS and JavaScript frontend is manually hosted on AWS Amplify. Protected HTTP requests use the existing custom JWT and Lambda authorizer. The API Lambda reads and updates DynamoDB; stream events trigger a separate realtime Lambda to notify connected dashboards to refresh.

```mermaid
flowchart LR
  Hosting[Amplify static hosting] --> Browser[Browser: static frontend and MapLibre]
  Browser -->|Map style and tiles: restricted API key| Maps[Amazon Location Maps V2]
  Browser -->|HTTPS and JWT| HTTP[API Gateway HTTP API]
  HTTP -->|Protected requests| Auth[JWT Lambda authorizer]
  HTTP --> API[Python 3.12 API Lambda]
  API <--> Data[(DynamoDB: users, lots, needs, claims)]
  API -.->|Geocoding helper| Places[Amazon Location Places V2]
  API -->|On-demand claim route| Routes[Amazon Location Routes V2]
  Data -->|Lot, need and claim changes| Streams[DynamoDB Streams]
  Streams --> Realtime[Realtime Lambda]
  Realtime <--> Connections[(DynamoDB connections)]
  Browser <-->|WSS| WS[API Gateway WebSocket API]
  WS -->|Connect and disconnect| Realtime
  Realtime -->|Refresh notifications| WS
```

The Places helper is not currently connected to registration or a public API. The WebSocket connection uses the existing authentication flow; refresh notifications cause dashboards to reload data.

## 3. Existing capabilities

- **Atomic reservations:** claim creation updates stock, shelter demand and the claim together using version-checked DynamoDB transactions.
- **Expiry:** uncollected reservations expire lazily during relevant requests. The default reservation period is 30 minutes and can be configured with `claim_ttl_seconds`.
- **Idempotency:** an optional `Idempotency-Key` allows a volunteer to retry a claim safely; reusing a key with a different request is rejected.
- **Delivery lifecycle:** collection points confirm pickup, shelters confirm delivery, and the application supports cancellation, rejection, rerouting and physical return confirmation.
- **Authorization:** role and organisation identity come from the authenticated JWT rather than action request bodies.
- **Matching and filters:** available stock and needs must match by item and size; volunteers can filter by item, size, quantity and textual location. Item-dependent size validation is enforced.
- **Realtime updates:** DynamoDB Streams and the WebSocket API notify dashboards to refresh after relevant changes.

## 4. Location-services improvements

Point and shelter user records can hold one canonical location instead of geocoding each lot or need. Where both locations are valid, Haversine calculations provide an inexpensive advisory **straight-line** distance. Availability cards display this distance and offer distance sorting; `GET /available?sort=distance` also supports backend sorting. Unknown distances remain available and sort after known ones. Reroute suggestions are ranked by straight-line distance from the **original pickup point** to each eligible shelter, not from the volunteer's current position.

The [Places V2 helper](./backend/location_service.py) can geocode an address for future administrative use. It returns a candidate requiring review, supports `IntendedUse=Storage` for results intended to be retained, and does not automatically write records. It is not a registration feature.

For an eligible owned claim, `GET /claims/{id}/route` uses server-derived coordinates and Routes V2 to return road distance, estimated duration and GeoJSON route geometry. It is requested on selection, not for every match or WebSocket refresh. The line represents the fixed **pickup-to-current-shelter journey**, not continuous volunteer GPS tracking. The backend rechecks claim and location state after calculation; the frontend checks response identity and version and discards stale selections.

All three dashboards use the shared [MapLibre module](./frontend/js/map.js), pinned to MapLibre GL JS 5.6.1 with Maps V2. Before a claim, the availability feed exposes neither exact coordinates nor addresses or phone numbers. The owning volunteer can receive exact locations for active claims; collection-point and shelter dashboards receive their own location, not counterpart coordinates. If map configuration, tiles, routing or coordinates are unavailable, existing address-based cards and actions remain usable.

## 5. Location data and demonstration fixtures

An optional `organisationLocation` attribute on an existing point or shelter user record holds organisation-level data, for example:

```json
{
  "area": "Example area",
  "latitude": 18.5225,
  "longitude": 73.8415,
  "source": "illustrative-pune-demo"
}
```

Coordinates are validated as a complete latitude/longitude pair. Existing records without coordinates continue to work, and existing lot and need addresses remain available. Duplicate organisation identities are treated as ambiguous rather than resolved arbitrarily.

The separate [Pune fixture](./fixtures/pune_locations.json) proposes seven collection points and seven shelters. These are **illustrative demonstration locations**, not fourteen deployed organisations or verified operating shelters. They are not automatically associated with existing accounts.

The optional [mapping utility](./scripts/map_demo_locations.py) requires explicit fixture-to-entity mappings, defaults to a read-only dry run, validates identity and role, and uses conditional updates when `--apply` is explicitly supplied. Review [LOCATION_DEPLOYMENT.md](./LOCATION_DEPLOYMENT.md) before using it. The existing [seed script](./backend/seed.py) clears tables and must not be used as a migration for shared data.

## 6. Repository structure

```text
aws/
├── backend/
│   ├── api.py                  HTTP API, JWT authorizer and claim lifecycle
│   ├── realtime.py             WebSocket and stream notifications
│   ├── location.py             Coordinate validation and Haversine distance
│   ├── location_service.py     Places V2 and Routes V2 adapters
│   └── seed.py                 Destructive seed for an isolated environment
├── fixtures/
│   └── pune_locations.json     Illustrative, unmapped demo locations
├── frontend/
│   ├── index.html, volunteer.html, point.html, shelter.html
│   ├── style.css
│   └── js/
│       ├── api.js, volunteer.js, point.js, shelter.js
│       ├── map.js              Shared MapLibre integration
│       ├── map-config.example.js
│       └── config.js           Terraform-generated API and WebSocket URLs
├── scripts/
│   ├── map_demo_locations.py  Optional location mapping
│   ├── build_lambda.py        Locked production Lambda package
│   ├── package_frontend.py    Allowlisted Amplify ZIP
│   ├── test_auth_local.py     Offline authentication checks
│   └── aws_integration_test.py, aws_race_test.py
├── terraform/                 APIs, Lambda, DynamoDB, IAM and configuration
├── tests/                     Offline pytest regression suite
├── pyproject.toml, uv.lock    Python dependencies and lockfile
├── LOCATION_DEPLOYMENT.md     Location release and verification guide
└── HANDOFF.md                 Broader deployment handoff
```

Key implementation files: [API](./backend/api.py), [realtime handler](./backend/realtime.py), [frontend API client](./frontend/js/api.js), [Terraform](./terraform/) and [tests](./tests/).

## 7. Local development

Install [uv](https://docs.astral.sh/uv/) and Python 3.12, then run from `aws/`:

```powershell
uv python install 3.12
uv sync --locked
uv run pytest -q
uv run python scripts/test_auth_local.py
uv lock --check
uv run ruff check tests
```

Serve the static frontend locally:

```powershell
uv run python -m http.server 8000 --directory frontend
```

The frontend needs suitable API and WebSocket endpoints to use the backend. Terraform generates [config.js](./frontend/js/config.js); preserve the intended working values. For maps, copy [map-config.example.js](./frontend/js/map-config.example.js) to `frontend/js/map-config.js` and provide the region, style and restricted, expiring Maps-only browser key. The populated file is Git-ignored. Do not put AWS access credentials or JWT secrets in frontend configuration. Missing map configuration does not prevent sign-in or the existing address-based workflow.

Build the Lambda artifact from the locked production dependencies:

```powershell
uv run python scripts/build_lambda.py
```

This produces `build/backend.zip` for Python 3.12 x86_64 and checks the handler import and V2 SDK models locally. It does not deploy or verify the package in AWS.

## 8. Testing and verification

| Checkpoint | Passing offline pytest tests |
| --- | ---: |
| Before location services | 138 |
| Phase 2 | 151 |
| Phase 3 | 165 |
| Phase 4 | 165 |
| Release-readiness review | 167 |

The offline suite uses fakes and stubs with network access blocked. It covers authentication and authorization, item-size validation, inventory and claim transactions, expiry, idempotency, location validation, ranking, routing adapters and related failure cases. The separate local authentication script also passed. Mocked browser checks exercised map fallback, claim selection and stale-response handling, refreshes, distance filters and coordinator displays; these are not real AWS tile or route tests.

The guarded [live integration suite](./scripts/aws_integration_test.py) requires a deliberately configured isolated environment. Its mutating suites require explicit opt-in, create records and may leave them behind; do not target shared or production data. See [HANDOFF.md](./HANDOFF.md) for prerequisites and safeguards. Offline checks do not establish real DynamoDB concurrency, deployed IAM behavior or AWS Location availability for the selected data.

## 9. Deployment

Deployment is coordinated by the infrastructure owner. Build the Lambda ZIP, review Terraform validation and plan output, configure a restricted and expiring Maps-only browser key, and package the static frontend for manual Amplify upload. The [frontend packaging helper](./scripts/package_frontend.py) uses an explicit allowlist and requires the intended API and map configuration files.

See [LOCATION_DEPLOYMENT.md](./LOCATION_DEPLOYMENT.md) for the detailed Terraform, key, fixture mapping, packaging, live verification and rollback procedures, and [HANDOFF.md](./HANDOFF.md) for the broader handoff. Review the target environment before any deployment or data-changing operation.

## 10. Known limitations and pending work

- The application has previously been deployed, but deployment and live verification of these location-services changes—including AWS Maps tiles, routing, IAM and Lambda packaging—remain pending.
- Terraform formatting and validation were unavailable locally during the release-readiness review.
- A restricted Maps key has not been provisioned, and the illustrative Pune coordinates have not been mapped to live organisations.
- There is no continuous GPS tracking or geofencing. Routes begin at the original pickup point, not a volunteer's current position.
- Canonical location lookup uses a paginated, projected users-table scan on location-aware requests; its read cost and latency grow with the user table.
- Claim expiration is lazy rather than scheduled. Offline tests do not prove live concurrency or deployed service behavior.
- Registration and creation of additional demo organisations are future work, not part of the current implementation.
# Delivery arrival estimates

When a collection point confirms pickup, the server records `pickedUpAt` as UTC
Unix seconds in the pickup transaction. After commit it makes a best-effort
Amazon Location road-route request and stores a separate estimate on the claim.
Distance is in meters, duration in seconds, and arrival is pickup time plus
duration. Routing failures or missing coordinates do not reverse pickup; the
bounded synchronous request can add several seconds to the pickup response.

Shelter dashboard deliveries include nullable `pickedUpAt`, `deliveredAt`, and
`deliveryEstimate` (source, destinationId, distanceMeters, durationSeconds,
estimatedArrivalAt and calculatedAt), plus `collectionPointName`. Timestamps are
UTC Unix seconds. The dashboard never calculates a route on refresh. Estimates
are shown only while the claim, destination and canonical coordinates still match;
rerouting or returning suppresses the original estimate. Legacy claims remain
usable and display an unavailable estimate. The receiving shelter may explicitly
retry through `POST /claims/{id}/eta/retry`. The request accepts no coordinates,
uses the original pickup timestamp and is limited to one attempt per claim per
minute. A conditional reservation prevents concurrent retries and stale writes.
Only new claims with recorded pickup provenance qualify; legacy or post-pickup
rerouted deliveries cannot safely use the original collection point as an origin.

These are pickup-based estimates, not live tracking. They do not account for
the volunteer's current position or subsequent delays. A future cart should show
each transported claim separately, and a future navigation feature can introduce
a different estimate source once it has an authorized current origin. After
deployment, apply the protected API route and IAM condition-check changes, then
verify routing access, pickup latency, recovery, the shelter display and
realtime updates against real configured organisations and AWS Location; do not
infer live behavior from offline tests.
# Carts, trips, and delivery estimates

Shelters can post a cart of item-and-size lines together. Each line remains an
independent need with its own requested and committed quantities. A volunteer
may reserve several lines atomically as a bundle; the resulting claims share a
`tripId`, while `requestGroupId` identifies the originating need cart. Partial
fulfilment and multiple trips therefore remain visible as separate claims.

Pickup and delivery are currently confirmed per claim, not as an atomic trip.
Each confirmed pickup gets its own best-effort pickup-based ETA and only that
claim's shelter can see or retry it. A bundle can contain different endpoints,
and claims can be confirmed at different times, so a shared `tripId` does not
prove a common physical leg or a common departure time. The application does
not copy an ETA to unconfirmed claims or promise identical ETAs across a bundle;
it may make one routing request per confirmed claim. A future explicit trip-leg
model would be needed for a single shared route estimate. Existing records need
no migration; missing group, trip, or ETA metadata remains optional.
