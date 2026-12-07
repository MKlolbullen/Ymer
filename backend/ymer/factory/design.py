"""The design check: does a built app's UI meet the bar a customer pays for?

Stack packs with a user interface carry a ``design`` section (see ``packs``): a design
guide the build agent follows, and a starter design system (a token stylesheet for web
and desktop apps, a theme module for mobile apps) that is added to the app before the
first task. After lint, build, tests and the smoke run, this check reads the app's files
(no sandbox needed: it only reads text) and reports:

problems, which fail the check (and so block a release and open a fix task):
  - the design system was deleted, or nothing loads it;
  - text colours in the design system below 4.5:1 contrast (WCAG AA) on their
    backgrounds, in the light or the dark palette;
  - an HTML page without ``lang`` or a viewport, an image without ``alt``, a form
    control without a label, a button without a name, a ``:focus`` style that removes
    the outline and puts nothing in its place;
  - placeholder copy (lorem ipsum) on screen;
  - more than ``MAX_RAW_COLOURS`` different literal colours outside the design system
    (the UI is not using it);

and warnings, which are reported but pass: a few literal colours, inline styles, pixel
font sizes, no top-level heading, browser alert() dialogs, "Hello world" copy.

It is a static reading of the source, so it is deliberately conservative: a rule only
becomes a problem where the source shows it plainly. It does not replace looking at the
running app (the live preview), but it catches the usual signs of a generic UI.
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass, field

from ymer.factory.packs import Pack

STEP = ("design", "Design")
COMMAND = "design check (contrast, labels, names, design tokens)"
MIN_CONTRAST = 4.5
MAX_RAW_COLOURS = 12
MAX_INLINE_STYLES = 10
MAX_LISTED = 12

UI_EXTENSIONS = (".html", ".htm", ".css", ".jsx", ".tsx", ".js", ".mjs", ".ts")
MARKUP_EXTENSIONS = (".html", ".htm", ".jsx", ".tsx", ".js", ".mjs")
SKIP_PARTS = {"node_modules", ".ymer-ci", "dist", "build", ".next", "tests", "__tests__", "test"}
SKIP_ROOTS = {"backend", "main"}  # a Flask back end; Electron's main process

# Text colours and the backgrounds they must be readable on. Names are normalised
# (``--color-text-muted`` and ``textMuted`` are both ``textmuted``).
CONTRAST_PAIRS = (
    ("text", "bg"),
    ("text", "surface"),
    ("textmuted", "bg"),
    ("textmuted", "surface"),
    ("accent", "bg"),
    ("accent", "surface"),
    ("danger", "surface"),
    ("success", "surface"),
    ("onaccent", "accent"),
)


@dataclass
class Finding:
    path: str
    line: int
    message: str

    def __str__(self) -> str:
        where = f"{self.path}:{self.line}" if self.line else self.path
        return f"{where}: {self.message}"


@dataclass
class Report:
    problems: list[Finding] = field(default_factory=list)
    warnings: list[Finding] = field(default_factory=list)
    contrast: list[str] = field(default_factory=list)

    def problem(self, path: str, line: int, message: str) -> None:
        self.problems.append(Finding(path, line, message))

    def warn(self, path: str, line: int, message: str) -> None:
        self.warnings.append(Finding(path, line, message))

    @property
    def ok(self) -> bool:
        return not self.problems

    def text(self, pack: Pack) -> str:
        lines = [
            f"Design check ({pack.name}): {len(self.problems)} problem(s), "
            f"{len(self.warnings)} warning(s)."
        ]
        if self.problems:
            lines.append("\nProblems (these fail the check):")
            lines += [f"- {f}" for f in self.problems[:40]]
            if len(self.problems) > 40:
                lines.append(f"- ... and {len(self.problems) - 40} more.")
        if self.warnings:
            lines.append("\nWarnings:")
            lines += [f"- {f}" for f in self.warnings[:20]]
            if len(self.warnings) > 20:
                lines.append(f"- ... and {len(self.warnings) - 20} more.")
        if self.contrast:
            lines.append("\nContrast of the design system's text colours:")
            lines += [f"  {c}" for c in self.contrast]
        if self.ok:
            lines.append("\nThe UI uses the design system and passes the checks.")
        else:
            lines.append(
                "\nFix the problems by following the stack's design guide: build the UI from "
                f"the design system in {pack.design['tokens']}."
            )
        return "\n".join(lines)


# --- colours ------------------------------------------------------------------------------

HEX_RE = re.compile(r"^#([0-9a-fA-F]{3,4}|[0-9a-fA-F]{6}|[0-9a-fA-F]{8})$")
RGB_RE = re.compile(r"^rgba?\(\s*(\d{1,3})[\s,]+(\d{1,3})[\s,]+(\d{1,3})")


def parse_colour(value: str) -> tuple[float, float, float] | None:
    """An sRGB colour as 0-1 floats, for #hex and rgb(); None for anything else."""
    value = value.strip().strip("'\"").strip()
    if m := HEX_RE.match(value):
        digits = m.group(1)
        if len(digits) in (3, 4):
            digits = "".join(c * 2 for c in digits[:3])
        return tuple(int(digits[i : i + 2], 16) / 255 for i in (0, 2, 4))  # type: ignore[return-value]
    if m := RGB_RE.match(value):
        return tuple(min(int(g), 255) / 255 for g in m.groups())  # type: ignore[return-value]
    return None


def luminance(rgb: tuple[float, float, float]) -> float:
    def channel(c: float) -> float:
        return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4

    r, g, b = (channel(c) for c in rgb)
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def contrast_ratio(a: tuple[float, float, float], b: tuple[float, float, float]) -> float:
    la, lb = sorted((luminance(a), luminance(b)), reverse=True)
    return (la + 0.05) / (lb + 0.05)


def norm_token(name: str) -> str:
    return re.sub(r"[^a-z0-9]", "", name.lower().removeprefix("--color-").removeprefix("--"))


# --- reading CSS --------------------------------------------------------------------------


def strip_css_comments(css: str) -> str:
    # Keep newlines so line numbers still match.
    return re.sub(r"/\*.*?\*/", lambda m: "\n" * m.group(0).count("\n"), css, flags=re.S)


@dataclass
class Rule:
    selector: str
    body: str
    offset: int  # where the body starts in the text
    media: str  # the enclosing @media prelude, if any


def css_rules(css: str) -> list[Rule]:
    """Style rules with their selector, one level of @media/@supports nesting deep."""
    css = strip_css_comments(css)
    rules: list[Rule] = []

    def walk(start: int, end: int, media: str) -> None:
        i = start
        while i < end:
            brace = css.find("{", i, end)
            if brace == -1:
                return
            prelude = css[i:brace].strip().split(";")[-1].strip()
            depth, j = 1, brace + 1
            while j < end and depth:
                if css[j] == "{":
                    depth += 1
                elif css[j] == "}":
                    depth -= 1
                j += 1
            if prelude.startswith("@media") or prelude.startswith("@supports"):
                walk(brace + 1, j - 1, prelude)
            elif not prelude.startswith("@"):
                rules.append(Rule(prelude, css[brace + 1 : j - 1], brace + 1, media))
            i = j

    walk(0, len(css), "")
    return rules


def declarations(body: str) -> list[tuple[str, str, int]]:
    """(property, value, offset in body) for each declaration."""
    out = []
    for m in re.finditer(r"([-\w]+)\s*:\s*([^;{}]+)", body):
        out.append((m.group(1).strip().lower(), m.group(2).strip(), m.start()))
    return out


def css_tokens(css: str) -> tuple[dict[str, str], dict[str, str]]:
    """The light palette (``:root``) and the dark one (light, overridden by rules for a dark
    colour scheme or a ``dark`` theme selector), as normalised name -> value."""
    light: dict[str, str] = {}
    dark: dict[str, str] = {}
    for rule in css_rules(css):
        is_dark = "dark" in rule.media or "dark" in rule.selector
        if ":root" not in rule.selector and "html" not in rule.selector and not is_dark:
            continue
        for prop, value, _ in declarations(rule.body):
            if prop.startswith("--color-"):
                (dark if is_dark else light)[norm_token(prop)] = value
    return light, {**light, **dark}


def ts_tokens(source: str) -> tuple[dict[str, str], dict[str, str]]:
    """The ``light: {...}`` and ``dark: {...}`` palettes of a theme module."""

    def block(name: str) -> dict[str, str]:
        m = re.search(rf"\b{name}\s*:\s*\{{(.*?)\}}", source, flags=re.S)
        if not m:
            return {}
        return {
            norm_token(k): v for k, v in re.findall(r"(\w+)\s*:\s*['\"]([^'\"]+)['\"]", m.group(1))
        }

    light = block("light")
    return light, {**light, **block("dark")}


# --- the check ----------------------------------------------------------------------------


def line_of(text: str, offset: int) -> int:
    return text.count("\n", 0, offset) + 1


def ui_files(files: dict[str, str], tokens_path: str) -> dict[str, str]:
    out = {}
    for path, text in files.items():
        parts = path.split("/")
        name = parts[-1]
        if not name.endswith(UI_EXTENSIONS) or path == tokens_path:
            continue
        if SKIP_PARTS.intersection(parts[:-1]) or parts[0] in SKIP_ROOTS:
            continue
        if re.search(r"\.(test|spec)\.[a-z]+$", name) or name.endswith(".d.ts"):
            continue
        if name.startswith(("vite.config", "next.config", "jest.config", "vitest.config")):
            continue
        out[path] = text
    return out


ATTR = r"""(?:[^>"'{}]|"[^"]*"|'[^']*'|\{(?:[^{}]|\{[^{}]*\})*\})*"""
TAG_RE = {
    name: re.compile(rf"<{name}\b({ATTR})>", re.S)
    for name in ("img", "input", "select", "textarea", "Image", "TextInput", "html", "meta")
}
BUTTON_RE = re.compile(rf"<button\b({ATTR})>(.*?)</button>", re.S)
PRESSABLE_RE = re.compile(rf"<(Pressable|TouchableOpacity)\b({ATTR})>(.*?)</\1>", re.S)
LABEL_RE = re.compile(r"<label\b[^>]*>.*?</label>", re.S | re.I)
DIALOG_RE = re.compile(r"(?<![\w.])(?:window\.)?(alert|confirm|prompt)\(")
NAMED = re.compile(r"\b(aria-label|aria-labelledby|title|accessibilityLabel)\s*=")


def has_attr(attrs: str, name: str) -> bool:
    return re.search(rf"(?<![\w-]){re.escape(name)}\s*=", attrs) is not None


def attr_value(attrs: str, name: str) -> str | None:
    m = re.search(rf"(?<![\w-]){re.escape(name)}\s*=\s*(\"[^\"]*\"|'[^']*'|\{{[^}}]*\}})", attrs)
    return m.group(1).strip("\"'") if m else None


def check_markup_web(path: str, text: str, label_ids: set[str], dynamic: bool, r: Report) -> None:
    is_page = path.endswith((".html", ".htm"))
    if is_page or "<html" in text:
        m = TAG_RE["html"].search(text)
        if m and not has_attr(m.group(1), "lang"):
            r.problem(path, line_of(text, m.start()), '<html> has no lang (add lang="en").')
    if is_page and "<html" in text:
        metas = [m.group(1) for m in TAG_RE["meta"].finditer(text)]
        if not any(re.search(r"name\s*=\s*[\"']viewport", a) for a in metas):
            r.problem(
                path,
                0,
                "The page has no viewport meta tag, so phones show it zoomed out. Add "
                '<meta name="viewport" content="width=device-width, initial-scale=1">.',
            )
        title = re.search(r"<title>(.*?)</title>", text, re.S)
        if not title or not title.group(1).strip():
            r.warn(path, 0, "The page has no <title>.")
    for m in TAG_RE["img"].finditer(text):
        if not has_attr(m.group(1), "alt"):
            r.problem(
                path, line_of(text, m.start()), '<img> has no alt text (alt="" if decorative).'
            )
    labels = [(m.start(), m.end()) for m in LABEL_RE.finditer(text)]
    for name in ("input", "select", "textarea"):
        for m in TAG_RE[name].finditer(text):
            attrs = m.group(1)
            kind = (attr_value(attrs, "type") or "").lower()
            if kind in ("hidden", "submit", "button", "reset", "image"):
                continue
            if NAMED.search(attrs) or any(a <= m.start() < b for a, b in labels):
                continue
            ident = attr_value(attrs, "id")
            if ident is not None and (ident in label_ids or (dynamic and ident.startswith("{"))):
                continue
            r.problem(
                path,
                line_of(text, m.start()),
                f"<{name}> has no label. Give it a visible <label> (for/htmlFor its id, or "
                "wrapping it) or aria-label; a placeholder is not a label.",
            )
    for m in BUTTON_RE.finditer(text):
        attrs, inner = m.group(1), m.group(2)
        if NAMED.search(attrs):
            continue
        visible = re.sub(r"<svg\b.*?</svg>", "", inner, flags=re.S)
        visible = re.sub(r"<[^>]+>", "", visible)
        if not visible.strip():
            r.problem(
                path,
                line_of(text, m.start()),
                "A <button> has no text a screen reader can read. Add text or aria-label.",
            )


def check_markup_native(path: str, text: str, r: Report) -> None:
    for m in TAG_RE["Image"].finditer(text):
        if not re.search(r"\b(alt|accessibilityLabel|aria-label)\s*=", m.group(1)):
            r.problem(path, line_of(text, m.start()), "<Image> has no alt or accessibilityLabel.")
    for m in TAG_RE["TextInput"].finditer(text):
        if not re.search(r"\b(accessibilityLabel|aria-label|aria-labelledby)\s*=", m.group(1)):
            r.problem(
                path,
                line_of(text, m.start()),
                "<TextInput> has no accessibilityLabel; a placeholder is not a label.",
            )
    for m in PRESSABLE_RE.finditer(text):
        attrs, inner = m.group(2), m.group(3)
        if not NAMED.search(attrs) and "<Text" not in inner:
            r.problem(
                path,
                line_of(text, m.start()),
                f"<{m.group(1)}> has no text and no accessibilityLabel.",
            )
        elif "accessibilityRole" not in attrs and "role=" not in attrs:
            r.warn(
                path, line_of(text, m.start()), f'<{m.group(1)}> has no accessibilityRole="button".'
            )


COLOUR_IN_CODE = re.compile(
    r"""['"`](#(?:[0-9a-fA-F]{3,4}|[0-9a-fA-F]{6}|[0-9a-fA-F]{8}))['"`]"""
    r"""|\b((?:rgb|rgba|hsl|hsla)\([^)]*\))"""
)
COLOUR_IN_CSS = re.compile(
    r"(#(?:[0-9a-fA-F]{8}|[0-9a-fA-F]{6}|[0-9a-fA-F]{3,4}))\b|\b((?:rgb|rgba|hsl|hsla)\([^)]*\))"
)
TRANSPARENT_ISH = {"#0000", "#00000000"}


def raw_colours(path: str, text: str) -> list[tuple[str, int]]:
    """Literal colours in a stylesheet's declarations, a page's style attributes and
    blocks, or a script's strings."""
    found: list[tuple[str, int]] = []
    if path.endswith(".css"):
        clean = strip_css_comments(text)
        for rule in css_rules(clean):
            for prop, value, off in declarations(rule.body):
                if prop.startswith("--"):
                    continue  # a local token
                for m in COLOUR_IN_CSS.finditer(value):
                    found.append((m.group(0), line_of(clean, rule.offset + off)))
        return found
    if path.endswith((".html", ".htm")):
        for m in re.finditer(r"<style\b[^>]*>(.*?)</style>", text, re.S | re.I):
            for colour, line in raw_colours("inline.css", m.group(1)):
                found.append((colour, line + line_of(text, m.start(1)) - 1))
        for m in re.finditer(r"\bstyle\s*=\s*\"([^\"]*)\"", text):
            for c in COLOUR_IN_CSS.finditer(m.group(1)):
                found.append((c.group(0), line_of(text, m.start())))
        return found
    for m in COLOUR_IN_CODE.finditer(text):
        line_start = text.rfind("\n", 0, m.start()) + 1
        if text[line_start : m.start()].lstrip().startswith(("//", "*")):
            continue
        found.append((m.group(1) or m.group(2), line_of(text, m.start())))
    return found


def check_tokens(pack: Pack, files: dict[str, str], r: Report) -> None:
    design = pack.design
    path = design["tokens"]
    source = files.get(path)
    if source is None:
        r.problem(
            path,
            0,
            "The design system file is missing. Restore it (the stack's starter) and build "
            "the UI from its tokens.",
        )
        return
    light, dark = css_tokens(source) if path.endswith(".css") else ts_tokens(source)
    if not light:
        r.problem(path, 0, "The design system file defines no colour tokens.")
        return
    measured: list[tuple[float, str, str, str]] = []
    for scheme, palette in (("light", light), ("dark", dark)):
        for fg, bg in CONTRAST_PAIRS:
            if fg not in palette or bg not in palette:
                r.warn(path, 0, f"The {scheme} palette has no {fg} or {bg} colour to measure.")
                continue
            a, b = parse_colour(palette[fg]), parse_colour(palette[bg])
            if a is None or b is None:
                r.warn(
                    path,
                    0,
                    f"Could not measure {fg} on {bg} ({scheme}): use #hex or rgb() values.",
                )
                continue
            ratio = contrast_ratio(a, b)
            measured.append((ratio, scheme, fg, bg))
            if ratio < MIN_CONTRAST:
                r.problem(
                    path,
                    0,
                    f"{fg} ({palette[fg]}) on {bg} ({palette[bg]}) in the {scheme} palette is "
                    f"{ratio:.1f}:1; text needs {MIN_CONTRAST}:1.",
                )
    for scheme in ("light", "dark"):
        pairs = [m for m in measured if m[1] == scheme]
        if pairs:
            ratio, _s, fg, bg = min(pairs)
            r.contrast.append(
                f"{scheme}: {len(pairs)} pairs measured, lowest {fg} on {bg} at {ratio:.1f}:1"
            )


def loads_tokens(pack: Pack, ui: dict[str, str]) -> bool:
    path = pack.design["tokens"]
    name = path.rsplit("/", 1)[-1]
    stem = name.rsplit(".", 1)[0]
    if name.endswith(".css"):
        return any(re.search(rf"""["'(/]{re.escape(name)}["')?]""", t) for t in ui.values())
    pattern = rf"""from\s+["'][./@\w-]*\b{re.escape(stem)}["']"""
    return any(re.search(pattern, t) for t in ui.values())


def design_report(files: dict[str, str], pack: Pack) -> Report:
    r = Report()
    design = pack.design
    native = design["system"] == "native"
    check_tokens(pack, files, r)
    ui = ui_files(files, design["tokens"])
    if not ui:
        r.problem("", 0, "There are no UI files to check yet.")
        return r
    if design["tokens"] in files and not loads_tokens(pack, ui):
        r.problem(
            design["tokens"],
            0,
            "Nothing in the app loads the design system. "
            + (
                "Import it in the screens and components."
                if native
                else "Link or import it before the app's own styles."
            ),
        )

    label_ids: set[str] = set()
    dynamic = False
    for text in ui.values():
        for m in re.finditer(r"\b(?:for|htmlFor)\s*=\s*(\"[^\"]*\"|'[^']*'|\{[^}]*\})", text):
            value = m.group(1)
            if value.startswith("{"):
                dynamic = True
                if inner := re.fullmatch(r"\{\s*[\"'`]([^\"'`$]+)[\"'`]\s*\}", value):
                    label_ids.add(inner.group(1))
            else:
                label_ids.add(value.strip("\"'"))

    colours: dict[str, list[tuple[str, int]]] = {}
    inline_styles, has_heading = 0, False
    for path, text in sorted(ui.items()):
        if path.endswith(MARKUP_EXTENSIONS):
            if native:
                check_markup_native(path, text, r)
            else:
                check_markup_web(path, text, label_ids, dynamic, r)
        if re.search(r"<h1\b|accessibilityRole\s*=\s*[\"{']*header|role=\"heading\"", text):
            has_heading = True
        if re.search(r"lorem ipsum", text, re.I):
            r.problem(
                path,
                line_of(text, re.search(r"lorem ipsum", text, re.I).start()),
                "Placeholder text (lorem ipsum) is on screen.",
            )
        if m := re.search(r"hello,? world", text, re.I):
            r.warn(path, line_of(text, m.start()), "'Hello world' copy: write for the product.")
        dialog = DIALOG_RE.search(text) if not native else None
        if dialog and path.endswith((".js", ".mjs", ".jsx", ".tsx", ".ts", ".html")):
            r.warn(
                path,
                line_of(text, dialog.start()),
                f"{dialog.group(1)}() dialogs look unfinished; show the message in the page.",
            )
        if not native:
            inline_styles += len(re.findall(r"\bstyle\s*=\s*(?:\"|\{\{)", text))
        if path.endswith(".css"):
            clean = strip_css_comments(text)
            for rule in css_rules(clean):
                decls = declarations(rule.body)
                props = {p: v for p, v, _ in decls}
                for prop, value, off in decls:
                    if prop == "font-size" and re.search(r"\d+px", value):
                        r.warn(
                            path,
                            line_of(clean, rule.offset + off),
                            f"font-size {value}: use the type scale (var(--text-...)).",
                        )
                focus = re.search(r":focus(?![-\w])", rule.selector)
                outline = props.get("outline", "").split()
                if (
                    focus
                    and outline
                    and outline[0] in ("none", "0")
                    and not ("box-shadow" in props or "border-color" in props or "border" in props)
                ):
                    r.problem(
                        path,
                        line_of(clean, rule.offset),
                        f"'{rule.selector}' removes the focus outline and shows nothing "
                        "instead; keyboard users lose their place.",
                    )
        for colour, line in raw_colours(path, text):
            if colour.lower() in TRANSPARENT_ISH:
                continue
            colours.setdefault(colour.lower().replace(" ", ""), []).append((path, line))

    if not has_heading:
        r.warn(
            "",
            0,
            "No screen has a top-level heading"
            + (' (accessibilityRole="header").' if native else " (<h1>)."),
        )
    if inline_styles > MAX_INLINE_STYLES:
        r.warn("", 0, f"{inline_styles} inline style attributes: use classes built from tokens.")
    if colours:
        where = sorted((places[0][0], places[0][1], colour) for colour, places in colours.items())
        message = (
            f"{len(colours)} literal colours outside the design system; "
            f"more than {MAX_RAW_COLOURS} fail the check. Use the tokens instead."
        )
        if len(colours) > MAX_RAW_COLOURS:
            r.problem(design["tokens"], 0, message)
        else:
            r.warn(design["tokens"], 0, message)
        for path, line, colour in where[:MAX_LISTED]:
            r.warn(path, line, f"literal colour {colour}")
    return r


def check_design(files: dict[str, str], pack: Pack) -> dict | None:
    """The design step as the checks record it; None for stacks without a UI design."""
    if not pack.design:
        return None
    key, name = STEP
    started = time.monotonic()
    report = design_report(files, pack)
    return {
        "key": key,
        "name": name,
        "command": COMMAND,
        "status": "passed" if report.ok else "failed",
        "exit_code": 0 if report.ok else 1,
        "timed_out": False,
        "seconds": round(time.monotonic() - started, 1),
        "output": report.text(pack),
    }
