"""The emulator must render the real server picker, not just keep a process alive."""
import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

from scripts.android_ui import verify_picker


def hierarchy(*, package="app.ymer.mobile", connect=True, enabled="true", clickable="true"):
    root = ET.Element("hierarchy")
    for label in ("Connect to Ymer", "Server address", "Connect" if connect else "Web page not available"):
        ET.SubElement(root, "node", {"package": package, "text": label,
                                   "enabled": enabled, "clickable": clickable})
    return ET.tostring(root)


class AndroidUiTests(unittest.TestCase):
    def check(self, xml):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "ui.xml"
            path.write_bytes(xml)
            verify_picker(path)

    def test_rendered_picker(self):
        self.check(hierarchy())

    def test_accessibility_labels(self):
        root = ET.fromstring(hierarchy())
        for node in root:
            node.set("content-desc", node.attrib.pop("text"))
        self.check(ET.tostring(root))

    def test_blank_webview(self):
        with self.assertRaisesRegex(ValueError, "missing"):
            self.check(b'<hierarchy><node package="app.ymer.mobile" class="android.webkit.WebView"/></hierarchy>')

    def test_other_app_cannot_satisfy_check(self):
        with self.assertRaisesRegex(ValueError, "no accessible UI"):
            self.check(hierarchy(package="com.android.chrome"))

    def test_error_webview(self):
        with self.assertRaisesRegex(ValueError, "Connect control"):
            self.check(hierarchy(connect=False))

    def test_disabled_or_unclickable_connect(self):
        for options in ({"enabled": "false"}, {"clickable": "false"}):
            with self.subTest(options=options), self.assertRaisesRegex(ValueError, "Connect control"):
                self.check(hierarchy(**options))

    def test_malformed_xml(self):
        with self.assertRaises(ET.ParseError):
            self.check(b"<hierarchy>")

    def test_oversized_hierarchy(self):
        with self.assertRaisesRegex(ValueError, "exceeds"):
            self.check(b" " * (2 * 1024 * 1024 + 1))


if __name__ == "__main__":
    unittest.main()
