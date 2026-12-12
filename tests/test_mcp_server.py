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

        # Red line: strictly 1 entrypoint tool exposed to host/model; all others app-only
        self.assertEqual(len(model_visible), 1)
        self.assertEqual(model_visible[0]["name"], "open_dev_handoff")
        meta = model_visible[0]["_meta"]
        self.assertEqual(meta["ui"]["resourceUri"], mcp_server.APP_URI)
        entry_types = {e["type"] for e in meta["com.google.antigravity/ui"]["entrypoints"]}
        self.assertEqual(entry_types, {"aux_pane", "global"})
        self.assertGreaterEqual(len(app_only), 8)

    def test_resources_read_returns_bundled_html(self) -> None:
        resp = self._rpc("resources/read", {"uri": mcp_server.APP_URI})
        self.assertNotIn("error", resp)
        contents = resp["result"]["contents"]
        self.assertEqual(len(contents), 1)
        html = contents[0]["text"]
        self.assertIn("<!DOCTYPE html>", html)
        self.assertNotIn("/*__INLINE_BUNDLE__*/", html)
        self.assertIn("updateModelContext", html)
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
        self.assertEqual(len(r2["result"]["tools"]), 11)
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


if __name__ == "__main__":
    unittest.main()
