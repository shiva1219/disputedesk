import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

// The API's CORS rule allows this exact address, so fail if the port is taken.
export default defineConfig({
  plugins: [react()],
  server: { port: 5173, strictPort: true },
});
