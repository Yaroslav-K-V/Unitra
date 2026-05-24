// Load the plain-JS helpers from static/ui/flow-parsers.js without ES imports —
// the file is designed for concat into the SPA bundle, not module export.
// We read the source and evaluate it via `new Function`, returning the symbols
// we asked for.

import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import path from "node:path";

const here = path.dirname(fileURLToPath(import.meta.url));
const parsersPath = path.resolve(here, "../../static/ui/flow-parsers.js");
const src = readFileSync(parsersPath, "utf8");

const factory = new Function(src + "\nreturn { parseRunResult, mergeRunHistory };");
export const { parseRunResult, mergeRunHistory } = factory();
