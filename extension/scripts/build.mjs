/**
 * Builds the unpacked extension into extension/dist.
 *
 * Four steps, in order, because each depends on the last:
 *
 *   1. Compile the vocabulary from server/vocab/data.
 *   2. Build the side panel and service worker (ES modules, code split).
 *   3. Build the content script (IIFE, separate config — see that file).
 *   4. Copy the static files Vite does not own: the manifest, the audio
 *      worklet, the icons, and the ONNX runtime WASM binaries.
 *
 * Step 4 is why publicDir is off in both Vite configs. The WASM binaries have
 * to land at a path the runtime is told about at load time, and letting two
 * builds each manage a public directory would mean the second one deleting the
 * first one's copy.
 *
 * Run: npm run build:ext
 */

import { execFileSync } from 'node:child_process'
import { cpSync, mkdirSync, existsSync, readdirSync, statSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import { dirname, resolve, join } from 'node:path'

const here = dirname(fileURLToPath(import.meta.url))
const EXT = resolve(here, '..')
const ROOT = resolve(EXT, '..')
const DIST = resolve(EXT, 'dist')

// Vite is invoked through its own JS entry rather than the `npx`/`vite` shim,
// so no shell is involved. Spawning through a shell on Windows both triggers a
// Node deprecation warning and makes argument quoting the caller's problem.
const VITE_BIN = resolve(ROOT, 'node_modules/vite/bin/vite.js')

const run = (args, cwd) => {
  console.log(`\n> node ${args.map((a) => a.replace(ROOT, '.')).join(' ')}`)
  execFileSync(process.execPath, args, { cwd, stdio: 'inherit' })
}

// -- 1. vocabulary ---------------------------------------------------------

run([resolve(here, 'build-vocab.mjs')], EXT)

// Icons are generated only if missing. They are committed, so a normal build
// does not need to redo them, but a fresh clone that skipped them still works.
if (!existsSync(resolve(EXT, 'icons/icon-128.png'))) {
  run([resolve(here, 'make-icons.mjs')], EXT)
}

// -- 2 & 3. bundles --------------------------------------------------------

run([VITE_BIN, 'build', '--config', 'vite.config.js'], EXT)
run([VITE_BIN, 'build', '--config', 'vite.content.config.js'], EXT)

// -- 4. static files -------------------------------------------------------

console.log('\n> copying static files')

cpSync(resolve(EXT, 'manifest.json'), resolve(DIST, 'manifest.json'))
cpSync(resolve(EXT, 'icons'), resolve(DIST, 'icons'), { recursive: true })

// The AudioWorklet is shared verbatim with the web app. Copied rather than
// duplicated so a fix to the capture path reaches both.
cpSync(resolve(ROOT, 'public/pcm-worklet.js'), resolve(DIST, 'pcm-worklet.js'))

/**
 * ONNX runtime binaries.
 *
 * transformers.js imports `onnxruntime-web/webgpu`, and that bundle requests
 * exactly one binary — ort-wasm-simd-threaded.asyncify.wasm — for both the
 * WebGPU and the CPU path. Vite already emits it (unhashed, into ort/, see
 * vite.config.js), so the only thing left to copy is its loader.
 *
 * Manifest V3 forbids fetching these from a CDN, which is what transformers.js
 * does by default: it points wasmPaths at jsDelivr. setRuntimePaths() in
 * asr.js overrides that to this directory, and the assertion below is what
 * catches it if a dependency bump ever changes which binary is wanted — the
 * failure mode otherwise is a CSP error at first dictation, on the doctor's
 * machine rather than here.
 */
const ORT_SRC = resolve(ROOT, 'node_modules/onnxruntime-web/dist')
const ORT_DEST = resolve(DIST, 'ort')
mkdirSync(ORT_DEST, { recursive: true })

cpSync(
  join(ORT_SRC, 'ort-wasm-simd-threaded.asyncify.mjs'),
  join(ORT_DEST, 'ort-wasm-simd-threaded.asyncify.mjs'),
)

const emittedWasm = readdirSync(ORT_DEST).filter((f) => f.endsWith('.wasm'))
if (emittedWasm.length === 0) {
  throw new Error(
    'no .wasm landed in dist/ort — the ONNX runtime will fall back to its CDN ' +
      'default and be blocked by the MV3 content security policy. Check the ' +
      'assetFileNames rule in vite.config.js.',
  )
}
console.log(`  onnx runtime: ${emittedWasm.join(', ')}`)

// -- report ----------------------------------------------------------------

function totalSize(dir) {
  let bytes = 0
  for (const entry of readdirSync(dir, { withFileTypes: true })) {
    const p = join(dir, entry.name)
    bytes += entry.isDirectory() ? totalSize(p) : statSync(p).size
  }
  return bytes
}

console.log(`\nextension built -> ${DIST}`)
console.log(`  package size: ${(totalSize(DIST) / 1048576).toFixed(1)} MB`)
console.log('\nLoad it: chrome://extensions -> Developer mode -> Load unpacked -> select the dist folder')
