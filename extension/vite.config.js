import { defineConfig } from 'vite'
import { resolve } from 'node:path'

/**
 * Side panel + service worker.
 *
 * Both are ES modules — the panel because it is a normal document, the worker
 * because the manifest declares "type": "module" — so code splitting is safe
 * here. The content script is the exception and is built separately by
 * vite.content.config.js, since content scripts cannot be modules.
 *
 * Nothing is minified beyond the default: an unpacked extension is reviewed by
 * whoever installs it, and in a clinical tool that is worth more than a few
 * kilobytes.
 */
export default defineConfig({
  root: import.meta.dirname,
  publicDir: false,
  build: {
    outDir: 'dist',
    emptyOutDir: true,
    target: 'chrome116',
    // The transformers.js bundle is large and there is no point warning about
    // it on every build — it is the model runtime, and it is expected.
    chunkSizeWarningLimit: 4096,
    rollupOptions: {
      input: {
        sidepanel: resolve(import.meta.dirname, 'sidepanel.html'),
        background: resolve(import.meta.dirname, 'src/background/service-worker.js'),
      },
      output: {
        entryFileNames: '[name].js',
        chunkFileNames: 'chunks/[name]-[hash].js',
        // WASM is emitted unhashed into ort/, which is exactly where
        // setRuntimePaths() tells the ONNX runtime to look. The runtime builds
        // its own filenames by convention ("ort-wasm-simd-threaded.asyncify
        // .wasm") and cannot be told about a content hash, so hashing these
        // would make them unreachable — and the previous workaround, copying a
        // second unhashed set alongside, shipped the same 23 MB binary twice.
        assetFileNames: (info) =>
          info.names?.[0]?.endsWith('.wasm')
            ? 'ort/[name][extname]'
            : 'assets/[name]-[hash][extname]',
      },
    },
  },
})
