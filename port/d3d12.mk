# Direct3D 12 on Mullion: builds the bridge (w3_d3d12.c), its generated functions and DLSS (w3_dlss.cpp). Include it after
# BUILD is set and before win64.mk.
#   MULLION      Mullion's source with our patches    work/S3/mullion
#   STREAMLINE   NVIDIA's header files for DLSS       port/streamline
MULLION_HEADERS = $(MULLION)/include/native
$(BUILD)/d3d12_thunks.h: gen_d3d12.py $(FW)/win64/tools/gen_d3d11.py $(MULLION_HEADERS)/directx/d3d12.h \
                          $(MULLION)/src/d3d12/d3d12_device.hpp $(MULLION)/src/d3d12/d3d12_device_interfaces.hpp
	@mkdir -p $(dir $@)
	$(PYTHON) gen_d3d12.py $(FW) $(MULLION) $@
$(BUILD)/game/w3_d3d12.o: $(BUILD)/d3d12_thunks.h $(MULLION)/src/util/native/mullion_host.h
$(BUILD)/game/w3_d3d12.o: CFLAGS += -I$(BUILD) -I$(MULLION)/src/util/native -isystem $(MULLION_HEADERS)/windows \
                                    -isystem $(MULLION_HEADERS)/directx
# in C++, like the interfaces it stands between
EXTRA_LIBS += $(BUILD)/game/w3_dlss.o
$(BUILD)/game/w3_dlss.o: w3_dlss.cpp $(MULLION)/src/d3d12/d3d12_interfaces.hpp $(wildcard $(STREAMLINE)/*.h) $(FW)/win64/runtime/rt.h
	@mkdir -p $(dir $@)
	$(CC) -std=c++20 -fno-exceptions -fno-rtti $(CFLAGS) -isystem $(STREAMLINE) -isystem $(MULLION)/src -isystem $(MULLION)/src/util \
	    -isystem $(MULLION_HEADERS)/windows -isystem $(MULLION_HEADERS)/directx -c $< -o $@
