import { useState } from "react";
import { BASE } from "../api";
import { Button, Card } from "../ui";

/** Shown when the app is built for real mode (no VITE_DEMO) but {BASE} is not
 * reachable. Deliberately does NOT fall back to demo data — a self-hosted
 * deployment must never be mistaken for the demo. */
export default function BackendUnavailable({ error, onRetry }: { error?: string; onRetry: () => void }) {
  const [retrying, setRetrying] = useState(false);
  return (
    <div className="boot-screen">
      <Card title="Backend unavailable">
        <p>
          The API at <code>{BASE}</code> is not reachable — showing no demo data. Nothing you see here is mock
          content; the app cannot start until the backend responds.
        </p>
        {error && (
          <p>
            <span className="def-hint">error</span>
            <br />
            <code>{error}</code>
          </p>
        )}
        <p style={{ fontSize: "0.86rem" }}>
          Check that the backend container/service is running and that <code>VITE_API_URL</code> points at it, then
          retry.
        </p>
        <Button
          variant="primary"
          disabled={retrying}
          onClick={() => {
            setRetrying(true);
            onRetry();
          }}
        >
          {retrying ? "Retrying…" : "Retry"}
        </Button>
      </Card>
    </div>
  );
}
