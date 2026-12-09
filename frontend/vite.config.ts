import { defineConfig, loadEnv } from "vite";
import uni from "@dcloudio/vite-plugin-uni";

// H5 开发时把 /api 代理到后端，前端代码里不出现后端域名
export default defineConfig(({ mode }) => ({
  plugins: [uni()],
  build: {
    // 微信侧不再做 ES5 转换（manifest 的 mp-weixin.setting.es6=false），
    // 但它上传前的语法检查不认 ?? 和 ?.，所以在构建阶段降到 ES2019：
    // 这两个运算符被展开，async/await 保持原生（基础库 ≥2.20.2 支持）。
    target: process.env.UNI_PLATFORM === "mp-weixin" ? "es2019" : undefined,
  },
  server: {
    warmup: {
      clientFiles: ["./src/pages/*/index.vue"],
    },
    proxy: {
      "/api": {
        target: loadEnv(mode, process.cwd(), '').API_PROXY_TARGET || "http://127.0.0.1:8000",
        changeOrigin: true,
      },
    },
  },
}));
