// Flat ESLint config (ESLint v9+)
import js from "@eslint/js";
import reactPlugin from "eslint-plugin-react";

export default [
  js.configs.recommended,
  {
    plugins: { react: reactPlugin },
    languageOptions: {
      ecmaVersion: 2022,
      sourceType: "module",
      globals: {
        window: "readonly",
        document: "readonly",
        console: "readonly",
        fetch: "readonly",
        setTimeout: "readonly",
        clearTimeout: "readonly",
        setInterval: "readonly",
        clearInterval: "readonly",
        Promise: "readonly",
        JSON: "readonly",
        URL: "readonly",
        FormData: "readonly",
        AbortController: "readonly",
        EventSource: "readonly",
      },
      parserOptions: {
        ecmaFeatures: { jsx: true },
      },
    },
    settings: {
      react: { version: "18" },
    },
    rules: {
      // Errors
      "no-unused-vars": ["error", { varsIgnorePattern: "^_", argsIgnorePattern: "^_" }],
      "no-undef": "error",
      // Warnings — non-blocking but visible in PR annotations
      "react/jsx-no-duplicate-props": "warn",
      "react/jsx-key": "warn",
      "react/no-unknown-property": "warn",
    },
  },
  {
    // Test files are Node ESM — allow node globals
    files: ["tests/spa/**/*.mjs", "tests/spa/**/*.js"],
    languageOptions: {
      globals: {
        process: "readonly",
      },
    },
  },
  {
    // Build scripts are Node
    files: ["static/ui/build.mjs"],
    languageOptions: {
      globals: {
        process: "readonly",
      },
    },
  },
  {
    ignores: ["static/ui/dist/**", "node_modules/**"],
  },
];
