"""Volume behaviour: set-up stays inaudible, and the in-game volume also works in speaker mode."""
import array
import asyncio
import math
import os
import pathlib
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "companion"))

from neondial import bridge  # noqa: E402
from neondial.providers import system as S  # noqa: E402

LUA = pathlib.Path(__file__).parents[1] / "vortex_package/bin/x64/plugins/cyber_engine_tweaks/mods/NeonDial/init.lua"


class Sink:
    def __init__(self):
        self.data = []

    def feed_live(self, b):
        self.data.append(b)

    def flush(self):
        pass


def tone(amp, n=2048):
    return array.array("h", [max(-32768, min(32767, int(amp * math.sin(i / 9)))) for i in range(n) for _ in (0, 1)]).tobytes()


class PC(S.SystemProvider):
    """A pretend PC whose capture is taken after the app's mixer volume (like the real one this was found on)."""

    def __init__(self, tmp, profile=(None, None, None), late_session=False):
        self._profile = profile
        super().__init__({}, Sink())
        self.helper = pathlib.Path("fake")
        self.capture = FakeCapture(self)
        self.sessions, self.late, self.playing = {10: 1.0}, late_session, False

    def _load_profile(self):
        return self._profile

    async def _ctl_info(self):
        return "applemusic-web", self.playing

    async def _ctl_play(self):
        self.playing = True
        return True

    async def _ctl_pause(self):
        self.playing = False

    async def _candidates(self, exes):
        return [("app audio session", p, "include") for p in self.sessions], set(self.sessions), True, True

    async def _volume(self, vol, pids):
        prev = {p: v for p, v in self.sessions.items() if p in pids}
        if vol >= 0:
            self.sessions.update({p: vol for p in prev})
        return prev


class FakeCapture(S.Capture):
    def __init__(self, pc):
        super().__init__(pc.engine, "fake")
        self.pc, self.alive = pc, False

    running = property(lambda self: self.alive)

    async def start(self, pid, mode="include"):
        await self.stop()
        self.gain, self.max_peak, self.real_chunks, self.last_audio, self._fade = 1.0, 0, 0, 0.0, None
        self._peaks.clear()
        self.mismatch.clear()
        self.alive, self.t0 = True, asyncio.get_running_loop().time()
        self.proc = type("P", (), {"pid": 99})()
        self.task = asyncio.ensure_future(self.loop())

    async def stop(self):
        self.alive = False
        if self.task:
            self.task.cancel()
        self.task = None

    async def command(self, text):
        _, vol, gain, *pids = text.split()
        await self.pc._volume(float(vol), {int(p) for p in pids})
        self.gain = float(gain)

    async def loop(self):
        now = asyncio.get_running_loop().time
        while self.alive:
            if self.pc.late and now() - self.t0 > 0.1:
                self.pc.late, self.pc.sessions[11] = False, 1.0          # the player opens a second, full-volume session
            data = tone(6000 * max(self.pc.sessions.values()) * self.gain)
            rms = float(S.audioop.rms(data, 2))
            self._peaks.append((S.time.monotonic(), S.audioop.max(data, 2), rms ** 2))
            self.last_audio, self.real_chunks = S.time.monotonic(), self.real_chunks + 1
            self._deliver(data, rms)
            await asyncio.sleep(0.02)


@pytest.fixture(autouse=True)
def files(tmp_path, monkeypatch):
    monkeypatch.setattr(S, "STATE_FILE", tmp_path / "v.json")
    monkeypatch.setattr(S, "PROFILE_FILE", tmp_path / "p.json")


def steady(sink):
    lv = [S.audioop.rms(b, 2) for b in sink.data]
    return lv, lv[20:]


@pytest.mark.parametrize("profile,late", [((None, None, None), False), ((True, 25.0, "app audio session"), False),
                                          ((True, 25.0, "app audio session"), True),
                                          ((True, 25.0, "active audio session"), True)])
def test_tune_in_never_bursts_or_dips(tmp_path, profile, late):
    async def main():
        pc = PC(tmp_path, profile, late)
        await pc.play()
        await asyncio.sleep(5.5)
        out = list(pc.engine.data)
        fallback = pc.fallback
        await pc.pause()
        return pc, out, fallback
    pc, out, fallback = asyncio.run(main())
    assert fallback is None and out
    lv = [S.audioop.rms(b, 2) for b in out]
    want = S.audioop.rms(tone(6000), 2)
    assert max(lv) < want * 1.3                                       # no burst
    assert min(lv[20:]) > want * 0.7                                  # no dip once it has faded in
    assert set(pc.sessions.values()) == {1.0} and not pc.capture.running     # everything put back


def test_boost_never_reaches_the_game_unducked(tmp_path):
    async def main():
        pc = PC(tmp_path, (True, 25.0, "app audio session"))
        await pc.play()
        await asyncio.sleep(2)
        pc.sessions[12] = 1.0                                         # e.g. the next song starts in a new session
        await asyncio.sleep(1.5)
        out, vols = list(pc.engine.data), dict(pc.sessions)
        await pc.pause()
        return out, vols
    out, vols = asyncio.run(main())
    want = S.audioop.rms(tone(6000), 2)
    assert max(S.audioop.rms(b, 2) for b in out) < want * 1.3
    assert max(vols.values()) == pytest.approx(S.FLOOR)


def test_speaker_mode_follows_game_volume_and_recovers(tmp_path):
    async def main():
        pc = PC(tmp_path)
        pc.fail_streak, pc.fail_time, pc.last_failure = 2, S.time.monotonic(), "why"
        await pc.set_game_volume(80)
        await pc.play()
        first, st = dict(pc.sessions), pc.state()
        await pc.set_game_volume(40)
        second = dict(pc.sessions)
        await pc.pause()
        after = dict(pc.sessions)
        pc.fail_time -= S.RETRY_AFTER + 1
        return first, second, after, st, pc._game_mix()
    first, second, after, st, retry = asyncio.run(main())
    assert first[10] == pytest.approx(0.8) and second[10] == pytest.approx(0.4) and after[10] == 1.0
    assert st["speakers"] and st["fallback"] == "why" and retry


def test_status_file_busy_is_retried(tmp_path, monkeypatch):
    calls, real = [], os.replace

    def busy(a, b):
        calls.append(1)
        if len(calls) < 3:
            raise PermissionError(5, "busy")
        real(a, b)
    monkeypatch.setattr(bridge.os, "replace", busy)
    (tmp_path / "a").write_text("x")
    assert asyncio.run(bridge.replace_file(tmp_path / "a", tmp_path / "b")) and (tmp_path / "b").read_text() == "x"


def test_overlay_follows_the_setting_the_game_changes():
    lupa = pytest.importorskip("lupa")
    lua = lupa.LuaRuntime()
    lua.execute('''
      vals = {CarRadioVolume=90, RadioportVolume=100}; mounted = true; vols = {}; sent = {}; ev = {}; hooks = {}; clock = 0
      os.clock = function() return clock end
      status = "ts=" .. os.time() .. "\\ntuned=1\\n"
      io.open = function(n, m)
        if n == "status.txt" then return {read=function() return status end, close=function() end} end
        if n == "command.txt" then return {write=function(_, t) sent[#sent+1] = t end, close=function() end} end
      end
      local st = {volume=1.0, channels={[-1]=true}}
      function GetMod() return {radioManager={managerP={radioObjects={}}, getRadioByName=function() return st end}} end
      Game = {GetSettingsSystem=function() return {GetVar=function(_, g, n) return {GetValue=function() return vals[n] end} end} end,
              GetPlayer=function() return {GetWorldPosition=function() return {x=0,y=0,z=0} end,
                                           GetMountedVehicle=function() return mounted and {} or nil end} end}
      RadioExt = {SetVolume=function(ch, v) vols[ch] = v end}
      function ObserveAfter(c, f, cb) hooks[c .. "." .. f] = cb end
      function registerForEvent(n, cb) ev[n] = cb end
      function registerHotkey() end
      function print() end
      function run(n) for i = 1, n do clock = clock + 0.11; ev.onUpdate(0.11) end end
    ''')
    lua.execute(LUA.read_text(encoding="utf-8"))
    g = lua.globals()
    g.ev.onInit()
    g.run(12)
    assert g.vols[-1] == pytest.approx(0.36) and g.sent[1] == "gamevol=90\n"
    g.vals.CarRadioVolume = 45                                        # A pressed
    g.hooks["RadioVolumeSettingsController.ChangeValue"](None)
    g.run(1)
    assert g.vols[-1] == pytest.approx(0.18) and g.sent[len(g.sent)] == "gamevol=45\n"
    g.mounted = False                                                 # out of the car: the other setting counts
    g.run(1)
    assert g.vols[-1] == pytest.approx(0.4)
