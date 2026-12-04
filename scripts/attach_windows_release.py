"""Attach verified Windows build artifacts to an existing GitHub draft."""

import argparse
import hashlib
import json
import os
import re
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import Request, urlopen


ASSET_LIMIT = 2**31


def checked_assets(directory: Path, tag: str) -> dict[Path, str]:
    manifest_path = directory / "pacs-perde-cuda.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    if manifest["version"] != tag or not manifest["parts"]:
        raise ValueError("CUDA manifest does not match the release tag")
    files: dict[Path, str | None] = {
        directory / "pacs-perde-setup.exe": None,
        manifest_path: None,
    }
    for index, part in enumerate(manifest["parts"], start=1):
        if part["name"] != f"pacs-perde-cuda.part{index:02d}":
            raise ValueError("Invalid CUDA part name or order")
        part_path = directory / part["name"]
        if part_path.stat().st_size != part["size"]:
            raise ValueError(f"Incorrect size for {part_path.name}")
        files[part_path] = part["sha256"]

    checksums = {}
    for path, expected in files.items():
        if not 0 < path.stat().st_size < ASSET_LIMIT:
            raise ValueError(f"{path.name} is outside the GitHub release asset size limit")
        with path.open("rb") as file:
            actual = hashlib.file_digest(file, "sha256").hexdigest()
        if expected is not None and actual != expected:
            raise ValueError(f"Incorrect checksum for {path.name}")
        checksums[path] = actual
    return checksums


def attach_assets(repository: str, draft_id: str, revision: str, tag: str, directory: Path) -> None:
    if not re.fullmatch(r"[\w.-]+/[\w.-]+", repository) or not re.fullmatch(r"[1-9][0-9]*", draft_id):
        raise ValueError("Invalid repository or release ID")
    if not re.fullmatch(r"[0-9a-f]{40}", revision) or not re.fullmatch(r"v[0-9]+\.[0-9]+\.[0-9]+", tag):
        raise ValueError("Invalid target commit or release tag")
    headers = {"Authorization": f"Bearer {os.environ['GH_TOKEN']}", "Accept": "application/vnd.github+json"}
    endpoint = f"repos/{repository}/releases/{draft_id}"
    with urlopen(Request(f"https://api.github.com/{endpoint}", headers=headers), timeout=30) as reply:
        release = json.load(reply)
    if not release["draft"] or release["tag_name"] != tag or release["target_commitish"] != revision:
        raise ValueError("The release must be a draft for the exact build commit and tag")

    files = checked_assets(directory, tag)
    existing = {asset["name"]: asset for asset in release["assets"]}
    if existing.keys() - {path.name for path in files}:
        raise ValueError("The release draft contains unexpected assets")
    for path, digest in files.items():
        size = path.stat().st_size
        expected = f"sha256:{digest}"
        asset = existing.get(path.name)
        if asset is None:
            url = f"https://uploads.github.com/{endpoint}/assets?{urlencode({'name': path.name})}"
            upload_headers = {**headers, "Content-Type": "application/octet-stream", "Content-Length": str(size)}
            with path.open("rb") as file:
                request = Request(url, data=file, headers=upload_headers, method="POST")
                with urlopen(request, timeout=180) as reply:
                    asset = json.load(reply)
        if asset["state"] != "uploaded" or asset["size"] != size or asset.get("digest") != expected:
            raise ValueError(f"GitHub did not verify the expected {path.name}")
        print(f"{path.name}  {size} bytes  {digest}", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--directory", required=True, type=Path)
    parser.add_argument("--draft-id", required=True)
    parser.add_argument("--tag", required=True)
    parser.add_argument("--revision", default=os.getenv("GITHUB_SHA"))
    args = parser.parse_args()
    attach_assets(os.environ["GITHUB_REPOSITORY"], args.draft_id, args.revision, args.tag, args.directory)
