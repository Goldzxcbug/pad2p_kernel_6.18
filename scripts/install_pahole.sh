#!/bin/bash
# Both CI workflows need pahole for CONFIG_DEBUG_INFO_BTF even on a cache miss.
set -e
T=${1:?expected host tools directory}
if [ ! -x "$T/bin/pahole" ]; then
  git clone -q --depth 1 --branch v1.30 --recurse-submodules --shallow-submodules \
    https://github.com/acmel/dwarves /tmp/dwarves
  cmake -S /tmp/dwarves -B /tmp/dwarves/build -DCMAKE_BUILD_TYPE=Release -D__LIB=lib \
    -DBUILD_SHARED_LIBS=OFF -DCMAKE_INSTALL_PREFIX="$T" > /dev/null
  make -C /tmp/dwarves/build -j"$(nproc)" > /dev/null
  make -C /tmp/dwarves/build install > /dev/null
fi
