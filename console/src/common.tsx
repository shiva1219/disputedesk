import { useCallback, useEffect, useState } from "react";
import { request, type Flags, type User } from "./api";

export function Badges({ status, needs_review, security_event }: Flags & { status?: string }) {
  return (
    <span>
      {status && <span className="badge">{status.replace("_", " ")}</span>}
      {needs_review && <span className="badge warn">needs review</span>}
      {security_event && <span className="badge bad">security event</span>}
    </span>
  );
}

/** GET a path, again every few seconds if `every` is set. */
export function useGet<T>(user: User, path: string, every?: number) {
  const [data, setData] = useState<T | null>(null);
  const [error, setError] = useState("");
  const load = useCallback(async () => {
    try {
      setData(await request<T>(user, path));
      setError("");
    } catch (e) {
      setError((e as Error).message);
    }
  }, [user, path]);

  useEffect(() => {
    load();
    if (!every) return;
    const timer = setInterval(load, every);
    return () => clearInterval(timer);
  }, [load, every]);

  return { data, error, load };
}
