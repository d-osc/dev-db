import sys, pathlib
root = pathlib.Path(sys.argv[1])
p = root / 'src/exec.dev'
s = p.read_text(encoding='utf-8')
s = s.replace('''                let h = help.text()
                buf.jstr(out, h, sys.slen(h as usize as str))''', '''                let h = help.text()
                buf.jstr(out, sys.sptr(h), sys.slen(h))''')
p.write_text(s, encoding='utf-8')

help_text = (root / 'docs/help.txt').read_text(encoding='utf-8').rstrip('\n')
esc = help_text.replace('\\', '\\\\').replace('"', '\\"').replace('$', '\\$').replace('\n', '\\n')
(root / 'src/help.dev').write_text(
    '// help.dev — สร้างจาก docs/help.txt ด้วย tools/genhelp.py (อย่าแก้ไฟล์นี้ตรง ๆ)\n'
    '// ข้อความเป็นภาษาอังกฤษเพื่อให้ AI agent ทุกตัวอ่านได้\n\n'
    'fn text() str {\n    return "' + esc + '"\n}\n', encoding='utf-8')
print("ok", len(help_text))
