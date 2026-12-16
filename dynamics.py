#!/usr/bin/env python3
"""A small, configurable Dynamics OData client."""

import argparse
import json
import os
import posixpath
import sys
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from decimal import Decimal, InvalidOperation


class DynamicsError(Exception):
    pass


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class DynamicsClient:
    def __init__(self, base_url, token):
        parsed = urllib.parse.urlsplit(base_url)
        if (parsed.scheme != "https" and not (
                parsed.scheme == "http" and parsed.hostname in ("localhost", "127.0.0.1", "::1"))):
            raise DynamicsError("The service URL must use HTTPS.")
        if not parsed.hostname or parsed.username or parsed.password or parsed.query or parsed.fragment:
            raise DynamicsError("Invalid service URL.")
        if not token:
            raise DynamicsError("An access token is required.")
        self.base_url = base_url.rstrip("/") + "/"
        self.origin = (parsed.scheme, parsed.hostname, parsed.port)
        self.base_path = urllib.parse.urlsplit(self.base_url).path
        self.token = token
        self.opener = urllib.request.build_opener(NoRedirect)

    def request(self, path, method="GET", data=None, etag=None):
        url = urllib.parse.urljoin(self.base_url, path)
        parsed = urllib.parse.urlsplit(url)
        decoded_path = urllib.parse.unquote(parsed.path)
        if ((parsed.scheme, parsed.hostname, parsed.port) != self.origin
                or not parsed.path.startswith(self.base_path)
                or not posixpath.normpath(decoded_path).startswith(self.base_path.rstrip("/") + "/")
                or parsed.fragment):
            raise DynamicsError("Refusing a URL outside the configured service.")
        headers = {"Authorization": "Bearer " + self.token,
                   "Accept": "application/xml" if parsed.path.endswith("/$metadata") else "application/json"}
        body = None
        if data is not None:
            headers["Content-Type"] = "application/json"
            body = json.dumps(data).encode("utf-8")
        if etag:
            headers["If-Match"] = etag
        req = urllib.request.Request(url, data=body, headers=headers, method=method)
        try:
            with self.opener.open(req, timeout=30) as response:
                return response.read(), response.headers
        except urllib.error.HTTPError as exc:
            if exc.code == 412:
                raise DynamicsError("The record changed since it was read; review it again.") from exc
            raise DynamicsError(f"Dynamics returned HTTP {exc.code}.") from exc
        except urllib.error.URLError as exc:
            raise DynamicsError(f"Unable to reach Dynamics: {exc.reason}") from exc

    def json(self, path):
        body, headers = self.request(path)
        try:
            return json.loads(body), headers
        except (ValueError, UnicodeDecodeError) as exc:
            raise DynamicsError("Dynamics returned invalid JSON.") from exc

    def records(self, entity):
        path = entity_path(entity)
        result = []
        seen = set()
        while path:
            if path in seen or len(seen) >= 100:
                raise DynamicsError("Pagination loop or page limit reached; results are incomplete.")
            seen.add(path)
            page, _ = self.json(path)
            if not isinstance(page, dict) or not isinstance(page.get("value"), list):
                raise DynamicsError("Expected an OData collection.")
            result.extend(page["value"])
            next_link = page.get("@odata.nextLink")
            path = urllib.parse.urljoin(urllib.parse.urljoin(self.base_url, path), next_link) if next_link else None
        return result

    def metadata(self):
        body, _ = self.request("$metadata")
        try:
            root = ET.fromstring(body)
        except ET.ParseError as exc:
            raise DynamicsError("Dynamics returned invalid metadata.") from exc
        schemas = {}
        for schema in root.iter():
            if schema.tag.endswith("}Schema"):
                namespace = schema.get("Namespace", "")
                for entity_type in schema:
                    if entity_type.tag.endswith("}EntityType"):
                        schemas[namespace + "." + entity_type.get("Name", "")] = [
                            dict(prop.attrib) for prop in entity_type
                            if prop.tag.endswith("}Property")
                        ]
        return [
            {"name": element.get("Name"), "type": element.get("EntityType"),
             "fields": schemas.get(element.get("EntityType"), [])}
            for element in root.iter() if element.tag.endswith("}EntitySet")
        ]


def entity_path(entity, key=None):
    if not entity or not entity.replace("_", "").isalnum() or not entity.isascii():
        raise DynamicsError("Entity set must contain only ASCII letters, numbers, and underscores.")
    if key is None:
        return entity
    if not key or any(c in key for c in "/?#\r\n"):
        raise DynamicsError("Invalid OData key.")
    return entity + "(" + urllib.parse.quote(key, safe="',=()-") + ")"


def object_json(value):
    try:
        parsed = json.loads(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("Must be a JSON object.") from exc
    if not isinstance(parsed, dict) or not parsed:
        raise argparse.ArgumentTypeError("Must be a non-empty JSON object.")
    return parsed


def approve(action, current, proposed):
    print(json.dumps({"action": action, "current": current, "proposed": proposed},
                     indent=2, ensure_ascii=False))
    try:
        return input('Type "yes" to apply this change: ') == "yes"
    except EOFError:
        return False


def update(client, entity, key, changes):
    path = entity_path(entity, key)
    current, headers = client.json(path)
    if not isinstance(current, dict):
        raise DynamicsError("Expected an OData record.")
    etag = headers.get("ETag") or current.get("@odata.etag")
    if not etag:
        raise DynamicsError("No ETag returned; refusing an update without concurrency protection.")
    if approve("update " + path, current, changes):
        client.request(path, "PATCH", changes, etag)
        print("Update applied.")
    else:
        print("Change cancelled.")


def create(client, entity, values):
    path = entity_path(entity)
    if approve("create " + path, None, values):
        client.request(path, "POST", values)
        print("Record created.")
    else:
        print("Change cancelled.")


def recommend(products, inventory, args):
    if not all(value.strip() for value in (args.need, args.project, args.region)):
        raise DynamicsError("Need, project, and region must not be empty.")
    totals = {}
    for row in inventory:
        if args.stock_region_field:
            if args.stock_region_field not in row:
                raise DynamicsError("Inventory record is missing the configured region field.")
            if str(row[args.stock_region_field]).casefold() != args.region.casefold():
                continue
        item = row.get(args.stock_item_field)
        quantity = row.get(args.quantity_field)
        if item is None or quantity is None:
            raise DynamicsError("Inventory record is missing the configured item or quantity field.")
        try:
            amount = Decimal(str(quantity))
            if not amount.is_finite():
                raise InvalidOperation
        except InvalidOperation as exc:
            raise DynamicsError("Inventory quantity is not a finite number.") from exc
        totals[str(item)] = totals.get(str(item), Decimal(0)) + amount
    results = []
    for product in products:
        item = product.get(args.item_field)
        name = product.get(args.name_field)
        if item is None or name is None:
            raise DynamicsError("Product record is missing the configured item or name field.")
        if args.need.casefold() not in str(name).casefold():
            continue
        quantity = totals.get(str(item), Decimal(0))
        if quantity <= 0:
            continue
        matches = []
        for label, field, value in (("project", args.project_field, args.project),
                                    ("region", args.region_field, args.region)):
            if field and field not in product:
                raise DynamicsError(f"Product record is missing the configured {label} field.")
            if field and value.casefold() in str(product.get(field) or "").casefold():
                matches.append(label)
        results.append({"item": item, "name": name, "available": str(quantity),
                        "matched_context": matches})
    return sorted(results, key=lambda row: (-len(row["matched_context"]), str(row["name"]), str(row["item"])))


def parser():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--service", choices=("fo", "cs"), required=True)
    commands = p.add_subparsers(dest="command", required=True)
    commands.add_parser("metadata")
    listing = commands.add_parser("list")
    listing.add_argument("entity")
    updating = commands.add_parser("update")
    updating.add_argument("entity")
    updating.add_argument("key", help="OData key expression, without parentheses")
    updating.add_argument("changes", type=object_json)
    creating = commands.add_parser("create", help="Create a record, such as a requisition")
    creating.add_argument("entity")
    creating.add_argument("values", type=object_json)
    rec = commands.add_parser("recommend")
    rec.add_argument("--products", required=True, help="Product entity set")
    rec.add_argument("--inventory", required=True, help="Inventory entity set")
    rec.add_argument("--need", required=True)
    rec.add_argument("--project", required=True)
    rec.add_argument("--region", required=True)
    rec.add_argument("--item-field", required=True)
    rec.add_argument("--name-field", required=True)
    rec.add_argument("--stock-item-field", required=True)
    rec.add_argument("--quantity-field", required=True)
    rec.add_argument("--project-field")
    rec.add_argument("--region-field")
    rec.add_argument("--stock-region-field")
    return p


def main(argv=None):
    args = parser().parse_args(argv)
    prefix = "DYNAMICS_" + args.service.upper()
    try:
        url = os.environ.get(prefix + "_URL")
        if not url:
            raise DynamicsError(prefix + "_URL is required.")
        client = DynamicsClient(url, os.environ.get(prefix + "_TOKEN"))
        if args.command == "metadata":
            result = client.metadata()
        elif args.command == "list":
            result = client.records(args.entity)
        elif args.command == "update":
            update(client, args.entity, args.key, args.changes)
            return 0
        elif args.command == "create":
            create(client, args.entity, args.values)
            return 0
        else:
            result = recommend(client.records(args.products), client.records(args.inventory), args)
        print(json.dumps(result, indent=2, ensure_ascii=False))
        return 0
    except DynamicsError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
