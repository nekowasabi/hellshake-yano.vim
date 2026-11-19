import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "verify-hellshake-yano"))
from cancel_keys import reset, start
from verify import doctor


PROFILE = r"""
let g:hellshake_yano = {'multiWindowMode': v:true, 'directionalHintFilter': v:true,
      \ 'singleCharKeys': '/', 'multiCharKeys': 'BHJKL', 'cancelKeys': [],
      \ 'perKeyMotionCount': {'w': 2}, 'suppressOnKeyRepeat': v:false}
"""

STATE = """
local hints = require('hellshake_yano.core').get_state()
local win = vim.api.nvim_get_current_win()
local labels = {}
local shown = false
for _, float in ipairs(vim.api.nvim_list_wins()) do
  local config = vim.api.nvim_win_get_config(float)
  if config.relative ~= '' and not config.hide
      and vim.wo[float].winhighlight:find('HellshakeYano') then
    shown = true
    break
  end
end
for _, target in ipairs(hints.targets) do
  labels[target.hint] = {target.winid, target.line, target.col - 1}
end
local cursor = vim.api.nvim_win_get_cursor(win)
return {position = {win, cursor[1], cursor[2]}, visible = hints.visible,
        shown = shown, prefix = hints.prefix, labels = labels}
"""

FIXTURE = """
local lines = {}
for i = 1, 400 do lines[i] = 'alpha beta gamma delta epsilon zeta theta iota kappa' end
vim.api.nvim_buf_set_lines(0, 0, -1, false, lines)
vim.api.nvim_win_set_cursor(0, {150, 10})
vim.cmd('normal! zz')
"""

MOTIONS = {"h": (0, -1), "j": (1, 0), "k": (-1, 0), "l": (0, 1)}
WORD_MOTIONS = {"b": (0, -6), "e": (0, 4), "w": (0, 6)}


def wait_for(nvim, condition):
    deadline = time.monotonic() + 0.4
    while True:
        state = nvim.lua(STATE)
        if condition(state) or time.monotonic() >= deadline:
            return state
        time.sleep(0.005)


def check(nvim, prefix, key, motion=None):
    reset(nvim)
    nvim.lua(FIXTURE)
    nvim.rpc("nvim_input", ["ww"])
    nvim.wait_visible(True)
    before = nvim.lua(STATE)
    if not before["shown"]:
        raise RuntimeError("ヒントのフロートが表示されていません")

    win, line, col = before["position"]
    label = prefix + key
    if motion is None:
        expected = before["labels"].get(label)
        if expected is None or expected == before["position"]:
            raise RuntimeError(f"{label} のジャンプ先を準備できません")
    else:
        expected = [win, line + motion[0], col + motion[1]]

    if prefix:
        nvim.rpc("nvim_input", [prefix])
        after_prefix = wait_for(nvim, lambda s: s["prefix"] == prefix)
        if (
            not after_prefix["visible"] or not after_prefix["shown"]
            or after_prefix["prefix"] != prefix or after_prefix["position"] != before["position"]
        ):
            print(f"FAIL {label}: {prefix} 入力後に元の位置でヒントが表示されていません")
            return False

    nvim.rpc("nvim_input", [key])
    after = wait_for(
        nvim, lambda s: not s["visible"] and not s["shown"] and s["position"] == expected
    )
    hidden = not after["visible"] and not after["shown"]
    passed = hidden and after["position"] == expected
    print(
        f"{'PASS' if passed else 'FAIL'} {label}: "
        f"カーソル={after['position']} 期待={expected} ヒント消去={hidden}"
    )
    return passed


def main():
    with tempfile.TemporaryDirectory() as out:
        nvim = start(out, PROFILE, True)
        try:
            problems = doctor(nvim)
            if problems:
                raise RuntimeError(", ".join(problems))
            results = [
                check(nvim, prefix, key, motion)
                for prefix in ("", "B")
                for key, motion in MOTIONS.items()
            ]
            results.extend(check(nvim, "B", key.upper()) for key in MOTIONS)
            nvim.lua("""
                local config = vim.g.hellshake_yano
                config.multiCharKeys = 'BEW'
                config.cancelKeys = {'b', 'e', 'w'}
                require('hellshake_yano').setup(config)
                """)
            for key, motion in WORD_MOTIONS.items():
                upper = key.upper()
                results.extend((
                    check(nvim, "", key, motion),
                    check(nvim, upper, key, motion),
                    check(nvim, upper, upper),
                ))
        finally:
            nvim.close()
    print(f"{sum(results)}/{len(results)} 件合格")
    return 0 if all(results) else 1


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (OSError, RuntimeError, TimeoutError) as exc:
        print(f"検証条件エラー {exc}", file=sys.stderr)
        sys.exit(2)
