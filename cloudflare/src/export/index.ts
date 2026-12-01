// Port of backend/app/core/exporters.py: DeepEval JSONL + Promptfoo YAML.
// Pure functions: export(cases, name, format) -> {filename, content, media_type}.

import { deepevalRecord } from "./deepeval";
import { promptfooDoc, toYaml } from "./yaml";

export const SUPPORTED = ["deepeval", "promptfoo"] as const;

const MEDIA_TYPES: Record<string, string> = {
  deepeval: "application/jsonl",
  promptfoo: "application/x-yaml",
};

export interface ExportResult {
  filename: string;
  content: string;
  media_type: string;
}

export function exportCases(cases: Record<string, unknown>[], name: string, format: string): ExportResult {
  if (!SUPPORTED.includes(format as (typeof SUPPORTED)[number])) {
    throw new Error(`format must be one of: ${SUPPORTED.join("|")}`);
  }
  if (format === "deepeval") {
    const content = cases.map((c) => JSON.stringify(deepevalRecord(c))).join("\n");
    return { filename: `${name}.jsonl`, content, media_type: MEDIA_TYPES[format] };
  }
  const content = toYaml(promptfooDoc(cases));
  return { filename: `${name}.yaml`, content, media_type: MEDIA_TYPES[format] };
}

export { deepevalRecord, promptfooDoc, toYaml };
