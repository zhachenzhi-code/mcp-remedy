"""Release preflight verification: immutable-SHA CI gate and distribution version consistency.

Pure standard library (Python 3.10+ with optional tomli fallback on 3.10).
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import tarfile
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

try:
    import tomllib
except ModuleNotFoundError:  # pragma: no cover - Python 3.10 fallback
    import tomli as tomllib  # type: ignore[no-redef]

_SHA40_RE = re.compile(r"^[0-9a-f]{40}$")
_INIT_VERSION_RE = re.compile(r'^__version__\s*=\s*"([^"]+)"\s*$', re.MULTILINE)


class ReleaseGateError(RuntimeError):
    """Structured release gate failure carrying a stable machine reason code."""

    def __init__(self, reason_code: str, message: str) -> None:
        self.reason_code = reason_code
        super().__init__(message)


def _metadata_version(metadata_text: str) -> str | None:
    for line in metadata_text.splitlines():
        if line.startswith("Version:"):
            return line.split(":", 1)[1].strip()
    return None


def verify_distribution_versions(
    *,
    repo_root: Path,
    dist_dir: Path,
    tag: str | None = None,
) -> dict[str, Any]:
    """Verify pyproject.toml, __init__.py, wheel METADATA, sdist PKG-INFO, and optional tag match."""
    pyproject_path = repo_root / "pyproject.toml"
    init_path = repo_root / "src" / "mcp_remedy" / "__init__.py"
    if not pyproject_path.is_file():
        raise ReleaseGateError("missing_pyproject", f"Not found: {pyproject_path}")
    if not init_path.is_file():
        raise ReleaseGateError("missing_init", f"Not found: {init_path}")

    pyproject = tomllib.loads(pyproject_path.read_text(encoding="utf-8"))
    project_version = str(pyproject.get("project", {}).get("version", "")).strip()
    if not project_version:
        raise ReleaseGateError("missing_project_version", "pyproject.toml has no [project].version")

    init_match = _INIT_VERSION_RE.search(init_path.read_text(encoding="utf-8"))
    init_version = init_match.group(1).strip() if init_match else ""
    if init_version != project_version:
        raise ReleaseGateError(
            "init_version_mismatch",
            f"__init__.py version ({init_version!r}) != pyproject.toml version ({project_version!r})",
        )

    if tag is not None and tag.strip():
        expected_tag = f"v{project_version}"
        if tag.strip() != expected_tag:
            raise ReleaseGateError(
                "tag_version_mismatch",
                f"Release tag ({tag.strip()!r}) != expected tag ({expected_tag!r})",
            )

    wheels = sorted(dist_dir.glob("*.whl"))
    sdists = sorted(dist_dir.glob("*.tar.gz"))
    if len(wheels) != 1:
        raise ReleaseGateError(
            "unexpected_wheel_count",
            f"Expected exactly 1 wheel in {dist_dir}, found {len(wheels)}",
        )
    if len(sdists) != 1:
        raise ReleaseGateError(
            "unexpected_sdist_count",
            f"Expected exactly 1 sdist in {dist_dir}, found {len(sdists)}",
        )

    wheel_path = wheels[0]
    sdist_path = sdists[0]

    wheel_version: str | None = None
    with zipfile.ZipFile(wheel_path) as zf:
        meta_names = [n for n in zf.namelist() if n.endswith(".dist-info/METADATA")]
        if len(meta_names) != 1:
            raise ReleaseGateError(
                "invalid_wheel_metadata",
                f"Expected 1 METADATA file in {wheel_path.name}, found {len(meta_names)}",
            )
        wheel_version = _metadata_version(zf.read(meta_names[0]).decode("utf-8"))
    if wheel_version != project_version:
        raise ReleaseGateError(
            "wheel_version_mismatch",
            f"Wheel METADATA version ({wheel_version!r}) != pyproject.toml version ({project_version!r})",
        )

    sdist_version: str | None = None
    with tarfile.open(sdist_path, "r:gz") as tf:
        pkg_infos = [
            m for m in tf.getmembers() if m.isfile() and m.name.count("/") == 1 and m.name.endswith("/PKG-INFO")
        ]
        if len(pkg_infos) != 1:
            raise ReleaseGateError(
                "invalid_sdist_metadata",
                f"Expected 1 top-level PKG-INFO in {sdist_path.name}, found {len(pkg_infos)}",
            )
        extracted = tf.extractfile(pkg_infos[0])
        if extracted is not None:
            sdist_version = _metadata_version(extracted.read().decode("utf-8"))
    if sdist_version != project_version:
        raise ReleaseGateError(
            "sdist_version_mismatch",
            f"Sdist PKG-INFO version ({sdist_version!r}) != pyproject.toml version ({project_version!r})",
        )

    return {
        "ok": True,
        "version": project_version,
        "tag": tag.strip() if tag and tag.strip() else None,
        "wheel": wheel_path.name,
        "sdist": sdist_path.name,
    }


def evaluate_ci_runs(
    runs: Sequence[Mapping[str, Any]],
    *,
    target_sha: str,
    workflow: str = "ci.yml",
) -> dict[str, Any]:
    """Evaluate GitHub Actions workflow_runs strictly against an immutable 40-char commit SHA."""
    sha = target_sha.strip().lower()
    if not _SHA40_RE.fullmatch(sha):
        raise ReleaseGateError(
            "invalid_sha",
            f"Commit SHA must be an immutable 40-character hex SHA, got {target_sha!r}",
        )

    matching = [
        run
        for run in runs
        if isinstance(run, Mapping) and str(run.get("head_sha", "")).strip().lower() == sha
    ]
    if not matching:
        raise ReleaseGateError(
            "no_ci_run_for_sha",
            f"No {workflow} run found for immutable commit SHA {sha}. "
            "Runs from other commits are never accepted.",
        )

    # Pick the latest attempt/run for this exact SHA deterministically.
    def _sort_key(run: Mapping[str, Any]) -> tuple[int, int, str, int]:
        return (
            int(run.get("run_number") or 0),
            int(run.get("run_attempt") or 0),
            str(run.get("created_at") or ""),
            int(run.get("id") or 0),
        )

    latest = max(matching, key=_sort_key)
    status = str(latest.get("status") or "").strip().lower()
    conclusion = str(latest.get("conclusion") or "").strip().lower()
    run_id = latest.get("id")

    if status != "completed":
        raise ReleaseGateError(
            "ci_not_completed",
            f"Latest {workflow} run ({run_id}) for SHA {sha} is not completed (status={status!r}).",
        )
    if conclusion != "success":
        raise ReleaseGateError(
            "ci_not_successful",
            f"Latest {workflow} run ({run_id}) for SHA {sha} did not succeed "
            f"(conclusion={conclusion!r}).",
        )

    return {
        "ok": True,
        "reason_code": "ci_verified_for_sha",
        "workflow": workflow,
        "sha": sha,
        "run_id": run_id,
        "run_number": latest.get("run_number"),
        "run_attempt": latest.get("run_attempt"),
        "status": status,
        "conclusion": conclusion,
        "matching_runs": len(matching),
    }


def fetch_github_workflow_runs(
    *,
    repo: str,
    workflow: str,
    sha: str,
    token: str | None = None,
    api_base: str = "https://api.github.com",
    timeout: float = 15.0,
) -> list[dict[str, Any]]:
    """Fetch GitHub Actions workflow runs for `workflow` filtered by `head_sha`."""
    query = urllib.parse.urlencode({"head_sha": sha, "per_page": "100"})
    url = f"{api_base.rstrip('/')}/repos/{repo}/actions/workflows/{workflow}/runs?{query}"
    headers = {
        "Accept": "application/vnd.github+json",
        "User-Agent": "mcp-remedy-release-gate",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(url, headers=headers, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")[:300]
        raise ReleaseGateError(
            "github_api_error",
            f"GitHub API HTTP {exc.code} querying {workflow} runs for {sha}: {detail}",
        ) from exc
    except (OSError, ValueError) as exc:
        raise ReleaseGateError(
            "github_api_error",
            f"Failed to query GitHub Actions API for {sha}: {exc}",
        ) from exc
    runs = payload.get("workflow_runs")
    if not isinstance(runs, list):
        raise ReleaseGateError("invalid_api_payload", "Missing workflow_runs list in GitHub API response.")
    return [r for r in runs if isinstance(r, dict)]


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Verify release version consistency and SHA-bound CI status.")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_ver = sub.add_parser("check-version", help="Verify pyproject, __init__, dist wheel/sdist, and tag match.")
    p_ver.add_argument("--repo-root", default=".", help="Repository root containing pyproject.toml.")
    p_ver.add_argument("--dist-dir", required=True, help="Directory containing built wheel and sdist.")
    p_ver.add_argument("--tag", default="", help="Optional release tag (must match v<version> if non-empty).")

    p_ci = sub.add_parser("check-ci", help="Verify CI workflow passed for the exact immutable commit SHA.")
    p_ci.add_argument("--sha", required=True, help="Immutable 40-char commit SHA to verify.")
    p_ci.add_argument("--workflow", default="ci.yml", help="Workflow filename or ID (default: ci.yml).")
    p_ci.add_argument("--repo", default="", help="GitHub repository owner/name (required unless --runs-file).")
    p_ci.add_argument("--runs-file", default="", help="Optional local JSON file of synthetic runs for offline tests.")

    args = parser.parse_args(argv)
    try:
        if args.cmd == "check-version":
            res = verify_distribution_versions(
                repo_root=Path(args.repo_root),
                dist_dir=Path(args.dist_dir),
                tag=args.tag or None,
            )
        else:
            if args.runs_file:
                raw = json.loads(Path(args.runs_file).read_text(encoding="utf-8"))
                runs = raw.get("workflow_runs", raw) if isinstance(raw, dict) else raw
                if not isinstance(runs, list):
                    raise ReleaseGateError("invalid_runs_file", "Synthetic runs file must contain a list or workflow_runs.")
            else:
                if not args.repo:
                    raise ReleaseGateError("missing_repo", "--repo is required when --runs-file is not supplied.")
                runs = fetch_github_workflow_runs(
                    repo=args.repo,
                    workflow=args.workflow,
                    sha=args.sha,
                    token=os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN"),
                )
            res = evaluate_ci_runs(runs, target_sha=args.sha, workflow=args.workflow)
        print(json.dumps(res, ensure_ascii=False))
        return 0
    except ReleaseGateError as exc:
        print(
            json.dumps(
                {"ok": False, "reason_code": exc.reason_code, "error": str(exc)},
                ensure_ascii=False,
            ),
            file=sys.stderr,
        )
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
