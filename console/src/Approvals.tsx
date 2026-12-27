import { useState } from "react";
import { request, type Approval, type Summary, type User } from "./api";
import { Badges, useGet } from "./common";

type Done = Summary & { id: number; answer: string };

export default function Approvals({ user }: { user: User }) {
  const { data, error, load } = useGet<Approval[]>(user, "/approvals", 5000);
  const [notes, setNotes] = useState<Record<number, string>>({});
  const [busy, setBusy] = useState<number | null>(null);
  const [done, setDone] = useState<Done[]>([]);
  const [failed, setFailed] = useState("");

  async function decide(id: number, action: "approve" | "reject") {
    setBusy(id);
    setFailed("");
    try {
      const result = await request<Summary & { answer: string }>(
        user, `/approvals/${id}/${action}`, { note: notes[id] ?? "" });
      setDone((all) => [{ ...result, id }, ...all]);
    } catch (e) {
      setFailed(`#${id}: ${(e as Error).message}`);
    }
    setBusy(null);
    load();
  }

  return (
    <section>
      <h2>Approvals inbox</h2>
      {(error || failed) && <p className="error">{error || failed}</p>}
      {data?.length === 0 && <p className="hint">Nothing pending.</p>}
      {data?.map((a) => (
        <article key={a.id}>
          <p className="question">
            #{a.id} {a.tool}, asked by {a.requested_by}
          </p>
          <dl>
            {Object.entries(a.args).map(([key, value]) => (
              <div key={key}>
                <dt>{key}</dt>
                <dd>{value}</dd>
              </div>
            ))}
          </dl>
          <p className="hint">The model wrote these values. Check them before you approve.</p>
          <input
            value={notes[a.id] ?? ""}
            onChange={(e) => setNotes({ ...notes, [a.id]: e.target.value })}
            placeholder="Note (optional)"
            aria-label={`Note for request ${a.id}`}
            maxLength={500}
          />
          <button onClick={() => decide(a.id, "approve")} disabled={busy !== null}>Approve</button>
          <button onClick={() => decide(a.id, "reject")} disabled={busy !== null}>Reject</button>
          {busy === a.id && <span className="hint"> Resuming the agent…</span>}
        </article>
      ))}
      {done.map((d) => (
        <article key={d.id}>
          <p className="question">Result of #{d.id}</p>
          <p className="answer">{d.answer}</p>
          <Badges {...d} />
        </article>
      ))}
    </section>
  );
}
