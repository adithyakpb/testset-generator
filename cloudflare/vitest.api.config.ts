// Worker-runtime (workerd) test config for the API tests in test/api.test.ts.
// Separate from vitest.config.ts (node pool, used by the workflow/container
// tests) — run with: npx vitest run --config vitest.api.config.ts
import { defineConfig } from "vitest/config";
import { cloudflareTest, readD1Migrations } from "@cloudflare/vitest-plugin";

export default defineConfig(async () => {
  const migrations = await readD1Migrations("migrations");
  return {
    plugins: [
      cloudflareTest({
        main: "src/index.ts",
        miniflare: {
          compatibilityDate: "2026-01-15",
          compatibilityFlags: ["nodejs_compat"],
          d1Databases: { DB: "testdb" },
          bindings: {
            LLM_DEFAULT_MODEL: "baidu/ernie-5.5-flash-preview:free",
            MAX_UPLOAD_BYTES: "10485760",
            SECRET_KEY: "test-secret-key-at-least-16-chars",
            TEST_MIGRATIONS: migrations,
          },
        },
      }),
    ],
    test: {
      include: ["test/api.test.ts"],
    },
  };
});
