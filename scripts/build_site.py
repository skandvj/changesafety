#!/usr/bin/env python3
"""Build the static landing page and docs into site/."""

from __future__ import annotations

import html
import os
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SITE = ROOT / "site"
DOCS = ROOT / "docs"
VENDOR = Path(__file__).resolve().parent / "vendor"
sys.path.insert(0, str(VENDOR))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import markdown  # noqa: E402
from render_diagrams import render_mermaid  # noqa: E402

MARK_SVG = (
    '<svg class="mark" viewBox="0 0 24 24" fill="none" aria-hidden="true">'
    '<rect x="2.5" y="3.5" width="7" height="7" stroke="currentColor" '
    'stroke-width="1.5"/>'
    '<rect x="14.5" y="13.5" width="7" height="7" stroke="currentColor" '
    'stroke-width="1.5"/>'
    '<path d="M9.5 7h5.2c1.4 0 2.3.9 2.3 2.3V13.5" stroke="currentColor" '
    'stroke-width="1.5"/>'
    "</svg>"
)
# Static HTML on Vercel. The npm package is for framework apps.
ANALYTICS = """  <script>
    window.va = window.va || function () { (window.vaq = window.vaq || []).push(arguments); };
  </script>
  <script defer src="/_vercel/insights/script.js"></script>
"""
GITHUB_SVG = (
    '<svg viewBox="0 0 16 16" width="18" height="18" aria-hidden="true">'
    '<path fill="currentColor" d="M8 0C3.58 0 0 3.58 0 8c0 3.54 2.29 6.53 '
    "5.47 7.59.4.07.55-.17.55-.38 0-.19-.01-.82-.01-1.49-2.01.37-2.53-.49-2.69"
    "-.94-.09-.23-.48-.94-.82-1.13-.28-.15-.68-.52-.01-.53.63-.01 1.08.58 1.23"
    ".82.72 1.21 1.87.87 2.33.66.07-.52.28-.87.51-1.07-1.78-.2-3.64-.89-3.64"
    "-3.95 0-.87.31-1.59.82-2.15-.08-.2-.36-1.02.08-2.12 0 0 .67-.21 2.2.82"
    "A7.65 7.65 0 0 1 8 3.58c.68 0 1.36.09 2 .27 1.53-1.04 2.2-.82 2.2-.82"
    ".44 1.1.16 1.92.08 2.12.51.56.82 1.27.82 2.15 0 3.07-1.87 3.75-3.65 3.95"
    ".29.25.54.73.54 1.48 0 1.07-.01 1.93-.01 2.2 0 .21.15.46.55.38A8.01 8.01 "
    '0 0 0 16 8c0-4.42-3.58-8-8-8z"/>'
    "</svg>"
)

NAV = [
    (
        "Start",
        [
            ("docs/index.html", "Overview", DOCS / "README.md"),
            ("docs/getting-started.html", "Getting started", DOCS / "getting-started.md"),
            ("docs/agents.html", "Agents", DOCS / "agents.md"),
            ("docs/test-selection.html", "Test selection", DOCS / "test-selection.md"),
            ("docs/usage-recording.html", "Recorded usage", DOCS / "usage-recording.md"),
        ],
    ),
    (
        "Use ChangeSafety",
        [
            ("docs/reference.html", "Manifest", DOCS / "reference.md"),
            ("docs/contracts.html", "Approval and results", DOCS / "contracts.md"),
            ("docs/observability.html", "Logs and CI", DOCS / "observability.md"),
            ("docs/dashboard.html", "Dashboard", DOCS / "dashboard.md"),
        ],
    ),
    (
        "Design",
        [
            ("docs/architecture.html", "How it works", DOCS / "architecture.md"),
            ("docs/graph-semantics.html", "Dependency graph", DOCS / "graph-semantics.md"),
            ("docs/invariants.html", "Guarantees", DOCS / "invariants.md"),
            ("docs/adr/index.html", "Design decisions", DOCS / "adr" / "README.md"),
        ],
    ),
    (
        "Project",
        [
            ("docs/threat-model.html", "Threat model", DOCS / "threat-model.md"),
            ("docs/dependencies.html", "Dependencies", DOCS / "dependencies.md"),
            ("docs/benchmark-method.html", "Benchmarks", DOCS / "benchmark-method.md"),
            ("docs/alternatives.html", "Alternatives", DOCS / "alternatives.md"),
            ("docs/changelog.html", "Changelog", ROOT / "CHANGELOG.md"),
            ("docs/contributing.html", "Contributing", ROOT / "CONTRIBUTING.md"),
            ("docs/security.html", "Security", ROOT / "SECURITY.md"),
        ],
    ),
]

PAGE_MAP = {
    Path("README.md"): "docs/getting-started.html",
    Path("CHANGELOG.md"): "docs/changelog.html",
    Path("CONTRIBUTING.md"): "docs/contributing.html",
    Path("SECURITY.md"): "docs/security.html",
    Path("docs/README.md"): "docs/index.html",
    Path("docs/adr"): "docs/adr/index.html",
    Path("docs/adr/README.md"): "docs/adr/index.html",
}

HREF = re.compile(r'\b(href|src)="([^"]+)"')
HEADING = re.compile(r"<h([23])([^>]*)>(.*?)</h\1>", re.S)
ALREADY_NUMBERED = re.compile(r"^\d{1,2}(?:\.\d{1,2})?\.?\s")
VERSION_HEADING = re.compile(r"^\d+\.\d+\.\d+\b")
MERMAID = re.compile(
    r'<pre><code class="language-mermaid">(.*?)</code></pre>',
    re.S,
)
TERMINAL = re.compile(
    r'<pre><code class="language-terminal">(.*?)</code></pre>',
    re.S,
)
SHELL = re.compile(
    r'<pre><code class="language-(?:sh|shell|bash)">(.*?)</code></pre>',
    re.S,
)


def adr_title(path: Path) -> str:
    first = path.read_text(encoding="utf-8").splitlines()[0]
    title = first.lstrip("# ").strip()
    title = re.sub(r"^ADR\s+\d+:\s*", "", title)
    return title


def site_target(href: str, src: Path) -> str:
    path, frag = href.split("#", 1) if "#" in href else (href, "")
    if not path:
        return href
    target = (src.parent / path).resolve()
    try:
        rel = target.relative_to(ROOT)
    except ValueError:
        return href
    if rel in PAGE_MAP:
        out = PAGE_MAP[rel]
    elif rel.parts[:1] == ("docs",) and rel.suffix == ".md":
        out = "docs/" + str(rel.relative_to("docs").with_suffix(".html"))
    else:
        kind = "tree" if target.is_dir() else "blob"
        return f"https://github.com/skandvj/changesafety/{kind}/main/" + rel.as_posix()
    return out + (f"#{frag}" if frag else "")


def rewrite_href(href: str, src: Path, page: str) -> str:
    if href.startswith(("http://", "https://", "mailto:", "#", "data:")):
        return href
    target = site_target(href, src)
    if target.startswith(("http://", "https://", "mailto:", "#")):
        return target
    dest, frag = target.split("#", 1) if "#" in target else (target, "")
    here = Path(page).parent
    out = dest if here == Path(".") else Path(os.path.relpath(dest, here)).as_posix()
    return out + (f"#{frag}" if frag else "")


def rewrite_html(body: str, src: Path, page: str) -> str:
    def replace(match: re.Match[str]) -> str:
        attr, href = match.group(1), html.unescape(match.group(2))
        return f'{attr}="{html.escape(rewrite_href(href, src, page), quote=True)}"'

    return HREF.sub(replace, body)


def loosen_lists(text: str) -> str:
    lines = text.splitlines()
    out: list[str] = []
    fence = False
    for line in lines:
        if line.startswith("```"):
            fence = not fence
        listing = bool(re.match(r"^([-*] |\d+\. )", line))
        if (
            listing
            and not fence
            and out
            and out[-1].strip()
            and not re.match(r"^([-*] |\d+\. |\s)", out[-1])
        ):
            out.append("")
        out.append(line)
    return "\n".join(out) + ("\n" if text.endswith("\n") else "")


def split_command(text: str) -> tuple[str, str]:
    cut = text.find("  #")
    if cut == -1:
        return text, ""
    return text[:cut], text[cut + 1 :]


def paint_terminal_line(line: str) -> str:
    escaped = html.escape(line)
    if line.startswith("$ "):
        command, comment = split_command(line[2:])
        painted = f'<span class="prompt">$</span> <span class="cmd">{html.escape(command)}</span>'
        if comment:
            painted += f' <span class="comment">{html.escape(comment)}</span>'
        return painted
    if line.startswith("#"):
        return f'<span class="comment">{escaped}</span>'
    if line.startswith("notice:"):
        return f'<span class="notice">{escaped}</span>'
    if re.match(r"^(Changed|Affected|Checks|Gaps|Unknown)\b", line):
        return f'<span class="head">{escaped}</span>'
    if line.startswith("Shadow:") or line.startswith("Test selection"):
        return f'<span class="note">{escaped}</span>'
    escaped = escaped.replace("TEST_FAILED", "\x00FAILED\x00")
    escaped = escaped.replace("SUCCESS", '<span class="ok">SUCCESS</span>')
    escaped = escaped.replace("\x00FAILED\x00", '<span class="bad">TEST_FAILED</span>')
    escaped = re.sub(r"(^|\s)FAIL(\s|$)", r'\1<span class="bad">FAIL</span>\2', escaped)
    escaped = re.sub(r"(^|\s)PASS(\s|$)", r'\1<span class="ok">PASS</span>\2', escaped)
    escaped = re.sub(r"(mode\s+)(shadow|selected)", r'\1<span class="mode">\2</span>', escaped)
    return escaped


def terminal_title(lines: list[str]) -> str:
    for line in lines:
        text = line[2:] if line.startswith("$ ") else line
        text = text.strip()
        if not text or text.startswith("#"):
            continue
        if len(text) <= 32:
            return text
        parts = text.split()
        short = " ".join(parts[:2])
        return short if len(short) <= 32 else short[:32]
    return "terminal"


def render_terminal_block(raw: str, commands: bool = False) -> str:
    lines = html.unescape(raw).rstrip("\n").split("\n")
    if commands:
        lines = [
            line if not line.strip() or line.startswith(("$ ", "#")) else f"$ {line}"
            for line in lines
        ]
    title = html.escape(terminal_title(lines))
    body = "\n".join(paint_terminal_line(line) for line in lines)
    return (
        '<div class="term-static">'
        f'<div class="term-bar"><span></span><span></span><span></span><em>{title}</em></div>'
        f'<pre class="term-body">{body}</pre>'
        "</div>"
    )


def render_terminal(match: re.Match[str]) -> str:
    return render_terminal_block(match.group(1))


def render_shell(match: re.Match[str]) -> str:
    return render_terminal_block(match.group(1), commands=True)


def number_headings(body: str) -> str:
    h2 = 0
    h3 = 0

    def replace(match: re.Match[str]) -> str:
        nonlocal h2, h3
        level, attrs, inner = match.group(1), match.group(2), match.group(3)
        text = html.unescape(re.sub(r"<[^>]+>", "", inner)).strip()
        numbered = ALREADY_NUMBERED.match(text)
        if level == "2":
            h3 = 0
            if VERSION_HEADING.match(text):
                h2 += 1
                return match.group(0)
            if numbered:
                h2 = int(numbered.group(0).split(".", 1)[0])
                return match.group(0)
            h2 += 1
            label = str(h2)
        else:
            if numbered:
                return match.group(0)
            if h2 == 0:
                h2 = 1
            h3 += 1
            label = f"{h2}.{h3}"
        return f'<h{level}{attrs}><span class="hnum">{label}</span> {inner}</h{level}>'

    return HEADING.sub(replace, body)


def render_markdown(text: str, src: Path, page: str) -> tuple[str, list[tuple[str, str, str]]]:
    text = loosen_lists(text)
    converter = markdown.Markdown(
        extensions=["extra", "sane_lists", "toc", "admonition"],
        output_format="html",
    )
    body = converter.convert(text)
    body = MERMAID.sub(lambda m: render_mermaid(m.group(1)), body)
    body = TERMINAL.sub(render_terminal, body)
    body = SHELL.sub(render_shell, body)
    body = rewrite_html(body, src, page)
    body = number_headings(body)
    toc: list[tuple[str, str, str]] = []
    for match in HEADING.finditer(body):
        level, attrs, title = match.group(1), match.group(2), match.group(3)
        found = re.search(r'id="([^"]+)"', attrs)
        if found:
            toc.append((found.group(1), html.unescape(re.sub(r"<[^>]+>", "", title)), level))
    return body, toc


def rel_prefix(page: str) -> str:
    return "../" * page.count("/")


def rel_href(page: str, target: str) -> str:
    here = Path(page).parent
    if here == Path("."):
        return target
    return Path(os.path.relpath(target, here)).as_posix()


def sidebar(page: str) -> str:
    blocks = [
        '<button class="docs-menu" type="button" data-docs-menu '
        'aria-expanded="false">Browse docs</button>',
        "<div data-nav>",
    ]
    for group, items in NAV:
        blocks.append(f"<h2>{html.escape(group)}</h2>")
        for href, title, _ in items:
            current = ' aria-current="page"' if href == page else ""
            blocks.append(f'<a href="{rel_href(page, href)}"{current}>{html.escape(title)}</a>')
        if group == "Design" and page.startswith("docs/adr/"):
            for path in sorted((DOCS / "adr").glob("0*.md")):
                href = f"docs/adr/{path.stem}.html"
                current = ' aria-current="page"' if href == page else ""
                label = html.escape(adr_title(path))
                link = rel_href(page, href)
                blocks.append(f'<a class="sub" href="{link}"{current}>{label}</a>')
    blocks.append("</div>")
    return "\n".join(blocks)


HEADING_NUM = re.compile(r"^(\d{1,2}(?:\.\d{1,2})?)\.?\s+(.*)$")


def toc_html(toc: list[tuple[str, str, str]]) -> str:
    if not toc:
        return "<h2>On this page</h2><p class='note'>No sections</p>"
    links = []
    for hid, title, level in toc:
        klass = "sub" if level == "3" else "top"
        numbered = HEADING_NUM.match(title)
        if numbered:
            inner = f"<span>{html.escape(numbered.group(1))}</span>{html.escape(numbered.group(2))}"
        else:
            inner = html.escape(title)
        links.append(f'<a href="#{hid}" class="{klass}">{inner}</a>')
    return "<h2>On this page</h2>\n" + "\n".join(links)


def pager(page: str, pages: list[tuple[str, str, Path]]) -> str:
    order = [href for href, _, _ in pages]
    if page not in order:
        return ""
    index = order.index(page)
    bits = ['<nav class="pager">']
    if index > 0:
        href, title, _ = pages[index - 1]
        bits.append(
            f'<a href="{rel_href(page, href)}"><span>Previous</span>{html.escape(title)}</a>'
        )
    if index + 1 < len(pages):
        href, title, _ = pages[index + 1]
        bits.append(
            f'<a class="next" href="{rel_href(page, href)}">'
            f"<span>Next</span>{html.escape(title)}</a>"
        )
    bits.append("</nav>")
    return "\n".join(bits)


def page(
    path: str,
    title: str,
    body: str,
    toc: list[tuple[str, str, str]] | None = None,
    pages: list[tuple[str, str, Path]] | None = None,
) -> str:
    prefix = rel_prefix(path)
    if path == "index.html":
        return f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>ChangeSafety | When code changes, run what it needs</title>
  <meta name="description"
        content="Maps the impact, chooses the tests the change needs, and returns a verdict.">
  <link rel="icon" href="favicon.ico" sizes="any">
  <link rel="icon" href="assets/favicon.svg" type="image/svg+xml">
  <link rel="apple-touch-icon" href="assets/apple-touch-icon.png">
  <link rel="stylesheet" href="assets/site.css">
</head>
<body>
  <a class="skip" href="#content">Skip to content</a>
  {body}
  <script src="assets/site.js"></script>
  <script src="assets/motion.js"></script>
{ANALYTICS}</body>
</html>
"""
    extra = pager(path, pages or [])
    return f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>{html.escape(title)} · ChangeSafety</title>
  <link rel="icon" href="{prefix}favicon.ico" sizes="any">
  <link rel="icon" href="{prefix}assets/favicon.svg" type="image/svg+xml">
  <link rel="apple-touch-icon" href="{prefix}assets/apple-touch-icon.png">
  <link rel="stylesheet" href="{prefix}assets/site.css">
</head>
<body>
  <a class="skip" href="#content">Skip to content</a>
  <header class="home-top docs-top">
    <a class="brand" href="{prefix}index.html">
      {MARK_SVG}
      ChangeSafety
    </a>
    <div class="home-top-actions">
      <a class="nav-github" href="https://github.com/skandvj/changesafety"
         aria-label="ChangeSafety on GitHub">
        {GITHUB_SVG}
      </a>
    </div>
  </header>
  <div class="docs">
    <aside class="side">{sidebar(path)}</aside>
    <main class="article" id="content">
      {body}
      {extra}
    </main>
    <aside class="toc">{toc_html(toc or [])}</aside>
  </div>
  {docs_footer(prefix)}
  <script src="{prefix}assets/site.js"></script>
{ANALYTICS}</body>
</html>
"""


def docs_footer(prefix: str) -> str:
    return f"""<footer class="foot">
  <div class="foot-brand">
    <a class="brand" href="{prefix}index.html">
      {MARK_SVG}
      ChangeSafety
    </a>
    <p>Maps the impact, chooses the tests the change needs, and returns a verdict.</p>
  </div>
  <div class="foot-cols">
    <div>
      <h2>Docs</h2>
      <a href="{prefix}docs/index.html">Overview</a>
      <a href="{prefix}docs/getting-started.html">Getting started</a>
      <a href="{prefix}docs/test-selection.html">Test selection</a>
      <a href="{prefix}docs/benchmark-method.html">Benchmarks</a>
    </div>
    <div>
      <h2>Project</h2>
      <a href="https://github.com/skandvj/changesafety">GitHub</a>
      <a href="{prefix}docs/contributing.html">Contributing</a>
      <a href="{prefix}docs/security.html">Security</a>
      <a href="{prefix}docs/changelog.html">Changelog</a>
    </div>
    <div>
      <h2>Use</h2>
      <a href="{prefix}index.html#github-actions">GitHub Actions</a>
      <a href="{prefix}docs/threat-model.html">Threat model</a>
      <a href="{prefix}docs/architecture.html">How it works</a>
    </div>
  </div>
  <div class="foot-base">
    <span>Apache 2.0 · Built by Skand Vijay</span>
    <span>Early software · Python 3.13 · macOS or Linux</span>
  </div>
</footer>"""


def write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def build() -> None:
    landing = (SITE / "landing.html").read_text(encoding="utf-8")
    write(SITE / "index.html", page("index.html", "ChangeSafety", landing))
    pages: list[tuple[str, str, Path]] = []
    for _, items in NAV:
        pages.extend(items)
    for path in sorted((DOCS / "adr").glob("0*.md")):
        pages.append((f"docs/adr/{path.stem}.html", adr_title(path), path))
    missing = [str(src) for _, _, src in pages if not src.is_file()]
    if missing:
        raise SystemExit("missing source files: " + ", ".join(missing))
    stale = SITE / "docs" / "guide.html"
    if stale.exists():
        stale.unlink()
    for href, title, src in pages:
        body, toc = render_markdown(src.read_text(encoding="utf-8"), src, href)
        write(SITE / href, page(href, title, body, toc, pages))
    print(f"wrote {1 + len(pages)} pages to {SITE}")


if __name__ == "__main__":
    build()
