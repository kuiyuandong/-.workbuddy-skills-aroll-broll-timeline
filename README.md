# aroll-broll-timeline

真人实拍「一镜到底主轨（A-roll）+ 分景点纯画面副轨（B-roll）」按时间轴对应剪辑竖屏短视频的完整工作流。沉淀自叆河温泉度假山庄 v1→v5 全流程实测。

核心思路：**一条主轨音轨贯通全程，字幕句界 = 主轨真实语音句界，副轨只贡献画面**——同时获得「分景点现场感」与「声音统一、零口型错位」。

## 功能

- **素材探测与清洗**：HEVC 转 H.264、旋转角烘焙为真实竖屏像素、横屏隔离、MD5 去重、传输通道污染识别（`wxMeta` / `creation_time`）、响度与画质倒挂提示
- **真实逐句句界**：`silencedetect` + 20–30 秒分块独立转录 + 成片反向转录核验（目标漂移 ≤0.05 秒），禁止用镜头切点或整片 Whisper segment 当句界
- **半句重念检出与修复**：滑窗 ASR 前缀重叠 + 100ms RMS 包络定切点，删除卡壳后全量重建时间轴映射（字幕 / 镜头 / 转场 offset 同步）
- **细颗粒切铺与重叠式转场**：密集信息句拆 2–4 镜、单镜 0.9–1.5 秒；`xfade` 重叠式转场不拉长总时长
- **ASS 字幕烧录**：显式 `PlayResX=1080 / PlayResY=1920`、`MarginV=190`、`Fontsize=52`，中文长句按逗号预折行

## 目录结构

```
aroll-broll-timeline/
├── SKILL.md                    # 七步工作流 / 核心不变量 / 关键约束速查
├── README.md                   # 本文件
├── assets/
│   └── plan_template.json      # 剪辑计划模板（cues / shots / transitions / main_audio）
├── references/
│   └── pitfalls.md             # 实测踩坑全表 + 叆河案例 v1→v5 复盘
└── scripts/
    ├── probe_and_clean.py      # 元数据探测、去重、转码、旋转烘焙与映射表
    ├── detect_repeat.py        # 主轨半句重念检测与切点建议
    └── build_abroll.py         # 按 JSON 计划构建成片与核验表
```

## 核心约束

| 禁止 | 正确做法 |
|---|---|
| 用镜头切点或整片 Whisper segment 当字幕句界 | 静音检测 + 分块转录 + 成片反向转录核验 |
| 裸 SRT + `force_style='MarginV=140'` | 转 ASS 显式 `PlayResX/Y`，`MarginV=190` |
| 取副轨现场声替换主轨 | 副轨全程 `-an`，只取画面 |
| 转场直接在段尾追加时长 | 重叠式 xfade，相邻段各多取 `T` 秒 |
| 凭能量低就裁掉开头 / 卡壳 | 单独转录确认内容 + RMS 包络定切点 |
| 凭编码判断时间戳是否完好 | 查 `creation_time` 与 `wxMeta` |
| 所有 B-roll 强制打白板 | 仅在无时钟、随机文件名、地标难辨时启用段首白板（「编号+场景名称」，举 1–2 秒）；抽首帧建映射，剪辑跳过白板 |

## 适用边界

- ✅ 一镜到底实拍口播 + 多景点/多场景纯画面
- 图片组 + SRT 生成视频 → `douyin-image-srt-video`
- 文字稿 + TTS 驱动竖屏短视频 → `audio-first-shorts`
- 成片按字幕锚点抽帧验收 → 配合 `subtitle-frame-qc`（20%/50%/80% 抽帧 + `semantic_review.csv`）
