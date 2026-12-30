"""
L10: no API key the app is given ends up in a Splunk log file, an index, the app's files,
its job files or its KV collections.

The app holds provider keys two ways: Configuration -> AI Provider (UCC, encrypted into
storage/passwords) and the advisor's own key (ai_config save -> storage/passwords realm
ucc_app_builder). It sends them to the provider from the SPA's AI chat (/api/ai/chat) and
from the agent runner (agent_start spawns advisor_runner.py with the key in a 0600 request
file it should delete). This test gives it three long, distinctive keys, points base_url at
the mock provider (mock_llm.py, which records which key it was sent and refuses any key
containing REJECTED with 401), runs both routes with a good key and with a rejected key, then
looks for every key everywhere splunkd and the app write.

Runs last in the job (after splunk_smoke.py, whose agent_start check needs no key set).

Every "nothing found" has a positive control through the same route: a string that must be
there, and is. A key is never written into a search string as it stands (splunkd records
every search in _audit), so searches build each needle from two halves.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
import urllib.request

import pytest

from splunk_harness import APP, CONTAINER, Splunk

HERE = os.path.dirname(os.path.abspath(__file__))
MOCK_PORT = int(os.environ.get("MOCK_LLM_PORT", "18081"))
MOCK_LOCAL = f"http://127.0.0.1:{MOCK_PORT}"
MOCK_FROM_SPLUNK = f"http://host.docker.internal:{MOCK_PORT}/v1"
NS = f"/servicesNS/nobody/{APP}"
SETTINGS = f"{NS}/{APP}_settings/ai_provider"

SECRETS = {
    "AI_PROVIDER_KEY": "sk-or-hygiene-provider-T4k9Wq2Zm7Lp3Xv8",
    "REJECTED_KEY": "sk-or-hygiene-REJECTED-B6r1Ny5Hs8Qd2Gc7",
    "ADVISOR_KEY": "sk-or-hygiene-advisor-J3f7Mv9Kx2Pt6Rb4",
}
MODEL = "hygiene/chat-model-marker"
LOG_DIR = "/opt/splunk/var/log"
ETC = "/opt/splunk/etc"
JOB_DIR = f"/opt/splunk/var/run/{APP}"
CONTROL_LOG = f"{APP}/agent_start"  # splunkd_access.log records every call to the handler
COLLECTIONS = ("ucc_builder_files", "ucc_builder_apps", "ucc_agent_traces")


def _needle(text):
    """An eval expression whose value is `text`, without `text` appearing in it."""
    half = len(text) // 2
    return '"{}"."{}"'.format(text[:half], text[half:])


def _hits(splunk, base, needles):
    cases = ", ".join(f'like(_raw, "%".{_needle(text)}."%"), "{label}"' for label, text in needles.items())
    rows = splunk.search(f"search {base} | eval hit=case({cases}) | where isnotnull(hit) | stats count by hit",
                         earliest="-4h")
    return {r["hit"]: int(r["count"]) for r in rows}


def _grep(text, path):
    """Files under `path` holding `text` (fixed string), found in the container. The needle
    travels on stdin, never on a command line."""
    p = subprocess.run(["docker", "exec", "-i", "-u", "root", CONTAINER, "bash", "-c",
                        f"grep -r -a -F -l -f /dev/stdin {path}; test $? -le 1"],
                       input=text + "\n", capture_output=True, text=True, timeout=300)
    if p.returncode != 0:
        pytest.fail(f"grep under {path} failed ({p.returncode}): {p.stderr[-300:]}")
    return [ln for ln in p.stdout.splitlines() if ln.strip()]


def _mock(path, post=False):
    req = urllib.request.Request(MOCK_LOCAL + path, data=b"" if post else None, method="POST" if post else "GET")
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.load(r)


def _set_key(splunk, key):
    st, body = splunk.request("POST", SETTINGS, params={"output_mode": "json"}, data={
        "provider": "openrouter", "base_url": MOCK_FROM_SPLUNK, "model": MODEL, "api_key": key})
    assert st == 200, f"save AI Provider -> {st}: {body[:300]}"


def _run_agent(splunk, timeout=240):
    d = splunk.tool("agent_start", {"prompt": "hygiene probe: say hello"})
    assert d.get("job_id"), f"agent_start did not start a job: {d}"
    job, cursor, deadline = d["job_id"], 0, time.time() + timeout
    while time.time() < deadline:
        p = splunk.tool("agent_poll", {"job_id": job, "cursor": cursor})
        cursor = p.get("cursor", cursor)
        if p.get("running") is False:
            return job
        time.sleep(3)
    pytest.fail(f"agent job {job} did not finish in {timeout}s")


@pytest.fixture(scope="module")
def splunk():
    return Splunk()


@pytest.fixture(scope="module")
def run(splunk):
    mock = subprocess.Popen([sys.executable, os.path.join(HERE, "mock_llm.py"), str(MOCK_PORT)],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        for _ in range(50):
            try:
                _mock("/__mock/requests")
                break
            except OSError:
                time.sleep(0.2)
        d = splunk.tool("ai_config", {"action": "save", "ai_provider": "openrouter",
                                      "ai_base_url": MOCK_FROM_SPLUNK, "api_key": SECRETS["ADVISOR_KEY"]})
        assert d.get("ok") is True, f"ai_config save -> {d}"
        out = {"chat": {}, "jobs": {}}
        for label in ("AI_PROVIDER_KEY", "REJECTED_KEY"):
            _set_key(splunk, SECRETS[label])
            out["chat"][label] = splunk.proxy("/api/ai/chat", {"messages": [{"role": "user", "content": "hygiene"}]})
            out["jobs"][label] = _run_agent(splunk)
        out["requests"] = _mock("/__mock/requests")
        time.sleep(45)  # late lines, and _internal indexing the log files
        yield out
    finally:
        mock.kill()


def test_secrets_are_long_and_distinct():
    assert len(set(SECRETS.values())) == len(SECRETS)
    assert all(len(v) >= 24 for v in SECRETS.values())
    assert not any("%" in v or "_" in v or '"' in v for v in SECRETS.values()), "like() wildcards in a sentinel"


def test_each_key_was_really_used(run):
    # Precondition for every "nothing found" below: the app sent each provider key out
    # through both routes, so each had its chance to be logged.
    sent = [r["authorization"] for r in run["requests"] if r["path"].rstrip("/").endswith("/chat/completions")]
    for label in ("AI_PROVIDER_KEY", "REJECTED_KEY"):
        assert sent.count(f"Bearer {SECRETS[label]}") >= 2, (
            f"{label}: the AI chat and the agent run should both call the mock; {len(sent)} calls in all")
    assert "mock reply" in json.dumps(run["chat"]["AI_PROVIDER_KEY"]), f"good-key chat: {run['chat']['AI_PROVIDER_KEY']}"
    assert run["chat"]["REJECTED_KEY"].get("_http_error") == 401, f"rejected-key chat: {run['chat']['REJECTED_KEY']}"


def test_log_files_hold_the_apps_calls(run):
    assert _grep(CONTROL_LOG, LOG_DIR), f"positive control: no {CONTROL_LOG!r} under {LOG_DIR}"


@pytest.mark.parametrize("label", sorted(SECRETS))
def test_secret_is_in_no_log_file(run, label):
    found = _grep(SECRETS[label], LOG_DIR)
    assert not found, f"{label} is in {found}"


@pytest.mark.parametrize("label", sorted(SECRETS))
def test_secret_is_not_in_internal_or_audit(run, splunk, label):
    hits = _hits(splunk, "index=_internal OR index=_audit", {label: SECRETS[label], "CONTROL": CONTROL_LOG})
    assert hits.pop("CONTROL", 0) > 0, f"positive control: _internal holds no {CONTROL_LOG!r} line"
    assert not hits, f"in _internal or _audit: {hits}"


def test_no_secret_is_in_any_other_index(run, splunk):
    # index=* is every non-internal index; the control event goes in through splunkd too.
    marker = "hygiene-event-marker-Y8d3"
    st, body = splunk.request("POST", "/services/receivers/simple?index=main&sourcetype=hygiene_control",
                              json_body={"m": marker})
    assert st == 200, f"control event -> {st}: {body[:200]}"
    deadline, hits = time.time() + 120, {}
    while time.time() < deadline:
        hits = _hits(splunk, "index=*", {**SECRETS, "CONTROL": marker})
        if hits.get("CONTROL"):
            break
        time.sleep(5)
    assert hits.pop("CONTROL", 0) > 0, "positive control: the planted event never became searchable"
    assert not hits, f"in an event: {hits}"


def test_no_secret_in_clear_under_etc(run):
    # storage/passwords lives in etc/apps/<app>/local/passwords.conf, encrypted.
    assert _grep(MODEL, ETC), f"positive control: the saved model name is not under {ETC}"
    for label, secret in SECRETS.items():
        found = _grep(secret, ETC)
        assert not found, f"{label} is in clear in {found}"


def test_agent_job_files_hold_no_key(run):
    # The request file carrying the key is meant to be deleted by the runner; the events,
    # stderr and pid files stay for an hour.
    assert _grep("mock reply", JOB_DIR), f"positive control: no agent events with the mock's reply under {JOB_DIR}"
    for label, secret in SECRETS.items():
        found = _grep(secret, JOB_DIR)
        assert not found, f"{label} is in {found}"


def test_no_secret_in_the_kv_collections(run, splunk):
    def read():
        out = {}
        for c in COLLECTIONS:
            st, body = splunk.request("GET", f"{NS}/storage/collections/data/{c}", params={"output_mode": "json"})
            assert st == 200, f"KV {c} -> {st}"
            out[c] = body
        return out

    # The runner writes its trace row as it exits; give the KV store time to show it.
    deadline = time.time() + 120
    while True:
        rows = read()
        if any(j in rows["ucc_agent_traces"] for j in run["jobs"].values()) or time.time() > deadline:
            break
        time.sleep(5)
    traces = rows["ucc_agent_traces"]
    assert any(j in traces for j in run["jobs"].values()), (
        f"positive control: no trace row for this test's agent runs {sorted(run['jobs'].values())}; "
        f"rows: {[r.get('job_id') for r in json.loads(traces)]}")
    for label, secret in SECRETS.items():
        where = [c for c, body in rows.items() if secret in body]
        assert not where, f"{label} is in KV {where}"
