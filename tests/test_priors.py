"""Stdlib unit and CLI tests for priors.py."""
from __future__ import annotations
import json, os, subprocess, sys, tempfile, unittest
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import priors

PRIORS_PY = str(ROOT / "priors.py")
SAMPLE_CALL = str(ROOT / "examples" / "call.example.json")
SAMPLE_LABELS = str(ROOT / "examples" / "priors.labels.example.json")


class PriorsUnitTests(unittest.TestCase):
    def test_norm_and_path_match(self) -> None:
        self.assertEqual(priors.norm("./services\\calls.ts"), "services/calls.ts")
        self.assertEqual(priors.norm("services/"), "services")
        self.assertEqual(priors.norm("a/./b/../c.ts"), "a/c.ts")
        self.assertEqual(priors.norm("../escape.ts"), "")
        self.assertEqual(priors.norm("."), "")
        self.assertEqual(priors.norm("*"), "*")
        # Directory prefixes match descendants without matching sibling prefixes (even unnormalized).
        self.assertTrue(priors.path_match(["services"], ["services/calls.ts"]))
        self.assertTrue(priors.path_match(["services/"], ["./services/sub/calls.ts"]))
        self.assertFalse(priors.path_match(["services"], ["services2/calls.ts"]))
        # Root filenames do not false-match nested paths with the same basename.
        self.assertFalse(priors.path_match(["index.ts"], ["packages/ui/index.ts"]))
        self.assertTrue(priors.path_match(["index.ts"], ["index.ts"]))
        # Explicit repo-wide wildcard and empty changed-files behavior.
        self.assertTrue(priors.path_match(["*"], ["any/path.py"]))
        self.assertTrue(priors.path_match(["services/calls.ts"], []))
        self.assertFalse(priors.path_match([], ["services/calls.ts"]))

    def test_validate_labels_duplicates_and_scopes(self) -> None:
        dup_priors = {
            "verifiedDefectPriors": [
                {"id": "dup", "status": "advisory_prior", "fileScope": ["*"], "evidence": {"callIds": ["c1"]}},
                {"id": "dup", "status": "advisory_prior", "fileScope": ["*"], "evidence": {"callIds": ["c1"]}},
            ]
        }
        self.assertTrue(any("duplicate id" in e for e in priors.validate_labels(dup_priors)))

        dup_negs = {
            "verifiedDefectPriors": [],
            "negativePriors": [
                {"id": "n1", "note": "a"},
                {"id": "n1", "note": "b"},
            ],
        }
        self.assertTrue(any("duplicate id" in e for e in priors.validate_labels(dup_negs)))

        # fileScope: [] paired with valid file is accepted.
        valid_fallback = {
            "verifiedDefectPriors": [
                {"id": "p1", "status": "advisory_prior", "fileScope": [], "file": "src/a.ts", "evidence": {"callIds": ["c1"]}},
            ]
        }
        self.assertEqual(priors.validate_labels(valid_fallback), [])

    def test_build_handles_malformed_aliases_staleness_and_grounding(self) -> None:
        fixed_now = datetime(2026, 12, 30, tzinfo=timezone.utc)
        call = {
            "session": {
                "id": "call_1",
                "createdAt": "2026-12-29T00:00:00Z",
                "repository": {"repository": "owner/repo", "pullRequestNumber": 12, "headSha": "1234567890"},
            },
            "verdict": {"status": "fail", "codeVerdict": "fail", "counts": {"fail": 1}},
            "jobs": [
                {"runtimeAlias": ["bad"], "runtimeId": {"nested": True}, "status": "completed", "resultStatus": "fail", "responseText": "bug"},
            ],
        }
        labels = {
            "verifiedDefectPriors": [
                {
                    "id": "matched-partial",
                    "status": "advisory_prior",
                    "createdAt": "2026-12-29",
                    "fileScope": ["services"],
                    "evidence": {"callIds": ["call_1", "call_missing"]},
                },
                {
                    "id": "unmatched-ungrounded-dateless",
                    "status": "advisory_prior",
                    "fileScope": ["other/file.ts"],
                    "evidence": {"callIds": ["call_gone"]},
                },
            ]
        }
        brief, draft = priors.build([call], labels, ["services/calls.ts"], "owner/repo", now=fixed_now)
        self.assertEqual(brief["scopeMode"], "filtered")
        self.assertEqual([p["id"] for p in brief["priors"]], ["matched-partial"])
        self.assertEqual(brief["priors"][0]["evidence"]["callIds"], ["call_1", "call_missing"])
        self.assertEqual(brief["priors"][0]["groundedCallIds"], ["call_1"])
        self.assertFalse(brief["priors"][0]["stale"])
        # Active priors outside changedFiles are still audited for grounding and staleness.
        self.assertEqual(brief["ungroundedPriorIds"], ["unmatched-ungrounded-dateless"])
        self.assertEqual(brief["missingCallIds"], ["call_gone", "call_missing"])
        self.assertEqual(brief["stalePriorsToReview"], ["unmatched-ungrounded-dateless"])
        self.assertEqual(brief["bots"][0]["alias"], "unknown")
        self.assertEqual(draft["candidates"][0]["fileScope"], [])

    def test_load_calls_case_insensitive_repo_bom_and_precedence(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            calls_dir = Path(td) / "calls"
            calls_dir.mkdir()
            dir_call = {"session": {"id": "call_1", "createdAt": "2026-12-28T00:00:00Z", "repository": {"repository": "Owner/Repo", "headSha": "aaaaaaaa"}}, "jobs": []}
            file_call = {"session": {"id": "call_1", "createdAt": "2026-12-29T00:00:00Z", "repository": {"repository": "Owner/Repo", "headSha": "bbbbbbbb"}}, "jobs": []}
            (calls_dir / "z_dir.json").write_text(json.dumps(dir_call), encoding="utf-8-sig")
            explicit = Path(td) / "explicit.json"
            explicit.write_text(json.dumps(file_call), encoding="utf-8-sig")
            loaded = priors.load_calls(str(calls_dir), str(explicit), "owner/repo")
            self.assertEqual(len(loaded), 1)
            self.assertEqual(loaded[0]["session"]["repository"]["headSha"], "bbbbbbbb")


class PriorsCliTests(unittest.TestCase):
    def _run(self, *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run([sys.executable, PRIORS_PY, *args], capture_output=True, text=True, check=False)

    def test_quick_start_outputs_and_repeated_changed_files(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            out_path = os.path.join(td, "brief.json")
            draft_path = os.path.join(td, "draft.json")
            res = self._run(
                "--calls-file", SAMPLE_CALL,
                "--labels", SAMPLE_LABELS,
                "--repo", "owner/repository",
                "--changed-files", "services/calls.ts",
                "--changed-files", "app/page.tsx",
                "--include-pass-notes",
                "--out", out_path,
                "--emit-draft", draft_path,
            )
            self.assertEqual(res.returncode, 0, res.stderr)
            brief = json.loads(Path(out_path).read_text(encoding="utf-8"))
            draft = json.loads(Path(draft_path).read_text(encoding="utf-8"))
            self.assertEqual(brief["scopeMode"], "filtered")
            self.assertEqual(len(brief["priors"]), 2)
            self.assertEqual(brief["ungroundedPriorIds"], [])
            self.assertEqual(brief["missingCallIds"], [])
            self.assertEqual(draft["excludedInfraJobs"], 0)
            self.assertEqual(len(draft["candidates"]), 2)
            self.assertEqual(draft["candidates"][0]["fileScope"], [])

    def test_rejects_output_collisions_and_invalid_changed_files(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            same = os.path.join(td, "same.json")
            res = self._run("--calls-file", SAMPLE_CALL, "--out", same, "--emit-draft", same)
            self.assertEqual(res.returncode, 2)
            self.assertIn("collides", res.stderr)

            res2 = self._run("--calls-file", SAMPLE_CALL, "--labels", SAMPLE_LABELS, "--out", SAMPLE_LABELS)
            self.assertEqual(res2.returncode, 2)
            self.assertIn("collides", res2.stderr)

            res3 = self._run("--calls-file", SAMPLE_CALL, "--changed-files", ".")
            self.assertEqual(res3.returncode, 2)
            self.assertIn("no valid", res3.stderr)

            res4 = self._run("--calls-file", SAMPLE_CALL, "--changed-files", "")
            self.assertEqual(res4.returncode, 2)
            self.assertIn("no valid", res4.stderr)

            calls_dir = Path(td) / "calls"
            calls_dir.mkdir()
            call_copy = calls_dir / "keep.json"
            call_copy.write_text(Path(SAMPLE_CALL).read_text(encoding="utf-8"), encoding="utf-8")
            res5 = self._run("--calls-dir", str(calls_dir), "--out", str(call_copy))
            self.assertEqual(res5.returncode, 2)
            self.assertIn("collides", res5.stderr)
            res6 = self._run("--calls-dir", str(calls_dir), "--emit-draft", str(calls_dir / "draft.json"))
            self.assertEqual(res6.returncode, 2)
            self.assertIn("collides", res6.stderr)

            # Case-insensitive filesystem alias check (e.g. macOS/Windows).
            upper_lbl = Path(td) / "Labels.json"
            upper_lbl.write_text(Path(SAMPLE_LABELS).read_text(encoding="utf-8"), encoding="utf-8")
            lower_lbl = Path(td) / "labels.json"
            if lower_lbl.exists() and os.path.samefile(upper_lbl, lower_lbl):
                res7 = self._run("--calls-file", SAMPLE_CALL, "--labels", str(upper_lbl), "--out", str(lower_lbl))
                self.assertEqual(res7.returncode, 2)
                self.assertIn("collides", res7.stderr)


if __name__ == "__main__":
    unittest.main()
