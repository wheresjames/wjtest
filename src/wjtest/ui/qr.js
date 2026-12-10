// QR codes, for a link another phone's camera can open: text in byte mode,
// error correction level M (or Q, or H - room for a logo over the middle),
// versions 1 to 10 (up to 213 bytes at M) - the smallest that fits. After the standard (ISO/IEC 18004), as Project
// Nayuki's QR Code generator lays it out.
//
//   const qr = qrCode('https://…');   // { size, dark(x, y) }, or null if too long
//   const qr = qrCode('https://…', 'H');   // 30% of it can be lost, not 15%
//
// The code's [size] modules square, without the quiet zone round it (four
// modules, light) - which whoever draws it adds.

// Each level, versions 1 to 10: error correction codewords per block, blocks,
// and its two format bits.
const LEVELS = {
    M: { ecc: [0, 10, 16, 26, 18, 24, 16, 18, 22, 22, 26], blocks: [0, 1, 1, 1, 2, 2, 4, 4, 4, 5, 5], format: 0 },
    Q: { ecc: [0, 13, 22, 18, 26, 18, 24, 18, 22, 20, 24], blocks: [0, 1, 1, 2, 2, 4, 4, 6, 6, 8, 8], format: 3 },
    H: { ecc: [0, 17, 28, 22, 16, 22, 28, 26, 26, 24, 28], blocks: [0, 1, 1, 2, 4, 4, 4, 5, 6, 8, 8], format: 2 },
};

/** Modules a version has for data and its error correction, in bits. */
function rawModules(ver) {
    let n = (16 * ver + 128) * ver + 64;
    if (ver >= 2) {
        const align = Math.floor(ver / 7) + 2;
        n -= (25 * align - 10) * align - 55;
        if (ver >= 7) n -= 36;
    }
    return n;
}
const dataCodewords = (ver, lv) => Math.floor(rawModules(ver) / 8) - lv.ecc[ver] * lv.blocks[ver];

// ---- Reed-Solomon over GF(256), x^8 + x^4 + x^3 + x^2 + 1 -------------------

function mul(x, y) {
    let z = 0;
    for (let i = 7; i >= 0; i--) {
        z = (z << 1) ^ ((z >>> 7) * 0x11d);
        z ^= ((y >>> i) & 1) * x;
    }
    return z;
}

function divisor(degree) {
    const r = new Array(degree).fill(0);
    r[degree - 1] = 1;
    let root = 1;
    for (let i = 0; i < degree; i++) {
        for (let j = 0; j < degree; j++) {
            r[j] = mul(r[j], root);
            if (j + 1 < degree) r[j] ^= r[j + 1];
        }
        root = mul(root, 0x02);
    }
    return r;
}

function remainder(data, div) {
    const r = new Array(div.length).fill(0);
    for (const b of data) {
        const factor = b ^ r.shift();
        r.push(0);
        for (let i = 0; i < div.length; i++) r[i] ^= mul(div[i], factor);
    }
    return r;
}

/** The data split into blocks, each with its error correction, interleaved. */
function withEcc(data, ver, lv) {
    const nBlocks = lv.blocks[ver], eccLen = lv.ecc[ver];
    const raw = Math.floor(rawModules(ver) / 8);
    const nShort = nBlocks - raw % nBlocks, shortLen = Math.floor(raw / nBlocks);
    const div = divisor(eccLen), blocks = [];
    for (let i = 0, k = 0; i < nBlocks; i++) {
        const dat = data.slice(k, k + shortLen - eccLen + (i < nShort ? 0 : 1));
        k += dat.length;
        const ecc = remainder(dat, div);
        if (i < nShort) dat.push(0);        // a gap, so the short blocks line up with the long
        blocks.push(dat.concat(ecc));
    }
    const out = [];
    for (let i = 0; i < blocks[0].length; i++) {
        blocks.forEach((b, j) => { if (i !== shortLen - eccLen || j >= nShort) out.push(b[i]); });
    }
    return out;
}

// ---- Laying it out ----------------------------------------------------------

const MASKS = [
    (x, y) => (x + y) % 2 === 0,
    (x, y) => y % 2 === 0,
    (x, y) => x % 3 === 0,
    (x, y) => (x + y) % 3 === 0,
    (x, y) => (Math.floor(x / 3) + Math.floor(y / 2)) % 2 === 0,
    (x, y) => x * y % 2 + x * y % 3 === 0,
    (x, y) => (x * y % 2 + x * y % 3) % 2 === 0,
    (x, y) => ((x + y) % 2 + x * y % 3) % 2 === 0,
];

const FINDER = [true, false, true, true, true, false, true];

class Grid {
    constructor(ver) {
        this.ver = ver;
        this.size = ver * 4 + 17;
        this.dark = Array.from({ length: this.size }, () => new Array(this.size).fill(false));
        this.fixed = Array.from({ length: this.size }, () => new Array(this.size).fill(false));
    }

    set(x, y, dark) { this.dark[y][x] = dark; this.fixed[y][x] = true; }

    /** Finders, timing, alignment, the dark module, and room for format and version. */
    patterns() {
        const n = this.size;
        for (let i = 0; i < n; i++) { this.set(6, i, i % 2 === 0); this.set(i, 6, i % 2 === 0); }
        for (const [cx, cy] of [[3, 3], [n - 4, 3], [3, n - 4]]) {
            for (let dy = -4; dy <= 4; dy++) {
                for (let dx = -4; dx <= 4; dx++) {
                    const x = cx + dx, y = cy + dy, d = Math.max(Math.abs(dx), Math.abs(dy));
                    if (x >= 0 && x < n && y >= 0 && y < n) this.set(x, y, d !== 2 && d !== 4);
                }
            }
        }
        if (this.ver >= 2) {
            const count = Math.floor(this.ver / 7) + 2;
            const step = Math.floor((this.ver * 8 + count * 3 + 5) / (count * 4 - 4)) * 2;
            const at = [6];
            for (let p = n - 7; at.length < count; p -= step) at.splice(1, 0, p);
            for (let i = 0; i < count; i++) {
                for (let j = 0; j < count; j++) {
                    if ((i === 0 && j === 0) || (i === 0 && j === count - 1) || (i === count - 1 && j === 0)) continue;
                    for (let dy = -2; dy <= 2; dy++) {
                        for (let dx = -2; dx <= 2; dx++) this.set(at[i] + dx, at[j] + dy, Math.max(Math.abs(dx), Math.abs(dy)) !== 1);
                    }
                }
            }
        }
        this.format(0);
        if (this.ver >= 7) {
            let rem = this.ver;
            for (let i = 0; i < 12; i++) rem = (rem << 1) ^ ((rem >>> 11) * 0x1f25);
            const bits = this.ver << 12 | rem;
            for (let i = 0; i < 18; i++) {
                const bit = ((bits >>> i) & 1) !== 0, a = n - 11 + i % 3, b = Math.floor(i / 3);
                this.set(a, b, bit);
                this.set(b, a, bit);
            }
        }
    }

    /** The format bits (level and mask), both copies. */
    format(mask, lv = LEVELS.M) {
        const n = this.size, data = lv.format << 3 | mask;
        let rem = data;
        for (let i = 0; i < 10; i++) rem = (rem << 1) ^ ((rem >>> 9) * 0x537);
        const bits = (data << 10 | rem) ^ 0x5412, bit = (i) => ((bits >>> i) & 1) !== 0;
        for (let i = 0; i <= 5; i++) this.set(8, i, bit(i));
        this.set(8, 7, bit(6));
        this.set(8, 8, bit(7));
        this.set(7, 8, bit(8));
        for (let i = 9; i < 15; i++) this.set(14 - i, 8, bit(i));
        for (let i = 0; i < 8; i++) this.set(n - 1 - i, 8, bit(i));
        for (let i = 8; i < 15; i++) this.set(8, n - 15 + i, bit(i));
        this.set(8, n - 8, true);
    }

    /** The codewords, zigzagging up and down in pairs of columns from the right. */
    codewords(data) {
        const n = this.size;
        let i = 0;
        for (let right = n - 1; right >= 1; right -= 2) {
            if (right === 6) right = 5;
            for (let v = 0; v < n; v++) {
                for (let j = 0; j < 2; j++) {
                    const x = right - j, up = ((right + 1) & 2) === 0, y = up ? n - 1 - v : v;
                    if (this.fixed[y][x] || i >= data.length * 8) continue;
                    this.dark[y][x] = ((data[i >>> 3] >>> (7 - (i & 7))) & 1) !== 0;
                    i++;
                }
            }
        }
    }

    mask(m) {
        const f = MASKS[m];
        for (let y = 0; y < this.size; y++) {
            for (let x = 0; x < this.size; x++) if (!this.fixed[y][x] && f(x, y)) this.dark[y][x] = !this.dark[y][x];
        }
    }

    /** How bad a mask looks to a reader: runs, blocks, finder look-alikes, and imbalance. */
    penalty() {
        const n = this.size, d = this.dark;
        let score = 0, darkCount = 0;
        const line = (get) => {
            let run = 1;
            for (let i = 1; i <= n; i++) {
                if (i < n && get(i) === get(i - 1)) { run++; continue; }
                if (run >= 5) score += run - 2;
                run = 1;
            }
            // A finder's 1:1:3:1:1, with four light on one side of it (off the edge is light).
            const at = (i) => i >= 0 && i < n && get(i);
            for (let i = 0; i + 7 <= n; i++) {
                if (!FINDER.every((dark, k) => at(i + k) === dark)) continue;
                if ([1, 2, 3, 4].every((k) => !at(i - k)) || [7, 8, 9, 10].every((k) => !at(i + k))) score += 40;
            }
        };
        for (let y = 0; y < n; y++) line((x) => d[y][x]);
        for (let x = 0; x < n; x++) line((y) => d[y][x]);
        for (let y = 0; y < n - 1; y++) {
            for (let x = 0; x < n - 1; x++) {
                const c = d[y][x];
                if (c === d[y][x + 1] && c === d[y + 1][x] && c === d[y + 1][x + 1]) score += 3;
            }
        }
        for (const row of d) for (const c of row) if (c) darkCount++;
        const total = n * n;
        score += Math.ceil(Math.abs(darkCount * 20 - total * 10) / total - 1) * 10;
        return score;
    }
}

/** The code for [text] at [level] (M, Q or H), or null if it's too long for version 10. */
export function qrCode(text, level = 'M') {
    const lv = LEVELS[level];
    const bytes = Array.from(new TextEncoder().encode(text));
    let ver = 1;
    for (; ver <= 10; ver++) if (4 + (ver < 10 ? 8 : 16) + bytes.length * 8 <= dataCodewords(ver, lv) * 8) break;
    if (ver > 10) return null;
    const capacity = dataCodewords(ver, lv) * 8;
    // Byte mode, the count, the bytes; a terminator; then padding.
    const bits = [];
    const push = (value, len) => { for (let i = len - 1; i >= 0; i--) bits.push((value >>> i) & 1); };
    push(0b0100, 4);
    push(bytes.length, ver < 10 ? 8 : 16);
    for (const b of bytes) push(b, 8);
    push(0, Math.min(4, capacity - bits.length));
    push(0, (8 - bits.length % 8) % 8);
    const data = [];
    for (let i = 0; i < bits.length; i += 8) data.push(bits.slice(i, i + 8).reduce((a, b) => a << 1 | b, 0));
    for (let pad = 0xec; data.length < capacity / 8; pad ^= 0xec ^ 0x11) data.push(pad);

    const words = withEcc(data, ver, lv);
    let best = null;
    for (let m = 0; m < 8; m++) {
        const g = new Grid(ver);
        g.patterns();
        g.codewords(words);
        g.mask(m);
        g.format(m, lv);
        const p = g.penalty();
        if (!best || p < best.p) best = { g, p };
    }
    const g = best.g;
    return { size: g.size, version: ver, dark: (x, y) => g.dark[y][x] };
}
