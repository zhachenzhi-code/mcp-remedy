"""Offline synthetic tests for tools/release_gate.py and .github/workflows/release.yml."""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
import tarfile
import tempfile
import unittest
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
GATE_PATH = ROOT / "tools" / "release_gate.py"
WORKFLOW_PATH = ROOT / ".github" / "workflows" / "release.yml"

_SPEC = importlib.util.spec_from_file_location("release_gate", GATE_PATH)
assert _SPEC and _SPEC.loader
release_gate = importlib.util.module_from_spec(_SPEC)
sys.modules["release_gate"] = release_gate
_SPEC.loader.exec_module(release_gate)

SHA_TARGET = "a" * 40
SHA_OTHER = "b" * 40


def _make_fake_repo_and_dist(
    tmp: Path,
    *,
    pyproject_ver: str = "1.1.1",
    init_ver: str = "1.1.1",
    wheel_ver: str = "1.1.1",
    sdist_ver: str = "1.1.1",
) -> tuple[Path, Path]:
    repo = tmp / "repo"
    (repo / "src" / "mcp_remedy").mkdir(parents=True)
    (repo / "pyproject.toml").write_text(
        f'[project]\nname = "mcp-remedy"\nversion = "{pyproject_ver}"\n',
        encoding="utf-8",
    )
    (repo / "src" / "mcp_remedy" / "__init__.py").write_text(
        f'__all__ = ["__version__"]\n__version__ = "{init_ver}"\n',
        encoding="utf-8",
    )
    dist = tmp / "dist"
    dist.mkdir()

    whl = dist / f"mcp_remedy-{wheel_ver}-py3-none-any.whl"
    with zipfile.ZipFile(whl, "w") as zf:
        zf.writestr(
            f"mcp_remedy-{wheel_ver}.dist-info/METADATA",
            f"Metadata-Version: 2.1\nName: mcp-remedy\nVersion: {wheel_ver}\n",
        )
        zf.writestr("mcp_remedy/__init__.py", f'__version__ = "{wheel_ver}"\n')

    sdist = dist / f"mcp_remedy-{sdist_ver}.tar.gz"
    pkg_info = tmp / "PKG-INFO"
    pkg_info.write_text(
        f"Metadata-Version: 2.1\nName: mcp-remedy\nVersion: {sdist_ver}\n",
        encoding="utf-8",
    )
    with tarfile.open(sdist, "w:gz") as tf:
        tf.add(pkg_info, arcname=f"mcp_remedy-{sdist_ver}/PKG-INFO")

    return repo, dist


class ReleaseGateUnitTests(unittest.TestCase):
    def test_ci_gate_all_synthetic_branches(self) -> None:
        # 1) Exact SHA completed + success -> passes
        ok = release_gate.evaluate_ci_runs(
            [
                {
                    "id": 101,
                    "head_sha": SHA_TARGET,
                    "status": "completed",
                    "conclusion": "success",
                    "run_number": 50,
                    "run_attempt": 1,
                    "created_at": "2027-01-02T07:00:00Z",
                }
            ],
            target_sha=SHA_TARGET,
        )
        self.assertTrue(ok["ok"])
        self.assertEqual(ok["reason_code"], "ci_verified_for_sha")
        self.assertEqual(ok["sha"], SHA_TARGET)

        # 2) Older failed run superseded by newer passing run on same SHA -> passes
        rerun_ok = release_gate.evaluate_ci_runs(
            [
                {
                    "id": 101,
                    "head_sha": SHA_TARGET,
                    "status": "completed",
                    "conclusion": "failure",
                    "run_number": 50,
                    "run_attempt": 1,
                    "created_at": "2027-01-02T07:00:00Z",
                },
                {
                    "id": 102,
                    "head_sha": SHA_TARGET,
                    "status": "completed",
                    "conclusion": "success",
                    "run_number": 50,
                    "run_attempt": 2,
                    "created_at": "2027-01-02T07:05:00Z",
                },
            ],
            target_sha=SHA_TARGET,
        )
        self.assertTrue(rerun_ok["ok"])
        self.assertEqual(rerun_ok["run_attempt"], 2)

        # 3) All failing / blocked branches MUST raise ReleaseGateError with exact reason_code
        blocked_cases = [
            (
                "failed",
                [
                    {
                        "id": 201,
                        "head_sha": SHA_TARGET,
                        "status": "completed",
                        "conclusion": "failure",
                        "run_number": 51,
                        "run_attempt": 1,
                    }
                ],
                "ci_not_successful",
            ),
            (
                "in_progress",
                [
                    {
                        "id": 202,
                        "head_sha": SHA_TARGET,
                        "status": "in_progress",
                        "conclusion": None,
                        "run_number": 52,
                        "run_attempt": 1,
                    }
                ],
                "ci_not_completed",
            ),
            (
                "queued",
                [
                    {
                        "id": 203,
                        "head_sha": SHA_TARGET,
                        "status": "queued",
                        "conclusion": None,
                        "run_number": 53,
                        "run_attempt": 1,
                    }
                ],
                "ci_not_completed",
            ),
            (
                "cancelled",
                [
                    {
                        "id": 204,
                        "head_sha": SHA_TARGET,
                        "status": "completed",
                        "conclusion": "cancelled",
                        "run_number": 54,
                        "run_attempt": 1,
                    }
                ],
                "ci_not_successful",
            ),
            (
                "different_sha_only",
                [
                    {
                        "id": 205,
                        "head_sha": SHA_OTHER,
                        "status": "completed",
                        "conclusion": "success",
                        "run_number": 55,
                        "run_attempt": 1,
                    }
                ],
                "no_ci_run_for_sha",
            ),
            ("no_runs", [], "no_ci_run_for_sha"),
            (
                "newer_run_failed_after_older_pass",
                [
                    {
                        "id": 206,
                        "head_sha": SHA_TARGET,
                        "status": "completed",
                        "conclusion": "success",
                        "run_number": 56,
                        "run_attempt": 1,
                    },
                    {
                        "id": 207,
                        "head_sha": SHA_TARGET,
                        "status": "completed",
                        "conclusion": "failure",
                        "run_number": 57,
                        "run_attempt": 1,
                    },
                ],
                "ci_not_successful",
            ),
            (
                "newer_run_in_progress_after_older_pass",
                [
                    {
                        "id": 208,
                        "head_sha": SHA_TARGET,
                        "status": "completed",
                        "conclusion": "success",
                        "run_number": 58,
                        "run_attempt": 1,
                    },
                    {
                        "id": 209,
                        "head_sha": SHA_TARGET,
                        "status": "in_progress",
                        "conclusion": None,
                        "run_number": 59,
                        "run_attempt": 1,
                    },
                ],
                "ci_not_completed",
            ),
        ]
        for label, runs, expected_code in blocked_cases:
            with self.subTest(case=label):
                with self.assertRaises(release_gate.ReleaseGateError) as ctx:
                    release_gate.evaluate_ci_runs(runs, target_sha=SHA_TARGET)
                self.assertEqual(ctx.exception.reason_code, expected_code)

        # 4) Non-immutable short SHA or ref name rejected
        for bad_sha in ("main", "v1.1.1", "a" * 7, ""):
            with self.subTest(bad_sha=bad_sha):
                with self.assertRaises(release_gate.ReleaseGateError) as ctx:
                    release_gate.evaluate_ci_runs([], target_sha=bad_sha)
                self.assertEqual(ctx.exception.reason_code, "invalid_sha")

    def test_version_consistency_and_cli_subprocess(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            repo, dist = _make_fake_repo_and_dist(tmp)

            # Matching tag + pyproject + __init__ + wheel + sdist -> pass
            ok = release_gate.verify_distribution_versions(
                repo_root=repo, dist_dir=dist, tag="v1.1.1"
            )
            self.assertTrue(ok["ok"])
            self.assertEqual(ok["version"], "1.1.1")

            # Empty tag (manual workflow_dispatch) still checks internal consistency -> pass
            ok_manual = release_gate.verify_distribution_versions(
                repo_root=repo, dist_dir=dist, tag=None
            )
            self.assertTrue(ok_manual["ok"])

            # Tag mismatch -> block
            with self.assertRaises(release_gate.ReleaseGateError) as ctx:
                release_gate.verify_distribution_versions(
                    repo_root=repo, dist_dir=dist, tag="v1.1.0"
                )
            self.assertEqual(ctx.exception.reason_code, "tag_version_mismatch")

            # CLI check-ci with synthetic JSON file (pass & fail exit codes)
            runs_ok = tmp / "runs_ok.json"
            runs_ok.write_text(
                json.dumps(
                    {
                        "workflow_runs": [
                            {
                                "id": 1,
                                "head_sha": SHA_TARGET,
                                "status": "completed",
                                "conclusion": "success",
                                "run_number": 10,
                            }
                        ]
                    }
                ),
                encoding="utf-8",
            )
            p1 = subprocess.run(
                [sys.executable, str(GATE_PATH), "check-ci", "--sha", SHA_TARGET, "--runs-file", str(runs_ok)],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(p1.returncode, 0, p1.stderr)
            self.assertTrue(json.loads(p1.stdout)["ok"])

            runs_bad = tmp / "runs_bad.json"
            runs_bad.write_text(
                json.dumps(
                    {
                        "workflow_runs": [
                            {
                                "id": 2,
                                "head_sha": SHA_OTHER,
                                "status": "completed",
                                "conclusion": "success",
                                "run_number": 11,
                            }
                        ]
                    }
                ),
                encoding="utf-8",
            )
            p2 = subprocess.run(
                [sys.executable, str(GATE_PATH), "check-ci", "--sha", SHA_TARGET, "--runs-file", str(runs_bad)],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(p2.returncode, 1)
            self.assertEqual(json.loads(p2.stderr)["reason_code"], "no_ci_run_for_sha")

        # Wheel metadata version mismatch & __init__ mismatch
        for label, kwargs, expected_code in (
            ("wheel_mismatch", {"wheel_ver": "1.1.0"}, "wheel_version_mismatch"),
            ("sdist_mismatch", {"sdist_ver": "1.1.0"}, "sdist_version_mismatch"),
            ("init_mismatch", {"init_ver": "1.1.0"}, "init_version_mismatch"),
        ):
            with self.subTest(case=label), tempfile.TemporaryDirectory() as td:
                repo, dist = _make_fake_repo_and_dist(Path(td), **kwargs)
                with self.assertRaises(release_gate.ReleaseGateError) as ctx:
                    release_gate.verify_distribution_versions(
                        repo_root=repo, dist_dir=dist, tag="v1.1.1"
                    )
                self.assertEqual(ctx.exception.reason_code, expected_code)

    def test_release_workflow_structure_dependencies_and_least_privilege(self) -> None:
        text = WORKFLOW_PATH.read_text(encoding="utf-8")
        # Manual dispatch defaults to NOT publishing
        self.assertRegex(text, r"publish_to_pypi:[\s\S]*?default:\s*false")
        # Single top-level read-only default permission
        self.assertIn("permissions:\n  contents: read", text)
        # Release gate runs immutable SHA check + version check
        self.assertIn("tools/release_gate.py check-version", text)
        self.assertIn("tools/release_gate.py check-ci", text)
        self.assertIn('TARGET_SHA: ${{ github.sha }}', text)
        # Both attach-github-release and publish-pypi depend on BOTH build and verify-ci-gate
        self.assertEqual(text.count("needs: [build, verify-ci-gate]"), 2)
        # Trusted publishing & scoped permissions kept strictly on their respective jobs
        self.assertIn("uses: pypa/gh-action-pypi-publish@release/v1", text)
        self.assertEqual(text.count("id-token: write"), 1)
        self.assertEqual(text.count("contents: write"), 1)
        # Single artifact reused across build -> attach -> publish
        self.assertEqual(text.count("name: python-package-distributions"), 3)


if __name__ == "__main__":
    unittest.main()
