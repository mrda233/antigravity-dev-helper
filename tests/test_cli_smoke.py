# -*- coding: utf-8 -*-
"""Smoke tests for antigravity-dev-helper CLI package."""

import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

from cli import (
    __version__,
    chat_dehydrator,
    env_probe,
    handoff_builder,
    main as cli_main,
    pitfall_manager,
    rolling_engine,
    token_utils,
)


class TestCLISmoke(unittest.TestCase):
    def test_modules_importable_and_version_set(self) -> None:
        plugin_meta = json.loads((Path(__file__).resolve().parent.parent / "plugin.json").read_text(encoding="utf-8"))
        self.assertEqual(__version__, plugin_meta["version"])
        self.assertTrue(callable(env_probe.probe_workspace))
        self.assertTrue(callable(chat_dehydrator.dehydrate_transcript))
        self.assertTrue(callable(rolling_engine.write_pending_brief))
        self.assertTrue(callable(rolling_engine.apply_delta_and_roll))
        self.assertTrue(callable(rolling_engine.call_external_llm_api))
        self.assertTrue(callable(pitfall_manager.apply_pitfall_ops))
        self.assertTrue(callable(handoff_builder.build_handoff_markdown))
        self.assertTrue(callable(token_utils.estimate_tokens))

    def test_prompt_template_and_skill_exist(self) -> None:
        root = Path(cli_main.__file__).resolve().parent.parent
        prompt_path = root / "cli" / "prompts" / "rolling_summary.txt"
        skill_path = root / "skills" / "handoff" / "SKILL.md"
        self.assertTrue(prompt_path.is_file())
        self.assertTrue(skill_path.is_file())
        self.assertIn("pitfall_ops", prompt_path.read_text(encoding="utf-8"))
        skill_text = skill_path.read_text(encoding="utf-8")
        self.assertIn("prepare", skill_text)
        self.assertIn("assemble", skill_text)
        # Fast-path guardrails & slimness checks
        self.assertLessEqual(len(skill_text.splitlines()), 160)
        self.assertIn("inline_ready: true", skill_text)
        self.assertIn("output.txt", skill_text)
        self.assertIn("promote_pitfalls", skill_text)
        self.assertIn("[assemble ok]", skill_text)
        self.assertIn("HANDOFF.md", skill_text)

    def test_cli_probe_and_pitfall_list_smoke(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            for cmd in (["probe", "--workspace", tmp], ["pitfall", "list", "--workspace", tmp]):
                buf = io.StringIO()
                with redirect_stdout(buf):
                    rc = cli_main.main(cmd)
                self.assertEqual(rc, 0)
                data = json.loads(buf.getvalue())
                self.assertTrue(data["ok"])


if __name__ == "__main__":
    unittest.main()
