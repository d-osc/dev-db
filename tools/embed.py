"""สร้างไฟล์ .dev ที่ฝังข้อความไว้ในโปรแกรม (อย่าแก้ไฟล์ปลายทางตรง ๆ)

    python tools/embed.py            (รันจาก root ของโปรเจกต์)

docs/help.txt -> src/help.dev  (fn text() str)
web/ui.html   -> src/ui.dev    (fn html() str)
"""
import pathlib
import sys

root = pathlib.Path(sys.argv[1] if len(sys.argv) > 1 else ".")


def literal(text: str) -> str:
    # escape ที่ DevLang รองรับ: \\ \" \n \$ (ป้องกัน ${...} interpolation)
    return text.replace("\\", "\\\\").replace('"', '\\"').replace("$", "\\$").replace("\r", "").replace("\n", "\\n")


def emit(src, dst, fn, note):
    text = (root / src).read_text(encoding="utf-8").rstrip("\n")
    (root / dst).write_text(
        f"// {dst.split('/')[-1]} — สร้างจาก {src} ด้วย tools/embed.py (อย่าแก้ไฟล์นี้ตรง ๆ)\n"
        f"// {note}\n\n"
        f"fn {fn}() str {{\n    return \"{literal(text)}\"\n}}\n",
        encoding="utf-8", newline="\n")
    print(f"{src} -> {dst} ({len(text)} bytes)")


emit("docs/help.txt", "src/help.dev", "text", "ข้อความเป็นภาษาอังกฤษเพื่อให้ AI agent ทุกตัวอ่านได้")
emit("web/ui.html", "src/ui.dev", "html", "web dashboard ที่ server ส่งให้ที่ GET /ui")
