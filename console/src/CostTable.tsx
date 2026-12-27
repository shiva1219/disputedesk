import type { Cost, User } from "./api";
import { useGet } from "./common";

export default function CostTable({ user }: { user: User }) {
  const { data, error, load } = useGet<Cost>(user, "/cost");
  return (
    <section>
      <h2>
        Cost <button onClick={load}>Refresh</button>
      </h2>
      {error && <p className="error">{error}</p>}
      {data && (
        <>
          <p>
            {data.total.requests} requests, {data.total.input_tokens} tokens in,{" "}
            {data.total.output_tokens} out, estimated ${data.total.est_cost_usd.toFixed(5)}
          </p>
          <table>
            <thead>
              <tr>
                {["Time", "User", "Model", "In", "Out", "Est. $", "Seconds", "Tools", "Review"].map(
                  (h) => <th key={h}>{h}</th>)}
              </tr>
            </thead>
            <tbody>
              {data.requests.map((r) => (
                <tr key={r.id}>
                  <td>{new Date(r.created_at).toLocaleString()}</td>
                  <td>{r.user_name}</td>
                  <td>{r.model ?? "-"}</td>
                  <td>{r.input_tokens}</td>
                  <td>{r.output_tokens}</td>
                  <td>{r.est_cost_usd.toFixed(5)}</td>
                  <td>{(r.latency_ms / 1000).toFixed(1)}</td>
                  <td>{r.tools_used.join(", ")}</td>
                  <td>{r.needs_review ? "yes" : ""}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </>
      )}
    </section>
  );
}
