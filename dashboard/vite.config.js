import { defineConfig } from "vite"
import react from "@vitejs/plugin-react"
import tailwindcss from '@tailwindcss/vite'


export default defineConfig({
  plugins: [react() , tailwindcss(),],
  server: {
    port: 5173, // Kept your default port
    proxy: {
      // Directs frontend /api calls to your Python backend
      "/api": { 
        target: "http://localhost:8000", 
        changeOrigin: true, 
        rewrite: (path) => path.replace(/^\/api/, "") 
      },
      // Handles real-time AI updates
      "/ws": { 
        target: "ws://localhost:8000", 
        ws: true 
      },
    },
  },
  build: {
    outDir: "dist",
    emptyOutDir: true,
  },
})