#!/usr/bin/env python3
"""Per-keystroke latency: nvim_input(key) -> first UI flush that redraws anything.

Runs the user's init.vim profile in 3 windows twice (hints off, then on) at a human
tapping pace. Exit 1 when the hints-on p99 exceeds --budget (one 60fps frame).
Usage: python3 latency.py [--n 200] [--gap 0.1] [--budget 16]"""
import json, os, sys, threading, time, subprocess, statistics, argparse
import msgpack
import verify  # reuse FIXTURE_LUA / init_vim_config

class Client:
    def __init__(self):
        self.p = subprocess.Popen([os.environ.get("NVIM_BIN","nvim"), "--embed", "--headless", "-u", "NONE",
            "-i", "NONE", "-n", "--cmd", "set rtp^=" + verify.REPO],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        self.seq = 0; self.resp = {}; self.cv = threading.Condition()
        self.cursor = None; self.flushes = []; self.dirty = False  # (t, dirty)
        self.lock = threading.Lock()
        threading.Thread(target=self._read, daemon=True).start()
    def _read(self):
        u = msgpack.Unpacker(raw=False, ext_hook=lambda c, d: msgpack.unpackb(d))
        while True:
            chunk = os.read(self.p.stdout.fileno(), 65536)
            if not chunk: return
            now = time.perf_counter()
            u.feed(chunk)
            for m in u:
                if m[0] == 1:
                    with self.cv: self.resp[m[1]] = m; self.cv.notify_all()
                elif m[0] == 2 and m[1] == "redraw":
                    for name, *ups in m[2]:
                        for up in ups:
                            if name in ("grid_cursor_goto", "grid_line", "grid_scroll"): self.dirty = True
                            elif name == "flush":
                                with self.lock: self.flushes.append((now, self.dirty))
                                self.dirty = False
    def rpc(self, method, args=()):
        with self.cv:
            self.seq += 1; s = self.seq
            self.p.stdin.write(msgpack.packb([0, s, method, list(args)])); self.p.stdin.flush()
            if not self.cv.wait_for(lambda: s in self.resp, 10): raise TimeoutError(method)
            m = self.resp.pop(s)
        if m[2]: raise RuntimeError(m[2])
        return m[3]
    def send_input(self, key):
        # notification: no response wait, so the sender never blocks on a busy nvim
        self.p.stdin.write(msgpack.packb([2, "nvim_input", [key]])); self.p.stdin.flush()
    def lua(self, code, *a): return self.rpc("nvim_exec_lua", [code, list(a)])

INSTR = r'''
local core, words = require('hellshake_yano.core'), require('hellshake_yano.words')
_G.__hy = {}
local detect, show = words.detect, core.show
local d
words.detect = function(...) local t=vim.uv.hrtime(); local r=detect(...); d=(vim.uv.hrtime()-t)/1e6; return r end
core.show = function(...) local t=vim.uv.hrtime(); local r=show(...)
  table.insert(_G.__hy, {detect=d, show=(vim.uv.hrtime()-t)/1e6}); return r end
'''

def pct(v, q): v = sorted(v); return v[min(len(v)-1, int(len(v)*q))] if v else 0.0

def run(args, hints_on):
    c = Client()
    try:
        c.rpc("nvim_ui_attach", [120, 40, {"rgb": True, "ext_linegrid": True}])
        c.lua("vim.cmd('enew!')" + verify.FIXTURE_LUA)
        c.rpc("nvim_exec2", [verify.init_vim_config(), {}])
        if args.windows > 1:
            c.lua("vim.cmd('vsplit'); vim.cmd('split'); vim.cmd('enew')" + verify.FIXTURE_LUA + "vim.cmd('wincmd t')")
        c.lua("local h=require('hellshake_yano'); h.setup(vim.g.hellshake_yano); h.activate()" +
              ("" if hints_on else "; h.disable()"))
        c.lua(INSTR)
        c.lua("vim.api.nvim_win_set_cursor(0,{1,0})")
        c.rpc("nvim_command", ["redraw"]); time.sleep(0.3)
        lat, missed, hint_lat = [], 0, []
        for i in range(args.n):
            with c.lock: start_idx = len(c.flushes)
            t0 = time.perf_counter(); c.send_input(args.key)
            # wait for a flush that shows a different cursor position
            got = None; deadline = t0 + 2
            while time.perf_counter() < deadline and got is None:
                with c.lock:
                    for t, cur in c.flushes[start_idx:]:
                        if cur: got = t; break
                if got is None: time.sleep(0.0005)
            if got is None: missed += 1
            else: lat.append((got - t0) * 1000)
            nxt = t0 + args.gap
            while time.perf_counter() < nxt: time.sleep(0.0005)
            with c.lock: last = [t for t, d in c.flushes[start_idx:] if d]
            if i % 2 == 1 and last: hint_lat.append((last[-1] - t0) * 1000)
        time.sleep(0.3)
        eng = c.lua("return _G.__hy")
        err = c.lua("return vim.v.errmsg")
    finally:
        c.p.kill()
    return {"hints": hints_on, "n": len(lat), "missed": missed,
            "p50": statistics.median(lat) if lat else None, "p99": pct(lat, .99), "max": max(lat) if lat else None,
            "over16": sum(x > 16 for x in lat), "shows": len(eng),
            "detect_p50": statistics.median([e["detect"] for e in eng]) if eng else 0,
            "show_p50": statistics.median([e["show"] for e in eng]) if eng else 0,
            "show_max": max([e["show"]+e["detect"] for e in eng]) if eng else 0,
            "hint_p50": statistics.median(hint_lat) if hint_lat else None, "hint_p99": pct(hint_lat, .99),
            "lat": lat, "errmsg": err}

ap = argparse.ArgumentParser()
ap.add_argument("--n", type=int, default=150); ap.add_argument("--gap", type=float, default=0.1)
ap.add_argument("--key", default="j"); ap.add_argument("--windows", type=int, default=3)
ap.add_argument("--out"); ap.add_argument("--budget", type=float, default=16.0)
a = ap.parse_args()
res = [run(a, False), run(a, True)]
for r in res:
    print(json.dumps({k: (round(v, 2) if isinstance(v, float) else v) for k, v in r.items() if k != "lat"}, ensure_ascii=False))
if a.out:
    json.dump(res, open(a.out, "w"))
ok = res[1]["missed"] == 0 and res[1]["p99"] <= a.budget and not res[1]["errmsg"]
print(("PASS" if ok else "FAIL") + f" hints-on key->flush p99={res[1]['p99']:.2f}ms budget={a.budget}ms")
sys.exit(0 if ok else 1)
