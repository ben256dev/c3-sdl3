#!/usr/bin/env python3
"""Check the converted SDL3 library against SDL's own headers.

Usage: check_abi.py LIB_DIR SDL_DIR   (check_abi.sh runs it on sdl3/ and vendored/SDL)

  LIB_DIR     the converted library (made by convert_vendor_sdl3.py)
  SDL_DIR     an SDL source tree or install: anything with include/SDL3/SDL.h

1. A C3 program lists, through reflection, the size of every struct and union in the library and the
   offset of each of their fields, and the value of every constset member that names its C constant
   in a comment ("CLEAR = 1, // SDL_GPU_LOADOP_CLEAR").
2. A C program prints the same things from SDL's headers.
3. Any line that differs is a binding that disagrees with SDL. Anything the C side can't find
   (a type or field that is named differently in C) is listed as unchecked.
4. Every function must take as many parameters as its C prototype.
"""
import os
import re
import subprocess
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from convert_vendor_sdl3 import c_strings, split_top_level  # noqa: E402

# Library type names whose C name is not SDL_<name>.
C_TYPE_NAMES = {"Guid": "SDL_GUID", "TlsId": "SDL_TLSID", "Msg": "MSG", "HIDDeviceInfo": "SDL_hid_device_info"}
# Library field names that differ from the C field names: "Type.field" or, for every type, "field".
C_FIELD_NAMES = {"window_id": "windowID", "PixelFormatDetails.bytesperpixel": "bytes_per_pixel"}
# C3 field names must start with a lower case letter, so these C fields lost their capital.
CAPITALIZED_IN_C = {"VirtualJoystickDesc": {"update", "setPlayerIndex", "rumble", "rumbleTriggers", "setLED",
                                            "sendEffect", "setSensorsEnabled", "cleanup"},
                    "PixelFormatDetails": {"rmask", "gmask", "bmask", "amask", "rbits", "gbits", "bbits",
                                           "abits", "rshift", "gshift", "bshift", "ashift"}}


def c_field(struct, field):
    if f"{struct}.{field}" in C_FIELD_NAMES:
        return C_FIELD_NAMES[f"{struct}.{field}"]
    if field in C_FIELD_NAMES:
        return C_FIELD_NAMES[field]
    if field in CAPITALIZED_IN_C.get(struct, set()):
        return field[0].upper() + field[1:]
    return field.rstrip("_")


def run(cmd, **kw):
    return subprocess.run(cmd, capture_output=True, text=True, **kw)


def main():
    lib_dir, prefix = os.path.abspath(sys.argv[1]), os.path.abspath(sys.argv[2])
    files = sorted(os.path.join(lib_dir, f) for f in os.listdir(lib_dir) if f.endswith(".c3i"))
    structs, consts = [], []  # (module, name), (module, type, member, C name)
    for f in files:
        module = None
        for line in open(f):
            m = re.match(r"module\s+([\w:]+)", line)
            if m:
                module = m.group(1)
            m = re.match(r"(?:struct|union)\s+([A-Z]\w*)\b", line)
            if m:
                structs.append((module, m.group(1)))
        text = open(f).read()
        module = re.search(r"^module\s+([\w:]+)", text, re.M).group(1)
        for name, body in re.findall(r"^constset (\w+)[^{]*\{(.*?)^\}", text, re.S | re.M):
            for member, cname in re.findall(r"^\s*([A-Z][A-Z0-9_]*)\s*=.*//\s*(SDL\w*)\s*$", body, re.M):
                consts.append((module, name, member, cname))
    modules = sorted({m for m, _ in structs} | {c[0] for c in consts})

    with tempfile.TemporaryDirectory() as tmp:
        # 1. The C3 side.
        c3 = ["module check;", "import std::io, " + ", ".join(modules) + ";", "fn void main()", "{"]
        for module, name in structs:
            q = f"{module.split('::')[-1]}::{name}"
            c3.append(f'\tio::printfn("{name} size %d", {q}::size);')
            c3.append(f"\t$foreach $m : {q}::members:")
            c3.append(f'\t\tio::printfn("{name}.%s %d", $m.name, $m.offset);')
            c3.append("\t$endforeach")
        for module, name, member, cname in consts:
            q = f"{module.split('::')[-1]}::{name}"
            c3.append(f'\tio::printfn("{name}.{member} {cname} %d", (long){q}.{member});')
        c3.append("}")
        open(os.path.join(tmp, "check.c3"), "w").write("\n".join(c3) + "\n")
        r = run(["c3c", "compile", "-o", os.path.join(tmp, "check_c3"), os.path.join(tmp, "check.c3")] + files,
                cwd=tmp)
        if r.returncode:
            sys.exit("The C3 side did not compile:\n" + r.stdout + r.stderr)
        c3_lines = run([os.path.join(tmp, "check_c3")], check=True).stdout.splitlines()

        # 2. The C side, made from what the C3 side listed.
        c_body = []
        for line in c3_lines:
            key, rest = line.split(" ", 1)
            if rest.startswith("size "):
                ctype = C_TYPE_NAMES.get(key, "SDL_" + key)
                c_body.append(f'printf("{key} size %zu\\n", sizeof({ctype}));')
            elif "." in key and not rest.split()[0].startswith("SDL"):
                name, field = key.split(".", 1)
                ctype = C_TYPE_NAMES.get(name, "SDL_" + name)
                cfield = c_field(name, field)
                c_body.append(f'printf("{key} %zu\\n", offsetof({ctype}, {cfield}));')
            else:
                cname = rest.split()[0]
                c_body.append(f'printf("{key} {cname} %lld\\n", (long long)({cname}));')
        head = ["#include <SDL3/SDL.h>", "#include <stdio.h>", "#include <stddef.h>", "int main(void) {"]
        unchecked = []
        c_src = os.path.join(tmp, "check.c")
        # Lines that don't compile (a type or field named differently in C) are dropped and reported.
        while True:
            open(c_src, "w").write("\n".join(head + c_body + ["return 0;", "}"]) + "\n")
            r = run(["cc", "-I", os.path.join(prefix, "include"), c_src, "-o", os.path.join(tmp, "check_c")])
            if r.returncode == 0:
                break
            bad = {int(n) - len(head) - 1 for n in re.findall(r"check\.c:(\d+):\d+: error", r.stderr)}
            if not bad:
                sys.exit("The C side did not compile:\n" + r.stderr)
            unchecked += [re.search(r'printf\("(\S+)', c_body[i]).group(1) for i in sorted(bad)]
            c_body = [l for i, l in enumerate(c_body) if i not in bad]
        c_lines = set(run([os.path.join(tmp, "check_c")], check=True).stdout.splitlines())

    # 4. Parameter counts, against the prototypes in the headers.
    c_functions, _ = c_strings(os.path.join(prefix, "include"))
    fn_checked, fn_wrong, bound = 0, [], set()
    for f in files:
        for line in open(f):
            m = re.match(r"extern fn \S+ \w+\((.*)\)\s*@cname\(\"(\w+)\"\)", line)
            if m:
                bound.add(m.group(2))
            if not m or m.group(2) not in c_functions:
                continue
            c3_count = len(split_top_level(m.group(1)))
            c_params = c_functions[m.group(2)][1]
            fn_checked += 1
            if c3_count != len(c_params) and not (c3_count == 0 and len(c_params) == 1):
                fn_wrong.append(f"{m.group(2)}: C3 {c3_count}, C {len(c_params)}")

    skipped = set(unchecked)
    compared = [l for l in c3_lines if l.split(" ")[0] not in skipped]
    wrong = [l for l in compared if l not in c_lines]
    for l in wrong:
        key = l.split(" ")[0]
        c = next((x for x in c_lines if x.split(" ")[0] == key), "?")
        print(f"MISMATCH  C3: {l}\n          C:  {c}")
    if unchecked:
        print(f"Unchecked ({len(unchecked)}, no such type or field in C):  " + "  ".join(unchecked))
    for w in fn_wrong:
        print(f"MISMATCH  parameter count of {w}")
    print(f"{len(compared) - len(wrong)} of {len(compared)} sizes, offsets and constants match SDL.")
    print(f"{fn_checked - len(fn_wrong)} of {fn_checked} functions take as many parameters as in C.")
    missing = sorted(set(c_functions) - bound)
    if missing:
        print(f"Not bound ({len(missing)} functions SDL has, which the bindings don't): " + " ".join(missing))
    sys.exit(1 if wrong or fn_wrong else 0)


if __name__ == "__main__":
    main()
