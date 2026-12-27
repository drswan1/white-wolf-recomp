NVIDIA's header files for Streamline, the library through which the game asks for DLSS. Not changed.

- Origin: github.com/NVIDIA-RTX/Streamline, tag v2.14.1 (commit 2122257e0fce486f91b385aa63b9a09b0a34b363), folder `include/`
- Licence: MIT, `license.txt`
- Why this version: the game's program was built with it (it passes 2.14.1 to `slInit`), and the structures differ between versions

Only declarations. The functions themselves are ours: `port/w3_dlss.cpp`, which hands the work to Apple's MetalFX.
