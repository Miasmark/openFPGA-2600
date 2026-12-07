#!/usr/bin/env python3
"""The AtariVox engine's program (voxsrc.py), two ways (docs/ATARIVOX.md,
"The port"):

- **Python mode** (run_python): the program run as Python, the planner
  and the synthesizer one after the other (each record planned, then
  played): the engine's specification, fast enough to score.
- **The compiler** (compile_program): the same functions as the engine's
  instructions (voxeng.py's assembly), for the emulator and the FPGA.

  voxc.py OUT.wav CODES...     Python mode, the engine's output at 16,052 Hz
  voxc.py --asm OUT.s          the compiled program's assembly

MIT licence, as the rest of the Pocket port's own code.
"""
import ast
import collections
import copy
import inspect
import os
import struct
import sys
import wave

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

M32 = 0xFFFFFFFF


def s32(x):
    x &= M32
    return x - (1 << 32) if x & 0x80000000 else x


def sx(x, bits):
    x &= (1 << bits) - 1
    return x - (1 << bits) if x >> (bits - 1) else x


# ================================================================== Python mode
class Done(Exception):
    pass


class Restart(Exception):
    pass


class State:
    """g: the program's state, scalars and lists, as declared in STATE."""

    def __init__(self, decl):
        for k, n in decl.items():
            setattr(self, k, 0 if n == 1 else [0] * n)


def _mul(a, b, sh):
    assert -(1 << 26) <= a < (1 << 26), ('mul operand', a)
    assert -(1 << 26) <= b < (1 << 26), ('mul operand', b)
    assert sh in (0, 7, 12, 16)
    return s32((a * b) >> sh)


def _shr(x, n):
    assert -(1 << 26) <= x < (1 << 26), ('shr operand', x)
    return x >> n


def _shl(x, n):
    assert -(1 << 26) <= x < (1 << 26), ('shl operand', x)
    return s32(x << n)


class PyRun:
    """voxsrc.py run as Python on a list of codes."""

    def __init__(self, codes, check=True, arrive=None):
        import voxsrc as S
        self.S = S
        self.codes = list(codes)
        # arrive[i]: the chip sample (8,026 Hz) from which byte i is in the FIFO; None: all at once
        self.arrive = list(arrive) if arrive is not None else [0] * len(self.codes)
        self.pos = 0
        self.peek_at = 0
        self.rng = 0x2545F491
        self.rng2 = 0x9E3779B9
        self.out = []
        g = State(S.STATE)
        rom = list(S.ROM)
        S.g = g
        S.rom = rom
        S.roms = [sx(x, 20) for x in rom]
        S.mul = _mul if check else (lambda a, b, sh: s32((sx(a, 27) * sx(b, 27)) >> sh))
        S.shr = _shr if check else (lambda x, n: x >> n)
        S.shl = _shl
        S.wrap = s32
        S.sin32 = lambda ph: -rom[(ph >> 22) & 0x1FF] if ph < 0 else rom[(ph >> 22) & 0x1FF]
        S.inp = self.inp
        S.out = self.out_
        S.tick = self.tick
        S.wait = self.wait
        S.restart = self.restart
        self.g = g

    @staticmethod
    def _xs(x):
        x ^= (x << 13) & M32
        x ^= x >> 17
        x ^= (x << 5) & M32
        return x

    def inp(self, port):
        if port == 0:
            return 1
        if port == 1:
            c = self.codes[self.pos]
            self.pos += 1
            return c
        if port == 2:
            self.rng = self._xs(self.rng)
            return (self.rng >> 16) - 32768
        if port == 3:
            return min(self._here() - self.pos, 64)
        if port == 4:
            j = self.pos + self.peek_at
            return self.codes[j] if j < self._here() else -1
        if port == 6:
            self.rng2 = self._xs(self.rng2)
            return (self.rng2 >> 16) - 32768
        raise ValueError(port)

    def out_(self, port, x):
        if port == 0:
            self.out.append(max(-32768, min(32767, s32(x) >> 1)))
        elif port == 1:
            self.peek_at = x

    def _here(self):
        """bytes arrived by now (the time: the chip samples written)"""
        now = len(self.out) // 2
        n = 0
        while n < len(self.codes) and self.arrive[n] <= now:
            n += 1
        return n

    def tick(self):
        # the planner waits for a byte: done once every code has been read, else time goes on
        if self.pos >= len(self.codes):
            raise Done()
        self.S.svc(1)

    def wait(self):
        self.S.svc(1)

    def restart(self):
        raise Restart()

    def run(self, tail_ms=100):
        S = self.S
        try:
            S.reset_controls()
            S.g.prev_code = -1
            S.main_loop()
        except Done:
            pass
        while self.g.p_ready or self.g.playing:
            S.svc(1)
        n = S.shr(S.mul(tail_ms * 4096, S.TK, 16) + 2048, 12)
        for _ in range(n):
            S.svc(1)
        return self.out


def run_python(codes, check=True, arrive=None):
    return PyRun(codes, check, arrive).run()


# ================================================================== the compiler
class CompileError(Exception):
    pass


# registers: r0 reads 0; the planner's link (LR) and the synthesizer's (LRS); a return value, arguments and
# temporaries both threads share (the synthesizer only runs from the planner's polls, where none is live); the
# rest pinned state and the synthesizer's locals
LR, LRS, RV = 1, 2, 3
ARGS = (4, 5, 6, 7)
TEMPS = tuple(range(8, 13))
PIN_BASE = 13
MEM_WORDS = 1024
MEM_SAVED = 768             # a save state keeps words 0-767 (docs/SAVESTATE.md)
NREGS = 128
S_POOL = 22
BUILTINS = ('mul', 'shr', 'shl', 'wrap', 'sin32', 'inp', 'out', 'tick', 'wait', 'restart', 'min', 'max', 'abs')


def _names(node):
    return {n.id for n in ast.walk(node) if isinstance(n, ast.Name)}


class Func:
    def __init__(self, name, node, thread):
        self.name, self.node, self.thread = name, node, thread
        self.label = ('f_' if thread == 'P' else 's_') + name
        self.params = [a.arg for a in node.args.args]
        self.calls = set()          # functions called
        self.locs = {}              # local -> ('r', n) or ('m', symbol)
        self.mem = []               # memory slots (symbols) of this function's frame
        self.leaf = True
        self.has_loop = False


class Compiler:
    def __init__(self, mod):
        self.mod = mod
        tree = ast.parse(inspect.getsource(mod))
        self.defs = {n.name: n for n in tree.body if isinstance(n, ast.FunctionDef)}
        self.consts = {k: v for k, v in vars(mod).items()
                       if isinstance(v, int) and not isinstance(v, bool) and not k.startswith('_')}
        self.consts.update({'True': 1, 'False': 0})
        # state layout: pinned registers, then data memory from word 64
        self.pin, self.addr = {}, {}
        r = PIN_BASE
        for k in mod.PINNED:
            self.pin[k] = r
            r += mod.STATE[k]
        if r + S_POOL > NREGS:
            raise CompileError('pinned state (%d registers) leaves no room for the synthesizer\'s pool' % (r - PIN_BASE))
        self.s_pool = list(range(r, r + S_POOL))
        self.p_pool = list(range(r + S_POOL, NREGS))
        a = NREGS
        for k, n in mod.STATE.items():
            if k not in self.pin:
                self.addr[k] = a
                a += n
        self.state_end = a
        self.lines = []
        self.nlabel = 0
        self._inline_all()
        self._threads()

    # ------------------------------------------------------------ inlining tiny functions
    def _inlinable(self, name):
        d = self.defs.get(name)
        if d is None:
            return None
        body = [b for b in d.body if not (isinstance(b, ast.Expr) and isinstance(b.value, ast.Constant))]
        if len(body) == 1 and isinstance(body[0], ast.Return) and body[0].value is not None:
            return [a.arg for a in d.args.args], body[0].value
        return None

    def _inline_all(self):
        comp = self

        class T(ast.NodeTransformer):
            def visit_Call(self, node):
                self.generic_visit(node)
                if isinstance(node.func, ast.Name):
                    il = comp._inlinable(node.func.id)
                    if il is not None:
                        params, expr = il
                        uses = {p: sum(1 for n in ast.walk(expr) if isinstance(n, ast.Name) and n.id == p)
                                for p in params}
                        simple = all(isinstance(a, (ast.Name, ast.Constant, ast.Attribute)) or uses[p] <= 1
                                     for p, a in zip(params, node.args))
                        if simple:
                            sub = dict(zip(params, node.args))

                            class R(ast.NodeTransformer):
                                def visit_Name(self, n):
                                    if n.id in sub:
                                        return copy.deepcopy(sub[n.id])
                                    return n
                            return ast.copy_location(R().visit(copy.deepcopy(expr)), node)
                return node
        class TS(ast.NodeTransformer):
            def visit_Expr(self, node):
                c = node.value
                if isinstance(c, ast.Call) and isinstance(c.func, ast.Name) and c.func.id in comp.defs:
                    d = comp.defs[c.func.id]
                    body = [b for b in d.body if not (isinstance(b, ast.Expr) and isinstance(b.value, ast.Constant))]
                    params = [a.arg for a in d.args.args]
                    if len(body) == 1 and isinstance(body[0], (ast.Assign, ast.Expr)) and \
                            all(isinstance(a, (ast.Name, ast.Constant)) or comp._const_ast(a) for a in c.args) and \
                            not any(isinstance(n, ast.Name) and n.id in params for t in getattr(body[0], 'targets', [])
                                    for n in [t]):
                        sub = dict(zip(params, c.args))

                        class R(ast.NodeTransformer):
                            def visit_Name(self, n):
                                if n.id in sub:
                                    return copy.deepcopy(sub[n.id])
                                return n
                        return ast.copy_location(R().visit(copy.deepcopy(body[0])), node)
                return node
        for _ in range(4):
            for name, d in self.defs.items():
                self.defs[name] = ast.fix_missing_locations(TS().visit(T().visit(d)))

    def _const_ast(self, a):
        """An argument made only of module constants and numbers (safe to repeat)."""
        for n in ast.walk(a):
            if isinstance(n, ast.Name) and n.id not in self.consts:
                return False
            if isinstance(n, ast.Call):
                return False
        return True

    # ------------------------------------------------------------ threads and frames
    def _calls(self, node):
        out = set()
        for n in ast.walk(node):
            if isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id in self.defs:
                out.add(n.func.id)
        return out

    def _reach(self):
        funcs = {}
        for thread, root in (('P', 'main'), ('S', 'svc')):
            todo = [root]
            while todo:
                n = todo.pop()
                if (n, thread) in funcs:
                    continue
                old = self.funcs.get((n, thread)) if hasattr(self, 'funcs') else None
                f = Func(n, old.node if old else copy.deepcopy(self.defs[n]), thread)
                f.calls = self._calls(f.node)
                if n in f.calls:
                    raise CompileError('recursion in ' + n)
                funcs[(n, thread)] = f
                todo += list(f.calls)
        self.funcs = funcs

    NO_INLINE = ('main', 'main_loop', 'svc')

    def _inline_single(self):
        """A function called from one place in a thread is written into its caller there (its locals renamed): no
        call, and its locals share the caller's frame."""
        for _ in range(8):
            sites = collections.Counter()
            for (n, t), f in self.funcs.items():
                for c in ast.walk(f.node):
                    if isinstance(c, ast.Call) and isinstance(c.func, ast.Name) and c.func.id in self.defs:
                        sites[(c.func.id, t)] += 1
            changed = False
            for key, f in list(self.funcs.items()):
                f.node.body, did = self._inline_body(f.node.body, f, sites)
                changed |= did
            self._reach()
            if not changed:
                return

    def _inlinable_body(self, name, thread):
        if name in self.NO_INLINE:
            return False
        node = self.funcs[(name, thread)].node
        for n in ast.walk(node):
            if isinstance(n, (ast.While, ast.For)):
                for m in ast.walk(n):
                    if isinstance(m, ast.Return):
                        return False
        return True

    def _inline_body(self, body, f, sites):
        out, did = [], False
        for st in body:
            call, target, form = None, None, None
            if isinstance(st, ast.Expr) and isinstance(st.value, ast.Call):
                call, form = st.value, 'expr'
            elif isinstance(st, ast.Assign) and len(st.targets) == 1 and isinstance(st.value, ast.Call):
                call, target, form = st.value, st.targets[0], 'assign'
            elif isinstance(st, ast.Return) and isinstance(st.value, ast.Call):
                call, form = st.value, 'return'
            if call is not None and isinstance(call.func, ast.Name) and call.func.id in self.defs and \
                    sites.get((call.func.id, f.thread)) == 1 and call.func.id != f.name and \
                    self._inlinable_body(call.func.id, f.thread):
                out += self._expand(call, target, form, f)
                did = True
                continue
            for field in ('body', 'orelse'):
                if hasattr(st, field) and isinstance(getattr(st, field), list) and not isinstance(st, ast.IfExp):
                    nb, d2 = self._inline_body(getattr(st, field), f, sites)
                    setattr(st, field, nb)
                    did |= d2
            out.append(st)
        return out, did

    def _expand(self, call, target, form, f):
        callee = self.funcs[(call.func.id, f.thread)]
        node = copy.deepcopy(callee.node)
        self.nlabel += 1
        pre = '_i%d_' % self.nlabel
        local = set(self._locals(Func(callee.name, node, f.thread)))
        local |= {n.target.id for n in ast.walk(node) if isinstance(n, ast.For)}

        class Ren(ast.NodeTransformer):
            def visit_Name(self, n):
                if n.id in local:
                    n.id = pre + n.id
                return n
        node = Ren().visit(node)
        params = [pre + a.arg for a in node.args.args]
        stmts = [ast.Assign(targets=[ast.Name(id=p, ctx=ast.Store())], value=a) for p, a in zip(params, call.args)]
        body = [b for b in node.body if not (isinstance(b, ast.Expr) and isinstance(b.value, ast.Constant))]
        stmts = [ast.copy_location(x, call) for x in stmts]
        if form == 'return':
            return [ast.fix_missing_locations(x) for x in stmts + body]
        rets = [n for n in ast.walk(ast.Module(body=body, type_ignores=[])) if isinstance(n, ast.Return)]
        tail = body and isinstance(body[-1], ast.Return) and len(rets) == 1

        def ret_stmt(r):
            if target is not None and r.value is not None:
                return [ast.copy_location(ast.Assign(targets=[copy.deepcopy(target)], value=r.value), r)]
            if r.value is not None and any(isinstance(m, ast.Call) for m in ast.walk(r.value)):
                return [ast.copy_location(ast.Expr(value=r.value), r)]
            return []
        if tail or not rets:
            if tail:
                body = body[:-1] + ret_stmt(body[-1])
            new = stmts + body
        else:
            class RetBreak(ast.NodeTransformer):
                def visit_Return(self, r):
                    return ret_stmt(r) + [ast.Break()]
            body = RetBreak().visit(ast.Module(body=body, type_ignores=[])).body
            new = stmts + [ast.While(test=ast.Constant(value=1), body=body + [ast.Break()], orelse=[])]
        return [ast.fix_missing_locations(x if hasattr(x, 'lineno') else ast.copy_location(x, call)) for x in new]

    def _threads(self):
        self._reach()
        self._inline_single()
        # an order where callers come before callees (and no cycle)
        seen, order = set(), []

        def visit(key, path):
            if key in path:
                raise CompileError('recursion: ' + ' -> '.join(k[0] for k in path + [key]))
            if key in seen:
                return
            for c in sorted(self.funcs[key].calls):
                visit((c, key[1]), path + [key])
            seen.add(key)
            order.append(key)
        for key in sorted(self.funcs):
            visit(key, [])
        self.order = list(reversed(order))
        for key in self.order:
            f = self.funcs[key]
            f.leaf = not f.calls
            f.has_loop = any(isinstance(n, ast.While) for n in ast.walk(f.node))
            f.locals = self._locals(f)
        # locals share a slot where their lives don't overlap; the synthesizer's slots are registers (frames by call
        # depth), what doesn't fit goes to memory; the planner's are all in memory
        off = {}
        for key in self.order:
            f = self.funcs[key]
            color = self._colors(f)
            ncol = max(color.values()) + 1 if color else 0
            base = 0 if f.leaf else 1
            if not f.leaf:
                color['.lr'] = -1
            o = off.get(key, 0)
            pool = self.s_pool if key[1] == 'S' else self.p_pool
            used = 0
            for nm, cl in color.items():
                slot = cl + base
                if o + slot < len(pool):
                    f.locs[nm] = ('r', pool[o + slot])
                    used = max(used, slot + 1)
                else:
                    f.locs[nm] = ('m', self._slot(f, '.c%d' % slot))
            for p in f.params:
                if p not in f.locs:
                    f.locs[p] = ('m', self._slot(f, '.unused_' + p))
            for c in f.calls:
                ck = (c, key[1])
                off[ck] = max(off.get(ck, 0), o + used)

    def _colors(self, f):
        """Each local's slot: the locals' lives (from their first to their last mention, over a whole loop when they
        are mentioned in it and outside it), coloured in order of start."""
        occ = collections.defaultdict(list)
        loops = []
        idx = [0]

        def names(node):
            return [n.id for n in ast.walk(node) if isinstance(n, ast.Name)]

        def walk(stmts):
            for st in stmts:
                idx[0] += 1
                i = idx[0]
                if isinstance(st, ast.If):
                    for n in names(st.test):
                        occ[n].append(i)
                    walk(st.body)
                    walk(st.orelse)
                elif isinstance(st, (ast.While, ast.For)):
                    if isinstance(st, ast.While):
                        for n in names(st.test):
                            occ[n].append(i)
                    walk(st.body)
                    idx[0] += 1
                    loops.append((i, idx[0]))
                else:
                    for n in names(st):
                        occ[n].append(i)
        for p in f.params:
            occ[p].append(0)
        walk(f.node.body)
        iv = {}
        for nm in f.locals:
            if occ.get(nm):
                iv[nm] = [min(occ[nm]), max(occ[nm])]
        changed = True
        while changed:
            changed = False
            for a, b in loops:
                for nm, r in iv.items():
                    inside = any(a <= x <= b for x in occ[nm])
                    if inside and (r[0] < a or r[1] > b) and (r[0] > a or r[1] < b):
                        r[0], r[1] = min(r[0], a), max(r[1], b)
                        changed = True
        color = {}
        active = []
        for nm in sorted(iv, key=lambda n: (iv[n][0], n)):
            st, en = iv[nm]
            active = [(e, c) for e, c in active if e >= st]
            taken = {c for e, c in active}
            c = 0
            while c in taken:
                c += 1
            color[nm] = c
            active.append((en, c))
        return color

    def _slot(self, f, nm):
        sym = 'M_%s_%s_%s' % (f.thread, f.name, nm.replace('.', '_'))
        if sym not in f.mem:
            f.mem.append(sym)
        return sym

    def _locals(self, f):
        names = list(f.params)
        unrolled = set()
        for n in ast.walk(f.node):
            if isinstance(n, ast.For):
                unrolled.add(n.target.id)
        for n in ast.walk(f.node):
            tgts = []
            if isinstance(n, ast.Assign):
                tgts = n.targets
            elif isinstance(n, ast.AugAssign):
                tgts = [n.target]
            for t in tgts:
                if isinstance(t, ast.Name) and t.id not in names:
                    if t.id in unrolled:
                        raise CompileError('%s: assigns the loop variable %s' % (f.name, t.id))
                    names.append(t.id)
        return names

    # ------------------------------------------------------------ emission
    def emit(self, s):
        self.lines.append('    ' + s)

    def label(self, name):
        self.lines.append(name + ':')

    def newlabel(self, hint='L'):
        self.nlabel += 1
        return '%s_%d' % (hint, self.nlabel)

    def err(self, node, msg):
        raise CompileError('%s line %d: %s' % (self.f.name, getattr(node, 'lineno', 0), msg))

    # temporaries
    def talloc(self):
        for t in TEMPS:
            if t not in self.live:
                self.live.append(t)
                return t
        raise CompileError('%s: out of temporaries' % self.f.name)

    def tfree(self, r):
        if r in self.live:
            self.live.remove(r)

    def load_const(self, r, v):
        v = s32(v)
        if -32768 <= v <= 32767:
            self.emit('addi r%d, r0, %d' % (r, v))
        elif 0 <= v <= 0xFFFF:
            self.emit('ori  r%d, r0, %d' % (r, v))
        else:
            u = v & M32
            self.emit('lui  r%d, %d' % (r, u >> 16))
            if u & 0xFFFF:
                self.emit('ori  r%d, r%d, %d' % (r, r, u & 0xFFFF))

    # ------------------------------------------------------------ constants
    def const(self, node):
        """The node's value if it is a constant expression, else None."""
        if isinstance(node, ast.Constant) and isinstance(node.value, (int, bool)):
            return int(node.value)
        if isinstance(node, ast.Name):
            if node.id in self.env:
                return self.env[node.id]
            if node.id in self.consts and node.id not in self.f.locs:
                return self.consts[node.id]
            return None
        if isinstance(node, ast.UnaryOp):
            v = self.const(node.operand)
            if v is None:
                return None
            if isinstance(node.op, ast.USub):
                return -v
            if isinstance(node.op, ast.Not):
                return int(not v)
            if isinstance(node.op, ast.Invert):
                return ~v
            return None
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and \
                node.func.id in ('mul', 'shr', 'shl', 'min', 'max', 'abs', 'wrap'):
            vals = [self.const(a) for a in node.args]
            if None in vals:
                return None
            fn = node.func.id
            if fn == 'mul':
                return s32((sx(vals[0], 27) * sx(vals[1], 27)) >> vals[2])
            if fn == 'shr':
                return vals[0] >> vals[1]
            if fn == 'shl':
                return s32(vals[0] << vals[1])
            if fn == 'wrap':
                return s32(vals[0])
            return {'min': min, 'max': max, 'abs': abs}[fn](*vals)
        if isinstance(node, ast.IfExp):
            t = self.const(node.test)
            if t is None:
                return None
            return self.const(node.body if t else node.orelse)
        if isinstance(node, ast.Compare) and len(node.ops) == 1:
            a, b = self.const(node.left), self.const(node.comparators[0])
            if a is None or b is None:
                return None
            return int({ast.Lt: a < b, ast.LtE: a <= b, ast.Gt: a > b, ast.GtE: a >= b, ast.Eq: a == b,
                        ast.NotEq: a != b}[type(node.ops[0])])
        if isinstance(node, ast.BinOp):
            a, b = self.const(node.left), self.const(node.right)
            if a is None or b is None:
                return None
            ops = {ast.Add: lambda: a + b, ast.Sub: lambda: a - b, ast.Mult: lambda: a * b,
                   ast.FloorDiv: lambda: a // b, ast.Mod: lambda: a % b, ast.LShift: lambda: a << b,
                   ast.RShift: lambda: a >> b, ast.BitAnd: lambda: a & b, ast.BitOr: lambda: a | b,
                   ast.BitXor: lambda: a ^ b}
            return ops[type(node.op)]()
        return None

    def linear(self, node):
        """node as (terms, constant): terms a list of (sign, node) whose sum plus the constant is its value."""
        c = self.const(node)
        if c is not None:
            return [], c
        if isinstance(node, ast.BinOp) and isinstance(node.op, (ast.Add, ast.Sub)):
            ta, ca = self.linear(node.left)
            tb, cb = self.linear(node.right)
            if isinstance(node.op, ast.Sub):
                tb = [(-s, n) for s, n in tb]
                cb = -cb
            return ta + tb, ca + cb
        return [(1, node)], 0

    def addr_of(self, node, base):
        """An address expression: (register or None, immediate), base added to the immediate."""
        terms, c = self.linear(node)
        c += base
        if not terms:
            return None, c
        pos = [n for s, n in terms if s > 0]
        neg = [n for s, n in terms if s < 0]
        if len(pos) == 1 and not neg:
            r, owned = self.ev(pos[0])
            if not -32768 <= c <= 32767:
                self.err(node, 'address offset %d out of range' % c)
            if owned:
                return r, c
            return ('keep', r), c
        if not pos:
            r = self.talloc()
            self.emit('add  r%d, r0, r0' % r)
        else:
            r = self.ev_temp(pos[0])
            for n in pos[1:]:
                b, owned = self.ev(n)
                b, owned = self.hold(b, owned)
                self.emit('add  r%d, r%d, r%d' % (r, r, b))
                if owned:
                    self.tfree(b)
        for n in neg:
            b, owned = self.ev(n)
            self.emit('sub  r%d, r%d, r%d' % (r, r, b))
            if owned:
                self.tfree(b)
        if not -32768 <= c <= 32767:
            self.err(node, 'address offset %d out of range' % c)
        return r, c

    # ------------------------------------------------------------ expressions
    @staticmethod
    def has_call(*nodes):
        for n in nodes:
            if n is not None and any(isinstance(m, ast.Call) and isinstance(m.func, ast.Name) and
                                     m.func.id not in ('mul', 'shr', 'shl', 'wrap', 'sin32', 'min', 'max', 'abs')
                                     for m in ast.walk(n)):
                return True
        return False

    def hold(self, r, owned, *later):
        """A value kept while later nodes are evaluated: the return value register is copied first if one of them
        makes a call."""
        if r == RV and not owned and self.has_call(*later):
            t = self.talloc()
            self.emit('add  r%d, r%d, r0' % (t, RV))
            return t, True
        return r, owned

    def ev_temp(self, node):
        """Evaluate into a temporary the caller owns."""
        r, owned = self.ev(node)
        if owned:
            return r
        if r == RV:
            t = self.talloc()
            self.emit('add  r%d, r%d, r0' % (t, RV))
            return t
        t = self.talloc()
        self.emit('add  r%d, r%d, r0' % (t, r))
        return t

    def ev(self, node):
        """Evaluate: (register, owned): owned is a temporary the caller must free."""
        c = self.const(node)
        if c is not None:
            if c == 0:
                return 0, False
            t = self.talloc()
            self.load_const(t, c)
            return t, True
        if isinstance(node, ast.Name):
            loc = self.f.locs.get(node.id)
            if loc is None:
                self.err(node, 'unknown name ' + node.id)
            if loc[0] == 'r':
                return loc[1], False
            t = self.talloc()
            self.emit('ldm  r%d, r0, %s' % (t, loc[1]))
            return t, True
        if isinstance(node, ast.Attribute):
            return self.ev_state(node, None)
        if isinstance(node, ast.Subscript):
            v = node.value
            if isinstance(v, ast.Attribute):
                return self.ev_state(v, node.slice)
            if isinstance(v, ast.Name) and v.id in ('rom', 'roms'):
                r, imm = self.addr_of(node.slice, 0)
                base, t = self.addr_reg(r)
                self.emit('%s r%d, r%d, %d' % ('ldr ' if v.id == 'rom' else 'ldrs', t, base, imm))
                return t, True
            self.err(node, 'subscript of ' + ast.dump(v))
        if isinstance(node, ast.UnaryOp):
            if isinstance(node.op, ast.USub):
                a, owned = self.ev(node.operand)
                t = a if owned else self.talloc()
                self.emit('sub  r%d, r0, r%d' % (t, a))
                return t, True
            if isinstance(node.op, ast.Not):
                return self.ev_bool(node)
            self.err(node, 'unary operator')
        if isinstance(node, ast.BinOp):
            return self.ev_binop(node)
        if isinstance(node, (ast.Compare, ast.BoolOp)):
            return self.ev_bool(node)
        if isinstance(node, ast.IfExp):
            t = self.talloc()
            l_else, l_end = self.newlabel('ie'), self.newlabel('ie')
            self.branch(node.test, l_else, False)
            self.ev_into(node.body, t)
            self.emit('j    ' + l_end)
            self.label(l_else)
            self.ev_into(node.orelse, t)
            self.label(l_end)
            return t, True
        if isinstance(node, ast.Call):
            return self.ev_call(node)
        self.err(node, 'expression ' + type(node).__name__)

    def ev_into(self, node, t):
        c = self.const(node)
        if c is not None:
            self.load_const(t, c)
            return
        r, owned = self.ev(node)
        if r != t:
            self.emit('add  r%d, r%d, r0' % (t, r))
        if owned and r != t:
            self.tfree(r)

    def ev_bool(self, node):
        l_true, l_end = self.newlabel('bt'), self.newlabel('b')
        if isinstance(node, ast.Compare) and not any(isinstance(n, ast.Call) for n in ast.walk(node)):
            t = self.talloc()
            self.emit('addi r%d, r0, 1' % t)
            self.branch(node, l_end, True)
            self.emit('add  r%d, r0, r0' % t)
            self.label(l_end)
            return t, True
        self.branch(node, l_true, True)
        t = self.talloc()
        self.emit('add  r%d, r0, r0' % t)
        self.emit('j    ' + l_end)
        self.label(l_true)
        self.emit('addi r%d, r0, 1' % t)
        self.label(l_end)
        return t, True

    def state_loc(self, node):
        if not (isinstance(node.value, ast.Name) and node.value.id == 'g'):
            self.err(node, 'attribute of something other than g')
        return node.attr

    def ev_state(self, attr, index):
        name = self.state_loc(attr)
        if name in self.pin:
            k = 0
            if index is not None:
                k = self.const(index)
                if k is None:
                    self.err(attr, 'register state %s indexed by a variable' % name)
            return self.pin[name] + k, False
        if name not in self.addr:
            self.err(attr, 'unknown state ' + name)
        if index is None:
            t = self.talloc()
            self.emit('ldm  r%d, r0, %d' % (t, self.addr[name]))
            return t, True
        r, imm = self.addr_of(index, self.addr[name])
        base, t = self.addr_reg(r)
        self.emit('ldm  r%d, r%d, %d' % (t, base, imm))
        return t, True

    def addr_reg(self, r):
        """(base register, result register) for a load through addr_of's register."""
        if r is None:
            return 0, self.talloc()
        if isinstance(r, tuple):
            return r[1], self.talloc()
        return r, r

    def ev_binop(self, node):
        op = node.op
        a_c, b_c = self.const(node.left), self.const(node.right)
        if isinstance(op, (ast.Add, ast.Sub)):
            terms, c = self.linear(node)
            if len(terms) == 1 and terms[0][0] > 0 and -32768 <= c <= 32767:
                a, owned = self.ev(terms[0][1])
                t = a if owned else self.talloc()
                self.emit('addi r%d, r%d, %d' % (t, a, c))
                return t, True
            a, owned_a = self.ev(node.left)
            a, owned_a = self.hold(a, owned_a, node.right)
            b, owned_b = self.ev(node.right)
            t = a if owned_a else (b if owned_b else self.talloc())
            self.emit('%s r%d, r%d, r%d' % ('add ' if isinstance(op, ast.Add) else 'sub ', t, a, b))
            if owned_a and owned_b:
                self.tfree(b)
            return t, True
        if isinstance(op, (ast.BitAnd, ast.BitOr)) and (b_c is not None or a_c is not None):
            k, other = (b_c, node.left) if b_c is not None else (a_c, node.right)
            if 0 <= k <= 0xFFFF:
                a, owned = self.ev(other)
                t = a if owned else self.talloc()
                self.emit('%s r%d, r%d, %d' % ('andi' if isinstance(op, ast.BitAnd) else 'ori ', t, a, k))
                return t, True
        if isinstance(op, (ast.BitAnd, ast.BitOr, ast.BitXor)):
            a, owned_a = self.ev(node.left)
            a, owned_a = self.hold(a, owned_a, node.right)
            b, owned_b = self.ev(node.right)
            t = a if owned_a else (b if owned_b else self.talloc())
            ins = {ast.BitAnd: 'and ', ast.BitOr: 'or  ', ast.BitXor: 'xor '}[type(op)]
            self.emit('%s r%d, r%d, r%d' % (ins, t, a, b))
            if owned_a and owned_b:
                self.tfree(b)
            return t, True
        if isinstance(op, ast.Mult):
            if a_c is not None and b_c is None:
                return self.ev_mulk(node.right, a_c, node)
            if b_c is not None:
                return self.ev_mulk(node.left, b_c, node)
            return self.ev_mul(node.left, node.right, 0)
        self.err(node, 'operator ' + type(op).__name__)

    def ev_muli(self, x, k, sh):
        a, owned = self.ev(x)
        t = a if owned else self.talloc()
        self.emit('muli r%d, r%d, %d, %d' % (t, a, k, sh))
        return t, True

    def ev_mulk(self, x, k, node):
        """x times a constant: adds for 2 and 4, else the multiply (x must fit 27 bits)."""
        a, owned = self.ev(x)
        t = a if owned else self.talloc()
        if k == 2:
            self.emit('add  r%d, r%d, r%d' % (t, a, a))
        elif k == 4:
            self.emit('add  r%d, r%d, r%d' % (t, a, a))
            self.emit('add  r%d, r%d, r%d' % (t, t, t))
        elif -32768 <= k <= 65535:
            self.emit('muli r%d, r%d, %d, 0' % (t, a, k))
        else:
            if not -(1 << 26) <= k < (1 << 26):
                self.err(node, 'constant factor too large')
            kk = self.talloc()
            self.load_const(kk, k)
            self.emit('mul  r%d, r%d, r%d, 0' % (t, a, kk))
            self.tfree(kk)
        return t, True

    def ev_mul(self, x, y, sh):
        kx, ky = self.const(x), self.const(y)
        if ky is not None and -32768 <= ky <= 65535:
            return self.ev_muli(x, ky, sh)
        if kx is not None and -32768 <= kx <= 65535:
            return self.ev_muli(y, kx, sh)
        a, owned_a = self.ev(x)
        a, owned_a = self.hold(a, owned_a, y)
        b, owned_b = self.ev(y)
        t = a if owned_a else (b if owned_b else self.talloc())
        self.emit('mul  r%d, r%d, r%d, %d' % (t, a, b, sh))
        if owned_a and owned_b:
            self.tfree(b)
        return t, True

    # ------------------------------------------------------------ calls
    def ev_call(self, node):
        if not isinstance(node.func, ast.Name):
            self.err(node, 'call of an attribute')
        fn = node.func.id
        args = node.args
        if fn == 'mul':
            sh = self.const(args[2])
            if sh not in (0, 7, 12, 16):
                self.err(node, 'mul shift %r' % sh)
            k = self.const(args[1])
            return self.ev_mul(args[0], args[1], sh)
        if fn in ('shr', 'shl'):
            n = self.const(args[1])
            if n is None:
                self.err(node, fn + ' by a variable')
            a, owned = self.ev(args[0])
            if n == 0:
                return a, owned
            t = a if owned else self.talloc()
            if fn == 'shl':
                if n == 1:
                    self.emit('add  r%d, r%d, r%d' % (t, a, a))
                elif n <= 16:
                    self.emit('muli r%d, r%d, %d, 0' % (t, a, 1 << n))
                else:
                    self.err(node, 'shift by %d' % n)
            elif n <= 12:
                self.emit('muli r%d, r%d, %d, 12' % (t, a, 1 << (12 - n)))
            elif n <= 16:
                self.emit('muli r%d, r%d, %d, 16' % (t, a, 1 << (16 - n)))
            else:
                self.err(node, 'shift by %d' % n)
            return t, True
        if fn == 'wrap':
            return self.ev(args[0])
        if fn == 'sin32':
            a, owned = self.ev(args[0])
            t = self.talloc()
            l = self.newlabel('sn')
            self.emit('sin  r%d, r%d' % (t, a))
            self.emit('bge  r%d, r0, %s' % (a, l))
            self.emit('sub  r%d, r0, r%d' % (t, t))
            self.label(l)
            if owned:
                self.tfree(a)
            return t, True
        if fn == 'inp':
            t = self.talloc()
            self.emit('in   r%d, %d' % (t, self.const(args[0])))
            return t, True
        if fn in ('min', 'max'):
            t = self.ev_temp(args[0])
            # (a copy: never the return value register)
            for x in args[1:]:
                b, owned = self.ev(x)
                l = self.newlabel('mm')
                # min: keep t when t < b; max: keep t when t >= b
                self.emit('%s r%d, r%d, %s' % ('blt ' if fn == 'min' else 'bge ', t, b, l))
                self.emit('add  r%d, r%d, r0' % (t, b))
                self.label(l)
                if owned:
                    self.tfree(b)
            return t, True
        if fn == 'abs':
            t = self.ev_temp(args[0])
            l = self.newlabel('ab')
            self.emit('bge  r%d, r0, %s' % (t, l))
            self.emit('sub  r%d, r0, r%d' % (t, t))
            self.label(l)
            return t, True
        if fn in ('out', 'tick', 'wait', 'restart'):
            self.stmt_call(node)
            return 0, False
        if fn not in self.defs:
            self.err(node, 'unknown function ' + fn)
        self.call(fn, args)
        if getattr(self, 'void_call', False):
            return 0, False
        return RV, False

    def call(self, fn, args):
        self.void_call = False
        callee = self.funcs[(fn, self.f.thread)]
        if len(args) != len(callee.params) or len(args) > len(ARGS):
            self.err(args[0] if args else None, 'call of %s with %d arguments' % (fn, len(args)))
        regs = []
        for i, a in enumerate(args):
            if self.simple_arg(a):
                regs.append(None)
                continue
            r, owned = self.ev(a)
            if owned and not self.has_call(*args[i + 1:]) and self.retarget(r, ARGS[i]):
                self.tfree(r)
                regs.append(('placed', False))
                continue
            if not owned and r in ARGS + (RV,):
                t = self.talloc()
                self.emit('add  r%d, r%d, r0' % (t, r))
                r, owned = t, True
            regs.append((r, owned))
        mine = [x[0] for x in regs if x is not None and x[1] and x[0] != 'placed']
        saved = [t for t in self.live if t not in mine]
        for i, t in enumerate(saved):
            self.emit('stm  r%d, r0, %s' % (t, self._slot(self.f, '.ts%d' % i)))
        for i, x in enumerate(regs):
            if x is None:
                self.ev_simple(args[i], ARGS[i])
                continue
            r, owned = x
            if r == 'placed':
                continue
            if r != ARGS[i]:
                self.emit('add  r%d, r%d, r0' % (ARGS[i], r))
            if owned:
                self.tfree(r)
        self.emit('jal  r%d, %s' % (LR if self.f.thread == 'P' else LRS, callee.label))
        for i, t in enumerate(saved):
            self.emit('ldm  r%d, r0, %s' % (t, self._slot(self.f, '.ts%d' % i)))

    def simple_arg(self, a):
        """A constant or a local: evaluated straight into its argument register (no call can change it)."""
        if self.const(a) is not None:
            return True
        return isinstance(a, ast.Name) and a.id in self.f.locs

    def ev_simple(self, a, reg):
        c = self.const(a)
        if c is not None:
            self.load_const(reg, c)
            return
        loc = self.f.locs[a.id]
        if loc[0] == 'r':
            self.emit('add  r%d, r%d, r0' % (reg, loc[1]))
        else:
            self.emit('ldm  r%d, r0, %s' % (reg, loc[1]))

    def poll(self):
        """The planner gives the synthesizer its turn: in 0, and svc if anything is flagged."""
        l = self.newlabel('po')
        self.emit('in   r%d, 0' % ARGS[0])
        self.emit('beq  r%d, r0, %s' % (ARGS[0], l))
        self.emit('jal  r%d, %s' % (LRS, self.funcs[('svc', 'S')].label))
        self.label(l)

    # ------------------------------------------------------------ conditions
    NEG = {ast.Lt: ast.GtE, ast.GtE: ast.Lt, ast.Gt: ast.LtE, ast.LtE: ast.Gt, ast.Eq: ast.NotEq, ast.NotEq: ast.Eq}

    def branch(self, node, label, when):
        """Branch to label if node's truth is when."""
        c = self.const(node)
        if c is not None:
            if bool(c) == when:
                self.emit('j    ' + label)
            return
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Not):
            return self.branch(node.operand, label, not when)
        if isinstance(node, ast.BoolOp):
            is_and = isinstance(node.op, ast.And)
            if is_and != when:
                # and/False, or/True: any one decides
                for v in node.values:
                    self.branch(v, label, when)
            else:
                skip = self.newlabel('bo')
                for v in node.values[:-1]:
                    self.branch(v, skip, not when)
                self.branch(node.values[-1], label, when)
                self.label(skip)
            return
        if isinstance(node, ast.Compare):
            if len(node.ops) != 1:
                self.err(node, 'chained comparison')
            op = type(node.ops[0])
            if not when:
                op = self.NEG[op]
            a, owned_a = self.ev(node.left)
            a, owned_a = self.hold(a, owned_a, node.comparators[0])
            b, owned_b = self.ev(node.comparators[0])
            ins = {ast.Lt: ('blt', a, b), ast.GtE: ('bge', a, b), ast.Gt: ('blt', b, a), ast.LtE: ('bge', b, a),
                   ast.Eq: ('beq', a, b), ast.NotEq: ('bne', a, b)}[op]
            self.emit('%s  r%d, r%d, %s' % (ins + (label,)))
            if owned_a:
                self.tfree(a)
            if owned_b:
                self.tfree(b)
            return
        r, owned = self.ev(node)
        self.emit('%s  r%d, r0, %s' % ('bne' if when else 'beq', r, label))
        if owned:
            self.tfree(r)

    # ------------------------------------------------------------ statements
    def store(self, target, r):
        if isinstance(target, ast.Name):
            loc = self.f.locs.get(target.id)
            if loc is None:
                self.err(target, 'assignment to ' + target.id)
            if loc[0] == 'r':
                if loc[1] != r:
                    self.emit('add  r%d, r%d, r0' % (loc[1], r))
            else:
                self.emit('stm  r%d, r0, %s' % (r, loc[1]))
            return
        index = None
        attr = target
        if isinstance(target, ast.Subscript):
            attr, index = target.value, target.slice
        if not isinstance(attr, ast.Attribute):
            self.err(target, 'assignment target')
        name = self.state_loc(attr)
        if name in self.pin:
            k = 0 if index is None else self.const(index)
            if k is None:
                self.err(target, 'register state indexed by a variable')
            if self.pin[name] + k != r:
                self.emit('add  r%d, r%d, r0' % (self.pin[name] + k, r))
            return
        if name not in self.addr:
            self.err(target, 'unknown state ' + name)
        if index is None:
            self.emit('stm  r%d, r0, %d' % (r, self.addr[name]))
            return
        if r == RV and self.has_call(index):
            t = self.talloc()
            self.emit('add  r%d, r%d, r0' % (t, RV))
            self.store(target, t)
            self.tfree(t)
            return
        a, imm = self.addr_of(index, self.addr[name])
        if isinstance(a, tuple):
            self.emit('stm  r%d, r%d, %d' % (r, a[1], imm))
        else:
            self.emit('stm  r%d, r%d, %d' % (r, a or 0, imm))
            if a is not None:
                self.tfree(a)

    def target_reg(self, target):
        """A register the value can be computed straight into (a register local or pinned state)."""
        if isinstance(target, ast.Name):
            loc = self.f.locs.get(target.id)
            if loc and loc[0] == 'r':
                return loc[1]
        return None

    def stmt(self, s):
        self.lines.append(';@%d' % s.lineno)
        if self.live:
            raise CompileError('%s line %d: temporaries left live: %r' % (self.f.name, s.lineno, self.live))
        if isinstance(s, ast.Expr):
            if isinstance(s.value, ast.Constant):
                return
            if isinstance(s.value, ast.Call):
                return self.stmt_call(s.value)
            self.err(s, 'expression statement')
        if isinstance(s, ast.Assign):
            if len(s.targets) != 1:
                self.err(s, 'multiple targets')
            return self.assign(s.targets[0], s.value)
        if isinstance(s, ast.AugAssign):
            return self.assign(s.target, ast.copy_location(ast.BinOp(left=copy.deepcopy(s.target), op=s.op,
                                                                     right=s.value), s))
        if isinstance(s, ast.If):
            l_else, l_end = self.newlabel('if'), self.newlabel('fi')
            self.branch(s.test, l_else if s.orelse else l_end, False)
            self.block(s.body)
            if s.orelse:
                self.emit('j    ' + l_end)
                self.label(l_else)
                self.block(s.orelse)
            self.label(l_end)
            return
        if isinstance(s, ast.While):
            top, end = self.newlabel('wh'), self.newlabel('we')
            self.label(top)
            if self.f.thread == 'P':
                self.poll()
            self.branch(s.test, end, False)
            self.loops.append((top, end))
            self.block(s.body)
            self.loops.pop()
            self.emit('j    ' + top)
            self.label(end)
            return
        if isinstance(s, ast.For):
            it = s.iter
            if not (isinstance(it, ast.Call) and isinstance(it.func, ast.Name) and it.func.id == 'range'):
                self.err(s, 'for over something other than range')
            bounds = [self.const(a) for a in it.args]
            if None in bounds:
                self.err(s, 'range with variable bounds')
            end = self.newlabel('fe')
            for v in range(*bounds):
                nxt = self.newlabel('fn')
                self.env[s.target.id] = v
                self.loops.append((nxt, end))
                self.block(s.body)
                self.loops.pop()
                self.label(nxt)
            self.env.pop(s.target.id, None)
            self.label(end)
            return
        if isinstance(s, ast.Break):
            self.emit('j    ' + self.loops[-1][1])
            return
        if isinstance(s, ast.Continue):
            self.emit('j    ' + self.loops[-1][0])
            return
        if isinstance(s, ast.Return):
            if s.value is not None:
                self.ev_into(s.value, RV)
            self.emit('j    ' + self.f.label + '_ret')
            return
        if isinstance(s, ast.Pass):
            return
        self.err(s, 'statement ' + type(s).__name__)

    RETARGET = ('add', 'sub', 'and', 'or', 'xor', 'addi', 'andi', 'ori', 'lui', 'mul', 'muli', 'sin', 'ldr', 'ldrs',
                'ldm', 'in')

    def retarget(self, r, dest):
        """If the last instruction computed r (a temporary), make it write dest instead; True if done."""
        import re
        if not self.lines:
            return False
        m = re.match(r'^    (\w+)(\s+)r(\d+)(,.*)$', self.lines[-1])
        if m and m.group(1) in self.RETARGET and int(m.group(3)) == r and r in TEMPS:
            self.lines[-1] = '    %s%sr%d%s' % (m.group(1), m.group(2), dest, m.group(4))
            return True
        return False

    def assign(self, target, value):
        r, owned = self.ev(value)
        dest = None
        if isinstance(target, ast.Name):
            loc = self.f.locs.get(target.id)
            if loc and loc[0] == 'r':
                dest = loc[1]
        elif isinstance(target, ast.Attribute) and self.state_loc(target) in self.pin:
            dest = self.pin[self.state_loc(target)]
        elif isinstance(target, ast.Subscript) and isinstance(target.value, ast.Attribute) and \
                self.state_loc(target.value) in self.pin and self.const(target.slice) is not None:
            dest = self.pin[self.state_loc(target.value)] + self.const(target.slice)
        if dest is not None and owned and self.retarget(r, dest):
            self.tfree(r)
            return
        self.store(target, r)
        if owned:
            self.tfree(r)

    def stmt_call(self, node):
        fn = node.func.id
        if fn == 'out':
            r, owned = self.ev(node.args[1])
            self.emit('out  %d, r%d' % (self.const(node.args[0]), r))
            if owned:
                self.tfree(r)
            return
        if fn in ('tick', 'wait'):
            if self.f.thread != 'P':
                self.err(node, fn + ' in the synthesizer')
            self.poll()
            return
        if fn == 'restart':
            self.emit('j    ' + self.funcs[('main_loop', 'P')].label + '_body')
            return
        self.void_call = True
        r, owned = self.ev(node)
        self.void_call = False
        if owned:
            self.tfree(r)

    def block(self, body):
        for s in body:
            self.stmt(s)

    # ------------------------------------------------------------ functions
    def function(self, f):
        self.f = f
        self.env = {}
        self.live = []
        self.loops = []
        self.lines.append('; ---- %s (%s)' % (f.name, 'planner' if f.thread == 'P' else 'synthesizer'))
        self.label(f.label)
        link = LR if f.thread == 'P' else LRS
        if not f.leaf and f.name != 'main':
            loc = f.locs['.lr']
            if loc[0] == 'r':
                self.emit('add  r%d, r%d, r0' % (loc[1], link))
            else:
                self.emit('stm  r%d, r0, %s' % (link, loc[1]))
        for i, p in enumerate(f.params):
            loc = f.locs[p]
            if loc[0] == 'r':
                self.emit('add  r%d, r%d, r0' % (loc[1], ARGS[i]))
            else:
                self.emit('stm  r%d, r0, %s' % (ARGS[i], loc[1]))
        self.label(f.label + '_body')
        if f.thread == 'P' and (f.calls or f.has_loop):
            self.poll()
        self.block(f.node.body)
        self.label(f.label + '_ret')
        if f.name == 'main':
            self.emit('j    ' + f.label + '_body')
            return
        if not f.leaf:
            loc = f.locs['.lr']
            if loc[0] == 'r':
                self.emit('jr   r%d' % loc[1])
            else:
                self.emit('ldm  r%d, r0, %s' % (link, loc[1]))
                self.emit('jr   r%d' % link)
        else:
            self.emit('jr   r%d' % link)

    def memory_layout(self):
        """Data memory for the functions' frames (locals that live there, links, saved temporaries), by call depth
        within each thread; the synthesizer's after the planner's (it runs inside the planner's polls)."""
        equ = {}
        top = self.state_end
        for thread in ('P', 'S'):
            off = {}
            end = top
            for key in self.order:
                if key[1] != thread:
                    continue
                f = self.funcs[key]
                o = off.get(key, top)
                for i, sym in enumerate(f.mem):
                    equ[sym] = o + i
                for c in f.calls:
                    ck = (c, thread)
                    off[ck] = max(off.get(ck, top), o + len(f.mem))
                end = max(end, o + len(f.mem))
            top = end
        if top > MEM_SAVED:
            raise CompileError('data memory: %d words, more than the %d a save state keeps' % (top, MEM_SAVED))
        return equ, top

    @staticmethod
    def peephole(lines):
        """Small clean-ups: a move of a value just computed into a temporary (its only use) is folded into the
        instruction that computed it; a load straight after a store to the same place is dropped."""
        import re
        out = []
        i = 0
        ins = re.compile(r'^    (\w+)\s+r(\d+)(.*)$')
        while i < len(lines):
            l = lines[i]
            if i + 1 < len(lines):
                n = lines[i + 1]
                m1 = ins.match(l)
                m2 = re.match(r'^    add\s+r(\d+), r(\d+), r0$', n)
                if m1 and m2 and m1.group(1) in ('add', 'sub', 'and', 'or', 'xor', 'addi', 'andi', 'ori', 'lui', 'mul',
                                                 'muli',
                                                 'sin', 'ldr', 'ldrs', 'ldm', 'in') \
                        and m2.group(2) == m1.group(2) and int(m1.group(2)) in TEMPS:
                    # the temporary must be dead after: next use is a write or it isn't read before the next label
                    t = m1.group(2)
                    dead = True
                    for k in range(i + 2, len(lines)):
                        x = lines[k]
                        if not x.startswith('    '):
                            break
                        mm = ins.match(x)
                        if re.search(r'\br%s\b' % t, x.split(',', 1)[1] if ',' in x else ''):
                            dead = False
                            break
                        if mm and mm.group(2) == t and mm.group(1) not in ('stm', 'beq', 'bne', 'blt', 'bge', 'bltu',
                                                                           'out', 'jr'):
                            break
                        if x.strip().startswith(('j ', 'jal', 'jr', 'beq', 'bne', 'blt', 'bge', 'bltu')):
                            dead = False
                            break
                    else:
                        dead = False
                    if dead and lines[i + 1 + 1:i + 2] is not None:
                        out.append('    %s r%s%s' % (m1.group(1).ljust(4), m2.group(1), m1.group(3)))
                        i += 2
                        continue
                ms = re.match(r'^    stm\s+r(\d+), r0, (\S+)$', l)
                ml = re.match(r'^    ldm\s+r(\d+), r0, (\S+)$', n)
                if ms and ml and ms.group(2) == ml.group(2) and ms.group(1) == ml.group(1):
                    out.append(l)
                    i += 2
                    continue
            out.append(l)
            i += 1
        return out

    def compile(self):
        self.lines = ['; generated by tools/atarivox/voxc.py from voxsrc.py', 'reset:',
                      '    j    ' + self.funcs[('main', 'P')].label]
        for key in self.order:
            self.function(self.funcs[key])
        for _ in range(3):
            self.lines = self.peephole(self.lines)
        equ, top = self.memory_layout()
        head = ['.equ %s %d' % (k, v) for k, v in sorted(equ.items())]
        return '\n'.join(head + self.lines) + '\n', top


def compile_program():
    import voxeng
    import voxsrc
    c = Compiler(voxsrc)
    asm, mem_top = c.compile()
    words, labels, regs, prog = voxeng.assemble(asm)
    info = 'program %d of %d words; data memory %d of %d words (state %d)' % (
        len(words), voxeng.IROM_WORDS, mem_top, MEM_WORDS, c.state_end)
    return words, asm, info, labels, c


def write_wav(path, samples, rate=16052):
    """The engine's output (Q16) as a 16-bit WAV."""
    with wave.open(path, 'wb') as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(struct.pack('<%dh' % len(samples),
                                  *samples))


def main():
    if sys.argv[1] == '--asm':
        words, asm, info, labels, c = compile_program()
        open(sys.argv[2], 'w').write(asm)
        print(info)
        return
    out = sys.argv[1]
    codes = [int(x.rstrip(','), 0) for x in sys.argv[2:] if x.rstrip(',')]
    write_wav(out, run_python(codes))


if __name__ == '__main__':
    main()
