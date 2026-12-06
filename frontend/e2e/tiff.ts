// A TIFF made by hand for the end-to-end tests of big TIFFs (DESIGN.md §49): uncompressed, chunky RGB, 16 bits for each of red, green and blue, little-endian, one strip, with pixels in which no two
// neighbours are alike (so a changed pixel anywhere is found). It is the kind of file a raw converter exports and the studio keeps as it is; Pillow and the browser cannot make or read one.

/** The bytes of the TIFF: the header (8 bytes), the pixels (width x height x 6 bytes, from byte 8), then the tags' values and the directory. */
export function tiff16(width: number, height: number, seed = 1): Buffer {
  const pixels = Buffer.alloc(width * height * 6);
  let state = seed >>> 0;
  for (let i = 0; i < pixels.length; i += 2) {
    state = (Math.imul(state, 1664525) + 1013904223) >>> 0; // a small linear congruential generator: the same file every run
    pixels.writeUInt16LE(state >>> 16, i);
  }
  const bits = Buffer.alloc(6);
  [16, 16, 16].forEach((value, i) => bits.writeUInt16LE(value, i * 2));
  const bitsAt = 8 + pixels.length;
  const directoryAt = bitsAt + bits.length;
  const SHORT = 3, LONG = 4;
  const entries: Array<[number, number, number, number]> = [ // tag, type, count, value (or the place of the values)
    [256, LONG, 1, width], [257, LONG, 1, height], [258, SHORT, 3, bitsAt], [259, SHORT, 1, 1], [262, SHORT, 1, 2], [273, LONG, 1, 8], [274, SHORT, 1, 1],
    [277, SHORT, 1, 3], [278, LONG, 1, height], [279, LONG, 1, pixels.length], [284, SHORT, 1, 1],
  ];
  const directory = Buffer.alloc(2 + entries.length * 12 + 4);
  directory.writeUInt16LE(entries.length, 0);
  entries.forEach(([tag, type, count, value], i) => {
    const at = 2 + i * 12;
    directory.writeUInt16LE(tag, at);
    directory.writeUInt16LE(type, at + 2);
    directory.writeUInt32LE(count, at + 4);
    if (type === SHORT && count === 1) directory.writeUInt16LE(value, at + 8);
    else directory.writeUInt32LE(value, at + 8);
  });
  const header = Buffer.from([0x49, 0x49, 0x2a, 0x00, 0, 0, 0, 0]);
  header.writeUInt32LE(directoryAt, 4);
  return Buffer.concat([header, pixels, bits, directory]);
}

/** The pixels of a file made by `tiff16`: 16-bit numbers, three for each pixel, row by row. */
export function pixelsOf(file: Buffer, width: number, height: number): Uint16Array {
  const out = new Uint16Array(width * height * 3);
  for (let i = 0; i < out.length; i++) out[i] = file.readUInt16LE(8 + i * 2);
  return out;
}
