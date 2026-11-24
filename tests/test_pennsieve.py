"""The API client: the requests it sends, paging, and refreshing a session
token the platform handed over already expired."""

import base64
import io
import json
import unittest
import urllib.error

from processor.pennsieve import ApiError, Pennsieve


def token(claims):
    body = base64.urlsafe_b64encode(json.dumps(claims).encode()).decode().rstrip("=")
    return f"h.{body}.s"


OLD = token({"client_id": "client-1", "iss": "https://cognito-idp.us-east-1.amazonaws.com/pool-1", "device_key": "dev-1"})


class Response(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class FakeHTTP:
    """Answers each request from a queue: a body, or an HTTP error code."""

    def __init__(self, *answers):
        self.answers = list(answers)
        self.requests = []

    def __call__(self, req, timeout=None):
        self.requests.append(req)
        answer = self.answers.pop(0)
        if isinstance(answer, int):
            raise urllib.error.HTTPError(req.full_url, answer, "no", {}, io.BytesIO(b"denied"))
        if isinstance(answer, Exception):
            raise answer
        return Response(json.dumps(answer).encode())

    def sent(self, i):
        req = self.requests[i]
        return req.get_method(), req.full_url, json.loads(req.data) if req.data else None


def client(http, refresh_token="refresh-1"):
    return Pennsieve("https://api.test", "https://api2.test", OLD, refresh_token, opener=http)


class PennsieveTest(unittest.TestCase):
    def test_a_views_entries_are_read_a_page_at_a_time(self):
        full = [{"cratePath": f"files/{n}.mef"} for n in range(1000)]
        http = FakeHTTP({"entries": full, "totalCount": 1001}, {"entries": [{"cratePath": "files/last.mef"}]})
        entries = client(http).view_entries("view 1", 2)
        self.assertEqual(len(entries), 1001)
        self.assertEqual(http.sent(0)[:2], ("GET", "https://api2.test/views/view%201/versions/2/entries?offset=0&limit=1000"))
        self.assertEqual(http.sent(1)[1], "https://api2.test/views/view%201/versions/2/entries?offset=1000&limit=1000")

    def test_the_changes_are_sent_as_the_web_app_sends_them(self):
        http = FakeHTTP({"content": {"id": "N:collection:9"}}, {}, {"success": ["N:package:1"], "failures": []}, {"success": []})
        api = client(http)
        self.assertEqual(api.create_folder("N:dataset:1", "archive", "N:collection:2"), "N:collection:9")
        api.rename("N:package:1", "b.csv")
        api.move("N:package:1", "N:collection:9")
        api.move("N:package:1", None)
        self.assertEqual(http.sent(0), ("POST", "https://api.test/packages",
                                        {"name": "archive", "dataset": "N:dataset:1", "packageType": "Collection", "parent": "N:collection:2"}))
        self.assertEqual(http.sent(1), ("PUT", "https://api.test/packages/N%3Apackage%3A1", {"name": "b.csv"}))
        self.assertEqual(http.sent(2), ("POST", "https://api.test/data/move", {"things": ["N:package:1"], "destination": "N:collection:9"}))
        self.assertEqual(http.sent(3)[2], {"things": ["N:package:1"], "destination": None})
        self.assertEqual(http.requests[0].get_header("Authorization"), f"Bearer {OLD}")

    def test_a_move_the_api_did_not_make_is_an_error(self):
        api = client(FakeHTTP({"success": [], "failures": [{"id": "N:package:1", "error": "name taken"}]}))
        with self.assertRaises(ApiError):
            api.move("N:package:1", None)

    def test_children_are_read_a_page_at_a_time(self):
        page = lambda n, kind: {"children": [{"content": {"id": f"N:{i}", "name": f"f{i}", "packageType": kind}} for i in range(n)]}
        http = FakeHTTP(page(100, "Collection"), page(3, "CSV"))
        children = client(http).children("N:dataset:1", None)
        self.assertEqual(len(children), 103)
        self.assertTrue(children[0]["folder"])
        self.assertFalse(children[-1]["folder"])
        self.assertEqual(http.sent(0)[1], "https://api.test/datasets/N%3Adataset%3A1?limit=100&offset=0")
        self.assertEqual(http.sent(1)[1], "https://api.test/datasets/N%3Adataset%3A1?limit=100&offset=100")

    def test_an_expired_token_is_refreshed_once_and_the_request_retried(self):
        http = FakeHTTP(401, {"AuthenticationResult": {"AccessToken": "new-token"}}, {"datasetId": "N:dataset:1"})
        api = client(http)
        self.assertEqual(api.run_dataset("run-1"), "N:dataset:1")
        method, url, body = http.sent(1)
        self.assertEqual(url, "https://cognito-idp.us-east-1.amazonaws.com/")
        self.assertEqual(body, {"AuthFlow": "REFRESH_TOKEN_AUTH", "ClientId": "client-1",
                                "AuthParameters": {"REFRESH_TOKEN": "refresh-1", "DEVICE_KEY": "dev-1"}})
        self.assertEqual(http.requests[2].get_header("Authorization"), "Bearer new-token")

    def test_a_request_still_refused_after_a_refresh_is_an_error(self):
        http = FakeHTTP(403, {"AuthenticationResult": {"AccessToken": "new-token"}}, 403)
        with self.assertRaises(ApiError):
            client(http).run_dataset("run-1")
        self.assertEqual(len(http.requests), 3)

    def test_an_api_that_can_not_be_reached_is_said_plainly(self):
        # What a step on a node without internet access gets.
        unreachable = urllib.error.URLError("[Errno -2] Name or service not known")
        with self.assertRaises(ApiError) as raised:
            client(FakeHTTP(unreachable)).run_dataset("run-1")
        self.assertIn("could not reach api2.test", str(raised.exception))

    def test_without_a_refresh_token_a_refusal_is_an_error(self):
        with self.assertRaises(ApiError):
            client(FakeHTTP(401), refresh_token="").run_dataset("run-1")


if __name__ == "__main__":
    unittest.main()
