# -*- coding: utf-8 -*-
"""
Phase 3 tests for antigravity-dev-helper SEP-1865 MCP App server (`scripts/mcp_server.py`):
  - Protocol compliance: initialize, ping, resources/list, resources/read, tools/list
  - Red line verification: ONLY 1 entrypoint tool visible to model; ALL internal tools have visibility=["app"]
  - End-to-end tool calls: open_dev_handoff, set_workspace, get_dashboard, save_handoff,
    rerender_handoff, mutate_pitfall (add/toggle_pin/archive), read_archive (+ traversal guard),
    reset_handoff (with backup), and copy_handoff.
"""

from __future__ import annotations

import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from cli import handoff_builder, rolling_engine
from scripts import mcp_server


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


class TestDevHandoffMCPServer(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.plugin_root = Path(__file__).resolve().parent.parent
        self.data_dir = self.root / "plugin_data"
        self.ws = self.root / "demo_repo"
        self.ws.mkdir()

        # Init a real git repo with one tracked file and one untracked nested file
        _git(self.ws, "init")
        _git(self.ws, "config", "user.email", "test@example.com")
        _git(self.ws, "config", "user.name", "Test User")
        (self.ws / "src").mkdir()
        (self.ws / "src" / "app.py").write_text("def main():\n    return 1\n", encoding="utf-8")
        _git(self.ws, "add", ".")
        _git(self.ws, "commit", "-m", "init")
        (self.ws / "src" / "app.py").write_text("def main():\n    return 2\n", encoding="utf-8")

        # Seed initial state + HANDOFF.md + one archive file
        state = rolling_engine.default_state(self.ws)
        state["current_round"] = 2
        state["last_conv_id"] = "11111111-2222-3333-4444-555555555555"
        state["memory"]["hot"] = "Implemented core API."
        state["pitfalls"] = [
            {
                "id": "p_01",
                "scope": "global",
                "files": [],
                "rule": "Never auto-send handoff.",
                "pinned": False,
                "created_round": 1,
                "last_active_round": 2,
            },
            {
                "id": "p_02",
                "scope": "file",
                "files": ["src/app.py"],
                "rule": "Keep main() returning int.",
                "pinned": False,
                "created_round": 1,
                "last_active_round": 2,
            },
            {
                "id": "p_03",
                "scope": "file",
                "files": ["other/dormant.py"],
                "rule": "Sleeping trap on untouched path.",
                "pinned": False,
                "created_round": 1,
                "last_active_round": 1,
            },
        ]
        rolling_engine.save_state(self.ws, state)
        handoff_builder.write_handoff_file(self.ws, "# DevHandoff — Round 2\n\nInitial content.\n")
        arch_dir = rolling_engine.handoff_dir(self.ws) / "archive"
        arch_dir.mkdir(parents=True, exist_ok=True)
        (arch_dir / "round_01.md").write_text("# Round 1 Archive\nDetails.\n", encoding="utf-8")

        self.server = mcp_server.DevHandoffServer(self.plugin_root, self.data_dir)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _rpc(self, method: str, params: dict | None = None, req_id: int = 1) -> dict:
        resp = self.server.process_message({
            "jsonrpc": "2.0",
            "id": req_id,
            "method": method,
            "params": params or {},
        })
        self.assertIsNotNone(resp)
        return resp  # type: ignore[return-value]

    def test_protocol_handshake_and_visibility_redline(self) -> None:
        init = self._rpc("initialize", {"protocolVersion": "2025-03-26"})
        self.assertIn("tools", init["result"]["capabilities"])
        self.assertIn("resources", init["result"]["capabilities"])

        ping = self._rpc("ping")
        self.assertEqual(ping["result"], {})

        res_list = self._rpc("resources/list")
        resources = res_list["result"]["resources"]
        self.assertEqual(len(resources), 1)
        self.assertEqual(resources[0]["uri"], mcp_server.APP_URI)
        self.assertEqual(resources[0]["mimeType"], "text/html;profile=mcp-app")

        tools_resp = self._rpc("tools/list")
        tools = tools_resp["result"]["tools"]
        model_visible = []
        app_only = []
        for t in tools:
            vis = (t.get("_meta") or {}).get("ui", {}).get("visibility")
            if vis == ["app"]:
                app_only.append(t["name"])
            else:
                model_visible.append(t)

        # Red line: strictly 2 lazy tools exposed to host/model (open_dev_handoff + dev_handoff_run); all panel UI tools app-only
        self.assertEqual({t["name"] for t in model_visible}, {"open_dev_handoff", "dev_handoff_run"})
        open_tool = next(t for t in model_visible if t["name"] == "open_dev_handoff")
        meta = open_tool["_meta"]
        self.assertEqual(meta["ui"]["resourceUri"], mcp_server.APP_URI)
        entry_types = {e["type"] for e in meta["com.google.antigravity/ui"]["entrypoints"]}
        self.assertEqual(entry_types, {"aux_pane", "global"})
        self.assertEqual(len(app_only), 18)
        self.assertTrue({
            "get_host_env",
            "mutate_host_env",
            "mutate_repo_git_identity",
            "app_bootstrap_preview",
            "app_bootstrap_write",
            "app_pitfalls_list",
            "app_pitfalls_upsert",
            "app_pitfalls_delete",
        }.issubset(set(app_only)))

    def test_resources_read_returns_bundled_html(self) -> None:
        resp = self._rpc("resources/read", {"uri": mcp_server.APP_URI})
        self.assertNotIn("error", resp)
        contents = resp["result"]["contents"]
        self.assertEqual(len(contents), 1)
        html = contents[0]["text"]
        self.assertIn("<!DOCTYPE html>", html)
        self.assertNotIn("/*__INLINE_BUNDLE__*/", html)
        self.assertIn("updateModelContext", html)
        self.assertIn("env-modal", html)
        self.assertIn("mutate_host_env", html)
        self.assertLess(len(html.encode("utf-8")), 10 * 1024 * 1024)

    def test_dashboard_pitfall_mutations_edit_archive_and_reset(self) -> None:
        # 1. Switch workspace & verify active vs sleeping pitfall classification
        sw = self._rpc("tools/call", {"name": "set_workspace", "arguments": {"workspace": str(self.ws)}})
        dash = sw["result"]["structuredContent"]
        self.assertTrue(dash["has_workspace"])
        self.assertEqual(dash["current_round"], 2)
        self.assertEqual(dash["pitfall_stats"]["active"], 2)
        self.assertEqual(dash["pitfall_stats"]["sleeping"], 1)
        by_id = {p["id"]: p for p in dash["pitfalls"]}
        self.assertEqual(by_id["p_01"]["status"], "active")
        self.assertEqual(by_id["p_02"]["status"], "active")
        self.assertEqual(by_id["p_03"]["status"], "sleeping")
        self.assertEqual(by_id["p_03"]["ttl_remaining"], 3)

        # 2. Toggle pin on sleeping p_03
        pin_resp = self._rpc("tools/call", {
            "name": "mutate_pitfall",
            "arguments": {"workspace": str(self.ws), "action": "toggle_pin", "id": "p_03"},
        })
        p3 = next(p for p in pin_resp["result"]["structuredContent"]["pitfalls"] if p["id"] == "p_03")
        self.assertTrue(p3["pinned"])
        self.assertIsNone(p3["ttl_remaining"])

        # 3. Add a new file-scoped pitfall and verify auto-render updated HANDOFF.md
        add_resp = self._rpc("tools/call", {
            "name": "mutate_pitfall",
            "arguments": {
                "workspace": str(self.ws),
                "action": "add",
                "scope": "file",
                "files": ["src/app.py"],
                "rule": "Avoid blocking calls in main().",
                "pinned": True,
            },
        })
        add_dash = add_resp["result"]["structuredContent"]
        self.assertIn("Avoid blocking calls in main().", add_dash["handoff_markdown"])

        # 4. Archive p_02 and verify pitfalls_archive.md appears in archives
        arch_resp = self._rpc("tools/call", {
            "name": "mutate_pitfall",
            "arguments": {"workspace": str(self.ws), "action": "archive", "id": "p_02"},
        })
        arch_dash = arch_resp["result"]["structuredContent"]
        arch_names = {a["name"] for a in arch_dash["archives"]}
        self.assertIn("pitfalls_archive.md", arch_names)
        self.assertIn("round_01.md", arch_names)

        # 5. Read archive & verify path traversal is rejected
        rd_ok = self._rpc("tools/call", {
            "name": "read_archive",
            "arguments": {"workspace": str(self.ws), "filename": "round_01.md"},
        })
        self.assertIn("Round 1 Archive", rd_ok["result"]["structuredContent"]["content"])

        rd_bad = self._rpc("tools/call", {
            "name": "read_archive",
            "arguments": {"workspace": str(self.ws), "filename": "../state.json"},
        })
        self.assertTrue(rd_bad["result"].get("isError"))

        # 6. Manual edit & save HANDOFF.md
        save_resp = self._rpc("tools/call", {
            "name": "save_handoff",
            "arguments": {"workspace": str(self.ws), "markdown": "# Custom Handoff\nEdited in panel.\n"},
        })
        self.assertIn("Edited in panel.", save_resp["result"]["structuredContent"]["handoff_markdown"])

        # 7. Copy handoff (mock OS clipboard to avoid mutating user's live clipboard during unit tests)
        with mock.patch.object(mcp_server, "copy_text_to_clipboard", return_value=(True, "mock_win32")) as m_clip:
            cp = self._rpc("tools/call", {"name": "copy_handoff", "arguments": {"workspace": str(self.ws)}})
            self.assertTrue(cp["result"]["structuredContent"]["copied"])
            self.assertEqual(cp["result"]["structuredContent"]["method"], "mock_win32")
            m_clip.assert_called_once()

        # 8. Reset handoff keeping archives & verify backup created
        rst = self._rpc("tools/call", {
            "name": "reset_handoff",
            "arguments": {"workspace": str(self.ws), "keep_archives": True},
        })
        rst_dash = rst["result"]["structuredContent"]
        self.assertFalse(rst_dash["handoff_exists"])
        self.assertFalse(rst_dash["state_exists"])
        self.assertTrue((rolling_engine.handoff_dir(self.ws) / "archive" / "round_01.md").is_file())

    def test_stdio_subprocess_mcp_config_smoke(self) -> None:
        """Spawn mcp_server.py over real stdio JSON-RPC (matching mcp_config.json) and verify responses."""
        cfg = json.loads((self.plugin_root / "mcp_config.json").read_text(encoding="utf-8"))
        self.assertIn("handoff", cfg.get("mcpServers", {}))

        reqs = "\n".join([
            json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-03-26"}}),
            json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}}),
            json.dumps({"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "open_dev_handoff", "arguments": {"workspace": str(self.ws)}}}),
        ]) + "\n"

        proc = subprocess.run(
            [
                "cmd",
                "/d",
                "/c",
                str(self.plugin_root / "scripts" / "run_python.cmd"),
                "-u",
                str(self.plugin_root / "scripts" / "mcp_server.py"),
                "--plugin-root",
                str(self.plugin_root),
                "--data-dir",
                str(self.data_dir),
            ],
            input=reqs,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=15,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        self.assertEqual(proc.returncode, 0, msg=f"stderr: {proc.stderr}")
        lines = [ln for ln in proc.stdout.splitlines() if ln.strip()]
        self.assertEqual(len(lines), 3)
        r1, r2, r3 = [json.loads(ln) for ln in lines]
        self.assertEqual(r1["result"]["serverInfo"]["name"], "antigravity-dev-helper")
        self.assertEqual(len(r2["result"]["tools"]), 20)
        visible_tools = [t["name"] for t in r2["result"]["tools"] if not ((t.get("_meta") or {}).get("ui") or {}).get("visibility")]
        self.assertEqual(set(visible_tools), {"open_dev_handoff", "dev_handoff_run"})
        self.assertEqual(r3["result"]["structuredContent"]["current_round"], 2)

    def test_pack_card_discovery_token_gauge_and_conversation_title(self) -> None:
        self._rpc("tools/call", {"name": "set_workspace", "arguments": {"workspace": str(self.ws)}})
        fake_pb = {
            "11111111-2222-3333-4444-555555555555": {
                "title": "开发核心 API 与登录鉴权",
                "project_id": None,
            }
        }
        with mock.patch.object(mcp_server.chat_dehydrator, "load_pb_summaries", return_value=fake_pb):
            resp = self._rpc("tools/call", {"name": "list_packs", "arguments": {}})
            packs = resp["result"]["structuredContent"]["packs"]
            card = next(p for p in packs if Path(p["workspace_root"]).resolve() == self.ws.resolve())
            self.assertEqual(card["conversation_title"], "开发核心 API 与登录鉴权")
            self.assertEqual(card["conversation_title_source"], "pb")
            self.assertEqual(card["current_round"], 2)
            self.assertGreater(card["total_tokens_est"], 0)
            self.assertEqual(card["max_tokens"], 4000)
            self.assertTrue(card["handoff_exists"])
            self.assertTrue(card["accent"].startswith("#"))

    def test_host_env_modal_tools_and_repo_git_identity_override(self) -> None:
        # 1. Fetch initial isolated host env
        r0 = self._rpc("tools/call", {"name": "get_host_env", "arguments": {"workspace": str(self.ws)}})
        sc0 = r0["result"]["structuredContent"]
        self.assertTrue(sc0["has_workspace"])
        self.assertTrue(sc0["is_git_repo"])
        self.assertEqual(Path(sc0["profile_path"]).parent.resolve(), self.data_dir.resolve())
        self.assertEqual(sc0["git_identity"]["effective"]["source"], "repo_local")
        self.assertEqual(sc0["git_identity"]["effective"]["display"], "Test User <test@example.com>")

        # 2. Set profile default Git identity + upsert Java (stack:java) and Proxy (always) entries
        r1 = self._rpc("tools/call", {
            "name": "mutate_host_env",
            "arguments": {
                "workspace": str(self.ws),
                "action": "set_git_default",
                "name": "Default Dev",
                "email": "default@example.com",
            },
        })
        self.assertFalse(r1["result"].get("isError"))

        r2 = self._rpc("tools/call", {
            "name": "mutate_host_env",
            "arguments": {
                "workspace": str(self.ws),
                "action": "upsert",
                "category": "Proxy",
                "value": "http://user:secret@127.0.0.1:7897",
                "scope": "always",
                "pinned": True,
                "auto_render": True,
            },
        })
        sc2 = r2["result"]["structuredContent"]
        self.assertNotIn("secret", sc2["preview"]["markdown"])
        self.assertIn("http://***@127.0.0.1:7897", sc2["preview"]["markdown"])
        self.assertLessEqual(sc2["preview"]["tokens_est"], 500)
        self.assertIn("http://***@127.0.0.1:7897", sc2["dashboard"]["handoff_markdown"])

        r3 = self._rpc("tools/call", {
            "name": "mutate_host_env",
            "arguments": {
                "workspace": str(self.ws),
                "action": "upsert",
                "category": "Java",
                "value": "JDK 21 @ D:\\jdk-21",
                "scope": "stack:java",
                "pinned": False,
                "auto_render": True,
            },
        })
        sc3 = r3["result"]["structuredContent"]
        # Sleeping in Python repo
        self.assertEqual(sc3["preview"]["sleeping_count"], 1)
        self.assertNotIn("JDK 21", sc3["preview"]["markdown"])

        # 3. Reset repo-local Git identity -> falls back to profile default & re-renders HANDOFF.md
        r4 = self._rpc("tools/call", {
            "name": "mutate_repo_git_identity",
            "arguments": {"workspace": str(self.ws), "action": "reset", "auto_render": True},
        })
        sc4 = r4["result"]["structuredContent"]
        self.assertEqual(sc4["git_identity"]["effective"]["source"], "profile_default")
        self.assertIn("Default Dev <default@example.com>", sc4["dashboard"]["handoff_markdown"])

        # 4. Set repo-local override -> takes priority again
        r5 = self._rpc("tools/call", {
            "name": "mutate_repo_git_identity",
            "arguments": {
                "workspace": str(self.ws),
                "action": "set",
                "name": "Project Bot",
                "email": "bot@proj.dev",
                "auto_render": True,
            },
        })
        sc5 = r5["result"]["structuredContent"]
        self.assertEqual(sc5["git_identity"]["effective"]["source"], "repo_local")
        self.assertIn("Git 身份（项目局部优先）", sc5["dashboard"]["handoff_markdown"])
        self.assertIn("Project Bot <bot@proj.dev>", sc5["dashboard"]["handoff_markdown"])

        # 5. Toggle & remove entry cleanly
        proxy_id = next(e["id"] for e in sc5["entries"] if e["category"] == "Proxy")
        r6 = self._rpc("tools/call", {
            "name": "mutate_host_env",
            "arguments": {"workspace": str(self.ws), "action": "toggle_enabled", "id": proxy_id},
        })
        self.assertFalse(next(e for e in r6["result"]["structuredContent"]["entries"] if e["id"] == proxy_id)["enabled"])

        r7 = self._rpc("tools/call", {
            "name": "mutate_host_env",
            "arguments": {"workspace": str(self.ws), "action": "remove", "id": proxy_id},
        })
        self.assertTrue(all(e["id"] != proxy_id for e in r7["result"]["structuredContent"]["entries"]))

    def test_dev_handoff_run_prepare_inline_fallback_delta_persist_and_timeout(self) -> None:
        """Verify lazy MCP runner: <=3KB slim prepare payload (Cold-first trim), delta.json persistence + batch promote_pitfalls in assemble, subprocess timeout, and env_profile isolation."""
        transcript = self.root / "sample_transcript.jsonl"
        transcript.write_text(
            "\n".join([
                json.dumps({"step_index": 0, "source": "USER", "type": "USER_INPUT", "content": "修复 app.py 返回值并生成交接包"}),
                json.dumps({"step_index": 1, "source": "MODEL", "type": "PLANNER_RESPONSE", "content": "已把 main() 返回值更新为 2 并准备验证。"}),
            ]) + "\n",
            encoding="utf-8",
        )

        # 1. prepare returns strictly <= 3KB slim inline payload with inline_ready=True while persisting full files on disk
        prep_ok = self._rpc("tools/call", {
            "name": "dev_handoff_run",
            "arguments": {
                "action": "prepare",
                "workspace": str(self.ws),
                "transcript": str(transcript),
            },
        })
        self.assertFalse(prep_ok["result"].get("isError"))
        sc_prep = prep_ok["result"]["structuredContent"]
        prep_text = prep_ok["result"]["content"][0]["text"]
        self.assertTrue(sc_prep["inline_ready"])
        self.assertLessEqual(len(prep_text.encode("utf-8")), mcp_server.PREPARE_INLINE_MAX_BYTES)
        self.assertLessEqual(sc_prep["slim_bytes"], 3072)
        self.assertIn("inline_ready=true", prep_text)
        self.assertIn("delta keys:", prep_text)
        self.assertIn("promote_pitfalls", prep_text)
        self.assertIn("Hot:", prep_text)
        self.assertIn("Warm:", prep_text)
        self.assertIn("Cold:", prep_text)
        self.assertIn("Plan.current_task:", prep_text)
        self.assertIn("Active Pitfalls", prep_text)
        self.assertNotIn("pending_brief_markdown", sc_prep)
        # Full pending_brief.md & pending_meta.json are still persisted on disk for assemble / offline fallback
        self.assertTrue(Path(sc_prep["brief_path"]).is_file())
        self.assertTrue(Path(sc_prep["meta_path"]).is_file())
        self.assertIn("Pending Handoff Brief", Path(sc_prep["brief_path"]).read_text(encoding="utf-8"))

        # 2. prepare over 3KB budget -> trims Cold FIRST while preserving Warm / Hot / Plan intact
        state_path = rolling_engine.handoff_dir(self.ws) / rolling_engine.STATE_FILE_NAME
        orig_state = json.loads(state_path.read_text(encoding="utf-8"))
        bloated_state = json.loads(json.dumps(orig_state))
        bloated_state["memory"]["cold"] = "OLD_COLD_MARKER " + ("历史早期里程碑记录。" * 260)
        bloated_state["memory"]["warm"] = "KEEP_WARM_EXACT_TOKEN"
        bloated_state["memory"]["hot"] = "KEEP_HOT_EXACT_TOKEN"
        bloated_state["plan"]["current_task"] = "KEEP_PLAN_TASK_EXACT"
        state_path.write_text(json.dumps(bloated_state, ensure_ascii=False, indent=2), encoding="utf-8")
        try:
            prep_trim = self._rpc("tools/call", {
                "name": "dev_handoff_run",
                "arguments": {
                    "action": "prepare",
                    "workspace": str(self.ws),
                    "transcript": str(transcript),
                },
            })
            self.assertFalse(prep_trim["result"].get("isError"))
            trim_text = prep_trim["result"]["content"][0]["text"]
            sc_trim = prep_trim["result"]["structuredContent"]
            self.assertTrue(sc_trim["inline_ready"])
            self.assertLessEqual(len(trim_text.encode("utf-8")), 3072)
            self.assertIn("cold", sc_trim["trimmed"])
            self.assertIn("KEEP_WARM_EXACT_TOKEN", trim_text)
            self.assertIn("KEEP_HOT_EXACT_TOKEN", trim_text)
            self.assertIn("KEEP_PLAN_TASK_EXACT", trim_text)
        finally:
            state_path.write_text(json.dumps(orig_state, ensure_ascii=False, indent=2), encoding="utf-8")

        # 3. assemble with schema-invalid delta -> delta.json is STILL persisted on disk for audit/retry before failing cleanly
        bad_asm = self._rpc("tools/call", {
            "name": "dev_handoff_run",
            "arguments": {
                "action": "assemble",
                "workspace": str(self.ws),
                "delta": {"unexpected_only": True},
            },
        })
        self.assertTrue(bad_asm["result"].get("isError"))
        delta_file = rolling_engine.handoff_dir(self.ws) / "delta.json"
        self.assertTrue(delta_file.is_file())
        self.assertTrue(bad_asm["result"]["structuredContent"]["delta_persisted"])

        # 4. assemble with valid delta + batch promote_pitfalls (2 valid + 1 invalid for partial-error resilience)
        valid_delta = {
            "round_hot": "完成 app.py 返回值修正并验证 dev_handoff_run MCP 快速链路。",
            "promoted_warm": "R2: Implemented core API.",
            "merged_cold": "R1: 初始化仓库与核心框架。",
            "updated_plan": {
                "completed": ["Phase 1: 核心 API", "Phase 2: MCP 快速链路"],
                "current_task": "准备下轮扩展",
                "next_steps": ["补充更多回归验证"],
            },
            "pitfall_ops": {"add": [], "merge": [], "retire": []},
            "focus_files": [{"path": "src/app.py", "reason": "核心入口"}],
        }
        asm_ok = self._rpc("tools/call", {
            "name": "dev_handoff_run",
            "arguments": {
                "action": "assemble",
                "workspace": str(self.ws),
                "delta": valid_delta,
                "promote_pitfalls": [
                    {
                        "id": "batch-fast-path-1",
                        "tags": ["antigravity-mcp"],
                        "severity": "high",
                        "rule": "prepare 载荷严格 <= 3KB，避免宿主截断落盘 output.txt。",
                        "why": "消除活会话多余的回读轮次。",
                    },
                    {
                        "id": "atomic-write",
                        "tags": ["global"],
                        "severity": "critical",
                        "rule": "所有持久化 JSON/状态文件必须使用 tmp + flush + fsync + os.replace 原子写入（批量更新验证）。",
                    },
                    {
                        "id": "bad id with spaces!",
                        "tags": ["global"],
                        "rule": "非法 ID 应触发 warning 但不阻塞合法条目落盘。",
                    },
                ],
            },
        })
        self.assertFalse(asm_ok["result"].get("isError"))
        asm_text = asm_ok["result"]["content"][0]["text"]
        sc_asm = asm_ok["result"]["structuredContent"]
        self.assertTrue(sc_asm["delta_persisted"])
        self.assertEqual(sc_asm["current_round"], 3)
        self.assertLessEqual(sc_asm["core_tokens_est"], 4000)
        self.assertLessEqual(sc_asm["host_env_tokens_est"], 500)
        self.assertIn("promoted=2", asm_text)
        self.assertIn("warnings=1", asm_text)
        prom_info = sc_asm["promoted_pitfalls"]
        self.assertEqual(prom_info["attempted"], 3)
        self.assertEqual(prom_info["succeeded"], 2)
        self.assertEqual(prom_info["created"], ["batch-fast-path-1"])
        self.assertEqual(prom_info["updated"], ["atomic-write"])
        self.assertEqual(len(prom_info["warnings"]), 1)
        self.assertEqual(Path(prom_info["pitfalls_path"]).parent.resolve(), self.data_dir.resolve())
        persisted_pitfalls = json.loads(Path(prom_info["pitfalls_path"]).read_text(encoding="utf-8"))["items"]
        self.assertTrue(any(it["id"] == "batch-fast-path-1" for it in persisted_pitfalls))
        self.assertEqual(json.loads(delta_file.read_text(encoding="utf-8"))["round_hot"], valid_delta["round_hot"])
        handoff_txt = (rolling_engine.handoff_dir(self.ws) / "HANDOFF.md").read_text(encoding="utf-8")
        self.assertIn("dev_handoff_run MCP 快速链路", handoff_txt)

        # 5. Subprocess timeout guard -> returns structured isError + timed_out=True without crashing MCP server
        with mock.patch.object(
            mcp_server.subprocess,
            "run",
            side_effect=subprocess.TimeoutExpired(cmd=["python", "cli/main.py"], timeout=1.0),
        ):
            to_resp = self._rpc("tools/call", {
                "name": "dev_handoff_run",
                "arguments": {"action": "probe", "workspace": str(self.ws), "timeout_sec": 1.0},
            })
            self.assertTrue(to_resp["result"].get("isError"))
            self.assertTrue(to_resp["result"]["structuredContent"]["timed_out"])
            self.assertIn("timed out", to_resp["result"]["content"][0]["text"].lower())

        # 6. env_profile & git_identity via dev_handoff_run stay isolated to self.data_dir
        ep_set = self._rpc("tools/call", {
            "name": "dev_handoff_run",
            "arguments": {
                "action": "env_profile",
                "subaction": "set",
                "category": "Java",
                "value": "JDK 21 @ D:\\jdk-21",
                "scope": "stack:java",
            },
        })
        self.assertFalse(ep_set["result"].get("isError"))
        self.assertEqual(
            Path(ep_set["result"]["structuredContent"]["profile_path"]).parent.resolve(),
            self.data_dir.resolve(),
        )

        gid_show = self._rpc("tools/call", {
            "name": "dev_handoff_run",
            "arguments": {"action": "git_identity", "subaction": "show", "workspace": str(self.ws)},
        })
        self.assertFalse(gid_show["result"].get("isError"))
        self.assertEqual(gid_show["result"]["structuredContent"]["effective_identity"]["source"], "repo_local")


if __name__ == "__main__":
    unittest.main()
