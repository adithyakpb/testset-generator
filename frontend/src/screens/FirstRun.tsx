import { useState } from "react";
import { api } from "../api";
import { Button, Card } from "../ui";

/** First-run screen for a fresh real-mode deployment: the backend is reachable
 * but has zero projects (demo seeding is off by default). Create one, then
 * proceed with its id — no hardcoded demo project anywhere. */
export default function FirstRun({ onCreated }: { onCreated: (project: { id: string; name: string }) => void }) {
  const [name, setName] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const submit = () => {
    const trimmed = name.trim();
    if (!trimmed || busy) return;
    setBusy(true);
    setError(null);
    api
      .createProject(trimmed)
      .then(onCreated)
      .catch((e: unknown) => setError(e instanceof Error ? e.message : String(e)))
      .finally(() => setBusy(false));
  };

  return (
    <div className="boot-screen">
      <Card title="Create your first project">
        <p>
          The API is connected but has no projects yet. Name one to start the pipeline — seeds, specs, generated
          cases and testsets all live inside a project.
        </p>
        <form
          onSubmit={(e) => {
            e.preventDefault();
            submit();
          }}
        >
          <div className="field">
            <label className="fld" htmlFor="first-run-project-name">
              Project name
            </label>
            <input
              id="first-run-project-name"
              type="text"
              value={name}
              onChange={(e) => setName(e.target.value)}
              placeholder="e.g. Support Bot"
              autoFocus
              disabled={busy}
            />
          </div>
          <Button type="submit" variant="primary" disabled={busy || !name.trim()}>
            {busy ? "Creating…" : "Create project"}
          </Button>
        </form>
        {error && <p className="err-hint">{error}</p>}
      </Card>
    </div>
  );
}
