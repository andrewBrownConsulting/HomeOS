// Reads the photos out of the zip files Apple sends when you ask for a copy of iCloud Photos, without unpacking them first.
const MEDIA = /\.(heic|heif|jpe?g|png|gif|webp|avif|tiff?|dng|bmp|jp2|mov|mp4|m4v|avi|3gp|mpg|mpeg)$/i;

async function unzip(zip, where) {
  const bytes = async (from, size) => new DataView(await zip.slice(from, from + size).arrayBuffer());
  const big = (v, at) => Number(v.getBigUint64(at, true));
  const tailAt = Math.max(0, zip.size - 65557), tail = await bytes(tailAt, 65557);
  let e = tail.byteLength - 22;
  while (e >= 0 && tail.getUint32(e, true) !== 0x06054b50) e--;
  if (e < 0) throw new Error(`${where} isn't a complete zip file. Try downloading it again.`);
  let size = tail.getUint32(e + 12, true), start = tail.getUint32(e + 16, true);
  if (e >= 20 && tail.getUint32(e - 20, true) === 0x07064b50) {   // over 4 GB
    const end = await bytes(big(tail, e - 12), 56);
    size = big(end, 40); start = big(end, 48);
  }
  const list = await bytes(start, size), found = [];
  for (let p = 0; p + 46 <= list.byteLength && list.getUint32(p, true) === 0x02014b50;) {
    const method = list.getUint16(p + 10, true), day = list.getUint16(p + 14, true), clock = list.getUint16(p + 12, true);
    let packed = list.getUint32(p + 20, true), full = list.getUint32(p + 24, true), at = list.getUint32(p + 42, true);
    const nameSize = list.getUint16(p + 28, true), extra = list.getUint16(p + 30, true), comment = list.getUint16(p + 32, true);
    const path = new TextDecoder().decode(new Uint8Array(list.buffer, p + 46, nameSize));
    for (let x = p + 46 + nameSize, stop = x + extra; x + 4 <= stop; x += 4 + list.getUint16(x + 2, true)) {
      if (list.getUint16(x, true) !== 1) continue;
      let v = x + 4;
      if (full === 0xffffffff) { full = big(list, v); v += 8; }
      if (packed === 0xffffffff) { packed = big(list, v); v += 8; }
      if (at === 0xffffffff) at = big(list, v);
    }
    p += 46 + nameSize + extra + comment;
    if (path.endsWith("/")) continue;
    found.push({
      path: `${where}/${path}`, size: full, time: new Date(1980 + (day >> 9), (day >> 5 & 15) - 1, day & 31, clock >> 11, clock >> 5 & 63, (clock & 31) * 2).getTime(),
      open: async () => {
        const head = await bytes(at, 30), from = at + 30 + head.getUint16(26, true) + head.getUint16(28, true), data = zip.slice(from, from + packed);
        if (method === 0) return data;
        if (method !== 8) throw new Error("Packed in a way this page can't read");
        return new Response(data.stream().pipeThrough(new DecompressionStream("deflate-raw"))).blob();
      },
    });
  }
  return found;
}

function csv(text) {
  const rows = [[]];
  for (const [, quoted, plain, end] of text.replace(/^\uFEFF/, "").matchAll(/(?:"((?:[^"]|"")*)"|([^,\r\n]*))(,|\r?\n|$)/g)) {
    rows.at(-1).push(quoted === undefined ? plain : quoted.replaceAll('""', '"'));
    if (end === "") break;
    if (end !== ",") rows.push([]);
  }
  const names = rows.shift() || [];
  return rows.filter(r => r.length > 1).map(r => Object.fromEntries(names.map((n, i) => [n.trim(), r[i] || ""])));
}

function appleDate(text) {   // "Sunday July 5,2020 3:32 PM GMT"
  const m = /([A-Z][a-z]+) (\d{1,2}), ?(\d{4}) (\d{1,2}):(\d\d)\s([AP]M) GMT/.exec(text);
  return (m && Date.parse(`${m[1]} ${m[2]}, ${m[3]} ${m[4]}:${m[5]} ${m[6]} GMT`)) || null;
}

// Zip files or an unzipped folder in; photos ready for upload() out, with Apple's dates and without what was in its bin.
async function fromApple(files) {
  let all = [];
  for (const f of files) {
    if (/\.zip$/i.test(f.name)) all.push(...await unzip(f, f.name));
    else all.push({ path: f.webkitRelativePath || f.name, size: f.size, time: f.lastModified, open: async () => f });
  }
  for (const inner of all.filter(f => /\.zip$/i.test(f.path))) all.push(...await unzip(await inner.open(), inner.path));
  all = all.filter(f => !/(^|\/)(\.|__MACOSX)/.test(f.path));
  const folder = f => f.path.slice(0, f.path.lastIndexOf("/") + 1), details = new Map();
  for (const f of all.filter(f => /photo details[^/]*\.csv$/i.test(f.path)))
    for (const row of csv(await (await f.open()).text())) details.set(folder(f) + row.imgName, row);
  return all.filter(f => MEDIA.test(f.path) && !/^(yes|true)$/i.test(details.get(f.path)?.deleted || "")).map(f => ({
    name: f.path.split("/").pop(), size: f.size, open: f.open, lastModified: appleDate(details.get(f.path)?.originalCreationDate || "") || f.time,
  }));
}
