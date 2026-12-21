// Minimal ZIP reader (for CoPOS .xlsx workbooks) and store-only ZIP writer.

const CRC_TABLE = (() => {
  const table = new Uint32Array(256);
  for (let n = 0; n < 256; n += 1) {
    let c = n;
    for (let k = 0; k < 8; k += 1) c = (c & 1) ? (0xedb88320 ^ (c >>> 1)) : (c >>> 1);
    table[n] = c >>> 0;
  }
  return table;
})();

export function crc32(bytes) {
  let crc = 0xffffffff;
  for (let i = 0; i < bytes.length; i += 1) crc = CRC_TABLE[(crc ^ bytes[i]) & 0xff] ^ (crc >>> 8);
  return (crc ^ 0xffffffff) >>> 0;
}

function decodeName(bytes, utf8 = true) {
  try { return new TextDecoder(utf8 ? "utf-8" : "latin1").decode(bytes); }
  catch (_) { return ""; }
}

export async function inflateRaw(bytes) {
  if (typeof DecompressionStream === "undefined") throw new Error("This browser cannot decompress .xlsx files (DecompressionStream unavailable).");
  const ds = new DecompressionStream("deflate-raw");
  const stream = new Blob([bytes]).stream().pipeThrough(ds);
  return new Uint8Array(await new Response(stream).arrayBuffer());
}

/**
 * Read entries from a ZIP/XLSX byte buffer into Map<name, Uint8Array>.
 * Optional wanted(name) filter decompresses only required entries (xlsx reader
 * uses this so unrelated large/bomb entries are never inflated). EOCD is
 * found by scanning backward from EOF, as ZIP readers must.
 */
export async function readZipEntries(input, wanted = null) {
  const bytes = input instanceof Uint8Array ? input : new Uint8Array(input);
  if (bytes.length < 22) throw new Error("Not a ZIP/XLSX workbook (file too small).");
  const view = new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength);
  const MAX_ENTRY_BYTES = 96 * 1024 * 1024;
  const MAX_TOTAL_BYTES = 160 * 1024 * 1024;
  let eocd = -1;
  for (let i = bytes.length - 22; i >= Math.max(0, bytes.length - 65557); i -= 1) {
    if (view.getUint32(i, true) !== 0x06054b50) continue;
    const commentLen = view.getUint16(i + 20, true);
    if (i + 22 + commentLen === bytes.length) { eocd = i; break; }
    if (eocd < 0) eocd = i;
  }
  if (eocd < 0) throw new Error("Not a ZIP/XLSX workbook (end-of-directory not found).");
  const count = view.getUint16(eocd + 10, true);
  let offset = view.getUint32(eocd + 16, true);
  if (offset + 4 > bytes.length) throw new Error("Corrupt ZIP central directory.");
  const entries = new Map();
  let totalBytes = 0;
  for (let n = 0; n < count; n += 1) {
    if (offset + 46 > bytes.length || view.getUint32(offset, true) !== 0x02014b50) throw new Error("Corrupt ZIP central directory.");
    const flags = view.getUint16(offset + 8, true);
    const method = view.getUint16(offset + 10, true);
    const compressedSize = view.getUint32(offset + 20, true);
    const uncompressedSize = view.getUint32(offset + 24, true);
    const nameLen = view.getUint16(offset + 28, true);
    const extraLen = view.getUint16(offset + 30, true);
    const commentLen = view.getUint16(offset + 32, true);
    const localOffset = view.getUint32(offset + 42, true);
    const name = decodeName(bytes.subarray(offset + 46, offset + 46 + nameLen), Boolean(flags & 0x0800));
    offset += 46 + nameLen + extraLen + commentLen;
    if (wanted && !wanted(name)) continue;
    if (uncompressedSize > MAX_ENTRY_BYTES || totalBytes + uncompressedSize > MAX_TOTAL_BYTES) {
      throw new Error("XLSX workbook is too large or appears to be a zip bomb.");
    }
    if (localOffset + 30 > bytes.length) throw new Error("Corrupt ZIP local header.");
    const dataStart = localOffset + 30 + view.getUint16(localOffset + 26, true) + view.getUint16(localOffset + 28, true);
    if (dataStart + compressedSize > bytes.length) throw new Error("Corrupt ZIP entry bounds.");
    let data = new Uint8Array();
    if (method === 0) {
      data = bytes.slice(dataStart, dataStart + compressedSize);
    } else if (method === 8) {
      data = await inflateRaw(bytes.slice(dataStart, dataStart + compressedSize));
    } else {
      throw new Error(`Unsupported ZIP compression method ${method} for ${name}.`);
    }
    if (data.length > MAX_ENTRY_BYTES || totalBytes + data.length > MAX_TOTAL_BYTES) {
      throw new Error("XLSX workbook is too large or appears to be a zip bomb.");
    }
    totalBytes += data.length;
    entries.set(name, data);
  }
  return entries;
}

/** Write a store-only ZIP (enough for generated CoPOS text files). */
export function makeZip(files) {
  const enc = new TextEncoder();
  const parts = [];
  const central = [];
  let offset = 0;
  const now = new Date();
  const dosTime = ((now.getHours() & 31) << 11) | ((now.getMinutes() & 63) << 5) | (Math.floor(now.getSeconds() / 2) & 31);
  const dosDate = (((now.getFullYear() - 1980) & 127) << 9) | (((now.getMonth() + 1) & 15) << 5) | (now.getDate() & 31);
  for (const f of files) {
    const nameBytes = enc.encode(String(f.name || "file.txt"));
    const data = typeof f.data === "string" ? enc.encode(f.data) : (f.data instanceof Uint8Array ? f.data : enc.encode(String(f.data ?? "")));
    const crc = crc32(data);
    const local = new Uint8Array(30 + nameBytes.length);
    const lv = new DataView(local.buffer);
    lv.setUint32(0, 0x04034b50, true); lv.setUint16(4, 20, true); lv.setUint16(6, 0x0800, true);
    lv.setUint16(8, 0, true); lv.setUint16(10, 0, true); lv.setUint16(12, dosTime, true); lv.setUint16(14, dosDate, true);
    lv.setUint32(16, crc, true); lv.setUint32(20, data.length, true); lv.setUint32(24, data.length, true);
    lv.setUint16(26, nameBytes.length, true); lv.setUint16(28, 0, true);
    local.set(nameBytes, 30);
    parts.push(local, data);
    const cent = new Uint8Array(46 + nameBytes.length);
    const cv = new DataView(cent.buffer);
    cv.setUint32(0, 0x02014b50, true); cv.setUint16(4, 20, true); cv.setUint16(6, 20, true);
    cv.setUint16(8, 0x0800, true); cv.setUint16(10, 0, true); cv.setUint16(12, dosTime, true); cv.setUint16(14, dosDate, true);
    cv.setUint32(16, crc, true); cv.setUint32(20, data.length, true); cv.setUint32(24, data.length, true);
    cv.setUint16(28, nameBytes.length, true); cv.setUint16(30, 0, true); cv.setUint16(32, 0, true);
    cv.setUint32(42, offset, true);
    cent.set(nameBytes, 46);
    central.push(cent);
    offset += local.length + data.length;
  }
  const centralSize = central.reduce((a, c) => a + c.length, 0);
  const eocd = new Uint8Array(22);
  const ev = new DataView(eocd.buffer);
  ev.setUint32(0, 0x06054b50, true); ev.setUint16(8, files.length, true); ev.setUint16(10, files.length, true);
  ev.setUint32(12, centralSize, true); ev.setUint32(16, offset, true);
  const total = offset + centralSize + 22;
  const out = new Uint8Array(total);
  let pos = 0;
  for (const p of [...parts, ...central, eocd]) { out.set(p, pos); pos += p.length; }
  return out;
}
