// DeepEval JSONL record builder (port of exporters.py _deepeval_record).

type Rec = Record<string, unknown>;

function firstUserText(turns: unknown): string | null {
  if (!Array.isArray(turns) || turns.length === 0) return null;
  for (const t of turns as Rec[]) {
    if (t && t["role"] === "user") return (t["text"] as string) ?? null;
  }
  return ((turns as Rec[])[0]["text"] as string) ?? null;
}

export function deepevalRecord(case_: Rec): Rec {
  const turns = (case_["turns"] as Rec[] | null) ?? [];
  const expected = (case_["expected"] as Rec | null) ?? {};
  let rec: Rec = {
    input: firstUserText(turns),
    expected_output: expected["response"],
  };
  rec = Object.fromEntries(Object.entries(rec).filter(([, v]) => v)); // drop falsy (None/"" like Python `if v`)
  const meta: Rec = {
    id: case_["id"],
    intent: case_["intent"],
    cmd: case_["cmd"],
    review_state: case_["review_state"],
    assertions: expected["assertions"] ?? [],
    provenance: case_["provenance"] ?? {},
  };
  const filteredMeta = Object.fromEntries(
    Object.entries(meta).filter(([, v]) => v !== null && !(Array.isArray(v) && v.length === 0) && !(typeof v === "object" && !Array.isArray(v) && Object.keys(v).length === 0))
  );
  if (case_["kind"] === "multi_turn" && turns.length) rec["turns"] = turns;
  if (Object.keys(filteredMeta).length) rec["additional_metadata"] = filteredMeta;
  return rec;
}
