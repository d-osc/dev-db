#!/usr/bin/env bash
# build.sh — คอมไพล์ DevDB บน Linux (glibc, x86-64 หรือ ARM64) ด้วย DevLang
#   ./build.sh            -> bin/devdb   (release, -O3)
#   ./build.sh --debug    -> bin/devdb-debug
#   LTO=0 ./build.sh      -> ปิด LTO
# ต้องมี: d (DevLang) และ clang (แนะนำ, พร้อม lld) หรือ gcc ใน PATH
set -euo pipefail
cd "$(dirname "$0")"
mkdir -p bin

flags=(
  --link src/platform/memory.c
  --link src/platform/linux/clock.c
  --module-dir os=src/platform/linux
  # pthread.h ประกาศ pthread_rwlock_* ด้วย type ที่ DevLang สร้างให้ตรงไม่ได้ (pthread_rwlock_t *)
  # ระดับ POSIX 1995 ทำให้ header ไม่ประกาศฟังก์ชันเหล่านี้ แล้ว sys.dev ประกาศเองด้วย *void
  --cflag -D_POSIX_C_SOURCE=199506L
  # DevLang ห้าม extern ชื่อซ้ำฟังก์ชันหรือขึ้นต้นด้วย "_" จึงแมปชื่อจริงด้วย macro
  --cflag -Dsys_rwinit=pthread_rwlock_init
  --cflag -Dsys_rdlock=pthread_rwlock_rdlock
  --cflag -Dsys_wrlock=pthread_rwlock_wrlock
  --cflag -Dsys_rwunlock=pthread_rwlock_unlock
  --cflag -Dsys_trywrlock=pthread_rwlock_trywrlock
  --cflag -Dsys_tryrdlock=pthread_rwlock_tryrdlock
  --cflag -Dsys_errno=__errno_location
  --cflag -Dsys_fsync=fsync
  --cflag -Dsys_unlink=unlink
  --cflag -Dsys_mkdir=mkdir
  --cflag -Dsys_rename=rename
  --cflag -Dsys_poll=poll
  --ldflag -lm
  --ldflag -lpthread
)
# TLS: ใช้ OpenSSL ถ้ามี libssl สำหรับ link (แพ็กเกจ libssl-dev) ไม่งั้น build แบบไม่มี TLS
if printf 'int main(void){return 0;}' | ${CC:-cc} -x c - -lssl -lcrypto -o /dev/null 2>/dev/null; then
  flags+=(--link src/platform/raftcert.c --module-dir tls=src/platform/linux/tls --ldflag -lssl --ldflag -lcrypto)
else
  echo "note: libssl not found — building without TLS" >&2
  flags+=(--module-dir tls=src/platform/none/tls)
fi
# ใช้ clang + ThinLTO ถ้ามี (การเรียกข้ามโมดูลถูก inline ได้ — เร็วขึ้นชัดเจน) ไม่งั้นใช้ cc ของระบบ
# LTO=0 ปิด LTO, CC=gcc บังคับใช้ gcc
if [[ "${CC:-}" != "gcc" ]] && command -v clang >/dev/null; then
  flags+=(--cc clang)
  if [[ "${LTO:-1}" == "1" ]] && command -v ld.lld >/dev/null; then
    flags+=(--cflag -flto=thin --ldflag -flto=thin --ldflag -fuse-ld=lld)
  fi
elif [[ "${LTO:-1}" == "1" ]]; then
  flags+=(--cflag -flto --ldflag -flto)
fi

if [[ "${1:-}" == "--debug" ]]; then
  d build src/main.dev --output bin/devdb-debug "${flags[@]}"
else
  d build src/main.dev --release --output bin/devdb "${flags[@]}"
fi
