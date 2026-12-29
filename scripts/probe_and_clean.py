# -*- coding: utf-8 -*-
"""Probe and clean real-footage material for A-roll/B-roll editing (source files are read-only).

Usage:
  python probe_and_clean.py --src "E:/.../raw" --out "E:/.../cleaned" [--ar-files AR01.mp4,AR02.mp4]

Outputs: 素材映射表.csv, probe_report.json in --out (or --src when --out omitted).
"""
import argparse, csv, datetime, hashlib, json, os, re, subprocess, shutil

VIDEO_EXT = ('.mp4', '.mov', '.m4v')
PHOTO_EXT = ('.jpg', '.jpeg', '.png', '.heic')


def run(cmd):
    return subprocess.run(cmd, capture_output=True, text=True)


def probe(f):
    p = run(['ffprobe', '-v', 'error', '-show_format', '-show_streams', '-of', 'json', f])
    try:
        j = json.loads(p.stdout)
    except Exception:
        return None
    fmt = j.get('format', {})
    tags = fmt.get('tags', {}) or {}
    streams = j.get('streams', [])
    v = next((s for s in streams if s.get('codec_type') == 'video'), {})
    a = next((s for s in streams if s.get('codec_type') == 'audio'), {})
    rot_tags = (v.get('tags', {}) or {}).get('rotate', 0)
    rot_side = sum(abs(x.get('rotation', 0)) for x in v.get('side_data_list', []))
    rot = abs(int(rot_tags)) if str(rot_tags).lstrip('-').isdigit() else rot_side
    w, h = v.get('width', 0), v.get('height', 0)
    # ffmpeg auto-rotates on decode; effective display orientation uses side_data rotation
    display_rot = rot_side or (abs(int(rot_tags)) if str(rot_tags).lstrip('-').isdigit() else 0)
    eff_w, eff_h = (h, w) if display_rot in (90, 270) else (w, h)
    return dict(
        codec=v.get('codec_name', '?'), width=w, height=h,
        display_w=eff_w, display_h=eff_h, rotation=rot,
        orientation='竖屏' if eff_h > eff_w else '横屏',
        duration=float(fmt.get('duration', 0) or 0),
        audio=a.get('codec_name', ''),
        creation_time=tags.get('creation_time', ''),
        wx='有' if any('wxmeta' in k.lower() for k in tags) else '',
        mtime=datetime.datetime.fromtimestamp(os.path.getmtime(f)).strftime('%Y-%m-%d %H:%M:%S'),
        mb=round(os.path.getsize(f) / 1048576, 2),
    )


def md5_head(f, n=1048576):
    with open(f, 'rb') as fp:
        return hashlib.md5(fp.read(n)).hexdigest()


def mean_volume(f):
    p = run(['ffmpeg', '-v', 'info', '-i', f, '-af', 'volumedetect', '-f', 'null', '-'])
    m = re.search(r'mean_volume:\s*([-\d.]+) dB', p.stderr)
    return float(m.group(1)) if m else None


def normalize_audio(src, dst, target=-25.0):
    vol = mean_volume(src)
    if vol is None:
        shutil.copy2(src, dst)
        return vol
    gain = target - vol
    run(['ffmpeg', '-y', '-v', 'error', '-i', src, '-c:v', 'copy',
         '-af', f'volume={gain:.2f}dB', '-c:a', 'aac', '-b:a', '128k', dst])
    return mean_volume(dst)


def convert_video(src, dst, keep_orientation=False):
    info = probe(src)
    if (info['codec'] == 'h264' and info['rotation'] == 0
            and (keep_orientation or info['orientation'] == '竖屏')
            and src.lower().endswith('.mp4')):
        shutil.copy2(src, dst)
        return '直接复制（已是 H.264 竖屏/原方向）'
    cmd = ['ffmpeg', '-y', '-v', 'error', '-i', src]
    if not keep_orientation and info['orientation'] == '竖屏' and info['display_w'] < 1080:
        cmd += ['-vf', 'scale=1080:1920:flags=lanczos']
    cmd += ['-c:v', 'libx264', '-preset', 'veryfast', '-crf', '20',
            '-pix_fmt', 'yuv420p', '-profile:v', 'high', '-level', '4.1',
            '-c:a', 'copy', '-movflags', '+faststart', dst]
    r = run(cmd)
    if r.returncode != 0:
        raise RuntimeError(f'ffmpeg failed on {src}: {r.stderr[:200]}')
    return 'HEVC→H.264 + 旋转烘焙' if info['codec'] == 'hevc' else '旋转烘焙/规格统一'


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--src', required=True)
    ap.add_argument('--out', default='')
    ap.add_argument('--ar-files', default='', help='comma-separated basenames to loudness-normalize')
    args = ap.parse_args()
    src_root = os.path.abspath(args.src)
    out_root = os.path.abspath(args.out) if args.out else src_root
    os.makedirs(out_root, exist_ok=True)
    ar_set = {x.strip() for x in args.ar_files.split(',') if x.strip()}

    files = []
    for dp, dirs, names in os.walk(src_root):
        dirs[:] = [d for d in dirs if not d.startswith('.') and d != os.path.basename(out_root)]
        for n in sorted(names):
            f = os.path.join(dp, n)
            if os.path.abspath(f).startswith(out_root + os.sep):
                continue
            files.append(f)

    seen_md5 = {}
    rows = []
    for f in files:
        rel = os.path.relpath(f, src_root).replace('\\', '/')
        name = os.path.basename(f)
        ext = os.path.splitext(name)[1].lower()
        h = md5_head(f)
        if h in seen_md5:
            rows.append(dict(原始相对路径=rel, 清洗后文件='', 类型='重复剔除',
                             原编码分辨率='', 显示方向='', 时长秒='', 原音频编码='',
                             内嵌创建时间='', 微信传输='', 文件修改时间='', 画面说明='与 ' + seen_md5[h] + ' 重复',
                             对应口播段='', 处理动作='剔除重复'))
            continue
        seen_md5[h] = rel
        if ext in VIDEO_EXT:
            info = probe(f)
            if info is None:
                continue
            rows.append(dict(
                原始相对路径=rel, 清洗后文件='', 类型='视频',
                原编码分辨率=f"{info['codec']} {info['width']}x{info['height']}",
                显示方向=info['orientation'], 时长秒=f"{info['duration']:.2f}",
                原音频编码=info['audio'], 内嵌创建时间=info['creation_time'],
                微信传输=info['wx'] or '无', 文件修改时间=info['mtime'],
                画面说明='待按联系表标注', 对应口播段='',
                处理动作='扫描记录'))
        elif ext in PHOTO_EXT:
            rows.append(dict(原始相对路径=rel, 清洗后文件='', 类型='照片',
                             原编码分辨率='', 显示方向='', 时长秒='', 原音频编码='',
                             内嵌创建时间='', 微信传输='', 文件修改时间='',
                             画面说明='待按联系表标注', 对应口播段='', 处理动作='扫描记录'))

    # Perform cleaning into labelled subdirectories if --out differs from --src
    if os.path.abspath(out_root) != src_root:
        subdirs = ['A_roll_口播', 'B_roll_空镜', '_横屏备选', '照片']
        for d in subdirs:
            os.makedirs(os.path.join(out_root, d), exist_ok=True)
        idx = {'A_roll_口播': 0, 'B_roll_空镜': 0, '照片': 0}
        for r in rows:
            if r['类型'] == '重复剔除':
                continue
            src = os.path.join(src_root, r['原始相对路径'].replace('/', os.sep))
            name = os.path.basename(src)
            ext = os.path.splitext(name)[1].lower()
            if ext in PHOTO_EXT:
                sub = '照片'
                idx[sub] += 1
                rel_out = f"{sub}/{name}"
                shutil.copy2(src, os.path.join(out_root, rel_out.replace('/', os.sep)))
                act = '直接复制'
            else:
                info = probe(src)
                if name in ar_set:
                    sub = 'A_roll_口播'
                    idx[sub] += 1
                    stem = f"AR{idx[sub]:02d}"
                    out_name = f"{stem}_{name}"
                    rel_out = f"{sub}/{out_name}"
                    dst = os.path.join(out_root, rel_out.replace('/', os.sep))
                    tmp = dst + '.tmp.mp4'
                    convert_video(src, tmp, keep_orientation=True)
                    v = normalize_audio(tmp, dst)
                    os.remove(tmp)
                    act = f'转 H.264/旋正 + 响度校准至 {v:.1f} dB' if v is not None else '转 H.264/旋正'
                elif info['orientation'] == '横屏':
                    sub = '_横屏备选'
                    rel_out = f"{sub}/{name}"
                    dst = os.path.join(out_root, rel_out.replace('/', os.sep))
                    convert_video(src, dst, keep_orientation=True)
                    act = '横屏隔离，原方向保留'
                else:
                    sub = 'B_roll_空镜'
                    idx[sub] += 1
                    rel_out = f"{sub}/{name}"
                    dst = os.path.join(out_root, rel_out.replace('/', os.sep))
                    act = convert_video(src, dst)
            r['清洗后文件'] = rel_out
            r['处理动作'] = act

    cols = ['原始相对路径', '清洗后文件', '类型', '原编码分辨率', '显示方向', '时长秒',
            '原音频编码', '内嵌创建时间', '微信传输', '文件修改时间', '画面说明', '对应口播段', '处理动作']
    csv_path = os.path.join(out_root, '素材映射表.csv')
    with open(csv_path, 'w', encoding='utf-8-sig', newline='') as fp:
        w = csv.DictWriter(fp, fieldnames=cols)
        w.writeheader()
        w.writerows(rows)
    with open(os.path.join(out_root, 'probe_report.json'), 'w', encoding='utf-8') as fp:
        json.dump(dict(src=src_root, out=out_root, total=len(rows),
                       videos=sum(1 for r in rows if r['类型'] == '视频'),
                       duplicates=sum(1 for r in rows if r['类型'] == '重复剔除'),
                       wx_stripped=sum(1 for r in rows if r['微信传输'] == '有')),
                  fp, ensure_ascii=False, indent=2)
    print(f'扫描 {len(rows)} 项 -> {csv_path}')


if __name__ == '__main__':
    main()
