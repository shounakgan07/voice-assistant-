import { existsSync, readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import { dirname, resolve } from 'node:path'
import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'

const here = dirname(fileURLToPath(import.meta.url))
const certDir = resolve(here, 'server/certs')
const certFile = resolve(certDir, 'dev-cert.pem')
const keyFile = resolve(certDir, 'dev-key.pem')

// TLS is enabled automatically when the certificate exists.
//
// This is not a preference. Browsers expose getUserMedia only in a secure
// context, and localhost is the sole plain-HTTP origin that qualifies. Serving
// the app to any other device therefore requires https, or the page loads
// normally and the microphone silently refuses with no useful error.
//
// Generate the certificate with: python server/make_cert.py
const https =
  existsSync(certFile) && existsSync(keyFile)
    ? { cert: readFileSync(certFile), key: readFileSync(keyFile) }
    : undefined

if (!https) {
  console.warn(
    '\n  No TLS certificate found — serving over http.\n' +
      '  The microphone will only work at localhost.\n' +
      '  For access from other devices: python server/make_cert.py\n',
  )
}

export default defineConfig({
  plugins: [react()],
  server: {
    // Bind every interface so the app is reachable from other devices.
    host: true,
    port: 5173,
    https,
  },
})
