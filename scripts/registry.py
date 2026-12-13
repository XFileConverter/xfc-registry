"""XFileConverter module registry tool (standard library only).

  registry.py validate [--online]        check modules/*.toml and runtime.toml (and, online, the
                                         repos' releases)
  registry.py build-index --out FILE     build index.json from the entries + GitHub releases
  registry.py from-issue                 turn a "Register a module" issue form into modules/<id>.toml

Set GITHUB_TOKEN to raise GitHub's API rate limit.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
import tomllib
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
MODULES_DIR = ROOT / "modules"
RUNTIME_FILE = ROOT / "runtime.toml"
UV_REPO = "astral-sh/uv"
INDEX_SCHEMA = 1
RELEASES_PER_MODULE = 10
API = "https://api.github.com"

KINDS = ("core", "manager", "entrypoint", "converter", "format", "library")
PLATFORMS = ("linux", "macos", "windows")
ENTRY_KEYS = ("id", "kind", "repo", "description", "tags", "default", "platforms", "deprecated", "maintainers")
_FIXED = {"core": ("xfc.core", "xfc-core"), "manager": ("xfc.manager", "xfc-manager")}
_NAMING = {
    "entrypoint": ("entry.", "xfc-"),
    "converter": ("conv.", "xfc-conv-"),
    "format": ("fmt.", "xfc-format-"),
    "library": ("lib.", "xfc-lib-"),
}
NAME_RE = re.compile(r"^[a-z][a-z0-9]*(?:-[a-z0-9]+)*$")
ID_RE = re.compile(r"^(?:xfc|entry|conv|fmt|lib)\.[a-z][a-z0-9]*(?:-[a-z0-9]+)*$")
REPO_RE = re.compile(r"^[A-Za-z0-9-]+/[A-Za-z0-9._-]+$")
USER_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})$")
TAG_RE = re.compile(r"^[a-z0-9][a-z0-9-]*$")
VERSION_RE = re.compile(r"^\d+\.\d+\.\d+$")
RELEASE_VERSION_RE = re.compile(r"^(\d+)\.(\d+)\.(\d+)(?:(a|b|rc)(\d+))?$")
MINOR_RE = re.compile(r"^3\.\d+$")


# --------------------------------------------------------------------------- entries


def expected_repo(kind: str, module_id: str) -> str | None:
    if kind in _FIXED:
        return _FIXED[kind][1] if module_id == _FIXED[kind][0] else None
    if kind not in _NAMING or not module_id.startswith(_NAMING[kind][0]):
        return None
    name = module_id[len(_NAMING[kind][0]) :]
    return _NAMING[kind][1] + name if NAME_RE.match(name) else None


@dataclass
class Report:
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    def error(self, where: str, msg: str) -> None:
        self.errors.append(f"{where}: {msg}")

    def warn(self, where: str, msg: str) -> None:
        self.warnings.append(f"{where}: {msg}")


def load_entries(directory: Path = MODULES_DIR) -> dict[str, dict[str, Any]]:
    entries = {}
    for path in sorted(directory.glob("*.toml")):
        with path.open("rb") as f:
            entries[path.stem] = tomllib.load(f)
    return entries


def check_entry(stem: str, entry: dict[str, Any], report: Report) -> None:
    where = f"modules/{stem}.toml"
    for key in entry.keys() - set(ENTRY_KEYS):
        report.warn(where, f"unknown key {key!r}")
    for key in ("id", "kind", "repo", "description"):
        if not isinstance(entry.get(key), str) or not entry[key].strip():
            report.error(where, f"{key!r} is required (string)")
    module_id, kind, repo = entry.get("id"), entry.get("kind"), entry.get("repo")
    if isinstance(module_id, str) and module_id != stem:
        report.error(where, f"file name must be {module_id}.toml")
    if kind not in KINDS:
        report.error(where, f"kind must be one of {', '.join(KINDS)}")
    elif isinstance(module_id, str):
        expected = expected_repo(kind, module_id)
        if expected is None:
            report.error(where, f"{module_id!r} is not a valid id for kind {kind!r}")
        elif isinstance(repo, str) and REPO_RE.match(repo) and repo.split("/")[1] != expected:
            report.error(where, f"repository for {module_id!r} must be named {expected!r}")
    if isinstance(repo, str) and not REPO_RE.match(repo):
        report.error(where, "repo must be 'owner/name'")
    for key, pattern in (("tags", TAG_RE), ("maintainers", USER_RE), ("platforms", None)):
        value = entry.get(key, [])
        if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
            report.error(where, f"{key!r} must be a list of strings")
            continue
        for v in value:
            if pattern and not pattern.match(v):
                report.error(where, f"invalid {key[:-1]} {v!r}")
            if key == "platforms" and v not in PLATFORMS:
                report.error(where, f"unknown platform {v!r}")
    if "platforms" not in entry:
        report.error(where, "'platforms' is required")
    if not isinstance(entry.get("default", False), bool):
        report.error(where, "'default' must be true or false")
    if not isinstance(entry.get("deprecated", False), (bool, str)):
        report.error(where, "'deprecated' must be false, true or a message")
    if not entry.get("maintainers"):
        report.warn(where, "no maintainers listed")


def check_all(entries: dict[str, dict[str, Any]], report: Report) -> None:
    seen: dict[str, str] = {}
    for stem, entry in entries.items():
        check_entry(stem, entry, report)
        repo = str(entry.get("repo", "")).lower()
        if repo in seen:
            report.error(f"modules/{stem}.toml", f"repo already registered by {seen[repo]}")
        seen[repo] = stem


# --------------------------------------------------------------------------- runtime.toml


def load_runtime(path: Path = RUNTIME_FILE) -> dict[str, Any]:
    with path.open("rb") as f:
        return tomllib.load(f)


def check_runtime(runtime: dict[str, Any], report: Report) -> None:
    """runtime.toml: [uv] version, [python] minor, optional [stub] repo + version."""
    where = "runtime.toml"
    unknown = set(runtime) - {"uv", "python", "stub"}
    if unknown:
        report.error(where, f"unknown sections: {', '.join(sorted(unknown))}")
    uv = runtime.get("uv")
    if not isinstance(uv, dict) or not VERSION_RE.match(str(uv.get("version", ""))):
        report.error(where, '[uv] needs version = "X.Y.Z"')
    py = runtime.get("python")
    if not isinstance(py, dict) or not MINOR_RE.match(str(py.get("minor", ""))):
        report.error(where, '[python] needs minor = "3.N"')
    stub = runtime.get("stub")
    if stub is not None:
        if not isinstance(stub, dict) or not VERSION_RE.match(str(stub.get("version", ""))):
            report.error(where, '[stub] needs version = "X.Y.Z"')
        elif not REPO_RE.match(str(stub.get("repo", ""))):
            report.error(where, '[stub] needs repo = "owner/name"')


# --------------------------------------------------------------------------- GitHub


class GitHub:
    def __init__(self, token: str | None = None) -> None:
        self.token = token

    def _request(self, url: str, accept: str) -> bytes:
        headers = {"Accept": accept, "User-Agent": "xfc-registry", "X-GitHub-Api-Version": "2022-11-28"}
        if self.token and url.startswith(API):
            headers["Authorization"] = f"Bearer {self.token}"
        with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=30) as resp:
            return resp.read()

    def api(self, path: str) -> Any:
        return json.loads(self._request(f"{API}/{path}", "application/vnd.github+json"))

    def download(self, url: str) -> bytes:
        return self._request(url, "application/octet-stream")


def _parse_sums(text: str) -> dict[str, str]:
    sums = {}
    for line in text.splitlines():
        if "  " in line:
            digest, name = line.split("  ", 1)
            sums[name.strip()] = digest.strip().lower()
    return sums


def fetch_releases(gh: GitHub, entry: dict[str, Any], log: list[str]) -> list[dict[str, Any]]:
    """Return the module's latest valid releases, newest first."""
    out = []
    for rel in gh.api(f"repos/{entry['repo']}/releases?per_page=30"):
        if rel.get("draft") or len(out) >= RELEASES_PER_MODULE:
            continue
        tag = rel["tag_name"]
        assets = {a["name"]: a for a in rel.get("assets", [])}
        if not {"module.zip", "xfc-manifest.json", "SHA256SUMS"} <= assets.keys():
            log.append(f"{entry['id']} {tag}: missing release assets, skipped")
            continue
        manifest_bytes = gh.download(assets["xfc-manifest.json"]["browser_download_url"])
        sums = _parse_sums(gh.download(assets["SHA256SUMS"]["browser_download_url"]).decode())
        manifest = json.loads(manifest_bytes)
        zip_sha = manifest.get("assets", {}).get("module.zip", {}).get("sha256")
        if (
            sums.get("xfc-manifest.json") != hashlib.sha256(manifest_bytes).hexdigest()
            or sums.get("module.zip") != zip_sha
        ):
            log.append(f"{entry['id']} {tag}: checksum mismatch, skipped")
            continue
        if manifest.get("id") != entry["id"] or manifest.get("kind") != entry["kind"]:
            log.append(f"{entry['id']} {tag}: manifest id/kind doesn't match the registry entry, skipped")
            continue
        if f"v{manifest.get('version')}" != tag:
            log.append(f"{entry['id']} {tag}: manifest version doesn't match the tag, skipped")
            continue
        out.append(
            {
                "version": manifest["version"],
                "tag": tag,
                "prerelease": bool(rel.get("prerelease") or manifest.get("prerelease")),
                "published_at": rel.get("published_at"),
                "url": rel.get("html_url"),
                "assets": {
                    name: {
                        "url": assets[name]["browser_download_url"],
                        "api_url": assets[name]["url"],
                        "size": assets[name]["size"],
                        "sha256": sums.get(name),
                    }
                    for name in ("module.zip", "xfc-manifest.json")
                },
                "manifest": manifest,
            }
        )
    return out


def _release_assets(gh: GitHub, repo: str, tag: str, keep: Any) -> dict[str, Any]:
    """{name: {url, size, sha256}} of the assets of ``repo``'s release ``tag`` that ``keep``
    accepts. The sha256 comes from GitHub's asset digest, else from a ``<name>.sha256`` asset."""
    rel = gh.api(f"repos/{repo}/releases/tags/{tag}")
    assets = {a["name"]: a for a in rel.get("assets", [])}
    out = {}
    for name, a in sorted(assets.items()):
        if not keep(name):
            continue
        digest = str(a.get("digest") or "")
        sha = digest.removeprefix("sha256:") if digest.startswith("sha256:") else None
        if sha is None and f"{name}.sha256" in assets:
            text = gh.download(assets[f"{name}.sha256"]["browser_download_url"]).decode()
            sha = text.split()[0].lower() if text.split() else None
        if not sha:
            raise ValueError(f"{repo} {tag}: no sha256 for {name}")
        out[name] = {"url": a["browser_download_url"], "size": a["size"], "sha256": sha}
    if not out:
        raise ValueError(f"{repo} {tag}: no matching assets")
    return out


def _uv_asset(name: str) -> bool:
    return name.startswith("uv-") and name.endswith((".tar.gz", ".zip"))


def _stub_asset(name: str) -> bool:
    return name.startswith("xfc-launcher") and name.endswith(".exe")


def build_runtime(runtime: dict[str, Any], gh: GitHub) -> dict[str, Any]:
    """The index's ``runtime`` section: uv and stub downloads with checksums, the Python minor."""
    uv_version = runtime["uv"]["version"]
    out: dict[str, Any] = {
        "uv": {"version": uv_version, "assets": _release_assets(gh, UV_REPO, uv_version, _uv_asset)},
        "python": {"minor": runtime["python"]["minor"]},
    }
    stub = runtime.get("stub")
    if stub:
        out["stub"] = {
            "version": stub["version"],
            "repo": stub["repo"],
            "assets": _release_assets(gh, stub["repo"], f"v{stub['version']}", _stub_asset),
        }
    return out


# --------------------------------------------------------------------------- index


def version_key(version: Any) -> tuple[int, ...]:
    """Sort key of a module version (``MAJOR.MINOR.PATCH`` + optional ``a|b|rcN``): a pre-release
    sorts before its final release; an unparsable version sorts before everything."""
    m = RELEASE_VERSION_RE.match(str(version))
    if not m:
        return (-1,)
    major, minor, patch, pre, num = m.groups()
    rank = {"a": 0, "b": 1, "rc": 2, None: 3}[pre]
    return (int(major), int(minor), int(patch), rank, int(num or 0))


def latest_release(releases: list[dict[str, Any]]) -> dict[str, Any] | None:
    """The highest stable release, else the highest pre-release (not the newest by date: a
    0.1.x fix published after 0.2.0 must not win)."""
    stable = [r for r in releases if not r.get("prerelease")]
    pool = stable or releases
    return max(pool, key=lambda r: version_key(r.get("version")), default=None)


def build_catalog(modules: dict[str, dict[str, Any]]) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Derived format catalog + conversion list, from each module's highest stable release
    (or highest pre-release if it has no stable one)."""
    formats: dict[str, dict[str, Any]] = {}
    conversions: list[dict[str, Any]] = []
    for module_id, mod in sorted(modules.items()):
        releases = [r for r in mod.get("releases", []) if isinstance(r.get("manifest"), dict)]
        latest = latest_release(releases)
        if latest is None:
            continue
        xfc = latest["manifest"].get("xfc", {})
        for fmt in xfc.get("formats", []):
            cat = formats.setdefault(fmt["id"], {"label": None, "internal": False, "extensions": [], "declared_by": []})
            if fmt.get("label") and (cat["label"] is None or len(fmt["label"]) > len(cat["label"])):
                cat["label"] = fmt["label"]
            cat["internal"] = cat["internal"] or bool(fmt.get("internal"))
            cat["extensions"] = sorted(set(cat["extensions"]) | set(fmt.get("extensions", [])))
            cat["declared_by"].append(module_id)
        for conv in xfc.get("conversions", []):
            conversions.append(
                {
                    "module": module_id,
                    "version": latest["version"],
                    "from": conv["from"],
                    "to": conv["to"],
                    "cost": conv.get("cost", 1),
                }
            )
    return dict(sorted(formats.items())), conversions


def build_index(
    entries: dict[str, dict[str, Any]],
    gh: GitHub,
    previous: dict[str, Any] | None = None,
    runtime: dict[str, Any] | None = None,
) -> tuple[dict[str, Any], list[str]]:
    log: list[str] = []
    prev_modules = (previous or {}).get("modules", {})
    modules = {}
    for module_id, entry in sorted(entries.items()):
        record = {k: entry[k] for k in ENTRY_KEYS if k in entry}
        try:
            record["releases"] = fetch_releases(gh, entry, log)
        except (urllib.error.URLError, OSError, ValueError, KeyError) as e:
            old = prev_modules.get(module_id, {}).get("releases")
            log.append(f"{module_id}: fetching releases failed ({e}); {'kept previous data' if old else 'no data'}")
            record["releases"] = old or []
            record["stale"] = True
        modules[module_id] = record
    formats, conversions = build_catalog(modules)
    index = {
        "schema": INDEX_SCHEMA,
        "generated_at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "modules": modules,
        "formats": formats,
        "conversions": conversions,
    }
    if runtime is not None:
        try:
            index["runtime"] = build_runtime(runtime, gh)
        except (urllib.error.URLError, OSError, ValueError, KeyError) as e:
            old = (previous or {}).get("runtime")
            log.append(f"runtime: fetching releases failed ({e}); {'kept previous data' if old else 'no data'}")
            if old:
                index["runtime"] = old
    return index, log


# --------------------------------------------------------------------------- issue form

ISSUE_FIELDS = {
    "module id": "id",
    "kind": "kind",
    "repository": "repo",
    "description": "description",
    "tags": "tags",
    "platforms": "platforms",
    "install by default": "default",
    "maintainers": "maintainers",
}


def parse_issue(body: str) -> dict[str, str]:
    """Parse a GitHub issue-form body ("### Label\\n\\nvalue" sections) into {label: value}."""
    sections: dict[str, str] = {}
    for chunk in re.split(r"^### ", body.replace("\r\n", "\n"), flags=re.M)[1:]:
        label, _, value = chunk.partition("\n")
        value = value.strip()
        sections[label.strip().lower()] = "" if value == "_No response_" else value
    return sections


def entry_from_issue(body: str, author: str) -> dict[str, Any]:
    raw = {ISSUE_FIELDS[k]: v for k, v in parse_issue(body).items() if k in ISSUE_FIELDS}

    def split(value: str) -> list[str]:
        return [v.strip().lstrip("@") for v in re.split(r"[,\s]+", value) if v.strip()]

    entry: dict[str, Any] = {
        "id": raw.get("id", "").strip(),
        "kind": raw.get("kind", "").strip(),
        "repo": raw.get("repo", "").strip().removeprefix("https://github.com/").strip("/"),
        "description": " ".join(raw.get("description", "").split()),
        "tags": split(raw.get("tags", "").lower()),
        "default": raw.get("default", "").strip().lower() == "yes",
        "platforms": [p for p in PLATFORMS if re.search(rf"^- \[[xX]\] {p}\s*$", raw.get("platforms", ""), re.M)],
        "maintainers": split(raw.get("maintainers", "")) or [author],
    }
    return entry


def to_toml(entry: dict[str, Any]) -> str:
    def value(v: Any) -> str:
        if isinstance(v, bool):
            return "true" if v else "false"
        if isinstance(v, list):
            return "[" + ", ".join(value(x) for x in v) + "]"
        return json.dumps(v, ensure_ascii=False)  # JSON strings are valid TOML basic strings

    return "".join(f"{k} = {value(entry[k])}\n" for k in ENTRY_KEYS if k in entry)


# --------------------------------------------------------------------------- commands


def cmd_validate(args: argparse.Namespace) -> int:
    entries = load_entries()
    report = Report()
    check_all(entries, report)
    runtime = load_runtime()
    check_runtime(runtime, report)
    if args.online and not report.errors:
        try:
            build_runtime(runtime, GitHub(os.environ.get("GITHUB_TOKEN")))
        except (urllib.error.URLError, OSError, ValueError, KeyError) as e:
            report.error("runtime.toml", f"releases not usable: {e}")
        gh = GitHub(os.environ.get("GITHUB_TOKEN"))
        for module_id, entry in entries.items():
            where = f"modules/{module_id}.toml"
            try:
                info = gh.api(f"repos/{entry['repo']}")
            except urllib.error.HTTPError as e:
                report.error(where, f"repository {entry['repo']} not reachable (HTTP {e.code})")
                continue
            if info.get("private"):
                report.error(where, "repository is private; the official registry only lists public modules")
            log: list[str] = []
            try:
                releases = fetch_releases(gh, entry, log)
            except (urllib.error.URLError, OSError, ValueError) as e:
                report.error(where, f"could not read releases: {e}")
                continue
            for line in log:
                report.warn(where, line)
            if not releases:
                report.warn(where, "no valid release yet; it will be listed without versions")
    for w in report.warnings:
        print(f"warning: {w}")
    for e in report.errors:
        print(f"error: {e}")
    print(f"{len(entries)} entr{'y' if len(entries) == 1 else 'ies'}, {len(report.errors)} error(s)")
    return 1 if report.errors else 0


def cmd_build_index(args: argparse.Namespace) -> int:
    previous = None
    if args.previous and args.previous.is_file():
        try:
            previous = json.loads(args.previous.read_text(encoding="utf-8"))
        except ValueError:
            previous = None
    index, log = build_index(load_entries(), GitHub(os.environ.get("GITHUB_TOKEN")), previous, load_runtime())
    for line in log:
        print(f"warning: {line}")
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(index, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    n_rel = sum(len(m["releases"]) for m in index["modules"].values())
    print(f"wrote {args.out}: {len(index['modules'])} modules, {n_rel} releases, {len(index['formats'])} formats")
    return 0


def cmd_from_issue(args: argparse.Namespace) -> int:
    body = os.environ.get("ISSUE_BODY", "") if args.body_file is None else args.body_file.read_text()
    entry = entry_from_issue(body, args.author)
    report = Report()
    module_id = entry["id"]
    if not ID_RE.match(module_id):
        report.error("Module id", f"{module_id!r} is not a valid module id (e.g. conv.pillow)")
    else:
        check_entry(module_id, entry, report)
    if report.errors:
        msg = "The registry entry could not be created:\n\n" + "\n".join(f"- {e}" for e in report.errors)
        msg += "\n\nPlease edit the issue to fix this; the check runs again automatically."
        if args.message_file:
            args.message_file.write_text(msg, encoding="utf-8")
        print(msg)
        return 1
    path = MODULES_DIR / f"{module_id}.toml"
    existed = path.exists()
    path.write_text(to_toml(entry), encoding="utf-8")
    print(f"{'updated' if existed else 'created'} {path.relative_to(ROOT)}")
    if gh_out := os.environ.get("GITHUB_OUTPUT"):
        with open(gh_out, "a", encoding="utf-8") as f:
            f.write(f"id={module_id}\naction={'update' if existed else 'add'}\n")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="XFileConverter registry tool")
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("validate", help="validate modules/*.toml")
    p.add_argument("--online", action="store_true", help="also check repositories and releases on GitHub")
    p.set_defaults(func=cmd_validate)
    p = sub.add_parser("build-index", help="build index.json")
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--previous", type=Path, help="previous index.json, reused for modules that fail to fetch")
    p.set_defaults(func=cmd_build_index)
    p = sub.add_parser("from-issue", help="create/update an entry from an issue form ($ISSUE_BODY)")
    p.add_argument("--author", required=True, help="GitHub login of the issue author")
    p.add_argument("--body-file", type=Path, help="read the issue body from a file instead of $ISSUE_BODY")
    p.add_argument("--message-file", type=Path, help="write a user-facing error message here on failure")
    p.set_defaults(func=cmd_from_issue)
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
