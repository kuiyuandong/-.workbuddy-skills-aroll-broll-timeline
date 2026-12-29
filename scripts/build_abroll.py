# -*- coding: utf-8 -*-
"""Build an A-roll/B-roll timeline video from a JSON plan.

A-roll supplies the single continuous audio track and the subtitle cue boundaries.
B-roll supplies video-only shots aligned by semantic cue. Transitions are overlapping
xfade (never lengthening total duration). See assets/plan_template.json for schema.

Usage:
  python build_abroll.py --plan plan.json [--work ./_build]
"""
import argparse, csv, json, os, subprocess

SIZE = (1080, 1920)
FPS = 30


def probe_dur(f):
    p = subprocess.run(['ffprobe', '-v', 'error', '-show_entries', 'format=duration',
                        '-of', 'default=noprint_wrappers=1:nokey=1', f],
                       capture_output=True, text=True)
    return float(p.stdout.strip())


def ass_time(t):
    h = int(t // 3600); m = int(t % 3600 // 60); s = int(t % 60); cs = int((t % 1) * 100)
    return f'{h}:{m:02d}:{s:02d}.{cs:02d}'


def wrap_cn(text, max_chars=17):
    if len(text) <= max_chars:
        return text
    mid = len(text) // 2
    for k in range(mid, min(len(text), mid + 5)):
        if text[k] == '，':
            return text[:k+1] + r'\N' + text[k+1:]
    return text[:mid] + r'\N' + text[mid:]


def validate(plan):
    cues, shots = plan['cues'], plan['shots']
    assert cues and shots, 'cues/shots must not be empty'
    for seq, name in ((cues, 'cues'), (shots, 'shots')):
        for i in range(len(seq) - 1):
            assert abs(seq[i]['end'] - seq[i+1]['start']) < 0.011, \
                f'{name} gap/overlap at {i}: {seq[i]["end"]} vs {seq[i+1]["start"]}'
        assert seq[-1]['end'] > seq[0]['start']
    total = round(cues[-1]['end'] - cues[0]['start'], 3)
    assert abs(shots[-1]['end'] - cues[-1]['end']) < 0.011, 'shots must cover cues range'
    seg_dur = sum(s['end'] - s['start'] for s in plan['main_audio']['segments'])
    assert abs(seg_dur - total) < 0.06, f'audio {seg_dur:.3f} != timeline {total:.3f}'
    for sh in shots:
        assert os.path.exists(sh['source']), 'missing source: ' + sh['source']
    return total


def build(plan, work):
    os.makedirs(work, exist_ok=True)
    for n in os.listdir(work):
        p = os.path.join(work, n)
        if os.path.isfile(p):
            os.remove(p)
    total = validate(plan)
    cues, shots = plan['cues'], plan['shots']
    W, H = plan.get('resolution', SIZE)
    fps = plan.get('fps', FPS)
    crf = plan.get('crf', 20)
    sub = plan.get('subtitle', {})

    trans = []
    for sh in shots[:-1]:
        t = sh.get('transition') or {'type': 'fade', 'dur': 0.30}
        trans.append((t['type'], float(t['dur'])))

    parts = []
    for i, sh in enumerate(shots):
        lead = trans[i-1][1] if i > 0 else 0.0
        need = (sh['end'] - sh['start']) + lead
        seek = float(sh.get('seek', 0.0))
        sdur = probe_dur(sh['source'])
        if seek + need > sdur - 0.02:
            seek = max(0.0, sdur - need - 0.02)
            print(f'ADJUST seek -> {seek:.2f} for {os.path.basename(sh["source"])}', flush=True)
        part = os.path.join(work, f's{i:03d}.mp4')
        subprocess.run(['ffmpeg', '-y', '-v', 'error', '-ss', f'{seek:.2f}', '-i', sh['source'],
                        '-t', f'{need:.3f}', '-vf', f'scale={W}:{H}:flags=lanczos,fps={fps}',
                        '-c:v', 'libx264', '-preset', 'veryfast', '-crf', str(crf),
                        '-pix_fmt', 'yuv420p', '-an', '-video_track_timescale', str(fps * 1000),
                        part], check=True)
        actual = probe_dur(part)
        if actual < need - 0.05:
            print(f'WARN short part s{i:03d}: want {need:.3f} got {actual:.3f}', flush=True)
        parts.append(part)
        print(f'[{i+1:02d}/{len(shots)}] {sh["start"]:.2f}-{sh["end"]:.2f} '
              f'need={need:.2f} {os.path.basename(sh["source"])} {sh.get("desc","")}', flush=True)

    # Overlapping xfade chain: offset = cumulative target end - transition duration
    offset_base = shots[0]['start']
    cmds, prev = [], '0:v'
    for i, (kind, dur) in enumerate(trans):
        off = shots[i]['end'] - offset_base - dur
        out = f'v{i}'
        cmds.append(f'[{prev}][{i+1}:v]xfade=transition={kind}:duration={dur:.2f}:offset={off:.3f}[{out}]')
        prev = out
    inputs = []
    for p in parts:
        inputs += ['-i', p]
    video = os.path.join(work, 'video_xfade.mp4')
    subprocess.run(['ffmpeg', '-y', '-v', 'error'] + inputs +
                   ['-filter_complex', ';'.join(cmds), '-map', f'[{prev}]',
                    '-c:v', 'libx264', '-preset', 'veryfast', '-crf', str(crf),
                    '-pix_fmt', 'yuv420p', '-an', '-video_track_timescale', str(fps * 1000),
                    video], check=True)
    assert abs(probe_dur(video) - total) < 0.08, 'xfade duration mismatch'
    print('XFADE OK', probe_dur(video), flush=True)

    # A-roll audio: concatenate cleaned segments (allows deleting false starts / repeats)
    ma = plan['main_audio']
    segs = ma['segments']
    if len(segs) == 1:
        a, b = segs[0]['start'], segs[0]['end']
        audio = os.path.join(work, 'audio.m4a')
        subprocess.run(['ffmpeg', '-y', '-v', 'error', '-ss', f'{a:.3f}', '-t', f'{b-a:.3f}',
                        '-i', ma['path'], '-vn', '-c:a', 'aac', '-b:a', '128k', audio], check=True)
    else:
        fc, ins = [], []
        for k, s in enumerate(segs):
            ins += ['-i', ma['path']]
            fc.append(f'[{k}:a]atrim=start={s["start"]:.3f}:end={s["end"]:.3f},'
                      f'asetpts=PTS-STARTPTS[a{k}]')
        fc.append(''.join(f'[a{k}]' for k in range(len(segs))) +
                  f'concat=n={len(segs)}:v=0:a=1[out]')
        audio = os.path.join(work, 'audio.m4a')
        subprocess.run(['ffmpeg', '-y', '-v', 'error'] + ins +
                       ['-filter_complex', ';'.join(fc), '-map', '[out]',
                        '-c:a', 'aac', '-b:a', '128k', audio], check=True)
    assert abs(probe_dur(audio) - total) < 0.08, 'audio duration mismatch'
    print('AUDIO OK', probe_dur(audio), flush=True)

    # ASS subtitles with explicit PlayRes (never bare SRT + force_style)
    ass = os.path.join(work, 'sub.ass')
    font = sub.get('font', 'Microsoft YaHei')
    size = sub.get('size', 52)
    margin_v = sub.get('margin_v', 190)
    align = sub.get('alignment', 2)
    max_chars = sub.get('max_chars', 17)
    header = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {W}
PlayResY: {H}
WrapStyle: 0
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Default,{font},{size},&H00FFFFFF,&H000000FF,&H00000000,&H80000000,0,0,0,0,100,100,0,0,1,3,1,2,50,50,{margin_v},1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    with open(ass, 'w', encoding='utf-8-sig') as fp:
        fp.write(header)
        if sub.get('enabled', True):
            for c in cues:
                fp.write(f"Dialogue: 0,{ass_time(c['start'])},{ass_time(c['end'])},"
                         f"Default,,0,0,0,,{wrap_cn(c['text'], max_chars)}\n")

    out = plan['output']
    os.makedirs(os.path.dirname(os.path.abspath(out)), exist_ok=True)
    if sub.get('enabled', True):
        ass_esc = ass.replace('\\', '/').replace(':', '\\:')
        subprocess.run(['ffmpeg', '-y', '-v', 'error', '-i', video, '-i', audio,
                        '-vf', f"ass='{ass_esc}'", '-map', '0:v:0', '-map', '1:a:0',
                        '-c:v', 'libx264', '-preset', 'veryfast', '-crf', str(crf),
                        '-pix_fmt', 'yuv420p', '-c:a', 'copy', '-movflags', '+faststart',
                        '-shortest', out], check=True)
    else:
        subprocess.run(['ffmpeg', '-y', '-v', 'error', '-i', video, '-i', audio,
                        '-map', '0:v:0', '-map', '1:a:0', '-c:v', 'copy', '-c:a', 'copy',
                        '-movflags', '+faststart', '-shortest', out], check=True)

    report = plan.get('report', os.path.splitext(out)[0] + '_核验表.csv')
    with open(report, 'w', encoding='utf-8-sig', newline='') as fp:
        w = csv.writer(fp)
        w.writerow(['镜头号', '起(秒)', '止(秒)', '时长(秒)', '源片', '取点(秒)',
                    '画面说明', '对应主轨字幕', '与下镜转场'])
        ci = 0
        for i, sh in enumerate(shots):
            while ci < len(cues) - 1 and sh['start'] >= cues[ci]['end'] - 0.01:
                ci += 1
            tr = shots[i].get('transition') if i < len(trans) else None
            tr_s = '—' if tr is None else f"{tr['type']} {tr['dur']:.2f}s"
            w.writerow([i + 1, f"{sh['start']:.2f}", f"{sh['end']:.2f}",
                        f"{sh['end']-sh['start']:.2f}", os.path.basename(sh['source']),
                        f"{sh.get('seek',0):.2f}", sh.get('desc', ''),
                        cues[ci]['text'] if ci < len(cues) else '', tr_s])
    print('FINAL:', out, 'DUR:', probe_dur(out), flush=True)


if __name__ == '__main__':
    ap = argparse.ArgumentParser()
    ap.add_argument('--plan', required=True)
    ap.add_argument('--work', default='_abroll_build')
    a = ap.parse_args()
    build(json.load(open(a.plan, encoding='utf-8-sig')), a.work)
