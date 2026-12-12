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
# silently. Each call is logged with the compose profiles it ran under.
# STUB_PS_ALL: a stopped postgres container exists. STUB_RUNNING: services reported as
# running. STUB_STATES: what `docker inspect` says about the containers ("service state
# restarts [container id]", comma-separated) the first time ymerctl looks, and
# STUB_STATES_LATER every time after that (default: the same). STUB_CORE: the same for
# the look at Ymer's own services after a failed start ("service state exit-code health").
# STUB_WAIT_FAILS: `up --wait` fails. STUB_UP_FAILS: services whose `up -d` fails.
STUB_DOCKER = r"""#!/bin/sh
printf '%s\n' "profiles=${COMPOSE_PROFILES:-} $*" >> "$STUB_LOG"
case " $* " in
  *" ps -a -q postgres ") [ -n "${STUB_PS_ALL:-}" ] && echo 0123456789ab ;;
  *" ps -a -q "*) echo 0123456789ab ;;
  *" ps --services --status running "*) printf '%s\n' ${STUB_RUNNING:-} ;;
  " inspect "*ExitCode*) printf '%s\n' "${STUB_CORE:-}" | tr , '\n' ;;
  " inspect "*)
    if [ -e "$STUB_LOG.looked" ]; then states=${STUB_STATES_LATER-${STUB_STATES:-}}; else states=${STUB_STATES:-}; fi
    : > "$STUB_LOG.looked"
    printf '%s\n' "$states" | tr , '\n' ;;
  *" up -d --wait "*) if [ -n "${STUB_WAIT_FAILS:-}" ]; then echo 'service "setup" didn'"'"'t complete successfully: exit 1' >&2; exit 1; fi ;;
  *" up -d "*)
    for service in ${STUB_UP_FAILS:-}; do
      case " $* " in *" $service "*) echo "Bind for 127.0.0.1:3000 failed: port is already allocated" >&2; exit 1 ;; esac
    done ;;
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


    def test_an_answer_that_is_not_a_list_is_not_taken_for_no_releases(self):
        # GitHub answers a refused request with an object, a proxy perhaps with a page;
        # "no published release has a server package" would be the wrong thing to say.
        def is_list(answer):
            return subprocess.run(["bash", "-c", bash_function("is_release_list") + "is_release_list"],
                                  input=answer, capture_output=True, text=True).returncode == 0
        self.assertTrue(is_list("[]"))
        self.assertTrue(is_list(json.dumps([release("v1.0.4", "ymer_1.0.4_all.deb")])))
        self.assertFalse(is_list('{"message": "API rate limit exceeded"}'))
        self.assertFalse(is_list("<html>Sign in to the network</html>"))
        self.assertFalse(is_list(""))


class InstallerPackageTests(unittest.TestCase):
    """What install-ymer.sh passes to apt-get, with stand-ins for dpkg."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)
        bin_dir = self.tmp / "bin"
        bin_dir.mkdir()
        for name, answer in (("dpkg-query", "$STUB_INSTALLED"), ("dpkg-deb", "$STUB_PACKAGE")):
            tool = bin_dir / name
            tool.write_text(f'#!/bin/sh\n[ -n "{answer}" ] || exit 1\nprintf %s "{answer}"\n')
            tool.chmod(0o755)
        self.path = f"{bin_dir}:{os.environ['PATH']}"
        # The unpacked package, and the same files as an installed system.
        self.pkg, self.root = self.tmp / "pkg", self.tmp / "root"
        for tree in (self.pkg, self.root):
            (tree / "opt/ymer/monitoring").mkdir(parents=True)
            (tree / "opt/ymer/ymerctl").write_text("#!/bin/sh\n")
            (tree / "opt/ymer/monitoring/alerts.yml").write_text("groups: []\n")
        (self.root / "opt/ymer/SOURCE_BUILD").write_text("main 1.0.4-src.abc1234\n")

    def option(self, installed, package="1.0.4", leaves_source_build="false"):
        script = bash_function("package_files_installed") + bash_function("reinstall_option") + \
            'set -euo pipefail\nreinstall_option ymer.deb "$1" "$2" "$3"'
        result = subprocess.run(
            ["bash", "-c", script, "-", str(self.pkg), leaves_source_build, str(self.root)],
            env={"PATH": self.path, "STUB_INSTALLED": installed, "STUB_PACKAGE": package},
            capture_output=True, text=True, check=True)
        return result.stdout.strip()

    def test_the_same_version_with_other_files_is_reinstalled(self):
        # apt-get does nothing for a version that is already installed, so a second
        # --build of an unchanged VERSION kept the old ymerctl, compose.yaml and rules.
        self.assertEqual(self.option("1.0.4"), "")
        (self.root / "opt/ymer/monitoring/alerts.yml").write_text("groups: [] # older build\n")
        self.assertEqual(self.option("1.0.4"), "--reinstall")
        (self.root / "opt/ymer/monitoring/alerts.yml").unlink()
        self.assertEqual(self.option("1.0.4"), "--reinstall")

    def test_the_release_replaces_a_source_build_of_the_same_version(self):
        # The same files, but the installed package is marked as built from source
        # (`ymerctl update` refuses); only installing the package again clears that.
        self.assertEqual(self.option("1.0.4", leaves_source_build="true"), "--reinstall")

    def test_apt_is_left_alone_for_a_new_install_and_another_version(self):
        (self.root / "opt/ymer/ymerctl").write_text("#!/bin/sh\n# older\n")
        self.assertEqual(self.option(""), "")
        self.assertEqual(self.option("1.0.3"), "")
        self.assertEqual(self.option("1.0.3", leaves_source_build="true"), "")
        # Debian writes a pre-release as 1.0.4~rc.1.
        self.assertEqual(self.option("1.0.4~rc.1", package="1.0.4~rc.1"), "--reinstall")


    def test_ymer_is_started_once(self):
        # The package's postinst starts Ymer; the installer restarted it straight after,
        # on every install and upgrade. It must still start Ymer when the package was
        # left alone (settings changed) or its own start failed.
        systemctl = self.tmp / "bin/systemctl"
        systemctl.write_text('#!/bin/sh\ncase $1 in show) echo "$STUB_STARTED" ;; is-active) [ -n "${STUB_ACTIVE:-}" ] ;; esac\n')
        systemctl.chmod(0o755)

        def started_by_package(before, now, active="1"):
            script = bash_function("ymer_started") + bash_function("package_started_ymer") + 'package_started_ymer "$1"'
            return subprocess.run(
                ["bash", "-c", script, "-", before], capture_output=True, text=True,
                env={"PATH": self.path, "STUB_STARTED": now, "STUB_ACTIVE": active}).returncode == 0

        self.assertTrue(started_by_package("0", "5000111"))        # a first install
        self.assertTrue(started_by_package("5000111", "9000222"))  # an upgrade
        self.assertFalse(started_by_package("5000111", "5000111"))  # the package was left alone
        self.assertFalse(started_by_package("5000111", "9000222", active=""))  # its start failed
        self.assertFalse(started_by_package("", ""))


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


class DebPostinstTests(unittest.TestCase):
    """The .deb's postinst with its paths moved into a folder and stand-ins for ymerctl,
    systemctl and docker that record their calls."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)
        script = (DEB / "postinst").read_text()
        for path in ("/usr/bin/ymerctl", "/etc/ymer", "/opt/ymer", "/var/backups/ymer", "/run/systemd/system"):
            self.assertIn(path, script)
            script = script.replace(path, f"{self.tmp}{path}")
        self.postinst = self.tmp / "postinst"
        self.postinst.write_text(script)
        for folder in ("usr/bin", "bin", "etc/ymer", "opt/ymer", "var/backups", "run/systemd/system"):
            (self.tmp / folder).mkdir(parents=True)
        (self.tmp / "etc/ymer/ymer.env").write_text("YMER_PUBLIC_URL=http://ymer.example\n")
        (self.tmp / "opt/ymer/SOURCE_BUILD").write_text("main 1.0.3-src.abc1234\n")
        self.log = self.tmp / "calls.log"
        stub = '#!/bin/sh\necho "{name} $*" >> "$STUB_LOG"\n{body}\nexit 0\n'
        bodies = {
            "usr/bin/ymerctl": '[ "$1" = backup ] && [ -n "${STUB_BACKUP_FAILS:-}" ] && exit 1\n'
                               '[ "$1" = url ] && echo http://ymer.example',
            "bin/systemctl": '[ "$1" = show ] && echo "${STUB_START_STATUS:-0}"',
            "bin/docker": '[ -n "${STUB_NO_DATA:-}" ] && exit 1',
        }
        for path, body in bodies.items():
            tool = self.tmp / path
            tool.write_text(stub.format(name=tool.name, body=body))
            tool.chmod(0o755)

    def configure(self, *args, **env):
        self.log.write_text("")
        result = subprocess.run(
            ["sh", str(self.postinst), "configure", *args], capture_output=True, text=True, timeout=30,
            env={"PATH": f"{self.tmp}/bin:{os.environ['PATH']}", "STUB_LOG": str(self.log), **env})
        self.assertEqual(result.returncode, 0, result.stderr)
        calls = self.log.read_text().splitlines()
        return result, [call for call in calls if call.startswith(("ymerctl", "systemctl restart", "docker"))]

    def test_an_upgrade_backs_up_before_the_new_version_starts(self):
        # The restart runs the new version's migrations; the backup must be older.
        result, calls = self.configure("1.0.3")
        self.assertEqual(calls, ["docker volume inspect ymer_postgres-data", "ymerctl backup",
                                 "systemctl restart ymer.service", "ymerctl url"])
        self.assertIn("Backing up Ymer before the upgrade from 1.0.3", result.stdout)
        self.assertNotIn("WARNING", result.stderr)
        # The mark of install-ymer.sh --build never outlives the package it described.
        self.assertFalse((self.tmp / "opt/ymer/SOURCE_BUILD").exists())
        self.assertEqual(stat.S_IMODE((self.tmp / "etc/ymer/ymer.env").stat().st_mode), 0o600)

    def test_a_failed_backup_is_loud_but_does_not_break_the_upgrade(self):
        result, calls = self.configure("1.0.3", STUB_BACKUP_FAILS="1")
        self.assertIn("the backup before this upgrade FAILED", result.stderr)
        self.assertEqual(calls[1:3], ["ymerctl backup", "systemctl restart ymer.service"])

    def test_no_backup_on_a_first_install_or_without_data(self):
        _, calls = self.configure()
        self.assertEqual(calls, ["systemctl restart ymer.service", "ymerctl url"])
        _, calls = self.configure("1.0.3", STUB_NO_DATA="1")
        self.assertEqual(calls, ["docker volume inspect ymer_postgres-data",
                                 "systemctl restart ymer.service", "ymerctl url"])

    def test_a_side_service_that_is_down_is_reported(self):
        # ymerctl start ended with 3: the unit counts as started, the admin must hear it.
        result, _ = self.configure("1.0.3", STUB_START_STATUS="3")
        self.assertIn("WARNING: part of Ymer did not stay up", result.stderr)
        result, _ = self.configure("1.0.3")
        self.assertNotIn("did not stay up", result.stderr)

    def test_the_first_install_writes_settings_for_a_server(self):
        (self.tmp / "etc/ymer/ymer.env").unlink()
        ymerctl = self.tmp / "usr/bin/ymerctl"
        ymerctl.write_text(ymerctl.read_text().replace(
            "exit 0", f'[ "$1" = init ] && echo "bind=$YMER_HTTP_BIND" > "{self.tmp}/etc/ymer/ymer.env"\nexit 0'))
        self.configure()
        self.assertEqual((self.tmp / "etc/ymer/ymer.env").read_text(), "bind=0.0.0.0\n")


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

    def test_alert_email_host_that_is_an_ipv6_address_gets_the_port_too(self):
        # The colons of [2001:db8::1] are not a port; Alertmanager refuses it without one.
        self.set("YMER_MONITORING=true", "YMER_ALERT_EMAIL_TO=ops@example.com", "YMER_SMTP_FROM=ymer@example.com")
        for host, smarthost in (("[2001:db8::1]", "[2001:db8::1]:587"), ("[2001:db8::1]:25", "[2001:db8::1]:25")):
            with self.subTest(host=host):
                self.set(f"YMER_SMTP_HOST={host}")
                self.ymerctl("compose", "config")
                self.assertIn(f"smtp_smarthost: '{smarthost}'", (self.bundle / "alertmanager.yml").read_text())

    def test_alert_settings_are_written_into_the_file_alertmanager_has_mounted(self):
        # A container keeps the file it was started with: after a rename, a running
        # Alertmanager reads the old settings however often it is told to reload.
        self.set("YMER_MONITORING=true", "YMER_ALERT_WEBHOOK_URL=https://ntfy.sh/one")
        self.ymerctl("compose", "config")
        config = self.bundle / "alertmanager.yml"
        first = config.stat()
        self.set("YMER_ALERT_WEBHOOK_URL=https://ntfy.sh/two")
        self.ymerctl("compose", "config")
        self.assertIn("https://ntfy.sh/two", config.read_text())
        self.assertNotIn("https://ntfy.sh/one", config.read_text())
        self.assertEqual(config.stat().st_ino, first.st_ino)
        self.assertEqual(stat.S_IMODE(config.stat().st_mode), stat.S_IMODE(first.st_mode))
        self.assertEqual(list(self.bundle.glob("alertmanager.yml.tmp*")), [])
        # A file that cannot be written (made by another user) is replaced, as before.
        config.chmod(0o444)
        self.set("YMER_ALERT_WEBHOOK_URL=https://ntfy.sh/three")
        self.ymerctl("compose", "config")
        self.assertIn("https://ntfy.sh/three", config.read_text())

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

    def test_workers_run_also_with_their_feature_switched_off(self):
        # The workers stay up and idle then, and the Factory worker still deploys, serves
        # previews and sends queued email: leaving one out stops those for good, and its
        # missing heartbeat raises YmerWorkerStalled.
        self.set("YMER_FACTORY_SANDBOX=off", "YMER_AI_EMBEDDING_PROVIDER=off")
        result = self.ymerctl("start", STUB_STATES=WORKERS_UP)
        calls = self.calls()
        self.assertIn("Ymer is running at", result.stdout)
        self.assertRegex(calls, r"(?m) up -d ai-worker factory-worker$")
        self.assertNotRegex(calls, r" rm .*worker")
        # A worker that is not there is reported, whatever the settings say.
        for missing in ("ai-worker", "factory-worker"):
            with self.subTest(missing=missing):
                up = WORKERS_UP.replace(f"{missing} running", f"{missing} exited")
                result = self.ymerctl("start", check=False, STUB_STATES=up)
                self.assertEqual(result.returncode, 3)
                self.assertIn(f"did not stay up: {missing} ", result.stderr)
                check = self.ymerctl(
                    "check", check=False, STUB_RUNNING="web api collab",
                    STUB_STATES=f"web running 0,api running 0,collab running 0,{up}")
                self.assertRegex(check.stdout, rf"FAIL  not running, or restarting in a loop: {missing}\n")

    def test_stop_and_restart_stop_what_a_switched_off_profile_left_running(self):
        # Compose leaves the services of a profile that is off alone: Caddy and monitoring
        # started before YMER_DOMAIN or YMER_MONITORING was taken away ran on through
        # `ymerctl stop`, `systemctl stop ymer` and removing the package.
        for command in ("stop", "down", "restart"):
            with self.subTest(command=command):
                self.ymerctl(command, STUB_STATES=WORKERS_UP)
                stops = [line for line in self.calls().splitlines() if line.endswith(" stop")]
                self.assertEqual(len(stops), 1, stops)
                self.assertTrue(stops[0].startswith("profiles=tls,monitoring "), stops)

    def test_start_removes_what_a_switched_off_profile_left_running(self):
        monitoring = "prometheus alertmanager grafana node-exporter postgres-exporter"
        self.ymerctl("start", STUB_STATES=WORKERS_UP)
        calls = self.calls().splitlines()
        removal = [line for line in calls if " rm " in line]
        self.assertEqual(len(removal), 1, removal)
        self.assertTrue(removal[0].startswith("profiles=tls,monitoring "), removal)
        self.assertTrue(removal[0].endswith(f" rm -sf caddy {monitoring}"), removal)
        # Before Ymer starts: Caddy may hold a port the new settings give to Ymer.
        self.assertLess(calls.index(removal[0]), next(i for i, line in enumerate(calls) if " up -d " in line))
        # Only that call has every profile on: the rest must not start what is off.
        self.assertEqual([line for line in calls if " compose " in line and not line.startswith("profiles= ")], removal)

        up = f"{WORKERS_UP},caddy running 0," + ",".join(f"{name} running 0" for name in monitoring.split())
        self.set("YMER_MONITORING=true")
        self.ymerctl("start", STUB_STATES=up)
        self.assertRegex(self.calls(), r"(?m)^profiles=tls,monitoring .* rm -sf caddy$")
        self.set("YMER_DOMAIN=ymer.example.com", "YMER_ACME_EMAIL=ops@example.com")
        self.ymerctl("start", STUB_STATES=up)
        self.assertNotIn(" rm ", self.calls())
        self.set("YMER_MONITORING=false")
        self.ymerctl("start", STUB_STATES=up)
        self.assertRegex(self.calls(), rf"(?m)^profiles=tls,monitoring .* rm -sf {monitoring}$")

    def test_start_reloads_running_monitoring_from_inside_the_container(self):
        # `docker kill -s HUP` reloads too, but Docker then counts the container as
        # stopped by hand and never restarts it again (restart: unless-stopped).
        self.set("YMER_MONITORING=true")
        rest = f"{WORKERS_UP},grafana running 0,node-exporter running 0,postgres-exporter running 0"
        running = f"{rest},alertmanager running 0 aaa111,prometheus running 0 bbb222"

        def reloads(**states):
            self.ymerctl("start", **states)
            calls = self.calls()
            self.assertNotIn(" kill ", calls.replace(" kill -HUP 1", ""))
            return re.findall(r"(?m) exec -T (\S+) kill -HUP 1$", calls)

        self.assertEqual(reloads(STUB_STATES=running), ["alertmanager", "prometheus"])
        # One that this start created or started has just read its files, and a signal
        # that arrives before Prometheus is ready for it ends Prometheus.
        self.assertEqual(reloads(STUB_STATES=rest, STUB_STATES_LATER=running), [])
        stopped = running.replace("alertmanager running", "alertmanager exited")
        self.assertEqual(reloads(STUB_STATES=stopped, STUB_STATES_LATER=running), ["prometheus"])
        recreated = running.replace("bbb222", "ccc333")
        self.assertEqual(reloads(STUB_STATES=running, STUB_STATES_LATER=recreated), ["alertmanager"])

    def test_start_ends_with_3_when_a_side_service_cannot_be_started(self):
        # Another program has Grafana's port, and a `compose up` that names Grafana fails
        # as a whole. Ymer is up, so this is exit code 3 (1 fails the .deb's unit, and
        # `systemctl stop ymer` then stops nothing), and the other services, which the
        # same call would leave not started, each have a call of their own.
        self.set("YMER_MONITORING=true")
        others = ("prometheus", "alertmanager", "node-exporter", "postgres-exporter")
        states = f"{WORKERS_UP}," + ",".join(f"{name} running 0" for name in others)
        result = self.ymerctl("start", check=False, STUB_UP_FAILS="grafana", STUB_STATES=states)
        calls = self.calls()
        self.assertEqual(result.returncode, 3, result.stderr)
        self.assertIn("port is already allocated", result.stderr)
        self.assertIn("did not stay up: grafana ", result.stderr)
        self.assertRegex(calls, r"(?m) up -d ai-worker factory-worker$")
        for name in (*others, "grafana"):
            with self.subTest(name=name):
                self.assertRegex(calls, rf"(?m) up -d {name}$")
        # The container whose start failed goes: started again, Docker 29 runs it without
        # its network and ports, and the next `ymerctl start` would call that running.
        # Without -s, so that a running container is never taken away.
        self.assertEqual(re.findall(r"(?m) rm (.*)$", calls), ["-sf caddy", "-f grafana"])

        # The same for Ymer's own port (YMER_HTTP_PORT), which ends the start.
        result = self.ymerctl("start", check=False, STUB_WAIT_FAILS="1")
        self.assertEqual(result.returncode, 1)
        self.assertEqual(re.findall(r"(?m) rm (.*)$", self.calls()), ["-sf caddy", "-f web"])

    def test_start_shows_why_ymer_itself_did_not_start(self):
        # Compose only says 'service "setup" didn't complete successfully'.
        core = "postgres running 0 healthy,redis running 0 healthy,minio running 0 healthy,setup exited 1 -"
        result = self.ymerctl("start", check=False, STUB_WAIT_FAILS="1", STUB_CORE=core)
        calls = self.calls()
        self.assertEqual(result.returncode, 1)
        self.assertRegex(calls, r"(?m) logs --no-color --tail 20 setup$")
        self.assertIn("Ymer did not start", result.stderr)
        self.assertIn("last log lines of: setup.", result.stderr)
        self.assertNotIn("up -d ai-worker", calls)
        core = core.replace("setup exited 1", "setup exited 0") + ",api running 0 unhealthy,collab created 0 -"
        self.ymerctl("start", check=False, STUB_WAIT_FAILS="1", STUB_CORE=core)
        self.assertRegex(self.calls(), r"(?m) logs --no-color --tail 20 api collab$")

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
