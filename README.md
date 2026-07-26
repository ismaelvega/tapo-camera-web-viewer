# Tapo Camera Web Viewer

Local-first web interface for TP-Link Tapo cameras — live HLS video, ONVIF PTZ controls, presets, and imaging settings. Runs entirely on your LAN with zero cloud dependencies.

![screenshot](https://img.shields.io/badge/stream-HLS-brightgreen) ![screenshot](https://img.shields.io/badge/PTZ-ONVIF-blue) ![screenshot](https://img.shields.io/badge/platform-macOS%20%7C%20Linux%20%7C%20Windows-lightgrey)

## Features

| Feature | Protocol | Status |
|---------|----------|--------|
| **Live video stream** | RTSP → ffmpeg → HLS | ✅ sub-2s latency |
| **PTZ pan/tilt** | ONVIF ContinuousMove | ✅ d-pad controls |
| **Presets** | ONVIF GetPresets / GotoPreset | ✅ list + navigate |
| **Imaging info** | ONVIF GetImagingSettings | ✅ brightness, contrast, saturation |
| **Night mode** | ONVIF | ✅ read status |
| **Privacy mode, LED, auto-track, two-way audio** | Tapo HTTPS API | ❌ blocked on firmware ≥1.4.x |

> Tapo proprietary features (privacy mode, LED toggle, auto-track, speaker/mic) require the Tapo HTTPS API which is **locked by authentication changes on firmware 1.4.x and newer**. ONVIF covers the essentials. See [Troubleshooting](#troubleshooting).

## Prerequisites

- **Python 3.9+**
- **ffmpeg** — `brew install ffmpeg` (macOS), `winget install Gyan.FFmpeg` (Windows), `apt install ffmpeg` (Linux)
- **Tapo camera** with:
  - RTSP enabled (Tapo app → Settings → Advanced → Camera Account → ON)
  - ONVIF enabled (usually on by default on port 2020)

## Quick Start

```bash
# 1. Clone
git clone https://github.com/YOU/tapo-camera-viewer.git
cd tapo-camera-viewer

# 2. Install deps
pip install -r requirements.txt

# 3. Configure
cp .env.example .env
# Edit .env with your camera IP, username, and password

# 4. Run
./run.sh          # macOS / Linux
run.bat           # Windows

# 5. Open
open http://localhost:8080
```

## Configuration

All settings via environment variables or `.env` file:

| Variable | Default | Description |
|----------|---------|-------------|
| `TAPO_IP` | `192.168.100.63` | Camera IP address |
| `TAPO_USER` | `ismaelgrive` | Camera account username (RTSP + ONVIF) |
| `TAPO_PASSWORD` | *(required)* | Camera account password |
| `TAPO_STREAM` | `stream1` | RTSP stream path (`stream1` or `stream2`) |
| `HOST` | `0.0.0.0` | Web server bind address |
| `PORT` | `8080` | Web server port |

Example `.env`:
```
TAPO_IP=192.168.1.100
TAPO_USER=admin
TAPO_PASSWORD=your_camera_password
```

## Architecture

```
Browser                    Flask Server                  Camera
┌──────────┐  HLS/HTTP    ┌──────────────┐  RTSP:554    ┌──────────┐
│ video.js │◄────────────►│ /hls/*.m3u8  │◄────────────►│ RTSP     │
│ player   │              │  (ffmpeg)    │              │ stream   │
├──────────┤  JSON/REST   ├──────────────┤  ONVIF:2020  ├──────────┤
│ control  │◄────────────►│ /api/ptz/*   │◄────────────►│ PTZ      │
│ panel    │              │ /api/presets │              │ presets  │
└──────────┘              │ /api/night*  │              └──────────┘
                          └──────────────┘
```

- **Video**: ffmpeg pulls the RTSP stream and transcodes to HLS (HTTP Live Streaming) — 2-second `.ts` segments served directly to the browser. No re-encoding bottleneck; `ultrafast` preset keeps CPU ~70% on software, or near-zero with `h264_videotoolbox` on Apple Silicon.
- **Controls**: [python-onvif-zeep](https://github.com/FalkTannhaeuser/python-onvif-zeep) speaks ONVIF to the camera over port 2020 — industry-standard PTZ + preset protocol, no Tapo auth drama.

## API Endpoints

### Stream
| Method | Path | Description |
|--------|------|-------------|
| `GET` | `/` | Web viewer page |
| `GET` | `/hls/stream.m3u8` | HLS playlist |
| `GET` | `/hls/seg_NNN.ts` | HLS video segments |
| `GET` | `/status` | Health: ffmpeg alive, playlist status, stderr tail |

### Camera Controls
| Method | Path | Body | Description |
|--------|------|------|-------------|
| `GET` | `/api/info` | — | Camera model, manufacturer, firmware |
| `POST` | `/api/ptz/step` | `{"angle": "up"\|"down"\|"left"\|"right"}` | Pan/tilt step (auto-stops 400ms) |
| `POST` | `/api/ptz/calibrate` | — | Stop all PTZ movement |
| `GET` | `/api/presets` | — | List saved presets |
| `POST` | `/api/presets/goto` | `{"id": "<preset_token>"}` | Go to preset |
| `GET` | `/api/nightmode` | — | Imaging settings (brightness, contrast, saturation) |

## Camera Compatibility

Tested on:

| Model | Firmware | RTSP | ONVIF PTZ | Notes |
|-------|----------|------|-----------|-------|
| Tapo C200 | 1.4.4 | ✅ | ✅ | Full PTZ, presets, imaging |

Should work on any Tapo camera with RTSP + ONVIF support (C210, C220, C310, C500, C510W, etc.). Non-PTZ models will show the video stream but PTZ controls will fail gracefully.

## Troubleshooting

### "Connection refused" on port 554
RTSP is not enabled. Open the Tapo app → Camera Settings → Advanced → Camera Account → toggle ON.

### "ONVIF not connected" / 503 on /api/*
The camera's ONVIF port (2020) isn't reachable, or the credentials don't match. Verify:
```bash
nc -zv YOUR_CAMERA_IP 2020
```
ONVIF uses the **same credentials** as the RTSP camera account. If ONVIF is disabled on your camera, check the Tapo app settings.

### Tapo-proprietary features blocked (privacy mode, LED, etc.)
Tapo cameras running firmware ≥1.4.0 use a new authentication handshake that the community `pytapo` library can't negotiate. These features are unavailable via ONVIF. Options:
- Downgrade camera firmware (if possible)
- Wait for `pytapo` to support the new handshake
- Use the Tapo app for these features in the meantime

### High CPU usage from ffmpeg
ffmpeg software encoding uses ~70% CPU on a single core. Switch to hardware encoding by editing `server.py` — change `-c:v libx264` to `-c:v h264_videotoolbox` (macOS), `h264_vaapi` (Linux), or `h264_amf` (Windows AMD).

### Server crashes on Windows
Windows doesn't have `SIGTERM`. The signal handler gracefully degrades — `Ctrl+C` still works. For clean shutdown, close the terminal window or use Task Manager.

## License

MIT — do whatever you want.
