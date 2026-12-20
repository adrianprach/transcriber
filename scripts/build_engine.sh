#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
REPO_DIR="${ROOT_DIR}/transcribe.cpp"
BUILD_DIR="${REPO_DIR}/build"
NATIVE_DIR="${ROOT_DIR}/src/parakeet_batch/_native"
OS_NAME="$(uname -s)"

if [[ ! -d "${REPO_DIR}/.git" ]]; then
  echo "Cloning handy-computer/transcribe.cpp..."
  git clone --depth 1 https://github.com/handy-computer/transcribe.cpp.git "${REPO_DIR}"
fi

CMAKE_ARGS=(
  -S "${REPO_DIR}"
  -B "${BUILD_DIR}"
  -DCMAKE_BUILD_TYPE=Release
  -DTRANSCRIBE_BUILD_SHARED=ON
  -DTRANSCRIBE_BUILD_EXAMPLES=OFF
  -DTRANSCRIBE_BUILD_TESTS=OFF
  -DGGML_METAL_EMBED_LIBRARY=ON
)

# PORTABLE=1: don't tune for this machine's CPU (-march=native), so the result runs on other machines.
if [[ "${PORTABLE:-0}" == "1" ]]; then
  CMAKE_ARGS+=(-DGGML_NATIVE=OFF)
fi

if [[ "${OS_NAME}" == "Linux" ]]; then
  CMAKE_ARGS+=(
    -DCMAKE_BUILD_WITH_INSTALL_RPATH=ON
    -DCMAKE_INSTALL_RPATH='$ORIGIN'
  )
fi

echo "Configuring transcribe.cpp (${OS_NAME}, Release, shared library)..."
cmake "${CMAKE_ARGS[@]}"

echo "Building libtranscribe..."
# JOBS=N limits parallel compiles (lower it on machines/containers with little RAM).
JOBS="${JOBS:-$(getconf _NPROCESSORS_ONLN 2>/dev/null || echo 4)}"
cmake --build "${BUILD_DIR}" --target transcribe -j "${JOBS}"

rm -rf "${NATIVE_DIR}"
mkdir -p "${NATIVE_DIR}"

if [[ "${OS_NAME}" == "Darwin" ]]; then
  LIB_TRANSCRIBE="$(find "${BUILD_DIR}" -name "libtranscribe.dylib" | head -n 1 || true)"
  if [[ -z "${LIB_TRANSCRIBE}" ]]; then
    echo "ERROR: libtranscribe.dylib not found under ${BUILD_DIR}" >&2
    exit 1
  fi

  python3 - "${BUILD_DIR}" "${LIB_TRANSCRIBE}" "${NATIVE_DIR}" <<'PYEOF'
import pathlib
import shutil
import subprocess
import sys

build_dir = pathlib.Path(sys.argv[1]).resolve()
root_lib = pathlib.Path(sys.argv[2])
native_dir = pathlib.Path(sys.argv[3]).resolve()

available = {}
for p in build_dir.rglob("*.dylib"):
    available.setdefault(p.name, p)

staged = {}
queue = [(root_lib.name, root_lib)]

while queue:
    target_name, src_path = queue.pop(0)
    if target_name in staged:
        continue
    real_src = src_path.resolve()
    staged[target_name] = real_src

    self_id_out = subprocess.check_output(["otool", "-D", str(real_src)], text=True)
    self_ids = {ln.strip() for ln in self_id_out.splitlines()[1:] if ln.strip()}

    out = subprocess.check_output(["otool", "-L", str(real_src)], text=True)
    for line in out.splitlines()[1:]:
        dep = line.strip().split(" (")[0]
        if dep in self_ids:
            continue
        if dep.startswith("@rpath/"):
            dep_name = dep[len("@rpath/"):]
            if dep_name in staged:
                continue
            candidate = real_src.parent / dep_name
            if not candidate.exists():
                candidate = available.get(dep_name)
            if candidate is None or not candidate.exists():
                raise RuntimeError(f"Could not resolve @rpath dependency {dep_name} from {real_src}")
            queue.append((dep_name, candidate))
        elif dep.startswith("/opt/homebrew/") or dep.startswith("/usr/local/"):
            raise RuntimeError(f"Non-relocatable dependency detected in {real_src}: {dep}")

for target_name, real_src in sorted(staged.items()):
    shutil.copy2(real_src, native_dir / target_name)
    print(f"Staged {target_name} <- {real_src}")
PYEOF

  for dylib in "${NATIVE_DIR}"/*.dylib; do
    chmod 755 "${dylib}"
    if ! otool -l "${dylib}" | grep -A 2 "LC_RPATH" | grep -q "@loader_path"; then
      install_name_tool -add_rpath "@loader_path" "${dylib}"
    fi
    codesign --force --sign - "${dylib}"
  done
elif [[ "${OS_NAME}" == "Linux" ]]; then
  LIB_TRANSCRIBE="$(find "${BUILD_DIR}" -name "libtranscribe.so" | head -n 1 || true)"
  if [[ -z "${LIB_TRANSCRIBE}" ]]; then
    echo "ERROR: libtranscribe.so not found under ${BUILD_DIR}" >&2
    exit 1
  fi

  python3 - "${BUILD_DIR}" "${NATIVE_DIR}" <<'PYEOF'
import pathlib
import shutil
import sys

build_dir = pathlib.Path(sys.argv[1]).resolve()
native_dir = pathlib.Path(sys.argv[2]).resolve()

import re

# Copy each library once, under the name the loader asks for: libtranscribe.so (what Python
# loads) and libggml*.so.<major> (the SONAMEs it links against). Symlinks are resolved.
soname = re.compile(r"^(libtranscribe\.so|libggml[\w-]*\.so\.\d+)$")
for p in sorted(build_dir.rglob("lib*.so*")):
    if soname.match(p.name) and not (native_dir / p.name).exists():
        shutil.copy2(p.resolve(), native_dir / p.name)
        print(f"Staged {p.name} <- {p.resolve()}")
PYEOF
  chmod 755 "${NATIVE_DIR}"/*.so*
else
  echo "ERROR: Unsupported OS '${OS_NAME}'. Supported: Darwin, Linux." >&2
  exit 1
fi

echo "Staged native libraries in ${NATIVE_DIR}:"
ls -lh "${NATIVE_DIR}"
