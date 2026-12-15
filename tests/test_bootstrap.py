# -*- coding: utf-8 -*-
"""
Unit & MCP integration tests for cli/pitfalls_store.py (Project Bootstrap Pack & Global Pitfalls).
Pure Python 3 standard library unittest.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

PLUGIN_ROOT = Path(__file__).resolve().parent.parent
if str(PLUGIN_ROOT) not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT))

from cli import env_profile, pitfalls_store  # noqa: E402
from scripts import mcp_server  # noqa: E402


def _git(cwd: Path, *args: str) -> None:
    proc = subprocess.run(
        ["git", *args],
        cwd=str(cwd),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=True,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    _ = proc.stdout


class TestBootstrapAndPitfallsStore(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.data_dir = self.root / "plugin_data"
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.ws = self.root / "sample_repo"
        self.ws.mkdir(parents=True, exist_ok=True)
        self._env_patch = mock.patch.dict(
            os.environ,
            {env_profile.DATA_DIR_ENV_VAR: str(self.data_dir)},
        )
        self._env_patch.start()

    def tearDown(self) -> None:
        self._env_patch.stop()
        self.tmp.cleanup()

    def test_01_first_init_seeds_pitfalls_and_returns_fingerprint(self) -> None:
        pfile = pitfalls_store.get_pitfalls_path()
        self.assertFalse(pfile.exists())

        res = pitfalls_store.generate_bootstrap(
            workspace=self.ws,
        )
        self.assertTrue(res["ok"])
        self.assertTrue(res["initialized"])
        self.assertTrue(pfile.is_file())

        data = json.loads(pfile.read_text(encoding="utf-8"))
        self.assertEqual(data["version"], 1)
        self.assertGreaterEqual(len(data["items"]), 6)

        md = res["bootstrap_markdown"]
        self.assertIn("## Project Bootstrap Pack", md)
        self.assertIn("### 1. Environment Fingerprint", md)
        self.assertIn("### 2. Global Red Lines", md)
        self.assertIn("atomic-write", md)

    def test_02_tag_filter_and_priority_sorting(self) -> None:
        # Initialize seed first, then promote custom normal/critical entries on mcp-app-ui & llm-cache
        pitfalls_store.promote_pitfall(
            pitfall_id="ui-normal-old",
            tags=["mcp-app-ui"],
            severity="normal",
            rule="普通 UI 提示：保持卡片内边距一致。",
        )
        pitfalls_store.promote_pitfall(
            pitfall_id="ui-critical-new",
            tags=["MCP-APP-UI"],
            severity="critical",
            rule="关键 UI 约束：严禁注入未转义 innerHTML。",
        )
        pitfalls_store.promote_pitfall(
            pitfall_id="cache-only-rule",
            tags=["llm-cache"],
            severity="critical",
            rule="仅属于 llm-cache 的专用规则，不应出现在 mcp-app-ui 中。",
        )

        res = pitfalls_store.generate_bootstrap(tags=["mcp-app-ui"], workspace=self.ws)
        md = res["bootstrap_markdown"]

        self.assertIn("atomic-write", md)
        self.assertIn("ui-syntax-check", md)
        self.assertIn("ui-critical-new", md)
        self.assertIn("ui-normal-old", md)
        self.assertNotIn("cache-only-rule", md)
        self.assertNotIn("llm-cache-prefix", md)

        # Global section appears before Matched Pitfalls, and critical precedes normal inside Matched Pitfalls
        pos_global = md.index("atomic-write")
        pos_crit = md.index("ui-critical-new")
        pos_norm = md.index("ui-normal-old")
        self.assertLess(pos_global, pos_crit)
        self.assertLess(pos_crit, pos_norm)

    def test_03_promote_upsert_and_validation(self) -> None:
        r1 = pitfalls_store.promote_pitfall(
            pitfall_id="urllib-timeout-required",
            tags=["Python-Stdlib", "python-stdlib"],
            severity="high",
            rule="urllib.request.urlopen 必须显式指定 timeout。",
            why="避免网络异常时永久阻塞。",
            source_project="antigravity-dev-helper",
        )
        self.assertTrue(r1["ok"])
        self.assertEqual(r1["operation"], "created")
        total_after_create = r1["total_pitfalls"]

        r2 = pitfalls_store.promote_pitfall(
            pitfall_id="urllib-timeout-required",
            tags=["python-stdlib"],
            severity="critical",
            rule="urllib.request.urlopen 必须显式设置 timeout=15。",
            why="更新后的严苛约束。",
        )
        self.assertTrue(r2["ok"])
        self.assertEqual(r2["operation"], "updated")
        self.assertEqual(r2["total_pitfalls"], total_after_create)

        listed = pitfalls_store.list_pitfalls(tags=["python-stdlib"])
        matched = [x for x in listed["items"] if x["id"] == "urllib-timeout-required"]
        self.assertEqual(len(matched), 1)
        self.assertEqual(matched[0]["severity"], "critical")
        self.assertIn("timeout=15", matched[0]["rule"])

        with self.assertRaises(ValueError):
            pitfalls_store.promote_pitfall(pitfall_id="bad id!", tags=["global"], rule="x")
        with self.assertRaises(ValueError):
            pitfalls_store.promote_pitfall(pitfall_id="valid-id", tags=[], rule="x")
        with self.assertRaises(ValueError):
            pitfalls_store.promote_pitfall(pitfall_id="valid-id", tags=["global"], rule="   ")
        with self.assertRaises(ValueError):
            pitfalls_store.promote_pitfall(pitfall_id="valid-id", tags=["global"], rule="ok", severity="bogus")

    def test_04_max_items_and_12kb_byte_cap_truncation(self) -> None:
        long_text = "超长避坑规则内容用于测试 12KB 硬截断护栏，" * 25
        for i in range(30):
            pitfalls_store.promote_pitfall(
                pitfall_id=f"bulk-rule-{i:02d}",
                tags=["bulk-test"],
                severity="normal" if i % 2 == 0 else "high",
                rule=f"[{i:02d}] {long_text}",
                why="长度压测。",
            )

        # Case A: max_items=10 caps item count <= 10 and bytes <= 12 KB
        res_10 = pitfalls_store.generate_bootstrap(tags=["bulk-test"], workspace=self.ws, max_items=10)
        self.assertLessEqual(res_10["included_count"], 10)
        self.assertLessEqual(len(res_10["bootstrap_markdown"].encode("utf-8")), 12 * 1024)

        # Case B: max_items=50 with 30 giant entries forces 12 KB byte trimming + omission notice
        res_50 = pitfalls_store.generate_bootstrap(tags=["bulk-test"], workspace=self.ws, max_items=50)
        self.assertTrue(res_50["byte_truncated"])
        self.assertLessEqual(len(res_50["bootstrap_markdown"].encode("utf-8")), 12 * 1024)
        self.assertIn("omitted to stay within 12 KB cap", res_50["bootstrap_markdown"])

    def test_05_write_file_and_git_exclude_dedup(self) -> None:
        _git(self.ws, "init")
        res1 = pitfalls_store.generate_bootstrap(
            tags=["python-stdlib"],
            workspace=self.ws,
            write_file=True,
        )
        out_path = self.ws / ".antigravity" / "bootstrap.md"
        self.assertEqual(Path(res1["written_path"]).resolve(), out_path.resolve())
        self.assertTrue(out_path.is_file())
        self.assertEqual(out_path.read_text(encoding="utf-8"), res1["bootstrap_markdown"])
        self.assertTrue(res1["git_exclude_ok"])

        exclude_file = self.ws / ".git" / "info" / "exclude"
        self.assertTrue(exclude_file.is_file())
        exc_txt_1 = exclude_file.read_text(encoding="utf-8")
        self.assertEqual(exc_txt_1.count(".antigravity/bootstrap.md"), 1)

        # Second write_file=True must not duplicate the exclude entry
        pitfalls_store.generate_bootstrap(
            tags=["python-stdlib"],
            workspace=self.ws,
            write_file=True,
        )
        exc_txt_2 = exclude_file.read_text(encoding="utf-8")
        self.assertEqual(exc_txt_2.count(".antigravity/bootstrap.md"), 1)

        # write_file=True without workspace must fail cleanly
        with self.assertRaises(ValueError):
            pitfalls_store.generate_bootstrap(workspace=None, write_file=True)

    def test_06_corrupt_pitfalls_json_self_healing_backup(self) -> None:
        pfile = pitfalls_store.get_pitfalls_path()
        pfile.parent.mkdir(parents=True, exist_ok=True)
        pfile.write_text("{ broken json !!!", encoding="utf-8")

        res = pitfalls_store.generate_bootstrap(workspace=self.ws)
        self.assertTrue(res["ok"])
        self.assertTrue(res["warnings"])
        self.assertIn("corrupt", res["warnings"][0].lower())
        self.assertIn("## Project Bootstrap Pack", res["bootstrap_markdown"])
        self.assertIn("atomic-write", res["bootstrap_markdown"])

        backups = list(pfile.parent.glob("pitfalls.json.corrupt.*"))
        self.assertEqual(len(backups), 1)
        self.assertEqual(backups[0].read_text(encoding="utf-8"), "{ broken json !!!")
        # Recovered pitfalls.json is now valid JSON
        reloaded = json.loads(pfile.read_text(encoding="utf-8"))
        self.assertGreaterEqual(len(reloaded["items"]), 6)

    def test_07_mcp_dev_handoff_run_bootstrap_and_promote(self) -> None:
        srv = mcp_server.DevHandoffServer(PLUGIN_ROOT, self.data_dir)

        # Schema redline: still only 2 visible tools, workspace_dir NOT added as duplicate schema field
        tools = srv.list_tools_payload()
        visible = [t for t in tools if not ((t.get("_meta") or {}).get("ui") or {}).get("visibility")]
        self.assertEqual([t["name"] for t in visible], ["open_dev_handoff", "dev_handoff_run"])
        runner_props = visible[1]["inputSchema"]["properties"]
        self.assertIn("workspace", runner_props)
        self.assertNotIn("workspace_dir", runner_props)
        self.assertIn("bootstrap", runner_props["action"]["enum"])
        self.assertIn("promote_pitfall", runner_props["action"]["enum"])

        # 1. No workspace -> skips directory & Git probes cleanly
        no_ws_resp = srv.process_message({
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {
                "name": "dev_handoff_run",
                "arguments": {"action": "bootstrap", "tags": ["antigravity-mcp"]},
            },
        })
        assert no_ws_resp is not None
        self.assertFalse(no_ws_resp["result"].get("isError"))
        sc_no_ws = no_ws_resp["result"]["structuredContent"]
        self.assertEqual(Path(sc_no_ws["pitfalls_path"]).parent.resolve(), self.data_dir.resolve())
        self.assertIn("workspace: (not provided)", sc_no_ws["bootstrap_markdown"])
        self.assertIn("git_branch: (skipped: no workspace)", sc_no_ws["bootstrap_markdown"])

        # 2. promote_pitfall via MCP (including leading '-' in rule/why to verify argparse safety)
        prom_resp = srv.process_message({
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/call",
            "params": {
                "name": "dev_handoff_run",
                "arguments": {
                    "action": "promote_pitfall",
                    "id": "dash-safe-arg",
                    "tags": ["python-stdlib"],
                    "severity": "critical",
                    "rule": "-flag 开头文本也能安全传入 CLI。",
                    "why": "-dash 前缀防 argparse 误解析。",
                    "source_project": "antigravity-dev-helper",
                },
            },
        })
        assert prom_resp is not None
        self.assertFalse(prom_resp["result"].get("isError"))
        self.assertEqual(prom_resp["result"]["structuredContent"]["operation"], "created")

        # 3. list_pitfalls via MCP
        list_resp = srv.process_message({
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {
                "name": "dev_handoff_run",
                "arguments": {"action": "list_pitfalls", "tags": ["python-stdlib"]},
            },
        })
        assert list_resp is not None
        self.assertFalse(list_resp["result"].get("isError"))
        ids = [it["id"] for it in list_resp["result"]["structuredContent"]["items"]]
        self.assertIn("dash-safe-arg", ids)

        # 4. workspace_dir alias compatibility + write_file
        _git(self.ws, "init")
        alias_resp = srv.process_message({
            "jsonrpc": "2.0",
            "id": 4,
            "method": "tools/call",
            "params": {
                "name": "dev_handoff_run",
                "arguments": {
                    "action": "bootstrap",
                    "workspace_dir": str(self.ws),
                    "tags": ["python-stdlib"],
                    "write_file": True,
                },
            },
        })
        assert alias_resp is not None
        self.assertFalse(alias_resp["result"].get("isError"))
        sc_alias = alias_resp["result"]["structuredContent"]
        self.assertIn("dash-safe-arg", sc_alias["bootstrap_markdown"])
        self.assertTrue((self.ws / ".antigravity" / "bootstrap.md").is_file())
        self.assertTrue(sc_alias["git_exclude_ok"])

    def test_08_delete_pitfall_project_brief_and_five_app_only_tools(self) -> None:
        # 1. Backend delete_pitfall(data_dir, id) + build_bootstrap_pack(project_brief=...)
        pitfalls_store.promote_pitfall(
            pitfall_id="temp-rule-to-delete",
            tags=["python-stdlib"],
            severity="normal",
            rule="临时规则用于验证删除逻辑。",
            data_dir=self.data_dir,
        )
        pack = pitfalls_store.build_bootstrap_pack(
            tags=["python-stdlib"],
            workspace=self.ws,
            project_brief="开发一个 Galgame 翻译插件",
            data_dir=self.data_dir,
        )
        self.assertTrue(pack["ok"])
        self.assertIn("text", pack)
        self.assertIn("available_tags", pack)
        self.assertIn("matched_count", pack)
        self.assertIn("byte_size", pack)
        self.assertIn("truncated", pack)
        self.assertIn("开发一个 Galgame 翻译插件", pack["text"])
        self.assertIn("temp-rule-to-delete", pack["text"])

        del_ok = pitfalls_store.delete_pitfall(self.data_dir, "temp-rule-to-delete")
        self.assertTrue(del_ok["ok"])
        self.assertTrue(del_ok["deleted"])
        del_miss = pitfalls_store.delete_pitfall(self.data_dir, "nonexistent-id")
        self.assertTrue(del_miss["ok"])
        self.assertFalse(del_miss["deleted"])

        # 2. Verify 5 app_* tools are visibility=["app"] and zero new LLM tools/schema added
        srv = mcp_server.DevHandoffServer(PLUGIN_ROOT, self.data_dir)
        tools = srv.list_tools_payload()
        visible = [t for t in tools if not ((t.get("_meta") or {}).get("ui") or {}).get("visibility")]
        self.assertEqual([t["name"] for t in visible], ["open_dev_handoff", "dev_handoff_run"])
        app_tools = {t["name"] for t in tools if ((t.get("_meta") or {}).get("ui") or {}).get("visibility") == ["app"]}
        self.assertTrue({
            "app_bootstrap_preview",
            "app_bootstrap_write",
            "app_pitfalls_list",
            "app_pitfalls_upsert",
            "app_pitfalls_delete",
        }.issubset(app_tools))

        # 3. app_pitfalls_list -> app_pitfalls_upsert -> app_bootstrap_preview -> app_bootstrap_write -> app_pitfalls_delete
        r_list = srv.process_message({
            "jsonrpc": "2.0", "id": 10, "method": "tools/call",
            "params": {"name": "app_pitfalls_list", "arguments": {}},
        })
        assert r_list is not None
        self.assertFalse(r_list["result"].get("isError"))
        self.assertIn("global", r_list["result"]["structuredContent"]["available_tags"])

        r_up = srv.process_message({
            "jsonrpc": "2.0", "id": 11, "method": "tools/call",
            "params": {
                "name": "app_pitfalls_upsert",
                "arguments": {
                    "id": "ui-app-rule",
                    "tags": ["mcp-app-ui"],
                    "severity": "critical",
                    "rule": "侧边栏必须实现 clipboard + textarea execCommand 双层复制兜底。",
                    "why": "受限 WebView 可能拦截 navigator.clipboard。",
                    "source_project": "antigravity-dev-helper",
                },
            },
        })
        assert r_up is not None
        self.assertFalse(r_up["result"].get("isError"))
        self.assertEqual(r_up["result"]["structuredContent"]["operation"], "created")
        self.assertTrue(any(x["id"] == "ui-app-rule" for x in r_up["result"]["structuredContent"]["items"]))

        r_prev = srv.process_message({
            "jsonrpc": "2.0", "id": 12, "method": "tools/call",
            "params": {
                "name": "app_bootstrap_preview",
                "arguments": {
                    "tags": ["mcp-app-ui"],
                    "project_brief": "构建 MCP App 侧边栏插件",
                },
            },
        })
        assert r_prev is not None
        self.assertFalse(r_prev["result"].get("isError"))
        sc_prev = r_prev["result"]["structuredContent"]
        self.assertIn("ui-app-rule", sc_prev["text"])
        self.assertIn("构建 MCP App 侧边栏插件", sc_prev["text"])
        self.assertGreater(sc_prev["byte_size"], 0)
        self.assertGreaterEqual(sc_prev["matched_count"], 3)

        _git(self.ws, "init")
        r_write = srv.process_message({
            "jsonrpc": "2.0", "id": 13, "method": "tools/call",
            "params": {
                "name": "app_bootstrap_write",
                "arguments": {
                    "tags": ["mcp-app-ui"],
                    "workspace": str(self.ws),
                    "project_brief": "构建 MCP App 侧边栏插件",
                },
            },
        })
        assert r_write is not None
        self.assertFalse(r_write["result"].get("isError"))
        self.assertTrue((self.ws / ".antigravity" / "bootstrap.md").is_file())
        self.assertTrue(r_write["result"]["structuredContent"]["git_exclude_ok"])

        r_del = srv.process_message({
            "jsonrpc": "2.0", "id": 14, "method": "tools/call",
            "params": {"name": "app_pitfalls_delete", "arguments": {"id": "ui-app-rule"}},
        })
        assert r_del is not None
        self.assertFalse(r_del["result"].get("isError"))
        self.assertTrue(r_del["result"]["structuredContent"]["deleted"])
        self.assertFalse(any(x["id"] == "ui-app-rule" for x in r_del["result"]["structuredContent"]["items"]))

        # 4. Bundled UI HTML contains bootstrap card & pitfalls modal
        html_txt = (PLUGIN_ROOT / "ui" / "handoff_app.html").read_text(encoding="utf-8")
        for marker in ("bootstrap-card", "pitfalls-modal", "app_bootstrap_preview", "app_pitfalls_upsert", "app_pitfalls_delete"):
            self.assertIn(marker, html_txt)


if __name__ == "__main__":
    unittest.main()
