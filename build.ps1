# build.ps1 — คอมไพล์ DevDB เป็น native executable ด้วย DevLang
#   .\build.ps1            -> bin\devdb.exe (release, -O3)
#   .\build.ps1 -Debug     -> bin\devdb-debug.exe
param([switch]$Debug, [switch]$Native)
$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot
New-Item -ItemType Directory -Force bin | Out-Null
$flags = @(
  "--link", "src/platform/memory.c", "--link", "src/platform/raftcert.c"
  "--module-dir", "os=src/platform/windows", "--module-dir", "tls=src/platform/windows/tls",
  "--cflag", "-DWIN32_LEAN_AND_MEAN",
  "--cflag", "-Dsys_sopen=_sopen", "--cflag", "-Dsys_open=_open", "--cflag", "-Dsys_osfhandle=_get_osfhandle", "--cflag", "-Dsys_read=_read", "--cflag", "-Dsys_write=_write",
  "--cflag", "-Dsys_close=_close", "--cflag", "-Dsys_commit=_commit", "--cflag", "-Dsys_lseek=_lseeki64",
  "--cflag", "-Dsys_unlink=_unlink", "--cflag", "-Dsys_rename=rename", "--cflag", "-Dsys_mkdir=_mkdir", "--cflag", "-Dsys_chsize=_chsize_s", "--cflag", "-Dsys_time=_time64",
  # DWORD คือ unsigned long ใน windows.h, ให้ linker จับคู่ชื่อแทนการประกาศซ้ำด้วย u32
  "--ldflag", "-Wl,/alternatename:sys_move_file=MoveFileExA",
  "--ldflag", "-lws2_32", "--ldflag", "-lntdll", "--ldflag", "-lsecur32", "--ldflag", "-lcrypt32", "--ldflag", "-ladvapi32", "--ldflag", "-lncrypt",
  "--cflag", "-flto=thin", "--ldflag", "-flto=thin", "--ldflag", "-fuse-ld=lld"
)
if ($Debug) {
  d build src/main.dev --output bin/devdb-debug.exe @flags
} else {
  $extra = @("--release")
  if ($Native) { $extra += "--native" }
  d build src/main.dev @extra --output bin/devdb.exe @flags
}
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
