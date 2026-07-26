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
    from pytapo import Tapo
    TAPO_API_AVAILABLE = True
except ImportError:
    TAPO_API_AVAILABLE = False
    print("WARNING: pytapo not installed. Camera controls disabled. Install: pip install pytapo")

app = Flask(__name__)

# --- Config ---
CAMERA_IP = os.getenv("TAPO_IP", "192.168.100.63")
CAMERA_USER = os.getenv("TAPO_USER", "ismaelgrive")
CAMERA_PASS = os.getenv("TAPO_PASSWORD", "")
CLOUD_PASS = os.getenv("TAPO_CLOUD_PASSWORD", "")  # TP-Link account password for API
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
tapo = None

# --- Tapo API client ---
def get_tapo():
    global tapo
    if not TAPO_API_AVAILABLE:
        return None
    if tapo is None:
        try:
            kwargs = {
                "controlPort": 443,
                "printDebugInformation": True,
            }
            if CLOUD_PASS:
                kwargs["cloudPassword"] = CLOUD_PASS

            # Try default auto-detect first
            tapo = Tapo(CAMERA_IP, CAMERA_USER, CAMERA_PASS, **kwargs)
            info = tapo.getBasicInfo()
            print(f"Tapo camera connected: {info.get('device_model', 'unknown')}")
        except Exception as e:
            print(f"Tapo API error (auto): {e}")
            # Fallback: force KLAP
            try:
                kwargs["isKLAP"] = True
                tapo = Tapo(CAMERA_IP, CAMERA_USER, CAMERA_PASS, **kwargs)
                info = tapo.getBasicInfo()
                print(f"Tapo camera connected (KLAP): {info.get('device_model', 'unknown')}")
            except Exception as e2:
                print(f"Tapo API error (KLAP): {e2}")
                tapo = None
    return tapo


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


# --- Camera Control API ---

def _tapo_call(fn, *args, **kwargs):
    """Call a tapo method and return JSON result or error."""
    t = get_tapo()
    if t is None:
        return jsonify({"error": "Tapo API not available"}), 503
    try:
        result = fn(t, *args, **kwargs)
        return jsonify({"ok": True, "result": result})
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 500


@app.route("/api/info")
def api_info():
    t = get_tapo()
    if t is None:
        return jsonify({"error": "Tapo API not available"}), 503
    try:
        info = t.getBasicInfo()
        return jsonify({"ok": True, "model": info.get("device_model", "?"), "info": info})
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 500


@app.route("/api/ptz/move", methods=["POST"])
def api_ptz_move():
    """Move PTZ: {x: float, y: float} range typically -1 to 1"""
    data = request.get_json(force=True)
    x = float(data.get("x", 0))
    y = float(data.get("y", 0))
    return _tapo_call(lambda t: t.moveMotor(x, y))


@app.route("/api/ptz/step", methods=["POST"])
def api_ptz_step():
    """Move PTZ by angle: {angle: str} e.g. 'right', 'left', 'up', 'down'"""
    data = request.get_json(force=True)
    angle = data.get("angle", "right")
    return _tapo_call(lambda t: t.moveMotorStep(angle))


@app.route("/api/ptz/calibrate", methods=["POST"])
def api_ptz_calibrate():
    return _tapo_call(lambda t: t.calibrateMotor())


@app.route("/api/presets")
def api_presets():
    return _tapo_call(lambda t: t.getPresets())


@app.route("/api/presets/goto", methods=["POST"])
def api_presets_goto():
    data = request.get_json(force=True)
    preset_id = data.get("id")
    return _tapo_call(lambda t: t.setPreset(preset_id))


@app.route("/api/privacy", methods=["GET", "POST"])
def api_privacy():
    if request.method == "GET":
        return _tapo_call(lambda t: t.getPrivacyMode())
    else:
        data = request.get_json(force=True)
        return _tapo_call(lambda t: t.setPrivacyMode(data.get("enabled", False)))


@app.route("/api/led", methods=["GET", "POST"])
def api_led():
    if request.method == "GET":
        return _tapo_call(lambda t: t.getLED())
    else:
        data = request.get_json(force=True)
        return _tapo_call(lambda t: t.setLEDEnabled(data.get("enabled", False)))


@app.route("/api/nightmode", methods=["GET", "POST"])
def api_nightmode():
    if request.method == "GET":
        return _tapo_call(lambda t: t.getDayNightMode())
    else:
        data = request.get_json(force=True)
        mode = data.get("mode", "auto")  # "auto", "day", "night"
        return _tapo_call(lambda t: t.setDayNightMode(mode))


@app.route("/api/autotrack", methods=["GET", "POST"])
def api_autotrack():
    if request.method == "GET":
        return _tapo_call(lambda t: t.getAutoTrackTarget())
    else:
        data = request.get_json(force=True)
        return _tapo_call(lambda t: t.setAutoTrackTarget(data.get("enabled", False)))


@app.route("/api/audio", methods=["GET"])
def api_audio():
    return _tapo_call(lambda t: t.getAudioConfig())


@app.route("/api/speaker/volume", methods=["POST"])
def api_speaker_volume():
    data = request.get_json(force=True)
    vol = int(data.get("volume", 50))
    return _tapo_call(lambda t: t.setSpeakerVolume(vol))


@app.route("/api/microphone/mute", methods=["POST"])
def api_mic_mute():
    data = request.get_json(force=True)
    mute = data.get("mute", False)
    return _tapo_call(lambda t: t.setMicrophone(mute=mute))


# --- Main ---
if __name__ == "__main__":
    start_ffmpeg()
    print(f"\n  Tapo Viewer → http://localhost:{PORT}\n")
    try:
        app.run(host=HOST, port=PORT, debug=False, threaded=True)
    finally:
        cleanup()
