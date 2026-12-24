import { defineConfig } from 'vite'
import vue from '@vitejs/plugin-vue'

// 将页面打包为一个文件，桌面窗口直接读取，无需启动本地 HTTP 服务。
export default defineConfig({
  define: { 'process.env.NODE_ENV': JSON.stringify('production') },
  plugins: [
    vue(),
    {
      name: 'desktop-page',
      enforce: 'post',
      generateBundle(_, bundle) {
        const js = Object.values(bundle).find((f) => f.type === 'chunk')
        const css = Object.values(bundle).find(
          (f) => f.type === 'asset' && f.fileName.endsWith('.css'),
        )
        if (!js || !css || css.type !== 'asset') throw new Error('缺少页面资源')
        this.emitFile({
          type: 'asset',
          fileName: 'index.html',
          source: `<!doctype html><html lang="zh-CN"><meta charset="UTF-8"><style>${css.source}</style><div id="app"></div><script>${js.code.replaceAll('</script', '<\\/script')}</script></html>`,
        })
      },
    },
  ],
  build: {
    lib: { entry: 'src/main.ts', formats: ['iife'], name: 'MusicAgent' },
  },
})
