CC ?= cc
OUT ?= build
CFLAGS ?= -O2
CFLAGS += -std=gnu11 -Wall -Wextra -Wno-missing-field-initializers -Wno-unused-const-variable -fvisibility=hidden -I$(OUT)
SHADERS = luma flow smooth still between cut scene train stress

all: $(OUT)/fgh-lab $(OUT)/libfsr-game-hub.so $(OUT)/fsr-game-hub.json

$(OUT)/shaders.h: Makefile $(SHADERS:%=%.comp) wall.vert wall.frag
	mkdir -p $(OUT)
	echo '#pragma once' > $@.new
	echo '#include <stdint.h>' >> $@.new
	for s in $(SHADERS); do glslang -V --target-env vulkan1.0 --quiet --vn $${s}_spv -o $(OUT)/$$s.h $$s.comp && grep -v pragma $(OUT)/$$s.h | sed 's/^const/static const/' >> $@.new || exit 1; done
	for s in vert frag; do glslang -V --target-env vulkan1.0 --quiet --vn wall_$${s}_spv -o $(OUT)/wall_$$s.h wall.$$s && grep -v pragma $(OUT)/wall_$$s.h | sed 's/^const/static const/' >> $@.new || exit 1; done
	mv $@.new $@

$(OUT)/fgh-lab: wall.h lab.c fg.c fg.h $(OUT)/shaders.h
	$(CC) $(CFLAGS) -o $@ lab.c fg.c -lvulkan -lm

$(OUT)/libfsr-game-hub.so: layer.c fg.c fg.h $(OUT)/shaders.h
	$(CC) $(CFLAGS) -shared -fPIC -Wl,-z,defs -o $@ layer.c fg.c -lpthread

$(OUT)/fsr-game-hub.json: $(OUT)/libfsr-game-hub.so
	printf '{"file_format_version": "1.1.2", "layer": {"name": "VK_LAYER_FGH", "type": "GLOBAL", "library_path": "%s", "library_arch": "64", "api_version": "1.4.0", "implementation_version": "1", "description": "FSR Game Hub: frame generation and Anti-Lag", "functions": {"vkNegotiateLoaderLayerInterfaceVersion": "vkNegotiateLoaderLayerInterfaceVersion"}, "enable_environment": {"FGH_LAYER": "1"}, "disable_environment": {"DISABLE_FGH_LAYER": "1"}}}\n' "$(abspath $(OUT))/libfsr-game-hub.so" > $@

clean:
	rm -rf $(OUT)
