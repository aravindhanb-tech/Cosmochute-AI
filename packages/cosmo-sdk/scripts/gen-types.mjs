// Generates src/generated/ui_blocks.ts from schemas/ui_blocks.schema.json (exported from the backend's Pydantic models).
//   node scripts/gen-types.mjs           write the file
//   node scripts/gen-types.mjs --check   fail if the committed file differs from what the schema generates
import { readFile, writeFile } from "node:fs/promises";
import { fileURLToPath } from "node:url";
import path from "node:path";
import { compile } from "json-schema-to-typescript";

const here = path.dirname(fileURLToPath(import.meta.url));
const schemaPath = path.resolve(here, "../../../schemas/ui_blocks.schema.json");
const outPath = path.resolve(here, "../src/generated/ui_blocks.ts");

const schema = JSON.parse(await readFile(schemaPath, "utf8"));
// every $def becomes a named, exported type (not only those reachable from the root)
const root = { ...schema, title: "CosmoProtocol" };
const body = await compile(root, "CosmoProtocol", {
  bannerComment: "",
  additionalProperties: false,
  unreachableDefinitions: true,
  strictIndexSignatures: true,
  style: { singleQuote: false, semi: true, printWidth: 120 },
});
const banner =
  "/* Generated from schemas/ui_blocks.schema.json by scripts/gen-types.mjs. Do not edit by hand:\n" +
  " * change backend/aios/protocol/ui_blocks.py, run `python -m backend.aios.protocol.ui_blocks`, then `npm run gen`. */\n\n";
const out = banner + body.replace(/\r\n/g, "\n");

if (process.argv.includes("--check")) {
  let current = "";
  try {
    current = (await readFile(outPath, "utf8")).replace(/\r\n/g, "\n");
  } catch {}
  if (current !== out) {
    console.error("src/generated/ui_blocks.ts is out of date with schemas/ui_blocks.schema.json. Run: npm run gen");
    process.exit(1);
  }
  console.log("generated types match schemas/ui_blocks.schema.json");
} else {
  await writeFile(outPath, out, "utf8");
  console.log(`wrote ${path.relative(process.cwd(), outPath)}`);
}
