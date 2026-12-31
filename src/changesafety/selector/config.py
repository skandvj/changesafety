"""Changes to files that are not Python source."""
import ast
import configparser
import json
import os
import re
import tomllib

NATIVE = (".c", ".cc", ".cpp", ".cxx", ".h", ".hh", ".hpp", ".cu", ".cuh", ".pyx", ".pxd", ".pxi", ".rs", ".f",
          ".f90", ".f95", ".so", ".pyd", ".dylib", ".go", ".zig", ".proto", ".cmake", ".metal", ".hip")
NATIVE_NAMES = {"CMakeLists.txt", "meson.build", "meson_options.txt", "Cargo.toml", "Cargo.lock"}
LOCKS = {"uv.lock", "poetry.lock", "pdm.lock", "Pipfile.lock", "Pipfile", "pixi.lock", "pylock.toml"}
PYTEST_INI = {"pytest.ini", ".pytest.ini", "pytest.toml", ".pytest.toml"}
# Sections of packaging files that only configure linters, formatters, and release tooling.
QUIET_TOOLS = {"black", "ruff", "mypy", "isort", "coverage", "pyright", "pylint", "flake8", "bandit", "codespell",
               "typos", "docformatter", "check-manifest", "towncrier", "scriv", "bumpversion", "semantic_release",
               "commitizen", "interrogate", "pydocstyle", "autopep8", "yapf", "vulture", "basedpyright", "ty",
               "pyrefly", "numpydoc_validation", "cibuildwheel", "tbump", "bumpver", "slotscheck", "deptry",
               "refurb", "gitleaks", "pycln", "autoflake", "pylint.messages_control", "sphinx-lint", "validate-pyproject",
               "repo-review", "spelling", "pre-commit", "tomlsort", "pyproject-fmt", "distutils_check", "checkdocs",
               "zizmor", "mdformat", "rstcheck", "flynt", "unimport", "nitpick", "cruft", "cookiecutter", "release"}
QUIET_PROJECT = {"description", "readme", "license", "license-files", "authors", "maintainers", "keywords",
                 "classifiers", "urls", "version", "dynamic", "requires-python"}
QUIET_INI = ("flake8", "isort", "mypy", "coverage", "pycodestyle", "pydocstyle", "bdist_wheel", "egg_info",
             "build_sphinx", "tool:check-manifest", "check-manifest", "codespell", "pep8", "pylint", "bumpversion",
             "versioneer", "aliases", "sdist", "bdist_rpm", "wheel", "metadata", "upload", "check-wheel-contents",
             "tool:pytest_cov")
QUIET_SETUP = {"description", "long_description", "long_description_content_type", "license", "author",
               "author_email", "maintainer", "maintainer_email", "keywords", "classifiers", "url", "project_urls",
               "download_url", "version", "platforms", "zip_safe"}
ALIAS = {"pyyaml": "yaml", "pillow": "pil", "scikit-learn": "sklearn", "beautifulsoup4": "bs4", "python-dateutil": "dateutil",
         "opencv-python": "cv2", "opencv-python-headless": "cv2", "attrs": "attr", "protobuf": "google", "pyjwt": "jwt",
         "msgpack-python": "msgpack", "python-dotenv": "dotenv", "scikit-image": "skimage", "pymupdf": "fitz",
         "psycopg2-binary": "psycopg2", "djangorestframework": "rest_framework", "gitpython": "git",
         "python-multipart": "multipart", "typing-extensions": "typing_extensions", "google-api-python-client": "googleapiclient",
         "ruamel.yaml": "ruamel", "ruamel-yaml": "ruamel", "faiss-cpu": "faiss", "pyzmq": "zmq", "pyserial": "serial"}


# Development tooling that does not change what the tests execute unless the project imports it.
TOOLING = {"ruff", "black", "mypy", "flake8", "isort", "pylint", "pre-commit", "pre-commit-uv", "pyright", "basedpyright",
           "build", "twine", "wheel", "coverage", "pytest-cov", "tox", "tox-uv", "nox", "bump2version", "bumpversion",
           "towncrier", "check-manifest", "codespell", "autopep8", "bandit", "mkdocs", "mkdocs-material", "mkautodoc",
           "mkdocstrings", "sphinx", "sphinx-rtd-theme", "furo", "myst-parser", "sphinx-autobuild", "sphinx-copybutton",
           "pydata-sphinx-theme", "numpydoc", "sphinx-gallery", "sphinx-autodoc-typehints", "autodoc-pydantic",
           "virtualenv", "pip", "pip-tools", "uv", "hatch", "hatchling", "setuptools", "flit", "flit-core", "poetry",
           "types-requests", "types-pyyaml", "types-setuptools", "types-python-dateutil", "codecov", "coveralls",
           "pytest-xdist", "pytest-randomly", "pytest-sugar", "pytest-html", "pytest-rerunfailures", "pytest-timeout",
           "docutils-stubs", "ty", "pyrefly", "vulture", "deptry", "interrogate", "pydocstyle", "docformatter",
           "readme-renderer", "validate-pyproject", "scriv", "commitizen", "python-semantic-release", "zizmor", "mdformat"}


def text(b):
    return (b or b"").decode("utf-8", "replace")


def req(line):
    line = line.split("#", 1)[0].strip()
    m = re.match(r"([A-Za-z0-9][A-Za-z0-9._-]*)", line)
    return (m.group(1).lower().replace("_", "-"), re.sub(r"\s+", "", line)) if m else (None, line)


def reqs(lines):
    out = {}
    for l in lines or ():
        if not isinstance(l, str):
            continue
        l = l.strip()
        if not l or l.startswith("#"):
            continue
        n, v = req(l)
        out[n or v] = v
    return out


def diffkeys(a, b):
    a, b = a or {}, b or {}
    return {k for k in a.keys() | b.keys() if a.get(k) != b.get(k)}


def deps(s, names):
    """Select tests that reach code importing any of the named distributions."""
    if not names:
        return
    ext = s.ix.__dict__.get("_ext")
    if ext is None:
        ext = {}
        for p, m in s.ix.mods.items():
            for n in m.mods | m.lazy:
                if not n.startswith("/"):
                    ext.setdefault(n.split(".")[0].lower(), set()).add(p)
        s.ix._ext = ext
    for n in sorted(names):
        if n.startswith("-"):
            s.everything("requirements include changed")
            return
        mod = ALIAS.get(n, n.replace("-", "_")).lower()
        hit = ext.get(mod) or ext.get(mod.replace("_", "")) or set()
        if not hit and (n in TOOLING or n.startswith(("types-", "flake8-", "mkdocs-", "mkdocstrings", "sphinx-", "sphinxcontrib-"))):
            continue
        if n.startswith("pytest"):
            s.everything(f"test plugin {n} changed")
            return
        if not hit:
            # imported indirectly, or under another name
            s.everything(f"dependency {n} changed")
            return
        for p in hit:
            s.add(s.mod_users(p) or s.reach_users(p), f"dependency {n} changed")


def data(s, p, old, new):
    base = os.path.basename(p)
    low = base.lower()
    if base in PYTEST_INI:
        s.everything("pytest configuration changed")
    elif base == "pyproject.toml":
        pyproject(s, old, new)
    elif base in ("setup.cfg", "tox.ini"):
        ini(s, old, new, base)
    elif base in LOCKS or (low.startswith("pylock") and low.endswith(".toml")):
        lock(s, old, new)
    elif re.search(r"(requirements|constraints|reqs)[^/]*\.(txt|in)$", low) or (
            re.search(r"(^|/)requirements?/", p) and low.endswith((".txt", ".in"))):
        a, b = reqs(text(old).splitlines()), reqs(text(new).splitlines())
        deps(s, diffkeys(a, b))
    elif low.endswith(NATIVE) or base in NATIVE_NAMES:
        native(s, p)
    elif low in (".env", ".env.test", "environment.yml", "environment.yaml"):
        s.everything(f"{base} changed")
    else:
        named(s, p)


def named(s, p):
    """Files read by native code or cached loaders leave no trace; fall back on mentions."""
    r = s.rec
    if r.reads.get(p) or ("r:" + p) in r.imp:
        return
    base = os.path.basename(p)
    idx = s.ix.__dict__.get("_bases")
    if idx is None:
        idx = {}
        for k, who in s.ix.strs.items():
            if "." in k and " " not in k:
                idx.setdefault(k.rsplit("/", 1)[-1], set()).update(who)
        s.ix._bases = idx
    for who in idx.get(base, ()):
        s.push(*who)
    # siblings in a directory that some tests read from, when this file was never seen
    if s.o.get("siblings"):
        d = os.path.dirname(p)
        sib = s.ix.__dict__.get("_sib")
        if sib is None:
            sib = {}
            for f, u in r.reads.items():
                if not f.endswith(".py"):
                    k = os.path.dirname(f)
                    sib[k] = sib.get(k, 0) | u
            s.ix._sib = sib
        if d and d in sib:
            s.add(sib[d], "reads files in the same directory")


def native(s, p):
    """Compiled code cannot be traced per test, so widen to the package around it."""
    d = os.path.dirname(p)
    stem = os.path.basename(p).split(".")[0]
    if p.endswith((".pyx", ".pxd")):
        for q, m in s.ix.mods.items():
            if any(n.rsplit(".", 1)[-1] == stem for n in m.mods | m.lazy):
                s.add(s.reach_users(q), f"imports native {stem}")
    while d:
        m = 0
        for q, u in s.rec.fileuse.items():
            if q.startswith(d + "/"):
                m |= u
        if m:
            for q in list(s.ix.mods):
                if q.startswith(d + "/"):
                    m |= s.reach_users(q)
            s.add(m, "native code changed")
            return
        d = os.path.dirname(d)
    s.everything("native code changed")


def pyproject(s, old, new):
    try:
        a, b = tomllib.loads(text(old)), tomllib.loads(text(new))
    except tomllib.TOMLDecodeError:
        s.everything("unreadable pyproject.toml")
        return
    pa, pb = a.get("project", {}), b.get("project", {})
    for k in diffkeys(pa, pb) - QUIET_PROJECT:
        if k == "dependencies":
            deps(s, diffkeys(reqs(pa.get(k)), reqs(pb.get(k))))
        elif k == "optional-dependencies":
            for g in diffkeys(pa.get(k), pb.get(k)):
                deps(s, diffkeys(reqs(pa.get(k, {}).get(g)), reqs(pb.get(k, {}).get(g))))
        else:
            s.everything(f"project.{k} changed")
    ta, tb = a.get("tool", {}), b.get("tool", {})
    for k in diffkeys(ta, tb) - QUIET_TOOLS:
        if k == "poetry":
            x, y = ta.get(k, {}), tb.get(k, {})
            for j in diffkeys(x, y) - QUIET_PROJECT - {"homepage", "repository", "documentation"}:
                if j in ("dependencies", "dev-dependencies"):
                    deps(s, {n.lower() for n in diffkeys(x.get(j), y.get(j))})
                else:
                    s.everything(f"tool.poetry.{j} changed")
        else:
            s.everything(f"tool.{k} changed")
    for k in diffkeys(a, b) - {"project", "tool"}:
        if k == "dependency-groups":
            x, y = a.get(k, {}), b.get(k, {})
            for g in diffkeys(x, y):
                deps(s, diffkeys(reqs(x.get(g)), reqs(y.get(g))))
        else:
            s.everything(f"{k} changed")


def _ini(b):
    c = configparser.RawConfigParser(strict=False)
    c.read_string(text(b))
    return {sec: dict(c.items(sec)) for sec in c.sections()}


def ini(s, old, new, base):
    try:
        a, b = _ini(old), _ini(new)
    except configparser.Error:
        s.everything(f"unreadable {base}")
        return
    for sec in diffkeys(a, b):
        if base == "tox.ini":
            if sec == "pytest":
                s.everything("pytest configuration changed")
            continue
        if sec.startswith(QUIET_INI):
            continue
        x, y = a.get(sec, {}), b.get(sec, {})
        for k in diffkeys(x, y):
            if k in ("install_requires", "tests_require") or sec == "options.extras_require":
                deps(s, diffkeys(reqs(x.get(k, "").splitlines()), reqs(y.get(k, "").splitlines())))
            else:
                s.everything(f"{base} [{sec}] changed")


def _lock(b):
    t = text(b)
    if not t.strip():
        return {}
    if t.lstrip().startswith("{"):
        d = json.loads(t)
        return {k.lower(): json.dumps(v, sort_keys=True) for g in ("default", "develop") for k, v in d.get(g, {}).items()}
    d = tomllib.loads(t)
    return {x["name"].lower(): json.dumps([x.get("version"), x.get("source")], sort_keys=True, default=str)
            for x in d.get("package", d.get("packages", []))}


def lock(s, old, new):
    try:
        ch = diffkeys(_lock(old), _lock(new))
    except Exception:
        s.everything("lock file changed")
        return
    if len(ch) > 10:
        s.everything("many dependencies changed")
    else:
        deps(s, ch)


def _setup(b):
    out, rest = {}, []
    tree = ast.parse(b or b"")
    for n in ast.walk(tree):
        if isinstance(n, ast.Call) and getattr(n.func, "id", getattr(n.func, "attr", "")) == "setup":
            for kw in n.keywords:
                if kw.arg not in QUIET_SETUP:
                    out[kw.arg] = ast.dump(kw.value)
            n.keywords = []
    return out, ast.dump(tree)


def setup(s, p, old, new):
    try:
        (a, ra), (b, rb) = _setup(old), _setup(new)
    except SyntaxError:
        s.everything("unreadable setup.py")
        return
    if a != b or ra != rb:
        s.everything("setup.py changed")
