import json
import subprocess
import tempfile
import unittest
from pathlib import Path

from agent_state.cli import main
from agent_state.config import Agent, Config
from agent_state.harvest import harvest_agent
from agent_state.patterns import matches
from agent_state.scan import scan_text


def write(root: Path, rel: str, text: str) -> None:
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text)


class PatternTests(unittest.TestCase):
    def test_globs(self):
        self.assertTrue(matches("SOUL.md", ["SOUL.md"]))
        self.assertTrue(matches("memory/2026-01-01.md", ["memory/*.md"]))
        self.assertFalse(matches("memory/a/b.md", ["memory/*.md"]))
        self.assertTrue(matches("skills/x/y/SKILL.md", ["skills/**/SKILL.md"]))
        self.assertTrue(matches("skills/SKILL.md", ["skills/**/SKILL.md"]))
        self.assertTrue(matches("a/b/c.db", ["**/*.db"]))
        self.assertFalse(matches("SOUL.md.bak", ["SOUL.md"]))


class ScanTests(unittest.TestCase):
    def test_detects_without_leaking(self):
        hits = scan_text("ok\napi_key = 'abcdef0123456789abcdef'\n-----BEGIN RSA PRIVATE KEY-----")
        self.assertEqual([(h.rule, h.line) for h in hits], [("secret-assignment", 2), ("private-key", 3)])
        self.assertFalse(hasattr(hits[0], "value"))

    def test_key_must_end_in_the_secret_word(self):
        self.assertEqual(scan_text("tokenizer = abcdefghijklmnop12345678"), [])
        self.assertEqual(scan_text("max_tokens_per_request: 1234567890123456789"), [])

    def test_placeholder_values_are_not_secrets(self):
        for line in (
            "NOTION_API_KEY=your-notion-key-here",
            "export WANDB_API_KEY=your_api_key_value_0000",
            "api_key: placeholderplaceholder",
            "OPENAI_API_KEY=sk-xxxxxxxxxxxxxxxxxxxxxxxxxxxx",
            "WEBHOOK_SECRET=changeme-changeme-changeme",
            "Authorization: Bearer example-token-example-token",
        ):
            self.assertEqual(scan_text(line), [], line)

    def test_key_name_never_excuses_a_real_value(self):
        for key in ("MY_API_KEY", "EXAMPLE_TOKEN", "your_secret"):
            hits = scan_text(f"{key} = 'q8Zt3LmP0vXa9RbN2cYw'")
            self.assertEqual([h.rule for h in hits], ["secret-assignment"], key)

    def test_real_secret_beside_a_placeholder_is_still_caught(self):
        hits = scan_text("api_key=your-key-here-please-0000 then token=q8Zt3LmP0vXa9RbN2cYw")
        self.assertEqual([h.rule for h in hits], ["secret-assignment"])

    def test_provider_formats_ignore_the_placeholder_filter(self):
        hits = scan_text("ghp_" + "A1b2C3d4E5" * 4)
        self.assertEqual([h.rule for h in hits], ["github-token"])

    def test_clean_prose(self):
        self.assertEqual(scan_text("I prefer short answers.\nThe token budget is fine."), [])


class HarvestTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.src, self.store = root / "src", root / "store"
        self.src.mkdir()
        self.agent = Agent(
            "hermes",
            self.src,
            include=["SOUL.md", "memories/*.md", "skills/**/SKILL.md"],
            exclude=["skills/private/**"],
            review=["SOUL.md"],
            max_file_bytes=2000,
        )
        self.cfg = Config(self.store, "t", "t@t", {"hermes": self.agent})
        write(self.src, "SOUL.md", "be kind")
        write(self.src, "memories/MEMORY.md", "likes tea")
        write(self.src, "skills/a/SKILL.md", "skill a")
        write(self.src, "config.yaml", "not tracked")
        write(self.src, ".env", "KEY=nope")

    def tearDown(self):
        self.tmp.cleanup()

    def files(self):
        return sorted(
            p.relative_to(self.store / "hermes").as_posix()
            for p in (self.store / "hermes").rglob("*")
            if p.is_file() and ".git" not in p.parts
        )

    def test_first_harvest_tracks_only_allowlist(self):
        r = harvest_agent(self.cfg, self.agent)
        self.assertEqual(self.files(), ["SOUL.md", "memories/MEMORY.md", "skills/a/SKILL.md"])
        self.assertEqual(r.needs_review, ["SOUL.md"])
        self.assertIsNotNone(r.committed)

    def test_second_run_is_noop(self):
        harvest_agent(self.cfg, self.agent)
        r = harvest_agent(self.cfg, self.agent)
        self.assertEqual((r.changes, r.committed), ([], None))

    def test_edit_and_delete_are_committed(self):
        harvest_agent(self.cfg, self.agent)
        write(self.src, "SOUL.md", "be bold")
        (self.src / "skills/a/SKILL.md").unlink()
        r = harvest_agent(self.cfg, self.agent)
        self.assertEqual(sorted(r.changes), [("D", "skills/a/SKILL.md"), ("M", "SOUL.md")])
        self.assertEqual(self.files(), ["SOUL.md", "memories/MEMORY.md"])

    def test_secret_file_is_withheld(self):
        write(self.src, "memories/leak.md", "token: abcdef0123456789abcdef0123")
        r = harvest_agent(self.cfg, self.agent)
        self.assertEqual([b["path"] for b in r.blocked], ["memories/leak.md"])
        self.assertNotIn("memories/leak.md", self.files())
        self.assertNotIn("abcdef0123", json.dumps(r.as_dict()))

    def test_secret_appearing_later_removes_file_from_tip(self):
        harvest_agent(self.cfg, self.agent)
        write(self.src, "memories/MEMORY.md", "api_key = 'abcdef0123456789abcdef'")
        r = harvest_agent(self.cfg, self.agent)
        self.assertEqual(len(r.blocked), 1)
        self.assertNotIn("memories/MEMORY.md", self.files())

    def test_size_symlink_and_exclude(self):
        write(self.src, "memories/big.md", "x" * 5000)
        write(self.src, "skills/private/SKILL.md", "hidden")
        (self.src / "memories/link.md").symlink_to(self.src / "SOUL.md")
        r = harvest_agent(self.cfg, self.agent)
        self.assertEqual(
            sorted((s["path"], s["reason"]) for s in r.skipped),
            [("memories/big.md", "too-large"), ("memories/link.md", "symlink")],
        )
        self.assertNotIn("skills/private/SKILL.md", self.files())

    def test_mass_delete_guard(self):
        for i in range(6):
            write(self.src, f"memories/m{i}.md", f"n{i}")
        harvest_agent(self.cfg, self.agent)
        for p in (self.src / "memories").glob("*.md"):
            p.unlink()
        r = harvest_agent(self.cfg, self.agent)
        self.assertIn("refusing", r.error)
        self.assertIn("memories/m0.md", self.files())
        r = harvest_agent(self.cfg, self.agent, force_delete=True)
        self.assertIsNone(r.error)
        self.assertNotIn("memories/m0.md", self.files())

    def test_missing_source_is_an_error_not_a_wipe(self):
        harvest_agent(self.cfg, self.agent)
        for p in sorted(self.src.rglob("*"), reverse=True):
            p.unlink() if p.is_file() or p.is_symlink() else p.rmdir()
        self.src.rmdir()
        r = harvest_agent(self.cfg, self.agent)
        self.assertIn("not a directory", r.error)
        self.assertEqual(len(self.files()), 3)

    def test_dry_run_touches_nothing(self):
        r = harvest_agent(self.cfg, self.agent, dry_run=True)
        self.assertEqual(len(r.changes), 3)
        self.assertFalse((self.store / "hermes").exists())

    def test_cli_harvest_and_restore_roundtrip(self):
        cfgfile = Path(self.tmp.name) / "c.yml"
        cfgfile.write_text(
            f"store: {self.store}\nagents:\n  hermes:\n    source: {self.src}\n"
            "    include: ['SOUL.md', 'memories/*.md']\n"
        )
        self.assertEqual(main(["-c", str(cfgfile), "harvest"]), 0)
        dest = Path(self.tmp.name) / "restored"
        self.assertEqual(main(["-c", str(cfgfile), "restore", "hermes", str(dest)]), 0)
        self.assertEqual((dest / "SOUL.md").read_text(), "be kind")
        self.assertEqual(main(["-c", str(cfgfile), "restore", "hermes", str(dest)]), 1)  # no overwrite
        self.assertEqual(main(["-c", str(cfgfile), "restore", "hermes", str(dest), "--force"]), 0)

    def test_cli_exit_code_2_on_secret(self):
        write(self.src, "memories/leak.md", "password = hunter2hunter2hunter2")
        cfgfile = Path(self.tmp.name) / "c.yml"
        cfgfile.write_text(f"store: {self.store}\nagents:\n  hermes:\n    source: {self.src}\n    include: ['memories/*.md']\n")
        self.assertEqual(main(["-c", str(cfgfile), "harvest"]), 2)

    def test_push_to_remote(self):
        remote = Path(self.tmp.name) / "remote.git"
        subprocess.run(["git", "init", "-q", "--bare", str(remote)], check=True)
        self.agent.remote = str(remote)
        r = harvest_agent(self.cfg, self.agent)
        self.assertTrue(r.pushed)
        out = subprocess.run(["git", "-C", str(remote), "log", "--oneline", "live"], capture_output=True, text=True)
        self.assertIn("harvest hermes", out.stdout)


if __name__ == "__main__":
    unittest.main()
