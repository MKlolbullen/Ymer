"""Server bundle, .deb and VM installer behaviour that needs no Docker daemon.

ymerctl runs against a stub `docker` that records its calls, so these tests cover the
decisions ymerctl makes (what it renders, when it backs up, what it reports), not
Docker itself. The release smoke job runs the real thing.
"""
import json
import os
import re
import shutil
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
BUNDLE = ROOT / "packaging/bundle"
DEB = ROOT / "packaging/deb"
INSTALLER = ROOT / "packaging/vm/install-ymer.sh"

# Answers like `docker`/`docker compose` for what ymerctl asks; everything else succeeds
# silently. STUB_PS_ALL: a stopped postgres container exists. STUB_RUNNING: services
# reported as running.
STUB_DOCKER = r"""#!/bin/sh
printf '%s\n' "$*" >> "$STUB_LOG"
case " $* " in
  *" ps -a -q postgres "*) [ -n "${STUB_PS_ALL:-}" ] && echo 0123456789ab ;;
  *" ps --services --status running "*) printf '%s\n' ${STUB_RUNNING:-} ;;
esac
exit 0
"""


def newest_deb_version(releases):
    script = INSTALLER.read_text()
    function = re.search(r"^newest_deb_version\(\) \{\n.*?^\}\n", script, re.S | re.M)[0]
    result = subprocess.run(
        ["bash", "-c", function + "set -euo pipefail\nnewest_deb_version"],
        input=json.dumps(releases), capture_output=True, text=True, check=True)
    return result.stdout.strip()


def release(tag, *assets, draft=False):
    return {"tag_name": tag, "draft": draft, "assets": [{"name": a} for a in assets]}


@unittest.skipUnless(shutil.which("jq"), "jq is not installed")
class ReleaseChoiceTests(unittest.TestCase):
    def test_newest_version_wins_over_list_order(self):
        releases = [
            release("v1.0.3", "ymer_1.0.3_all.deb", draft=True),
            release("v1.0.0-rc.3", "ymer_1.0.0-rc.3_all.deb", "ymer-server-1.0.0-rc.3.zip"),
            release("v0.1.0-beta.2", "ymer_0.1.0-beta.2_all.deb"),
            release("alpha", "ymer_0.1.0-beta.3_all.deb"),
        ]
        self.assertEqual(newest_deb_version(releases), "1.0.0-rc.3")
        self.assertEqual(newest_deb_version(releases[2:]), "0.1.0-beta.3")

    def test_semver_order(self):
        names = ["1.0.0-rc.2", "1.0.0", "1.0.0-rc.10", "0.9.9", "1.0.0-beta.1"]
        releases = [release(n, f"ymer_{n}_all.deb") for n in names]
        self.assertEqual(newest_deb_version(releases), "1.0.0")
        releases = [release(n, f"ymer_{n}_all.deb") for n in names if n != "1.0.0"]
        self.assertEqual(newest_deb_version(releases), "1.0.0-rc.10")

    def test_no_server_package_gives_nothing_without_failing(self):
        self.assertEqual(newest_deb_version([]), "")
        self.assertEqual(newest_deb_version([release("v1", "app.zip"), {"draft": False}]), "")
        self.assertEqual(newest_deb_version([release("v9", "ymer_9.0.0_all.deb", draft=True)]), "")


class BundleFiles(unittest.TestCase):
    def test_caddy_placeholders_get_a_real_default_from_compose(self):
        # Caddy applies {$VAR:default} only when VAR is unset; compose always sets the
        # variables it lists, so an empty compose default empties the Caddyfile value.
        caddyfile = (BUNDLE / "Caddyfile").read_text()
        compose = (BUNDLE / "compose.yaml").read_text()
        caddy_env = compose.split("\n  caddy:\n", 1)[1].split("\n  # ---", 1)[0]
        for name in re.findall(r"\{\$(\w+):[^}]+\}", caddyfile):
            with self.subTest(name=name):
                value = re.search(rf"^\s+{name}: (.*)$", caddy_env, re.M)
                if value:
                    self.assertNotRegex(value[1], r":-\}$")

    def test_deb_units_use_the_wrapper(self):
        # One source of paths: otherwise node-exporter reads the backup metrics from
        # another folder than the backups write them to.
        for unit in ("ymer.service", "ymer-backup.service"):
            text = (DEB / unit).read_text()
            with self.subTest(unit=unit):
                commands = re.findall(r"^Exec\w+=(\S+)", text, re.M)
                self.assertTrue(commands)
                self.assertEqual(set(commands), {"/usr/bin/ymerctl"})


class YmerctlTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)
        self.bundle = self.tmp / "bundle"
        shutil.copytree(BUNDLE, self.bundle)
        bin_dir = self.tmp / "bin"
        bin_dir.mkdir()
        docker = bin_dir / "docker"
        docker.write_text(STUB_DOCKER)
        docker.chmod(docker.stat().st_mode | stat.S_IEXEC)
        self.log = self.tmp / "docker.log"
        self.env = {
            "PATH": f"{bin_dir}:{os.environ['PATH']}",
            "HOME": str(self.tmp),
            "STUB_LOG": str(self.log),
        }
        self.ymerctl("init")
        self.calls()  # forget the calls made so far

    def ymerctl(self, *args, check=True, **env):
        result = subprocess.run(
            [str(self.bundle / "ymerctl"), *args], env={**self.env, **env},
            capture_output=True, text=True, timeout=60)
        if check and result.returncode:
            self.fail(f"ymerctl {' '.join(args)}: {result.returncode}\n{result.stdout}{result.stderr}")
        return result

    def calls(self):
        text = self.log.read_text() if self.log.exists() else ""
        self.log.write_text("")
        return text

    def set(self, *lines):
        with open(self.bundle / "ymer.env", "a") as env:
            env.write("\n" + "\n".join(lines) + "\n")

    def test_alert_email_needs_smtp(self):
        self.set("YMER_MONITORING=true", "YMER_ALERT_EMAIL_TO=ops@example.com")
        result = self.ymerctl("compose", "config")
        config = (self.bundle / "alertmanager.yml").read_text()
        self.assertNotIn("email_configs", config)
        self.assertNotIn("smtp_smarthost", config)
        self.assertIn("YMER_SMTP_HOST", result.stderr)
        check = self.ymerctl("check", check=False)
        self.assertNotEqual(check.returncode, 0)
        self.assertRegex(check.stdout, r"FAIL .*YMER_ALERT_EMAIL_TO is set but YMER_SMTP_HOST")
        self.assertRegex(check.stdout, r"FAIL .*alerts go nowhere")

        self.set("YMER_SMTP_HOST=smtp.example.com:587", "YMER_SMTP_FROM=ymer@example.com")
        self.ymerctl("compose", "config")
        config = (self.bundle / "alertmanager.yml").read_text()
        self.assertIn("smtp_smarthost: 'smtp.example.com:587'", config)
        self.assertIn("- to: 'ops@example.com'", config)
        check = self.ymerctl("check", check=False)
        self.assertIn("ok    alerts have somewhere to go", check.stdout)

    def test_update_backs_up_a_stopped_installation_before_pulling(self):
        # The stub's pg_dump writes nothing, so the backup fails, and update must stop
        # there instead of pulling and migrating without one.
        result = self.ymerctl("update", check=False, STUB_PS_ALL="1")
        calls = self.calls()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Backing up to", result.stdout)
        self.assertIn("pg_dump", calls)
        self.assertNotIn(" pull", calls)

    def test_update_without_data_skips_the_backup(self):
        result = self.ymerctl("update", STUB_RUNNING="web api collab ai-worker factory-worker")
        calls = self.calls()
        self.assertNotIn("Backing up", result.stdout)
        self.assertIn(" pull", calls)

    def test_start_fails_when_a_service_does_not_stay_up(self):
        self.set("YMER_DOMAIN=ymer.example.com", "YMER_ACME_EMAIL=ops@example.com")
        result = self.ymerctl("start", check=False, STUB_RUNNING="web api collab ai-worker factory-worker")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("not running: caddy", result.stderr)
        self.assertNotIn("Ymer is running", result.stdout)
        result = self.ymerctl("start", STUB_RUNNING="web api collab ai-worker factory-worker caddy")
        self.assertIn("Ymer is running at", result.stdout)


if __name__ == "__main__":
    unittest.main()
