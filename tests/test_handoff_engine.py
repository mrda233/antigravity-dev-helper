# -*- coding: utf-8 -*-
"""
Comprehensive Phase 1 & Phase 2 unit tests for antigravity-dev-helper:
  - Module A: env_probe (Git + non-Git, tech stack, filtered 2L tree, Python/TS symbols, .git/info/exclude)
  - Module B: chat_dehydrator (>= 75% compression on 100k+ coding log, thinking stripped, error preserved, budget gate)
  - Module C & D: 5-round rolling simulation (R1 -> R5: R2 Warm+archive, R3 Cold merge, file pitfall sleep/wake,
                  R5 TTL auto-archive to pitfalls_archive.md, pinned exemption, global 4-item cap)
  - Module E: handoff_builder (<= 4,000 token hard cap, deterministic trim order preserving Sec 0 & Sec 3)
  - End-to-end two-stage CLI (`prepare` -> `delta.json` -> `assemble` -> `pitfall` -> `render`)
"""

from __future__ import annotations

import io
import json
import os
import subprocess
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

from cli import (
    chat_dehydrator,
    env_probe,
    env_profile,
    handoff_builder,
    main as cli_main,
    pitfall_manager,
    rolling_engine,
    token_utils,
)


def _git(cwd: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", *args],
        cwd=str(cwd),
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    return proc.stdout.strip()


class TestEnvProbe(unittest.TestCase):
    def test_non_git_workspace_and_multilang_symbols(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp)
            (ws / "package.json").write_text(
                json.dumps({
                    "name": "demo",
                    "engines": {"node": ">=20"},
                    "dependencies": {"typescript": "^5.0.0"},
                    "scripts": {"dev": "vite", "build": "tsc && vite build", "test": "vitest"},
                }),
                encoding="utf-8",
            )
            (ws / "pnpm-lock.yaml").write_text("lockfileVersion: 9\n", encoding="utf-8")
            (ws / "node_modules" / "ignored_pkg").mkdir(parents=True)
            (ws / "node_modules" / "ignored_pkg" / "index.js").write_text("export const x = 1;\n", encoding="utf-8")
            (ws / "src").mkdir()
            (ws / "src" / "app.ts").write_text(
                "export interface Config {\n  port: number;\n}\n\n"
                "export function startServer(cfg: Config) {\n  return cfg.port;\n}\n",
                encoding="utf-8",
            )
            (ws / "src" / "worker.py").write_text(
                "class JobRunner:\n    def run(self, task_id: str) -> bool:\n        return True\n\n"
                "def helper(x: int) -> int:\n    return x + 1\n",
                encoding="utf-8",
            )

            probe = env_probe.probe_workspace(ws)
            self.assertFalse(probe["git"]["is_git_repo"])
            self.assertIn("Node/JS", probe["tech_stack"]["stacks"])
            self.assertIn("TypeScript", probe["tech_stack"]["stacks"])
            self.assertEqual(probe["tech_stack"]["commands"]["test"], "pnpm run test")
            self.assertNotIn("node_modules/", probe["shallow_tree"])

            sym_paths = {f["path"]: f["symbols"] for f in probe["file_symbols"]}
            self.assertIn("src/app.ts", sym_paths)
            self.assertIn("src/worker.py", sym_paths)
            ts_names = [s["name"] for s in sym_paths["src/app.ts"]]
            py_names = [s["name"] for s in sym_paths["src/worker.py"]]
            self.assertIn("startServer", ts_names)
            self.assertIn("JobRunner.run", py_names)
            self.assertIn("helper", py_names)

    def test_git_probe_and_exclude_zero_pollution(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp)
            _git(ws, "init")
            _git(ws, "config", "user.email", "test@example.com")
            _git(ws, "config", "user.name", "Test User")
            (ws / "src").mkdir()
            (ws / "src" / "core.py").write_text("def alpha():\n    return 1\n", encoding="utf-8")
            _git(ws, "add", ".")
            _git(ws, "commit", "-m", "initial commit")

            # Modify file + create .handoff/ and verify .git/info/exclude hides .handoff/
            (ws / "src" / "core.py").write_text("def alpha():\n    return 2\n", encoding="utf-8")
            (ws / ".handoff").mkdir()
            (ws / ".handoff" / "state.json").write_text("{}\n", encoding="utf-8")
            self.assertTrue(token_utils.ensure_git_exclude(ws))
            # Idempotent second call
            self.assertTrue(token_utils.ensure_git_exclude(ws))

            status = _git(ws, "status", "--short")
            self.assertNotIn(".handoff", status)

            probe = env_probe.probe_workspace(ws)
            self.assertTrue(probe["git"]["is_git_repo"])
            self.assertIn("src/core.py", probe["git"]["dirty_files"])
            self.assertIn("src/core.py", probe["changed_files"])
            self.assertTrue(probe["git"]["head_commit"])

    def test_git_probe_untracked_dir_expanded_and_capped(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp)
            _git(ws, "init")
            _git(ws, "config", "user.email", "test@example.com")
            _git(ws, "config", "user.name", "Test User")
            (ws / "README.md").write_text("init\n", encoding="utf-8")
            _git(ws, "add", ".")
            _git(ws, "commit", "-m", "init")

            # Create an untracked nested directory with > MAX_STATUS_LINES files
            sub = ws / "new_mod" / "sub"
            sub.mkdir(parents=True)
            (sub / "target.py").write_text("def hit():\n    return True\n", encoding="utf-8")
            for i in range(30):
                (ws / "new_mod" / f"extra_{i:02d}.py").write_text(f"X = {i}\n", encoding="utf-8")

            probe = env_probe.probe_workspace(ws)
            git = probe["git"]
            # Must expand untracked dirs to concrete file paths for file-scoped pitfall matching
            self.assertIn("new_mod/sub/target.py", git["dirty_files"])
            self.assertIn("new_mod/sub/target.py", probe["changed_files"])
            # status_short must be capped to prevent flooding, while status_total reflects full count
            self.assertEqual(len(git["status_short"]), env_probe.MAX_STATUS_LINES)
            self.assertGreaterEqual(git["status_total"], 31)

            # Verify file-scoped pitfall bound to the nested untracked file actually wakes up
            pitfalls = [
                {
                    "id": "p_99",
                    "scope": "file",
                    "files": ["new_mod/sub/target.py"],
                    "rule": "Nested untracked file trap.",
                    "pinned": False,
                    "created_round": 1,
                    "last_active_round": 1,
                }
            ]
            active, sleeping_count = pitfall_manager.select_active_pitfalls(pitfalls, probe["changed_files"])
            self.assertEqual([p["id"] for p in active], ["p_99"])
            self.assertEqual(sleeping_count, 0)

    def test_symbol_skeleton_priority_public_and_diff_over_private(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp)
            _git(ws, "init")
            _git(ws, "config", "user.email", "test@example.com")
            _git(ws, "config", "user.name", "Test User")
            (ws / "cli").mkdir()

            lines = ["# -*- coding: utf-8 -*-"]
            for i in range(1, 11):
                lines.append(f"def _helper_{i:02d}(x):")
                lines.append(f"    return x + {i}")
                lines.append("")
            lines.extend([
                "class Engine:",
                "    def __init__(self):",
                "        self.ready = True",
                "",
                "    def _internal_step(self):",
                "        return 0",
                "",
                "    def run_pipeline(self):",
                "        return 1",
                "",
                "def promote_pitfall(pid):",
                "    return pid",
                "",
                "def list_pitfalls():",
                "    return []",
                "",
                "def generate_bootstrap(tags):",
                "    return tags",
                "",
            ])
            target = ws / "cli" / "store.py"
            original_src = "\n".join(lines)
            target.write_text(original_src, encoding="utf-8")
            _git(ws, "add", ".")
            _git(ws, "commit", "-m", "init store")

            # 1. No diff yet: public class/method/functions MUST beat top 10 `_helper_*` privates
            syms_8 = env_probe.extract_file_symbols(target, max_symbols=8)
            names_8 = [s["name"] for s in syms_8]
            for expected_pub in ("Engine", "Engine.run_pipeline", "promote_pitfall", "list_pitfalls", "generate_bootstrap"):
                self.assertIn(expected_pub, names_8)
            # Output stays sorted by ascending source line number
            start_lines = [s["start_line"] for s in syms_8]
            self.assertEqual(start_lines, sorted(start_lines))

            # Also verify handoff_builder Section 4 secondary truncation (max_syms_per_file=5) preserves public APIs
            probe_clean = env_probe.probe_workspace(ws)
            built_clean = handoff_builder.build_handoff_markdown(
                state={
                    "current_round": 1,
                    "memory": {"cold": "", "warm": "", "hot": "Checked store."},
                    "plan": {"completed": [], "current_task": "Inspect store", "next_steps": []},
                    "focus_files": [{"path": "cli/store.py", "reason": "Store module"}],
                },
                probe_data=probe_clean,
                active_pitfalls=[],
                workspace_root=ws,
            )
            self.assertIn("`promote_pitfall`", built_clean["markdown"])
            self.assertIn("`generate_bootstrap`", built_clean["markdown"])
            self.assertIn("`Engine.run_pipeline`", built_clean["markdown"])

            # 2. Modify private `_helper_09` in working tree: diff-intersecting symbol MUST win priority
            modified_src = original_src.replace("return x + 9", "return x + 999")
            target.write_text(modified_src, encoding="utf-8")
            probe_dirty = env_probe.probe_workspace(ws)
            self.assertIn("cli/store.py", probe_dirty["git"]["diff_line_ranges"])

            store_entry = next(f for f in probe_dirty["file_symbols"] if f["path"] == "cli/store.py")
            # Even when truncated down to 3 symbols, diff-touched `_helper_09` must stay included
            top3 = env_probe.select_priority_symbols(store_entry["symbols"], max_symbols=3)
            top3_names = [s["name"] for s in top3]
            self.assertIn("_helper_09", top3_names)
            self.assertEqual([s["start_line"] for s in top3], sorted(s["start_line"] for s in top3))


class TestChatDehydrator(unittest.TestCase):
    def _build_large_coding_transcript(self, path: Path) -> None:
        """Build a realistic >120k char Antigravity JSONL coding session with bulky tool outputs."""
        steps = []
        idx = 0

        def add(obj: dict) -> None:
            nonlocal idx
            obj["step_index"] = idx
            obj["status"] = "DONE"
            obj["created_at"] = "2026-12-12T04:00:00Z"
            steps.append(obj)
            idx += 1

        huge_file_body = "\n".join(f"{i}: def func_{i}(value): return value * {i}  # padding text for realism" for i in range(1, 350))
        huge_build_log = "\n".join(f"[INFO] Compiling module_{i}.ts ... ok (12ms)" for i in range(1, 250))

        for turn in range(1, 10):
            add({
                "source": "USER_EXPLICIT",
                "type": "USER_INPUT",
                "content": f"<USER_REQUEST>\nImplement step {turn}: refactor module_{turn} and keep API compatible.\n</USER_REQUEST>\n<ADDITIONAL_METADATA>\nLocal time\n</ADDITIONAL_METADATA>",
            })
            add({
                "source": "MODEL",
                "type": "PLANNER_RESPONSE",
                "model": "gemini-4-neon-high",
                "thinking": f"Long internal reasoning chain for turn {turn}. " * 40,
                "tool_calls": [
                    {"name": "update_focus", "args": {"focus": f'"Working on turn {turn}"'}},
                    {"name": "read_file", "args": {"Path": f'"C:\\\\repo\\\\src\\\\module_{turn}.py"'}},
                    {"name": "run_command", "args": {"CommandLine": '"pytest -q"', "toolSummary": f'"Run tests turn {turn}"'}},
                ],
            })
            add({"source": "MODEL", "type": "GENERIC", "content": "Created At: 2026-12-12T12:00:00+08:00\nOK"})
            add({"source": "MODEL", "type": "GENERIC", "content": f"Showing lines 1-350 of 350\n{huge_file_body}"})
            add({
                "source": "MODEL",
                "type": "GENERIC",
                "content": f"Command exited with code 0.\n\nCommand output:\n{huge_build_log}\n12 passed in 0.4s",
            })
            add({
                "source": "MODEL",
                "type": "PLANNER_RESPONSE",
                "thinking": "Finalizing turn response... " * 25,
                "content": f"<think>hidden thought</think>Completed module_{turn} refactor and verified 12 tests pass.",
                "tool_calls": [],
            })

        # Final turn ends with an UNRESOLVED error traceback
        add({
            "source": "USER_EXPLICIT",
            "type": "USER_INPUT",
            "content": "<USER_REQUEST>\nNow enable strict JSON validation in auth_handler.py and run tests.\n</USER_REQUEST>",
        })
        add({
            "source": "MODEL",
            "type": "PLANNER_RESPONSE",
            "thinking": "Editing auth_handler.py...",
            "tool_calls": [
                {"name": "edit_file", "args": {"Path": '"C:\\\\repo\\\\src\\\\auth_handler.py"'}},
                {"name": "run_command", "args": {"CommandLine": '"pytest tests/test_auth.py"', "toolSummary": '"Run auth tests"'}},
            ],
        })
        add({"source": "MODEL", "type": "GENERIC", "content": "Edited file successfully."})
        add({
            "source": "MODEL",
            "type": "GENERIC",
            "content": (
                "Command exited with code 1.\n\nCommand output:\n"
                "Traceback (most recent call last):\n"
                '  File "src/auth_handler.py", line 88, in verify_token\n'
                "    raise ValueError('JWT audience mismatch: expected dev-helper')\n"
                "ValueError: JWT audience mismatch: expected dev-helper\n"
                "FAILED tests/test_auth.py::test_verify_token - ValueError"
            ),
        })
        add({
            "source": "MODEL",
            "type": "PLANNER_RESPONSE",
            "content": "Auth test currently fails with JWT audience mismatch at src/auth_handler.py:88.",
            "tool_calls": [],
        })

        with open(path, "w", encoding="utf-8") as f:
            for s in steps:
                f.write(json.dumps(s, ensure_ascii=False) + "\n")

    def test_dehydration_ratio_above_75_percent_and_preserves_signal(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            log_path = Path(tmp) / "transcript_full.jsonl"
            self._build_large_coding_transcript(log_path)
            self.assertGreater(log_path.stat().st_size, 100_000)

            res = chat_dehydrator.dehydrate_transcript(transcript_path=log_path)
            self.assertGreaterEqual(res["compression_ratio"], 0.75)
            self.assertLessEqual(res["dehydrated_tokens_est"], 28000)

            txt = res["text"]
            # User instructions preserved
            self.assertIn("Implement step 1: refactor module_1", txt)
            self.assertIn("enable strict JSON validation in auth_handler.py", txt)
            # Thinking stripped
            self.assertNotIn("Long internal reasoning chain", txt)
            self.assertNotIn("hidden thought", txt)
            # Tool outputs folded to single-line stubs
            self.assertIn("[READ ", txt)
            self.assertIn("[EDIT ", txt)
            self.assertIn("FAILED (exit 1)", txt)
            # Unresolved error traceback preserved verbatim
            self.assertIn("JWT audience mismatch: expected dev-helper", txt)
            self.assertIsNotNone(res["last_unresolved_error"])

    def test_budget_gate_folds_middle_rounds(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            log_path = Path(tmp) / "transcript_full.jsonl"
            self._build_large_coding_transcript(log_path)
            res = chat_dehydrator.dehydrate_transcript(transcript_path=log_path, max_tokens=600)
            self.assertTrue(res["budget_trimmed"])
            self.assertLessEqual(res["dehydrated_tokens_est"], 600)
            self.assertIn("JWT audience mismatch", res["text"])


class TestFiveRoundRollingAndPitfallLifecycle(unittest.TestCase):
    def test_five_round_simulation_and_all_dod_boundaries(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp)
            _git(ws, "init")
            _git(ws, "config", "user.email", "dev@example.com")
            _git(ws, "config", "user.name", "Dev")
            (ws / "src").mkdir()
            for fn in ("auth.py", "db.py", "legacy.py", "ui.py"):
                (ws / "src" / fn).write_text(f"def work_{fn[:-3]}():\n    return '{fn}'\n", encoding="utf-8")
            _git(ws, "add", ".")
            _git(ws, "commit", "-m", "init")

            def run_round(delta: dict, changed: list[str]) -> tuple[dict, dict]:
                state = rolling_engine.load_state(ws)
                probe = env_probe.probe_workspace(ws)
                probe["changed_files"] = list(changed)
                roll = rolling_engine.apply_delta_and_roll(
                    workspace_root=ws,
                    state=state,
                    delta_raw=delta,
                    probe_data=probe,
                    conv_id="11111111-1111-1111-1111-111111111111",
                    last_step_index=10,
                )
                built = handoff_builder.build_handoff_markdown(
                    state=roll["state"],
                    probe_data=probe,
                    active_pitfalls=roll["active_pitfalls"],
                    sleeping_pitfalls_count=roll["sleeping_pitfalls_count"],
                    workspace_root=ws,
                )
                handoff_builder.write_handoff_file(ws, built["markdown"])
                return roll, built

            # --- ROUND 1: seed 1 global + 3 file pitfalls ---
            r1, b1 = run_round(
                delta={
                    "round_hot": "R1: Built auth/db/legacy modules and initial API routes.",
                    "promoted_warm": None,
                    "merged_cold": "",
                    "updated_plan": {
                        "completed": ["Phase 0"],
                        "current_task": "Implement auth & UI",
                        "next_steps": ["Wire UI panel"],
                    },
                    "pitfall_ops": {
                        "add": [
                            {"scope": "global", "files": [], "rule": "Never register always-on MCP tool schemas in main chat."},
                            {"scope": "file", "files": ["src/auth.py"], "rule": "Auth tokens must verify audience before decoding payload."},
                            {"scope": "file", "files": ["src/db.py"], "rule": "SQLite connections must close explicitly on Windows to avoid file lock."},
                            {"scope": "file", "files": ["src/legacy.py"], "rule": "Legacy parser expects UTF-8 without BOM."},
                        ],
                        "merge": [],
                        "retire": [],
                    },
                    "focus_files": [{"path": "src/auth.py", "reason": "Core auth verification"}],
                },
                changed=["src/auth.py", "src/db.py", "src/legacy.py"],
            )
            self.assertEqual(r1["state"]["current_round"], 1)
            self.assertEqual(r1["state"]["memory"]["warm"], "")
            self.assertEqual(r1["state"]["memory"]["cold"], "")
            self.assertEqual(len(r1["active_pitfalls"]), 4)
            self.assertLessEqual(b1["total_tokens_est"], 4000)

            # Pin p_01 (global) and p_03 (src/db.py) via CLI
            with redirect_stdout(io.StringIO()):
                self.assertEqual(cli_main.main(["pitfall", "pin", "--workspace", str(ws), "--id", "p_01"]), 0)
                self.assertEqual(cli_main.main(["pitfall", "pin", "--workspace", str(ws), "--id", "p_03"]), 0)

            # --- ROUND 2: only touch src/ui.py -> all 3 file pitfalls SLEEP (0 token in HANDOFF.md) ---
            r2, b2 = run_round(
                delta={
                    "round_hot": "R2: Implemented UI layout in src/ui.py.",
                    "promoted_warm": "R1 Warm: Built initial auth/db/legacy modules.",
                    "merged_cold": "",
                    "updated_plan": {
                        "completed": ["Phase 0", "Auth scaffold"],
                        "current_task": "Connect UI to auth",
                        "next_steps": ["Verify auth flow"],
                    },
                    "pitfall_ops": {"add": [], "merge": [], "retire": []},
                    "focus_files": [{"path": "src/ui.py", "reason": "UI shell"}],
                },
                changed=["src/ui.py"],
            )
            self.assertEqual(r2["state"]["current_round"], 2)
            self.assertTrue((ws / ".handoff" / "archive" / "round_01.md").is_file())
            self.assertEqual(r2["sleeping_pitfalls_count"], 3)
            self.assertEqual([p["id"] for p in r2["active_pitfalls"]], ["p_01"])
            self.assertNotIn("Auth tokens must verify audience", b2["markdown"])
            self.assertNotIn("Legacy parser expects UTF-8", b2["markdown"])

            # --- ROUND 3: touch src/auth.py -> Cold merge triggers + p_02 WAKES UP (last_active_round=3) ---
            r3, b3 = run_round(
                delta={
                    "round_hot": "R3: Fixed audience validation in src/auth.py.",
                    "promoted_warm": "R2 Warm: Built UI layout in src/ui.py.",
                    "merged_cold": "R1: Built auth/db/legacy foundations and API routes.",
                    "updated_plan": {
                        "completed": ["Phase 0", "Auth scaffold", "UI layout"],
                        "current_task": "Harden global constraints",
                        "next_steps": ["Add tests"],
                    },
                    "pitfall_ops": {"add": [], "merge": [], "retire": []},
                    "focus_files": [{"path": "src/auth.py", "reason": "Audience check fix"}],
                },
                changed=["src/auth.py"],
            )
            self.assertEqual(r3["state"]["current_round"], 3)
            self.assertTrue((ws / ".handoff" / "archive" / "round_02.md").is_file())
            self.assertIn("R1:", r3["state"]["memory"]["cold"])
            active_ids_r3 = [p["id"] for p in r3["active_pitfalls"]]
            self.assertIn("p_01", active_ids_r3)
            self.assertIn("p_02", active_ids_r3)  # deterministically woken!
            self.assertNotIn("p_04", active_ids_r3)  # still sleeping
            p02_r3 = next(p for p in r3["state"]["pitfalls"] if p["id"] == "p_02")
            self.assertEqual(p02_r3["last_active_round"], 3)

            # --- ROUND 4: test global 4-cap & pinned protection against model retire ---
            r4, _ = run_round(
                delta={
                    "round_hot": "R4: Added 4 extra global rules and attempted retiring pinned p_01.",
                    "promoted_warm": "R3 Warm: Fixed src/auth.py audience validation.",
                    "merged_cold": "R1-R2: Built foundations and UI shell.",
                    "updated_plan": {
                        "completed": ["Phase 0", "Auth", "UI"],
                        "current_task": "Stabilize pitfalls",
                        "next_steps": ["Run R5 TTL verification"],
                    },
                    "pitfall_ops": {
                        "add": [
                            {"scope": "global", "files": [], "rule": "Global rule 2: always run_python.cmd on Windows."},
                            {"scope": "global", "files": [], "rule": "Global rule 3: never auto-send handoff text."},
                            {"scope": "global", "files": [], "rule": "Global rule 4: keep HANDOFF <= 4000 tokens."},
                            {"scope": "global", "files": [], "rule": "Global rule 5: triggers one-in-one-out cap."},
                        ],
                        "merge": [],
                        "retire": [{"id": "p_01", "reason": "Model tried to retire pinned global"}],
                    },
                    "focus_files": [{"path": "src/ui.py", "reason": "UI polish"}],
                },
                changed=["src/ui.py"],
            )
            globals_r4 = [p for p in r4["state"]["pitfalls"] if p["scope"] == "global"]
            self.assertLessEqual(len(globals_r4), 4)
            self.assertTrue(any(p["id"] == "p_01" for p in globals_r4))  # pinned p_01 protected!

            # --- ROUND 5: p_04 (unpinned, last_active=1 -> 5-1=4 >= 4) AUTO-ARCHIVED;
            #              p_03 (pinned,   last_active=1 -> 5-1=4 >= 4) EXEMPT;
            #              p_02 (unpinned, last_active=3 -> 5-3=2 <  4) SURVIVES ---
            r5, b5 = run_round(
                delta={
                    "round_hot": "R5: Final UI cleanup & regression run.",
                    "promoted_warm": "R4 Warm: Verified global pitfall cap.",
                    "merged_cold": "R1-R3: Core modules, UI shell, and auth audience fix.",
                    "updated_plan": {
                        "completed": ["R1", "R2", "R3", "R4"],
                        "current_task": "Ship v0.1",
                        "next_steps": ["Tag release"],
                    },
                    "pitfall_ops": {"add": [], "merge": [], "retire": []},
                    "focus_files": [{"path": "src/ui.py", "reason": "Final polish"}],
                },
                changed=["src/ui.py"],
            )
            surviving_ids = {p["id"] for p in r5["state"]["pitfalls"]}
            self.assertNotIn("p_04", surviving_ids)  # expired by 4-round TTL!
            self.assertIn("p_03", surviving_ids)     # pinned -> exempt from TTL!
            self.assertIn("p_02", surviving_ids)     # refreshed in R3 -> survives!

            archive_md = (ws / ".handoff" / "archive" / "pitfalls_archive.md").read_text(encoding="utf-8")
            self.assertIn("p_04", archive_md)
            self.assertIn("Auto-archived", archive_md)

            self.assertLessEqual(b5["total_tokens_est"], 4000)
            self.assertLessEqual(b5["token_breakdown"]["section_3_pitfalls"], 350)
            self.assertLessEqual(len(r5["active_pitfalls"]), 8)

            # Verify .handoff/ never appears in git status
            self.assertNotIn(".handoff", _git(ws, "status", "--short"))


class TestHardBudgetTrimAndTwoStageCLI(unittest.TestCase):
    def test_hard_4000_token_cap_preserves_guardrails_and_pitfalls(self) -> None:
        state = {
            "current_round": 4,
            "memory": {
                "cold": "\n".join(f"Milestone {i}: architectural summary text for early round." for i in range(60)),
                "warm": "\n".join(f"Warm detail {i}: interface contract stabilized." for i in range(60)),
                "hot": "Hot detail: unresolved error ValueError('critical_bug_marker') at line 42.\n" + ("Detail line.\n" * 40),
            },
            "plan": {
                "completed": ["A", "B", "C"],
                "current_task": "Fix critical_bug_marker",
                "next_steps": ["Patch line 42", "Re-run tests"],
            },
            "focus_files": [{"path": f"src/mod_{i}.py", "reason": "Focus entry"} for i in range(6)],
        }
        probe = {
            "workspace_root": "/tmp/demo",
            "git": {"is_git_repo": True, "branch": "main", "head_commit": "abc1234", "recent_commits": ["abc1234 msg"], "status_short": [], "diff_stat": ""},
            "tech_stack": {"stacks": ["Python"], "commands": {"test": "pytest"}},
            "shallow_tree": [f"src/file_{i}.py" for i in range(60)],
            "file_symbols": [
                {"path": f"src/mod_{i}.py", "symbols": [{"kind": "def", "name": f"fn_{j}", "start_line": j * 10, "end_line": j * 10 + 8} for j in range(12)]}
                for i in range(6)
            ],
            "changed_files": ["src/mod_0.py"],
        }
        active_pitfalls = [
            {"id": "p_01", "scope": "global", "files": [], "rule": "CRITICAL_PITFALL_MUST_SURVIVE", "pinned": True},
        ]

        # Force tight budget (1,100 tokens) to exercise progressive trimming
        built = handoff_builder.build_handoff_markdown(
            state=state,
            probe_data=probe,
            active_pitfalls=active_pitfalls,
            max_tokens=1100,
            include_guardrails=True,
        )
        self.assertTrue(built["within_budget"])
        self.assertLessEqual(built["total_tokens_est"], 1100)
        self.assertIn("会话执行纪律", built["markdown"])
        self.assertIn("反盲猜", built["markdown"])
        self.assertIn("CRITICAL_PITFALL_MUST_SURVIVE", built["markdown"])
        self.assertIn("critical_bug_marker", built["markdown"])

    def test_section_0_guardrails_anti_blind_scan_and_anti_guesswork(self) -> None:
        sec0 = handoff_builder.SECTION_0_GUARDRAILS
        self.assertNotIn("窄读", sec0)
        self.assertNotIn("先对齐、后窄读", sec0)
        self.assertNotIn("仅允许按 Section 4 焦点文件行号切片读取", sec0)
        self.assertIn("防盲扫", sec0)
        self.assertIn("反盲猜", sec0)
        self.assertIn("完整读取其定义、签名与返回值", sec0)
        self.assertIn("严禁凭摘要、半截切片或记忆盲猜参数与字段", sec0)
        self.assertIn("用户首轮指令已明确时", sec0)

    def test_end_to_end_prepare_and_assemble_cli(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp)
            _git(ws, "init")
            _git(ws, "config", "user.email", "dev@example.com")
            _git(ws, "config", "user.name", "Dev")
            (ws / "app.py").write_text("def main():\n    return 42\n", encoding="utf-8")
            _git(ws, "add", ".")
            _git(ws, "commit", "-m", "init")

            transcript = ws / "sample_transcript.jsonl"
            transcript.write_text(
                json.dumps({"step_index": 0, "source": "USER_EXPLICIT", "type": "USER_INPUT", "content": "<USER_REQUEST>Build app.py</USER_REQUEST>"}) + "\n"
                + json.dumps({"step_index": 1, "source": "MODEL", "type": "PLANNER_RESPONSE", "content": "Built app.py cleanly.", "tool_calls": []}) + "\n",
                encoding="utf-8",
            )

            # Stage 1: prepare
            buf1 = io.StringIO()
            with redirect_stdout(buf1):
                rc1 = cli_main.main(["prepare", "--workspace", str(ws), "--transcript", str(transcript)])
            self.assertEqual(rc1, 0)
            prep_out = json.loads(buf1.getvalue())
            self.assertTrue(prep_out["ok"])
            self.assertTrue(Path(prep_out["brief_path"]).is_file())

            # Stage 2: author delta.json
            delta_path = Path(prep_out["delta_path"])
            delta_path.write_text(
                json.dumps({
                    "round_hot": "Implemented app.py main() returning 42.",
                    "promoted_warm": None,
                    "merged_cold": "",
                    "updated_plan": {
                        "completed": ["app.py skeleton"],
                        "current_task": "Add CLI flags",
                        "next_steps": ["Parse args"],
                    },
                    "pitfall_ops": {
                        "add": [{"scope": "global", "files": [], "rule": "Keep pure stdlib only."}],
                        "merge": [],
                        "retire": [],
                    },
                    "focus_files": [{"path": "app.py", "reason": "Entry point"}],
                }),
                encoding="utf-8",
            )

            # Stage 3: assemble
            buf2 = io.StringIO()
            with redirect_stdout(buf2):
                rc2 = cli_main.main(["assemble", "--workspace", str(ws)])
            self.assertEqual(rc2, 0)
            asm_out = json.loads(buf2.getvalue())
            self.assertTrue(asm_out["ok"])
            self.assertEqual(asm_out["current_round"], 1)
            self.assertTrue(asm_out["within_budget"])
            self.assertTrue(Path(asm_out["handoff_path"]).is_file())
            self.assertNotIn(".handoff", _git(ws, "status", "--short"))

            # Optional external API switch defaults to False when env vars unset
            prev_u = os.environ.pop("HANDOFF_API_URL", None)
            prev_k = os.environ.pop("HANDOFF_API_KEY", None)
            try:
                self.assertFalse(rolling_engine.has_external_api_config())
            finally:
                if prev_u is not None:
                    os.environ["HANDOFF_API_URL"] = prev_u
                if prev_k is not None:
                    os.environ["HANDOFF_API_KEY"] = prev_k


class TestPhase4EdgeCasesAndStress(unittest.TestCase):
    """Isolated Phase 4 boundary & stress regression tests (never touches real .handoff/)."""

    def test_empty_workspace_probe_prepare_assemble_and_mcp_dashboard(self) -> None:
        from scripts.mcp_server import DevHandoffServer

        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp) / "empty_ws"
            ws.mkdir()
            data_dir = Path(tmp) / "mcp_data"

            probe = env_probe.probe_workspace(ws)
            self.assertFalse(probe["git"]["is_git_repo"])
            self.assertEqual(probe["shallow_tree"], [])
            self.assertEqual(probe["tech_stack"]["stacks"], [])
            self.assertEqual(probe["changed_files"], [])

            # Stage 1: prepare on completely empty workspace with missing transcript
            buf1 = io.StringIO()
            with redirect_stdout(buf1):
                rc1 = cli_main.main(["prepare", "--workspace", str(ws)])
            self.assertEqual(rc1, 0)
            prep = json.loads(buf1.getvalue())
            self.assertTrue(prep["ok"])
            self.assertFalse(prep["git_exclude_ok"])

            # Stage 2: write minimal delta.json and assemble
            Path(prep["delta_path"]).write_text(
                json.dumps({
                    "round_hot": "Initialized empty workspace; awaiting first files.",
                    "promoted_warm": None,
                    "merged_cold": "",
                    "updated_plan": {
                        "completed": [],
                        "current_task": "Scaffold project",
                        "next_steps": ["Create initial module"],
                    },
                    "pitfall_ops": {"add": [], "merge": [], "retire": []},
                    "focus_files": [],
                }),
                encoding="utf-8",
            )
            buf2 = io.StringIO()
            with redirect_stdout(buf2):
                rc2 = cli_main.main(["assemble", "--workspace", str(ws)])
            self.assertEqual(rc2, 0)
            asm = json.loads(buf2.getvalue())
            self.assertTrue(asm["ok"])
            self.assertTrue(asm["within_budget"])
            self.assertLessEqual(asm["total_tokens_est"], 4000)

            handoff_md = (ws / ".handoff" / "HANDOFF.md").read_text(encoding="utf-8")
            self.assertIn("not a Git repository", handoff_md)
            self.assertIn("empty workspace", handoff_md)

            # MCP dashboard must render cleanly on empty non-Git workspace
            plugin_root = Path(__file__).resolve().parent.parent
            server = DevHandoffServer(plugin_root=plugin_root, data_dir=data_dir)
            dash = server._build_dashboard(ws)
            self.assertTrue(dash["has_workspace"])
            self.assertTrue(dash["handoff_exists"])
            self.assertFalse(dash["git"]["is_git_repo"])
            self.assertEqual(dash["current_round"], 1)

    def test_non_git_workspace_r1_to_r5_decay_and_isolation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp) / "nongit_repo"
            (ws / "src").mkdir(parents=True)
            (ws / "pyproject.toml").write_text("[project]\nname = 'nongit-demo'\n", encoding="utf-8")
            for fn in ("core.py", "stale.py", "pinned_mod.py", "active.py"):
                (ws / "src" / fn).write_text(f"def fn_{fn[:-3]}():\n    return 1\n", encoding="utf-8")

            for rnd in range(1, 6):
                state = rolling_engine.load_state(ws)
                probe = env_probe.probe_workspace(ws)
                self.assertFalse(probe["git"]["is_git_repo"])
                self.assertFalse((ws / ".git").exists())

                if rnd == 1:
                    delta = {
                        "round_hot": "R1 non-git baseline across core/stale/pinned_mod.",
                        "promoted_warm": None,
                        "merged_cold": "",
                        "updated_plan": {"completed": ["R1 init"], "current_task": "Build R2", "next_steps": ["Next"]},
                        "pitfall_ops": {
                            "add": [
                                {"scope": "global", "files": [], "rule": "Non-git global invariant."},
                                {"scope": "file", "files": ["src/stale.py"], "rule": "Stale file trap."},
                                {"scope": "file", "files": ["src/pinned_mod.py"], "rule": "Pinned file trap."},
                            ],
                            "merge": [],
                            "retire": [],
                        },
                        "focus_files": [
                            {"path": "src/stale.py", "reason": "R1 touch"},
                            {"path": "src/pinned_mod.py", "reason": "R1 touch"},
                        ],
                    }
                else:
                    delta = {
                        "round_hot": f"R{rnd} work focused exclusively on src/active.py.",
                        "promoted_warm": f"R{rnd - 1} summary.",
                        "merged_cold": f"Milestones up to R{rnd - 2}." if rnd >= 3 else "",
                        "updated_plan": {
                            "completed": [f"R{i}" for i in range(1, rnd)],
                            "current_task": f"Task R{rnd}",
                            "next_steps": [f"Step R{rnd + 1}"],
                        },
                        "pitfall_ops": {"add": [], "merge": [], "retire": []},
                        "focus_files": [{"path": "src/active.py", "reason": f"R{rnd} active"}],
                    }

                roll = rolling_engine.apply_delta_and_roll(
                    workspace_root=ws,
                    state=state,
                    delta_raw=delta,
                    probe_data=probe,
                )
                if rnd == 1:
                    # Pin p_03 (src/pinned_mod.py) so it is exempt from 4-round TTL
                    with redirect_stdout(io.StringIO()):
                        rc_pin = cli_main.main(["pitfall", "pin", "--workspace", str(ws), "--id", "p_03"])
                    self.assertEqual(rc_pin, 0)

                built = handoff_builder.build_handoff_markdown(
                    state=roll["state"],
                    probe_data=probe,
                    active_pitfalls=roll["active_pitfalls"],
                    sleeping_pitfalls_count=roll["sleeping_pitfalls_count"],
                    workspace_root=ws,
                )
                handoff_builder.write_handoff_file(ws, built["markdown"])
                self.assertTrue(built["within_budget"])
                self.assertLessEqual(built["total_tokens_est"], 4000)

            final_state = rolling_engine.load_state(ws)
            self.assertEqual(final_state["current_round"], 5)
            surviving = {p["id"] for p in final_state["pitfalls"]}
            self.assertIn("p_01", surviving)      # global
            self.assertNotIn("p_02", surviving)   # unpinned stale -> TTL archived at R5 (5-1 >= 4)
            self.assertIn("p_03", surviving)      # pinned -> exempt from TTL
            self.assertTrue((ws / ".handoff" / "archive" / "round_04.md").is_file())
            self.assertTrue((ws / ".handoff" / "archive" / "pitfalls_archive.md").is_file())

    def test_corrupted_json_resilience_state_delta_meta_and_jsonl(self) -> None:
        from scripts.mcp_server import DevHandoffServer

        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp) / "corrupt_ws"
            hdir = ws / ".handoff"
            hdir.mkdir(parents=True)

            # 1. Completely broken state.json syntax -> clean fallback
            (hdir / "state.json").write_text("{broken json!!!", encoding="utf-8")
            st1 = rolling_engine.load_state(ws)
            self.assertEqual(st1["current_round"], 0)
            self.assertEqual(st1["pitfalls"], [])

            # 2. Valid JSON state.json with corrupted field types -> sanitized cleanly
            (hdir / "state.json").write_text(
                json.dumps({
                    "current_round": "not-an-int",
                    "last_step_index": None,
                    "updated_at": "bad-ts",
                    "memory": {"cold": 123, "warm": None, "hot": ["list"]},
                    "plan": {"completed": "not-a-list", "current_task": 99, "next_steps": None},
                    "pitfalls": [
                        "not-a-dict",
                        {"id": "p_01", "scope": "global", "rule": "Keep valid pitfall", "created_round": "oops"},
                    ],
                    "focus_files": [123, "src/app.py", {"path": "src/main.py", "reason": None}],
                }),
                encoding="utf-8",
            )
            st2 = rolling_engine.load_state(ws)
            self.assertEqual(st2["current_round"], 0)
            self.assertEqual(st2["last_step_index"], -1)
            self.assertIsInstance(st2["memory"]["hot"], str)
            self.assertIsInstance(st2["plan"]["completed"], list)
            self.assertEqual(len(st2["pitfalls"]), 1)
            self.assertEqual(st2["pitfalls"][0]["id"], "p_01")

            # CLI render and MCP dashboard must both survive corrupted-type state.json
            buf_render = io.StringIO()
            with redirect_stdout(buf_render):
                rc_render = cli_main.main(["render", "--workspace", str(ws)])
            self.assertEqual(rc_render, 0)
            self.assertTrue(json.loads(buf_render.getvalue())["ok"])

            plugin_root = Path(__file__).resolve().parent.parent
            server = DevHandoffServer(plugin_root=plugin_root, data_dir=Path(tmp) / "mcp_data")
            dash = server._build_dashboard(ws)
            self.assertTrue(dash["has_workspace"])

            # 3. Corrupted delta.json variants -> clean exit code 1 + JSON error (no traceback)
            (hdir / "pending_meta.json").write_text("{corrupt-meta", encoding="utf-8")
            for bad_payload in ("{invalid json", "[1, 2, 3]", '{"round_hot": ""}'):
                (hdir / "delta.json").write_text(bad_payload, encoding="utf-8")
                buf_asm = io.StringIO()
                with redirect_stdout(buf_asm):
                    rc_asm = cli_main.main(["assemble", "--workspace", str(ws)])
                self.assertEqual(rc_asm, 1)
                err_obj = json.loads(buf_asm.getvalue())
                self.assertFalse(err_obj["ok"])
                self.assertTrue(err_obj.get("error"))

            # 4. Corrupted JSONL transcript (truncated JSON + non-dict lines + valid turn)
            bad_jsonl = ws / "corrupt_transcript.jsonl"
            bad_jsonl.write_text(
                "{truncated line\n"
                "null\n"
                "12345\n"
                '["not", "a", "dict"]\n'
                + json.dumps({
                    "step_index": 0,
                    "source": "USER_EXPLICIT",
                    "type": "USER_INPUT",
                    "content": "<USER_REQUEST>Recover gracefully from corrupt JSONL</USER_REQUEST>",
                }) + "\n"
                + json.dumps({
                    "step_index": 1,
                    "source": "MODEL",
                    "type": "PLANNER_RESPONSE",
                    "content": "Recovered cleanly.",
                    "tool_calls": [],
                }) + "\n",
                encoding="utf-8",
            )
            dehyd = chat_dehydrator.dehydrate_transcript(transcript_path=bad_jsonl)
            self.assertEqual(dehyd["rounds_count"], 1)
            self.assertIn("Recover gracefully from corrupt JSONL", dehyd["text"])

    def test_extreme_over_4k_handoff_trim_and_huge_single_turn_transcript(self) -> None:
        # 1. Extreme oversized HANDOFF state + massive probe data -> must enforce <= 4000 AND <= 1200
        long_path = "packages/very_long_service_name/sub_module_alpha/deep_component"
        state = {
            "current_round": 7,
            "memory": {
                "cold": "\n".join(f"Cold milestone {i}: architectural note with detailed rationale." for i in range(80)),
                "warm": "\n".join(f"Warm summary {i}: finalized contract and migration path." for i in range(80)),
                "hot": (
                    "Hot detail: unresolved error RuntimeError('MUST_KEEP_HOT_ERROR') at core.py:99.\n"
                    + "\n".join(f"Hot detail line {i}: verified edge behavior across modules." for i in range(120))
                ),
            },
            "plan": {
                "completed": [f"Phase {i} " + ("completed summary detail " * 18) for i in range(10)],
                "current_task": "Finalize Phase 4 stress hardening and release checklist",
                "next_steps": [f"Next step {i}: " + ("verification action detail " * 20) for i in range(8)],
            },
            "focus_files": [
                {"path": f"{long_path}/mod_{i}.py", "reason": "Critical refactor target " * 12}
                for i in range(8)
            ],
        }
        probe = {
            "workspace_root": "C:/repo/extreme_monorepo",
            "git": {
                "is_git_repo": True,
                "branch": "feature/phase4-stress-hardening",
                "head_commit": "deadbeef",
                "recent_commits": [f"abc000{i} feat: " + ("very verbose commit message body " * 8) for i in range(5)],
                "status_short": [f" M {long_path}/dirty_file_{i:02d}.py" for i in range(20)],
                "status_total": 45,
                "diff_stat": "\n".join(f" {long_path}/dirty_file_{i:02d}.py | 120 +++++-----" for i in range(15)),
            },
            "tech_stack": {"stacks": ["Python", "Node/JS", "TypeScript"], "commands": {"test": "pytest -v", "build": "pnpm build"}},
            "shallow_tree": [f"dir_{i}/sub_module_{i}.py" for i in range(80)],
            "file_symbols": [
                {
                    "path": f"{long_path}/mod_{i}.py",
                    "symbols": [{"kind": "def", "name": f"handler_fn_{j}", "start_line": j * 10, "end_line": j * 10 + 9} for j in range(12)],
                }
                for i in range(8)
            ],
            "changed_files": [f"{long_path}/mod_0.py"],
        }
        active_pitfalls = [
            {"id": "p_01", "scope": "global", "files": [], "rule": "GLOBAL_REDLINE_ONE: never violate budget.", "pinned": True},
            {"id": "p_02", "scope": "file", "files": [f"{long_path}/mod_0.py"], "rule": "FILE_TRAP_TWO: always validate schema.", "pinned": False},
        ]

        for budget in (4000, 1200):
            built = handoff_builder.build_handoff_markdown(
                state=state,
                probe_data=probe,
                active_pitfalls=active_pitfalls,
                max_tokens=budget,
                include_guardrails=True,
            )
            self.assertTrue(built["within_budget"], f"Exceeded budget {budget}: {built['total_tokens_est']}")
            self.assertLessEqual(built["total_tokens_est"], budget)
            self.assertIn("会话执行纪律", built["markdown"])
            self.assertIn("GLOBAL_REDLINE_ONE", built["markdown"])
            self.assertIn("FILE_TRAP_TWO", built["markdown"])
            self.assertIn("MUST_KEEP_HOT_ERROR", built["markdown"])

        # 2. Huge >300KB transcript including an oversized single turn -> strict budget cap preserved
        with tempfile.TemporaryDirectory() as tmp:
            huge_log = Path(tmp) / "huge_transcript.jsonl"
            huge_code = "```python\n" + "\n".join(f"x_{i} = {i} * 42  # huge assistant code block" for i in range(1200)) + "\n```"
            steps = [
                {
                    "step_index": 0,
                    "source": "USER_EXPLICIT",
                    "type": "USER_INPUT",
                    "content": "<USER_REQUEST>" + ("User pasted massive log line.\n" * 600) + "</USER_REQUEST>",
                },
                {
                    "step_index": 1,
                    "source": "MODEL",
                    "type": "PLANNER_RESPONSE",
                    "content": "Massive reply:\n" + (huge_code + "\n") * 6,
                    "tool_calls": [
                        {"name": "run_command", "args": {"CommandLine": '"pytest"', "toolSummary": '"Run suite"'}}
                    ],
                },
                {
                    "step_index": 2,
                    "source": "MODEL",
                    "type": "GENERIC",
                    "content": "Command exited with code 1.\nTraceback (most recent call last):\nValueError: HUGE_LOG_FINAL_ERR",
                },
            ]
            huge_log.write_text("\n".join(json.dumps(s) for s in steps) + "\n", encoding="utf-8")
            self.assertGreater(huge_log.stat().st_size, 300_000)

            res = chat_dehydrator.dehydrate_transcript(transcript_path=huge_log, max_tokens=800)
            self.assertTrue(res["budget_trimmed"])
            self.assertLessEqual(res["dehydrated_tokens_est"], 800)
            self.assertGreaterEqual(res["compression_ratio"], 0.90)
            self.assertIn("HUGE_LOG_FINAL_ERR", res["text"])

    @unittest.skipUnless(os.name == "nt", "Windows run_python.cmd wrapper check")
    def test_run_python_cmd_propagates_nonzero_exit_code(self) -> None:
        plugin_root = Path(__file__).resolve().parent.parent
        wrapper = plugin_root / "scripts" / "run_python.cmd"
        proc = subprocess.run(
            ["cmd", "/d", "/c", str(wrapper), "-c", "import sys; sys.exit(7)"],
            cwd=str(plugin_root),
            capture_output=True,
            text=True,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        self.assertEqual(proc.returncode, 7)


class TestHostEnvProfileAndDualBudget(unittest.TestCase):
    def _run_cli(self, argv):
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = cli_main.main(argv)
        return rc, json.loads(buf.getvalue())

    def test_dual_budget_isolation_4000_core_plus_500_host_env(self) -> None:
        """Core handoff stays <= 4,000 while independent Host Env gets <= 500 (total <= 4,500) and never gets trimmed by core overflow."""
        with tempfile.TemporaryDirectory() as tmp_data:
            old_env = os.environ.get(env_profile.DATA_DIR_ENV_VAR)
            os.environ[env_profile.DATA_DIR_ENV_VAR] = tmp_data
            try:
                prof = env_profile.default_profile()
                prof["git_identity_default"] = {"name": "Alice", "email": "alice@example.com"}
                prof, _, _ = env_profile.upsert_entry(
                    prof,
                    category="Python",
                    value="真实解释器 C:\\Python312\\python.exe（跳过 WindowsApps 空壳）",
                    entry_id="env_python",
                    scope="always",
                    pinned=True,
                )
                prof, _, _ = env_profile.upsert_entry(
                    prof,
                    category="Git 推送",
                    value="代理 http://127.0.0.1:7897，后台推送带 -c http.proxy=http://127.0.0.1:7897 与 GCM_INTERACTIVE=never",
                    entry_id="env_git_push",
                    scope="always",
                    pinned=True,
                )
                # Add several large extra entries to test 500-token cap enforcement too
                for i in range(8):
                    prof, _, _ = env_profile.upsert_entry(
                        prof,
                        category=f"Toolchain{i}",
                        value=(f"Detailed local toolchain specification number {i} with paths and flags. " * 8).strip(),
                        entry_id=f"env_extra_{i}",
                        scope="always",
                        pinned=False,
                    )
                env_profile.save_profile(prof)

                resolved = env_profile.resolve_host_env(
                    Path(tmp_data),
                    tech_stack={"stacks": ["Python"]},
                    is_git_repo=True,
                    runtime={"python": {}, "git": {"identity_local": {}, "identity_effective": {}}},
                )

                # Oversized core state (> 5,000 tokens alone)
                huge_state = {
                    "current_round": 6,
                    "memory": {
                        "cold": ("R1-R4 milestone summary text with technical context. " * 40),
                        "warm": ("R5 warm summary with verified changes and design notes. " * 45),
                        "hot": ("R6 hot detailed work log and decisions. " * 110) + "\nCRITICAL_HOT_ERR: boom",
                    },
                    "plan": {
                        "completed": [f"Phase {i}: Completed milestone description" for i in range(15)],
                        "current_task": "Ship dual-budget host env",
                        "next_steps": [f"Next step {i}: detailed work item description" for i in range(12)],
                    },
                    "focus_files": [{"path": f"src/mod_{i}.py", "reason": "Core module"} for i in range(6)],
                }
                huge_probe = {
                    "workspace_root": "/tmp/stress-dual",
                    "git": {
                        "is_git_repo": True,
                        "branch": "main",
                        "head_commit": "abc1234",
                        "recent_commits": [f"abc000{i} feat: commit {i} " + ("x" * 60) for i in range(5)],
                        "status_short": [f" M src/very/long/path/module_{i}.py" for i in range(25)],
                        "status_total": 40,
                        "diff_stat": "\n".join(f" src/mod_{i}.py | 120 +++---" for i in range(15)),
                        "changed_files": [f"src/mod_{i}.py" for i in range(6)],
                    },
                    "tech_stack": {"stacks": ["Python"], "commands": {"test": "pytest"}},
                    "shallow_tree": [f"src/mod_{i}.py" for i in range(50)],
                    "file_symbols": [],
                    "host_env": resolved,
                }
                active_pitfalls = [
                    {"id": "p_01", "scope": "global", "pinned": True, "files": [], "rule": "Never trim Section 3 global pitfall."}
                ]

                built = handoff_builder.build_handoff_markdown(
                    state=huge_state,
                    probe_data=huge_probe,
                    active_pitfalls=active_pitfalls,
                    max_tokens=4000,
                    host_env_budget=500,
                )
                self.assertTrue(built["within_budget"])
                self.assertLessEqual(built["core_tokens_est"], 4000)
                self.assertLessEqual(built["host_env_tokens_est"], 500)
                self.assertGreater(built["host_env_tokens_est"], 0)
                self.assertLessEqual(built["total_tokens_est"], 4500)
                self.assertTrue(built["host_env_trimmed"])
                # Pinned Host Env & Git Identity & Section 0 & Section 3 must ALL survive core overflow
                md = built["markdown"]
                self.assertIn("本机常驻环境", md)
                self.assertIn("alice@example.com", md)
                self.assertIn("C:\\Python312\\python.exe", md)
                self.assertIn("GCM_INTERACTIVE=never", md)
                self.assertIn("会话执行纪律", md)
                self.assertIn("Never trim Section 3 global pitfall.", md)
            finally:
                if old_env is None:
                    os.environ.pop(env_profile.DATA_DIR_ENV_VAR, None)
                else:
                    os.environ[env_profile.DATA_DIR_ENV_VAR] = old_env

    def test_multilang_stack_activation_java_cpp_and_always(self) -> None:
        """`always` entries appear everywhere; `stack:java` and `stack:cpp` activate only in matching repos."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            data_dir = root / "plugin_data"
            py_ws = root / "py_app"
            java_ws = root / "java_app"
            cpp_ws = root / "cpp_app"
            for d in (py_ws, java_ws, cpp_ws):
                d.mkdir(parents=True)
            (py_ws / "pyproject.toml").write_text('[project]\nname = "demo"\n', encoding="utf-8")
            (java_ws / "pom.xml").write_text("<project></project>\n", encoding="utf-8")
            (cpp_ws / "CMakeLists.txt").write_text("cmake_minimum_required(VERSION 3.20)\n", encoding="utf-8")

            old_env = os.environ.get(env_profile.DATA_DIR_ENV_VAR)
            os.environ[env_profile.DATA_DIR_ENV_VAR] = str(data_dir)
            try:
                rc, _ = self._run_cli([
                    "env-profile", "set", "--category", "Proxy", "--value", "http://127.0.0.1:7897", "--scope", "always",
                ])
                self.assertEqual(rc, 0)
                rc, _ = self._run_cli([
                    "env-profile", "set", "--category", "Java", "--value", "JDK 21 @ D:\\jdk-21", "--scope", "stack:java",
                ])
                self.assertEqual(rc, 0)
                rc, _ = self._run_cli([
                    "env-profile", "set", "--category", "C++", "--value", "MSVC 2022 + CMake 3.30", "--scope", "stack:cpp",
                ])
                self.assertEqual(rc, 0)

                py_probe = env_probe.probe_workspace(py_ws)
                py_md = env_profile.render_host_env_markdown(py_probe["host_env"])["markdown"]
                self.assertIn("127.0.0.1:7897", py_md)
                self.assertNotIn("JDK 21", py_md)
                self.assertNotIn("MSVC 2022", py_md)
                self.assertEqual(py_probe["host_env"]["sleeping_count"], 2)

                java_probe = env_probe.probe_workspace(java_ws)
                self.assertIn("Java", java_probe["tech_stack"]["stacks"])
                java_md = env_profile.render_host_env_markdown(java_probe["host_env"])["markdown"]
                self.assertIn("JDK 21", java_md)
                self.assertNotIn("MSVC 2022", java_md)

                cpp_probe = env_probe.probe_workspace(cpp_ws)
                self.assertIn("C/C++", cpp_probe["tech_stack"]["stacks"])
                cpp_md = env_profile.render_host_env_markdown(cpp_probe["host_env"])["markdown"]
                self.assertIn("MSVC 2022", cpp_md)
                self.assertNotIn("JDK 21", cpp_md)
            finally:
                if old_env is None:
                    os.environ.pop(env_profile.DATA_DIR_ENV_VAR, None)
                else:
                    os.environ[env_profile.DATA_DIR_ENV_VAR] = old_env

    def test_git_identity_precedence_repo_local_wins_and_cli_reset(self) -> None:
        """Repo-local `.git/config` identity takes precedence over profile default; CLI set/reset updates HANDOFF.md."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            data_dir = root / "plugin_data"
            ws = root / "repo"
            ws.mkdir()
            _git(ws, "init")
            # Clear local user if inherited/set and commit using inline -c so .git/config has NO local identity yet
            (ws / "hello.py").write_text("print('hi')\n", encoding="utf-8")
            _git(ws, "add", ".")
            _git(ws, "-c", "user.name=Init", "-c", "user.email=init@local", "commit", "-m", "init")

            old_env = os.environ.get(env_profile.DATA_DIR_ENV_VAR)
            os.environ[env_profile.DATA_DIR_ENV_VAR] = str(data_dir)
            try:
                # 1. Set profile default Git identity
                rc, out = self._run_cli([
                    "env-profile", "set-git-identity", "--name", "mrda233", "--email", "2696615958@qq.com",
                ])
                self.assertEqual(rc, 0)
                self.assertTrue(out["ok"])

                # Seed state.json so --render refreshes HANDOFF.md
                rolling_engine.save_state(ws, rolling_engine.default_state(ws))
                rc, show1 = self._run_cli(["git-identity", "show", "--workspace", str(ws)])
                self.assertEqual(rc, 0)
                self.assertEqual(show1["effective_identity"]["source"], "profile_default")
                self.assertEqual(show1["effective_identity"]["display"], "mrda233 <2696615958@qq.com>")

                # 2. Override repo-local Git identity via CLI + --render
                rc, set_out = self._run_cli([
                    "git-identity", "set", "--workspace", str(ws),
                    "--name", "Corp Dev", "--email", "dev@corp.com", "--render",
                ])
                self.assertEqual(rc, 0)
                self.assertEqual(set_out["effective_identity"]["source"], "repo_local")
                self.assertEqual(set_out["effective_identity"]["display"], "Corp Dev <dev@corp.com>")
                handoff_txt = (ws / ".handoff" / "HANDOFF.md").read_text(encoding="utf-8")
                self.assertIn("Git 身份（项目局部优先）", handoff_txt)
                self.assertIn("Corp Dev <dev@corp.com>", handoff_txt)
                self.assertIn("已写入当前仓库 `.git/config` 生效", handoff_txt)
                self.assertNotIn("尚未写入本机/仓库 gitconfig", handoff_txt)

                # 3. Reset repo-local override -> falls right back to profile default
                rc, rst_out = self._run_cli(["git-identity", "reset", "--workspace", str(ws), "--render"])
                self.assertEqual(rc, 0)
                self.assertEqual(rst_out["effective_identity"]["source"], "profile_default")
                handoff_after = (ws / ".handoff" / "HANDOFF.md").read_text(encoding="utf-8")
                self.assertIn("Git 身份（本机默认）", handoff_after)
                self.assertIn("mrda233 <2696615958@qq.com>", handoff_after)
            finally:
                if old_env is None:
                    os.environ.pop(env_profile.DATA_DIR_ENV_VAR, None)
                else:
                    os.environ[env_profile.DATA_DIR_ENV_VAR] = old_env

    def test_git_identity_gitconfig_activation_copy(self) -> None:
        """Profile-only Git identity must warn about explicit `-c` flags; active gitconfig must note no extra flags needed."""
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp)
            prof = env_profile.default_profile()
            prof["git_identity_default"] = {"name": "mrda233", "email": "2696615958@qq.com"}

            # 1. Profile default NOT present in local or global gitconfig -> MUST require explicit -c
            res_unwritten = env_profile.resolve_host_env(
                ws,
                is_git_repo=True,
                profile=prof,
                runtime={"python": {}, "git": {"identity_local": {}, "identity_effective": {}}},
            )
            self.assertFalse(res_unwritten["git_identity"]["gitconfig_active"])
            md_unwritten = env_profile.render_host_env_markdown(res_unwritten)["markdown"]
            self.assertIn("尚未写入本机/仓库 gitconfig", md_unwritten)
            self.assertIn("执行 git commit 时必须显式带", md_unwritten)
            self.assertIn("-c user.name=mrda233 -c user.email=2696615958@qq.com", md_unwritten)

            # 2. Profile default differs from global gitconfig -> still NOT active, MUST require explicit -c
            res_mismatch = env_profile.resolve_host_env(
                ws,
                is_git_repo=True,
                profile=prof,
                runtime={
                    "python": {},
                    "git": {
                        "identity_local": {},
                        "identity_effective": {"name": "Other User", "email": "other@example.com"},
                    },
                },
            )
            self.assertFalse(res_mismatch["git_identity"]["gitconfig_active"])
            md_mismatch = env_profile.render_host_env_markdown(res_mismatch)["markdown"]
            self.assertIn("尚未写入本机/仓库 gitconfig", md_mismatch)

            # 3. Profile default with spaces in name gets properly quoted in -c flags
            prof_spaced = env_profile.default_profile()
            prof_spaced["git_identity_default"] = {"name": "Alice Dev", "email": "alice@corp.com"}
            res_spaced = env_profile.resolve_host_env(
                ws,
                is_git_repo=True,
                profile=prof_spaced,
                runtime={"python": {}, "git": {"identity_local": {}, "identity_effective": {}}},
            )
            md_spaced = env_profile.render_host_env_markdown(res_spaced)["markdown"]
            self.assertIn('-c user.name="Alice Dev" -c user.email=alice@corp.com', md_spaced)

            # 4. Global gitconfig matches profile default -> active, no extra -c required
            res_active = env_profile.resolve_host_env(
                ws,
                is_git_repo=True,
                profile=prof,
                runtime={
                    "python": {},
                    "git": {
                        "identity_local": {},
                        "identity_effective": {"name": "mrda233", "email": "2696615958@qq.com"},
                    },
                },
            )
            self.assertTrue(res_active["git_identity"]["gitconfig_active"])
            md_active = env_profile.render_host_env_markdown(res_active)["markdown"]
            self.assertIn("无需重复传参", md_active)
            self.assertNotIn("尚未写入本机/仓库 gitconfig", md_active)

    def test_host_env_secret_redaction_and_corrupt_profile_resilience(self) -> None:
        """Embedded URL credentials are redacted and malformed env_profile.json degrades safely."""
        with tempfile.TemporaryDirectory() as tmp:
            data_dir = Path(tmp) / "plugin_data"
            old_env = os.environ.get(env_profile.DATA_DIR_ENV_VAR)
            os.environ[env_profile.DATA_DIR_ENV_VAR] = str(data_dir)
            try:
                rc, set_out = self._run_cli([
                    "env-profile", "set",
                    "--category", "Proxy",
                    "--value", "Proxy http://alice:topsecret123@127.0.0.1:7897",
                ])
                self.assertEqual(rc, 0)
                self.assertNotIn("topsecret123", set_out["entry"]["value"])
                self.assertIn("http://***@127.0.0.1:7897", set_out["entry"]["value"])

                # Corrupt env_profile.json -> must not crash
                env_profile.get_profile_path().write_text("{broken json!!!", encoding="utf-8")
                loaded = env_profile.load_profile()
                self.assertEqual(loaded["entries"], [])
                self.assertTrue(loaded["auto_detect"])
            finally:
                if old_env is None:
                    os.environ.pop(env_profile.DATA_DIR_ENV_VAR, None)
                else:
                    os.environ[env_profile.DATA_DIR_ENV_VAR] = old_env


if __name__ == "__main__":
    unittest.main()
