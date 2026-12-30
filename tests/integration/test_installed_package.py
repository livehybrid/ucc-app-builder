"""
The Splunk under test runs the package the release ships, not a second build.

CI downloads the `ucc_app_builder-splunk-app` artefact of the `splunk-app` job (the
tarball AppInspect vets and the tag's publish job attaches to the GitHub release),
installs it and passes its path as PACKAGE. The expected values are read from that
tarball with tarfile, never from the running app.

A second `build_agent_app.sh` run in the integration job makes the same version string
for the same commit (`<x.y.z>+<sha>`), so the version alone cannot tell the two apart.
`[install] build` is the build time ucc-gen stamps, so a rebuild differs there. The
byte-for-byte check of bin/ and default/ (app.conf aside: splunkd rewrites it on install)
catches anything changed between the artefact and the install.

The running app is read by routes that do not share anything with the tarball read: the
apps endpoint, the raw conf-app stanzas splunkd serves, and sha256sum in the container.
"""
from __future__ import annotations

import hashlib
import os
import tarfile

import pytest

from splunk_harness import APP, CONTAINER, Splunk, docker, package_app_conf

PACKAGE = os.environ.get("PACKAGE", "")


@pytest.fixture(scope="module")
def package():
    if not PACKAGE:
        if os.environ.get("CI"):
            pytest.fail("PACKAGE is not set in CI: the shipped tarball's path must be passed in")
        pytest.skip("PACKAGE not set (not testing a packaged tarball)")
    raw, conf = package_app_conf(PACKAGE)
    return {
        "raw": raw,
        "version": conf.get("launcher", "version"),
        "id_version": conf.get("id", "version"),
        "build": conf.get("install", "build"),
    }


@pytest.fixture(scope="module")
def splunk():
    return Splunk()


def test_package_declares_a_version_and_a_build(package):
    assert package["version"] and "+" in package["version"], f"{package['version']!r}: expected <x.y.z>+<sha>"
    assert package["id_version"] == package["version"], "[id] and [launcher] disagree inside the tarball"
    assert package["build"].isdigit(), f"[install] build {package['build']!r} is not a ucc-gen build stamp"


def test_app_reports_the_packaged_version(splunk, package):
    content = splunk.entries(f"/services/apps/local/{APP}")[0]["content"]
    assert content.get("version") == package["version"], (
        f"the running app reports {content.get('version')!r}, the shipped tarball declares {package['version']!r}")


def test_conf_app_stanzas_agree_with_the_package(splunk, package):
    for stanza in ("launcher", "id"):
        got = splunk.entries(f"/servicesNS/nobody/{APP}/configs/conf-app/{stanza}")[0]["content"].get("version")
        assert got == package["version"], f"[{stanza}] version {got!r}, the tarball declares {package['version']!r}"
    got = splunk.entries(f"/servicesNS/nobody/{APP}/configs/conf-app/install")[0]["content"].get("build")
    assert got == package["build"], (
        f"[install] build {got!r}, the shipped tarball's is {package['build']!r}: this is not the shipped package")


def _package_digests(tarball):
    """{path: sha256} of every file under bin/ and default/ in the package, except
    default/app.conf (splunkd rewrites that one on install)."""
    out = {}
    with tarfile.open(tarball, "r:gz") as tf:
        for m in tf.getmembers():
            rel = m.name.split("/", 1)[-1]
            if m.isfile() and rel.startswith(("bin/", "default/")) and rel != "default/app.conf":
                out[m.name] = hashlib.sha256(tf.extractfile(m).read()).hexdigest()
    return out


def test_installed_code_and_conf_files_are_the_packaged_bytes():
    if not PACKAGE:
        pytest.skip("PACKAGE not set")
    expected = _package_digests(PACKAGE)
    assert len(expected) > 10, f"only {len(expected)} files under bin/ and default/ in the package"
    out = docker("exec", "-i", "-u", "root", "-w", "/opt/splunk/etc/apps", CONTAINER,
                 "xargs", "-d", "\\n", "sha256sum", "--", input_text="\n".join(sorted(expected)) + "\n")
    installed = {line.split("  ", 1)[1]: line.split("  ", 1)[0] for line in out.splitlines() if "  " in line}
    differ = sorted(p for p in expected if installed.get(p) != expected[p])
    assert not differ, f"{len(differ)} installed files differ from the shipped package: {differ[:10]}"
