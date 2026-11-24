"""The Pennsieve API calls the app makes, as the person who started the run.

Only the standard library, so the image needs nothing installed.
"""

import base64
import json
import logging
import urllib.error
import urllib.parse
import urllib.request

log = logging.getLogger("apply-file-manifest")

# How many of a folder's children are asked for at a time.
PAGE = 100
# How many of a view's entries are asked for at a time (views-service's most).
VIEW_PAGE = 1000


class ApiError(Exception):
    """A request the API refused, with what it said."""


def _claims(token):
    """A JWT's claims, unverified: only read to find where to refresh it."""
    payload = token.split(".")[1]
    payload += "=" * (-len(payload) % 4)
    return json.loads(base64.urlsafe_b64decode(payload))


class Pennsieve:
    def __init__(self, api_host, api_host2, session_token, refresh_token="", opener=urllib.request.urlopen):
        self.api_host = api_host.rstrip("/")
        self.api_host2 = api_host2.rstrip("/")
        self.session_token = session_token
        self.refresh_token = refresh_token
        self._open = opener

    def _send(self, method, url, body=None, headers=None):
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(url, data=data, method=method, headers=headers or {})
        try:
            with self._open(req, timeout=60) as resp:
                text = resp.read().decode()
        except urllib.error.HTTPError:
            raise  # an answer from the API: the callers decide what it means
        except urllib.error.URLError as e:
            # No answer at all: no route out, or the name didn't resolve.
            host = urllib.parse.urlsplit(url).netloc
            raise ApiError(f"could not reach {host} ({e.reason}): does this compute node have internet access?") from e
        return json.loads(text) if text.strip() else {}

    def _request(self, method, url, body=None):
        """An authenticated request. The platform hands a step the session
        token it got when the run started, good for about an hour, and this
        step may run long after that (a person worked in the step before
        it). So a refused token is refreshed once and the request retried."""
        for attempt in (1, 2):
            headers = {"Authorization": f"Bearer {self.session_token}", "Accept": "application/json"}
            if body is not None:
                headers["Content-Type"] = "application/json"
            try:
                return self._send(method, url, body, headers)
            except urllib.error.HTTPError as e:
                detail = e.read().decode(errors="replace")[:300]
                if e.code in (401, 403) and attempt == 1 and self.refresh_token:
                    log.info("the session token was refused (%d); refreshing it", e.code)
                    self._refresh()
                    continue
                raise ApiError(f"{method} {url.split('?')[0]} -> {e.code}: {detail}") from e

    def _refresh(self):
        """Trade the refresh token for a new session token, at the Cognito
        user pool client the old one came from."""
        claims = _claims(self.session_token)
        region = claims["iss"].split("cognito-idp.")[1].split(".")[0]
        params = {"REFRESH_TOKEN": self.refresh_token}
        if claims.get("device_key"):
            params["DEVICE_KEY"] = claims["device_key"]
        try:
            result = self._send(
                "POST",
                f"https://cognito-idp.{region}.amazonaws.com/",
                {"AuthFlow": "REFRESH_TOKEN_AUTH", "ClientId": claims["client_id"], "AuthParameters": params},
                {
                    "Content-Type": "application/x-amz-json-1.1",
                    "X-Amz-Target": "AWSCognitoIdentityProviderService.InitiateAuth",
                },
            )
        except urllib.error.HTTPError as e:
            raise ApiError(f"the session token expired and could not be refreshed ({e.code})") from e
        self.session_token = result["AuthenticationResult"]["AccessToken"]

    def run_dataset(self, run_id):
        """The dataset of a workflow run."""
        run = self._request("GET", f"{self.api_host2}/compute/workflows/runs/{urllib.parse.quote(run_id)}")
        return run.get("datasetId", "")

    def view_entries(self, view_id, version):
        """A dataset view version's files: [{"cratePath", "sourcePath",
        "datasetId", ...}], where cratePath is the file's path in the view
        and sourcePath its path in the dataset."""
        base = f"{self.api_host2}/views/{urllib.parse.quote(str(view_id))}/versions/{int(version)}/entries"
        found, offset = [], 0
        while True:
            page = self._request("GET", f"{base}?offset={offset}&limit={VIEW_PAGE}").get("entries") or []
            found += page
            if len(page) < VIEW_PAGE:
                return found
            offset += VIEW_PAGE

    def children(self, dataset_id, folder_id):
        """What's in a folder (folder_id None: the top of the dataset):
        [{"id", "name", "folder"}]."""
        base = (
            f"{self.api_host}/packages/{urllib.parse.quote(folder_id)}"
            if folder_id
            else f"{self.api_host}/datasets/{urllib.parse.quote(dataset_id)}"
        )
        found, offset = [], 0
        while True:
            page = self._request("GET", f"{base}?limit={PAGE}&offset={offset}").get("children") or []
            for child in page:
                content = child["content"]
                found.append(
                    {"id": content["id"], "name": content["name"], "folder": content.get("packageType") == "Collection"}
                )
            if len(page) < PAGE:
                return found
            offset += PAGE

    # The three changes, sent as the Pennsieve web app sends them.

    def create_folder(self, dataset_id, name, parent_id):
        body = {"name": name, "dataset": dataset_id, "packageType": "Collection"}
        if parent_id:
            body["parent"] = parent_id
        return self._request("POST", f"{self.api_host}/packages", body)["content"]["id"]

    def rename(self, package_id, name):
        self._request("PUT", f"{self.api_host}/packages/{urllib.parse.quote(package_id)}", {"name": name})

    def move(self, package_id, destination_id):
        """Move into a folder (destination_id None: the top of the dataset).
        The API answers 200 even when it moved nothing, and says so in
        "failures"."""
        result = self._request(
            "POST", f"{self.api_host}/data/move", {"things": [package_id], "destination": destination_id}
        )
        if result.get("failures"):
            raise ApiError(f"the move was refused: {json.dumps(result['failures'])[:300]}")
