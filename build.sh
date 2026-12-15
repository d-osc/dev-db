#!/usr/bin/env bash
# build.sh — คอมไพล์ DevDB บน Linux (glibc, x86-64 หรือ ARM64) ด้วย DevLang
#   ./build.sh            -> bin/devdb   (release, -O3)
#   ./build.sh --debug    -> bin/devdb-debug
#   LTO=1 ./build.sh      -> เปิด ThinLTO (ต้องใช้ clang + lld)
# ต้องมี: d (DevLang) และ clang หรือ gcc ใน PATH
set -euo pipefail
cd "$(dirname "$0")"
mkdir -p bin

flags=(
  --module-dir os=src/platform/linux
  # DevLang ห้าม extern ชื่อซ้ำฟังก์ชันหรือขึ้นต้นด้วย "_" จึงแมปชื่อจริงด้วย macro
  --cflag -Dsys_rwinit=__pthread_rwlock_init
  --cflag -Dsys_rdlock=__pthread_rwlock_rdlock
  --cflag -Dsys_wrlock=__pthread_rwlock_wrlock
  --cflag -Dsys_rwunlock=__pthread_rwlock_unlock
  --cflag -Dsys_errno=__errno_location
  --cflag -Dsys_fsync=fsync
  --cflag -Dsys_unlink=unlink
  --cflag -Dsys_mkdir=mkdir
  --cflag -Dsys_rename=rename
  --cflag -Dsys_poll=poll
  --ldflag -lm
  --ldflag -lpthread
)
if [[ "${LTO:-0}" == "1" ]]; then
  flags+=(--cflag -flto=thin --ldflag -flto=thin --ldflag -fuse-ld=lld)
fi

if [[ "${1:-}" == "--debug" ]]; then
  d build src/main.dev --output bin/devdb-debug "${flags[@]}"
else
  d build src/main.dev --release --output bin/devdb "${flags[@]}"
fi
