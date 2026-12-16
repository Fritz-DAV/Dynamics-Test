import contextlib
import io
import json
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace
from unittest.mock import patch

import dynamics


class Handler(BaseHTTPRequestHandler):
    requests = []

    def log_message(self, *args):
        pass

    def do_GET(self):
        self.requests.append((self.command, self.path, self.headers.get("Authorization")))
        if self.path == "/data/redirect":
            self.send_response(302)
            self.send_header("Location", "/other")
            self.end_headers()
            return
        if self.path == "/data/$metadata":
            body = b'''<edmx:Edmx xmlns:edmx="edmx" xmlns="edm"><edmx:DataServices>
                <Schema Namespace="Demo"><EntityType Name="Pump">
                <Property Name="Name" Type="Edm.String"/></EntityType>
                <EntityContainer Name="Container"><EntitySet Name="Pumps" EntityType="Demo.Pump"/>
                </EntityContainer></Schema></edmx:DataServices></edmx:Edmx>'''
        elif self.path == "/data/Pumps":
            body = json.dumps({"value": [{"Name": "first"}],
                               "@odata.nextLink": "?page=2"}).encode()
        elif self.path == "/data/Pumps?page=2":
            body = b'{"value":[{"Name":"second"}]}'
        else:
            body = b'{"Name":"old","@odata.etag":"W/\\"1\\""}'
        self.send_response(200)
        self.end_headers()
        self.wfile.write(body)

    def do_PATCH(self):
        body = self.rfile.read(int(self.headers["Content-Length"]))
        self.requests.append((self.command, self.path, self.headers.get("If-Match"), json.loads(body)))
        if json.loads(body).get("Name") == "conflict":
            self.send_response(412)
            self.end_headers()
            return
        self.send_response(204)
        self.end_headers()

    def do_POST(self):
        body = self.rfile.read(int(self.headers["Content-Length"]))
        self.requests.append((self.command, self.path, json.loads(body)))
        self.send_response(201)
        self.end_headers()


class ClientTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.thread.join()
        cls.server.server_close()

    def setUp(self):
        Handler.requests = []
        self.client = dynamics.DynamicsClient(
            f"http://127.0.0.1:{self.server.server_port}/data", "test-token")

    def test_metadata_and_pagination(self):
        self.assertEqual(self.client.metadata()[0]["fields"][0]["Name"], "Name")
        self.assertEqual([x["Name"] for x in self.client.records("Pumps")], ["first", "second"])
        self.assertTrue(all(request[2] == "Bearer " + self.client.token for request in Handler.requests))

    def test_cancellation_and_approved_write_with_etag(self):
        with patch("builtins.input", return_value="no"), contextlib.redirect_stdout(io.StringIO()):
            dynamics.update(self.client, "Pumps", "'1'", {"Name": "new"})
            dynamics.create(self.client, "Requisitions", {"Name": "new"})
        self.assertEqual([r[0] for r in Handler.requests], ["GET"])
        with patch("builtins.input", return_value="yes"), contextlib.redirect_stdout(io.StringIO()):
            dynamics.update(self.client, "Pumps", "'1'", {"Name": "new"})
            dynamics.create(self.client, "Requisitions", {"Name": "new"})
        self.assertEqual(Handler.requests[-2], ("PATCH", "/data/Pumps('1')", 'W/"1"', {"Name": "new"}))
        self.assertEqual(Handler.requests[-1], ("POST", "/data/Requisitions", {"Name": "new"}))

    def test_refuses_untrusted_url_and_missing_etag(self):
        for path in ("https://example.com/data/Pumps", "/data/%2e%2e/other"):
            with self.assertRaises(dynamics.DynamicsError):
                self.client.request(path)
        with patch.object(self.client, "json", return_value=({"Name": "old"}, {})):
            with self.assertRaises(dynamics.DynamicsError):
                dynamics.update(self.client, "Pumps", "'1'", {"Name": "new"})
        with self.assertRaises(dynamics.DynamicsError):
            self.client.request("redirect")
        self.assertNotIn("/other", [request[1] for request in Handler.requests])

    def test_conflict_requires_another_review(self):
        with patch("builtins.input", return_value="yes"), contextlib.redirect_stdout(io.StringIO()):
            with self.assertRaisesRegex(dynamics.DynamicsError, "record changed"):
                dynamics.update(self.client, "Pumps", "'1'", {"Name": "conflict"})


class RecommendationTests(unittest.TestCase):
    def setUp(self):
        self.args = SimpleNamespace(need="pump", project="salmon", region="north",
                                    item_field="id", name_field="name",
                                    stock_item_field="id", quantity_field="available",
                                    project_field="project", region_field="region",
                                    stock_region_field="region")

    def test_ranks_matches_and_only_counts_stock_in_region(self):
        products = [
            {"id": "a", "name": "Pump A", "project": "salmon", "region": "north"},
            {"id": "b", "name": "Pump B", "project": "other", "region": "north"},
            {"id": "c", "name": "Pump C", "project": "salmon", "region": "north"},
            {"id": "d", "name": "Filter", "project": "salmon", "region": "north"},
        ]
        stock = [{"id": "a", "available": 3, "region": "north"},
                 {"id": "a", "available": 9, "region": "south"},
                 {"id": "b", "available": 2, "region": "north"},
                 {"id": "c", "available": 0, "region": "north"}]
        result = dynamics.recommend(products, stock, self.args)
        self.assertEqual([r["item"] for r in result], ["a", "b"])
        self.assertEqual(result[0]["available"], "3")
        self.assertEqual(result[0]["matched_context"], ["project", "region"])

    def test_rejects_invalid_stock_and_missing_mapping(self):
        with self.assertRaises(dynamics.DynamicsError):
            dynamics.recommend([], [{"id": "a", "available": "NaN", "region": "north"}], self.args)
        with self.assertRaises(dynamics.DynamicsError):
            dynamics.recommend([], [{"id": "a", "available": 1}], self.args)


if __name__ == "__main__":
    unittest.main()
