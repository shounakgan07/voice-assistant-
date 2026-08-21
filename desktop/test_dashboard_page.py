r"""Structural checks on the dashboard page.

There is no browser here and no DOM. What these check is the one class of
mistake that took the dashboard down twice and left no trace either time,
because a page that throws in its poll loop does not crash -- it just quietly
stops being right, and the report never arrives.

The bug: `#hotkey` was a child of `#stateLine`, and `poll()` wrote to
`$('hotkey')` and then replaced `stateLine.innerHTML` with markup that had no
such id. The first poll destroyed the element. Every poll after that threw on
a null before it reached the draft fetch, so a finished report sat on the
server behind the words "No draft yet" until the app was restarted. The catch
around it was silent, so nothing anywhere said so.

Two invariants come out of that, and both are checkable without a browser:

  every id the script reaches for exists in the markup
  no id the script reaches for lives inside an element whose innerHTML the
  script replaces

Run: venv\Scripts\python.exe -m desktop.test_dashboard_page
"""

import re
import sys
from html.parser import HTMLParser
from pathlib import Path

PAGE = Path(__file__).resolve().parent / "webui" / "index.html"

_results: list[tuple[bool, str, str]] = []


def check(name: str, condition: bool, detail: str = "") -> None:
    _results.append((bool(condition), name, detail))


source = PAGE.read_text(encoding="utf-8")

# The markup is everything before the script; the script is what runs against
# it. Splitting them matters: the script contains id="..." inside template
# literals it builds at runtime, and those are not part of the static page.
_script_at = source.index("<script>")
markup, script = source[:_script_at], source[_script_at:]


class Ids(HTMLParser):
    """Every id in the markup, and which ids enclose it."""

    def __init__(self) -> None:
        super().__init__()
        self.stack: list[str | None] = []
        self.ancestors: dict[str, list[str]] = {}

    def handle_starttag(self, tag, attrs) -> None:
        found = dict(attrs).get("id")
        if found:
            self.ancestors[found] = [a for a in self.stack if a]
        if tag not in ("br", "hr", "img", "input", "meta", "link", "path", "circle"):
            self.stack.append(found)

    def handle_endtag(self, tag) -> None:
        if self.stack:
            self.stack.pop()


parser = Ids()
parser.feed(markup)

# Comments are prose about the code, not code. Without stripping them, the
# comment explaining this very bug counts as a reference to the element it
# describes, and the test fails on its own explanation.
code = chr(10).join(line for line in script.splitlines()
                    if not line.strip().startswith("//"))

referenced = set(re.findall(r"\$\('([A-Za-z0-9_-]+)'\)", code))
rewritten = set(re.findall(r"\$\('([A-Za-z0-9_-]+)'\)\.innerHTML\s*=", code))

check("the page has a script and markup", referenced and parser.ancestors,
      f"{len(referenced)} referenced, {len(parser.ancestors)} ids in markup")

missing = sorted(i for i in referenced if i not in parser.ancestors)
check("every id the script reaches for exists in the markup",
      not missing, f"missing: {missing}")

# The invariant that broke.
doomed = sorted(
    f"#{i} inside #{parent}"
    for i in referenced
    for parent in parser.ancestors.get(i, [])
    if parent in rewritten
)
check("no id the script uses sits inside an element it rewrites",
      not doomed,
      "these are destroyed on the first rewrite and null on every poll after: "
      + "; ".join(doomed))

# Twice now a new element has been given a class that already meant something
# else in the stylesheet. `.who` was the context bar and the patient block, and
# the later rule won. `.final` was the signed-off report panel, which is
# `display: none` until shown -- so the history row's "Final" badge, built as
# `class="hist-kind final"`, inherited that and was invisible on every row.
#
# Not findable by reading the script: the badge's class comes from a value, so
# the name never appears in the source. It is plainly visible in the
# stylesheet, though, as a hidden class being reused as a modifier.
#
# The first class in a compound selector is the element and the rest are its
# modifiers. `.hist-kind.final` is a hist-kind modified by final, and `final`
# is hidden on its own -- so that badge can never show. `.final.show` is the
# opposite and correct: the hidden element is the one being revealed.
# Comments first: a rule preceded by one captures the comment as part of
# its selector, and then nothing matches the bare-class shape at all.
style = re.sub(r"/\*.*?\*/", " ", source[:source.index("</style>")], flags=re.S)

rules = re.findall(r"([^{}]+)\{([^{}]*)\}", style)
hidden_bare = {
    part.strip()[1:]
    for selector, body in rules
    if re.search(r"display\s*:\s*none", body)
    for part in selector.split(",")
    if re.fullmatch(r"\.[A-Za-z0-9_-]+", part.strip())
}

buried = []
for selector, _body in rules:
    for part in selector.split(","):
        compound = re.fullmatch(r"(\.[A-Za-z0-9_-]+){2,}", part.strip())
        if not compound:
            continue
        names = re.findall(r"\.([A-Za-z0-9_-]+)", part.strip())
        element, modifiers = names[0], names[1:]
        if element in hidden_bare:
            continue        # the un-hide pattern: .final.show
        for m in modifiers:
            if m in hidden_bare:
                buried.append(f"{part.strip()} (.{m} is display:none)")

check("no rule styles an element with a class that is hidden elsewhere",
      not buried,
      "these can never be seen: " + "; ".join(sorted(set(buried))))

# Dark mode is a second full set of the same tokens. A colour defined only in
# the light block is a hole: the rule still applies, the variable still
# resolves -- to the light value -- and something ends up unreadable on a dark
# card without any rule looking wrong. Cheaper to check than to notice.
def _tokens(block: str) -> set:
    return set(re.findall(r"(--[a-z0-9-]+)\s*:", block))


def _block_after(text: str, opener: str) -> str:
    start = text.index(opener) + len(opener)
    depth, i = 1, start
    while i < len(text) and depth:
        if text[i] == "{":
            depth += 1
        elif text[i] == "}":
            depth -= 1
        i += 1
    return text[start:i - 1]


light = _tokens(_block_after(style, ":root {"))
dark = _tokens(_block_after(style, ':root[data-theme="dark"] {'))
system = _tokens(_block_after(style, '@media (prefers-color-scheme: dark) {'))

# The shape and font tokens do not change between themes and are deliberately
# declared once.
SHARED_ONLY = {"--radius", "--sans", "--mono"}

check("the light theme defines every token", len(light) > 20, f"{len(light)} tokens")
missing_dark = sorted(light - dark - SHARED_ONLY)
check("the explicit dark theme redefines every colour",
      not missing_dark, f"only light has: {missing_dark}")

missing_system = sorted(light - system - SHARED_ONLY)
check("so does the one the system preference selects",
      not missing_system, f"missing from the media block: {missing_system}")

check("and the two dark blocks agree with each other",
      dark == system, f"only in one: {sorted(dark ^ system)}")

used = set(re.findall(r"var\((--[a-z0-9-]+)\)", style))
undefined = sorted(used - light)
check("no rule reads a colour that was never defined",
      not undefined, f"undefined: {undefined}")

# The report must not be reachable only through the cosmetics. Both are now
# separate try blocks inside poll(); a single one is what made a null
# reference in the timer stop the draft from ever being fetched.
poll = code[code.index("async function poll()"):]
poll = poll[:poll.index("\n}\n")]
check("poll() fetches the draft outside the display try block",
      poll.count("try {") >= 3, f"{poll.count('try {')} try blocks in poll()")
check("a failed display update is reported rather than swallowed",
      "console.error" in poll, "poll() must not fail silently again")
check("the draft version is committed after the draft is fetched",
      poll.index("await loadDraft()") < poll.index("draftVersion = st.draft_version"),
      "committing first means one dropped fetch hides the report for good")


if __name__ == "__main__":
    failures = [r for r in _results if not r[0]]
    for ok, name, detail in _results:
        if not ok:
            print(f"  FAIL  {name}\n        {detail}")
    print(f"\n{len(_results) - len(failures)}/{len(_results)} passed")
    sys.exit(1 if failures else 0)
