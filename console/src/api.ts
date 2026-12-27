const API = import.meta.env.VITE_API_URL ?? "http://localhost:8000";

export type User = { name: string; role: "agent" | "lead" };

export type Flags = { needs_review?: boolean; security_event?: boolean };

export type Summary = Flags & {
  status: string;
  approval_id?: number | null;
  tools_used?: string[];
};

export type Approval = {
  id: number;
  tool: string;
  args: Record<string, string>;
  requested_by: string;
  created_at: string;
};

export type Conversation = Flags & {
  id: string;
  status: string;
  updated_at: string;
  approval_id: number;
  tool: string;
  decision: string;
  decided_by: string | null;
  question: string;
  answer: string;
};

export type Cost = {
  total: Totals & { requests: number };
  requests: (Totals & {
    id: number;
    created_at: string;
    user_name: string;
    model: string | null;
    latency_ms: number;
    tools_used: string[];
    needs_review: boolean;
  })[];
};

type Totals = { input_tokens: number; output_tokens: number; est_cost_usd: number };

async function send(user: User, path: string, body?: object): Promise<Response> {
  const response = await fetch(API + path, {
    method: body ? "POST" : "GET",
    headers: {
      "X-User": user.name,
      "X-Role": user.role,
      ...(body && { "Content-Type": "application/json" }),
    },
    body: body && JSON.stringify(body),
  });
  if (!response.ok) {
    const error = await response.json().catch(() => ({}));
    throw new Error(typeof error.detail === "string" ? error.detail : `HTTP ${response.status}`);
  }
  return response;
}

export async function request<T>(user: User, path: string, body?: object): Promise<T> {
  return (await send(user, path, body)).json();
}

/** The approval tools. A button sets one; typed text never does. */
export type Allow = "escalate" | "open_dispute_case";

/** POST /chat and call onEvent for each server-sent event. */
export async function chat(
  user: User,
  message: string,
  allow: Allow | null,
  onEvent: (event: string, data: any) => void,
) {
  const response = await send(user, "/chat", { message, allow });
  const reader = response.body!.pipeThrough(new TextDecoderStream()).getReader();
  let buffer = "";
  let finished = false;
  for (;;) {
    const { value, done } = await reader.read();
    if (done) break;
    buffer += value;
    const blocks = buffer.split("\n\n");
    buffer = blocks.pop()!; // the last one may be incomplete
    for (const block of blocks) {
      const event = block.match(/^event: (.*)$/m)?.[1];
      const data = block.match(/^data: (.*)$/m)?.[1];
      if (!event || !data) continue;
      if (event === "done" || event === "error") finished = true;
      onEvent(event, JSON.parse(data));
    }
  }
  if (!finished) throw new Error("the connection ended before the answer was complete");
}
