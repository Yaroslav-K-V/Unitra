// Flat ESLint config (ESLint v9+)
//
// NOTE: The SPA source files (static/ui/*.jsx and most *.js) are NOT ES modules
// — they are concatenated into a single bundle by static/ui/build.mjs using
// esbuild's transform API.  Linting them in isolation produces false positives
// for every cross-file symbol reference.  We therefore only lint:
//   1. static/ui/flow-parsers.js  — designed as a self-contained module
//   2. static/ui/build.mjs        — real Node ESM build script
//   3. tests/spa/**/*.mjs          — real Node ESM test files
//
// Build-time correctness for the JSX bundle is verified by the separate
// "UI / Build check (esbuild)" job (npm run build:ui).

import js from "@eslint/js";

export default [
  js.configs.recommended,

  // ── flow-parsers.js: loaded via new Function() eval — functions are
  //    returned by the factory wrapper, so ESLint can't see they're "used".
  {
    files: ["static/ui/flow-parsers.js"],
    languageOptions: {
      ecmaVersion: 2022,
      sourceType: "script",   // not a module — no import/export
    },
    rules: {
      "no-unused-vars": "off",   // exported via new Function() return value
      "no-undef": "error",
    },
  },

  // ── build.mjs and test files: real Node ESM
  {
    files: ["static/ui/build.mjs", "tests/spa/**/*.mjs", "tests/spa/**/*.js"],
    languageOptions: {
      ecmaVersion: 2022,
      sourceType: "module",
      globals: {
        process: "readonly",
        console: "readonly",
        Promise: "readonly",
        URL: "readonly",
        JSON: "readonly",
      },
    },
    rules: {
      "no-unused-vars": ["error", { varsIgnorePattern: "^_", argsIgnorePattern: "^_" }],
      "no-undef": "error",
    },
  },

  { ignores: ["static/ui/dist/**", "node_modules/**", "static/ui/**/*.jsx"] },
];
