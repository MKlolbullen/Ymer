import { useEffect, useState } from "react";
import { useParams } from "react-router";
import { apiGet } from "@/lib/api";
import { IN_APP } from "@/lib/app";

type Snapshot = { title: string; content: string };
export function PublicPage() {
  const { token = "" } = useParams();
  const [result, setResult] = useState<{ token: string; value: Snapshot | null } | null>(null);
  useEffect(() => {
    let active = true;
    apiGet<Snapshot>("/public/" + encodeURIComponent(token), { cache: "no-store", credentials: IN_APP ? "same-origin" : "omit", referrerPolicy: "no-referrer" })
      .then((value) => { if (active) setResult({ token, value }); })
      .catch(() => { if (active) setResult({ token, value: null }); });
    return () => { active = false; };
  }, [token]);
  if (result?.token !== token) return <p className="p-8">Loading shared document…</p>;
  if (!result.value) return <p className="p-8">This shared document is unavailable.</p>;
  return <main className="mx-auto max-w-3xl p-8">
    <p className="mb-4 text-xs text-zinc-500">Ymer · Published document snapshot</p>
    <h1 className="mb-6 text-3xl font-semibold">{result.value.title || "Untitled"}</h1>
    <div className="whitespace-pre-wrap break-words leading-relaxed">{result.value.content}</div>
  </main>;
}
