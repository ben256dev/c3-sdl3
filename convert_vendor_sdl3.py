#!/usr/bin/env python3
"""Convert c3lang/vendor's sdl3.c3l to the naming style of this guide.

Usage: convert_vendor_sdl3.py VENDOR_SDL3_C3L SDL_INCLUDE_DIR OUT_DIR
       (update.sh runs this with the pinned vendor commit and writes sdl3/)

  VENDOR_SDL3_C3L  the libraries/sdl3.c3l directory of https://github.com/c3lang/vendor
  SDL_INCLUDE_DIR  the directory that holds SDL3/SDL.h (vendored/SDL/include, or any other SDL)
  OUT_DIR          where the converted library is written

What changes:
  module sdl3                     -> module sdl3::sdl, so calls are written sdl::create_window(...)
  sdl3::createGPUDevice(...)      -> sdl::create_gpu_device(...)   (functions: snake_case of the C name)
  SdlGPUDevice, SdlWindow         -> GPUDevice, Window             (types lose the Sdl prefix)
  enums, bitstructs, constdefs    -> constsets regenerated from the SDL headers:
                                       constset GPULoadOp : CInt { LOAD = 0, CLEAR = 1, DONT_CARE = 2 }
                                     Every member is the C name minus the prefix that all members share,
                                     and is followed by its C name in a comment. The values are printed by
                                     a C program compiled against SDL_INCLUDE_DIR, so they are SDL's own.
  functions SDL_INCLUDE_DIR lacks -> dropped (the vendor library may target a newer SDL)

Needs a C compiler (cc). Everything else is copied as it is.
"""
import os
import re
import subprocess
import sys
import tempfile

KEYWORDS = {"module", "import", "fn", "macro", "default", "any", "fault", "typeid", "alias", "struct",
            "union", "enum", "if", "else", "for", "while", "do", "switch", "case", "return", "break",
            "continue", "defer", "try", "catch", "const", "static", "extern", "inline", "assert", "foreach"}
# The submodules of the vendor library, and the prefix their C functions carry after SDL_.
# They become submodules of sdl3::sdl (sdl3::sdl::hid, ...), so they still see its types and it sees theirs.
SUBMODULE_PREFIX = {"sdl3::hid": "hid_", "sdl3::egl": "EGL_", "sdl3::sdlgl": "GL_", "sdl3::stdinc": ""}
# Type names that would be all upper case without the Sdl prefix. C3 reads those as constants.
TYPE_RENAMES = {"SdlGUID": "Guid", "SdlTLSID": "TlsId", "SdlMSG": "Msg"}
TYPE_C_NAMES = {"Guid": "SDL_GUID", "TlsId": "SDL_TLSID", "HIDDeviceInfo": "SDL_hid_device_info"}
# Functions that SDL only defines in its headers (as macros or inline functions), so the library has no
# symbol to link to. They become C3 macros.
HEADER_ONLY = {
    "SDL_Swap16": "macro ushort swap16(ushort x) => bits::bswap(x);",
    "SDL_Swap32": "macro uint swap32(uint x) => bits::bswap(x);",
    "SDL_Swap64": "macro ulong swap64(ulong x) => bits::bswap(x);",
    "SDL_SwapFloat": "macro float swap_float(float x) => bitcast(bits::bswap(bitcast(x, uint)), float);",
    "SDL_MostSignificantBitIndex32": "macro int most_significant_bit_index32(uint x) => x == 0 ? -1 : 31 - (int)x.clz();",
    "SDL_HasExactlyOneBitSet32": "macro bool has_exactly_one_bit_set32(uint x) => x != 0 && (x & (x - 1)) == 0;",
}

# Fields that SDL_INCLUDE_DIR has and the vendor library does not (it was written against another release),
# appended to the end of the struct. check_abi.py finds these as size mismatches.
STRUCT_ADDITIONS = {
    "PenProximityEvent": ["PenInputFlags pen_state;   /**< Complete pen input state at time of event (added in 3.4.16). */",
                          "PenDeviceType device_type; /**< The device type of the pen, if known (added in 3.4.18). */"],
    **{name: ["PenDeviceType device_type; /**< The device type of the pen, if known (added in 3.4.18). */"]
       for name in ("PenMotionEvent", "PenTouchEvent", "PenButtonEvent", "PenAxisEvent")},
}

# Vendor code that names a member which the regenerated constset calls differently.
MEMBER_FIXES = {}

# Vendor types whose constants in C are not "SDL_<name>": (C type, C constants or a #define prefix).
EXTRA = {
    "SdlHIDBusType": ("SDL_hid_bus_type", None),
    "SdlJoystickHat": ("Uint8", "SDL_HAT_"),
    "SdlRendererVSync": ("int", "SDL_RENDERER_VSYNC_"),
    "SdlWindowSurfaceVSync": ("int", "SDL_WINDOW_SURFACE_VSYNC_"),
    # The effect types and the features of SDL_GetHapticFeatures(), without the direction types
    # (HapticDirectionType) and SDL_HAPTIC_INFINITY.
    "SdlHapticEffects": ("Uint32", ["SDL_HAPTIC_" + n for n in (
        "CONSTANT SINE SQUARE TRIANGLE SAWTOOTHUP SAWTOOTHDOWN RAMP SPRING DAMPER INERTIA FRICTION "
        "LEFTRIGHT CUSTOM GAIN AUTOCENTER STATUS PAUSE").split()]),
}

DECL_RE = re.compile(r"^(enum|bitstruct|constdef)\s+(\w+)\s*(?::\s*([^{]+?))?\s*\{.*?^\}[ \t]*\n?", re.S | re.M)


def snake(name):
    """CreateGPUDevice -> create_gpu_device, LoadPNG_IO -> load_png_io."""
    s = re.sub(r"([A-Z]+)([A-Z][a-z])", r"\1_\2", name)
    s = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", s)
    return s.lower()


def strip_c_comments(text):
    text = re.sub(r"/\*.*?\*/", " ", text, flags=re.S)
    return re.sub(r"//[^\n]*", "", text)


def split_top_level(body):
    """Split an enum body at the commas that are not inside parentheses."""
    items, depth, cur = [], 0, ""
    for ch in body:
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
        if ch == "," and depth == 0:
            items.append(cur)
            cur = ""
        else:
            cur += ch
    items.append(cur)
    return [i.strip() for i in items if i.strip()]


def parse_headers(include_dir):
    """Return ({C type: [member C names]}, {C type: 'enum' | 'flags'}, {SDL function names}, [#defines])."""
    members, kinds, functions, defines = {}, {}, set(), []
    hdir = os.path.join(include_dir, "SDL3")
    for fname in sorted(os.listdir(hdir)):
        if not fname.endswith(".h"):
            continue
        raw = open(os.path.join(hdir, fname), encoding="utf-8", errors="replace").read()
        functions.update(re.findall(r"SDLCALL\s+(SDL_\w+)\s*\(", raw))
        text = strip_c_comments(raw)
        defines += re.findall(r"^\s*#define\s+(SDL\w*)[ \t]+\S", text, re.M)

        for m in re.finditer(r"typedef\s+enum\s+(SDL_\w+)\s*\{(.*?)\}\s*(\w+)\s*;", text, re.S):
            body = "\n".join(l for l in m.group(2).splitlines() if not l.strip().startswith("#"))
            names = []
            for item in split_top_level(body):
                name = re.match(r"(\w+)", item).group(1)
                if name not in names:
                    names.append(name)
            members[m.group(3)] = names
            kinds[m.group(3)] = "enum"

        # Flag types: "typedef Uint32 SDL_InitFlags;" followed by its #defines.
        lines = text.splitlines()
        for i, line in enumerate(lines):
            t = re.match(r"\s*typedef\s+(?:Uint8|Uint16|Uint32|Uint64|Sint32|int)\s+(SDL_\w+)\s*;", line)
            if not t:
                continue
            names = []
            for nxt in lines[i + 1:]:
                s = nxt.strip()
                d = re.match(r"#define\s+(SDL\w*)(\s|$)", s)
                if d:
                    # Stop at defines that only share "SDL_" with the flags (SDL_WINDOWPOS_* after SDL_WINDOW_*)
                    if names:
                        common = os.path.commonprefix(names + [d.group(1)])
                        if common[: common.rfind("_") + 1] in ("SDL_", ""):
                            break
                    names.append(d.group(1))
                elif s == "" or s.startswith(("#if", "#else", "#elif", "#endif", "#define")):
                    continue
                else:
                    break
            if names:
                members[t.group(1)] = names
                kinds[t.group(1)] = "flags"
    return members, kinds, functions, defines


def c_values(include_dir, types):
    """Compile and run a C program that prints the size, signedness and member values of each type.
    types: {key: (C type, [C constant names])}"""
    c = ["#include <SDL3/SDL.h>", "#include <stdio.h>", "int main(void) {"]
    for key, (ctype, names) in types.items():
        c.append(f'\tprintf("T {key} %zu %d\\n", sizeof({ctype}), ({ctype})-1 < 0);')
        for n in names:
            c.append(f'\tif (({ctype})-1 < 0) printf("V {key} {n} %lld\\n", (long long)({ctype})({n}));')
            c.append(f'\telse printf("V {key} {n} %llu\\n", (unsigned long long)({ctype})({n}));')
    c.append("\treturn 0;\n}")
    with tempfile.TemporaryDirectory() as tmp:
        src, exe = os.path.join(tmp, "values.c"), os.path.join(tmp, "values")
        open(src, "w").write("\n".join(c) + "\n")
        subprocess.run(["cc", "-I", include_dir, src, "-o", exe], check=True)
        out = subprocess.run([exe], check=True, capture_output=True, text=True).stdout
    info, values = {}, {}
    for line in out.splitlines():
        parts = line.split()
        if parts[0] == "T":
            info[parts[1]] = (int(parts[2]), parts[3] == "1")
        else:
            values.setdefault(parts[1], {})[parts[2]] = int(parts[3])
    return info, values


def member_names(c_names, type_name):
    """Strip the prefix that all names share, at a '_' boundary.

    A name that would start with a digit gets the first letter of the last word of the type's name,
    as in amaroklopcic's c3-sdl-bindings: GPUTextureType's SDL_GPU_TEXTURETYPE_2D is T2D (and _CUBE is CUBE),
    GPUSampleCount's SDL_GPU_SAMPLECOUNT_4 is C4. Keycodes all get KEY_ (SDLK_A is KEY_A, SDLK_0 is KEY_0)."""
    prefix = os.path.commonprefix(c_names)
    if len(c_names) == 1:
        prefix = c_names[0]
    prefix = prefix[: prefix.rfind("_") + 1]
    # A name that is all prefix (SDL_EVENT_ and SDL_EVENT_X can't happen, but a lone member can) keeps a word.
    while prefix and any(n[len(prefix):] == "" for n in c_names):
        prefix = prefix[: prefix[:-1].rfind("_") + 1]
    last_word = re.search(r"([A-Z]+[a-z0-9]*|[a-z]+)$", type_name).group(1)
    names = []
    for n in c_names:
        m = n[len(prefix):].upper()
        if type_name == "Keycode":
            m = "KEY_" + m
        elif m[0].isdigit():
            m = last_word[0].upper() + m
        names.append(m)
    return names


def backing_type(kind, size, signed, max_value):
    # C enums are int, unless a value does not fit (GCC calls them unsigned when no value is negative).
    if kind == "enum" and size == 4:
        return "CUInt" if max_value > 0x7FFFFFFF else "CInt"
    return {(1, False): "char", (1, True): "ichar", (2, False): "ushort", (2, True): "short",
            (4, False): "uint", (4, True): "int", (8, False): "ulong", (8, True): "long"}[(size, signed)]


def constset_text(name, key, kind, info, values, c_names):
    size, signed = info[key]
    names = member_names(c_names, name)
    width = max(len(n) for n in names)
    vals = [values[key][cn] for cn in c_names]
    # 0, 1, 2, ... in decimal; flags, masks and other values in hex.
    sequential = sorted(vals) == list(range(len(vals))) or min(vals) < 0
    # Flag types take a plain 0 too (@constinit), like SDL_CreateWindow(title, w, h, 0) in C.
    attr = " @constinit" if kind == "flags" else ""
    lines = [f"constset {name} : {backing_type(kind, size, signed, max(vals))}{attr}", "{"]
    for n, cn, v in zip(names, c_names, vals):
        if sequential:
            vs = str(v)
        else:
            vs = f"0x{v:0{max(2, size * 2)}X}" if kind == "flags" else f"0x{v:X}"
        lines.append(f"\t{n.ljust(width)} = {vs}, // {cn}")
    lines.append("}")
    return "\n".join(lines) + "\n"


WIKI = "https://wiki.libsdl.org/SDL3/"


def parse_docs(include_dir):
    """SDL's doc comments: ({declared C name: comment text}, {constant C name: one-line text})."""
    decl_docs, member_docs = {}, {}
    hdir = os.path.join(include_dir, "SDL3")
    decl_patterns = [
        r"extern\s+SDL_DECLSPEC\b[^;{]*?\bSDLCALL\s+(SDL_\w+)\s*\(",
        r"typedef\s+(?:struct|union|enum)\s+(SDL_\w+)\b",
        r"typedef\s[^;{]*?\(\s*SDLCALL\s*\*\s*(SDL_\w+)\s*\)",
        r"typedef\s[^;{(]*?\b(SDL_\w+)\s*;",
        r"#define\s+(SDL\w*)\b",
    ]
    for fname in sorted(os.listdir(hdir)):
        if not fname.endswith(".h"):
            continue
        raw = open(os.path.join(hdir, fname), encoding="utf-8", errors="replace").read()
        for m in re.finditer(r"/\*\*(?!<)(.*?)\*/[ \t]*\n", raw, re.S):
            after = raw[m.end():m.end() + 600]
            for pat in decl_patterns:
                d = re.match(r"\s*" + pat, after, re.S)
                if d:
                    decl_docs.setdefault(d.group(1), m.group(1))
                    break
        for m in re.finditer(r"^[ \t]*(?:#define[ \t]+)?(SDL\w*)\b[^\n]*?/\*\*<(.*?)\*/", raw, re.S | re.M):
            text = " ".join(l.strip(" *") for l in m.group(2).splitlines()).strip()
            if text:
                member_docs.setdefault(m.group(1), text)
    return decl_docs, member_docs


def doc_lines(raw):
    return [re.sub(r"^[ \t]*\*[ \t]?", "", l).rstrip() for l in raw.strip("\n").splitlines()]


def render_doc(cname, raw, kind, refs):
    """A C3 doc comment in the layout of amaroklopcic's c3-sdl-bindings."""
    body, params, sections, sa = [], [], {}, []
    current_param = None
    current = None  # the list whose last item a continuation line extends
    for line in doc_lines(raw):
        t = re.match(r"\s*\\(\w+)\s*(.*)", line)
        if t:
            tag, rest = t.groups()
            if tag == "param":
                name, _, text = rest.partition(" ")
                params.append((name, text.strip()))
                current = None
                current_param = len(params) - 1
                continue
            current_param = None
            if tag == "sa":
                sa.append(rest.strip())
                current = None
            else:
                key = {"returns": "Return Value", "return": "Return Value", "since": "Version",
                       "threadsafety": "Thread Safety"}.get(tag, "Remarks")
                sections.setdefault(key, []).append(rest.strip())
                current = sections[key]
        elif line.strip() and (current is not None or (params and current_param is not None)):
            if current is not None:
                current[-1] += " " + line.strip()
            else:
                name, text = params[current_param]
                params[current_param] = (name, text + " " + line.strip())
        else:
            current, current_param = None, None
            body.append(line)
    while body and not body[-1].strip():
        body.pop()
    paragraphs = "\n".join(body).strip().split("\n\n")
    summary, remarks = paragraphs[0], [p for p in paragraphs[1:] if p.strip()]
    if "Remarks" in sections:
        remarks += sections.pop("Remarks")

    def cap(text):
        return text[:1].upper() + text[1:]

    out = [summary, "", f"Linked From: [{cname}]({WIKI}{cname})"]
    if params:
        out += ["___", "### Parameters"] + [f"`{n}` : {cap(t)}" for n, t in params]
    for key in ("Return Value",):
        if key in sections:
            out += ["___", f"### {key}"] + [cap(t) for t in sections[key]]
    if remarks:
        out += ["___", "### Remarks"] + "\n\n".join(remarks).splitlines()
    for key in ("Thread Safety", "Version"):
        if key in sections:
            out += ["___", f"### {key}"] + sections[key]
    if sa:
        out += ["___", "### See Also"] + [f"- [{x}]({WIKI}{x})" for x in sa]
    text = "\n".join(out)
    # SDL_GetError() -> `sdl::get_error()`, for the functions these bindings have
    text = re.sub(r"`?\b(SDL_\w+)\(\)`?", lambda m: f"`{refs[m.group(1)]}()`" if m.group(1) in refs else m.group(0), text)
    return safe_doc(text)


def safe_doc(text):
    """Keep the text from ending the comment or being read as a contract (@param, @require...)."""
    text = text.replace("*>", "* >")
    return "\n".join((" " + l) if l.lstrip().startswith("@") else l for l in text.splitlines())


def add_docs(out_dir, include_dir):
    """Put SDL's documentation on every function, type and constant that SDL documents."""
    decl_docs, member_docs = parse_docs(include_dir)
    texts = {f: open(os.path.join(out_dir, f)).read() for f in os.listdir(out_dir) if f.endswith(".c3i")}
    refs = {}
    for t in texts.values():
        module = "sdl"
        for line in t.splitlines():
            mm = re.match(r"module\s+([\w:]+)", line)
            if mm:
                module = mm.group(1).split("::")[-1]
            fm = re.match(r"extern fn .*?\b(\w+)\s*\(.*@cname\(\"(SDL_\w+)\"\)", line)
            if fm:
                refs[fm.group(2)] = f"{module}::{fm.group(1)}"
    by_norm = {}
    for cname in decl_docs:
        by_norm.setdefault(cname[4:].replace("_", "").lower(), cname)
    counts = {"function": 0, "type": 0, "constant": 0}
    for fname, t in texts.items():
        out = []
        lines = t.splitlines()
        for i, line in enumerate(lines):
            prev = out[-1].strip() if out else ""
            documented = prev.endswith("*>")
            fm = re.match(r"extern fn .*@cname\(\"(\w+)\"\)", line)
            tm = re.match(r"(?:struct|union|typedef|alias|constset)\s+([A-Z]\w*)\b", line)
            cm = re.match(r"(\s+)[A-Z][A-Z0-9_]*\s*=.*//\s*(SDL\w*)\s*$", line)
            if fm and not documented and fm.group(1) in decl_docs:
                out += ["<*"] + render_doc(fm.group(1), decl_docs[fm.group(1)], "function", refs).splitlines() + ["*>"]
                counts["function"] += 1
            elif tm and not documented:
                key = TYPE_C_NAMES.get(tm.group(1), "SDL_" + tm.group(1))
                key = key if key in decl_docs else by_norm.get(tm.group(1).replace("_", "").lower())
                if key:
                    out += ["<*"] + render_doc(key, decl_docs[key], "type", refs).splitlines() + ["*>"]
                    counts["type"] += 1
            elif cm and cm.group(2) in member_docs:
                out.append(f"{cm.group(1)}<* {safe_doc(member_docs[cm.group(2)])} *>")
                counts["constant"] += 1
            out.append(line)
        open(os.path.join(out_dir, fname), "w").write("\n".join(out) + "\n")
    return counts


def check_member_references(out_dir):
    """Every Type.MEMBER in the output must name a member of that constset."""
    texts = {f: open(os.path.join(out_dir, f)).read() for f in os.listdir(out_dir) if f.endswith(".c3i")}
    sets = {}
    for t in texts.values():
        for name, body in re.findall(r"^constset (\w+)[^{]*\{(.*?)^\}", t, re.S | re.M):
            sets[name] = set(re.findall(r"^\s*([A-Z][A-Z0-9_]*)\s*=", body, re.M))
    bad = [f"{f}: {typ}.{mem}" for f, t in texts.items()
           for typ, mem in re.findall(r"\b([A-Z]\w*[a-z]\w*)\.([A-Z][A-Z0-9_]+)\b", t)
           if typ in sets and mem not in sets[typ]]
    if bad:
        sys.exit("Unknown constset members (add them to MEMBER_FIXES):\n  " + "\n  ".join(bad))


def c_strings(include_dir):
    """Find where SDL's headers use C strings.

    Returns ({function: (return is a string, [parameter is a const string, ...])},
             {normalized struct name: {field names that are strings}}).
    The vendor library writes every char* as char*, which C3's formatting prints as an address.
    """
    functions, fields = {}, {}
    hdir = os.path.join(include_dir, "SDL3")
    for fname in sorted(os.listdir(hdir)):
        if not fname.endswith(".h"):
            continue
        text = strip_c_comments(open(os.path.join(hdir, fname), encoding="utf-8", errors="replace").read())
        for m in re.finditer(r"extern\s+SDL_DECLSPEC\s+(.*?)\bSDLCALL\s+(SDL_\w+)\s*\(", text, re.S):
            depth, i = 1, m.end()
            while depth:
                depth += {"(": 1, ")": -1}.get(text[i], 0)
                i += 1
            params = text[m.end():i - 1]
            # Drop SDL's annotation macros: SDL_PRINTF_FORMAT_STRING, SDL_OUT_Z_CAP(maxlen), ...
            params = re.sub(r"\bSDL_[A-Z_]+\([^()]*\)|\bSDL_[A-Z_]+_STRING\b", " ", params)
            ret_type = re.sub(r"\bSDL_[A-Z_]+\b", " ", m.group(1))  # SDL_MALLOC and the like
            ret = re.match(r"\s*(const\s+)?char\s*\*", ret_type) is not None
            const_params = [re.match(r"\s*const\s+char\s*\*", p) is not None for p in split_top_level(params)]
            functions[m.group(2)] = (ret, const_params)
        for m in re.finditer(r"typedef\s+struct\s+(SDL_\w+)\s*\{(.*?)\}\s*\1\s*;", text, re.S):
            names = set(re.findall(r"^\s*(?:const\s+)?char\s*\*[\s*]*(?:const\s+)?(\w+)\s*;", m.group(2), re.M))
            if names:
                fields[m.group(1)[4:].replace("_", "").lower()] = names
    return functions, fields


def string_types(text, c_functions, c_fields):
    """char* -> ZString for returned strings, const char* parameters and string fields."""
    def zstring(t):
        return re.sub(r"^char\*(\**)", lambda m: "ZString" + m.group(1), t)

    def fix_extern(m):
        line = m.group(0)
        fm = re.match(r"(extern fn )(\S+)( \w+\()(.*)(\)\s*@cname\(\"(\w+)\"\).*)", line)
        if not fm or fm.group(6) not in c_functions:
            return line
        ret_string, const_params = c_functions[fm.group(6)]
        ret = zstring(fm.group(2)) if ret_string else fm.group(2)
        params = split_top_level(fm.group(4))
        if len(params) == len(const_params):
            params = [zstring(p) if c else p for p, c in zip(params, const_params)]
        return fm.group(1) + ret + fm.group(3) + ", ".join(params) + fm.group(5)
    text = re.sub(r"^extern fn .*$", fix_extern, text, flags=re.M)

    def fix_struct(m):
        names = c_fields.get(m.group(1).lower(), set())
        return re.sub(r"^(\s*)char\*(\**)(\s+)(\w+)(\s*;)",
                      lambda f: f"{f.group(1)}ZString{f.group(2)}{f.group(3)}{f.group(4)}{f.group(5)}"
                      if f.group(4) in names else f.group(0), m.group(0), flags=re.M)
    return re.sub(r"^struct (\w+)\n\{.*?^\}", fix_struct, text, flags=re.S | re.M)


def main():
    vendor_dir, include_dir, out_dir = sys.argv[1:4]
    files = {f: open(os.path.join(vendor_dir, f)).read() for f in sorted(os.listdir(vendor_dir)) if f.endswith(".c3i")}
    header_members, header_kinds, header_functions, header_defines = parse_headers(include_dir)
    c_functions, c_fields = c_strings(include_dir)
    for name, (ctype, consts) in EXTRA.items():
        if consts is None:
            header_members[name], header_kinds[name] = header_members[ctype], header_kinds[ctype]
        else:
            if isinstance(consts, str):
                consts = list(dict.fromkeys(d for d in header_defines if d.startswith(consts)))
            header_members[name], header_kinds[name] = consts, "flags"
    report = []

    # 1. Which enums, bitstructs and constdefs get regenerated from the headers.
    regen = {}
    for text in files.values():
        for m in DECL_RE.finditer(text):
            kw, name, base = m.group(1), m.group(2), (m.group(3) or "").strip()
            if kw == "constdef" and base in ("ZString", "String"):
                continue  # property names: strings, kept as they are
            ctype = "SDL_" + name[3:] if name.startswith("Sdl") else "SDL_" + name
            if name in EXTRA:
                regen[name] = name
            elif ctype in header_members:
                regen[name] = ctype
            else:
                report.append(f"kept as written (no C type {ctype} in the headers): {kw} {name}")
    info, values = c_values(include_dir, {key: (EXTRA[key][0] if key in EXTRA else key, header_members[key])
                                          for key in regen.values()})

    # 2. Type renames: drop the Sdl prefix.
    type_map = {}
    for text in files.values():
        for name in re.findall(r"^(?:struct|union|typedef|alias|enum|bitstruct|constdef)\s+(Sdl\w+)", text, re.M):
            type_map[name] = TYPE_RENAMES.get(name, name[3:])

    # 3. Function and macro renames.
    fn_map, dropped = {}, []
    for text in files.values():
        module = "sdl3"
        for line in text.splitlines():
            mm = re.match(r"module\s+([\w:]+)", line)
            if mm:
                module = mm.group(1)
            fm = re.match(r"extern fn .*?\b(\w+)\s*\(.*@cname\(\"(\w+)\"\)", line)
            if fm:
                old, cname = fm.groups()
                if cname.startswith("SDL_") and cname not in header_functions and cname not in HEADER_ONLY:
                    dropped.append(cname)
                base = cname[4:] if cname.startswith("SDL_") else cname
                sub = SUBMODULE_PREFIX.get(module, "")
                if sub and base.startswith(sub):
                    base = base[len(sub):]
                new = snake(base)
                if new in KEYWORDS:
                    new += "_"
                if old != new:
                    if fn_map.get(old, new) != new:
                        sys.exit(f"{old} would be renamed to both {fn_map[old]} and {new}")
                    fn_map[old] = new
            mac = re.match(r"macro\s+(?:\w+\*?\s+)?([a-z]\w*)\s*\(", line)
            if mac and re.search(r"[A-Z]", mac.group(1)):
                old = mac.group(1)
                fn_map[old] = snake(old[0].upper() + old[1:])

    # 4. Rewrite every file.
    os.makedirs(out_dir, exist_ok=True)
    for fname, text in files.items():
        def regen_block(m):
            name = m.group(2)
            if name not in regen:
                return m.group(0).replace("constdef", "constset", 1)
            ctype = regen[name]
            return constset_text(type_map.get(name, name), ctype, header_kinds[ctype], info, values,
                                 header_members[ctype])
        text = DECL_RE.sub(regen_block, text)
        text = re.sub(r"^constdef\b", "constset", text, flags=re.M)
        # Drop the functions the headers don't have, and turn the header-only ones into macros.
        lines = []
        for l in text.splitlines(True):
            cm = re.search(r'^extern fn .*@cname\("(\w+)"\)', l)
            if cm and cm.group(1) in dropped:
                continue
            if cm and cm.group(1) in HEADER_ONLY:
                l = HEADER_ONLY[cm.group(1)] + "\n"
            lines.append(l)
        text = "".join(lines)
        if "bits::bswap" in text:
            text = re.sub(r"^(module [\w:]+;\n)", r"\1import std::bits;\n", text, count=1, flags=re.M)
        text = re.sub(r"\b(Sdl\w+)\b", lambda m: type_map.get(m.group(1), m.group(1)), text)
        text = re.sub(r"\b([a-z]\w*)\b(?=\s*\()", lambda m: fn_map.get(m.group(1), m.group(1)), text)
        text = re.sub(r"(::)([a-z]\w*)\b", lambda m: m.group(1) + fn_map.get(m.group(2), m.group(2)), text)
        text = re.sub(r"^module sdl3;", "module sdl3::sdl;", text, flags=re.M)
        text = re.sub(r"\bsdl3::(hid|egl|sdlgl|stdinc)\b", r"sdl3::sdl::\1", text)
        # C3 constsets have no ordinal: the value is the number.
        text = re.sub(r"\b([A-Z]\w*\.[A-Z_0-9]+)\.ordinal\b", r"(usz)\1", text)
        text = string_types(text, c_functions, c_fields)
        for old, new in MEMBER_FIXES.items():
            text = text.replace(old, new)
        for struct, fields in STRUCT_ADDITIONS.items():
            text = re.sub(rf"(^struct {struct}\n\{{.*?)(^\}})",
                          lambda m: m.group(1) + "".join(f"\t{f}\n" for f in fields) + m.group(2),
                          text, flags=re.S | re.M)
        header = ("// Generated by convert_vendor_sdl3.py (github.com/ben256dev/c3-sdl3) from c3lang/vendor's sdl3.c3l and the SDL headers.\n"
                  "// Do not edit by hand: run update.sh. MIT licensed, see LICENSE in this directory.\n")
        open(os.path.join(out_dir, fname), "w").write(header + text)
    docs = add_docs(out_dir, include_dir)
    check_member_references(out_dir)

    for line in report:
        print(line, file=sys.stderr)
    print(f"{len(regen)} constsets regenerated from the headers, {len(type_map)} types and "
          f"{len(fn_map)} functions/macros renamed, {len(HEADER_ONLY)} header-only functions made into macros, "
          f"{len(dropped)} functions dropped (not in these headers): {' '.join(dropped)}; documented "
          f"{docs['function']} functions, {docs['type']} types and {docs['constant']} constants", file=sys.stderr)


if __name__ == "__main__":
    main()
