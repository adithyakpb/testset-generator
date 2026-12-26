import { defineConfig } from "vitest/config";
import { cloudflarePool } from "@cloudflare/vitest-plugin";

// Workers pool (vitest 4 API via @cloudflare/vitest-plugin): workflow tests
// exercise cloudflare:workers entrypoints and the routes agents' API tests use
// cloudflare:test — both need the workerd runtime. D1 and the container DO are
// stubbed in test code, so no remote resources are touched.
//
// NOTE: the pool is configured with inline miniflare options, NOT the wrangler
// config path — wrangler.jsonc declares a Containers binding, and workerd
// Docker-builds that image at startup (the NLP stack alone is ~GBs). The
// workflow tests mock the container DO entirely, so the build is pure overhead
// and blows vitest's pool-startup timeout on cold CI runners. The image itself
// is still built and validated by `wrangler deploy` (predeploy stages .stage).
export default defineConfig({
  test: {
    include: ["test/**/*.test.ts"],
    // api.test.ts runs in workerd via vitest.api.config.ts (cloudflare:test
    // module does not resolve under the node pool).
    exclude: ["**/node_modules/**", "test/api.test.ts"],
    pool: cloudflarePool({
      miniflare: {
        compatibilityDate: "2026-01-15",
        compatibilityFlags: ["nodejs_compat"],
      },
    }),
  },
});

