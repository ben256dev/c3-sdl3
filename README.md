# c3-sdl3

[C3](https://c3-lang.org) bindings for all of [SDL3](https://libsdl.org) (SDL 3.4.22), one `.c3i` file per SDL header,
with SDL's documentation in them, checked against SDL's own headers.

```cpp
import sdl3::sdl;

fn int main()
{
	if (!sdl::init(VIDEO))
	{
		sdl::log("Couldn't initialize SDL: %s", sdl::get_error());
		return 1;
	}
	defer sdl::quit();

	Window* window = sdl::create_window("Hello", 1280, 720, RESIZABLE);
	if (!window) return 1;
	defer sdl::destroy_window(window);
	...
}
```

## Using them

Add this repository as a submodule (or copy `sdl3/`), and compile the bindings with your code, linking SDL:

```sh
git submodule add https://github.com/ben256dev/c3-sdl3.git vendored/c3-sdl3
c3c compile main.c3 vendored/c3-sdl3/sdl3/*.c3i -l SDL3 -o hello
```

If SDL isn't installed where your system looks for libraries, add `-L path/to/sdl/lib`
(and on Linux and macOS `-z "-Wl,-rpath,path/to/sdl/lib"`). Use SDL 3.4 or newer.

## Naming

Converted from the [SDL3 bindings](https://github.com/c3lang/vendor/tree/main/libraries/sdl3.c3l) in C3's vendor
collection, to C3's naming conventions:

| C | C3 |
| --- | --- |
| `SDL_CreateGPUDevice(...)` | `sdl::create_gpu_device(...)` |
| `SDL_GPUTexture`, `SDL_Window` | `GPUTexture`, `Window` |
| `SDL_GPU_LOADOP_CLEAR` | `GPULoadOp.CLEAR`, or just `CLEAR` where C3 knows the type |
| `SDL_EVENT_QUIT`, `SDL_INIT_VIDEO` | `QUIT`, `VIDEO` (`EventType.QUIT`, `InitFlags.VIDEO`) |
| `SDL_free(...)` and the rest of `SDL_stdinc.h` | `stdinc::free(...)` (`import sdl3::sdl::stdinc;`) |

- Types are used without a module prefix, as is usual in C3. Only if a name collides with another module's do you
  write it in full, like `sdl::Window`.
- Every enum and flag type is a `constset`, with the values from SDL's headers. Flags combine with `|`, and a flag
  type also takes `0`.
- Each constant is followed by its C name in a comment, so anything is easy to look up in
  [SDL's documentation](https://wiki.libsdl.org/SDL3/CategoryAPI).
- A name that would start with a digit gets the first letter of the last word of its type's name, as in
  [amaroklopcic's c3-sdl-bindings](https://codeberg.org/amaroklopcic/c3-sdl-bindings):
  `SDL_GPU_TEXTURETYPE_2D` is `GPUTextureType.T2D`, `SDL_GPU_INDEXELEMENTSIZE_32BIT` is `GPUIndexElementSize.S32BIT`.
- Keycodes all start with `KEY_` (`SDLK_A` is `KEY_A`).
- C strings are `ZString` where SDL's headers say they're strings (`const char *` parameters and fields, and every
  returned string). Buffers SDL writes into stay `char*`.

Functions, types and constants carry SDL's documentation as C3 doc comments, with a link to the wiki page, so editors
can show it.

## Layout

| Path | Contents |
| --- | --- |
| `sdl3/*.c3i` | The bindings (`sdl3/LICENSE`: the vendor bindings' MIT license and SDL's zlib license). Generated; don't edit. |
| `update.sh` | Regenerates `sdl3/` with `convert_vendor_sdl3.py`. |
| `check_abi.sh` | Checks every struct layout, constant and function in `sdl3/` against SDL's headers. |
| `vendored/SDL` | The SDL the bindings are made from (a submodule, at `release-3.4.22`). Only its headers are used. |

## Regenerating

Needs git, Python 3, a C compiler and [c3c](https://c3-lang.org) (0.8.6 or later).

```sh
git submodule update --init
./update.sh        # downloads the pinned commit of c3lang/vendor and converts it
./check_abi.sh     # compares the result with vendored/SDL's headers
```

For a newer SDL, move the submodule (`git -C vendored/SDL checkout release-3.x.y`) and run both again. To try another
SDL without moving it, point them at that SDL:

```sh
SDL_INCLUDE=~/src/SDL/include ./update.sh
./check_abi.sh ~/src/SDL
```

A newer vendor commit can be given as `./update.sh COMMIT`.

`convert_vendor_sdl3.py`, besides renaming:

- regenerates every enum and flag type from SDL's headers: a C program compiled against them prints the values,
- types C strings as `ZString` from SDL's C prototypes and struct fields,
- drops functions the SDL doesn't have, and turns the ones SDL only defines in its headers (`SDL_Swap32()` and the
  like) into C3 macros,
- adds struct fields the SDL has and the vendor bindings don't yet,
- adds SDL's documentation from its headers.

`check_abi.sh` compares the size and field offsets of every struct and union, the value of every constant, and the
parameter count of every function with SDL's headers, and lists the functions SDL has that the bindings don't
(new in that SDL, and not in the vendor bindings yet). What it reports is what needs fixing in
`convert_vendor_sdl3.py`: new struct fields go in `STRUCT_ADDITIONS`, renamed constants in `MEMBER_FIXES`, and C types
with other names in `EXTRA`. New functions have to be added to the vendor bindings (or here, after the conversion).

## License

MIT, see [LICENSE](LICENSE). The bindings themselves are converted from c3lang/vendor's (MIT), and their documentation
is SDL's (zlib): see [sdl3/LICENSE](sdl3/LICENSE).
