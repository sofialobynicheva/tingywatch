"""
texmath.py: turn Wikipedia's TeX formulas into readable one-line Unicode text.

    tex_to_text(r"x={\\frac {-b\\pm {\\sqrt {b^{2}-4ac}}}{2a}}")  ->  "x = (−b±√(b²−4ac))/(2a)"

How it works:
1. tokenize() cuts the TeX into tokens: commands (\\frac, \\alpha, \\,), braces,
   ^ _ & and single characters.
2. A recursive-descent parser reads them. expr() reads a sequence of atoms
   until "}" or the end, and atom() reads ONE thing: a character, a {group}
   (which calls expr() again: that's the recursion), or a command plus however
   many arguments it takes (\\frac takes 2, \\sqrt 1). After each atom, ^ and _
   attach a superscript/subscript.
3. Each piece comes back as a plain string, and the caller decides how to glue
   them, e.g. a fraction adds parentheses only around parts that need them.

No hardware imports, so it runs and tests on any computer (see texmath_test.py).
"""
import re, unicodedata

GREEK = {
    "alpha": "α", "beta": "β", "gamma": "γ", "delta": "δ", "epsilon": "ϵ", "varepsilon": "ε",
    "zeta": "ζ", "eta": "η", "theta": "θ", "vartheta": "ϑ", "iota": "ι", "kappa": "κ",
    "lambda": "λ", "mu": "μ", "nu": "ν", "xi": "ξ", "pi": "π", "varpi": "ϖ", "rho": "ρ",
    "varrho": "ϱ", "sigma": "σ", "varsigma": "ς", "tau": "τ", "upsilon": "υ", "phi": "ϕ",
    "varphi": "φ", "chi": "χ", "psi": "ψ", "omega": "ω",
    "Gamma": "Γ", "Delta": "Δ", "Theta": "Θ", "Lambda": "Λ", "Xi": "Ξ", "Pi": "Π",
    "Sigma": "Σ", "Upsilon": "Υ", "Phi": "Φ", "Psi": "Ψ", "Omega": "Ω",
}
SYMBOLS = {
    "pm": "±", "mp": "∓", "times": "×", "cdot": "·", "div": "÷", "ast": "∗", "star": "⋆",
    "circ": "∘", "bullet": "•", "cdots": "⋯", "ldots": "…", "dots": "…", "vdots": "⋮",
    "infty": "∞", "partial": "∂", "nabla": "∇", "hbar": "ħ", "ell": "ℓ", "prime": "′",
    "degree": "°", "angle": "∠", "forall": "∀", "exists": "∃", "emptyset": "∅",
    "neg": "¬", "lnot": "¬", "land": "∧", "wedge": "∧", "lor": "∨", "vee": "∨",
    "cap": "∩", "cup": "∪", "oplus": "⊕", "otimes": "⊗", "perp": "⊥", "parallel": "∥",
    "sum": "∑", "prod": "∏", "int": "∫", "iint": "∬", "iiint": "∭", "oint": "∮",
    "langle": "⟨", "rangle": "⟩", "lfloor": "⌊", "rfloor": "⌋", "lceil": "⌈", "rceil": "⌉",
    "vert": "|", "lvert": "|", "rvert": "|", "Vert": "‖", "lVert": "‖", "rVert": "‖",
    "|": "‖", "{": "{", "}": "}", "%": "%", "$": "$", "#": "#", "&": "&", "_": "_",
    "Re": "ℜ", "Im": "ℑ", "aleph": "ℵ", "ddots": "⋱", "dagger": "†", "ddagger": "‡",
    "top": "⊤", "bot": "⊥", "triangle": "△", "square": "□", "checkmark": "✓",
    "uparrow": "↑", "downarrow": "↓", "updownarrow": "↕", "colon": ":", "setminus": "∖",
    "lbrace": "{", "rbrace": "}", "lbrack": "[", "rbrack": "]", "ell": "ℓ", "wp": "℘",
}
# Relations get a space on each side: "x = 1" reads better than "x=1".
RELATIONS = {
    "=": "=", "<": "<", ">": ">", "le": "≤", "leq": "≤", "ge": "≥", "geq": "≥",
    "ne": "≠", "neq": "≠", "approx": "≈", "sim": "∼", "simeq": "≃", "cong": "≅",
    "equiv": "≡", "propto": "∝", "ll": "≪", "gg": "≫", "in": "∈", "notin": "∉",
    "ni": "∋", "subset": "⊂", "subseteq": "⊆", "supset": "⊃", "supseteq": "⊇",
    "to": "→", "rightarrow": "→", "leftarrow": "←", "Rightarrow": "⇒", "Leftarrow": "⇐",
    "leftrightarrow": "↔", "Leftrightarrow": "⇔", "iff": "⇔", "implies": "⇒",
    "leqslant": "≤", "geqslant": "≥", "vdash": "⊢", "models": "⊨", "leftrightarrows": "⇄",
    "rightleftharpoons": "⇌", "nearrow": "↗", "searrow": "↘", "bmod": "mod",
    "mapsto": "↦", "longrightarrow": "⟶", "longmapsto": "⟼", "coloneqq": "≔",
}
FUNCTIONS = {"sin", "cos", "tan", "cot", "sec", "csc", "arcsin", "arccos", "arctan",
             "sinh", "cosh", "tanh", "log", "ln", "lg", "exp", "det", "dim", "ker",
             "lim", "max", "min", "sup", "inf", "arg", "deg", "gcd", "Pr", "mod",
             "limsup", "liminf", "sgn", "tr", "rank"}
NEGATED = {"=": "≠", "⊆": "⊈", "⊂": "⊄", "⊇": "⊉", "⊃": "⊅", "∈": "∉", "≡": "≢",
           "<": "≮", ">": "≯", "≤": "≰", "≥": "≱", "∼": "≁", "≈": "≉", "∃": "∄", "|": "∤"}
# Commands that change only the style: keep their argument as is.
STYLE_1ARG = {"textsf", "mathbf", "mathrm", "mathit", "mathsf", "mathtt", "mathcal", "mathbb",
              "mathfrak", "mathscr", "boldsymbol", "bm", "textbf", "textit", "textrm",
              "text", "mbox", "operatorname", "mathop", "mathbin", "mathrel",
              "mathord", "underline", "displaystyle", "textstyle", "boxed"}
# Commands that vanish (sizes, style switches, delimiter sizing).
DROP = {"displaystyle", "textstyle", "scriptstyle", "scriptscriptstyle", "left", "right",
        "big", "Big", "bigg", "Bigg", "bigl", "bigr", "Bigl", "Bigr", "biggl", "biggr",
        "Biggl", "Biggr", "middle", "limits", "nolimits", "rm", "bf", "it", "cal",
        "nonumber", "notag", "hline", "tfrac", "dfrac", "!", "strut", "phantom"}
SPACES = {",": " ", ":": " ", ";": " ", ">": " ", " ": " ", "quad": "  ", "qquad": "   ",
          "enspace": " ", "thinspace": " "}
# Accents become Unicode combining marks that sit on the letter before them.
ACCENTS = {"hat": "\u0302", "widehat": "\u0302", "bar": "\u0304", "overline": "\u0305",
           "vec": "\u20d7", "overrightarrow": "\u20d7", "dot": "\u0307", "ddot": "\u0308",
           "tilde": "\u0303", "widetilde": "\u0303", "check": "\u030c", "acute": "\u0301",
           "grave": "\u0300", "breve": "\u0306"}

SUP = dict(zip("0123456789+-−=()niaxykT", "⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻⁻⁼⁽⁾ⁿⁱᵃˣʸᵏᵀ"))
SUB = dict(zip("0123456789+-−=()aeoxhklmnpstijruv", "₀₁₂₃₄₅₆₇₈₉₊₋₋₌₍₎ₐₑₒₓₕₖₗₘₙₚₛₜᵢⱼᵣᵤᵥ"))
SUP["′"] = "′"                      # x' parses as x^{\prime}: keep it a plain prime

MATRIX_BRACKETS = {"matrix": ("", ""), "smallmatrix": ("", ""), "array": ("", ""),
                   "pmatrix": ("(", ")"), "bmatrix": ("[", "]"), "Bmatrix": ("{", "}"),
                   "vmatrix": ("|", "|"), "Vmatrix": ("‖", "‖")}
LINE_ENVS = {"aligned", "align", "align*", "alignedat", "gathered", "gather", "split",
             "eqnarray", "multline"}

TOKEN = re.compile(r"\\[A-Za-z]+\*?|\\.|[{}^_&]|\s+|.", re.S)


class Frac(str):
    """A fraction's text. expr() puts it in parentheses when it touches other factors."""


VULGAR = {("1", "2"): "½", ("1", "3"): "⅓", ("2", "3"): "⅔", ("1", "4"): "¼", ("3", "4"): "¾",
          ("1", "5"): "⅕", ("1", "6"): "⅙", ("1", "8"): "⅛"}


class Parser:
    def __init__(self, tex):
        self.toks = [t for t in TOKEN.findall(tex)]
        self.i = 0

    def peek(self):
        while self.i < len(self.toks) and self.toks[self.i].isspace():
            self.i += 1                             # spaces in TeX source mean nothing
        return self.toks[self.i] if self.i < len(self.toks) else None

    def take(self):
        t = self.peek()
        self.i += 1
        return t

    # expr: atoms until "}" / end (or, inside an environment, until \end)
    def expr(self, stop=("}",)):
        out = []
        while True:
            t = self.peek()
            if t is None or t in stop:
                break
            out.append(self.script(self.atom()))
        if len(out) == 1:
            return out[0]                           # keep the Frac marker through {…}
        return join_factors(out)

    def arg(self):
        """One argument: {group} or a single token (\\frac12 is legal TeX)."""
        if self.peek() == "{":
            self.take()
            s = self.expr()
            self.take()                             # the closing }
            return s
        return self.atom()

    def raw_text(self):
        """{...} of \\text: keep spaces (in math mode TeX ignores them, in text it doesn't)."""
        self.peek()
        if self.i >= len(self.toks) or self.toks[self.i] != "{":
            return self.atom()
        self.i += 1
        depth, out = 1, []
        while self.i < len(self.toks):
            t = self.toks[self.i]
            self.i += 1
            if t == "{":
                depth += 1
                continue
            if t == "}":
                depth -= 1
                if depth == 0:
                    break
                continue
            if t.startswith("\\"):
                name = t[1:]
                t = GREEK.get(name) or SYMBOLS.get(name) or SPACES.get(name) or \
                    (" " if name == " " else name)
            out.append(t)
        return "".join(out)

    def optional(self):
        """[n] after \\sqrt."""
        if self.peek() == "[":
            self.take()
            s = self.expr(stop=("]", "}"))
            if self.peek() == "]":
                self.take()
            return s
        return None

    def script(self, base):
        """Attach any ^ and _ that follow an atom."""
        sub = sup = None
        while self.peek() in ("^", "_"):
            if self.take() == "^":
                sup = self.arg()
            else:
                sub = self.arg()
        big = base in ("∑", "∏", "∫", "∬", "∭", "∮")
        if big and (sub or sup):
            return self.limits(base, sub, sup) + " "
        return self.limits(base, sub, sup)

    def limits(self, base, sub, sup):
        if sub and sup and not (fits(sub, SUB) and fits(sup, SUP)):
            return base + "_" + wrap_if_needed(tight(sub)) + "^" + wrap_if_needed(tight(sup))
        if sub:
            base += small(sub, SUB, "_")
        if sup:
            base += small(sup, SUP, "^")
        return base

    def atom(self):
        t = self.take()
        if t is None:
            return ""
        if t == "{":
            s = self.expr()
            self.take()
            return s
        if t in ("}", "^", "_"):
            return ""
        if t == "&":
            return "\t"                             # cell break, used by environments
        if t == "-":
            return "−"                              # a real minus sign, not a hyphen
        if t == "'":
            return "′"
        if t in "=<>":
            return f" {t} "
        if t == "~":
            return " "
        if not t.startswith("\\"):
            return t
        return self.command(t[1:])

    def command(self, name):
        if name == "\\":
            return "\n"                             # row break
        if name in DROP:
            if name in ("left", "right", "middle", "bigl", "bigr", "big", "Big",
                        "bigg", "Bigg", "Bigl", "Bigr", "biggl", "biggr") and self.peek() == ".":
                self.take()                         # \left. is an invisible delimiter
            return ""
        if name == "not":
            nxt = self.atom().strip()               # \not\subseteq: slash through the next symbol
            return f" {NEGATED.get(nxt, nxt + chr(0x338))} "
        if name in SPACES:
            return SPACES[name]
        if name in GREEK:
            return GREEK[name]
        if name in SYMBOLS:
            return SYMBOLS[name]
        if name in RELATIONS:
            return f" {RELATIONS[name]} "
        if name in FUNCTIONS:
            return f" {name} "
        if name in ("text", "textrm", "textbf", "textit", "mbox", "mathrm", "operatorname"):
            return self.raw_text()                  # real text: its spaces matter
        if name in STYLE_1ARG:
            if name in ("displaystyle", "textstyle"):
                return ""
            return self.arg()
        if name in ACCENTS:
            a = self.arg()
            return a + ACCENTS[name] if len(a) == 1 else f"({a}){ACCENTS[name]}"
        if name in ("frac", "dfrac", "tfrac", "cfrac"):
            return fraction(self.arg(), self.arg())
        if name in ("binom", "dbinom", "tbinom"):
            n, k = self.arg(), self.arg()
            return f"C({n}, {k})"
        if name == "sqrt":
            n = self.optional()
            body = self.arg()
            root = {"3": "∛", "4": "∜"}.get(n, (small(n, SUP, "^") if n else "") + "√")
            return root + wrap_if_needed(body)
        if name == "begin":
            return self.environment(self.arg())
        if name in ("end",):
            self.arg()
            return ""
        if name in ("overbrace", "underbrace", "overset", "underset", "stackrel"):
            if name in ("overset", "underset", "stackrel"):
                self.arg()                          # the small label on top / below
            return self.arg()
        if name in ("pmod",):
            return f" (mod {self.arg()})"
        if name in ("color", "textcolor"):
            self.arg()
            return self.arg() if name == "textcolor" else ""
        return name                                 # unknown: show its name, not "\\"

    def environment(self, env):
        if env == "array" and self.peek() == "{":
            self.arg()                              # column spec like {cc}
        body = []
        while True:
            t = self.peek()
            if t is None:
                break
            if t == "\\end":
                self.take()
                self.arg()
                break
            body.append(self.script(self.atom()))
        text = "".join(body)
        rows = [r.strip() for r in text.split("\n")]
        rows = [r for r in rows if r.replace("\t", "").strip()]
        if env in MATRIX_BRACKETS:
            l, r = MATRIX_BRACKETS[env]
            cells = ["  ".join(c.strip() for c in row.split("\t")) for row in rows]
            return l + "; ".join(cells) + r
        if env in ("cases", "dcases", "rcases"):
            return "\n" + "\n".join("{ " + "  ".join(c.strip() for c in row.split("\t") if c.strip())
                                    for row in rows) + "\n"
        # aligned & co: each row on its own line, alignment marks dropped
        return "\n" + "\n".join(" ".join(row.replace("\t", "").split()) for row in rows) + "\n"


def fits(s, table):
    s = tight(s)
    return bool(s) and all(c in table for c in s)


def join_factors(items):
    """Glue atoms together. A fraction written right next to a letter, a number or a
    bracket is a product, so it gets parentheses: (1/x)y, not 1/xy."""
    out = []
    for k, it in enumerate(items):
        if isinstance(it, Frac) and "/" in it:
            before = "".join(items[:k]).rstrip(" ")
            after = "".join(items[k + 1:]).lstrip(" ")
            touches = (before and (before[-1].isalnum() or before[-1] in ")]")) or \
                      (after and (after[0].isalnum() or after[0] in "([√∛∜" or after[0] in GREEK.values()))
            if touches and not it.startswith("("):
                it = f"({it})"
        out.append(it)
    return "".join(out)


def tight(s):
    """Scripts are small: no spaces around = or + inside them (n=1, not n = 1)."""
    return " ".join(s.split()).replace(" = ", "=").replace(" < ", "<").replace(" > ", ">").strip()


def small(s, table, mark):
    """Superscript/subscript: use the Unicode small characters when ALL characters
    have one, else fall back to ^x or ^(…) so the meaning never changes."""
    s = tight(s)
    if s and all(c in table for c in s):
        return "".join(table[c] for c in s)
    return mark + wrap_if_needed(s)


def is_simple(s):
    """One 'unit' that needs no parentheses: a number, a single letter or symbol
    (maybe with sub/superscripts or an accent), or something already in brackets."""
    s = s.strip()
    if re.fullmatch(r"[0-9.]+", s):
        return True
    if re.fullmatch(r"\S[\u0300-\u036f\u20d0-\u20ff]*[⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻⁼ⁿⁱᵃˣʸᵏᵀ₀-ₜᵢⱼᵣᵤᵥ′]*", s):
        return True
    if len(s) >= 2 and s[0] + s[-1] in ("()", "[]", "⟨⟩", "||") and balanced(s[1:-1]):
        return True
    # one letter, then only bracket groups / scripts: f(x), L_(sc), g_(μν)(x)
    m = re.match(r"[^\W\d_][\u0300-\u036f\u20d0-\u20ff]*[⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻⁼ⁿⁱᵃˣʸᵏᵀ₀-ₜᵢⱼᵣᵤᵥ′]*", s)
    rest = s[m.end():] if m else None
    while rest:
        if rest[0] in "_^" and len(rest) > 1 and rest[1] != "(":
            rest = rest[2:]                         # ^T, _a
            continue
        if rest[0] in "_^":
            rest = rest[1:]
        if not rest.startswith("("):
            return False
        depth = 0
        for k, c in enumerate(rest):
            depth += (c == "(") - (c == ")")
            if depth == 0:
                break
        if depth:
            return False
        rest = rest[k + 1:]
    return rest == ""


def balanced(s):
    depth = 0
    for c in s:
        depth += c in "(["
        depth -= c in ")]"
        if depth < 0:
            return False
    return depth == 0


def wrap_if_needed(s):
    s = s.strip()
    return s if is_simple(s) else f"({s})"


def fraction(num, den):
    num, den = num.strip(), den.strip()
    if (num, den) in VULGAR:
        return VULGAR[(num, den)]                   # ½ is one character: no brackets needed
    # Leibniz notation reads fine without brackets: dp/dt, ∂f/∂x, d/dt
    if re.fullmatch(r"[d∂]\S*", num) and re.fullmatch(r"[d∂]\S*", den):
        return Frac(f"{num}/{den}")
    return Frac(f"{wrap_if_needed(num)}/{wrap_if_needed(den)}")


def tex_to_text(tex):
    """The public function. Returns one line, or several for aligned/cases."""
    out = unicodedata.normalize("NFC", Parser(tex).expr(stop=()))   # H + ̂  -> Ĥ
    lines = []
    for line in out.split("\n"):
        line = re.sub(r"[ \t]+", " ", line).strip()
        line = re.sub(r" ([,.;])", r"\1", line)        # "0 ," -> "0,"
        if line:
            lines.append(line)
    return "\n".join(lines)
