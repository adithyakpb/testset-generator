import { defineConfig } from "vitest/config";
import { cloudflarePool, cloudflareTest } from "@cloudflare/vitest-plugin";

// Workers pool (vitest 4 API via @cloudflare/vitest-plugin): workflow tests
// exercise cloudflare:workers entrypoints and the routes agents' API tests use
// cloudflare:test — both need the workerd runtime. D1 and the container DO are
// stubbed in test code, so no remote resources are touched.
export default defineConfig({
  test: {
    include: ["test/**/*.test.ts"],
    // api.test.ts runs in workerd via vitest.api.config.ts (cloudflare:test
    // module does not resolve under the node pool).
    exclude: ["**/node_modules/**", "test/api.test.ts"],
    plugins: [cloudflareTest({ wrangler: { configPath: "./wrangler.jsonc" } })],
    pool: cloudflarePool({
      wrangler: { configPath: "./wrangler.jsonc" },
    }),
  },
});

