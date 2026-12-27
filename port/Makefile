# The recompiled Witcher 3, built with Recomp-Framework (see docs/recon/T0.9-framework-trial.md).
# Run it through port/build.py, which sets the folders and keeps everything that comes from the game in work/.
#
#   FW        the framework's sources              work/M1/framework
#   GAME_EXE  the user's witcher3.exe, read only
#   GEN_DIR   translated code (never commit it)    gen
#   BUILD     objects and the finished program     build
BUILD     = build
APP_NAME  = Witcher3Recomp
BUNDLE_ID = local.witcher3-recomp
GAME_SRC  = game.c w3_d3d12.c w3_imports.c w3_online.c w3_trace.c w3_vendor.c
MACOS_MIN = 27.0
RECOMP_AVX = 1
RECOMP_CARRY_FLAGS = 1
# the one DLL of the game that has to be translated with it (T0.3)
MODULES   = physx3common_x64
physx3common_x64_FILE = PhysX3Common_x64.dll
physx3common_x64_OPTS = --rebase 160000000 --no-abi-trim
OPENSSL   =
# the translated code: no debug information, which would make the objects 2 to 3 times as large (T0.7)
GEN_OPT   ?= -O2
GEN_CFLAGS = $(GEN_OPT) $(TARGET_FLAGS) $(GEN_WARN) -I$(W64)/runtime
include d3d12.mk
include $(FW)/win64/win64.mk
# x86's memory order only where the exe asks for it (port/patches/0001). The DLL is older and has no such table.
TRANSLATE_OPTS += --volatile-metadata --probes probes.txt
