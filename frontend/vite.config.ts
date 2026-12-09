import { defineConfig, type Plugin } from 'vite'
import react from '@vitejs/plugin-react'
import electron from 'vite-plugin-electron'
import renderer from 'vite-plugin-electron-renderer'
import path from 'path'
import fs from 'fs'

// Helix exports PNG timelines, not Mol*'s optional MP4 extension. Its static
// encoder import evaluates bundled code on load, even when the extension is
// disabled at runtime. Omit just that extension and keep the renderer CSP.
function omitMolstarMp4(): Plugin {
  const entry = '/molstar/lib/apps/viewer/extensions.js'
  const mp4Import = /\bimport \{ Mp4Export \} from ['"][^'"]+\/mp4-export\/index\.js['"];?/
  const mp4Entry = /['"]mp4-export['"]:\s*PluginSpec\.Behavior\(Mp4Export\),/
  let matched = false
  return {
    name: 'helix-omit-unused-molstar-mp4',
    enforce: 'pre',
    transform(code, id) {
      if (!id.split('\\').join('/').endsWith(entry)) return
      if (!mp4Import.test(code) || !mp4Entry.test(code)) {
        this.error('Mol* Viewer extensions changed; review the MP4 exclusion before building.')
      }
      matched = true
      return { code: code.replace(mp4Import, '').replace(mp4Entry, ''), map: null }
    },
    buildEnd(error) {
      if (!error && !matched) this.error('Mol* Viewer extensions were not found for the MP4 exclusion.')
    },
  }
}

/* Copy static Electron assets (splash.html) to dist-electron */
function copyElectronAssets() {
  return {
    name: 'copy-electron-assets',
    closeBundle() {
      const src = path.resolve(__dirname, 'electron', 'splash.html')
      const destDir = path.resolve(__dirname, 'dist-electron')
      const dest = path.join(destDir, 'splash.html')
      if (fs.existsSync(src)) {
        fs.mkdirSync(destDir, { recursive: true })
        const manifest = JSON.parse(fs.readFileSync(path.resolve(__dirname, 'package.json'), 'utf8'))
        const version = manifest.version
        if (typeof version !== 'string' || !/^\d+\.\d+\.\d+(?:-[\w.-]+)?$/.test(version)) {
          throw new Error('Invalid Helix Core version in the Electron package manifest.')
        }
        const splash = fs.readFileSync(src, 'utf8')
        fs.writeFileSync(dest, splash.replace('__HELIX_SPLASH_VERSION__', `v${version}`))
      }
    },
  }
}

export default defineConfig({
  plugins: [
    omitMolstarMp4(),
    react(),
    electron([
      {
        entry: 'electron/main.ts',
        onstart(args) {
          args.startup()
        },
        vite: {
          build: {
            outDir: 'dist-electron',
            rollupOptions: {
              external: ['electron'],
            },
          },
        },
      },
      {
        entry: 'electron/preload.ts',
        onstart(args) {
          args.reload()
        },
        vite: {
          build: {
            outDir: 'dist-electron',
            rollupOptions: {
              external: ['electron'],
            },
          },
        },
      },
    ]),
    renderer(),
    copyElectronAssets(),
  ],
  resolve: {
    alias: {
      '@': path.resolve(__dirname, 'src'),
    },
  },
  optimizeDeps: {
    // Apply the same source transform in development instead of serving a
    // generated bundle with the optional encoder already inlined.
    exclude: ['molstar'],
  },
  build: {
    outDir: 'dist',
    emptyOutDir: true,
  },
})
