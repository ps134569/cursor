"""The skill pack as installed in .claude/skills: 12 skills, safety text, safe defaults."""

import json
import os
import re
import unittest

from _load import ROOT

SKILLS = ["trader-copycat", "trader-news", "trader-budget", "trader-pelosi", "trader-analyst",
          "trader-screener", "trader-risk", "trader-broker", "trader-tax", "trader-alerts",
          "trader-rebalance", "trader-nse"]
ORDER_PATH = ["trader-copycat", "trader-budget", "trader-pelosi", "trader-risk", "trader-broker",
              "trader-tax", "trader-alerts", "trader-rebalance", "trader-nse"]
US_ONLY = ["trader-copycat", "trader-analyst", "trader-news", "trader-pelosi"]


def frontmatter(path):
    with open(path, encoding="utf-8") as fh:
        text = fh.read()
    m = re.match(r"^---\n(.*?)\n---\n", text, re.S)
    return (m.group(1) if m else ""), text


class Pack(unittest.TestCase):
    def test_twelve_skill_folders(self):
        found = sorted(d for d in os.listdir(ROOT)
                       if d.startswith("trader-") and os.path.isfile(os.path.join(ROOT, d, "SKILL.md")))
        self.assertEqual(found, sorted(SKILLS))

    def test_frontmatter(self):
        for s in SKILLS:
            fm, text = frontmatter(os.path.join(ROOT, s, "SKILL.md"))
            self.assertIn("name: %s\n" % s, fm + "\n", s)
            self.assertRegex(fm, r"description: ", s)
            self.assertGreater(len(fm), 200, s)
            self.assertLess(len(fm), 1500, "%s description is too long to route well" % s)

    def test_safety_text_on_the_order_path(self):
        for s in ORDER_PATH:
            low = " ".join(frontmatter(os.path.join(ROOT, s, "SKILL.md"))[1].lower().split())
            self.assertIn("not financial advice", low, s)
            self.assertIn("yes", low, s)

    def test_us_only_skills_say_so(self):
        for s in US_ONLY:
            fm, _ = frontmatter(os.path.join(ROOT, s, "SKILL.md"))
            self.assertIn("US", fm, s)
            if s != "trader-pelosi":
                self.assertIn("trader-nse", fm, s)

    def test_no_em_dashes(self):
        for base, dirs, files in os.walk(ROOT):
            dirs[:] = [d for d in dirs if d != "__pycache__"]
            for f in files:
                if f.endswith((".md", ".py", ".json")):
                    with open(os.path.join(base, f), encoding="utf-8", errors="replace") as fh:
                        self.assertNotIn(chr(0x2014), fh.read(), os.path.join(base, f))

    def test_safe_defaults(self):
        for p in ("trader-budget/config.example.json", "trader-nse/config.nse.example.json"):
            with open(os.path.join(ROOT, p)) as fh:
                cfg = json.load(fh)
            self.assertIs(cfg["paper"], True, p)
            self.assertIs(cfg.get("allow_options", False), False, p)
            self.assertIs(cfg.get("allow_futures", False), False, p)
            self.assertIs(cfg.get("allow_margin", False), False, p)


if __name__ == "__main__":
    unittest.main()
