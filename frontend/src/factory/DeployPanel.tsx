/**
 * One-step deploy: choose once where the app lives (hosted by this Ymer server, or a
 * server of your own reached over SSH), then deploy a release with one button. Shows
 * where the app is live, the deploy going on, and the recent deploys.
 */
import { CircleCheck, ExternalLink, LoaderCircle } from "lucide-react";
import { useState } from "react";

import { Icon } from "@/components/icons";
import { ApiError } from "@/lib/api";
import { formatDateTime, timeAgo } from "@/lib/format";
import type { Page } from "@/lib/types";

import {
  useDeploy,
  useDeployActions,
  type DeployState,
  type DeployTargetInput,
  type Deployment,
  type Factory,
  type FactoryRelease,
} from "./api";
import { errorText, primary, quiet, secondary } from "./ui";

const input =
  "w-full rounded-md border border-zinc-300 bg-white px-2.5 py-1.5 text-sm focus:border-brand-500 focus:outline-none dark:border-zinc-700 dark:bg-zinc-900";

const STATUS: Record<string, string> = {
  queued: "Waiting for a worker",
  deploying: "Deploying",
  live: "Live",
  failed: "Failed",
  replaced: "Replaced",
  stopped: "Taken down",
};

function where(d: Deployment) {
  return d.kind === "hosted" ? "this server" : "your server";
}

function TargetForm({
  page,
  state,
  onDone,
}: {
  page: Page;
  state: DeployState;
  onDone: () => void;
}) {
  const { saveTarget } = useDeployActions(page.workspace_id, page.id);
  const t = state.target;
  const [kind, setKind] = useState<"hosted" | "ssh">(
    t?.kind ?? (state.hosted.available ? "hosted" : "ssh"),
  );
  const [name, setName] = useState(t?.name ?? state.hosted.suggested_name);
  const [host, setHost] = useState(t?.host ?? "");
  const [port, setPort] = useState(String(t?.port ?? 22));
  const [user, setUser] = useState(t?.user ?? "deploy");
  const [publicPort, setPublicPort] = useState(String(t?.public_port ?? 8080));
  const [publicUrl, setPublicUrl] = useState(t?.public_url ?? "");
  const [privateKey, setPrivateKey] = useState("");
  const [ownKey, setOwnKey] = useState(false);
  const [auto, setAuto] = useState(t?.auto_on_accept ?? false);

  const submit = (extra: Partial<DeployTargetInput> = {}) => {
    const body: DeployTargetInput =
      kind === "hosted"
        ? { kind, name: name.trim(), auto_on_accept: auto }
        : {
            kind,
            host: host.trim(),
            port: Number(port) || 22,
            user: user.trim(),
            public_port: Number(publicPort) || 8080,
            public_url: publicUrl.trim() || undefined,
            private_key: ownKey && privateKey.trim() ? privateKey : undefined,
            auto_on_accept: auto,
            ...extra,
          };
    saveTarget.mutate(body, {
      onSuccess: () => {
        setPrivateKey("");
        onDone();
      },
    });
  };

  return (
    <form
      onSubmit={(e) => {
        e.preventDefault();
        submit();
      }}
      className="space-y-3 rounded-lg border border-zinc-200 p-3 text-sm dark:border-zinc-800"
    >
      <fieldset className="flex flex-wrap gap-4">
        <legend className="sr-only">Where the app runs</legend>
        <label className="flex items-center gap-2">
          <input
            type="radio"
            name="deploy-kind"
            checked={kind === "hosted"}
            onChange={() => setKind("hosted")}
            disabled={!state.hosted.available}
          />
          Hosted by this server
        </label>
        <label className="flex items-center gap-2">
          <input
            type="radio"
            name="deploy-kind"
            checked={kind === "ssh"}
            onChange={() => setKind("ssh")}
          />
          My own server (SSH and Docker)
        </label>
      </fieldset>
      {!state.hosted.available && (
        <p className="text-xs text-zinc-500">
          This server does not host apps (its admin turns that on with
          YMER_DEPLOY_DOMAIN).
        </p>
      )}

      {kind === "hosted" ? (
        <label className="block text-xs">
          <span className="mb-1 block text-zinc-600 dark:text-zinc-400">
            Address
          </span>
          <span className="flex items-center gap-1">
            <span className="text-zinc-500">{state.hosted.scheme}://</span>
            <input
              value={name}
              onChange={(e) => setName(e.target.value.toLowerCase())}
              required
              pattern="[a-z0-9][a-z0-9-]{1,40}[a-z0-9]"
              aria-label="App name"
              className={`${input} max-w-xs font-mono`}
            />
            <span className="font-mono text-zinc-500">
              {state.hosted.suffix}
            </span>
          </span>
          <span className="mt-1 block text-zinc-500">
            Public: anyone with the address can use the app. Static apps are
            served from their files; server apps run in their own container with
            a volume at /data that is kept between deploys.
          </span>
        </label>
      ) : (
        <div className="grid gap-2 sm:grid-cols-[minmax(0,2fr)_minmax(0,1fr)_minmax(0,1fr)]">
          <label className="text-xs">
            <span className="mb-1 block text-zinc-600 dark:text-zinc-400">
              Server (host name or IP)
            </span>
            <input
              value={host}
              onChange={(e) => setHost(e.target.value)}
              required
              placeholder="203.0.113.7"
              className={input}
            />
          </label>
          <label className="text-xs">
            <span className="mb-1 block text-zinc-600 dark:text-zinc-400">
              SSH port
            </span>
            <input
              value={port}
              onChange={(e) => setPort(e.target.value)}
              inputMode="numeric"
              className={input}
            />
          </label>
          <label className="text-xs">
            <span className="mb-1 block text-zinc-600 dark:text-zinc-400">
              User
            </span>
            <input
              value={user}
              onChange={(e) => setUser(e.target.value)}
              required
              className={input}
            />
          </label>
          <label className="text-xs">
            <span className="mb-1 block text-zinc-600 dark:text-zinc-400">
              App port on the server
            </span>
            <input
              value={publicPort}
              onChange={(e) => setPublicPort(e.target.value)}
              inputMode="numeric"
              className={input}
            />
          </label>
          <label className="text-xs sm:col-span-2">
            <span className="mb-1 block text-zinc-600 dark:text-zinc-400">
              Public address (optional)
            </span>
            <input
              value={publicUrl}
              onChange={(e) => setPublicUrl(e.target.value)}
              placeholder="https://app.example.com, if a proxy on the server serves it"
              className={input}
            />
          </label>
          <div className="text-xs sm:col-span-3">
            <label className="flex items-center gap-2">
              <input
                type="checkbox"
                checked={ownKey}
                onChange={(e) => setOwnKey(e.target.checked)}
              />
              Use a private key I paste (otherwise Ymer makes one and shows its
              public half)
            </label>
            {ownKey && (
              <textarea
                value={privateKey}
                onChange={(e) => setPrivateKey(e.target.value)}
                rows={4}
                autoComplete="off"
                spellCheck={false}
                placeholder="-----BEGIN OPENSSH PRIVATE KEY----- (no passphrase; kept encrypted, never shown again)"
                className={`${input} mt-1 font-mono text-xs`}
              />
            )}
          </div>
        </div>
      )}

      <label className="flex items-center gap-2 text-xs">
        <input
          type="checkbox"
          checked={auto}
          onChange={(e) => setAuto(e.target.checked)}
        />
        Deploy a release by itself when the customer accepts it in the portal
      </label>
      <div className="flex flex-wrap gap-2">
        <button
          type="submit"
          disabled={saveTarget.isPending}
          className={primary}
        >
          {saveTarget.isPending ? "Saving…" : "Save"}
        </button>
        {t && (
          <button type="button" onClick={onDone} className={quiet}>
            Cancel
          </button>
        )}
      </div>
      {saveTarget.isError && (
        <p role="alert" className="text-sm text-rose-600">
          {errorText(saveTarget.error, "The settings could not be saved.")}
        </p>
      )}
    </form>
  );
}

function SshSetup({ page, state }: { page: Page; state: DeployState }) {
  const t = state.target!;
  const { check, saveTarget } = useDeployActions(page.workspace_id, page.id);
  const [copied, setCopied] = useState<"no" | "yes" | "failed">("no");
  const result = check.data;
  // A change to how Ymer reaches this same server. Everything else is sent as it is
  // stored: while a cutover is uncertain the server accepts nothing else.
  const repair = (what: Pick<DeployTargetInput, "forget_host_key" | "new_key">) =>
    saveTarget.mutate({
      kind: "ssh",
      host: t.host ?? "",
      port: t.port,
      user: t.user ?? "",
      public_port: t.public_port,
      public_url: t.public_url ?? undefined,
      auto_on_accept: t.auto_on_accept,
      ...what,
    });
  return (
    <div className="space-y-2 rounded-lg border border-zinc-200 p-3 text-xs dark:border-zinc-800">
      {t.public_key && (
        <>
          <p>
            On the server, add this line to{" "}
            <span className="font-mono">~{t.user}/.ssh/authorized_keys</span>,
            and make sure {t.user} may use Docker (
            <span className="font-mono">sudo usermod -aG docker {t.user}</span>
            ):
          </p>
          <div className="flex items-start gap-2">
            <code className="block flex-1 break-all rounded bg-zinc-100 p-2 dark:bg-zinc-900">
              {t.public_key}
            </code>
            <button
              type="button"
              className={quiet}
              onClick={() => {
                const write = navigator.clipboard?.writeText(t.public_key ?? "");
                if (!write) {
                  setCopied("failed");
                  return;
                }
                write.then(
                  () => setCopied("yes"),
                  () => setCopied("failed"),
                );
              }}
            >
              {copied === "yes"
                ? "Copied"
                : copied === "failed"
                  ? "Copy failed: select the key and copy it"
                  : "Copy"}
            </button>
          </div>
        </>
      )}
      <p className="text-zinc-500">
        {t.host_key
          ? `Host key pinned: ${t.host_key.split(" ")[0]} ${t.host_key.split(" ")[1]?.slice(0, 16)}…`
          : "The server's host key is pinned on the first connection."}
      </p>
      <div className="flex flex-wrap gap-2">
        <button
          type="button"
          onClick={() => check.mutate()}
          disabled={check.isPending}
          className={secondary}
        >
          {check.isPending ? "Connecting…" : "Check the connection"}
        </button>
        {t.host_key && (
          <button
            type="button"
            className={quiet}
            disabled={saveTarget.isPending}
            onClick={() => repair({ forget_host_key: true })}
          >
            Forget the host key (server rebuilt)
          </button>
        )}
        {/* The form that holds the key is closed while a cutover is uncertain (the app
            may not move), and a server that lost Ymer's key could then never be
            reconciled. */}
        {state.reconciliation_required && (
          <button
            type="button"
            className={quiet}
            disabled={saveTarget.isPending}
            onClick={() => {
              if (!window.confirm(`Make a new login key for ${t.user}@${t.host}? Ymer stops using the key it has now. Add the new public key to authorized_keys on the server, then reconcile.`)) return;
              repair({ new_key: true });
            }}
          >
            Make a new login key
          </button>
        )}
      </div>
      {result && (
        <p
          role="status"
          className={
            result.ok
              ? "text-emerald-700 dark:text-emerald-400"
              : "text-rose-600"
          }
        >
          {result.message}
          {result.ok &&
            result.host_key_matches === false &&
            " Its host key is not the pinned one."}
        </p>
      )}
      {check.isError && (
        <p role="alert" className="text-rose-600">
          {errorText(check.error, "The check failed.")}
        </p>
      )}
      {saveTarget.isError && (
        <p role="alert" className="text-rose-600">
          {errorText(saveTarget.error, "The change could not be saved.")}
        </p>
      )}
    </div>
  );
}

function History({ rows }: { rows: Deployment[] }) {
  if (!rows.length) return null;
  return (
    <ul className="mt-3 space-y-1 text-xs" aria-label="Deploys">
      {rows.map((d) => (
        <li
          key={d.id}
          className="flex flex-wrap gap-x-2 text-zinc-600 dark:text-zinc-400"
        >
          <span
            className={
              d.status === "failed"
                ? "text-rose-600"
                : d.status === "live"
                  ? "text-emerald-700 dark:text-emerald-400"
                  : ""
            }
          >
            {STATUS[d.status] ?? d.status}
          </span>
          <span>
            Release {d.release_number} to {where(d)}
            {d.by_customer ? ", after the customer accepted it" : ""}
          </span>
          <span title={formatDateTime(d.created_at)}>
            {timeAgo(d.created_at)}
          </span>
          {d.status === "failed" && (
            <details className="basis-full">
              <summary className="cursor-pointer text-rose-600">
                {d.error}
              </summary>
              {d.log && (
                <pre className="mt-1 max-h-64 overflow-auto rounded bg-zinc-950 p-2 whitespace-pre-wrap text-zinc-100">
                  {d.log}
                </pre>
              )}
            </details>
          )}
        </li>
      ))}
    </ul>
  );
}

export function DeployPanel({
  page,
  factory: f,
  release,
}: {
  page: Page;
  factory: Factory;
  release: FactoryRelease;
}) {
  const deploy = useDeploy(page.workspace_id, page.id);
  const actions = useDeployActions(page.workspace_id, page.id);
  const [editing, setEditing] = useState(false);
  const state = deploy.data;
  // While a worker holds a deploy, a take-down is refused, and so is giving the server
  // up. The server says when that was why (it knows; the page may be behind, or the
  // deploy may have ended since): such a take-down was not left unanswered by the
  // app's server. Any other failure may be, once no deploy is running.
  const failure = actions.takeDown.error;
  const refused = failure instanceof ApiError && failure.reason === "deploy_running";
  const running = state?.deploying?.status === "deploying";
  const unanswered = !!failure && !refused && !running;
  if (!state) {
    if (!release.deployable || !deploy.isError) return null; // still loading
    return (
      <div className="mt-5">
        <h3 className="mb-1 text-sm font-medium">Deploy</h3>
        <p role="alert" className="text-sm text-rose-600">
          {errorText(deploy.error, "The deploy settings could not be loaded.")}{" "}
          <button onClick={() => deploy.refetch()} className={quiet}>
            Try again
          </button>
        </p>
      </div>
    );
  }
  const t = state.target;
  const live = state.live;
  const going = state.deploying;
  const uncertain = state.reconciliation_required;
  // An uncertain cutover is always an SSH one. When the stored target is gone or no
  // longer SSH, reconciling is refused, so there is no take-down to wait for: giving
  // the server up is the only way out, and it is offered straight away.
  const stranded = uncertain && t?.kind !== "ssh" && !refused && !running;
  const offerGiveUp =
    page.my_role === "owner" && (t?.kind === "ssh" ? unanswered : stranded);
  // A release that cannot be deployed (a tool, a mobile app) still shows an app that is
  // live from an earlier release, with its take-down.
  if (!release.deployable && !live && !going && !uncertain) return null;

  return (
    <div className="mt-5">
      <h3 className="mb-1 text-sm font-medium">Deploy</h3>
      <p className="mb-2 text-xs text-zinc-500">
        Put a release live at an address that stays the same. Hosted here, a
        new release takes over only once it answers. On your own server the app
        is briefly down while the new release starts, and if it fails the one
        before it is started again.
      </p>

      {uncertain && (
        <p role="alert" className="mb-2 rounded border border-amber-500 p-2 text-sm text-amber-700 dark:text-amber-300">
          Remote deployment state is uncertain. Stop the old deployment worker and verify
          no remote Docker command is still running before reconciling. The recorded live
          release is not proof of what is running.
        </p>
      )}
      {live && !uncertain && (
        <p className="mb-2 flex flex-wrap items-center gap-2 text-sm">
          <Icon icon={CircleCheck} className="text-emerald-600" />
          <span>
            Release {live.release_number} is live
            {live.simulated ? " (demo: nothing really runs)" : ""}
            {live.live_at ? `, since ${timeAgo(live.live_at)}` : ""}.
          </span>
          {live.url && (
            <a
              href={live.url}
              target="_blank"
              rel="noreferrer noopener"
              className={quiet}
            >
              <Icon
                icon={ExternalLink}
                size={14}
                className="mr-1 inline-block align-[-2px]"
              />
              {live.url.replace(/^https?:\/\//, "")}
            </a>
          )}
        </p>
      )}
      {going && (
        <p
          role="status"
          className="mb-2 flex items-center gap-2 text-sm text-zinc-600 dark:text-zinc-300"
        >
          <Icon icon={LoaderCircle} size={16} className="animate-spin" />
          {going.status === "queued"
            ? `Release ${going.release_number} is waiting for a worker…`
            : `Deploying release ${going.release_number}: building its image and starting it…`}
        </p>
      )}

      {f.can_edit && !uncertain && (!t || editing) ? (
        <TargetForm
          page={page}
          state={state}
          onDone={() => setEditing(false)}
        />
      ) : t ? (
        <div className="space-y-2">
          <p className="text-sm">
            {t.kind === "hosted" ? (
              <>
                Hosted by this server at{" "}
                <span className="font-mono">{t.url}</span>.
              </>
            ) : (
              <>
                Your server{" "}
                <span className="font-mono">{`${t.user}@${t.host}`}</span>, app
                at <span className="font-mono">{t.url}</span>.
              </>
            )}
            {t.auto_on_accept &&
              " Deploys by itself when the customer accepts a release."}
            {f.can_edit && !uncertain && (
              <button
                onClick={() => setEditing(true)}
                className={`${quiet} ml-2`}
              >
                Change
              </button>
            )}
          </p>
          {t.kind === "ssh" && f.can_edit && (
            <SshSetup page={page} state={state} />
          )}
          {t.problem && (
            <p className="text-sm text-amber-700 dark:text-amber-300">
              {t.problem}
            </p>
          )}
          {f.can_edit && (
            <div className="flex flex-wrap gap-2">
              {release.deployable && (
                <button
                  onClick={() => {
                    actions.takeDown.reset();
                    actions.deploy.mutate(release.number);
                  }}
                  disabled={actions.deploy.isPending || !!going || !!t.problem}
                  className={primary}
                >
                  {actions.deploy.isPending
                    ? "Starting…"
                    : live?.release_number === release.number
                      ? `Deploy release ${release.number} again`
                      : `Deploy release ${release.number}`}
                </button>
              )}
              {(live || going || uncertain) && (
                <button
                  onClick={() => {
                    if (uncertain && !window.confirm("Confirm that the old deployment worker and all its remote Docker commands have stopped. Remove the app containers, retain the data volume, and unblock deployment?")) return;
                    actions.deploy.reset();
                    actions.takeDown.mutate(uncertain);
                  }}
                  disabled={actions.takeDown.isPending}
                  className={quiet}
                >
                  {actions.takeDown.isPending
                    ? "Taking down…"
                    : uncertain ? "Reconcile and take down" : "Take the app down"}
                </button>
              )}
            </div>
          )}
        </div>
      ) : (
        <p className="text-sm text-zinc-500">No deploy target is set yet.</p>
      )}
      {actions.deploy.isError && (
        <p role="alert" className="mt-2 text-sm text-rose-600">
          {errorText(actions.deploy.error, "The deploy could not start.")}
        </p>
      )}
      {actions.takeDown.isError && (
        <p role="alert" className="mt-2 text-sm text-rose-600">
          {errorText(actions.takeDown.error, "The app could not be taken down.")}
        </p>
      )}
      {/* A server that no longer exists can never be asked to stop the app, which
          would leave the factory locked for good. Offered once asking has failed (or at
          once when the stored target is no longer that server, see `stranded`), not
          when it was refused because a deploy is running, and not while one is:
          giving the server up is refused for as long too. */}
      {offerGiveUp && (
        <p className="mt-2 text-sm text-zinc-600 dark:text-zinc-300">
          Is the server gone for good?{" "}
          <button
            onClick={() => {
              const where = t?.kind === "ssh" ? `on ${t.host}` : "on its server";
              if (!window.confirm(`Stop tracking the app ${where}? Ymer will not contact the server: if it still exists, the app's containers and data volume stay on it until you remove them there. Confirm that the old deployment worker and its Docker commands have stopped.`)) return;
              actions.abandon.mutate(undefined, {
                onSuccess: () => actions.takeDown.reset(),
              });
            }}
            disabled={actions.abandon.isPending}
            className={quiet}
          >
            {actions.abandon.isPending
              ? "Closing…"
              : "Stop tracking the app there"}
          </button>
        </p>
      )}
      {actions.abandon.isError && (
        <p role="alert" className="mt-2 text-sm text-rose-600">
          {errorText(actions.abandon.error, "The server could not be given up.")}
        </p>
      )}
      <History rows={state.history} />
    </div>
  );
}
