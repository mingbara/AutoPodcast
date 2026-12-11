import hooks from "eslint-plugin-react-hooks";
import tseslint from "typescript-eslint";

export default tseslint.config(...tseslint.configs.recommended, {
  files: ["src/**/*.tsx"],
  rules: hooks.configs.recommended.rules,
  plugins: { "react-hooks": hooks },
});
