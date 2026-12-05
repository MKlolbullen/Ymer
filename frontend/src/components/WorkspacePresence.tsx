import { useEffect, useState } from "react";
import { api } from "@/lib/api";
import { useSession } from "@/lib/auth";

type Member = { id: string; display_name: string };
export function WorkspacePresence({ workspaceId, online }: { workspaceId: string; online: boolean }) {
  const me = useSession()?.user.id;
  const [result, setResult] = useState<{ workspaceId: string; members: Member[] } | null>(null);
  useEffect(() => {
    if (!online || !me) return;
    let active = true;
    const beat = async () => {
      if (document.visibilityState === "hidden") return;
      try {
        const response = await api<{ members: Member[] }>("/workspaces/" + workspaceId + "/presence", { method: "POST" });
        if (active) setResult({ workspaceId, members: response.members });
      } catch { if (active) setResult(null); }
    };
    void beat();
    const timer = window.setInterval(() => void beat(), 15_000);
    document.addEventListener("visibilitychange", beat);
    return () => { active = false; window.clearInterval(timer); document.removeEventListener("visibilitychange", beat); };
  }, [workspaceId, online, me]);
  const members = online && result?.workspaceId === workspaceId ? result.members : [];
  if (!members.length) return null;
  const names = members.map((m) => m.display_name).join(", ");
  return <details className="relative shrink-0 text-xs">
    <summary className="cursor-pointer rounded-full bg-zinc-100 px-2 py-1 text-zinc-600 dark:bg-zinc-800 dark:text-zinc-300" title={names} aria-label={"Active workspace members: " + names}>{members.length} active</summary>
    <ul className="absolute right-0 z-30 mt-2 w-48 space-y-1 rounded-lg border border-zinc-200 bg-white p-2 shadow-lg dark:border-zinc-700 dark:bg-zinc-900">
      {members.map((m) => <li key={m.id} className="flex items-center gap-2"><span className="size-2 rounded-full bg-green-500" aria-hidden="true" /><span className="truncate">{m.display_name}{m.id === me ? " (you)" : ""}</span></li>)}
    </ul>
  </details>;
}
