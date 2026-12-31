"""
L7: upgrade from the latest GitHub release to this build keeps everything the app stores.

Flow (one module fixture, the order a real admin follows):
  1. Install the latest release's asset (ucc_app_builder.tar.gz) on a clean Splunk, restart.
  2. Through the RELEASE's own handlers, create the state the app keeps:
       - Configuration -> AI Provider (UCC settings handler): provider, base_url (the mock
         provider, tests/integration/mock_llm.py), models, temperatures, max_iterations and
         an API key, which UCC encrypts into storage/passwords;
       - the legacy advisor settings and its key (ai_config action=save -> [advisor] stanza +
         storage/passwords realm ucc_app_builder);
       - KV: a project (create_addon + write_file -> ucc_builder_files), a saved app
         (save_app -> ucc_builder_apps) and an agent run trace (agent_start against the mock
         -> ucc_agent_traces).
     Positive control: the release itself sends the stored key to the mock.
  3. Install this build's shipped package over it (apps/local update=true, as Splunk Web's
     "Upgrade app" does) and restart.

Oracles are outside the app's code where they can be: the mock's request log (which key
the new code sends), storage/passwords read raw, conf endpoints read raw, KV collections
read raw, and versions read from the two tarballs.

Skips (visibly) only when this build is the latest release's own commit (release_skip.py).
Not collected by `pytest tests/integration`; CI runs it in the splunk-upgrade job.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
import urllib.request

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, os.pardir, "integration"))

import release_skip  # noqa: E402
from splunk_harness import APP, Splunk, install_package, package_app_conf  # noqa: E402

REPO = os.environ.get("GITHUB_REPOSITORY", "livehybrid/ucc-app-builder")
PACKAGE = os.environ.get("PACKAGE", "")
MOCK_PORT = int(os.environ.get("MOCK_LLM_PORT", "18080"))
MOCK_LOCAL = f"http://127.0.0.1:{MOCK_PORT}"
# The Splunk container reaches the runner through --add-host (start_splunk.sh).
MOCK_FROM_SPLUNK = os.environ.get("MOCK_LLM_FROM_SPLUNK", f"http://host.docker.internal:{MOCK_PORT}/v1")

NS = f"/servicesNS/nobody/{APP}"
SETTINGS = f"{NS}/{APP}_settings/ai_provider"
UCC_REALM = f"__REST_CREDENTIAL__#{APP}#configs/conf-{APP}_settings"

UCC_KEY = "sk-or-upgrade-ucc-Q7m2Lx9Vt4Rk8Wz3"
ADVISOR_KEY = "sk-or-upgrade-advisor-H5n8Pd2Jc6Ys1Bf4"
UCC_FIELDS = {
    "provider": "openrouter",
    "base_url": MOCK_FROM_SPLUNK,
    "model": "upgrade/chat-model",
    "temperature": "0.42",
    "build_model": "upgrade/build-model",
    "build_temperature": "0.07",
    "completion_model": "upgrade/completion-model",
    "completion_temperature": "0.11",
    "max_iterations": "17",
}
ADVISOR_FIELDS = {"ai_provider": "openrouter", "ai_model": "upgrade/advisor-model",
                  "ai_base_url": MOCK_FROM_SPLUNK, "temperature": "0.33", "max_steps": "23"}
PROJECT_ID = "ta_upgrade_probe"
GLOBAL_CONFIG = json.dumps({"meta": {"name": PROJECT_ID, "displayName": "Upgrade probe",
                                     "version": "2.3.4", "schemaVersion": "0.0.3"}})
SAVED_FILES = [{"path": f"{PROJECT_ID}/globalConfig.json", "content": GLOBAL_CONFIG},
               {"path": f"{PROJECT_ID}/README.md", "content": "# Upgrade probe\nkept across upgrades\n"}]
COLLECTIONS = ("ucc_builder_files", "ucc_builder_apps", "ucc_agent_traces")


# ---------------------------------------------------------------- helpers

def _gh(path, accept="application/vnd.github+json"):
    headers = {"Accept": accept, "User-Agent": "ucc-app-builder-upgrade-test"}
    if os.environ.get("GITHUB_TOKEN"):
        headers["Authorization"] = "Bearer " + os.environ["GITHUB_TOKEN"]
    return urllib.request.urlopen(urllib.request.Request("https://api.github.com" + path, headers=headers),
                                  timeout=300)


def _download_release(dest_dir):
    rel = json.load(_gh(f"/repos/{REPO}/releases/latest"))
    assets = [a for a in rel.get("assets", []) if a["name"] == "ucc_app_builder.tar.gz"]
    assert assets, f"release {rel.get('tag_name')} has no ucc_app_builder.tar.gz asset"
    path = os.path.join(dest_dir, "release.tar.gz")
    with _gh(f"/repos/{REPO}/releases/assets/{assets[0]['id']}", accept="application/octet-stream") as r, \
            open(path, "wb") as fh:
        while True:
            chunk = r.read(1 << 20)
            if not chunk:
                break
            fh.write(chunk)
    return rel["tag_name"], path


def mock_requests():
    with urllib.request.urlopen(MOCK_LOCAL + "/__mock/requests", timeout=30) as r:
        return json.load(r)


def mock_reset():
    urllib.request.urlopen(urllib.request.Request(MOCK_LOCAL + "/__mock/reset", data=b"", method="POST"),
                           timeout=30).read()


def _start_mock():
    proc = subprocess.Popen([sys.executable, os.path.join(HERE, os.pardir, "integration", "mock_llm.py"),
                             str(MOCK_PORT)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    for _ in range(50):
        try:
            mock_requests()
            return proc
        except OSError:
            time.sleep(0.2)
    proc.kill()
    raise AssertionError("mock provider did not start")


def running_version(splunk):
    return splunk.entries(f"/services/apps/local/{APP}")[0]["content"].get("version")


def raw_conf(splunk, stanza):
    return splunk.entries(f"{NS}/configs/conf-{APP}_settings/{stanza}")[0]["content"]


def app_passwords(splunk):
    """{(realm, username): clear_password} for this app's storage/passwords, read raw."""
    out = {}
    for e in splunk.entries(f"{NS}/storage/passwords"):
        c = e["content"]
        if c.get("realm") in (APP, UCC_REALM):
            out[(c.get("realm"), c.get("username"))] = c.get("clear_password") or ""
    return out


def kv_rows(splunk, collection):
    st, body = splunk.request("GET", f"{NS}/storage/collections/data/{collection}", params={"output_mode": "json"})
    assert st == 200, f"KV {collection} -> {st}: {body[:200]}"
    return json.loads(body)


def chat_through_app(splunk):
    """The SPA's AI chat (/api/ai/chat via the native proxy): the app reads base_url and the
    stored key from Configuration -> AI Provider and calls the provider."""
    return splunk.proxy("/api/ai/chat", {"messages": [{"role": "user", "content": "upgrade probe"}]})


def run_agent(splunk, prompt, timeout=240):
    d = splunk.tool("agent_start", {"prompt": prompt})
    assert d.get("job_id"), f"agent_start did not start a job: {d}"
    job, cursor, deadline, events = d["job_id"], 0, time.time() + timeout, []
    while time.time() < deadline:
        p = splunk.tool("agent_poll", {"job_id": job, "cursor": cursor})
        events += p.get("events") or []
        cursor = p.get("cursor", cursor)
        if p.get("running") is False or p.get("done"):
            return job, events
        time.sleep(3)
    raise AssertionError(f"agent job {job} did not finish in {timeout}s; events: {events[-5:]}")


def _snapshot(splunk):
    return {
        "version": running_version(splunk),
        "ucc_conf": raw_conf(splunk, "ai_provider"),
        "advisor_conf": raw_conf(splunk, "advisor"),
        "passwords": app_passwords(splunk),
        "kv": {c: kv_rows(splunk, c) for c in COLLECTIONS},
    }


# ---------------------------------------------------------------- the upgrade

@pytest.fixture(scope="module")
def upgrade():
    release_skip.skip_if_build_is_release()
    if not PACKAGE:
        pytest.fail("PACKAGE (this build's shipped tarball) is not set")
    splunk = Splunk()
    work = tempfile.mkdtemp(prefix="upgrade-")
    tag, release_pkg = _download_release(work)
    mock = _start_mock()
    try:
        install_package(splunk, release_pkg)
        rel_version = running_version(splunk)

        st, body = splunk.request("POST", SETTINGS, params={"output_mode": "json"},
                                  data={**UCC_FIELDS, "api_key": UCC_KEY})
        assert st == 200, f"release: save AI Provider -> {st}: {body[:300]}"
        d = splunk.tool("ai_config", {"action": "save", **ADVISOR_FIELDS, "api_key": ADVISOR_KEY})
        assert d.get("ok") is True, f"release: ai_config save -> {d}"
        d = splunk.tool("create_addon", {"name": "upgrade_probe", "version": "2.3.4"})
        assert d.get("appId") == PROJECT_ID, f"release: create_addon -> {d}"
        d = splunk.tool("write_file", {"path": "globalConfig.json", "content": GLOBAL_CONFIG})
        assert d.get("ok") is True, f"release: write_file -> {d}"
        d = splunk.tool("save_app", {"appId": PROJECT_ID, "name": "Upgrade probe", "version": "2.3.4",
                                     "files": SAVED_FILES})
        assert d.get("ok") is True, f"release: save_app -> {d}"

        mock_reset()
        release_chat = chat_through_app(splunk)
        release_chat_calls = mock_requests()
        release_job, release_events = run_agent(splunk, "upgrade probe: say hello")
        release_agent_calls = [r for r in mock_requests() if r not in release_chat_calls]
        # The runner persists the trace to KV as it finishes; wait until the release lists it.
        for _ in range(30):
            if release_job in [t.get("job_id") for t in splunk.tool("agent_traces", {}).get("traces") or []]:
                break
            time.sleep(2)
        before = _snapshot(splunk)

        install_package(splunk, PACKAGE, update=True)
        mock_reset()
        yield {
            "splunk": splunk, "tag": tag,
            "release_tar_version": package_app_conf(release_pkg)[1].get("launcher", "version"),
            "build_tar_version": package_app_conf(PACKAGE)[1].get("launcher", "version"),
            "release_running_version": rel_version,
            "release_chat": release_chat, "release_chat_calls": release_chat_calls,
            "release_job": release_job, "release_events": release_events,
            "release_agent_calls": release_agent_calls,
            "before": before, "after": _snapshot(splunk),
        }
    finally:
        mock.kill()


def _auth(calls):
    return [c["authorization"] for c in calls if c["path"].rstrip("/").endswith("/chat/completions")]


# ---------------------------------------------------------------- tests

def test_each_version_was_really_installed(upgrade):
    u = upgrade
    assert u["release_running_version"] == u["release_tar_version"], (
        f"after installing {u['tag']} Splunk ran {u['release_running_version']!r}, "
        f"the release asset declares {u['release_tar_version']!r}")
    assert u["after"]["version"] == u["build_tar_version"], (
        f"after the upgrade Splunk runs {u['after']['version']!r}, this build declares {u['build_tar_version']!r}")
    assert u["release_tar_version"] != u["build_tar_version"], "the release and this build carry the same version"


def test_release_used_its_stored_key_positive_control(upgrade):
    # Without this, "the new code sends the key" below could pass on a broken mock path.
    assert _auth(upgrade["release_chat_calls"]) == [f"Bearer {UCC_KEY}"], (
        f"the release's AI chat did not reach the mock with its stored key: {upgrade['release_chat']}")
    assert f"Bearer {UCC_KEY}" in _auth(upgrade["release_agent_calls"]), (
        f"the release's agent run never called the mock with the stored key; events: {upgrade['release_events'][-5:]}")


def test_ai_provider_settings_survive(upgrade):
    before, after = upgrade["before"]["ucc_conf"], upgrade["after"]["ucc_conf"]
    for field, value in UCC_FIELDS.items():
        assert before.get(field) == value, f"release did not store {field}: {before.get(field)!r}"
        assert after.get(field) == value, f"{field} after the upgrade: {after.get(field)!r}, stored {value!r}"
    assert UCC_KEY not in json.dumps(after), "the AI Provider key is in clear in the conf after the upgrade"


def test_advisor_settings_survive(upgrade):
    after = upgrade["after"]["advisor_conf"]
    for field, value in ADVISOR_FIELDS.items():
        assert after.get(field) == value, f"[advisor] {field} after the upgrade: {after.get(field)!r}, stored {value!r}"


def test_stored_keys_survive_unchanged_in_storage_passwords(upgrade):
    before, after = upgrade["before"]["passwords"], upgrade["after"]["passwords"]
    assert after.get((APP, "openrouter_api_key")) == ADVISOR_KEY, "the advisor key is gone or changed"
    # solnlib keeps a UCC credential as numbered entries (ai_provider``splunk_cred_sep``1, a
    # marker entry after it), so look for the key in any entry of the realm.
    ucc = {k: v for k, v in after.items() if k[0] == UCC_REALM}
    assert any(UCC_KEY in v for v in ucc.values()), (
        f"the AI Provider key is in no storage/passwords entry after the upgrade: {sorted(ucc)}")
    assert sorted(after) == sorted(before), f"credential entries changed: before {sorted(before)}, after {sorted(after)}"
    assert after == before, "a stored credential decrypts to a different value after the upgrade"


def test_new_code_sends_the_stored_key_without_it_being_reentered(upgrade):
    splunk = upgrade["splunk"]
    mock_reset()
    d = chat_through_app(splunk)
    calls = _auth(mock_requests())
    assert calls == [f"Bearer {UCC_KEY}"], f"the upgraded app's AI chat sent {calls!r}; response {str(d)[:300]}"
    assert "mock reply" in json.dumps(d), f"the upgraded app's AI chat did not return the provider reply: {str(d)[:300]}"


def test_new_code_reports_the_advisor_settings_and_key(upgrade):
    d = upgrade["splunk"].tool("ai_config", {"action": "get"})
    assert (d.get("keySet") or {}).get("openrouter") is True, f"advisor key not seen by the new code: {d}"
    assert (d.get("settings") or {}).get("ai_model") == ADVISOR_FIELDS["ai_model"], f"{d}"


def test_saved_app_survives_and_loads(upgrade):
    d = upgrade["splunk"].tool("load_app", {"appId": PROJECT_ID})
    assert d.get("found") is True, f"saved app not found after the upgrade: {str(d)[:300]}"
    got = {f["path"]: f["content"] for f in d.get("files") or []}
    assert got == {f["path"]: f["content"] for f in SAVED_FILES}, f"saved files changed: {sorted(got)}"


def test_project_files_survive(upgrade):
    d = upgrade["splunk"].tool("read_file", {"path": "globalConfig.json"})
    assert d.get("found") is True and d.get("content") == GLOBAL_CONFIG, f"project file after the upgrade: {str(d)[:300]}"


def test_agent_trace_survives(upgrade):
    d = upgrade["splunk"].tool("agent_traces", {})
    ids = [t.get("job_id") for t in d.get("traces") or []]
    assert upgrade["release_job"] in ids, f"the release's run trace is not listed after the upgrade: {ids}"
    d = upgrade["splunk"].tool("agent_trace", {"job_id": upgrade["release_job"]})
    assert d.get("found") is True or d.get("trace"), f"agent_trace for the release's run: {str(d)[:300]}"


def test_kv_rows_survive_unchanged(upgrade):
    before, after = upgrade["before"]["kv"], upgrade["after"]["kv"]
    for c in COLLECTIONS:
        assert before[c], f"the release wrote nothing to {c}: the test seeded no state there"
        b = sorted(json.dumps(r, sort_keys=True) for r in before[c])
        a = sorted(json.dumps(r, sort_keys=True) for r in after[c])
        assert a == b, f"{c}: {len(before[c])} rows before, {len(after[c])} after, or their contents changed"
