"""Small stdlib Splunk REST + Docker helper for the integration tests in this directory.

The Splunk under test is the `splunk` container CI starts (tests/integration/splunk_docker.sh),
reached on the management port. Nothing here imports the app's own code: every read goes
through splunkd's REST API or the container's file system.
"""
from __future__ import annotations

import configparser
import io
import json
import os
import ssl
import subprocess
import tarfile
import time
import urllib.error
import urllib.parse
import urllib.request

APP = "ucc_app_builder"
CONTAINER = os.environ.get("SPLUNK_CONTAINER", "splunk")
HOST = os.environ.get("SPLUNK_HOST", "127.0.0.1")
PORT = os.environ.get("SPLUNK_PORT", "8089")
USER = os.environ.get("SPLUNK_USER", "admin")
PASSWORD = os.environ.get("SPLUNK_PASSWORD", "")
BASE = f"https://{HOST}:{PORT}"

_CTX = ssl.create_default_context()
_CTX.check_hostname = False
_CTX.verify_mode = ssl.CERT_NONE


class Splunk:
    """Basic-auth REST client. request() never raises on an HTTP status."""

    def request(self, method, path, params=None, data=None, json_body=None, timeout=120):
        url = BASE + path
        if params:
            url += ("&" if "?" in url else "?") + urllib.parse.urlencode(params)
        body = None
        headers = {}
        if json_body is not None:
            body = json.dumps(json_body).encode()
            headers["Content-Type"] = "application/json"
        elif data is not None:
            body = urllib.parse.urlencode(data).encode()
        req = urllib.request.Request(url, data=body, method=method, headers=headers)
        import base64
        req.add_header("Authorization", "Basic " + base64.b64encode(f"{USER}:{PASSWORD}".encode()).decode())
        try:
            with urllib.request.urlopen(req, context=_CTX, timeout=timeout) as r:
                return r.status, r.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as e:
            return e.code, e.read().decode("utf-8", "replace")

    def entries(self, path, **params):
        st, body = self.request("GET", path, params={"output_mode": "json", "count": "0", **params})
        assert st == 200, f"GET {path} -> {st}: {body[:300]}"
        return json.loads(body).get("entry", [])

    def tool(self, endpoint, body):
        """POST a JSON body to one of the app's REST handlers (/services/ucc_app_builder/<x>)."""
        st, text = self.request("POST", f"/services/{APP}/{endpoint}", json_body=body)
        try:
            out = json.loads(text)
        except ValueError:
            out = {"_raw": text[:300]}
        if st >= 400:
            out.setdefault("_http_error", st)
        return out

    def proxy(self, api_path, body=None):
        """Call the SPA's native /api handler the way ui_loader.js does (path in `p`)."""
        path = f"/services/{APP}/proxy?p=" + urllib.parse.quote(api_path, safe="")
        if body is None:
            st, text = self.request("GET", path)
        else:
            st, text = self.request("POST", path, json_body=body)
        try:
            out = json.loads(text)
        except ValueError:
            out = {"_raw": text[:300]}
        if isinstance(out, dict) and st >= 400:
            out.setdefault("_http_error", st)
        return out

    def search(self, spl, earliest="-4h", count=0):
        st, body = self.request("POST", "/services/search/jobs/export", data={
            "search": spl if spl.lstrip().startswith(("search", "|")) else "search " + spl,
            "earliest_time": earliest, "output_mode": "json", "count": str(count)}, timeout=300)
        assert st == 200, f"search -> {st}: {body[:300]}"
        rows = []
        for line in body.splitlines():
            line = line.strip()
            if not line:
                continue
            obj = json.loads(line)
            if obj.get("result") is not None:
                rows.append(obj["result"])
        return rows


def wait_ready(splunk, timeout=600):
    """splunkd answers, then the KV store is ready and an app collection reads three times
    in a row (Splunk 10.6 can report ready while collection reads still 503)."""
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            st, _ = splunk.request("GET", "/services/server/info", timeout=15)
        except OSError:
            st = 0
        if st == 200:
            break
        time.sleep(5)
    else:
        raise AssertionError("splunkd never answered /services/server/info")
    good = 0
    while time.time() < deadline:
        try:
            st, body = splunk.request("GET", "/services/kvstore/status", params={"output_mode": "json"}, timeout=15)
            ready = st == 200 and json.loads(body)["entry"][0]["content"].get("current", {}).get("status") == "ready"
            if ready and app_installed(splunk):
                st, _ = splunk.request("GET", f"/servicesNS/nobody/{APP}/storage/collections/data/ucc_builder_apps",
                                       params={"output_mode": "json"}, timeout=15)
                ready = st == 200
        except (OSError, ValueError, KeyError, IndexError):
            ready = False
        good = good + 1 if ready else 0
        if good >= 3:
            return
        time.sleep(5)
    raise AssertionError("the KV store never became ready")


def app_installed(splunk):
    st, _ = splunk.request("GET", f"/services/apps/local/{APP}", params={"output_mode": "json"})
    return st == 200


def docker(*args, input_text=None, timeout=300):
    p = subprocess.run(["docker", *args], input=input_text, capture_output=True, text=True, timeout=timeout)
    assert p.returncode == 0, f"docker {' '.join(args[:3])} failed ({p.returncode}): {p.stderr[-400:]}"
    return p.stdout


def install_package(splunk, tarball, update=False):
    """Install a tarball the way an admin does (REST apps/local, splunkd untars it), restart."""
    docker("cp", tarball, f"{CONTAINER}:/tmp/app_under_test.tgz")
    docker("exec", "-u", "root", CONTAINER, "chmod", "644", "/tmp/app_under_test.tgz")
    data = {"name": "/tmp/app_under_test.tgz", "filename": "true"}
    if update:
        data["update"] = "true"
    st, body = splunk.request("POST", "/services/apps/local", params={"output_mode": "json"}, data=data)
    assert st in (200, 201), f"install {os.path.basename(tarball)} -> {st}: {body[:400]}"
    restart(splunk)


def restart(splunk):
    docker("restart", CONTAINER, timeout=600)
    wait_ready(splunk)


def package_app_conf(tarball):
    """(raw bytes, parsed ConfigParser) of default/app.conf inside a package, read with tarfile."""
    with tarfile.open(tarball, "r:gz") as tf:
        member = tf.getmember(f"{APP}/default/app.conf")
        raw = tf.extractfile(member).read()
    cp = configparser.ConfigParser(interpolation=None, strict=False)
    cp.read_string(raw.decode("utf-8"))
    return raw, cp
