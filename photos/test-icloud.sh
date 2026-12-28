#!/bin/sh
# Checks the page can read Apple's zip files, using made-up ones. Needs node and python3; touches nothing else.
cd "$(dirname "$0")" || exit 1
T=${KEEP:-$(mktemp -d)}; [ -n "$KEEP" ] || trap 'rm -r "$T"' EXIT
python3 - "$T" <<'P'
import io, struct, sys, zipfile, zlib
def png(seed, w=600, h=400):
    rows = b"".join(b"\0" + bytes(v for x in range(w) for v in ((x + seed) % 256, y % 256, seed % 256)) for y in range(h))
    c = lambda t, d: struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d))
    return b"\x89PNG\r\n\x1a\n" + c(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0)) + c(b"IDAT", zlib.compress(rows)) + c(b"IEND", b"")
CSV = """imgName,fileChecksum,favorite,hidden,deleted,originalCreationDate,viewCount,importDate
beach.png,a1,no,no,no,"Sunday July 5,2020 3:32 PM GMT",4,"Monday July 6,2020 1:00 AM GMT"
"say ""hi"", you.png",a2,yes,no,no,"Friday January 1,2021 12:05 AM GMT",0,"x"
binned.png,a3,no,no,yes,"Friday January 1,2021 12:05 AM GMT",0,"x"
"""
def fill(target, seed):
    with zipfile.ZipFile(target, "w") as z:
        add = lambda name, data, how=zipfile.ZIP_DEFLATED: z.writestr(zipfile.ZipInfo("Photos/" + name, (2026, 1, 2, 3, 4, 6)), data, how)
        add("beach.png", png(seed)); add('say "hi", you.png', png(seed + 1), zipfile.ZIP_STORED); add("binned.png", png(seed + 2))
        add("été.png", png(seed + 3)); add("beach.AAE", b"edits"); add("Photo Details.csv", CSV.encode()); z.writestr("__MACOSX/Photos/._beach.png", b"junk")
fill(sys.argv[1] + "/iCloud Photos Part 1 of 2.zip", 10)
zipfile.ZIP64_LIMIT = 100   # the layout used for zips over 4 GB
fill(sys.argv[1] + "/big.zip", 60)
inner = io.BytesIO(); fill(inner, 110)
with zipfile.ZipFile(sys.argv[1] + "/outer.zip", "w") as z: z.writestr("iCloud Photos Part 2 of 2.zip", inner.getvalue())
open(sys.argv[1] + "/broken.zip", "wb").write(open(sys.argv[1] + "/big.zip", "rb").read()[:5000])
P
cat icloud.js - > "$T/check.js" <<'J'
const fs = require("fs"), dir = process.argv[2] + "/";
let bad = 0; const ok = (what, got, want) => { if (got === want) console.log("PASS", what); else { bad = 1; console.log(`FAIL ${what}: got ${got}, want ${want}`); } };
const file = n => new File([fs.readFileSync(dir + n)], n);
(async () => {
  for (const n of ["iCloud Photos Part 1 of 2.zip", "big.zip", "outer.zip"]) {
    const got = await fromApple([file(n)]);
    ok(`${n}: the right photos`, got.map(f => f.name).join("|"), 'beach.png|say "hi", you.png|été.png');
    ok(`${n}: Apple's dates`, got.slice(0, 2).map(f => new Date(f.lastModified).toISOString().slice(0, 16)).join(" "), "2020-07-05T15:32 2021-01-01T00:05");
    const data = await Promise.all(got.map(async f => { const b = Buffer.from(await (await f.open()).arrayBuffer()); return b.length === f.size && require("zlib").crc32(b.subarray(12, 29)) === b.readUInt32BE(29) && b.subarray(-8, -4).toString() === "IEND"; }));
    ok(`${n}: photos come out whole`, data.join(), "true,true,true");
  }
  ok("a broken zip says so", await fromApple([file("broken.zip")]).catch(e => e.message), "broken.zip isn't a complete zip file. Try downloading it again.");
  process.exit(bad);
})();
J
node "$T/check.js" "$T"
