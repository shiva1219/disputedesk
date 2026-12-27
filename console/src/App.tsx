import { useState } from "react";
import type { User } from "./api";
import Approvals from "./Approvals";
import Chat from "./Chat";
import CostTable from "./CostTable";
import MyRequests from "./MyRequests";

// Fake login for the POC. The API checks the role on every request.
const USERS: User[] = [
  { name: "agent1", role: "agent" },
  { name: "agent2", role: "agent" },
  { name: "lead1", role: "lead" },
];

export default function App() {
  const [user, setUser] = useState(USERS[0]);
  const [tab, setTab] = useState("Chat");
  const [refresh, setRefresh] = useState(0);
  const tabs = ["Chat", ...(user.role === "lead" ? ["Approvals"] : []), "Cost"];
  const current = tabs.includes(tab) ? tab : "Chat";

  return (
    <main>
      <header>
        <h1>DisputeDesk</h1>
        <nav>
          {tabs.map((t) => (
            <button key={t} aria-current={t === current} onClick={() => setTab(t)}>{t}</button>
          ))}
        </nav>
        <label>
          Signed in as{" "}
          <select value={user.name} onChange={(e) => setUser(USERS.find((u) => u.name === e.target.value)!)}>
            {USERS.map((u) => (
              <option key={u.name} value={u.name}>{u.name} ({u.role})</option>
            ))}
          </select>
        </label>
      </header>
      {/* key: another user starts with an empty screen. Chat and Approvals stay
          mounted across tabs, so a running request is not lost. */}
      <div key={`chat-${user.name}`} hidden={current !== "Chat"}>
        <Chat user={user} onDone={() => setRefresh((n) => n + 1)} />
        <MyRequests user={user} refresh={refresh} />
      </div>
      {user.role === "lead" && (
        <div key={`approvals-${user.name}`} hidden={current !== "Approvals"}>
          <Approvals user={user} />
        </div>
      )}
      {current === "Cost" && <CostTable key={`cost-${user.name}`} user={user} />}
    </main>
  );
}
