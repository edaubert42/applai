import js from "@eslint/js";
import react from "eslint-plugin-react";
import reactHooks from "eslint-plugin-react-hooks";
import globals from "globals";
import tseslint from "typescript-eslint";

export default tseslint.config(
  { ignores: ["**/dist"] },
  js.configs.recommended,
  tseslint.configs.recommended,
  reactHooks.configs.flat.recommended,
  {
    // Deprecated in ESLint 9 and gone in 11: that upgrade moves them to @stylistic.
    rules: {
      "key-spacing": "error",
      "comma-spacing": "error",
      "object-curly-spacing": ["error", "always"],
    },
  },
  {
    files: ["extension/**/*.js"],
    languageOptions: { globals: { ...globals.browser, ...globals.webextensions } },
  },
  {
    files: ["extension/**/*.test.js"],
    languageOptions: { globals: globals.node },
  },
  {
    files: ["**/*.{ts,tsx}"],
    languageOptions: { globals: globals.browser },
    plugins: { react },
    rules: {
      // UI strings live in src/locales: a literal in JSX fails the lint.
      "react/jsx-no-literals": ["error", { noStrings: true, ignoreProps: true }],
    },
  },
);
