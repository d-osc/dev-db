"""แพ็กโฟลเดอร์ของ release เป็น archive และเขียน SHA256SUMS

    python tools/package.py bin/release-0.1.0

โฟลเดอร์ย่อยทุกโฟลเดอร์ชื่อ devdb-v<เวอร์ชัน>-<ระบบ>-<สถาปัตยกรรม> กลายเป็น .zip (windows-*)
หรือ .tar.gz (linux-*) วางไว้ข้างโฟลเดอร์เดิม และ SHA256SUMS ครอบคลุมทุก archive เรียงตามชื่อ
สร้างซ้ำบนเครื่องเดียวกันแล้วได้ไบต์เดียวกัน: เวลาเป็นค่าคงที่ เจ้าของเป็น uid/gid 0 และมี execute bit เฉพาะ devdb
(ไบต์ของ zip ขึ้นกับ zlib ของเครื่อง จึงควรแพ็กบน runner เครื่องเดียวเท่านั้น)
"""
import gzip
import hashlib
import os
import sys
import tarfile
import zipfile

PREFIX = "devdb-v"
MTIME = 1577836800  # 2020-01-01T00:00:00Z
ZIP_DATE = (2020, 1, 1, 0, 0, 0)


def program(tree: str) -> str:
    """ชื่อไฟล์โปรแกรมในโฟลเดอร์: devdb หรือ devdb.exe"""
    for name in ("devdb", "devdb.exe"):
        if os.path.isfile(os.path.join(tree, name)):
            return name
    raise SystemExit("no devdb or devdb.exe in " + tree)


def mode_of(rel: str, exe: str) -> int:
    return 0o755 if rel == exe else 0o644


def archive_name(tree: str) -> str:
    name = os.path.basename(tree.rstrip(os.sep))
    return name + (".zip" if "-windows-" in name else ".tar.gz")


def write_zip(tree: str, path: str) -> None:
    exe = program(tree)
    top = os.path.basename(tree.rstrip(os.sep))
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as archive:
        for base, dirs, files in os.walk(tree):
            dirs.sort()
            rel_base = os.path.relpath(base, tree).replace(os.sep, "/")
            for name in sorted(files):
                rel = name if rel_base == "." else rel_base + "/" + name
                entry = zipfile.ZipInfo(top + "/" + rel, ZIP_DATE)
                entry.create_system = 3
                entry.external_attr = mode_of(rel, exe) << 16
                entry.compress_type = zipfile.ZIP_DEFLATED
                with open(os.path.join(base, name), "rb") as src:
                    archive.writestr(entry, src.read())


def write_tar(tree: str, path: str) -> None:
    exe = program(tree)
    top = os.path.basename(tree.rstrip(os.sep))
    with open(path, "wb") as raw:
        with gzip.GzipFile(fileobj=raw, mode="wb", mtime=0) as zipped:
            with tarfile.open(fileobj=zipped, mode="w", format=tarfile.USTAR_FORMAT) as archive:
                top_entry = tarfile.TarInfo(top + "/")
                top_entry.type = tarfile.DIRTYPE
                top_entry.mode = 0o755
                top_entry.mtime = MTIME
                archive.addfile(top_entry)
                for base, dirs, files in os.walk(tree):
                    dirs.sort()
                    rel_base = os.path.relpath(base, tree).replace(os.sep, "/")
                    if rel_base != ".":
                        folder = tarfile.TarInfo(top + "/" + rel_base + "/")
                        folder.type = tarfile.DIRTYPE
                        folder.mode = 0o755
                        folder.mtime = MTIME
                        archive.addfile(folder)
                    for name in sorted(files):
                        rel = name if rel_base == "." else rel_base + "/" + name
                        full = os.path.join(base, name)
                        info = tarfile.TarInfo(top + "/" + rel)
                        info.size = os.path.getsize(full)
                        info.mode = mode_of(rel, exe)
                        info.mtime = MTIME
                        with open(full, "rb") as src:
                            archive.addfile(info, src)


def sha256(path: str) -> str:
    with open(path, "rb") as src:
        return hashlib.file_digest(src, "sha256").hexdigest()


def main(folder: str) -> None:
    trees = sorted(
        os.path.join(folder, name) for name in os.listdir(folder)
        if name.startswith(PREFIX) and os.path.isdir(os.path.join(folder, name))
    )
    if not trees:
        raise SystemExit("no %s* folders in %s" % (PREFIX, folder))
    lines = []
    for tree in trees:
        path = os.path.join(folder, archive_name(tree))
        if path.endswith(".zip"):
            write_zip(tree, path)
        else:
            write_tar(tree, path)
        lines.append("%s  %s\n" % (sha256(path), os.path.basename(path)))
    with open(os.path.join(folder, "SHA256SUMS"), "w", encoding="utf-8", newline="\n") as out:
        out.writelines(lines)
    sys.stdout.write("".join(lines))


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else ".")
