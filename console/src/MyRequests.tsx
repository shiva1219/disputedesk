import type { Conversation, User } from "./api";
import { Answer, Badges, useGet } from "./common";

export default function MyRequests({ user, refresh }: { user: User; refresh: number }) {
  // `refresh` changes after each chat, so the list reloads at once.
  const { data, error } = useGet<Conversation[]>(user, `/conversations?r=${refresh}`, 5000);
  return (
    <section>
      <h2>My approval requests</h2>
      {error && <p className="error">{error}</p>}
      {data?.length === 0 && <p className="hint">None yet.</p>}
      {data?.map((c) => (
        <article key={c.id}>
          <p className="question">{c.question}</p>
          <p className="hint">
            #{c.approval_id} {c.tool}: {c.decision}
            {c.decided_by && ` by ${c.decided_by}`}
          </p>
          {c.decision !== "pending" && (
            <Answer text={c.answer || "No checked answer yet."} />
          )}
          <Badges {...c} />
        </article>
      ))}
    </section>
  );
}
