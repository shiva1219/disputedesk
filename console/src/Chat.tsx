import { useState, type FormEvent } from "react";
import { chat, type Summary, type User } from "./api";
import { Badges } from "./common";

type Turn = { question: string; steps: string[]; answer: string; summary?: Summary; error?: string };

export default function Chat({ user, onDone }: { user: User; onDone: () => void }) {
  const [message, setMessage] = useState("");
  const [turns, setTurns] = useState<Turn[]>([]);
  const [busy, setBusy] = useState(false);

  async function submit(event: FormEvent) {
    event.preventDefault();
    const question = message.trim();
    if (!question || busy) return;
    setBusy(true);
    setMessage("");
    const index = turns.length;
    // The typed text is not shown back: it may hold a card number.
    const shown = question.replace(/\d(?:[ -]?\d){12,18}/g, "[card number]");
    setTurns((all) => [...all, { question: shown, steps: [], answer: "" }]);
    const update = (change: (turn: Turn) => Partial<Turn>) =>
      setTurns((all) => all.map((t, i) => (i === index ? { ...t, ...change(t) } : t)));

    try {
      await chat(user, question, (name, data) => {
        if (name === "progress") update((t) => ({ steps: [...t.steps, data.text] }));
        if (name === "tool") update((t) => ({ steps: [...t.steps, `tool: ${data.name}`] }));
        if (name === "token") update((t) => ({ answer: t.answer + data.text }));
        if (name === "done") update(() => ({ summary: data }));
        if (name === "error") update(() => ({ error: data.text }));
      });
    } catch (e) {
      update(() => ({ error: (e as Error).message }));
    }
    setBusy(false);
    onDone();
  }

  return (
    <section>
      <h2>Chat</h2>
      <p className="hint">One question at a time. Earlier messages are not remembered.</p>
      {turns.map((turn, i) => (
        <article key={i}>
          <p className="question">{turn.question}</p>
          {turn.steps.length > 0 && <p className="hint">{turn.steps.join(" → ")}</p>}
          {turn.answer && <p className="answer">{turn.answer}</p>}
          {turn.error && <p className="error">{turn.error}</p>}
          {turn.summary && <Badges {...turn.summary} />}
        </article>
      ))}
      <form onSubmit={submit}>
        <input
          value={message}
          onChange={(e) => setMessage(e.target.value)}
          placeholder="investigate ticket T-1001"
          aria-label="Message"
        />
        <button disabled={busy || !message.trim()}>{busy ? "Working…" : "Ask"}</button>
      </form>
    </section>
  );
}
