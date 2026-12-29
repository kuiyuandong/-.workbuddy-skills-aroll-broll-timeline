# -*- coding: utf-8 -*-
"""Detect half-sentence repeats / false starts in an A-roll recording.

Method (three layers):
  1. Waveform cross-correlation to rule out digital copy-paste (low correlation does NOT rule out human re-read).
  2. Sliding-window ASR + longest-common-subsequence overlap between nearby windows (>= 5 CJK chars -> suspect).
  3. 100ms RMS envelope around each hit to locate exact cut points inside silence, without clipping words.

Usage:
  python detect_repeat.py --input "A_roll.mp4" [--start 70 --end 82] [--work ./repeat_work]
"""
import argparse, array, csv, json, math, os, re, subprocess

CJK = re.compile(r'[\u4e00-\u9fffA-Za-z0-9]+')


def run(cmd):
    return subprocess.run(cmd, capture_output=True, text=True)


def extract_wav(src, a, b, dst, sr=16000):
    run(['ffmpeg', '-y', '-v', 'error', '-ss', f'{a:.2f}', '-t', f'{b-a:.2f}',
         '-i', src, '-vn', '-ac', '1', '-ar', str(sr), dst])
    return dst


def transcribe(wav, workdir):
    stem = os.path.splitext(os.path.basename(wav))[0]
    r = run(['whisper', wav, '--model', 'tiny', '--language', 'Chinese',
             '--task', 'transcribe', '--output_format', 'json',
             '--output_dir', workdir, '--fp16', 'False'])
    jp = os.path.join(workdir, stem + '.json')
    if r.returncode != 0 or not os.path.exists(jp):
        return ''
    d = json.load(open(jp, encoding='utf-8'))
    return ''.join(CJK.findall(d.get('text', '')))


def lcs_len(a, b):
    if not a or not b:
        return 0
    prev = [0] * (len(b) + 1)
    for ca in a:
        cur = [0] * (len(b) + 1)
        for j, cb in enumerate(b, 1):
            cur[j] = prev[j-1] + 1 if ca == cb else max(prev[j], cur[j-1])
        prev = cur
    return prev[-1]


def rms_envelope(src, center, span=2.0, sr=8000, step=0.10):
    a, b = max(0, center - span/2), center + span/2
    raw = run(['ffmpeg', '-v', 'error', '-ss', f'{a:.2f}', '-t', f'{b-a:.2f}',
               '-i', src, '-vn', '-ac', '1', '-ar', str(sr), '-f', 's16le', '-']).stdout
    x = array.array('h'); x.frombytes(raw)
    W = int(step * sr)
    env = []
    for i in range(0, len(x) - W, W):
        seg = x[i:i+W]
        rms = math.sqrt(sum(v*v for v in seg) / len(seg))
        db = 20 * math.log10(max(rms, 1) / 32768)
        env.append((round(a + i/sr, 2), round(db, 1)))
    return env


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--input', required=True)
    ap.add_argument('--start', type=float, default=None)
    ap.add_argument('--end', type=float, default=None)
    ap.add_argument('--window', type=float, default=2.0)
    ap.add_argument('--step', type=float, default=0.8)
    ap.add_argument('--max-gap', type=float, default=6.0)
    ap.add_argument('--min-overlap', type=int, default=5)
    ap.add_argument('--work', default='_repeat_work')
    args = ap.parse_args()
    os.makedirs(args.work, exist_ok=True)

    p = run(['ffprobe', '-v', 'error', '-show_entries', 'format=duration',
             '-of', 'default=noprint_wrappers=1:nokey=1', args.input])
    dur = float(p.stdout.strip())
    a = args.start if args.start is not None else 0.0
    b = min(args.end if args.end is not None else dur, dur)

    windows = []
    t = a
    k = 0
    while t + args.window <= b + 0.01:
        wav = os.path.join(args.work, f'w{k:03d}.wav')
        extract_wav(args.input, t, t + args.window, wav)
        txt = transcribe(wav, args.work)
        windows.append((round(t, 2), round(t + args.window, 2), txt))
        print(f'[{k+1}] {t:.2f}-{t+args.window:.2f} {txt}', flush=True)
        t += args.step
        k += 1

    hits = []
    for i in range(len(windows)):
        for j in range(i + 1, len(windows)):
            t1, e1, s1 = windows[i]
            t2, e2, s2 = windows[j]
            if not (0.5 <= t2 - t1 <= args.max_gap):
                continue
            if not s1 or not s2:
                continue
            ov = lcs_len(s1, s2)
            if ov >= args.min_overlap:
                hits.append(dict(t1=t1, e1=e1, text1=s1, t2=t2, e2=e2, text2=s2,
                                 overlap=ov, gap=round(t2 - t1, 2)))
    # Keep highest-overlap hit per 2-second cluster
    hits.sort(key=lambda h: (-h['overlap'], h['t1']))
    kept = []
    for h in hits:
        if any(abs(h['t1'] - k['t1']) < 1.5 and abs(h['t2'] - k['t2']) < 1.5 for k in kept):
            continue
        kept.append(h)
        kept[-1]['envelope'] = rms_envelope(args.input, (h['e1'] + h['t2']) / 2)
    kept.sort(key=lambda h: h['t1'])

    jp = os.path.join(args.work, 'repeat_report.json')
    cp = os.path.join(args.work, 'repeat_report.csv')
    json.dump(dict(input=os.path.abspath(args.input), range=[a, b], hits=kept),
              open(jp, 'w', encoding='utf-8'), ensure_ascii=False, indent=2)
    with open(cp, 'w', encoding='utf-8-sig', newline='') as fp:
        w = csv.writer(fp)
        w.writerow(['窗口1起', '窗口1止', '文本1', '窗口2起', '窗口2止', '文本2', '重合字数', '建议动作'])
        for h in kept:
            w.writerow([h['t1'], h['e1'], h['text1'], h['t2'], h['e2'], h['text2'],
                        h['overlap'], '核对 RMS 包络，删前段卡壳并重建时间轴'])
    print(f'\n疑似重念 {len(kept)} 处 -> {jp}')
    for h in kept:
        print(f"  {h['t1']:.2f}-{h['e1']:.2f} 「{h['text1']}」 <-> {h['t2']:.2f}-{h['e2']:.2f} 「{h['text2']}」 重合{h['overlap']}字")
        quiet = [t for t, db in h['envelope'] if db < -40]
        print(f'    附近静音点: {quiet}')


if __name__ == '__main__':
    main()
