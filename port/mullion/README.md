# Our patches for Mullion

[Mullion](https://github.com/dttdrv/mullion) runs Direct3D 12 on Metal. The patches here make it build as a native Mac library, without
Wine. They apply, in order, to commit `dcbc15ac` with the DirectX headers of mingw-w64 14.0.0; `tools/graphics/t10_build.py setup` does that.

| Patch | What it does | A fault in Mullion itself? |
|---|---|---|
| 0001-native-direct3d-12 | Makes Direct3D 12 build and run without Wine. What each part does: `docs/recon/T0.10-mullion-trial.md` | The published native build doesn't compile |
| 0002-dump-every-nth-frame | Pictures of every n-th frame, for `port/build.py run --pictures` | no, an addition |
| 0003-largest-long | On the Mac, a semaphore "without a maximum" had the maximum −1 and never rose. A program without a waitable swap chain waited one second for each picture. The game uses another way and was not affected | **yes**, native build only |
| 0004-outputs | `IDXGIAdapter::EnumOutputs` found no screen, so the game didn't know the screen's size or that it can do HDR | no, an omission in 0001 |
| 0005-ray-tracing-when-used | A ray tracing pipeline is made when rays are dispatched, not when the game creates the object. The game creates about ten in the first minute even with ray tracing off, and Metal took up to 72 s for one. New pipelines of the picture waited behind it: the picture froze for 20 s (`docs/recon/T5.6-tour.md`) | **yes** |
| 0006-full-screen | `SetFullscreenState` always failed, and a window was on no monitor. The game minimizes itself if it doesn't get the full screen that it asked for (`docs/recon/T5.6-tour.md`) | no, an omission in 0001 |
| 0007-frames-as-shown | `MULLION_D3D12_DUMP_SHOWN=1`: saved pictures are what the screen is given, after Mullion has adapted them to it. `MULLION_HEADROOM=3.2:16` takes the place of the screen's own values, so that a test without a window can try any brightness of the screen | no, an addition |
| 0008-hdr-brightness | With HDR, the whole picture was multiplied by what the screen can do now divided by what it could do at most, for example 3.2 / 16. The brighter the user sets the screen, the darker the game was. Now the picture keeps its brightness, and only what is brighter than the screen can be at the moment is compressed (`docs/recon/T5.8-hdr.md`) | **yes** |
| 0009-plants-material | Plants were nearly black. The game writes a material's number between two values of an 8-bit colour, and Apple's chip took the upper one for every number below 128, all of the plants' among them. Mullion corrects this for Direct3D 11, now for Direct3D 12 as well (`docs/recon/T5.11-plants.md`) | **yes** |
| 0010-present-when-done | Without VSync, a picture is handed to the screen when the chip has drawn it, and not before. Until then up to 15 % of the finished pictures were never shown, because the next one took their place too early. With VSync nothing has changed (`docs/recon/T5.12-lost-frames.md`) | **yes** |
| 0011-texture-fences | A thread waits for its own writes to a texture only where somebody reads them, not after each write. The depth pyramid takes 0.36 instead of 1.19 ms (`docs/recon/T5.13-lost-time.md`, for this row and the next two) | no, it was only slow |
| 0012-constants-mask | Constants past the end of their buffer still read as zero, but in a way that Metal's compiler can compute once for all threads instead of in each. About 2 ms per frame on Ultra | no, it was only slow |
| 0013-written-textures-uncompressed | Textures with memory of their own that compute shaders write are no longer compressed: such shaders read and write single texels, and each costs more in a compressed texture. About 2.4 ms per frame on Ultra. `MULLION_D3D12_COMPRESS_WRITTEN=1` turns it off | no, it was only slow |
| 0014-copies-after-the-pass | The interface copies new numbers before each piece of text and each icon, and every copy ended the render pass: up to 150 times a frame. Now the draws read them from the processor's memory, and the copies run together after the pass. 16 % more pictures per second by day, 3 % at night (`docs/recon/T5.14-optimizations.md`). `MULLION_D3D12_POSTPONE_COPIES=0` turns it off | no, it was only slow |
| 0015-tessellation-payload | Surfaces that the graphics chip divides into small triangles by itself (the water): the first step hands the second one a small record for each patch instead of every piece of work with all its edges. The water's vertices take 0.44 instead of 0.95 ms, those of a second such surface 0.36 instead of 0.59 (`docs/recon/T5.13-lost-time.md`). Check changes here with `tools/graphics/tessellation.py` (pictures and times of patches of all kinds), because the game's water shows only one kind | no, it was only slow |

To change Mullion: edit `work/S3/mullion` (branch `port`) and commit there, then
`git -C work/S3/mullion format-patch -1 --stdout --no-signature --start-number N > port/mullion/00NN-name.patch` and
`tools/graphics/t10_build.py mullion`. Its own guide for finding faults: `work/S3/mullion/docs/DEBUGGING.md`.

A change in `src/airconv` changes the converted shaders, and the store on the disk still has the old ones. So give `AIRCONV_VERSION`
(`src/airconv/airconv_public.h`) the next number: Mullion then converts everything again and deletes the old store, and `port/shader_store.py`
carries the list of the game's pipelines over, without which the first start afterwards would stand still for seconds and stutter.
To try something out beside the Mullion that the app uses: `MULLION_VARIANT=NAME` (`tools/graphics/t10_build.py`).

The faults marked with "yes" are described for Mullion's author in `docs/upstream/mullion`.

## The newest Mullion
On 2026-12-27 Mullion was at `20324d1a`, 757 commits after ours. Seen there: the faults of 0005, 0008, 0009, 0010 and the native build's are still in it. The patches in `newest/` build it for the Mac without Wine (0001, 0004, 0006 and 0007, adapted).
With them the port's tests of Direct3D 12 pass, except those for 0005 and 0008 to 0010, which are missing, and the one that needs 0002. **The game hasn't been tried with it.** To build it beside the usual one:
```
git clone https://github.com/dttdrv/mullion work/S3/mullion-newest && git -C work/S3/mullion-newest checkout 20324d1a
rm -rf work/S3/mullion-newest/include/native/directx && cp -R work/S3/mullion/include/native/directx work/S3/mullion-newest/include/native/directx
git -C work/S3/mullion-newest apply "$PWD"/port/mullion/newest/*.patch
MULLION_VARIANT=newest /usr/bin/lockf -k work/mac.lock .venv/bin/python tools/graphics/t10_build.py mullion
```
For an upgrade, 0005 and 0008 to 0015 are left to be done. Many of the 757 commits work on the same places (tessellation, barriers, constants), so some of ours may not be needed any more. Whether the game gets faster isn't known.

Mullion is licensed under the LGPL 2.1 or later, and so are these patches. The port loads it as separate
libraries, which that licence expects of a program that isn't LGPL itself.
