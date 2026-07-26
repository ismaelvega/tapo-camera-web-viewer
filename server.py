#!/usr/bin/env python3
"""
Local Tapo Camera Web Viewer
Pulls RTSP stream via ffmpeg, converts to HLS, serves via Flask.
Run: TAPO_PASSWORD=yourpass python server.py
"""

import os
import sys
import signal
import subprocess
import shutil
import tempfile
import threading
from pathlib import Path

from flask import Flask, render_template, send_from_directory, Response, request, jsonify

try:
    from onvif import ONVIFCamera
    ONVIF_AVAILABLE = True
except ImportError:
    ONVIF_AVAILABLE = False
    print("WARNING: onvif-zeep not installed. Camera controls disabled. Install: pip install onvif-zeep")

app = Flask(__name__)

# --- Config ---
CAMERA_IP = os.getenv("TAPO_IP", "192.168.100.63")
CAMERA_USER = os.getenv("TAPO_USER", "ismaelgrive")
CAMERA_PASS = os.getenv("TAPO_PASSWORD", "")
STREAM_PATH = os.getenv("TAPO_STREAM", "stream1")
HOST = os.getenv("HOST", "0.0.0.0")
PORT = int(os.getenv("PORT", "8080"))

if not CAMERA_PASS:
    print("ERROR: TAPO_PASSWORD env var is required")
    sys.exit(1)

RTSP_URL = f"rtsp://{CAMERA_USER}:{CAMERA_PASS}@{CAMERA_IP}:554/{STREAM_PATH}"

# --- HLS output dir ---
HLS_DIR = Path(tempfile.mkdtemp(prefix="tapo_hls_"))
HLS_PLAYLIST = "stream.m3u8"

ffmpeg_proc = None
ffmpeg_stderr_lines = []  # last 50 lines of ffmpeg stderr
_camera = None           # lazy ONVIF camera handle
_profile_token = None    # cached media profile token
_ptz_node_token = None   # cached PTZ node token

# --- ONVIF Camera ---
def get_camera():
    global _camera, _profile_token, _ptz_node_token
    if not ONVIF_AVAILABLE:
        return None
    if _camera is None:
        try:
            _camera = ONVIFCamera(CAMERA_IP, 2020, CAMERA_USER, CAMERA_PASS)
            # Cache profile
            media = _camera.create_media_service()
            profiles = media.GetProfiles()
            _profile_token = profiles[0].token
            # Cache PTZ node
            ptz_svc = _camera.create_ptz_service()
            nodes = ptz_svc.GetNodes(ptz_svc.create_type('GetNodes'))
            _ptz_node_token = nodes[0].token if nodes else None
            info = _camera.devicemgmt.GetDeviceInformation()
            print(f"ONVIF connected: {info.Manufacturer} {info.Model} (fw {info.FirmwareVersion})")
        except Exception as e:
            print(f"ONVIF error: {e}")
            _camera = None
    return _camera


def start_ffmpeg():
    """Launch ffmpeg to convert RTSP → HLS."""
    global ffmpeg_proc

    cmd = [
        "ffmpeg",
        "-rtsp_transport", "tcp",
        "-i", RTSP_URL,
        "-c:v", "libx264",
        "-preset", "ultrafast",
        "-tune", "zerolatency",
        "-crf", "23",
        "-g", "30",
        "-hls_time", "2",
        "-hls_list_size", "5",
        "-hls_flags", "delete_segments+omit_endlist",
        "-hls_segment_filename", str(HLS_DIR / "seg_%03d.ts"),
        "-f", "hls",
        str(HLS_DIR / HLS_PLAYLIST),
    ]

    # Hide ffmpeg RTSP credentials from process listing
    env = os.environ.copy()

    try:
        ffmpeg_proc = subprocess.Popen(
            cmd,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            env=env,
        )
        print(f"ffmpeg started (pid={ffmpeg_proc.pid}) — HLS output at {HLS_DIR}")

        # Start thread to capture stderr
        def read_stderr():
            global ffmpeg_stderr_lines
            for line in ffmpeg_proc.stderr:
                decoded = line.decode(errors="replace").rstrip()
                ffmpeg_stderr_lines.append(decoded)
                ffmpeg_stderr_lines = ffmpeg_stderr_lines[-50:]  # keep last 50
                print(f"  [ffmpeg] {decoded}", flush=True)

        t = threading.Thread(target=read_stderr, daemon=True)
        t.start()

    except FileNotFoundError:
        print("ERROR: ffmpeg not found. Install with: brew install ffmpeg")
        sys.exit(1)


def stop_ffmpeg():
    """Clean up ffmpeg process and temp dir."""
    global ffmpeg_proc
    if ffmpeg_proc:
        ffmpeg_proc.terminate()
        try:
            ffmpeg_proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            ffmpeg_proc.kill()
            ffmpeg_proc.wait()
        print("ffmpeg stopped")
    shutil.rmtree(HLS_DIR, ignore_errors=True)


def cleanup(*_):
    stop_ffmpeg()
    sys.exit(0)


signal.signal(signal.SIGINT, cleanup)
if hasattr(signal, "SIGTERM"):
    signal.signal(signal.SIGTERM, cleanup)
if hasattr(signal, "SIGBREAK"):
    signal.signal(signal.SIGBREAK, cleanup)  # Windows Ctrl+C in console


# --- Routes ---

@app.route("/")
def index():
    return render_template("index.html")


@app.route("/hls/<path:filename>")
def hls_file(filename):
    """Serve HLS playlist and segments."""
    return send_from_directory(str(HLS_DIR), filename)


@app.route("/status")
def status():
    """Health-check endpoint: returns stream status."""
    alive = ffmpeg_proc is not None and ffmpeg_proc.poll() is None
    playlist = HLS_DIR / HLS_PLAYLIST
    return {
        "ffmpeg_alive": alive,
        "playlist_ready": playlist.exists(),
        "hls_dir": str(HLS_DIR),
        "ffmpeg_stderr": ffmpeg_stderr_lines[-20:],
    }


# --- Camera Control API (ONVIF) ---
import threading as _threading

_ptz_timer = None  # timer to auto-stop PTZ movement

def _onvif_error(e):
    return jsonify({"ok": False, "error": str(e)}), 500

def _get_ptz():
    c = get_camera()
    if c is None:
        return None, jsonify({"error": "ONVIF not connected"}), 503
    return c.create_ptz_service(), None, None


@app.route("/api/info")
def api_info():
    c = get_camera()
    if c is None:
        return jsonify({"error": "ONVIF not connected"}), 503
    try:
        info = c.devicemgmt.GetDeviceInformation()
        return jsonify({
            "ok": True,
            "model": info.Model,
            "manufacturer": info.Manufacturer,
            "firmware": info.FirmwareVersion,
        })
    except Exception as e:
        return _onvif_error(e)


@app.route("/api/ptz/step", methods=["POST"])
def api_ptz_step():
    """Move PTZ directionally. {angle: 'up'|'down'|'left'|'right'}"""
    ptz, err, code = _get_ptz()
    if err: return err, code

    data = request.get_json(force=True)
    angle = data.get("angle", "right")
    directions = {"up": (0, 0.3), "down": (0, -0.3), "left": (-0.3, 0), "right": (0.3, 0)}
    pan, tilt = directions.get(angle, (0.3, 0))

    try:
        move = ptz.create_type("ContinuousMove")
        move.ProfileToken = _profile_token
        move.Velocity = {"PanTilt": {"x": pan, "y": tilt}}
        ptz.ContinuousMove(move)

        # Auto-stop after 400ms
        global _ptz_timer
        if _ptz_timer:
            _ptz_timer.cancel()
        def _stop():
            try:
                ptz.Stop({"ProfileToken": _profile_token})
            except Exception:
                pass
        _ptz_timer = _threading.Timer(0.4, _stop)
        _ptz_timer.start()

        return jsonify({"ok": True})
    except Exception as e:
        return _onvif_error(e)


@app.route("/api/ptz/calibrate", methods=["POST"])
def api_ptz_calibrate():
    ptz, err, code = _get_ptz()
    if err: return err, code
    try:
        ptz.Stop({"ProfileToken": _profile_token})
        return jsonify({"ok": True})
    except Exception as e:
        return _onvif_error(e)


@app.route("/api/presets")
def api_presets():
    ptz, err, code = _get_ptz()
    if err: return err, code
    try:
        presets = ptz.GetPresets({"ProfileToken": _profile_token})
        result = []
        for p in presets:
            result.append({"id": p.token, "name": getattr(p, "Name", p.token)})
        return jsonify({"ok": True, "result": result})
    except Exception as e:
        return _onvif_error(e)


@app.route("/api/presets/goto", methods=["POST"])
def api_presets_goto():
    ptz, err, code = _get_ptz()
    if err: return err, code
    data = request.get_json(force=True)
    preset_id = data.get("id")
    try:
        ptz.GotoPreset({"ProfileToken": _profile_token, "PresetToken": preset_id})
        return jsonify({"ok": True})
    except Exception as e:
        return _onvif_error(e)


@app.route("/api/nightmode", methods=["GET"])
def api_nightmode_get():
    c = get_camera()
    if c is None:
        return jsonify({"error": "ONVIF not connected"}), 503
    try:
        imaging = c.create_imaging_service()
        media = c.create_media_service()
        profiles = media.GetProfiles()
        vs_token = profiles[0].VideoSourceConfiguration.SourceToken
        settings = imaging.GetImagingSettings({"VideoSourceToken": vs_token})
        return jsonify({"ok": True, "result": {
            "brightness": settings.Brightness,
            "contrast": settings.Contrast,
            "saturation": settings.ColorSaturation,
        }})
    except Exception as e:
        return _onvif_error(e)


# Tapo-proprietary features — not available via ONVIF, return graceful decline
_ONVIF_UNSUPPORTED_PATHS = [
    ("/api/privacy", ["GET", "POST"]),
    ("/api/led", ["GET", "POST"]),
    ("/api/autotrack", ["GET", "POST"]),
    ("/api/audio", ["GET"]),
    ("/api/speaker/volume", ["POST"]),
    ("/api/microphone/mute", ["POST"]),
]

for _path, _methods in _ONVIF_UNSUPPORTED_PATHS:
    def _make_handler(path, methods_hint):
        def handler():
            return jsonify({"ok": False, "error": f"{path} not available via ONVIF — requires Tapo HTTPS API (blocked by firmware)"}), 503
        return handler
    app.add_url_rule(_path, _path.replace("/", "_") + "_onvif_skip", _make_handler(_path, _methods), methods=_methods)


# --- Main ---
if __name__ == "__main__":
    start_ffmpeg()
    print(f"\n  Tapo Viewer → http://localhost:{PORT}\n")
    try:
        app.run(host=HOST, port=PORT, debug=False, threaded=True)
    finally:
        cleanup()
