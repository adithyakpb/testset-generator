import { useState } from "react";
import { api } from "../api";
import { setDemoHandoff } from "../demoHandoff";
import { Button, Card } from "../ui";

/** First-run screen for a fresh real-mode deployment: the backend is reachable
 *  but has zero projects (demo seeding is off by default). Create one, then
 *  proceed with its id — no hardcoded demo project anywhere. A clearly
 *  secondary "Explore with demo data" action offers a one-click demo project
 *  (POST /v1/demo-project) that lands straight in its running pipeline. */
export default function FirstRun({
  onCreated,
}: {
  onCreated: (project: { id: string; name: string }, opts?: { landing?: string }) => void;
}) {
  const [name, setName] = useState("");
  // Which action is in flight — the two buttons share the busy gate but keep
  // their own loading labels.
  const [busy, setBusy] = useState<null | "create" | "demo">(null);
  const [error, setError] = useState<string | null>(null);

  const submit = () => {
    const trimmed = name.trim();
    if (!trimmed || busy) return;
    setBusy("create");
    setError(null);
    api
      .createProject(trimmed)
      .then(onCreated)
      .catch((e: unknown) => setError(e instanceof Error ? e.message : String(e)))
      .finally(() => setBusy(null));
  };

  // One click, no typing: the backend seeds a demo project and enqueues its
  // pipeline jobs. The job ids ride along in the hand-off so the Data screen
  // shows the pipeline running immediately after navigation (a typed name is
  // honoured, but is never required).
  const exploreDemo = () => {
    if (busy) return;
    setBusy("demo");
    setError(null);
    api
      .createDemoProject(name.trim() || undefined)
      .then((r) => {
        setDemoHandoff({
          pid: r.id,
          anonymizeJobId: r.jobs.anonymize ?? null,
          analyzeJobId: r.jobs.analyze ?? null,
        });
        onCreated({ id: r.id, name: r.name }, { landing: "data" });
      })
      .catch((e: unknown) => setError(e instanceof Error ? e.message : String(e)))
      .finally(() => setBusy(null));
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
              disabled={busy !== null}
            />
          </div>
          <Button type="submit" variant="primary" disabled={busy !== null || !name.trim()}>
            {busy === "create" ? "Creating…" : "Create project"}
          </Button>
        </form>
        <div className="alt-action">
          <p className="alt-hint">
            Just looking? Explore a fully seeded sample project — one click, no typing. The pipeline starts
            running immediately.
          </p>
          <Button variant="ghost" disabled={busy !== null} onClick={exploreDemo}>
            {busy === "demo" ? "Preparing demo…" : "Explore with demo data"}
          </Button>
        </div>
        {error && <p className="err-hint">{error}</p>}
      </Card>
    </div>
  );
}
