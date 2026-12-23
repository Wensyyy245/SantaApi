"""Check the commands used by BotHost without a token or Telegram traffic."""

import json
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class StartupTests(unittest.TestCase):
    def test_host_and_module_commands_reach_the_cli(self):
        manifest = json.loads((ROOT / "bothost.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["main"], "main.py")
        for args in ([manifest["main"]], ["-m", "santa"], ["-m", "santa.bot"]):
            with self.subTest(command=args):
                result = subprocess.run(
                    [sys.executable, *args, "--help"],
                    cwd=ROOT,
                    capture_output=True,
                    encoding="utf-8",
                    timeout=45,
                )
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn("--check", result.stdout)
                self.assertIn("SantaApi", result.stdout)
