import { defineConfig } from "vite";
export default defineConfig({
  server: {
    fs: {
      deny: [
        "**/.vault/**",
        "**/.venv/**",
        "**/.env",
        "**/.env.*",
        "**/*.db",
        "**/*.pem",
        "**/*.crt",
        "**/.git/**",
      ],
    },
    proxy: { "/api": "http://127.0.0.1:5080" },
  },
});
