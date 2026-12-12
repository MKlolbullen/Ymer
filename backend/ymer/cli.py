"""Flask CLI commands: ``flask --app wsgi <command>``."""

import logging

import click
from botocore.exceptions import ClientError
from flask import Flask, current_app

from ymer.app import settings_for
from ymer.extensions import get_s3
from ymer.observability import heartbeat

log = logging.getLogger(__name__)


def register_cli(app: Flask) -> None:
    @app.cli.command("create-user")
    @click.option("--email", prompt=True)
    @click.option("--display-name", prompt=True)
    def create_user(email: str, display_name: str) -> None:
        """Provision a Ymer account locally, including when registration is closed."""
        from pydantic import ValidationError
        from werkzeug.exceptions import Conflict

        from ymer.auth.accounts import AccountDetails, create_account

        password = click.prompt("Password", hide_input=True, confirmation_prompt=True)
        try:
            details = AccountDetails(email=email, display_name=display_name, password=password)
        except ValidationError as exc:
            errors = exc.errors(include_input=False, include_url=False)
            message = "; ".join(f"{error['loc'][0]}: {error['msg']}" for error in errors)
            raise click.ClickException(message) from None
        try:
            user = create_account(details, provisioned=True)
        except Conflict as exc:
            raise click.ClickException(exc.description) from None
        click.echo(f"Created account {user.email}.")

    @app.cli.command("init-storage")
    def init_storage() -> None:
        """Create the S3 bucket named by YMER_S3_BUCKET if it does not exist."""
        bucket = settings_for(current_app).s3_bucket
        s3 = get_s3()
        try:
            s3.head_bucket(Bucket=bucket)
            click.echo(f"Bucket '{bucket}' already exists.")
        except ClientError:
            s3.create_bucket(Bucket=bucket)
            click.echo(f"Created bucket '{bucket}'.")

    @app.cli.command("ai-worker")
    @click.option("--once", is_flag=True, help="Drain the queue once and exit.")
    @click.option("--interval", default=2.0, show_default=True, help="Seconds between polls.")
    def ai_worker(once: bool, interval: float) -> None:
        """Embed pages queued for semantic search (ai_index_queue)."""
        import threading
        import time

        from ymer.ai import get_ai
        from ymer.ai.indexing import process_queue
        from ymer.db import db_session
        from ymer.observability import HEARTBEAT_SECONDS, keep_heartbeat

        embedder = get_ai().embedder
        if embedder is None:
            # Not an error: the server bundle starts this worker whatever the settings
            # say, and an exit would only have it restarted, over and over. It waits.
            click.echo("Embeddings are off (YMER_AI_EMBEDDING_PROVIDER=off); nothing to index.")
            while not once:
                heartbeat("ai-worker")
                time.sleep(HEARTBEAT_SECONDS)
            return
        click.echo(f"AI worker started ({embedder.name}: {embedder.model}).")
        stop = threading.Event()
        if not once:
            keep_heartbeat(current_app._get_current_object(), "ai-worker", stop)
        try:
            while True:
                heartbeat("ai-worker")
                done = process_queue(db_session, embedder)
                if done:
                    click.echo(f"Indexed {done} page(s).")
                db_session.remove()
                if once and not done:
                    return
                if not done:
                    time.sleep(interval)
        finally:
            stop.set()

    @app.cli.command("factory-worker")
    @click.option("--once", is_flag=True, help="Run the queued builds, then exit.")
    @click.option("--interval", default=2.0, show_default=True, help="Seconds between polls.")
    def factory_worker(once: bool, interval: float) -> None:
        """Run queued Factory builds, one at a time (start several workers for more)."""
        import threading
        import time
        from collections.abc import Callable

        from flask import current_app

        from ymer import mail
        from ymer.db import db_session
        from ymer.factory import runner
        from ymer.observability import keep_heartbeat

        flask_app = current_app._get_current_object()
        # With builds off (YMER_FACTORY_SANDBOX=off) the worker still runs: it is also
        # what deploys, serves previews and retries email. A build queued before they
        # were turned off ends with a message saying so.
        sandbox = runner.sandbox_for(flask_app)
        apphost = runner.apphost_for(flask_app)
        click.echo(
            f"Factory worker started (sandbox: {sandbox.name if sandbox else 'off'}, "
            f"apps: {apphost.name if apphost else 'off'})."
        )
        stop = threading.Event()

        def loop(what: str, step: Callable[[], bool], pause: float) -> None:
            # Nothing restarts a thread that ends, so its duty would stop for good while
            # the worker looks healthy. Any failure (a database restart, say) is logged
            # and the loop goes on.
            while not stop.is_set():
                try:
                    worked = step()
                except Exception:  # noqa: BLE001
                    log.exception("%s failed; trying again", what)
                    worked = False
                if not worked:
                    stop.wait(pause)

        def send_mail() -> bool:
            with flask_app.app_context():
                try:
                    mail.deliver_due(db_session, settings_for(flask_app))
                finally:
                    db_session.remove()
            return False  # the next sweep comes after the pause

        # Live previews and deploys have threads of their own, so they never wait for a
        # build (or each other). The mail thread sends the email outbox: mail queued
        # outside a request (deploys) and retries.
        duties = {
            "factory-previews": (
                "The Factory preview loop",
                lambda: runner.work_previews_once(flask_app),
                interval,
            ),
            "factory-deploys": (
                "The Factory deploy loop",
                lambda: runner.work_deploys_once(flask_app),
                interval,
            ),
            "ymer-mail": ("Sending queued email", send_mail, max(interval, 5.0)),
        }
        if not once:
            keep_heartbeat(flask_app, "factory-worker", stop)
            for name, duty in duties.items():
                threading.Thread(target=loop, args=duty, name=name, daemon=True).start()
        try:
            while True:
                heartbeat("factory-worker")
                worked = runner.work_once(flask_app)
                if once and not worked:
                    while runner.work_previews_once(flask_app):
                        pass
                    while runner.work_deploys_once(flask_app, raise_errors=True):
                        pass
                    return
                if not worked:
                    time.sleep(interval)
        finally:
            stop.set()  # the loops end with the command

    @app.cli.command("factory-sandbox-check")
    @click.option("--image", default=None, help="Image to probe with (default: python-cli's).")
    def factory_sandbox_check(image: str | None) -> None:
        """Prove the build sandbox's boundary: no network, no Docker socket, no other
        builds' files, no root, clean-up afterwards, previews on their own origin."""
        from ymer.factory.packs import get_pack
        from ymer.factory.runner import sandbox_for
        from ymer.factory.sandbox import SandboxError
        from ymer.factory.sandbox.probe import run_probe

        flask_app = current_app._get_current_object()
        sandbox = sandbox_for(flask_app)
        if sandbox is None:
            raise click.ClickException("Builds are off (YMER_FACTORY_SANDBOX=off).")
        where = getattr(sandbox, "docker_host", None) or "local daemon"
        click.echo(f"Sandbox: {sandbox.name} ({where if sandbox.name == 'docker' else 'hosted'})")
        try:
            checks = run_probe(
                sandbox, image or get_pack("python-cli").image, settings_for(flask_app)
            )
        except SandboxError as exc:
            raise click.ClickException(f"The sandbox failed: {exc}") from exc
        for check in checks:
            click.echo(check.line())
        if not all(c.ok for c in checks):
            raise click.ClickException("The sandbox boundary check failed.")
        click.echo("The sandbox boundary holds.")

    @app.cli.command("factory-prune-events")
    def factory_prune_events() -> None:
        """Delete old finished builds' log details now (YMER_FACTORY_EVENT_RETENTION_DAYS)."""
        from ymer.db import db_session
        from ymer.factory.events import prune

        days = settings_for(current_app).factory_event_retention_days
        if days <= 0:
            click.echo("Retention is off (YMER_FACTORY_EVENT_RETENTION_DAYS=0); nothing pruned.")
            return
        click.echo(f"Pruned {prune(db_session, days)} log line(s) older than {days} days.")

    @app.cli.command("send-email")
    @click.option("--test", "test_to", metavar="ADDRESS", help="Send a test email here, now.")
    def send_email(test_to: str | None) -> None:
        """Send the queued email that is due (or, with --test, check the SMTP settings)."""
        from ymer import mail
        from ymer.db import db_session

        settings = settings_for(current_app)
        backend = mail.backend_of(settings)
        if backend == "off":
            raise click.ClickException(
                "Email is off. Set YMER_SMTP_HOST and YMER_SMTP_FROM (and YMER_SMTP_USER and "
                "YMER_SMTP_PASSWORD when the server needs them), then restart."
            )
        if test_to:
            try:
                mail.send(
                    settings,
                    mail.Outgoing(
                        to=test_to,
                        subject="Ymer test email",
                        body="Ymer can send email. Customers and your team will now hear "
                        "about customer portal projects.\n",
                        reply_to=None,
                        kind="test",
                    ),
                )
            except Exception as exc:  # noqa: BLE001 - show the SMTP error as it is
                raise click.ClickException(f"Sending failed: {exc}") from exc
            click.echo(f"Sent a test email to {test_to} ({backend}).")
            return
        click.echo(f"Sent {mail.deliver_due(db_session, settings)} email(s).")

    @app.cli.command("billing-check")
    def billing_check() -> None:
        """Show which payment providers this server takes payments through."""
        from ymer import billing, mail

        settings = settings_for(current_app)
        problem = billing.problem(settings)
        if problem:
            raise click.ClickException(problem)
        providers = billing.describe(settings)
        if settings.billing_provider == "off":
            click.echo(
                "Payments are off (YMER_BILLING_PROVIDER=off): no new payment requests. "
                "Set YMER_BILLING_PROVIDER=auto to turn them on."
            )
            for name in billing.available(settings):
                if name in ("stripe", "paddle"):
                    hook = mail.absolute(settings, f"/api/billing/webhooks/{name}")
                    click.echo(
                        f"{billing.LABELS[name]} keys stay set, so payments asked for "
                        f"earlier still work. Webhook address: {hook}"
                    )
            return
        if not providers:
            click.echo(
                "Payments are off: set Stripe (YMER_STRIPE_SECRET_KEY, "
                "YMER_STRIPE_WEBHOOK_SECRET) or Paddle (YMER_PADDLE_API_KEY, "
                "YMER_PADDLE_WEBHOOK_SECRET, YMER_PADDLE_CLIENT_TOKEN) keys."
            )
            return
        default = billing.default_provider(settings)
        for p in providers:
            mode = "test mode" if p["test_mode"] else "LIVE"
            mark = " (default)" if p["name"] == default else ""
            click.echo(f"{p['label']}: {mode}{mark}")
            if p["name"] in ("stripe", "paddle"):
                hook = mail.absolute(settings, f"/api/billing/webhooks/{p['name']}")
                click.echo(f"  webhook address: {hook}")
        if not mail.public_url(settings).startswith("https://"):
            click.echo(
                "Warning: YMER_PUBLIC_URL is not an https address; providers need one to send "
                "customers back and to deliver webhooks."
            )

    @app.cli.command("ai-reindex")
    @click.option("--workspace", "workspace_id", default=None, help="Only this workspace id.")
    def ai_reindex(workspace_id: str | None) -> None:
        """Queue every page for re-embedding (e.g. after changing the embedding model)."""
        import uuid

        from ymer.ai.indexing import enqueue_workspace
        from ymer.db import db_session

        count = enqueue_workspace(db_session, uuid.UUID(workspace_id) if workspace_id else None)
        db_session.commit()
        click.echo(f"Queued {count} page(s). Run `flask --app wsgi ai-worker` to index them.")

    @app.cli.command("prune-audit")
    @click.option("--days", type=int, default=None, help="Keep this many days (default: setting).")
    def prune_audit(days: int | None) -> None:
        """Delete audit events older than YMER_AUDIT_RETENTION_DAYS."""
        from ymer.audit import prune

        keep = days if days is not None else settings_for(current_app).audit_retention_days
        click.echo(f"Deleted {prune(keep)} audit event(s) older than {keep} days.")

    @app.cli.command("factory-artifacts")
    @click.argument("action", type=click.Choice(["backfill", "sweep"]))
    @click.option("--hours", type=int, default=24, help="sweep: leave objects younger than this.")
    def factory_artifacts(action: str, hours: int) -> None:
        """Release artifacts in object storage (YMER_FACTORY_RELEASE_STORE): ``backfill``
        uploads releases that have no artifact yet (run it before switching to ``object``);
        ``sweep`` deletes objects no release points at any more."""
        from datetime import timedelta

        from ymer.db import db_session
        from ymer.factory.artifacts import backfill, sweep

        if action == "backfill":
            total = failed = 0
            while True:
                stored, bad = backfill(db_session)
                db_session.commit()
                total, failed = total + stored, failed + bad
                if stored == 0:
                    break
            click.echo(f"Stored {total} release(s); {failed} could not be uploaded.")
        else:
            gone = sweep(db_session, older_than=timedelta(hours=hours))
            click.echo(f"Deleted {gone} release object(s) no release points at.")

    @app.cli.command("deploy-rekey")
    def deploy_rekey() -> None:
        """Save Factory deploy keys again with the current secret (after rotating it, with
        the old one in YMER_DEPLOY_SECRET_PREVIOUS)."""
        from ymer.db import db_session
        from ymer.factory.deploy.secrets import rekey

        done, bad = rekey(db_session, settings_for(current_app))
        click.echo(f"Saved {done} deploy keys again; {bad} could not be read.")

    @app.cli.command("deploy-abandon")
    @click.argument("factory_id", type=click.UUID)
    @click.option("--yes", is_flag=True, help="Do not ask first.")
    def deploy_abandon(factory_id, yes: bool) -> None:
        """Give up the SSH server of one factory's app (FACTORY_ID is its page id, the
        last part of the factory's address). For a server that no longer exists or can
        no longer be reached, where taking the app down or reconciling an uncertain
        cutover can never succeed and the factory, its page and its workspace stay
        locked. The deployments are closed without contacting the server; containers
        and the data volume still on it are not removed."""
        from ymer import audit
        from ymer.db import db_session
        from ymer.factory import deploy
        from ymer.factory.runner import deploy_targets_for
        from ymer.models import Page

        page = db_session.get(Page, factory_id)
        if page is None:
            raise click.ClickException("There is no factory with this id.")
        if not yes:
            click.confirm(
                f"Give up the server of '{page.title}'? Stop the old deploy worker and "
                "make sure no Docker command of it still runs there first",
                abort=True,
            )
        try:
            rows = deploy.take_down(
                db_session,
                factory_id,
                deploy_targets_for(current_app._get_current_object()),
                confirm_reconcile=True,
                abandon_remote=True,
            )
        except deploy.DeployError as exc:
            db_session.rollback()
            raise click.ClickException(str(exc)) from exc
        if not rows:
            click.echo("Nothing is deployed for this factory; nothing changed.")
            return
        host = deploy.ssh_host_of(deploy.target_for(db_session, factory_id))
        audit.record(
            "factory.deploy_abandon",
            workspace_id=page.workspace_id,
            target=("page", page.id),
            details={"deployments": [str(r.id) for r in rows], "host": host, "by": "cli"},
            commit=True,
        )
        click.echo(
            f"Closed {len(rows)} deployment(s) of '{page.title}' without contacting "
            f"{host or 'the server'}. The factory can deploy elsewhere or be deleted now."
        )

    @app.cli.command("factory-eval")
    @click.option("--ideas", "only", help="Comma-separated idea ids (default: all of them).")
    @click.option(
        "--out",
        type=click.Path(dir_okay=False),
        help="Write the JSON report here, and the Markdown report next to it (.md).",
    )
    @click.option(
        "--baseline",
        type=click.Path(exists=True, dir_okay=False),
        help="A JSON report to compare with; regressions are listed.",
    )
    @click.option(
        "--fail-on-regression", is_flag=True, help="Exit 1 when the baseline comparison fails."
    )
    @click.option(
        "--tolerance",
        default=0.0,
        show_default=True,
        type=click.FloatRange(0, 1),
        help=(
            "How far (0-1) the success rate may fall below the baseline before it "
            "counts; ideas that flip then do not fail the run on their own."
        ),
    )
    @click.option("--auto-fix", is_flag=True, help="Let failed checks start fix builds.")
    @click.option("--keep", is_flag=True, help="Keep the eval workspace to look at afterwards.")
    @click.option(
        "--usd-per-mtok", type=float, help="Blended price per million build tokens, for cost."
    )
    @click.option(
        "--model",
        "model_id",
        help="Plan and build with this model from YMER_AI_MODELS (default: the server's).",
    )
    @click.option("--plan-model", help="Write the brief and architecture with this model.")
    @click.option(
        "--skills",
        "skills_opt",
        help='Skills the builds get, comma separated, or "none" (default: the server\'s).',
    )
    def factory_eval(
        only: str | None,
        out: str | None,
        baseline: str | None,
        fail_on_regression: bool,
        tolerance: float,
        auto_fix: bool,
        keep: bool,
        usd_per_mtok: float | None,
        model_id: str | None,
        plan_model: str | None,
        skills_opt: str | None,
    ) -> None:
        """Build the sample ideas end to end and report the Factory's success rate.

        Uses the configured AI provider and sandbox. With YMER_AI_PROVIDER=fake and
        YMER_FACTORY_SANDBOX=fake it costs nothing. Stop factory workers first, or they
        may take the eval's builds."""
        import json
        from pathlib import Path

        from ymer import create_app
        from ymer.factory.evals import compare, load_ideas, markdown_report, run_eval

        settings = settings_for(current_app)
        if settings.factory_sandbox == "off":
            raise click.ClickException("Builds are off (YMER_FACTORY_SANDBOX=off).")
        if settings.ai_provider == "off":
            raise click.ClickException("AI is off (YMER_AI_PROVIDER=off).")
        try:
            ideas = load_ideas(only=[i.strip() for i in only.split(",")] if only else None)
        except ValueError as exc:
            raise click.ClickException(str(exc)) from exc
        from ymer.ai.catalog import DEFAULT_ID, find

        models = {
            role: value
            for role, value in (("plan", plan_model or model_id), ("build", model_id))
            if value
        }
        for value in models.values():
            if value != DEFAULT_ID and find(settings, value) is None:
                raise click.ClickException(f"YMER_AI_MODELS has no model called {value!r}.")
        skills = None
        if skills_opt is not None:
            skills = (
                []
                if skills_opt.strip() == "none"
                else [s.strip() for s in skills_opt.split(",") if s.strip()]
            )
        # The eval is one client making many calls: rate limits would only get in the way,
        # and builds run here, not in a background thread.
        eval_app = create_app(
            {"rate_limit_enabled": False, "ai_rate_limit": 0, "factory_run_inline": False}
        )
        click.echo(
            f"Factory eval: {len(ideas)} idea(s), AI "
            f"{', '.join(f'{k} {v}' for k, v in models.items()) or settings.ai_provider}, "
            f"sandbox {settings.factory_sandbox}."
        )

        def progress(r: dict) -> None:
            mark = "passed" if r["passed"] else f"FAILED at {r['outcome']}: {r['reason']}"
            click.echo(f"  {r['id']:<16} {r['seconds']['total']:>8}s  {mark}")

        report = run_eval(
            eval_app,
            ideas,
            auto_fix=auto_fix,
            keep=keep,
            usd_per_mtok=usd_per_mtok,
            progress=progress,
            models=models or None,
            skills=skills,
        )
        base = json.loads(Path(baseline).read_text("utf-8")) if baseline else None
        text = markdown_report(report, base, tolerance=tolerance)
        if out:
            path = Path(out)
            path.write_text(json.dumps(report, indent=2) + "\n", "utf-8")
            path.with_suffix(".md").write_text(text, "utf-8")
            click.echo(f"Wrote {path} and {path.with_suffix('.md')}.")
        click.echo("")
        click.echo(text)
        if base is not None and fail_on_regression and compare(report, base, tolerance=tolerance):
            raise SystemExit(1)

    @app.cli.command("factory-skill-eval")
    @click.option(
        "--model", "model_id", help="A model from YMER_AI_MODELS (default: the server's)."
    )
    @click.option("--only", help="Skill names, comma separated (default: every skill).")
    @click.option("--out", type=click.Path(dir_okay=False), help="Write the JSON report here.")
    def factory_skill_eval(model_id: str | None, only: str | None, out: str | None) -> None:
        """Ask a model which skill it would load for each skill's evals.json cases."""
        import json
        from pathlib import Path

        from ymer.ai import get_ai
        from ymer.ai.catalog import DEFAULT_ID, chat_for_entry, find
        from ymer.factory.skills import skills_for
        from ymer.factory.skills.evaluate import run_trigger_eval

        settings = settings_for(current_app)
        chat = get_ai().chat
        if model_id and model_id != DEFAULT_ID:
            entry = find(settings, model_id)
            if entry is None:
                raise click.ClickException(f"YMER_AI_MODELS has no model called {model_id!r}.")
            chat = chat_for_entry(entry, settings)
        if chat is None or chat.name == "fake":
            raise click.ClickException("The skill eval needs a real model (not the demo model).")
        skills = list(skills_for(settings))
        if only:
            wanted = {n.strip() for n in only.split(",")}
            skills = [s for s in skills if s.name in wanted]
        if not skills:
            raise click.ClickException("No skills to evaluate.")
        report = run_trigger_eval(chat, skills)
        for r in report["results"]:
            mark = "ok  " if r["passed"] else "MISS"
            want = "load" if r["expected"] else "skip"
            click.echo(f"{mark} {r['skill']:<16} {want}  {r['task'][:60]}  -> {r['loaded']}")
        click.echo(
            f"\n{report['passed']}/{report['cases']} cases passed on {chat.model}, "
            f"{report['tokens']:,} tokens."
        )
        if out:
            Path(out).write_text(json.dumps(report, indent=2) + "\n", "utf-8")

    @app.cli.command("factory-skills-package")
    @click.option(
        "--out",
        type=click.Path(file_okay=False),
        help="The plugins folder to write (default: plugins/ at the top of the repository).",
    )
    @click.option("--check", is_flag=True, help="Only report files that are out of date.")
    def factory_skills_package(out: str | None, check: bool) -> None:
        """Package the built-in skills as a Claude Code and Codex plugin (YM-06-02)."""
        from pathlib import Path

        from ymer.factory.skills import catalog
        from ymer.factory.skills.package import stale, write

        root = Path(out) if out else Path(__file__).resolve().parents[2] / "plugins"
        skills = catalog(None)  # the built-in skills only, never an admin's own folders
        if check:
            behind = stale(root, skills)
            for rel in behind:
                click.echo(f"out of date: {rel}")
            if behind:
                raise click.ClickException(
                    "The skills plugin is out of date: run flask factory-skills-package."
                )
            click.echo(f"{root} is up to date ({len(skills)} skills).")
            return
        for rel in write(root, skills):
            click.echo(f"wrote {rel}")

    @app.cli.command("factory-bench")
    @click.option("--builds", default=4, show_default=True, type=click.IntRange(1, 200))
    @click.option(
        "--workers",
        default=3,
        show_default=True,
        type=click.IntRange(1, 64),
        help="Concurrent workers (threads, each with its own database connection).",
    )
    @click.option(
        "--parallel-tasks",
        type=click.IntRange(1, 16),
        help="Tasks per build at once (default: YMER_FACTORY_PARALLEL_TASKS).",
    )
    @click.option(
        "--model-latency",
        default=0.0,
        show_default=True,
        type=float,
        help="Seconds added to each demo-model turn.",
    )
    @click.option(
        "--sandbox-latency",
        default=0.0,
        show_default=True,
        type=float,
        help="Seconds added to each sandbox command.",
    )
    @click.option("--ideas", "only", help="Comma-separated eval idea ids to build (cycled).")
    @click.option("--timeout", default=900.0, show_default=True, type=float)
    @click.option("--keep", is_flag=True, help="Keep the bench workspace to look at afterwards.")
    @click.option(
        "--out",
        type=click.Path(dir_okay=False),
        help="Write the JSON report here, and the Markdown report next to it (.md).",
    )
    @click.option(
        "--fail-on-integrity",
        is_flag=True,
        help="Exit 1 when a task was merged twice, a build checked twice or work left running.",
    )
    def factory_bench(
        builds: int,
        workers: int,
        parallel_tasks: int | None,
        model_latency: float,
        sandbox_latency: float,
        only: str | None,
        timeout: float,
        keep: bool,
        out: str | None,
        fail_on_integrity: bool,
    ) -> None:
        """Benchmark parallel builds under concurrent workers (queue latency, attempt
        size, failure rates). Stop factory workers first: the bench works the queue."""
        import json
        from pathlib import Path

        from ymer.factory.bench import markdown_report, run_bench

        report = run_bench(
            current_app._get_current_object(),
            builds=builds,
            workers=workers,
            parallel_tasks=parallel_tasks,
            model_latency=model_latency,
            sandbox_latency=sandbox_latency,
            ideas=[i.strip() for i in only.split(",") if i.strip()] if only else None,
            keep=keep,
            timeout=timeout,
            progress=click.echo,
        )
        text = markdown_report(report)
        click.echo(text)
        if out:
            Path(out).write_text(json.dumps(report, indent=2) + "\n", "utf-8")
            Path(out).with_suffix(".md").write_text(text, "utf-8")
        if fail_on_integrity and any(report["metrics"]["integrity"].values()):
            raise SystemExit(1)

    @app.cli.command("factory-eval-compare")
    @click.argument("reports", nargs=-1, required=True, type=click.Path(exists=True))
    def factory_eval_compare(reports: tuple[str, ...]) -> None:
        """Put eval reports (JSON from --out) side by side, for example one per model."""
        import json
        from pathlib import Path

        from ymer.factory.evals import comparison_markdown

        click.echo(comparison_markdown([json.loads(Path(p).read_text("utf-8")) for p in reports]))
