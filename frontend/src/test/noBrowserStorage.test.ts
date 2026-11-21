import { readdirSync, readFileSync, statSync } from "node:fs";
import { join } from "node:path";
import { describe, expect, it } from "vitest";

/**
 * Release leak check (M2 Batch 8.6): application code never persists anything in the browser and
 * never logs to the console, so no key, credential identifier or prompt can end up there. Tests may
 * mention these APIs (to assert they stay empty); application sources may not.
 */
const SOURCE = join(__dirname, "..");
const FORBIDDEN = [/\blocalStorage\b/, /\bsessionStorage\b/, /\bindexedDB\b/, /document\.cookie/, /\bconsole\.(log|info|debug|warn|error)\b/];

function sources(directory: string): string[] {
  return readdirSync(directory).flatMap((name) => {
    const path = join(directory, name);
    if (statSync(path).isDirectory()) return name === "test" ? [] : sources(path);
    return /\.(ts|tsx)$/.test(name) && !/\.test\.tsx?$/.test(name) && name !== "schema.d.ts" ? [path] : [];
  });
}

describe("frontend leak surfaces", () => {
  it("application code uses no browser storage, cookies or console output", () => {
    const files = sources(SOURCE);
    expect(files.length).toBeGreaterThan(10);
    const hits = files.flatMap((file) => {
      const text = readFileSync(file, "utf-8");
      return FORBIDDEN.filter((pattern) => pattern.test(text)).map((pattern) => `${file}: ${pattern}`);
    });
    expect(hits).toEqual([]);
  });
});
