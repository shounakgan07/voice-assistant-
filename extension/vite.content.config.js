import { defineConfig } from 'vite'
import { resolve } from 'node:path'

/**
 * The content script, built separately and deliberately.
 *
 * Chrome injects content scripts as classic scripts, not modules: an `import`
 * statement in one is a syntax error at injection time, and the failure is
 * silent from the page's perspective. So this build is IIFE with inlined
 * dynamic imports and no shared chunks, producing one self-contained file.
 *
 * emptyOutDir is off because this runs after the main build and must not
 * delete its output.
 */
export default defineConfig({
  root: import.meta.dirname,
  publicDir: false,
  build: {
    outDir: 'dist',
    emptyOutDir: false,
    target: 'chrome116',
    lib: {
      entry: resolve(import.meta.dirname, 'src/content/insert.js'),
      formats: ['iife'],
      name: 'ClinicalDictationContent',
      fileName: () => 'content.js',
    },
    // A library build already disables code splitting, which is the property
    // that matters here: one file, no imports, injectable as a classic script.
    rollupOptions: {
      output: { extend: true },
    },
  },
})
