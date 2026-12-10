// A QR code (qr.js) drawn to look like wjtest's: soft rounded modules shaded
// across in two dark blues, softened finder eyes with wjtest-blue middles, a
// light tile with rounded corners and a shadow, and wjtest's mark (a checked window)
// in the middle.
//
//   const art = qrArt(qrCode(url, 'H'), 424);   // { canvas, margin }
//   const art = qrArt(qrCode(url), 424, { plain: true });
//
// Plain is for when the styled one won't scan: square modules, the standard
// eyes, no mark, one dark colour - so level M will do, and it's fewer,
// bigger modules. It keeps what doesn't change how it reads: the tile.
//
// The mark covers the modules under it, so make the code at level H: it
// reads with up to 30% lost, and the mark is about 6%. Dark on light, as
// a camera app expects; the colours are dark enough to read as dark.
//
// [size] pixels square is the tile, quiet zone and all - a whole number
// of pixels a module, for sharp edges. The canvas is [margin] bigger on
// each side, for the shadow.

const DEFAULTS = {
    light: '#f3f7fd',               // the tile
    dark: ['#0b1730', '#16366e'],   // the modules, top left to bottom right
    eye: '#0b1730',                 // the finder eyes' rings
    pupil: '#2f6fd0',               // and their middles: wjtest's blue
};

/** A rounded rectangle on [ctx]'s path, its corners [r]. */
function rounded(ctx, x, y, w, h, r) {
    r = Math.min(r, w / 2, h / 2);
    ctx.moveTo(x + r, y);
    ctx.arcTo(x + w, y, x + w, y + h, r);
    ctx.arcTo(x + w, y + h, x, y + h, r);
    ctx.arcTo(x, y + h, x, y, r);
    ctx.arcTo(x, y, x + w, y, r);
    ctx.closePath();
}

/** The modules the mark clears, each way: an odd number, about a quarter of the code. */
export function qrLogoModules(qr) {
    return Math.max(5, Math.round(qr.size * 0.24 / 2) * 2 + 1);
}

/** wjtest's mark, as its page header draws it (a blue rounded square, a white window with a tick in it), [size] square at [x, y]. */
function drawMark(ctx, x, y, size) {
    ctx.save();
    ctx.translate(x, y);
    ctx.scale(size / 32, size / 32);
    // A light rim, so the mark sits apart from the modules round it.
    ctx.beginPath();
    rounded(ctx, -1.5, -1.5, 35, 35, 8.5);
    ctx.fillStyle = DEFAULTS.light;
    ctx.fill();
    ctx.beginPath();
    rounded(ctx, 0, 0, 32, 32, 7.5);
    const g = ctx.createLinearGradient(0, 0, 32, 32);
    g.addColorStop(0, '#3a7bd5');
    g.addColorStop(1, '#2559a8');
    ctx.fillStyle = g;
    ctx.fill();
    // The window and tick, drawn on the header's 64-unit grid (its tile is 4..60).
    ctx.scale(32 / 56, 32 / 56);
    ctx.translate(-4, -4);
    ctx.strokeStyle = '#ffffff';
    ctx.lineCap = ctx.lineJoin = 'round';
    ctx.lineWidth = 4;
    ctx.stroke(new Path2D('M18 16h28a5 5 0 0 1 5 5v22a5 5 0 0 1-5 5H18a5 5 0 0 1-5-5V21a5 5 0 0 1 5-5zM13 25h38'));
    ctx.lineWidth = 5;
    ctx.stroke(new Path2D('M23 36.5l6 5.5 12-12'));
    ctx.restore();
}

/** [qr] drawn [size] pixels square, on a canvas [margin] bigger each side. */
export function qrArt(qr, size, { plain = false, ...colors } = {}) {
    const c = { ...DEFAULTS, ...colors };
    const n = qr.size, cell = size / (n + 8);
    const margin = Math.ceil(cell * 2.5);
    const canvas = document.createElement('canvas');
    canvas.width = canvas.height = size + margin * 2;
    const ctx = canvas.getContext('2d');
    ctx.translate(margin, margin);

    // The tile, and its shadow.
    ctx.save();
    ctx.shadowColor = 'rgba(0, 0, 0, 0.45)';
    ctx.shadowBlur = cell * 1.6;
    ctx.shadowOffsetY = cell * 0.5;
    ctx.beginPath();
    rounded(ctx, 0, 0, size, size, cell * 2);
    ctx.fillStyle = c.light;
    ctx.fill();
    ctx.restore();

    // The code's top left; and what the eyes and the mark leave out.
    const o = cell * 4;
    const clear = plain ? 0 : qrLogoModules(qr), lo = (n - clear) / 2, hi = lo + clear;
    const eye = (col, row) => (col < 7 || col >= n - 7) && row < 7 || col < 7 && row >= n - 7;
    const under = (col, row) => col >= lo && col < hi && row >= lo && row < hi;

    // The modules, shaded corner to corner.
    const shade = ctx.createLinearGradient(o, o, o + n * cell, o + n * cell);
    shade.addColorStop(0, c.dark[0]);
    shade.addColorStop(1, c.dark[1]);
    ctx.beginPath();
    const inset = plain ? 0 : cell * 0.06, side = cell - inset * 2, round = plain ? 0 : cell * 0.38;
    for (let row = 0; row < n; row++) {
        for (let col = 0; col < n; col++) {
            if (!qr.dark(col, row) || eye(col, row) || under(col, row)) continue;
            rounded(ctx, o + col * cell + inset, o + row * cell + inset, side, side, round);
        }
    }
    ctx.fillStyle = plain ? c.dark[0] : shade;
    ctx.fill();

    // The eyes: a ring seven modules across, a rounded middle three. Only just
    // rounded outside: more, and some readers don't find the eyes.
    for (const [col, row] of [[0, 0], [n - 7, 0], [0, n - 7]]) {
        const x = o + col * cell, y = o + row * cell;
        ctx.beginPath();
        rounded(ctx, x, y, cell * 7, cell * 7, plain ? 0 : cell * 0.3);
        rounded(ctx, x + cell, y + cell, cell * 5, cell * 5, plain ? 0 : cell * 0.6);
        ctx.fillStyle = c.eye;
        ctx.fill('evenodd');
        ctx.beginPath();
        rounded(ctx, x + cell * 2, y + cell * 2, cell * 3, cell * 3, plain ? 0 : cell * 0.9);
        ctx.fillStyle = plain ? c.eye : c.pupil;
        ctx.fill();
    }

    // The mark, in what it cleared, half a module in.
    if (!plain) drawMark(ctx, o + (lo + 0.5) * cell, o + (lo + 0.5) * cell, (clear - 1) * cell);
    return { canvas, margin };
}
