#!/usr/bin/env python3


import argparse
import os
import re
import struct
import sys

import pe

HERE = os.path.dirname(os.path.abspath(__file__))


class CompileError(Exception):
    pass


class Type:
    def __init__(self, kind, size, signed=True, to=None, count=0, name=''):
        self.kind, self.size, self.signed = kind, size, signed
        self.to, self.count, self.name = to, count, name
        self.members = {}

    def is_ptr(self):
        return self.kind in ('ptr', 'arr')

    def __str__(self):
        if self.kind == 'ptr':
            return f'{self.to} *'
        if self.kind == 'arr':
            return f'{self.to}[{self.count}]'
        return self.name


def ptr(t):
    return Type('ptr', 8, False, t)


def arr(t, n):
    return Type('arr', t.size * n, False, t, n)


BASE = {'U0': Type('void', 0, name='U0')}
for _bits in (8, 16, 32, 64):
    for _s in 'IU':
        BASE[f'{_s}{_bits}'] = Type('int', _bits // 8, _s == 'I', name=f'{_s}{_bits}')
BASE['Bool'] = Type('int', 1, True, name='Bool')
I64, U64, U8, U0 = BASE['I64'], BASE['U64'], BASE['U8'], BASE['U0']


TOKEN = re.compile(r'''
    (?P<ws>[ \t\r\f]+|//[^\n]*)
  | (?P<nl>\n)
  | (?P<comment>/\*.*?\*/)
  | (?P<float>\d+\.\d+)
  | (?P<num>0[xX][0-9a-fA-F]+|0[bB][01]+|\d+)
  | (?P<id>[A-Za-z_]\w*)
  | (?P<str>"(?:\\.|[^"\\])*")
  | (?P<chr>'(?:\\.|[^'\\])*')
  | (?P<dir>\#[a-z]+)
  | (?P<op>\.\.\.|<<=|>>=|\^\^|<<|>>|<=|>=|==|!=|&&|\|\||\+\+|--|->|[-+*/%&|^]=|[-+*/%&|^~!<>=(){}\[\];:,.`?])
''', re.X | re.S)
ESC = {'n': 10, 't': 9, 'r': 13, '0': 0, '\\': 92, '"': 34, "'": 39, 'd': 36}


class Tok:
    __slots__ = ('kind', 'val', 'file', 'line')

    def __init__(self, kind, val, file, line):
        self.kind, self.val, self.file, self.line = kind, val, file, line


def fail(tok, msg):
    raise CompileError(f'{tok.file}:{tok.line}: error: {msg}')


def unescape(s, tok):
    out, i = bytearray(), 0
    while i < len(s):
        if s[i] != '\\':
            out += s[i].encode('utf-8')
            i += 1
        elif s[i + 1] == 'x':
            m = re.compile('[0-9a-fA-F]{1,2}').match(s, i + 2)
            if not m:
                fail(tok, 'bad \\x escape')
            out.append(int(m.group(), 16))
            i = m.end()
        elif s[i + 1] in ESC:
            out.append(ESC[s[i + 1]])
            i += 2
        else:
            fail(tok, f'unknown escape \\{s[i + 1]}')
    return bytes(out)


def lex(text, file):
    pos, line, out = 0, 1, []
    while pos < len(text):
        m = TOKEN.match(text, pos)
        if not m:
            fail(Tok('', '', file, line), f'unexpected character {text[pos]!r}')
        kind, val, tok = m.lastgroup, m.group(), None
        pos = m.end()
        tok = Tok(kind, val, file, line)
        line += val.count('\n')
        if kind in ('ws', 'nl', 'comment'):
            continue
        if kind == 'dir':
            end = text.find('\n', pos)
            end = len(text) if end < 0 else end
            tok.val = (val, re.sub(r'//.*', '', text[pos:end]).strip())
            pos = end
        elif kind == 'num':
            tok.val = int(val, 0) if val[:2].lower() in ('0x', '0b') else int(val)
        elif kind == 'str':
            tok.val = unescape(val[1:-1], tok)
        elif kind == 'chr':
            raw = unescape(val[1:-1], tok)
            if len(raw) > 8:
                fail(tok, 'character constant is longer than 8 bytes')
            tok.kind, tok.val = 'num', int.from_bytes(raw, 'little')
        out.append(tok)
    return out


class Node:
    __slots__ = ('op', 'type', 'a', 'b', 'val', 'tok')

    def __init__(self, op, type_, a=None, b=None, val=None, tok=None):
        self.op, self.type, self.a, self.b, self.val, self.tok = op, type_, a, b, val, tok


class Func:
    def __init__(self, name, ret, params, variadic, dll=None):
        self.name, self.ret, self.params = name, ret, params
        self.variadic, self.dll, self.defined = variadic, dll, False


class Scope:

    def __init__(self, func=None):
        self.func, self.vars, self.size, self.labels = func, {}, 0, {}

    def slot(self, size):
        self.size += (max(size, 1) + 7) & ~7
        return -self.size


PREC = {'<<': 10, '>>': 10, '*': 9, '/': 9, '%': 9, '&': 8, '^': 7, '|': 6,
        '+': 5, '-': 5, '<': 4, '>': 4, '<=': 4, '>=': 4, '==': 3, '!=': 3,
        '&&': 2, '^^': 1, '||': 0}
RELATIONAL = {'<', '>', '<=', '>='}
ASSIGN = {'=', '+=', '-=', '*=', '/=', '%=', '&=', '|=', '^=', '<<=', '>>='}
UNSUPPORTED = {'F64': 'floating point', 'try': 'exceptions', 'asm': 'inline assembly',
               'static': 'static locals', 'lock': 'lock blocks'}


def wrap64(n):
    return ((n + (1 << 63)) & ((1 << 64) - 1)) - (1 << 63)


def fold(op, a, b):
    if op in ('/', '%'):
        if b == 0:
            return None
        q = abs(a) // abs(b) * (1 if (a < 0) == (b < 0) else -1)
        return wrap64(q if op == '/' else a - q * b)
    if op in ('<<', '>>'):
        b &= 63
    return wrap64(int({
        '<<': lambda: a << b, '>>': lambda: a >> b, '*': lambda: a * b,
        '&': lambda: a & b, '^': lambda: a ^ b, '|': lambda: a | b,
        '+': lambda: a + b, '-': lambda: a - b, '<': lambda: a < b,
        '>': lambda: a > b, '<=': lambda: a <= b, '>=': lambda: a >= b,
        '==': lambda: a == b, '!=': lambda: a != b,
        '&&': lambda: bool(a) and bool(b), '||': lambda: bool(a) or bool(b),
        '^^': lambda: bool(a) != bool(b)}[op]()))


class Parser:
    def __init__(self, gen):
        self.gen = gen
        self.toks, self.i = [], 0
        self.types, self.funcs, self.globals = dict(BASE), {}, {}
        self.defines = {'TRUE': 1, 'FALSE': 0, 'NULL': 0, 'ON': 1, 'OFF': 0}
        self.defines = {k: [Tok('num', v, '<builtin>', 0)] for k, v in self.defines.items()}
        self.dll = None
        self.top = self.scope = Scope()
        self.breaks, self.switches = [], []
        self.included = set()


    def load(self, path, tok=None):
        path = os.path.abspath(path)
        if path in self.included:
            return []
        self.included.add(path)
        try:
            with open(path, encoding='utf-8') as f:
                text = f.read()
        except OSError as e:
            if tok:
                fail(tok, f'cannot open {path}: {e.strerror}')
            raise CompileError(f'cannot open {path}: {e.strerror}')
        return lex(text, path)

    @property
    def tok(self):
        while True:
            if self.i >= len(self.toks):
                last = self.toks[-1] if self.toks else Tok('', '', '?', 0)
                return Tok('eof', 'end of file', last.file, last.line)
            t = self.toks[self.i]
            if t.kind == 'dir':
                self.directive(t)
            elif t.kind == 'id' and t.val in self.defines:
                body = self.defines[t.val]
                self.toks[self.i:self.i + 1] = [Tok(b.kind, b.val, t.file, t.line) for b in body]
            else:
                return t

    def directive(self, t):
        name, rest = t.val
        here = os.path.dirname(t.file)
        new = []
        if name == '#include':
            m = re.fullmatch(r'"(.+)"', rest)
            if not m:
                fail(t, '#include needs a "file"')
            path = m.group(1) if re.search(r'\.\w+$', m.group(1)) else m.group(1) + '.HC'
            new = self.load(os.path.join(here, path), t)
        elif name == '#define':
            m = re.match(r'([A-Za-z_]\w*)(\(?)\s*(.*)', rest)
            if not m or m.group(2):
                fail(t, '#define takes a plain name (HolyC has no macro functions)')
            body = lex(m.group(3), t.file)
            if any(b.kind == 'id' and b.val == m.group(1) for b in body):
                fail(t, '#define refers to itself')
            self.defines[m.group(1)] = body
        elif name == '#link':
            m = re.fullmatch(r'["<](.+)[">]', rest)
            if not m:
                fail(t, '#link needs a <library>')
            self.dll = m.group(1) if m.group(1).lower().endswith('.dll') else m.group(1) + '.dll'
        elif name == '#embed':
            m = re.fullmatch(r'"(.+)"\s+([A-Za-z_]\w*)', rest)
            if not m:
                fail(t, '#embed needs "file" Name')
            try:
                with open(os.path.join(here, m.group(1)), 'rb') as f:
                    data = f.read()
            except OSError as e:
                fail(t, f'cannot embed {m.group(1)}: {e.strerror}')
            self.globals[m.group(2)] = Node('global', arr(U8, len(data)), val=self.gen.data(data), tok=t)
        else:
            fail(t, f'{name} is not supported')
        self.toks[self.i:self.i + 1] = new

    def at(self, val):
        return self.tok.kind in ('op', 'id') and self.tok.val == val

    def take(self, val):
        if self.at(val):
            self.i += 1
            return True
        return False

    def need(self, val):
        if not self.take(val):
            got = self.tok.val
            fail(self.tok, f"expected '{val}' but found {got!r}")

    def name(self):
        t = self.tok
        if t.kind != 'id':
            fail(t, f'expected a name but found {t.val!r}')
        self.i += 1
        return t.val


    def at_type(self):
        t = self.tok
        if t.kind == 'id' and t.val in UNSUPPORTED:
            fail(t, f'{UNSUPPORTED[t.val]} ({t.val}) not supported')
        return t.kind == 'id' and t.val in self.types

    def base_type(self):
        if not self.at_type():
            fail(self.tok, f'expected a type but found {self.tok.val!r}')
        return self.types[self.name()]

    def stars(self, t):
        while self.take('*'):
            t = ptr(t)
        return t

    def dims(self, t):
        sizes = []
        while self.take('['):
            sizes.append(self.const())
            self.need(']')
        for n in reversed(sizes):
            t = arr(t, n)
        return t

    def const(self):
        tok, n = self.tok, self.expr()
        if n.op != 'num':
            fail(tok, 'expected a constant')
        return n.val

    def class_decl(self, union):
        name = self.name()
        t = self.types.setdefault(name, Type('class', 0, name=name))
        if self.take(';'):
            return
        if self.take(':'):
            parent = self.base_type()
            t.size, t.members = parent.size, dict(parent.members)
        self.need('{')
        while not self.take('}'):
            base = self.base_type()
            while True:
                mt = self.stars(base)
                tok, mname = self.tok, self.name()
                mt = self.dims(mt)
                if mname in t.members:
                    fail(tok, f'member {mname} is declared twice')
                if mt.size == 0:
                    fail(tok, f'member {mname} has no size')
                t.members[mname] = (0 if union else t.size, mt)
                t.size = max(t.size, mt.size) if union else t.size + mt.size
                if not self.take(','):
                    break
            self.need(';')
        self.need(';')

    def params(self):
        out, variadic = [], False
        self.need('(')
        while not self.take(')'):
            if self.take('...'):
                variadic = True
                self.need(')')
                break
            t = self.stars(self.base_type())
            if t is U0 and self.at(')'):
                continue
            pname = self.name() if self.tok.kind == 'id' else ''
            t = self.dims(t)
            if t.kind == 'arr':
                t = ptr(t.to)
            if t.kind == 'class':
                fail(self.tok, 'pass classes by pointer')
            default = None
            if self.take('='):
                default = self.expr()
                if default.op not in ('num', 'str'):
                    fail(self.tok, 'default arguments must be constants')
            out.append((pname, t, default))
            if not self.at(')'):
                self.need(',')
        return out, variadic

    def function(self, tok, name, ret, external, dll):
        params, variadic = self.params()
        f = Func(name, ret, params, variadic, dll)
        old = self.funcs.get(name)
        if old:
            if old.defined and not external:
                fail(tok, f'function {name} is defined twice')
            if len(old.params) != len(params) or old.variadic != variadic:
                fail(tok, f'{name} does not match its earlier declaration')
            f = old
            f.params = params
        self.funcs[name] = f
        if self.take(';'):
            return
        if external:
            fail(self.tok, 'an extern function has no body')
        f.defined = True
        outer, self.scope = self.scope, Scope(f)
        every = list(params)
        if variadic:
            every += [('argc', I64, None), ('argv', ptr(I64), None)]
        for i, (pname, t, _) in enumerate(every):
            self.scope.vars[pname] = Node('local', t, val=16 + 8 * i, tok=tok)
        body = self.block()
        self.check_labels()
        self.gen.function(name, self.scope, len(every), body)
        self.scope = outer

    def check_labels(self):
        for name, (_, placed, tok) in self.scope.labels.items():
            if not placed:
                fail(tok, f'label {name} does not exist')

    def declaration(self):
        external, dll = False, None
        while self.at('public') or self.at('extern'):
            if self.name() == 'extern':
                external = True
                if self.tok.kind == 'str':
                    if self.tok.val.lower() != b'c' or not self.dll:
                        fail(self.tok, 'use extern "c" after a #link line')
                    dll = self.dll
                    self.i += 1
        base, out = self.base_type(), []
        while True:
            t, tok = self.stars(base), self.tok
            if self.at('('):
                fail(tok, 'function pointer variables are not supported')
            name = self.name()
            if self.at('('):
                if self.scope is not self.top:
                    fail(tok, 'functions cannot be nested')
                self.function(tok, name, t, external, dll)
                return Node('block', U0, val=[])
            t = self.dims(t)
            if t.size == 0:
                fail(tok, f'variable {name} has no size')
            table = self.globals if self.scope is self.top else self.scope.vars
            if name in table:
                fail(tok, f'{name} is already declared')
            if self.scope is self.top:
                var = Node('global', t, val=self.gen.bss(t.size), tok=tok)
            else:
                var = Node('local', t, val=self.scope.slot(t.size), tok=tok)
            table[name] = var
            if self.take('='):
                self.initializer(var, out)
            if not self.take(','):
                break
        self.need(';')
        return Node('block', U0, val=out)

    def initializer(self, var, out):
        if var.type.kind != 'arr':
            tok = self.tok
            out.append(self.assign('=', var, self.expr(), tok))
            return
        tok, i = self.tok, 0
        self.need('{')
        while not self.take('}'):
            if i >= var.type.count:
                fail(self.tok, f'too many values for {var.type}')
            self.initializer(self.index(var, Node('num', I64, val=i, tok=tok), tok), out)
            i += 1
            if not self.at('}'):
                self.need(',')


    def expr(self):
        left, tok = self.binary(0), self.tok
        if tok.kind == 'op' and tok.val in ASSIGN:
            self.i += 1
            return self.assign(tok.val, left, self.expr(), tok)
        if self.at('?'):
            fail(tok, 'HolyC has no ?: operator; use if/else')
        return left

    def lvalue(self, n, tok):
        if n.op not in ('local', 'global', 'deref'):
            fail(tok, 'this cannot be assigned to or have its address taken')
        return n

    def scalar(self, n, tok):
        if n.type.kind in ('class', 'void'):
            fail(tok, f'a {n.type} cannot be used as a value')
        return n

    def assign(self, op, left, right, tok):
        self.lvalue(left, tok)
        self.scalar(right, tok)
        if left.type.kind in ('arr', 'class'):
            fail(tok, f'cannot assign to a whole {left.type}; use MemCpy')
        if op in ('+=', '-=') and left.type.kind == 'ptr':
            right = self.scale(right, left.type.to, tok)
        return Node('assign', left.type, left, right, op[:-1], tok)

    def scale(self, n, to, tok):
        return self.arith('*', n, Node('num', I64, val=max(to.size, 1), tok=tok), tok)

    def arith(self, op, a, b, tok):
        self.scalar(a, tok)
        self.scalar(b, tok)
        if a.op == b.op == 'num':
            val = fold(op, a.val, b.val)
            if val is not None:
                return Node('num', I64, val=val, tok=tok)
        if op == '*' and b.op == 'num' and b.val == 1:
            return a
        unsigned = any(x.type.is_ptr() or (x.type.size == 8 and not x.type.signed)
                       for x in ((a,) if op in ('<<', '>>') else (a, b)))
        boolean = PREC[op] <= 4 and op not in ('+', '-')
        if op in ('&&', '||', '^^'):
            return Node('logic', I64, a, b, op, tok)
        n = Node('bin', U64 if unsigned and not boolean else I64, a, b, op, tok)
        n.val = (op, unsigned)
        return n

    def add(self, op, a, b, tok):
        if a.type.is_ptr() and b.type.is_ptr():
            if op == '+':
                fail(tok, 'cannot add two pointers')
            n = self.arith('-', a, b, tok)
            n.type, n.val = I64, ('-', False)
            return self.arith('/', n, Node('num', I64, val=max(a.type.to.size, 1), tok=tok), tok)
        for x, y in ((a, b), (b, a)):
            if x.type.is_ptr():
                y = self.scale(y, x.type.to, tok)
                n = self.arith(op, x, y, tok) if x is a else self.arith(op, y, x, tok)
                n.type = ptr(x.type.to)
                return n
        return self.arith(op, a, b, tok)

    def temp(self, value, tok):
        var = Node('local', U64 if not value.type.signed and value.type.size == 8 else I64,
                   val=self.scope.slot(8), tok=tok)
        return var, Node('assign', var.type, var, value, '', tok)

    def binary(self, level):
        left, chain = self.unary(), None
        while True:
            tok = self.tok
            if tok.kind != 'op' or PREC.get(tok.val, -1) < level:
                return left
            op = tok.val
            self.i += 1
            right = self.binary(PREC[op] + 1)
            if op in RELATIONAL:
                follow = None
                if self.tok.kind == 'op' and self.tok.val in RELATIONAL and right.op != 'num':
                    follow, right = self.temp(self.scalar(right, tok), tok)
                elif self.tok.kind == 'op' and self.tok.val in RELATIONAL:
                    follow = right
                test = self.arith(op, chain or left, right, tok)
                left = self.arith('&&', left, test, tok) if chain else test
                chain = follow
                continue
            left = (self.add if op in '+-' else self.arith)(op, left, right, tok)

    def unary(self):
        tok = self.tok
        if tok.kind == 'op' and tok.val in ('-', '!', '~', '*', '&', '++', '--', '+'):
            self.i += 1
            if tok.val == '&' and self.tok.kind == 'id' and self.tok.val in self.funcs \
                    and self.tok.val not in self.scope.vars:
                f = self.funcs[self.name()]
                if f.dll:
                    fail(tok, 'cannot take the address of an imported function')
                return Node('fnaddr', ptr(U8), val=f, tok=tok)
            n = self.unary()
            if tok.val == '+':
                return n
            if tok.val == '*':
                return self.deref(n, tok)
            if tok.val == '&':
                self.lvalue(n, tok)
                return Node('addr', ptr(n.type), n, tok=tok)
            if tok.val in ('++', '--'):
                return self.step(n, tok.val, False, tok)
            self.scalar(n, tok)
            if n.op == 'num':
                val = {'-': -n.val, '~': ~n.val, '!': int(not n.val)}[tok.val]
                return Node('num', I64, val=wrap64(val), tok=tok)
            return Node('un', I64, n, val=tok.val, tok=tok)
        return self.postfix(self.primary())

    def deref(self, n, tok):
        if not n.type.is_ptr() or n.type.to.kind == 'void':
            fail(tok, f'cannot dereference a {n.type}')
        return Node('deref', n.type.to, n, tok=tok)

    def index(self, n, i, tok):
        if not n.type.is_ptr():
            fail(tok, f'cannot index a {n.type}')
        return self.deref(self.add('+', n, i, tok), tok)

    def step(self, n, op, post, tok):
        self.lvalue(n, tok)
        if n.type.kind not in ('int', 'ptr'):
            fail(tok, f'cannot use {op} on a {n.type}')
        by = max(n.type.to.size, 1) if n.type.kind == 'ptr' else 1
        return Node('step', n.type, n, val=(by if op == '++' else -by, post), tok=tok)

    def primary(self):
        tok = self.tok
        if tok.kind == 'float':
            fail(tok, 'floating point is not supported')
        if tok.kind == 'num':
            self.i += 1
            return Node('num', I64, val=wrap64(tok.val), tok=tok)
        if tok.kind == 'str':
            return self.string()
        if self.take('('):
            n = self.expr()
            self.need(')')
            return n
        if tok.kind != 'id':
            fail(tok, f'expected an expression but found {tok.val!r}')
        if self.take('sizeof'):
            self.need('(')
            t = self.stars(self.base_type()) if self.at_type() else self.expr().type
            self.need(')')
            return Node('num', I64, val=t.size, tok=tok)
        if self.at_type():
            fail(tok, 'HolyC casts go after the value, like x(U8 *)')
        name = self.name()
        for table in (self.scope.vars, self.globals):
            if name in table:
                v = table[name]
                return Node(v.op, v.type, val=v.val, tok=tok)
        if name in self.funcs:
            return self.call(self.funcs[name], tok)
        fail(tok, f'{name} is not defined')

    def string(self):
        tok, data = self.tok, b''
        while self.tok.kind == 'str':
            data += self.tok.val
            self.i += 1
        return Node('str', ptr(U8), val=data, tok=tok)

    def call(self, f, tok):
        args = []
        if self.take('('):
            while not self.take(')'):
                if self.at(','):
                    args.append(None)
                else:
                    args.append(self.scalar(self.expr(), tok))
                if not self.at(')'):
                    self.need(',')
        return self.make_call(f, args, tok)

    def make_call(self, f, args, tok):
        fixed, extra = args[:len(f.params)], args[len(f.params):]
        if extra and not f.variadic:
            fail(tok, f'{f.name} takes {len(f.params)} argument(s), got {len(args)}')
        fixed += [None] * (len(f.params) - len(fixed))
        for i, (pname, _, default) in enumerate(f.params):
            if fixed[i] is None:
                if default is None:
                    fail(tok, f'{f.name} is missing argument {i + 1} ({pname})')
                fixed[i] = default
        if None in extra:
            fail(tok, 'empty argument')
        return Node('call', f.ret, fixed, extra, f, tok)

    def postfix(self, n):
        while True:
            tok = self.tok
            if self.take('['):
                i = self.expr()
                self.need(']')
                n = self.index(n, i, tok)
            elif self.at('.') or self.at('->'):
                self.i += 1
                if tok.val == '->':
                    n = self.deref(n, tok)
                name = self.name()
                if n.type.kind != 'class' or name not in n.type.members:
                    fail(tok, f'{n.type} has no member {name}')
                off, t = n.type.members[name]
                base = Node('addr', ptr(U8), self.lvalue(n, tok), tok=tok)
                base = self.arith('+', base, Node('num', I64, val=off, tok=tok), tok) if off else base
                n = Node('deref', t, base, tok=tok)
            elif self.at('++') or self.at('--'):
                self.i += 1
                n = self.step(n, tok.val, True, tok)
            elif self.at('('):
                self.i += 1
                if not self.at_type():
                    fail(tok, 'this is not a function')
                t = self.stars(self.base_type())
                self.need(')')
                if t.kind not in ('int', 'ptr'):
                    fail(tok, f'cannot cast to {t}')
                n = Node('cast', t, self.scalar(n, tok), tok=tok)
            else:
                return n


    def block(self):
        self.need('{')
        out = []
        while not self.take('}'):
            if self.tok.kind == 'eof':
                fail(self.tok, "missing '}'")
            out.append(self.statement())
        return Node('block', U0, val=out)

    def condition(self):
        self.need('(')
        tok = self.tok
        n = self.scalar(self.expr(), tok)
        self.need(')')
        return n

    def loop_body(self):
        self.breaks.append(self.gen.label())
        body = self.statement()
        return body, self.breaks.pop()

    def statement(self):
        tok = self.tok
        if self.at('{'):
            return self.block()
        if self.take(';'):
            return Node('block', U0, val=[])
        if tok.kind == 'str' or (tok.kind == 'num' and self.gen.is_char_statement(self)):
            fmt = self.string() if tok.kind == 'str' else self.expr()
            args = [fmt]
            while self.take(','):
                args.append(self.scalar(self.expr(), tok))
            self.need(';')
            target = 'Print' if tok.kind == 'str' else 'PutChars'
            if target not in self.funcs:
                fail(tok, f'{target} is not defined')
            return self.make_call(self.funcs[target], args, tok)
        if tok.kind == 'id':
            if tok.val in ('class', 'union'):
                self.i += 1
                self.class_decl(tok.val == 'union')
                return Node('block', U0, val=[])
            if tok.val in ('public', 'extern') or self.at_type():
                return self.declaration()
            handler = getattr(self, 'st_' + tok.val, None)
            if handler:
                self.i += 1
                return handler(tok)
            if tok.val == 'continue':
                fail(tok, 'HolyC has no continue; use goto')
            following = self.toks[self.i + 1] if self.i + 1 < len(self.toks) else None
            if following and following.kind == 'op' and following.val == ':':
                name = self.name()
                self.need(':')
                label = self.goto_label(name, tok, True)
                return Node('label', U0, val=label)
        n = self.expr()
        self.need(';')
        return n

    def goto_label(self, name, tok, place):
        label, placed, first = self.scope.labels.get(name, (None, False, tok))
        if place and placed:
            fail(tok, f'label {name} is defined twice')
        label = self.gen.label() if label is None else label
        self.scope.labels[name] = (label, placed or place, first)
        return label

    def st_goto(self, tok):
        n = Node('jump', U0, val=self.goto_label(self.name(), tok, False))
        self.need(';')
        return n

    def st_break(self, tok):
        if not self.breaks:
            fail(tok, 'break outside a loop or switch')
        self.need(';')
        return Node('jump', U0, val=self.breaks[-1])

    def st_return(self, tok):
        value = None if self.at(';') else self.scalar(self.expr(), tok)
        self.need(';')
        if self.scope.func and value and self.scope.func.ret is U0:
            fail(tok, f'{self.scope.func.name} is U0 and cannot return a value')
        if value and self.scope.func:
            value = Node('cast', self.scope.func.ret, value, tok=tok)
        return Node('return', U0, value)

    def st_if(self, tok):
        cond, then = self.condition(), self.statement()
        other = self.statement() if self.take('else') else None
        return Node('if', U0, cond, then, other)

    def st_while(self, tok):
        cond = self.condition()
        body, end = self.loop_body()
        return Node('loop', U0, cond, body, (None, end))

    def st_do(self, tok):
        body, end = self.loop_body()
        self.need('while')
        cond = self.condition()
        self.need(';')
        return Node('do', U0, cond, body, end)

    def st_for(self, tok):
        self.need('(')
        init = self.statement()
        cond = Node('num', I64, val=1) if self.at(';') else self.scalar(self.expr(), tok)
        self.need(';')
        steps = []
        while not self.take(')'):
            steps.append(self.expr())
            if not self.at(')'):
                self.need(',')
        body, end = self.loop_body()
        loop = Node('loop', U0, cond, body, (Node('block', U0, val=steps), end))
        return Node('block', U0, val=[init, loop])

    def st_switch(self, tok):
        value = self.condition()
        var, store = self.temp(value, tok)
        self.switches.append({'cases': [], 'default': None, 'next': 0})
        body, end = self.loop_body()
        return Node('switch', U0, var, body, (store, self.switches.pop(), end))

    def st_case(self, tok):
        if not self.switches:
            fail(tok, 'case outside a switch')
        sw = self.switches[-1]
        lo = hi = sw['next'] if self.at(':') else self.const()
        if self.take('...'):
            hi = self.const()
        self.need(':')
        if hi < lo:
            fail(tok, 'case range is backwards')
        for a, b, _ in sw['cases']:
            if lo <= b and a <= hi:
                fail(tok, 'this case overlaps an earlier one')
        sw['next'] = hi + 1
        label = self.gen.label()
        sw['cases'].append((lo, hi, label))
        return Node('label', U0, val=label)

    def st_default(self, tok):
        if not self.switches or self.switches[-1]['default'] is not None:
            fail(tok, 'unexpected default')
        self.need(':')
        label = self.switches[-1]['default'] = self.gen.label()
        return Node('label', U0, val=label)

    def program(self):
        out = []
        while self.tok.kind != 'eof':
            out.append(self.statement())
        self.check_labels()
        return Node('block', U0, val=out)


LOAD = {(8, 0): '488b00', (8, 1): '488b00', (4, 1): '486300', (4, 0): '8b00',
        (2, 1): '480fbf00', (2, 0): '0fb700', (1, 1): '480fbe00', (1, 0): '0fb600'}
STORE = {8: '488901', 4: '8901', 2: '668901', 1: '8801'}
EXTEND = {(4, 1): '4863c0', (4, 0): '89c0', (2, 1): '480fbfc0',
          (2, 0): '0fb7c0', (1, 1): '480fbec0', (1, 0): '0fb6c0'}
ALU = {'+': '4801c8', '-': '4829c8', '&': '4821c8', '|': '4809c8',
       '^': '4831c8', '*': '480fafc1'}
SETCC = {'==': (0x94, 0x94), '!=': (0x95, 0x95), '<': (0x9C, 0x92),
         '>': (0x9F, 0x97), '<=': (0x9E, 0x96), '>=': (0x9D, 0x93)}
ARG_REGS = ('488b0c24', '488b542408', '4c8b442410', '4c8b4c2418')
ARG_HOME = ('48894d10', '48895518', '4c894520', '4c894d28')


class Gen:

    def __init__(self):
        self.code, self.rdata, self.bss_size = bytearray(), bytearray(), 0
        self.labels, self.fixups = [], []
        self.names, self.imports, self.called = {}, {}, set()
        self.strings, self.depth, self.exit = {}, 0, None

    @staticmethod
    def is_char_statement(p):
        t = p.toks[p.i + 1] if p.i + 1 < len(p.toks) else None
        return t is not None and t.kind == 'op' and t.val == ';'

    def x(self, hexcode):
        self.code += bytes.fromhex(hexcode)

    def i32(self, n):
        self.code += struct.pack('<i', n)

    def label(self):
        self.labels.append(None)
        return len(self.labels) - 1

    def place(self, label):
        self.labels[label] = len(self.code)

    def ref(self, hexcode, kind, target):
        self.x(hexcode)
        self.fixups.append((len(self.code), kind, target))
        self.i32(0)

    def data(self, blob):
        self.rdata += bytes(-len(self.rdata) % 16)
        at = len(self.rdata)
        self.rdata += blob
        return ('rdata', at)

    def bss(self, size):
        self.bss_size = (self.bss_size + 15) & ~15
        at = self.bss_size
        self.bss_size += size
        return ('bss', at)

    def push(self):
        self.x('50')
        self.depth += 1

    def pop(self, reg):
        self.x({'rax': '58', 'rcx': '59'}[reg])
        self.depth -= 1

    def const(self, reg, n):
        if -2**31 <= n < 2**31:
            self.x({'rax': '48c7c0', 'rcx': '48c7c1'}[reg])
            self.i32(n)
        else:
            self.x({'rax': '48b8', 'rcx': '48b9'}[reg])
            self.code += struct.pack('<q', n)

    def extend(self, t):
        self.x(EXTEND.get((t.size, int(t.signed)), ''))

    def function(self, name, scope, nparams, body):
        self.names[name] = self.label() if name not in self.names else self.names[name]
        self.place(self.names[name])
        self.exit, self.depth = self.label(), 0
        self.x('554889e5')
        for home in ARG_HOME[:nparams]:
            self.x(home)
        size = (scope.size + 15) & ~15
        while size > 4096:
            self.x('4881ec00100000' '48850424')
            size -= 4096
        self.x('4881ec')
        self.i32(size)
        self.stmt(body)
        self.x('31c0')
        self.place(self.exit)
        self.x('c9c3')


    def addr(self, n):
        if n.op == 'local':
            self.x('488d85')
            self.i32(n.val)
        elif n.op == 'global':
            self.ref('488d05', *n.val)
        else:
            self.expr(n.a)

    def binop(self, op, unsigned):
        if op in ALU:
            self.x(ALU[op])
        elif op in ('/', '%'):
            self.x('31d248f7f1' if unsigned else '489948f7f9')
            if op == '%':
                self.x('4889d0')
        elif op == '<<':
            self.x('48d3e0')
        elif op == '>>':
            self.x('48d3e8' if unsigned else '48d3f8')
        else:
            self.x('4839c8')
            self.x(f'0f{SETCC[op][unsigned]:02x}c0' '0fb6c0')

    def expr(self, n):
        getattr(self, 'x_' + n.op)(n)

    def x_num(self, n):
        self.const('rax', n.val)

    def x_str(self, n):
        if n.val not in self.strings:
            self.strings[n.val] = self.data(n.val + b'\0')
        self.ref('488d05', *self.strings[n.val])

    def x_local(self, n):
        self.addr(n)
        if n.type.kind != 'arr':
            self.x(LOAD[n.type.size, int(n.type.signed)])

    x_global = x_deref = x_local

    def x_addr(self, n):
        self.addr(n.a)

    def x_fnaddr(self, n):
        self.called.add(n.val.name)
        self.ref('488d05', 'label', self.fn_label(n.val))

    def fn_label(self, f):
        if f.name not in self.names:
            self.names[f.name] = self.label()
        return self.names[f.name]

    def x_cast(self, n):
        self.expr(n.a)
        self.extend(n.type)

    def x_un(self, n):
        self.expr(n.a)
        self.x({'-': '48f7d8', '~': '48f7d0', '!': '4885c00f94c00fb6c0'}[n.val])

    def operands(self, a, b):
        self.expr(a)
        if b.op == 'num':
            self.const('rcx', b.val)
            return
        self.push()
        self.expr(b)
        self.x('4889c1')
        self.pop('rax')

    def x_bin(self, n):
        self.operands(n.a, n.b)
        self.binop(*n.val)

    def x_logic(self, n):
        if n.val == '^^':
            self.operands(n.a, n.b)
            self.x('4885c00f95c0' '4885c90f95c1' '30c80fb6c0')
            return
        end = self.label()
        self.expr(n.a)
        self.x('4885c00f95c00fb6c0' '4885c0')
        self.ref('0f84' if n.val == '&&' else '0f85', 'label', end)
        self.expr(n.b)
        self.x('4885c00f95c00fb6c0')
        self.place(end)

    def x_assign(self, n):
        self.addr(n.a)
        self.push()
        if n.val:
            self.x(LOAD[n.type.size, int(n.type.signed)])
            self.push()
            self.expr(n.b)
            self.x('4889c1')
            self.pop('rax')
            unsigned = [x.type.is_ptr() or (x.type.size == 8 and not x.type.signed)
                        for x in (n.a, n.b)]
            self.binop(n.val, unsigned[0] if n.val in ('<<', '>>') else any(unsigned))
        else:
            self.expr(n.b)
        self.pop('rcx')
        self.x(STORE[n.type.size])
        self.extend(n.type)

    def x_step(self, n):
        by, post = n.val
        self.addr(n.a)
        self.x('4889c1')
        self.x(LOAD[n.type.size, int(n.type.signed)])
        if post:
            self.x('4889c2')
        self.x('4805')
        self.i32(by)
        self.x(STORE[n.type.size])
        if post:
            self.x('4889d0')
        else:
            self.extend(n.type)

    def x_call(self, n):
        f, args = n.val, list(n.a)
        nfixed = len(args) + (2 if f.variadic else 0)
        base = max(4, nfixed)
        slots = base + len(n.b)
        slots += (self.depth + slots) & 1
        self.x('4881ec')
        self.i32(slots * 8)
        self.depth += slots
        for i, a in list(enumerate(args)) + [(base + i, a) for i, a in enumerate(n.b)]:
            self.expr(a)
            self.x('48898424')
            self.i32(i * 8)
        if f.variadic:
            self.const('rax', len(n.b))
            self.x('48898424')
            self.i32(len(args) * 8)
            self.x('488d8424')
            self.i32(base * 8)
            self.x('48898424')
            self.i32((len(args) + 1) * 8)
        for load in ARG_REGS[:nfixed]:
            self.x(load)
        if f.dll:
            self.imports.setdefault(f.dll, [])
            if f.name not in self.imports[f.dll]:
                self.imports[f.dll].append(f.name)
            self.ref('ff15', 'import', (f.dll, f.name))
        else:
            self.called.add(f.name)
            self.ref('e8', 'label', self.fn_label(f))
        self.x('4881c4')
        self.i32(slots * 8)
        self.depth -= slots
        if f.ret.kind == 'int':
            self.extend(f.ret)


    def stmt(self, n):
        handler = getattr(self, 's_' + n.op, None)
        handler(n) if handler else self.expr(n)

    def branch_false(self, cond, label):
        self.expr(cond)
        self.x('4885c0')
        self.ref('0f84', 'label', label)

    def jump(self, label):
        self.ref('e9', 'label', label)

    def s_block(self, n):
        for s in n.val:
            self.stmt(s)

    def s_label(self, n):
        self.place(n.val)

    def s_jump(self, n):
        self.jump(n.val)

    def s_return(self, n):
        if n.a:
            self.expr(n.a)
        self.jump(self.exit)

    def s_if(self, n):
        other, end = self.label(), self.label()
        self.branch_false(n.a, other)
        self.stmt(n.b)
        if n.val:
            self.jump(end)
        self.place(other)
        if n.val:
            self.stmt(n.val)
        self.place(end)

    def s_loop(self, n):
        step, end = n.val
        top = self.label()
        self.place(top)
        self.branch_false(n.a, end)
        self.stmt(n.b)
        if step:
            self.stmt(step)
        self.jump(top)
        self.place(end)

    def s_do(self, n):
        top = self.label()
        self.place(top)
        self.stmt(n.b)
        self.branch_false(n.a, n.val)
        self.jump(top)
        self.place(n.val)

    def s_switch(self, n):
        store, sw, end = n.val
        self.expr(store)
        for lo, hi, label in sw['cases']:
            skip = self.label()
            self.expr(n.a)
            self.const('rcx', lo)
            self.x('4839c8')
            self.ref('0f8c', 'label', skip)
            self.const('rcx', hi)
            self.x('4839c8')
            self.ref('0f8e', 'label', label)
            self.place(skip)
        self.jump(end if sw['default'] is None else sw['default'])
        self.stmt(n.b)
        self.place(end)


def compile_file(source, output, gui=False, icon=None):
    gen = Gen()
    parser = Parser(gen)
    parser.toks = parser.load(os.path.join(HERE, 'lib', 'Kernel.HC')) + parser.load(source)
    body = parser.program()
    exit_call = parser.make_call(parser.funcs['ExitProcess'],
                                 [Node('num', I64, val=0)], Tok('', '', source, 0))
    body.val.append(exit_call)
    gen.function('$start', parser.top, 0, body)
    for f in parser.funcs.values():
        if f.name in gen.called and not f.defined and not f.dll:
            raise CompileError(f'{source}: error: function {f.name} is declared but never defined')
    icon_data = None
    if icon:
        with open(icon, 'rb') as f:
            icon_data = f.read()
    image = pe.build(gen, gen.labels[gen.names['$start']], gui, icon_data)
    with open(output, 'wb') as f:
        f.write(image)
    return len(image)


def main():
    ap = argparse.ArgumentParser(description='Compile HolyC to a native Windows .exe')
    ap.add_argument('source')
    ap.add_argument('-o', '--output')
    ap.add_argument('--gui', action='store_true', help='do not open a console window')
    ap.add_argument('--icon', help='.ico file for the exe')
    args = ap.parse_args()
    output = args.output or os.path.splitext(args.source)[0] + '.exe'
    try:
        size = compile_file(args.source, output, args.gui, args.icon)
    except (CompileError, OSError) as e:
        sys.exit(str(e))
    print(f'{output}: {size:,} bytes')


if __name__ == '__main__':
    main()
