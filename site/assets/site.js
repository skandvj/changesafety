const root = document.documentElement;
root.dataset.theme = "dark";

const reduceMotion = window.matchMedia("(prefers-reduced-motion: reduce)").matches;

async function copyText(text) {
  if (navigator.clipboard && window.isSecureContext) {
    try {
      await navigator.clipboard.writeText(text);
      return;
    } catch {
      // Fall through to the textarea path when clipboard permission is denied.
    }
  }
  const area = document.createElement("textarea");
  area.value = text;
  area.setAttribute("readonly", "");
  area.style.position = "fixed";
  area.style.top = "0";
  area.style.left = "0";
  area.style.opacity = "0";
  document.body.appendChild(area);
  area.focus();
  area.select();
  const ok = document.execCommand("copy");
  area.remove();
  if (!ok) throw new Error("copy failed");
}

document.querySelectorAll("[data-copy]").forEach((btn) => {
  btn.addEventListener("click", async () => {
    const text = btn.getAttribute("data-copy") || "";
    const old = btn.textContent;
    try {
      await copyText(text);
      btn.textContent = "Copied";
    } catch {
      btn.textContent = "Copy failed";
    }
    setTimeout(() => { btn.textContent = old; }, 1200);
  });
});

function addCopy(host, text) {
  if (host.querySelector(".copy")) return;
  const btn = document.createElement("button");
  btn.className = "ghost copy";
  btn.type = "button";
  btn.textContent = "Copy";
  btn.addEventListener("click", async () => {
    try {
      await copyText(text());
      btn.textContent = "Copied";
    } catch {
      btn.textContent = "Copy failed";
    }
    setTimeout(() => { btn.textContent = "Copy"; }, 1200);
  });
  host.appendChild(btn);
}

document.querySelectorAll("pre").forEach((pre) => {
  if (pre.querySelector(".copy") || pre.closest(".diagram") || pre.closest(".term-static") || pre.closest("[data-terminal]") || pre.classList.contains("diff")) return;
  addCopy(pre, () => pre.innerText.replace(/^Copy\n/, ""));
});

document.querySelectorAll(".term-static").forEach((box) => {
  const body = box.querySelector(".term-body");
  if (!body) return;
  addCopy(box, () => body.innerText.replace(/^Copy\n/, ""));
});

const docsMenu = document.querySelector("[data-docs-menu]");
const docsSide = document.querySelector(".side");
if (docsMenu && docsSide) {
  docsMenu.addEventListener("click", () => {
    const open = docsSide.classList.toggle("open");
    docsMenu.setAttribute("aria-expanded", open ? "true" : "false");
  });
}

function paintLine(line) {
  const escaped = line
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;");
  if (escaped.startsWith("$ ")) {
    const rest = escaped.slice(2);
    const cut = rest.indexOf("  #");
    if (cut === -1) {
      return `<span class="prompt">$</span> <span class="cmd">${rest}</span>`;
    }
    return `<span class="prompt">$</span> <span class="cmd">${rest.slice(0, cut)}</span> <span class="comment">${rest.slice(cut + 1)}</span>`;
  }
  if (escaped.startsWith("#")) {
    return `<span class="comment">${escaped}</span>`;
  }
  if (escaped.startsWith("notice:")) {
    return `<span class="notice">${escaped}</span>`;
  }
  if (/^(Changed|Affected|Checks|Gaps|Unknown)\b/.test(escaped)) {
    return `<span class="head">${escaped}</span>`;
  }
  if (escaped.startsWith("Shadow:") || escaped.startsWith("Test selection")) {
    return `<span class="note">${escaped}</span>`;
  }
  return escaped
    .replaceAll("TEST_FAILED", "\u0000FAILED\u0000")
    .replaceAll("SUCCESS", '<span class="ok">SUCCESS</span>')
    .replaceAll("\u0000FAILED\u0000", '<span class="bad">TEST_FAILED</span>')
    .replace(/(^|\s)FAIL(\s|$)/, '$1<span class="bad">FAIL</span>$2')
    .replace(/(^|\s)PASS(\s|$)/, '$1<span class="ok">PASS</span>$2')
    .replace(/(mode\s+)(shadow|selected)/, '$1<span class="mode">$2</span>');
}

function runTerminal(box) {
  const lines = JSON.parse(box.getAttribute("data-terminal") || "[]");
  const title = box.getAttribute("data-terminal-title") || "changesafety check";
  box.innerHTML = `<div class="term-bar"><span></span><span></span><span></span><em>${title}</em></div><pre class="term-body"></pre>`;
  const body = box.querySelector(".term-body");
  let timers = [];
  const clear = () => {
    timers.forEach(clearTimeout);
    timers = [];
  };
  const later = (fn, ms) => {
    timers.push(setTimeout(fn, ms));
  };
  const finish = () => {
    body.innerHTML = lines.map(paintLine).join("\n");
  };
  const play = () => {
    clear();
    if (reduceMotion) {
      finish();
      return;
    }
    const command = lines[0] || "";
    let col = 0;
    const type = () => {
      if (col < command.length) {
        body.innerHTML = paintLine(command.slice(0, col)) + '<span class="caret"></span>';
        col += 1;
        later(type, 14);
        return;
      }
      body.innerHTML = paintLine(command);
      let row = 1;
      const next = () => {
        if (row >= lines.length) return;
        body.innerHTML = lines.slice(0, row + 1).map(paintLine).join("\n");
        row += 1;
        later(next, lines[row - 1] === "" ? 40 : 55);
      };
      later(next, 180);
    };
    body.innerHTML = '<span class="caret"></span>';
    later(type, 220);
  };

  finish();
  if (reduceMotion) return;
  let played = false;
  const io = new IntersectionObserver((entries) => {
    entries.forEach((entry) => {
      if (entry.isIntersecting && !played) {
        played = true;
        play();
      } else if (!entry.isIntersecting) {
        clear();
        finish();
      }
    });
  }, { threshold: 0.35 });
  io.observe(box);
}

document.querySelectorAll("[data-terminal]").forEach((box) => {
  runTerminal(box);
});

const indexLinks = [...document.querySelectorAll(".home-index a[href^='#']")];
if (indexLinks.length) {
  const sections = indexLinks
    .map((link) => document.querySelector(link.getAttribute("href")))
    .filter(Boolean);
  const mark = () => {
    const y = window.scrollY + 120;
    let current = sections[0];
    sections.forEach((section) => {
      if (section.offsetTop <= y) current = section;
    });
    indexLinks.forEach((link) => {
      const on = current && link.getAttribute("href") === `#${current.id}`;
      if (on) link.setAttribute("aria-current", "true");
      else link.removeAttribute("aria-current");
    });
  };
  mark();
  window.addEventListener("scroll", mark, { passive: true });
}

const tocLinks = [...document.querySelectorAll(".toc a[href^='#']")];
if (tocLinks.length) {
  const headings = tocLinks
    .map((link) => document.getElementById(link.getAttribute("href").slice(1)))
    .filter(Boolean);
  const markToc = () => {
    const y = window.scrollY + 120;
    let current = headings[0];
    headings.forEach((heading) => {
      if (heading.offsetTop <= y) current = heading;
    });
    tocLinks.forEach((link) => {
      const on = current && link.getAttribute("href") === `#${current.id}`;
      if (on) link.setAttribute("aria-current", "true");
      else link.removeAttribute("aria-current");
    });
  };
  markToc();
  window.addEventListener("scroll", markToc, { passive: true });
}

