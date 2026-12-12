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
# reported as running. STUB_STATES: what `docker inspect` says about the containers
# ("service state restarts", comma-separated) the first time ymerctl looks, and
# STUB_STATES_LATER every time after that (default: the same).
STUB_DOCKER = r"""#!/bin/sh
printf '%s\n' "$*" >> "$STUB_LOG"
case " $* " in
  *" ps -a -q postgres "*) [ -n "${STUB_PS_ALL:-}" ] && echo 0123456789ab ;;
  *" ps -a -q "*) echo 0123456789ab ;;
  *" ps --services --status running "*) printf '%s\n' ${STUB_RUNNING:-} ;;
  " inspect "*)
    if [ -e "$STUB_LOG.looked" ]; then states=${STUB_STATES_LATER-${STUB_STATES:-}}; else states=${STUB_STATES:-}; fi
    : > "$STUB_LOG.looked"
    printf '%s\n' "$states" | tr , '\n' ;;
esac
exit 0
"""

WORKERS_UP = "ai-worker running 0,factory-worker running 0"


def bash_function(name):
    return re.search(rf"^{name}\(\) \{{\n.*?^\}}\n", INSTALLER.read_text(), re.S | re.M)[0]


def newest_deb_version(releases):
    result = subprocess.run(
        ["bash", "-c", bash_function("newest_deb_version") + "set -euo pipefail\nnewest_deb_version"],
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
        # Among prereleases only (a final release would win, see the next test).
        releases = [release(n, f"ymer_{n}_all.deb") for n in names if "-" in n]
        self.assertEqual(newest_deb_version(releases), "1.0.0-rc.10")

    def test_a_final_release_wins_over_a_later_prerelease(self):
        # A release candidate of the next version must not become everyone's default.
        def pick(*names):
            return newest_deb_version([release(n, f"ymer_{n}_all.deb") for n in names])
        self.assertEqual(pick("1.0.4-rc.1", "1.0.3"), "1.0.3")
        self.assertEqual(pick("1.1.0-rc.1", "1.0.3", "1.0.4", "2.0.0-beta.1"), "1.0.4")
        self.assertEqual(pick("1.0.4-rc.1", "1.0.4-rc.2", "0.1.0-beta.3"), "1.0.4-rc.2")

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

    def test_collab_waits_set_in_ymer_env_reach_the_collab_container(self):
        # The collab service gets no env_file, only what compose lists for it. Without
        # these lines a setting in ymer.env, such as YMER_COLLAB_REAUTH_MS=0 to turn the
        # access re-check off, changed nothing. Unset must arrive empty, which the
        # service reads as "use the default".
        config = (ROOT / "collab/src/config.ts").read_text()
        names = re.findall(r'milliseconds\(env, "(\w+)"', config)
        self.assertIn("YMER_COLLAB_REAUTH_MS", names)
        compose = (BUNDLE / "compose.yaml").read_text()
        collab_env = compose.split("\n  collab:\n", 1)[1].split("\n    depends_on:", 1)[0]
        for name in names:
            with self.subTest(name=name):
                self.assertIn(f"      {name}: ${{{name}:-}}", collab_env.splitlines())

    def test_installer_refuses_https_with_a_package_whose_caddy_cannot_start(self):
        # Published releases up to 1.0.3 have the empty defaults; the installer downloads
        # the newest published package, so it must tell before it installs one.
        def serves_https(pkg):
            return subprocess.run(
                ["bash", "-c", bash_function("package_serves_https") + 'package_serves_https "$1"', "-", str(pkg)],
                capture_output=True, text=True).returncode == 0
        self.assertTrue(serves_https(BUNDLE))
        with tempfile.TemporaryDirectory() as tmp:
            old = Path(tmp)
            shutil.copy(BUNDLE / "Caddyfile", old)
            compose = (BUNDLE / "compose.yaml").read_text()
            fixed = "YMER_PREVIEW_DOMAIN: ${YMER_PREVIEW_DOMAIN:-previews.invalid}"
            self.assertIn(fixed, compose)
            (old / "compose.yaml").write_text(compose.replace(fixed, "YMER_PREVIEW_DOMAIN: ${YMER_PREVIEW_DOMAIN:-}"))
            self.assertFalse(serves_https(old))

    def test_deb_unit_stays_stoppable_when_a_side_service_is_down(self):
        # systemd runs ExecStop only for a unit that started: if `ymerctl start`'s exit
        # code for "up, but a side service is not" failed the unit, `systemctl stop ymer`
        # and removing the package would leave every container running.
        ymerctl = (BUNDLE / "ymerctl").read_text()
        start = ymerctl.split("\nstart() {\n", 1)[1].split("\n}\n", 1)[0]
        self.assertIn("exit 3", start)
        self.assertRegex((DEB / "ymer.service").read_text(), r"(?m)^SuccessExitStatus=3$")
        # Removing the package stops the containers whatever state the unit is in.
        self.assertRegex((DEB / "prerm").read_text(), r"(?m)^  /usr/bin/ymerctl stop\b")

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
            "YMER_SETTLE_SECONDS": "0",
        }
        self.ymerctl("init")
        self.calls()  # forget the calls made so far

    def ymerctl(self, *args, check=True, **env):
        Path(f"{self.log}.looked").unlink(missing_ok=True)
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

    def test_alert_email_host_without_a_port_gets_the_port_ymer_uses(self):
        # Ymer's own mail takes YMER_SMTP_HOST without a port (587); Alertmanager does not.
        self.set("YMER_MONITORING=true", "YMER_ALERT_EMAIL_TO=ops@example.com",
                 "YMER_SMTP_HOST=smtp.example.com", "YMER_SMTP_FROM=ymer@example.com")
        self.ymerctl("compose", "config")
        self.assertIn("smtp_smarthost: 'smtp.example.com:587'", (self.bundle / "alertmanager.yml").read_text())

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
        result = self.ymerctl("update", STUB_STATES=WORKERS_UP)
        calls = self.calls()
        self.assertNotIn("Backing up", result.stdout)
        self.assertIn(" pull", calls)

    def test_update_refuses_a_source_build(self):
        # install-ymer.sh --build: the images are in no registry, so there is nothing to pull.
        (self.bundle / "SOURCE_BUILD").write_text("main 1.0.3-src.abc1234\n")
        result = self.ymerctl("update", check=False, STUB_PS_ALL="1")
        calls = self.calls()
        self.assertEqual(result.returncode, 1)
        self.assertIn("--build again", result.stderr)
        self.assertNotIn("pg_dump", calls)
        self.assertNotIn(" pull", calls)

    def test_start_reports_a_service_that_does_not_stay_up(self):
        self.set("YMER_DOMAIN=ymer.example.com", "YMER_ACME_EMAIL=ops@example.com")
        for caddy in ("caddy restarting 4", "caddy exited 0", ""):
            with self.subTest(caddy=caddy):
                result = self.ymerctl("start", check=False, STUB_STATES=f"{WORKERS_UP},{caddy}")
                # 3, not 1: the app is up (the .deb's unit counts 3 as started).
                self.assertEqual(result.returncode, 3)
                self.assertIn("did not stay up: caddy ", result.stderr)
                self.assertNotIn("Ymer is running", result.stdout)
        result = self.ymerctl("start", STUB_STATES=f"{WORKERS_UP},caddy running 0")
        self.assertIn("Ymer is running at", result.stdout)

    def test_start_catches_a_restart_loop_that_looks_running(self):
        # A worker that takes two seconds to fail is "running" whenever one looks; only
        # its restart count tells.
        result = self.ymerctl(
            "start", check=False, STUB_STATES="ai-worker running 0,factory-worker running 6",
            STUB_STATES_LATER="ai-worker running 0,factory-worker running 7")
        self.assertEqual(result.returncode, 3)
        self.assertIn("did not stay up: factory-worker ", result.stderr)
        # Restarts from before this start do not count.
        result = self.ymerctl("start", STUB_STATES="ai-worker running 2,factory-worker running 7")
        self.assertIn("Ymer is running at", result.stdout)

    def test_switched_off_workers_are_neither_started_nor_expected(self):
        # With these settings the workers leave at once by design ("Builds are off").
        self.set("YMER_FACTORY_SANDBOX=off", "YMER_AI_EMBEDDING_PROVIDER=off")
        result = self.ymerctl("start", STUB_STATES="")
        calls = self.calls()
        self.assertIn("Ymer is running at", result.stdout)
        self.assertIn("rm -sf ai-worker", calls)
        self.assertIn("rm -sf factory-worker", calls)
        ups = [line for line in calls.splitlines() if " up -d" in line]
        # Only the `up` for web: one without service names would start every service.
        self.assertEqual(len(ups), 1, ups)
        self.assertTrue(ups[0].endswith(" web"), ups)
        check = self.ymerctl("check", check=False, STUB_RUNNING="web api collab",
                             STUB_STATES="web running 0,api running 0,collab running 0")
        self.assertIn("ok    all Ymer services are running", check.stdout)

        # One switched off, the other still runs.
        self.set("YMER_AI_EMBEDDING_PROVIDER=fake")
        result = self.ymerctl("start", check=False, STUB_STATES="")
        calls = self.calls()
        self.assertEqual(result.returncode, 3)
        self.assertIn("did not stay up: ai-worker ", result.stderr)
        self.assertRegex(calls, r"(?m) up -d ai-worker$")

    def test_check_reports_a_restart_loop(self):
        up = "web running 0,api running 0,collab running 0,ai-worker running 0"
        check = self.ymerctl(
            "check", check=False, STUB_RUNNING="web api collab ai-worker factory-worker",
            STUB_STATES=f"{up},factory-worker running 3", STUB_STATES_LATER=f"{up},factory-worker running 4")
        self.assertRegex(check.stdout, r"FAIL  not running, or restarting in a loop: factory-worker\n")
        check = self.ymerctl(
            "check", check=False, STUB_RUNNING="web api collab ai-worker factory-worker",
            STUB_STATES=f"{up},factory-worker running 3")
        self.assertIn("ok    all Ymer services are running", check.stdout)


if __name__ == "__main__":
    unittest.main()
