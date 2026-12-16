# Dynamics-Test
This repository provides a Python command-line client for testing Dynamics
365 Finance and Operations (F&O) and Customer Service (Dataverse) access,
including the data and workflows available through the Dynamics MCP connection.
It discovers OData entity sets and fields,
reads records, proposes field updates or creates records such as purchase
requisitions, and ranks in-stock products for a project and region.

## Setup

Python 3.9 or later is required; there are no external packages. Configure
the OData service root and a current Microsoft Entra access token for the
appropriate resource, for example:

```sh
export DYNAMICS_FO_URL="https://YOUR-FO-HOST/data"
export DYNAMICS_FO_TOKEN="<access-token>"
export DYNAMICS_CS_URL="https://YOUR-ORG.crm.dynamics.com/api/data/v9.2"
export DYNAMICS_CS_TOKEN="<access-token>"
```

Obtain tokens through your organization's approved authentication flow. Never
commit them or put them in command arguments. Tokens expire and must be
renewed externally. The identity needs permission to read and, where needed,
write the selected entities. HTTPS is required except for localhost testing.
Only run the tool on a trusted machine: environment variables and displayed
records may contain sensitive data.

## Discover and change data

```sh
python3 dynamics.py --service fo metadata
python3 dynamics.py --service cs metadata
python3 dynamics.py --service fo list ENTITY_SET
python3 dynamics.py --service cs update ENTITY_SET "RECORD_GUID" '{"FIELD":"new value"}'
python3 dynamics.py --service fo create REQUISITION_ENTITY_SET '{"FIELD":"value"}'
```

Use the entity set and field names returned by `metadata`, not display labels.
Keys are OData key expressions without the outer parentheses: for example a
Dataverse GUID, `'item-id'`, or a composite F&O key such as
`dataAreaId='USMF',ItemNumber='P001'`. Quote string key values according to
OData rules. For requisitions, use a writable entity exposed by your F&O
deployment and provide all required fields; some deployments require
separate header and line records or a custom integration.

Both `update` and `create` display the proposed change and require an
interactive `yes`. Updates also display the current record and require an
ETag; a concurrent change causes the update to fail instead of overwriting it.
Dynamics permissions, validation, and approval workflows still apply.

## Product recommendations

Map the following example to the actual product and available inventory
entities and fields in your tenant:

```sh
python3 dynamics.py --service fo recommend \
  --products PRODUCTS_ENTITY_SET --inventory INVENTORY_ENTITY_SET \
  --need pump --project salmon --region north \
  --item-field ITEM_ID --name-field PRODUCT_NAME \
  --stock-item-field ITEM_ID --quantity-field AVAILABLE_QUANTITY \
  --project-field SUITABLE_PROJECT --region-field SUITABLE_REGION \
  --stock-region-field STOCK_REGION
```

Names are matched case-insensitively against `--need`. Positive available
quantities are summed by item, optionally restricted to the exact stock
region, and products are ranked by substring matches against the project and
region fields. The output shows each match and quantity; a missing context
match does not exclude a product. These are simple suggestions, not AI or
technical suitability checks. The optional context fields must contain
meaningful project and geography data in your deployment.

Use a numeric **available**, not physical-on-hand, quantity field and entities
scoped consistently to the relevant legal entity and stock dimensions. Without
`--stock-region-field`, quantities cover all records returned by the inventory
entity and do not establish local availability. Aggregation assumes rows are
non-overlapping. Verify stock, reservations, pump specifications, site
conditions, and purchasing policy in Dynamics before ordering. The client
reads all pages (up to 100) and fails rather than return partial results.

## Tests

```sh
python3 -m unittest -v test_dynamics
```

The tests use a local mock OData service; they do not validate your tenant's
schema, permissions, or requisition workflow.
