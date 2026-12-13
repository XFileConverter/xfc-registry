from __future__ import annotations

import hashlib
import json
import sys
import tomllib
import urllib.error
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import registry  # noqa: E402

ENTRY = {
    "id": "conv.pillow",
    "kind": "converter",
    "repo": "XFileConverter/xfc-conv-pillow",
    "description": "Raster images via Pillow",
    "tags": ["image"],
    "default": True,
    "platforms": ["linux", "macos", "windows"],
    "maintainers": ["LTaranowicz"],
}


def check(entry: dict[str, Any], stem: str = "conv.pillow") -> registry.Report:
    report = registry.Report()
    registry.check_entry(stem, entry, report)
    return report


def test_valid_entry() -> None:
    assert check(ENTRY).errors == []


def test_invalid_entries() -> None:
    assert check({**ENTRY, "id": "conv.other"}).errors  # file name mismatch
    assert check({**ENTRY, "kind": "format"}).errors  # id prefix doesn't fit kind
    assert check({**ENTRY, "repo": "XFileConverter/pillow"}).errors  # repo naming
    assert check({**ENTRY, "platforms": ["amiga"]}).errors
    assert check({**ENTRY, "default": "yes"}).errors
    report = registry.Report()
    registry.check_all({"conv.pillow": ENTRY, "conv.pillow2": {**ENTRY, "id": "conv.pillow2"}}, report)
    assert any("already registered" in e for e in report.errors)


def test_toml_roundtrip() -> None:
    entry = {**ENTRY, "description": 'Quotes " and \\ backslashes, ünïcödé'}
    assert tomllib.loads(registry.to_toml(entry)) == entry


ISSUE = """### Module id

conv.pillow

### Kind

converter

### Repository

https://github.com/XFileConverter/xfc-conv-pillow

### Description

Raster images
via Pillow

### Tags

image, Raster

### Platforms

- [X] linux
- [ ] macos
- [X] windows

### Install by default

No

### Maintainers

_No response_
"""


def test_entry_from_issue() -> None:
    entry = registry.entry_from_issue(ISSUE, author="someone")
    assert entry == {
        "id": "conv.pillow",
        "kind": "converter",
        "repo": "XFileConverter/xfc-conv-pillow",
        "description": "Raster images via Pillow",
        "tags": ["image", "raster"],
        "default": False,
        "platforms": ["linux", "windows"],
        "maintainers": ["someone"],
    }
    assert check(entry).errors == []


class FakeGitHub(registry.GitHub):
    """Serves one module with a stable release, a pre-release and a broken release."""

    def __init__(self) -> None:
        super().__init__()
        self.files: dict[str, bytes] = {}
        releases = []
        for tag, pre, broken in (("v1.1.0rc1", True, False), ("v1.0.0", False, False), ("v0.9.0", False, True)):
            version = tag[1:]
            manifest = {
                "id": "conv.pillow",
                "kind": "converter",
                "version": version,
                "prerelease": pre,
                "assets": {"module.zip": {"sha256": "ab" * 32}},
                "xfc": {
                    "formats": [{"id": "image/png", "extensions": ["png"], "label": "PNG"}],
                    "conversions": [{"from": ["image/png"], "to": ["xfc/raster"], "cost": 1}],
                },
            }
            mbytes = json.dumps(manifest).encode()
            msha = "00" * 32 if broken else hashlib.sha256(mbytes).hexdigest()
            sums = f"{'ab' * 32}  module.zip\n{msha}  xfc-manifest.json\n".encode()
            assets = []
            for name, data in (("module.zip", b"zip"), ("xfc-manifest.json", mbytes), ("SHA256SUMS", sums)):
                url = f"https://dl/{tag}/{name}"
                self.files[url] = data
                assets.append({"name": name, "browser_download_url": url, "url": f"api/{name}", "size": len(data)})
            releases.append(
                {
                    "tag_name": tag,
                    "draft": False,
                    "prerelease": pre,
                    "published_at": "2026-01-01T00:00:00Z",
                    "html_url": f"https://gh/{tag}",
                    "assets": assets,
                }
            )
        self.releases = releases

    def api(self, path: str) -> Any:
        if path.startswith("repos/XFileConverter/xfc-conv-pillow/releases"):
            return self.releases
        raise urllib.error.URLError("not found")

    def download(self, url: str) -> bytes:
        return self.files[url]


def test_build_index() -> None:
    entries = {"conv.pillow": ENTRY, "conv.gone": {**ENTRY, "id": "conv.gone", "repo": "XFileConverter/xfc-conv-gone"}}
    previous = {"modules": {"conv.gone": {"releases": [{"version": "0.1.0"}]}}}
    index, log = registry.build_index(entries, FakeGitHub(), previous)

    pillow = index["modules"]["conv.pillow"]
    assert [r["version"] for r in pillow["releases"]] == ["1.1.0rc1", "1.0.0"]  # broken one skipped
    assert any("checksum mismatch" in line for line in log)
    assert index["modules"]["conv.gone"]["releases"] == [{"version": "0.1.0"}]  # kept from previous
    assert index["modules"]["conv.gone"]["stale"] is True
    assert index["formats"]["image/png"]["declared_by"] == ["conv.pillow"]
    assert index["conversions"] == [
        {"module": "conv.pillow", "version": "1.0.0", "from": ["image/png"], "to": ["xfc/raster"], "cost": 1}
    ]


def test_check_runtime() -> None:
    ok = {"uv": {"version": "0.13.14"}, "python": {"minor": "3.13"}}
    report = registry.Report()
    registry.check_runtime(ok, report)
    assert not report.errors
    report = registry.Report()
    registry.check_runtime(
        {"uv": {"version": "latest"}, "python": {"minor": "3"}, "stub": {"version": "1"}, "x": {}}, report
    )
    assert len(report.errors) == 4
    report = registry.Report()
    registry.check_runtime(registry.load_runtime(), report)  # the real file
    assert not report.errors, report.errors


class FakeReleases:
    def __init__(self, fail: bool = False) -> None:
        self.fail = fail

    def api(self, path: str) -> Any:
        if self.fail:
            raise urllib.error.URLError("offline")
        if path == "repos/astral-sh/uv/releases/tags/0.13.14":
            return {
                "assets": [
                    {
                        "name": "uv-x86_64-unknown-linux-gnu.tar.gz",
                        "size": 3,
                        "browser_download_url": "u1",
                        "digest": "sha256:aa",
                    },
                    {"name": "uv-x86_64-pc-windows-msvc.zip", "size": 4, "browser_download_url": "u2"},
                    {"name": "uv-x86_64-pc-windows-msvc.zip.sha256", "size": 1, "browser_download_url": "u2s"},
                    {"name": "source.tar.gz", "size": 1, "browser_download_url": "s"},
                ]
            }
        if path == "repos/XFileConverter/xfc-launcher-stub/releases/tags/v0.1.0":
            return {
                "assets": [
                    {
                        "name": "xfc-launcher-x86_64-pc-windows-msvc.exe",
                        "size": 9,
                        "browser_download_url": "e",
                        "digest": "sha256:ee",
                    }
                ]
            }
        raise AssertionError(path)

    def download(self, url: str) -> bytes:
        assert url == "u2s"
        return b"BB  uv-x86_64-pc-windows-msvc.zip\n"


RUNTIME = {
    "uv": {"version": "0.13.14"},
    "python": {"minor": "3.13"},
    "stub": {"repo": "XFileConverter/xfc-launcher-stub", "version": "0.1.0"},
}


def test_build_runtime() -> None:
    rt = registry.build_runtime(RUNTIME, FakeReleases())  # type: ignore[arg-type]
    assert rt["python"] == {"minor": "3.13"}
    assert rt["uv"]["version"] == "0.13.14"
    assert rt["uv"]["assets"] == {
        "uv-x86_64-pc-windows-msvc.zip": {"url": "u2", "size": 4, "sha256": "bb"},
        "uv-x86_64-unknown-linux-gnu.tar.gz": {"url": "u1", "size": 3, "sha256": "aa"},
    }
    assert rt["stub"]["assets"]["xfc-launcher-x86_64-pc-windows-msvc.exe"]["sha256"] == "ee"


def test_build_index_keeps_previous_runtime() -> None:
    previous = {"modules": {}, "runtime": {"uv": {"version": "0.1.0"}}}
    index, log = registry.build_index({}, FakeReleases(fail=True), previous, RUNTIME)  # type: ignore[arg-type]
    assert index["runtime"] == {"uv": {"version": "0.1.0"}}
    assert any("runtime" in line for line in log)


def test_latest_release_by_version() -> None:
    def rel(version: str, pre: bool = False) -> dict[str, Any]:
        return {"version": version, "prerelease": pre, "manifest": {}}

    # API order is by date: a 0.1.x fix published after 0.2.0 must not count as the latest
    releases = [rel("0.3.0b1", True), rel("0.1.5"), rel("0.2.0"), rel("0.10.0a1", True)]
    assert registry.latest_release(releases)["version"] == "0.2.0"
    assert (
        registry.latest_release([rel("0.2.0rc1", True), rel("0.2.0b2", True), rel("0.1.9a1", True)])["version"]
        == "0.2.0rc1"
    )
    assert registry.latest_release([]) is None
    assert registry.version_key("0.2.0") > registry.version_key("0.2.0rc1") > registry.version_key("0.2.0b3")
    assert registry.version_key("0.10.0") > registry.version_key("0.9.9")
    assert registry.version_key("junk") < registry.version_key("0.0.0a0")
