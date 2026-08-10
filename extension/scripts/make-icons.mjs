/**
 * Generates the extension's PNG icons.
 *
 * Written by hand rather than pulled from an image library because the whole
 * job is four small solid-colour rasters, and adding a native image dependency
 * (and its build toolchain) to a project a doctor installs from source is a
 * poor trade for that. zlib is in Node already; PNG's structure is four chunks.
 *
 * The glyph is a dictation waveform: white bars on the accent blue.
 *
 * Run: node extension/scripts/make-icons.mjs
 */

import { deflateSync } from 'node:zlib'
import { writeFileSync, mkdirSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import { dirname, resolve } from 'node:path'

const here = dirname(fileURLToPath(import.meta.url))
const OUT_DIR = resolve(here, '../icons')

const BG = [26, 109, 204] // --accent
const FG = [255, 255, 255]

// Relative bar heights, as a fraction of the icon. Reads as speech rather than
// as a bar chart because the tallest bars sit off-centre.
const BARS = [0.34, 0.62, 0.92, 0.68, 0.44]

const crcTable = (() => {
  const table = new Int32Array(256)
  for (let n = 0; n < 256; n++) {
    let c = n
    for (let k = 0; k < 8; k++) c = c & 1 ? 0xedb88320 ^ (c >>> 1) : c >>> 1
    table[n] = c
  }
  return table
})()

function crc32(buf) {
  let c = -1
  for (let i = 0; i < buf.length; i++) c = crcTable[(c ^ buf[i]) & 0xff] ^ (c >>> 8)
  return (c ^ -1) >>> 0
}

function chunk(type, data) {
  const len = Buffer.alloc(4)
  len.writeUInt32BE(data.length)
  const body = Buffer.concat([Buffer.from(type, 'ascii'), data])
  const crc = Buffer.alloc(4)
  crc.writeUInt32BE(crc32(body))
  return Buffer.concat([len, body, crc])
}

function png(size) {
  // Raw RGBA scanlines, each prefixed with filter type 0.
  const stride = size * 4
  const raw = Buffer.alloc((stride + 1) * size)

  const barCount = BARS.length
  const unit = size / (barCount * 2 + 1) // bar and gap of equal width, plus margins
  const barW = Math.max(1, Math.round(unit))
  const radius = size * 0.18

  for (let y = 0; y < size; y++) {
    const rowStart = y * (stride + 1)
    raw[rowStart] = 0
    for (let x = 0; x < size; x++) {
      // Rounded corners: transparent outside the rounded square.
      const cx = Math.min(x, size - 1 - x)
      const cy = Math.min(y, size - 1 - y)
      let alpha = 255
      if (cx < radius && cy < radius) {
        const dx = radius - cx
        const dy = radius - cy
        if (Math.hypot(dx, dy) > radius) alpha = 0
      }

      let [r, g, b] = BG
      // Bars are centred vertically; index derives from the x position.
      const slot = Math.floor(x / unit)
      if (slot % 2 === 1) {
        const barIndex = (slot - 1) / 2
        if (barIndex < barCount && x % unit < barW) {
          const h = BARS[barIndex] * size
          if (y >= (size - h) / 2 && y <= (size + h) / 2) [r, g, b] = FG
        }
      }

      const p = rowStart + 1 + x * 4
      raw[p] = r
      raw[p + 1] = g
      raw[p + 2] = b
      raw[p + 3] = alpha
    }
  }

  const ihdr = Buffer.alloc(13)
  ihdr.writeUInt32BE(size, 0)
  ihdr.writeUInt32BE(size, 4)
  ihdr[8] = 8 // bit depth
  ihdr[9] = 6 // colour type: RGBA
  // 10-12: compression, filter, interlace — all zero

  return Buffer.concat([
    Buffer.from([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a]),
    chunk('IHDR', ihdr),
    chunk('IDAT', deflateSync(raw, { level: 9 })),
    chunk('IEND', Buffer.alloc(0)),
  ])
}

mkdirSync(OUT_DIR, { recursive: true })
for (const size of [16, 32, 48, 128]) {
  const file = resolve(OUT_DIR, `icon-${size}.png`)
  writeFileSync(file, png(size))
  console.log('wrote', file)
}
