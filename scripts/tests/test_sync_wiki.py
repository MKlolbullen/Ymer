import unittest

from scripts.sync_wiki import END, START, merge, rewrite


class WikiSyncTests(unittest.TestCase):
    def test_existing_images_and_text_survive_repeated_sync(self):
        old = "# Existing wiki\n\n![Existing screenshot](old.png)\n"
        first = merge(old, "# New guide\n![New](new.png)")
        second = merge(first, "# Updated guide")
        self.assertTrue(second.startswith(old))
        self.assertIn("![Existing screenshot](old.png)", second)
        self.assertEqual(second.count(START), 1)
        self.assertEqual(second.count(END), 1)
        self.assertNotIn("# New guide", second)
        self.assertEqual(second, merge(second, "# Updated guide"))

    def test_rewrites_repo_assets_and_wiki_links(self):
        content = rewrite(
            "![Logo](../assets/logo-light.svg) [Guide](Local-AI.md) [Readme](../../README.md)",
            "main",
        )
        self.assertIn(
            "https://raw.githubusercontent.com/MKlolbullen/Ymer/main/docs/assets/logo-light.svg",
            content,
        )
        self.assertIn("[Guide](Local-AI)", content)
        self.assertIn("https://github.com/MKlolbullen/Ymer/blob/main/README.md", content)

    def test_invalid_markers_refused(self):
        with self.assertRaises(ValueError):
            merge(START, "text")


if __name__ == "__main__":
    unittest.main()
