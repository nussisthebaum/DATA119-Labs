"""Convert a learnr tutorial .Rmd into a static student-version PDF (via pandoc + xelatex).

- Exercises -> labeled code boxes (starter code or blank lines)
- Hints kept; solutions, checks, setup and secret-word post_messages dropped
- question()/question_numeric() -> numbered multiple choice / short answer (no correct answers)
- Displayed (non-exercise) Python chunks are executed and their output is shown
"""
import ast, io, os, re, subprocess, sys, contextlib, traceback

src, out_pdf = sys.argv[1], sys.argv[2]
lab_dir = os.path.dirname(os.path.abspath(src))
text = open(src, encoding="utf-8").read()

# ---- YAML / title ----
m = re.match(r"---\n(.*?)\n---\n", text, re.S)
yaml = m.group(1) if m else ""
text = text[m.end():] if m else text
tm = re.search(r'^title:\s*"?(.*?)"?\s*$', yaml, re.M)
title = tm.group(1).strip() if tm else os.path.basename(src)
hm = re.search(r'tags\$h1\("([^"]+)"', text)
if hm:
    title = hm.group(1)

text = re.sub(r"<!--.*?-->", "", text, flags=re.S)

# ---- R string-arg parsing for quiz questions ----
def r_args(s):
    """Split the top-level args of an R call body into a list of strings."""
    args, depth, cur, i, q = [], 0, "", 0, None
    while i < len(s):
        c = s[i]
        if q:
            cur += c
            if c == "\\" and i + 1 < len(s):
                cur += s[i + 1]; i += 2; continue
            if c == q: q = None
        elif c in "\"'": q = c; cur += c
        elif c in "([{": depth += 1; cur += c
        elif c in ")]}": depth -= 1; cur += c
        elif c == "," and depth == 0: args.append(cur.strip()); cur = ""
        else: cur += c
        i += 1
    if cur.strip(): args.append(cur.strip())
    return args

def r_str(a):
    a = a.strip()
    if len(a) >= 2 and a[0] in "\"'" and a[-1] == a[0]:
        return a[1:-1].replace('\\"', '"').replace("\\'", "'").replace("\\\\", "\\")
    return None

def call_body(code, fname):
    i = code.find(fname + "(")
    if i < 0: return None
    i += len(fname) + 1; depth, q, j = 1, None, i
    while j < len(code):
        c = code[j]
        if q:
            if c == "\\": j += 2; continue
            if c == q: q = None
        elif c in "\"'": q = c
        elif c == "(": depth += 1
        elif c == ")":
            depth -= 1
            if depth == 0: return code[i:j]
        j += 1
    return None

qnum = [0]
def render_question(code):
    numeric = "question_numeric(" in code
    body = call_body(code, "question_numeric" if numeric else "question")
    if body is None: return ""
    args = r_args(body)
    qtext, answers, multi = None, [], False
    for a in args:
        if a.startswith("answer("):
            sub = r_args(call_body(a, "answer") or "")
            if sub and r_str(sub[0]) is not None:
                answers.append(r_str(sub[0]))
            if "correct = TRUE" in a.replace("correct=TRUE", "correct = TRUE"):
                multi_count = 1
        elif re.match(r"text\s*=", a):
            qtext = r_str(a.split("=", 1)[1])
        elif re.match(r"type\s*=", a) and "checkbox" in a:
            multi = True
        elif qtext is None and r_str(a) is not None and "=" not in a.split('"')[0]:
            qtext = r_str(a)
    ncorrect = len(re.findall(r"correct\s*=\s*TRUE", body))
    if ncorrect > 1: multi = True
    qnum[0] += 1
    out = [f"\n::: {{.quizbox}}\n**Question {qnum[0]}.** {qtext or ''}"]
    if multi and "apply" not in (qtext or ""): out[0] += " *(Select all that apply.)*"
    out.append("")
    if numeric or not answers:
        out.append("Answer: \\rule{6cm}{0.4pt}")
    else:
        out.append("\\\n".join(f"\\ensuremath{{\\square}} {a}" for a in answers))
    out.append(":::\n")
    return "\n".join(out)

# ---- Python execution (emulates knitr/reticulate output) ----
os.environ["MPLBACKEND"] = "Agg"
import warnings; warnings.filterwarnings("ignore")
ns = {"__name__": "__main__"}
fig_dir = os.path.splitext(os.path.abspath(out_pdf))[0] + "_figs"
fig_count = [0]
LAST_ERR = [None]

def _save_figs(figs):
    """Save any open matplotlib figures (and returned plotnine plots) to PNGs."""
    try:
        import matplotlib.pyplot as plt
    except Exception:
        return figs
    for num in plt.get_fignums():
        os.makedirs(fig_dir, exist_ok=True)
        fig_count[0] += 1
        p = os.path.join(fig_dir, f"fig{fig_count[0]}.png")
        plt.figure(num).savefig(p, dpi=150, bbox_inches="tight")
        figs.append(p)
    plt.close("all")
    return figs

def run_py(code, show, env=None):
    env = ns if env is None else env
    buf, figs = io.StringIO(), []
    cwd = os.getcwd(); os.chdir(lab_dir)
    LAST_ERR[0] = None
    try:
        tree = ast.parse(code)
        with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(io.StringIO()):
            for node in tree.body:
                if isinstance(node, ast.Expr):
                    v = eval(compile(ast.Expression(node.value), "<chunk>", "eval"), env)
                    if v is None or not show:
                        continue
                    if type(v).__name__ == "ggplot":  # plotnine
                        os.makedirs(fig_dir, exist_ok=True)
                        fig_count[0] += 1
                        p = os.path.join(fig_dir, f"fig{fig_count[0]}.png")
                        v.save(p, dpi=150, verbose=False); figs.append(p)
                    elif type(v).__module__.startswith("matplotlib"):
                        pass  # figure drawn below; don't print "<Axes ...>" reprs
                    elif isinstance(v, (list, tuple)) and v and all(type(x).__module__.startswith("matplotlib") for x in v):
                        pass
                    else:
                        print(v if hasattr(v, "to_string") else repr(v))
                else:
                    exec(compile(ast.Module([node], []), "<chunk>", "exec"), env)
    except Exception as e:
        LAST_ERR[0] = e
        if show:
            buf.write("".join(traceback.format_exception_only(type(e), e)))
    finally:
        os.chdir(cwd)
        if show:
            _save_figs(figs)
        else:
            try:
                import matplotlib.pyplot as plt; plt.close("all")
            except Exception:
                pass
    return buf.getvalue().rstrip("\n"), figs

def fmt_output(o, figs):
    s = ""
    if o.strip():
        s += f"\n```{{.output}}\n{o}\n```\n"
    for p in figs:
        s += f"\n![]({p}){{width=75%}}\n"
    return s

def opts(header):
    return header

# ---- Walk chunks ----
chunk_re = re.compile(r"^```\{(\w+)([^}]*)\}[ \t]*\n(.*?)^```[ \t]*$", re.S | re.M)
pieces, pos = [], 0
unnamed = [0]
import glob

def chunk_name(hdr):
    nm = re.match(r",?\s*([A-Za-z0-9_.\-]+)\s*(,|$)", hdr.strip()) if not hdr.strip().startswith(",") else None
    return nm.group(1) if nm and "=" not in nm.group(1) else ""

# Pre-pass: named python chunk code, their exercise.setup links, global setup chunks
py_code, py_setup, global_setup, all_names = {}, {}, [], set()
for cm in chunk_re.finditer(text):
    eng, hdr, code = cm.groups()
    nmx = chunk_name(hdr); all_names.add(nmx)
    if eng != "python":
        continue
    if nmx:
        py_code[nmx] = code
        sm = re.search(r"exercise\.setup\s*=\s*[\"']([^\"']+)[\"']", hdr)
        if sm: py_setup[nmx] = sm.group(1)
    if 'context="setup"' in hdr.replace(" ", ""):
        global_setup.append(code)

def setup_chain(nmx, seen=None):
    seen = seen or set()
    chain = []
    if nmx + "-setup" in py_code and nmx + "-setup" not in seen:
        seen.add(nmx + "-setup"); chain = setup_chain(nmx + "-setup", seen) + [py_code[nmx + "-setup"]]
    s = py_setup.get(nmx)
    if s and s in py_code and s not in seen:
        seen.add(s); chain = setup_chain(s, seen) + [py_code[s]] + chain
    return chain

def run_exercise(nmx, code):
    """Run an exercise cell like learnr does: fresh env = global setup + its setup chain."""
    env = dict(ns)  # reticulate shares one Python session, so start from document state
    for c in global_setup + setup_chain(nmx):
        run_py(c, False, env)
    return run_py(code, True, env)

all_chunks = list(chunk_re.finditer(text))

def asks_about_output(idx):
    """True if a quiz question asks about this cell's output (so showing it would give the answer away)."""
    cm = all_chunks[idx]
    prev_end = all_chunks[idx - 1].end() if idx > 0 else 0
    before = text[prev_end:cm.start()].strip().split("\n\n")[-1]  # paragraph right before the cell
    if re.search(r"what (will|would|do you think)|predict|guess|without running", before, re.I):
        return True
    for nxt in all_chunks[idx + 1:]:
        nname = chunk_name(nxt.group(2))
        if re.search(r"-(solution|check|code-check|hint(-\d+)?)$", nname):
            continue
        between = text[cm.end():nxt.start()]
        is_q = nxt.group(1) == "r" and re.search(r"^\s*question(_numeric)?\(", nxt.group(3), re.M)
        qhead = nxt.group(3)[:400]
        spoiler = re.search(r"what will|what would|result of running|output|without running|predict|error|return", qhead, re.I)
        return bool(is_q and spoiler) and len(between.strip()) < 400
    return False

for ci, cm in enumerate(all_chunks):
    pieces.append(text[pos:cm.start()])
    pos = cm.end()
    eng, hdr, code = cm.group(1), cm.group(2), cm.group(3)
    h = hdr.replace(" ", "")
    name = chunk_name(hdr)
    is_ex = "exercise=TRUE" in h
    hidden = "echo=FALSE" in h or "include=FALSE" in h or 'context="setup"' in h
    noeval = "eval=FALSE" in h

    if name.endswith("-solution") or name.endswith("-check") or name.endswith("-code-check"):
        continue
    if re.search(r"-hint(-\d+)?$", name):
        pieces.append(f"\n::: {{.hintbox}}\n**Hint**\n\n```{'python' if eng=='python' else ''}\n{code.rstrip()}\n```\n:::\n")
        continue
    if not name:
        unnamed[0] += 1
    if eng == "r":
        if re.search(r"^\s*question(_numeric)?\(", code, re.M) and not noeval:
            pieces.append(render_question(code))
        else:
            # R-generated figures can't be re-run here; reuse knitr's pre-rendered PNGs if present
            label = name or f"unnamed-chunk-{unnamed[0]}"
            for d in glob.glob(os.path.join(lab_dir, "*_files", "figure-html")):
                for png in sorted(glob.glob(os.path.join(d, f"{label}-*.png"))):
                    pieces.append(f"\n![]({png}){{width=85%}}\n")
                break
        continue
    if eng == "python":
        if is_ex:
            c = code.strip("\n")
            graded = any(f"{name}-{s}" in all_names for s in ("solution", "check", "code-check"))
            # Pre-filled cells with nothing to grade are demos: show their output like a normal cell
            if os.environ.get("RMD2PDF_DEBUG") and c.strip() and not graded and asks_about_output(ci):
                sys.stderr.write(f"[hidden-spoiler] {name}\n")
            if c.strip() and not graded and "..." not in c and not asks_about_output(ci):
                o, figs = run_exercise(name, c)
                if LAST_ERR[0] is not None and os.environ.get("RMD2PDF_DEBUG"):
                    sys.stderr.write(f"[{name}] {LAST_ERR[0]!r}\n")
                if o.strip() or figs:
                    pieces.append(f"\n```python\n{c}\n```\n" + fmt_output(o, figs))
                    continue
                # no output (e.g. just an import): leave it as a work cell for students
            if c.strip():
                pieces.append(f"\n::: {{.exbox}}\n**Exercise**\n\n```python\n{c}\n```\n:::\n")
            else:
                pieces.append("\n::: {.exbox}\n**Exercise** — write your code here:\n\n\\vspace{3.2cm}\n:::\n")
            continue
        if hidden:
            if not noeval:
                run_py(code, False)
            continue
        block = f"\n```python\n{code.rstrip()}\n```\n"
        if not noeval:
            o, figs = run_py(code, True)
            block += fmt_output(o, figs)
        pieces.append(block)
        continue
    # other engines (bash/sql): show code only
    if not hidden:
        pieces.append(f"\n```{eng}\n{code.rstrip()}\n```\n")
pieces.append(text[pos:])
body = "".join(pieces)

# hint divs written in raw HTML
body = re.sub(r'<div id="[^"]*-hint">\s*(.*?)\s*</div>', r"\n::: {.hintbox}\n\1\n:::\n", body, flags=re.S)
body = body.replace("😉","").replace("😔","")
body = re.sub(r"\n{3,}", "\n\n", body)

md = f"""---
title: "{title}"
subtitle: "DATA 118 Lab — Student Version"
geometry: margin=1in
fontsize: 11pt
mainfont: DejaVu Serif
monofont: DejaVu Sans Mono
colorlinks: true
header-includes:
  - \\usepackage[most]{{tcolorbox}}
  - \\usepackage{{amssymb}}
  - \\usepackage{{fvextra}}
  - \\DefineVerbatimEnvironment{{Highlighting}}{{Verbatim}}{{breaklines,breakanywhere,commandchars=\\\\\\{{\\}}}}
  - \\fvset{{breaklines,breakanywhere}}
---

{body}
"""
md_path = os.path.splitext(out_pdf)[0] + ".md"
open(md_path, "w", encoding="utf-8").write(md)
here = os.path.dirname(os.path.abspath(__file__))
subprocess.run(["pandoc", md_path, "-o", out_pdf, "--pdf-engine=xelatex",
                "--lua-filter", os.path.join(here, "boxes.lua"),
                "--highlight-style=tango", "--resource-path", lab_dir], check=True)
print("wrote", out_pdf, "questions:", qnum[0])
