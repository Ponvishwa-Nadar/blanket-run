# Blanket Run

**Location-aware coordination for winter clothing donations.** Built for WeMakeDevs Winter Hacks 2026 in collaboration with AWS Builder Center.

![Python 3.12](https://img.shields.io/badge/Python-3.12-blue) ![AWS Lambda](https://img.shields.io/badge/AWS-Lambda-orange) ![Frontend](https://img.shields.io/badge/Frontend-HTML%20%7C%20CSS%20%7C%20JavaScript-yellow) ![Offline tests](https://img.shields.io/badge/offline%20tests-220%20passed-brightgreen)

## The problem

Getting warm clothing to shelters involves more than collecting donations. Inventory and sizes may not match changing demand, volunteers need to coordinate transport between multiple locations, and duplicate reservations can make stock or needs appear available when they are not. Shelters also need visibility into items that have actually been picked up.

## The solution

Blanket Run coordinates collection points, volunteers and shelters through a location-aware logistics workflow. It matches item and size requirements, reserves stock and demand together, and follows each claim from pickup through delivery, rerouting or physical return.

## How it works

```mermaid
flowchart LR
  P[Collection point publishes stock] --> M[Match items and sizes]
  S[Shelter posts multi-item needs] --> M
  M --> V[Volunteer chooses available bundle]
  V --> R[Atomic claim reservation]
  R --> C[Point confirms pickup per claim]
  C --> E[Shelter sees pickup-based ETA]
  E --> D[Shelter confirms delivery]
  C --> X[Changed or rejected delivery]
  X --> Y[Volunteer reroutes or returns items]
  Y --> Z[Point confirms physical return]
```

1. Collection points publish inventory; shelters submit one or more item-and-size needs.
2. Volunteers browse matching stock and suggested delivery bundles, with filters and advisory distance sorting.
3. Claims reserve stock and demand atomically. A point confirms each physical pickup.
4. The receiving shelter can see a best-effort pickup-based arrival estimate and confirm delivery. Changed or rejected deliveries can be rerouted or returned to the point.

## Implemented features

- **Role-specific dashboards and authentication:** JWT-backed volunteer, collection-point and shelter workflows with role and organisation checks.
- **Stock and demand:** single-item and multi-item carts; item/size validation, quantities and partial fulfilment. A collection-point directory shows other points and their available inventory.
- **Matching and trips:** location-aware straight-line distance sorting and minimum-trip bundle suggestions. A bundle groups individual claims; it is not proof of one physical route, shared pickup or common ETA.
- **Reliable reservations:** conditional DynamoDB transactions, optional idempotency keys and lazy expiry of uncollected claims.
- **Delivery lifecycle:** pickup and receipt confirmation, rejection, rerouting and physical return confirmation.
- **Maps and routes:** MapLibre and Amazon Location Maps V2; an owning volunteer can request a server-authorized pickup-to-current-shelter road route. Missing maps or coordinates leave the address-based workflow usable.
- **Shelter ETA:** a best-effort road estimate is calculated after confirmed pickup, stored per claim and displayed with a local countdown. Eligible shelters can explicitly retry unavailable estimates.
- **Realtime and interface:** DynamoDB Streams and WebSockets prompt dashboard refreshes; the Warmth Dispatch interface includes role-specific views, tabs and chronological displays.

## AWS architecture

```mermaid
flowchart LR
  Amplify[Amplify static hosting] --> Browser[Volunteer, point and shelter browsers]
  Browser -->|JWT and HTTPS| HTTP[API Gateway HTTP API]
  HTTP --> Auth[Lambda JWT authorizer]
  HTTP --> API[Python API Lambda]
  API -->|JWT secret| SSM[SSM Parameter Store]
  API <--> DB[(DynamoDB users, lots, needs and claims)]
  API --> Routes[Amazon Location Routes V2]
  Browser -->|restricted browser key| Maps[Amazon Location Maps V2]
  DB -->|DynamoDB Streams| RT[Realtime Lambda]
  RT <--> Conn[(DynamoDB connections)]
  RT --> WS[API Gateway WebSocket API]
  Browser <-->|authenticated connection| WS
  WS --> RT
  TF[Terraform definitions] -.-> HTTP
  TF -.-> API
  TF -.-> DB
  TF -.-> WS
```

Amplify hosts the static frontend; API Gateway and Lambda handle authenticated actions; DynamoDB stores application and WebSocket connection data. Streams invoke the realtime handler, which sends refresh messages rather than full records. SSM stores the JWT signing secret. Amazon Location supplies maps and road routes. Terraform defines the AWS infrastructure. A Places V2 geocoding helper exists for administrative use; it is not a public registration feature.

## Engineering highlights

- **Transactions and versions:** stock, demand and claims are reserved together with conditional version checks, reducing duplicate allocation under contention.
- **Expiry and idempotency:** uncollected reservations are released lazily; an idempotency key lets a volunteer retry the same claim request safely.
- **Authorized routing:** route endpoints are derived from stored claim and organisation records, not arbitrary browser coordinates.
- **Best-effort ETA:** pickup commits before the external route request. Missing coordinates or routing errors leave pickup successful and the estimate unavailable; stale writes are conditionally rejected. The bounded synchronous request can add pickup-response latency.
- **Refresh and authorization:** WebSocket messages trigger authenticated dashboard reloads; API actions enforce role and organisation boundaries.

## Demo and screenshots

<!-- TODO: Add the team-provided public demo video (under three minutes) and approved screenshots before submission. -->

## Repository structure

```text
backend/                 Python API, location and realtime handlers; isolated demo seed
frontend/                Static role dashboards, shared styles and JavaScript
fixtures/                Illustrative Pune organisation locations
scripts/                 Packaging, local checks and guarded AWS utilities
terraform/               AWS infrastructure definitions
tests/                   Offline regression tests
pyproject.toml, uv.lock  Python dependencies and lockfile
HANDOFF.md               General deployment and operational handoff
LOCATION_DEPLOYMENT.md   Maps, routing and location deployment details
```

## Getting started

From the repository root, install Python 3.12 and [uv](https://docs.astral.sh/uv/):

```powershell
uv sync --locked
uv run --offline pytest -q
uv run --offline python scripts/test_auth_local.py
uv lock --check --offline
uv run --offline ruff check tests
```

To serve the static files locally, run `uv run python -m http.server 8000 --directory frontend`. This serves only the frontend; it does **not** start a local DynamoDB or Lambda backend. The application needs suitable AWS-backed HTTP and WebSocket endpoints in `frontend/js/config.js`, normally generated by Terraform. For maps, copy [map-config.example.js](./frontend/js/map-config.example.js) to `frontend/js/map-config.js` and supply the intended region, style and restricted Maps-only browser key. Both populated files are Git-ignored. Never put AWS access credentials or JWT signing secrets in frontend configuration. See [LOCATION_DEPLOYMENT.md](./LOCATION_DEPLOYMENT.md) for restrictions and fallback details.

## Testing and verification

The release baseline is **220 passing offline pytest tests**. The suite covers authentication and authorization, matching, carts, claims, idempotency, expiry, delivery lifecycle, location and ETA behavior, and frontend packaging with mocks and network guards. The local authentication checks also passed. Offline tests do not prove deployed IAM, real DynamoDB concurrency, AWS Location availability or browser behavior. Browser and live AWS verification remain release checks; no coverage percentage is claimed.

## Deployment

Build the locked Lambda package, review the Terraform plan and deploy the allowlisted static package through the approved process. Detailed prerequisites, destructive-operation warnings, verification and rollback are in [HANDOFF.md](./HANDOFF.md) and [LOCATION_DEPLOYMENT.md](./LOCATION_DEPLOYMENT.md). No deployment is implied by this README.

## Development milestones

These are **observed commit-history dates**, not claims about the project's development start date.

| Date | Commit | Author | Recorded milestone |
| --- | --- | --- | --- |
| 2026-12-18 | `cc6967c` | samyakchhajed | Running application baseline |
| 2026-12-18 | `75268b4` | Neel Pavale | Warmth Dispatch interface |
| 2026-12-18 | `3f3e97a` | Ponvishwa-Nadar | Delivery ETA and recovery |
| 2026-12-19 | `e04d8b3` | Neel Pavale | Multi-item carts, trip bundles and point directory |
| 2026-12-19 | `a75b202` | Ponvishwa-Nadar | Cart and ETA integration |
| 2026-12-19 | `25d3497` | Neel Pavale | Tabs, chronological headings and inventory/UI polish |

## Limitations and future scope

- ETAs begin at confirmed pickup, not a live GPS position, and do not continuously account for delays.
- Trip IDs group individual claims; they do not establish a shared physical route, pickup or ETA. Similar legs may result in repeated route requests.
- Reservation expiry is lazy, not a scheduled background process. Organisation-location scans grow in cost with the users table.
- Demo locations are illustrative. Cloud behavior, key restrictions and the current deployment must be verified in the intended environment.
- Live volunteer GPS, volunteer-to-pickup navigation and automated simulation are potential future improvements, not implemented features.

## Contributors and AI disclosure

<!-- TODO: Team to supply verified contributor names, contribution details, and an accurate disclosure of any AI tools used. -->

## Third-party acknowledgements

Built with Python, boto3/botocore, pytest, Ruff, uv, Terraform, MapLibre GL JS and AWS services. MapLibre GL JS is loaded from unpkg; map attribution remains enabled. See the respective projects and services for their own terms. No project licence is asserted here.
