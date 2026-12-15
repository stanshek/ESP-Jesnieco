"""Native GSP host checks. Swipe left for home → Token → quota → team → home."""
import json
import os
from pathlib import Path
import re
import shlex
import socket
import subprocess
import sys
import tempfile
import time

ROOT = Path.home() / 'Library/Caches/ESP-Jesnieco-Build'
WORK = ROOT / 'esp-mosaico-vibe'
GSP = WORK / 'projects/jesnieco/managed_components/espressif__esp-gsp'
TOOLS = Path.home() / '.cache/esp-mosaico'
sys.dont_write_bytecode = True
sys.path.insert(0, str(GSP / 'tools/sim_bridge'))
from rpc_client import Peer

CAMERA_EVENTS = {
    'camera': 'open cancel open shutter cancel open shutter retake shutter upload reply',
    'camera-lock': 'open shutter lock',
    'absent': 'open absent',
    'bad-frames': 'open incomplete',
}
TEAM_MODES = ('team', 'team-lock', 'team-offline')
TEAM_ROW_Y = (163, 229, 295, 361)
TEAM_TAB_Y = 99


def sensors(out, light=80, motion=0, upper=0, lower=0):
    # The 100 ms native poller must never see a partially updated sample.
    tmp = out/'sensors.tmp'
    tmp.write_text(f'{light} {motion} {upper} {lower}\n')
    tmp.replace(out/'sensors.txt')


def inspect(peer, out, state, loops, interaction):
    def call(method, **args):
        reply = peer.call(method, args)
        assert 'result' in reply, method
        result = reply['result']
        assert not isinstance(result, dict) or not result.get('result_code'), method
        peer.notifications.clear()

    def snap(name, delay=1.6):
        time.sleep(delay)
        path = out / (name + '.png')
        call('screenshot', format='png', path=str(path))
        assert path.stat().st_size > 100
        return path.read_bytes()

    def settled(name, other):
        # A full redraw can span multiple RPC frames. Only retain the first
        # stable, different page, then verify it again on the return swipe.
        deadline = time.monotonic() + 5
        current = snap(name, 2.75)
        while time.monotonic() < deadline:
            next_frame = snap(name, .4)
            if current != other and current == next_frame:
                return current
            current = next_frame
        raise AssertionError('incomplete page transition at ' + name)

    def expect_dashboard(name, expected=None):
        # The PC bridge uses individual RPCs to restore the contents. Wait
        # for a matching frame and make sure the next frame stays identical.
        if expected is None:
            expected = reference
        until = time.monotonic() + 3.5
        while snap(name, .15) != expected:
            assert time.monotonic() < until, f'unstable dashboard at {name}'
        assert snap(name, .08) == expected

    def touch(x, y, pressed=True):
        call('feed_pointer', x=x, y=y, pressed=pressed)
        time.sleep(.045)

    def tap(x, y):
        touch(x, y)
        time.sleep(.09)
        touch(x, y, False)

    def drag(a, b, y=224, held=None):
        for step in range(6):
            touch(a + (b-a)*step//5, y)
        # Hold past the portrait's long-press threshold before releasing.
        frame = snap(held, .6) if held else None
        touch(b, y, False)
        return frame

    def scroll(start, end):
        for step in range(6):
            touch(220, start + (end-start)*step//5)
        touch(220, end, False)

    def team_back():
        tap(75, TEAM_TAB_Y)

    time.sleep(.4)
    home = snap('home')
    if state in TEAM_MODES:
        if state == 'team-lock':
            # Release the pending background response only after the board's
            # normal 12 s dark timeout. No notification may cover or wake it.
            asleep = snap('team-sleep', 12.5)
            assert asleep != home
            (out/'team-ready').touch()
            assert snap('team-sleep-after-update', 1.4) == asleep, 'team update woke the screen'
            sensors(out, motion=1)
            assert snap('team-wake', .6) != asleep
            sensors(out)
            time.sleep(1.8)
        elif state == 'team':
            snap('team-banner', .45)
            tap(232, 45)
            after_tap = snap('team-former-entry', .7)

        # Rightward lap: home → work center → quotas → Token → home.
        drag(95, 355)
        reference = settled('team-legacy' if state == 'team-offline' else 'team-overview', home)
        assert reference != home
        assert snap('team-stable', .35) == reference, 'team view has not settled'
        if state == 'team-offline':
            tap(240, TEAM_ROW_Y[-1])
            assert snap('team-unavailable', .9) == reference, 'offline row opened details'
            tap(363, 391)
            assert snap('team-no-brief', .9) == reference, 'offline control was accepted'
            drag(95, 355)
            last = settled('quota-legacy', reference)
            assert last != reference and snap('quota-legacy-stable', .3) == last
        elif state == 'team-lock':
            tap(240, TEAM_ROW_Y[0])
            last = settled('team-before-lock', reference)
            assert last != reference
        else:
            assert after_tap != reference, 'removed header shortcut opened the work center'
            # Viewing an approval is informational. It must never submit a decision.
            tap(240, TEAM_ROW_Y[0])
            detail = snap('team-detail', .9)
            assert detail != reference
            tap(230, 358)
            expect_dashboard('team-detail-readonly', detail)
            team_back()
            expect_dashboard('team-actions')
            tap(378, TEAM_TAB_Y)
            agents = snap('team-agents', .9)
            assert agents not in (reference, detail)
            scroll(330, 143)
            agents2 = snap('team-agents-2', .9)
            assert agents2 not in (reference, detail, agents)
            tap(240, TEAM_ROW_Y[0])
            assert snap('team-gemini', .9) not in (reference, agents, agents2)
            team_back()
            expect_dashboard('team-agents-restored', agents2)
            scroll(143, 330)
            expect_dashboard('team-agents-top', agents)
            tap(240, TEAM_ROW_Y[-1])
            t3 = snap('team-t3', .9)
            assert t3 not in (reference, agents, agents2)
            tap(240, TEAM_ROW_Y[0])
            assert snap('team-t3-detail', .9) not in (reference, t3, detail)
            team_back()
            expect_dashboard('team-t3-return', t3)
            team_back()
            expect_dashboard('team-all-return', agents)
            tap(98, TEAM_TAB_Y)
            expect_dashboard('team-restored')
            row_drag = drag(95, 355, TEAM_ROW_Y[2], 'team-row-drag')
            assert row_drag == reference, 'swipe opened details'
            quota = settled('quota', reference)
            assert quota != reference and snap('quota-stable', .3) == quota
            drag(95, 355)
            token = settled('team-right-token', quota)
            assert token not in (reference, quota) and snap('team-token-stable', .3) == token
            drag(95, 355)
            returned = snap('team-return')
            assert returned not in (reference, quota, token)

            # Leftward lap: home → Token → quotas → work center → home.
            idle = {returned}
            for _ in range(22):
                idle.add(snap('team-idle', .065))
            portrait_drag = drag(355, 95, 224, 'team-portrait-drag')
            assert portrait_drag in idle, 'swipe triggered portrait action'
            expect_dashboard('team-left-token', token)
            drag(355, 95)
            expect_dashboard('quota-left', quota)
            drag(355, 95)
            expect_dashboard('team-left-overview')
            bottom_drag = drag(415, 308, 391, 'team-bottom-drag')
            assert bottom_drag == reference, 'swipe opened a task'
            assert snap('team-left-home') not in (reference, quota, token)
            drag(95, 355)
            expect_dashboard('team-reopened')
            # Native unread is owned by the source. Only opening the separate
            # fallback "new completion" detail may issue one Jesnieco receipt.
            tap(240, TEAM_TAB_Y)
            inbox = settled('team-inbox', reference)
            assert inbox not in (reference, agents)
            tap(240, TEAM_ROW_Y[0])
            unread = settled('team-unread', inbox)
            assert unread not in (inbox, detail)
            team_back()
            expect_dashboard('team-still-unread', inbox)
            tap(240, TEAM_ROW_Y[2])
            fresh = settled('team-fresh', inbox)
            assert fresh not in (unread, inbox, detail)
            team_back()
            last = settled('team-after-seen', fresh)
            assert last not in (fresh, unread, inbox, reference)
            tap(240, TEAM_ROW_Y[2])
            expect_dashboard('team-no-duplicate', last)
            tap(240, TEAM_ROW_Y[0])
            expect_dashboard('team-native-preserved', unread)
            team_back()
            expect_dashboard('team-final', last)
        tap(413, 45)
        # The transient locking view masks content before the keyboard loads.
        # Compare the final PIN keyboard across online, sleeping and old bridges.
        locked = settled('team-locked', last)
        assert locked != last and snap('team-still-locked', 1) == locked
        return locked

    if state in CAMERA_EVENTS:
        def preview(name):
            live = snap(name, 1.95)
            assert snap(name + '-moving', .65) != live, 'preview is static'
            return live

        tap(346, 44)
        if state in ('absent', 'bad-frames'):
            last = snap('missing-camera' if state == 'absent' else 'first-frame-error', 2.4)
            assert last != home
        elif state == 'camera-lock':
            preview('preview')
            tap(240, 436)
            last = snap('before-lock', 1.2)
            assert snap('still', .6) == last, 'review did not freeze'
        else:
            live = preview('preview')
            tap(80, 44)
            assert snap('cancelled', 1.1) != live
            tap(346, 44)
            preview('reopened')
            tap(240, 436)
            first = snap('first-shot', 1.1)
            tap(80, 44)
            assert snap('discarded', 1.1) != first
            tap(346, 44)
            preview('live')
            tap(240, 436)
            frozen = snap('review', 1.1)
            drag(240, 100)
            assert snap('blocked-swipe', .7) == frozen, 'review changed on swipe'
            tap(125, 430)
            assert preview('retake') != frozen
            tap(240, 436)
            second = snap('review-again', 1.1)
            assert snap('still', .7) == second, 'second review did not freeze'
            tap(317, 430)
            reading = snap('reading', 1.1)
            assert reading != second
            last = snap('readback', 2.5)
            assert last != reading
        tap(414, 45)
        locked = snap('camera-lock', 1.25)
        assert locked != last and snap('still-locked', 1.1) == locked
        return locked
    if interaction:
        sensors(out, upper=1)
        wave = snap('upper', .44)
        sensors(out)
        time.sleep(.8)
        sensors(out, lower=1)
        assert snap('lower', .44) != wave
        sensors(out)
        time.sleep(.8)
        sensors(out, light=0)
        dark = snap('dim', 4)
        sleeping = snap('sleep', 9.5)
        assert sleeping != dark
        # Keep ambient light unchanged to isolate the PIR wake-up.
        sensors(out, light=0, motion=1)
        assert snap('wake', .5) != sleeping
        sensors(out)
        time.sleep(.8)
    if state == 'more':
        touch(176, 417)
        touch(176, 417, False)
        snap('second')
    # Short left from home/reply opens Token. Short right returns to the
    # exact previous view without passing through the work center.
    drag(240, 234)
    reference = snap('dashboard')
    if interaction:
        sensors(out, upper=1)
        assert snap('dashboard-touch', .6) == reference
        sensors(out)
    drag(240, 246)
    assert snap('return') != reference
    drag(355, 95)
    expect_dashboard('again')
    for i in range(loops):
        # Race the previous response with a new swipe while animating the pet.
        turns = ((101, 361), (348, 99)) if i % 2 else ((240, 246), (240, 234))
        for index, (x0, x1) in enumerate(turns):
            touch(x0, 225)
            touch(x1, 225)
            touch(x1, 225, False)
            if index == 0:
                assert snap(f'back-{i}', .20) != reference
        expect_dashboard(f'round-{i}')
    if state == 'more':
        drag(110, 345)
        snap('resumed')
        touch(332, 418)
        touch(332, 418, False)
        snap('next')
        drag(360, 97)
        assert snap('after-more') == reference
    touch(413, 45)
    touch(413, 45, False)
    locked = snap('locked')
    assert locked != reference
    if interaction:
        sensors(out, motion=1, lower=1)
        assert snap('locked-touch', .8) == locked
    return reference


def run(mode):
    os.umask(0o077)
    out = Path(tempfile.mkdtemp(dir=ROOT, prefix='tok-'))
    print(mode, out, flush=True)
    state, _, mode = mode.rpartition(':')
    loops = (12 if mode == 'loading' else 4) if state else 0
    state = state or 'ready'
    assert state in ('ready', 'reply', 'more')
    if mode in CAMERA_EVENTS or mode in TEAM_MODES:
        state = mode
    interaction = mode == 'interaction'
    if interaction:
        assert state == 'ready' and not loops, 'Use interaction without a state prefix'
        sensors(out)
        mode = 'sample'
    endpoint = out/'sim.sock'
    wrapper = out/'sim-api'
    wrapper.write_text('#!/bin/sh\nexec ' + shlex.quote(str(TOOLS/'sim/1.5.1/sim')) +
                       ' "$@" --api-listen ' + shlex.quote('unix://' + str(endpoint)) +
                       ' --input-mode api-exclusive\n')
    wrapper.chmod(0o700)
    initial = 'ready' if state in CAMERA_EVENTS or state in TEAM_MODES else state
    env = dict(os.environ, HERMES_SIM_STATE=initial, HERMES_SIM_USAGE=mode,
               GSP_SIM_EXECUTABLE=str(wrapper), GSPC_EXECUTABLE=str(TOOLS/'gspc/0.6.1/gspc'),
               ESP_GSP_COMPONENT_DIR=str(GSP), PYTHONDONTWRITEBYTECODE='1', TMPDIR=str(out))
    env.pop('JESNIECO_SIM_TEAM', None)
    env.pop('JESNIECO_SIM_TEAM_GATE', None)
    if state in TEAM_MODES:
        scene = json.loads((WORK/'projects/jesnieco/components/app_hello/ui/main.json').read_text())
        bindings = {obj.get('bind') for obj in scene['objects']}
        assert {'home_page', 'usage_page', 'quota_page', 'team_page'} <= bindings, 'four page markers required'
        assert not {'team_entry', 'team_brief', 'team_total'} & bindings, 'obsolete team controls remain'
        assert not any(obj.get('text') in ('听简报', '今日完成', '简报不可用', 'Claude Code')
                       for obj in scene['objects']), 'obsolete team labels remain'
        env['JESNIECO_SIM_TEAM'] = state
    if state == 'team-lock':
        sensors(out, light=0)
        env['JESNIECO_SIM_TEAM_GATE'] = str(out/'team-ready')
    if interaction or state == 'team-lock':
        env['HERMES_SIM_SENSORS'] = str(out/'sensors.txt')
    else:
        env.pop('HERMES_SIM_SENSORS', None)
    env.pop('JESNIECO_SIM_NO_CAMERA', None)
    env.pop('JESNIECO_SIM_BAD_FRAMES', None)
    if state == 'absent':
        env['JESNIECO_SIM_NO_CAMERA'] = '1'
    if state == 'bad-frames':
        env['JESNIECO_SIM_BAD_FRAMES'] = '1'
    if state == 'reply':
        env['HERMES_SIM_TEXT'] = '今天是星期一。\n祝你有个愉快的下午。'
    if state == 'more':
        env['HERMES_SIM_TEXT'] = '这是一段长回答。\n一\n二\n三\n四\n五\n六\n这是第二页，点继续看下一段。'
    env['PATH'] = str(Path.home()/'.espressif/tools/cmake/4.0.3/CMake.app/Contents/bin') + ':' + env['PATH']
    duration = 36 if interaction or state == 'camera' else 32 if loops else 16
    if state in TEAM_MODES:
        duration = {'team': 87, 'team-lock': 38, 'team-offline': 25}[state]
    cmd = [sys.executable, '-B', 'mosaico.py', 'project', 'sim', '--project', 'projects/jesnieco',
           '--headless', '--duration', str(duration)]
    with (out/'host.log').open('wb') as log:
        proc = subprocess.Popen(cmd, cwd=WORK, env=env, stdout=log, stderr=subprocess.STDOUT)
        try:
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
                deadline = time.monotonic()+90
                while proc.poll() is None and time.monotonic() < deadline:
                    try:
                        sock.connect(str(endpoint))
                        break
                    except (FileNotFoundError, ConnectionRefusedError):
                        time.sleep(.05)
                else:
                    raise RuntimeError('Simulator did not start, inspect host.log')
                with sock.makefile('rb') as reader, sock.makefile('wb') as writer:
                    peer = Peer(reader, writer)
                    try:
                        reference = inspect(peer, out, state, loops, interaction)
                    finally:
                        sock.shutdown(socket.SHUT_RDWR)
                        peer.receiver.join(timeout=2)
        finally:
            try:
                proc.wait(timeout=duration+5)
            except subprocess.TimeoutExpired:
                proc.terminate()
                proc.wait(timeout=10)
                raise
    assert not proc.returncode
    host_log = (out/'host.log').read_bytes()
    assert b'last_error=0' in host_log, 'Check host.log for UI errors'
    if state in CAMERA_EVENTS:
        events = re.findall(rb'Jesnieco: synthetic camera (\w+)', host_log)
        assert events == CAMERA_EVENTS[state].encode().split(), events
        print('PASS native camera', CAMERA_EVENTS[state])
    if state in TEAM_MODES:
        events = re.findall(rb'Jesnieco: synthetic team (\w+)(?: (\d+))?', host_log)
        responses = [(event, ticket) for event, ticket in events if ticket]
        status = b'legacy' if state == 'team-offline' else b'loaded'
        assert responses and all(e == status and int(t) > 0 for e, t in responses), events
        assert len(set(responses)) == len(responses), 'duplicate team ticket'
        actions = [event for event, ticket in events if not ticket]
        assert actions == ([b'seen', b'lock'] if state == 'team' else [b'lock']), events
        assert events[-1][0] == b'lock', 'team activity continued after lock'
        if state == 'team-lock':
            edges = re.findall(rb'Jesnieco: synthetic (?:lights|team) (on|off|loaded)', host_log)
            assert edges[:4] == [b'on', b'off', b'loaded', b'on'] and edges[-1] == b'off', edges
        print('PASS native', state, len(responses), 'team response(s)', actions)
    if interaction:
        edges = re.findall(rb'Jesnieco: synthetic lights (on|off)', host_log)
        assert edges == [b'on', b'off', b'on', b'off'], edges
        print('PASS native board inputs, sleep, PIR wake, dashboard, lock and light transitions')
    return reference


if __name__ == '__main__':
    references = {}
    for mode in sys.argv[1:] or ['sample']:
        key = mode.rpartition(':')[2]
        image = run(mode)
        if key in TEAM_MODES:
            key = 'team-locked'
        assert references.setdefault(key, image) == image, f'{mode} leaked content from Jesnieco'
