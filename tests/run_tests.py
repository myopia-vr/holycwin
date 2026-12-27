import os
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
import hcw

BAD = {
    'I64 x = y;': 'y is not defined',
    'U0 F(I64 a) {} F;': 'missing argument',
    'U0 F() {} F(1);': 'takes 0 argument',
    'I64 x; while (1) continue;': 'no continue',
    'I64 x = 1 ? 2 : 3;': 'no ?:',
    'F64 x;': 'floating point',
    'class A { I64 a; }; A z; z.b = 1;': 'no member b',
    '5 = 3;': 'cannot be assigned',
    'extern U0 G(); G;': 'never defined',
    'U0 F() { goto away; }': 'does not exist',
    'I64 x; switch (x) { case 1...5: case 3: ; }': 'overlaps',
    'if (1) {': "missing '}'",
}
failed = 0
with tempfile.TemporaryDirectory() as tmp:
    exe = os.path.join(tmp, 'test.exe')
    hcw.compile_file(os.path.join(HERE, 'Language.HC'), exe)
    run = subprocess.run([exe], capture_output=True, text=True, timeout=30)
    with open(os.path.join(HERE, 'Language.txt')) as f:
        want = f.read().splitlines()
    got = run.stdout.splitlines()
    for i in range(max(len(want), len(got))):
        w, g = (x[i] if i < len(x) else '<missing>' for x in (want, got))
        if w != g:
            failed += 1
            print(f'line {i + 1}: wanted {w!r}, got {g!r}')
    if run.returncode:
        failed += 1
        print(f'exit code {run.returncode:#x}')
    for code, message in BAD.items():
        path = os.path.join(tmp, 'bad.HC')
        with open(path, 'w') as f:
            f.write(code)
        try:
            hcw.compile_file(path, exe + '2')
            error = 'no error'
        except hcw.CompileError as e:
            error = str(e)
        if message not in error:
            failed += 1
            print(f'{code!r}: wanted {message!r}, got {error!r}')
print('FAILED' if failed else f'passed: {len(want)} output lines, {len(BAD)} rejected programs')
sys.exit(bool(failed))
