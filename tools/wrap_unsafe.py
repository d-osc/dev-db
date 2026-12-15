"""ห่อ body ของฟังก์ชันใน unsafe { } สำหรับไฟล์ .dev ที่ระบุ (ใช้ตอนพัฒนา)

python tools/wrap_unsafe.py src/engine.dev fn_name1 fn_name2 ...
ถ้าไม่ระบุชื่อฟังก์ชัน จะห่อทุกฟังก์ชันที่ body ยังไม่ได้เริ่มด้วย unsafe
"""
import re
import sys


def wrap(src: str, names: set[str] | None) -> str:
    out = []
    i = 0
    pat = re.compile(r'^fn ([A-Za-z_][A-Za-z0-9_.]*)\(.*\{\s*$', re.M)
    for m in pat.finditer(src):
        if m.start() < i:
            continue
        name = m.group(1)
        brace = src.index('{', m.end() - 1 - (len(m.group(0)) - len(m.group(0).rstrip())))
        brace = m.group(0).rindex('{') + m.start()
        depth = 0
        k = brace
        in_str = False
        while True:
            ch = src[k]
            if in_str:
                if ch == '\\':
                    k += 2
                    continue
                if ch == '"':
                    in_str = False
            elif ch == '"':
                in_str = True
            elif ch == '/' and src[k:k + 2] == '//':
                k = src.index('\n', k)
                continue
            elif ch == '{':
                depth += 1
            elif ch == '}':
                depth -= 1
                if depth == 0:
                    break
            k += 1
        body = src[brace + 1:k]
        if (names is None or name in names) and not body.strip().startswith('unsafe'):
            lines = body.split('\n')
            ind = '\n'.join(('    ' + ln if ln.strip() else ln) for ln in lines)
            body = '\n    unsafe {' + ind.rstrip() + '\n    }\n'
        out.append(src[i:brace + 1])
        out.append(body)
        i = k
    out.append(src[i:])
    return ''.join(out)


if __name__ == '__main__':
    path = sys.argv[1]
    names = set(sys.argv[2:]) or None
    with open(path, encoding='utf-8') as f:
        s = f.read()
    with open(path, 'w', encoding='utf-8') as f:
        f.write(wrap(s, names))
