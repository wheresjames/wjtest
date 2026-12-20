// A command's output as a terminal would show it, as text: what a carriage return, a backspace
// or a cursor movement overwrites is gone, so a progress line (Gradle's status block, a
// download's percentage) is its last state rather than every state it went through. Colours and
// other attributes are dropped; the text stays plain, for a <pre> (selection, search, the first
// error found in it).
//
//   const t = new TermText();
//   t.feed(chunk);            // as it arrives: an escape sequence split between chunks is kept
//   pre.textContent = t.text();
//
// What it follows: \r \n \b \t; CSI A B C D E F G (cursor up, down, right, left, next and
// previous line, column), K (erase in line), J (erase below; 2 or 3: everything), s and u
// (save, restore), ESC 7 and ESC 8. OSC strings (a window title) and the rest are dropped.

export class TermText {
  constructor(maxLines = 50000) {
    this.lines = [""];
    this.row = 0;
    this.col = 0;
    this.saved = [0, 0];
    this.rest = "";            // an escape sequence the last chunk ended in the middle of
    this.maxLines = maxLines;
  }

  text() {
    return this.lines.join("\n");
  }

  feed(chunk) {
    const s = this.rest + chunk;
    this.rest = "";
    let plain = "";
    const flush = () => { if (plain) { this.put(plain); plain = ""; } };
    for (let i = 0; i < s.length; i++) {
      const ch = s[i];
      if (ch === "\x1b") {
        flush();
        const n = this.escape(s, i);
        if (n < 0) { this.rest = s.slice(i); break; }    // incomplete: wait for the rest
        i = n;
      } else if (ch === "\r") {
        flush();
        this.col = 0;
      } else if (ch === "\n") {
        flush();
        this.down(1, true);
        this.col = 0;
      } else if (ch === "\b") {
        flush();
        this.col = Math.max(0, this.col - 1);
      } else if (ch === "\t") {
        flush();
        this.put(" ".repeat(8 - (this.col % 8)));
      } else if (ch < " " || ch === "\x7f") {
        flush();                // a bell, other controls: nothing shown
      } else {
        plain += ch;
      }
    }
    flush();
    this.trim();
  }

  // Text at the cursor, over what's there.
  put(text) {
    let line = this.lines[this.row];
    if (line.length < this.col) line += " ".repeat(this.col - line.length);
    this.lines[this.row] = line.slice(0, this.col) + text + line.slice(this.col + text.length);
    this.col += text.length;
  }

  // n lines down; past the last one, new lines (a newline does that, a cursor movement doesn't).
  down(n, grow) {
    const want = this.row + n;
    if (grow) while (this.lines.length <= want) this.lines.push("");
    this.row = Math.min(want, this.lines.length - 1);
  }

  // The escape sequence at i: the index of its last character, or -1 when the chunk ends first.
  escape(s, i) {
    const kind = s[i + 1];
    if (kind === undefined) return -1;
    if (kind === "[") {
      let j = i + 2;
      while (j < s.length && /[0-9;?<=>]/.test(s[j])) j++;
      while (j < s.length && /[ -/]/.test(s[j])) j++;
      if (j >= s.length) return -1;
      this.csi(s.slice(i + 2, j), s[j]);
      return j;
    }
    if (kind === "]" || kind === "P" || kind === "_" || kind === "^") {   // a string, ended by BEL or ESC \
      for (let j = i + 2; j < s.length; j++) {
        if (s[j] === "\x07") return j;
        if (s[j] === "\x1b") { if (j + 1 >= s.length) return -1; if (s[j + 1] === "\\") return j + 1; }
      }
      return -1;
    }
    if (kind === "7") this.saved = [this.row, this.col];
    else if (kind === "8") [this.row, this.col] = this.saved;
    if (kind === "(" || kind === ")") return i + 2 < s.length ? i + 2 : -1;   // a character set: ESC ( B
    return i + 1;
  }

  csi(params, final) {
    const nums = params.replace(/^[?<=>]/, "").split(";").map((x) => parseInt(x, 10));
    const n = Number.isFinite(nums[0]) && nums[0] > 0 ? nums[0] : 1;
    const p0 = Number.isFinite(nums[0]) ? nums[0] : 0;
    switch (final) {
      case "A": this.row = Math.max(0, this.row - n); break;
      case "B": this.down(n, false); break;
      case "C": this.col += n; break;
      case "D": this.col = Math.max(0, this.col - n); break;
      case "E": this.down(n, false); this.col = 0; break;
      case "F": this.row = Math.max(0, this.row - n); this.col = 0; break;
      case "G": this.col = n - 1; break;
      case "K": {
        const line = this.lines[this.row];
        if (p0 === 0) this.lines[this.row] = line.slice(0, this.col);
        else if (p0 === 1) this.lines[this.row] = " ".repeat(Math.min(this.col + 1, line.length)) + line.slice(this.col + 1);
        else this.lines[this.row] = "";
        break;
      }
      case "J":
        if (p0 === 0) {
          this.lines[this.row] = this.lines[this.row].slice(0, this.col);
          this.lines.length = this.row + 1;
        } else if (p0 >= 2) {
          this.lines = [""];
          this.row = this.col = 0;
        }
        break;
      case "s": this.saved = [this.row, this.col]; break;
      case "u": [this.row, this.col] = this.saved; break;
      default: break;            // colours (m), modes (h, l), the rest: nothing to show
    }
  }

  // At most maxLines: the oldest go (the cursor stays on its line).
  trim() {
    const over = this.lines.length - this.maxLines;
    if (over <= 0) return;
    this.lines.splice(0, over);
    this.row = Math.max(0, this.row - over);
    this.saved = [Math.max(0, this.saved[0] - over), this.saved[1]];
  }
}
