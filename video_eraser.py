"""Remove burned-in captions from a video.

The user marks each caption area on a frame where a caption shows. The server learns the caption style there,
then streams every frame: finds that frame's caption (video_captions), fills only those pixels, and re-encodes
with the original audio. Frames without a caption are passed through unchanged. Runs as a background job.
"""
import json
import shutil
import subprocess
import threading
import time
import uuid
from collections import deque
from functools import lru_cache
from pathlib import Path
from tempfile import mkdtemp

import cv2
import numpy as np

from imaging import ImageError
from video_captions import MaskStream, TextBoxes, learn

MAX_UPLOAD = 320 * 1024 * 1024
MAX_SELECTION = 64 * 1024
MAX_PIXELS = 4096 * 2160
MAX_SECONDS = 600
TTL = 3600
INPUT_OPTIONS = ["-protocol_whitelist", "file,pipe", "-format_whitelist", "mov,mp4,m4a,3gp,3g2,mj2,matroska,webm"]

JOBS = {}
JOBS_LOCK = threading.Lock()
RUNNING = threading.BoundedSemaphore(1)


@lru_cache(1)
def lama_device():
    """LaMa on the Mac's graphics chip when there is one (about 7x faster than the CPU)."""
    try:
        import torch
        from eraser import lama_path
    except ImportError:
        return None
    path = lama_path()
    if not path:
        return None
    device = "mps" if torch.backends.mps.is_available() else "cpu"
    return torch.jit.load(path, map_location="cpu").eval().to(device), device


def lama_fill(rgb, mask):
    import torch
    model, device = lama_device()
    ph, pw = (-rgb.shape[0]) % 8, (-rgb.shape[1]) % 8
    image = cv2.copyMakeBorder(rgb, 0, ph, 0, pw, cv2.BORDER_REPLICATE)
    stencil = cv2.copyMakeBorder(mask, 0, ph, 0, pw, cv2.BORDER_CONSTANT)
    with torch.inference_mode():
        source = torch.from_numpy(image).permute(2, 0, 1)[None].float().div(255).to(device)
        hole = torch.from_numpy((stencil > 0).astype(np.float32))[None, None].to(device)
        result = model(source, hole)[0].permute(1, 2, 0).clamp(0, 1).mul(255).byte().cpu().numpy()
    return result[:rgb.shape[0], :rgb.shape[1]]


def fill(frame, area, mask, quality):
    """Fill the caption pixels of one area in place (only the masked pixels change)."""
    ax, ay = area["x"], area["y"]
    ys, xs = np.nonzero(mask)
    pad = 48
    h, w = frame.shape[:2]
    x1, y1 = max(0, ax + xs.min() - pad), max(0, ay + ys.min() - pad)
    x2, y2 = min(w, ax + xs.max() + pad + 1), min(h, ay + ys.max() + pad + 1)
    stencil = np.zeros((y2 - y1, x2 - x1), np.uint8)
    top, left = y1 - ay, x1 - ax                          # region origin in area coordinates (may be negative)
    sy, sx = max(0, top), max(0, left)
    part = mask[sy:top + stencil.shape[0], sx:left + stencil.shape[1]]
    stencil[sy - top:sy - top + part.shape[0], sx - left:sx - left + part.shape[1]] = part
    region = np.ascontiguousarray(frame[y1:y2, x1:x2])
    if quality == "best" and lama_device():
        filled = lama_fill(region, stencil)
    else:
        filled = cv2.inpaint(region, stencil, 5, cv2.INPAINT_TELEA)
    hole = stencil > 0
    region[hole] = filled[hole]
    frame[y1:y2, x1:x2] = region


def probe(path):
    info = json.loads(subprocess.run(["ffprobe", "-v", "error", *INPUT_OPTIONS, "-show_format", "-show_streams", "-of", "json",
                                      str(path)], capture_output=True, check=True, timeout=30).stdout)
    stream = next((s for s in info["streams"] if s["codec_type"] == "video"
                   and not s.get("disposition", {}).get("attached_pic")), None)
    if not stream:
        raise ImageError("Choose a file containing a video track.")
    duration = float(info["format"].get("duration") or stream.get("duration") or 0)
    if not 0 < duration <= MAX_SECONDS or stream["width"] * stream["height"] > MAX_PIXELS:
        raise ImageError("Choose a video up to 10 minutes and 4K resolution.")
    num, den = (stream.get("avg_frame_rate") or "0/1").split("/")
    fps = float(num) / float(den) if float(den or 0) and float(num) else 25.0
    if not 1 <= fps <= 120:
        fps = 25.0
    audio = [s for s in info["streams"] if s["codec_type"] == "audio"]
    return stream, duration, fps, audio


def frame_at(path, seconds, width, height):
    raw = subprocess.run(["ffmpeg", "-v", "error", *INPUT_OPTIONS, "-ss", f"{seconds:.3f}", "-i", str(path), "-frames:v", "1",
                          "-vf", f"scale={width}:{height}", "-f", "rawvideo", "-pix_fmt", "rgb24", "-"],
                         capture_output=True, check=True, timeout=60).stdout
    if len(raw) < width * height * 3:
        raise ImageError("Could not read the frame you marked.")
    return np.frombuffer(raw[:width * height * 3], np.uint8).reshape(height, width, 3)


def crop(frame, area):
    return np.ascontiguousarray(frame[area["y"]:area["y"] + area["h"], area["x"]:area["x"] + area["w"]])


def run_job(job):
    directory, source = job["dir"], job["dir"] / "source"
    selection = job["selection"]
    try:
        stream, duration, fps, audio = probe(source)
        width, height = selection["width"], selection["height"]
        areas = []
        detector = TextBoxes()
        try:
            for number, area in enumerate(selection["areas"], 1):
                marked = crop(frame_at(source, min(float(area["t"]), max(0, duration - .05)), width, height), area)
                profile = learn(marked, detector(marked))
                if not profile:
                    raise ImageError(f"No caption found in box {number}. Pause where a caption shows, then draw the box around it.")
                areas.append((area, MaskStream(profile, marked.shape[:2])))
        finally:
            detector.close()
        if job["quality"] == "best":
            lama_device()                                   # load the model before the clock starts
        if job["stop"]:
            raise InterruptedError
        job.update(state="cleaning", total=max(1, round(duration * fps)))
        decoder = subprocess.Popen(["ffmpeg", "-v", "error", "-nostdin", *INPUT_OPTIONS, "-i", str(source),
                                    "-map", f"0:{stream['index']}", "-vf", f"scale={width}:{height}", "-fps_mode", "cfr",
                                    "-r", f"{fps:.6f}", "-f", "rawvideo", "-pix_fmt", "rgb24", "-"],
                                   stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        audio_options = ["-c:a", "aac", "-b:a", "192k"]
        for index, track in enumerate(audio):
            if track.get("codec_name") in {"aac", "mp3", "alac"}:
                audio_options += [f"-c:a:{index}", "copy"]
        output = directory / "clean.mp4"
        encoder = subprocess.Popen(["ffmpeg", "-v", "error", "-nostdin", "-y", "-f", "rawvideo", "-pix_fmt", "rgb24",
                                    "-s", f"{width}x{height}", "-r", f"{fps:.6f}", "-i", "-", *INPUT_OPTIONS, "-i", str(source),
                                    "-map", "0:v", "-map", "1:a?", "-c:v", "libx264", "-preset", "fast", "-crf", "17",
                                    "-pix_fmt", "yuv444p" if width % 2 or height % 2 else "yuv420p", *audio_options,
                                    "-shortest", "-movflags", "+faststart", str(output)],
                                   stdin=subprocess.PIPE, stderr=subprocess.DEVNULL)
        job["processes"] = [decoder, encoder]
        waiting, cleaned, size = deque(), 0, width * height * 3

        def release(finals):
            nonlocal cleaned
            # Every box's stream answers for the same frame at the same time.
            for results in zip(*finals):
                frame = waiting.popleft()
                touched = False
                for (area, _), (_, mask) in zip(areas, results):
                    if mask is not None:
                        fill(frame, area, mask, job["quality"])
                        touched = True
                cleaned += touched
                encoder.stdin.write(frame.tobytes())
                job["done"] += 1

        while True:
            if job["stop"]:
                raise InterruptedError
            raw = decoder.stdout.read(size)
            if len(raw) < size:
                break
            frame = np.frombuffer(raw, np.uint8).reshape(height, width, 3).copy()
            waiting.append(frame)
            release([masks.push(crop(frame, area)) for area, masks in areas])
        release([masks.flush() for _, masks in areas])
        decoder.wait(timeout=30)
        encoder.stdin.close()
        if encoder.wait(timeout=600) != 0:
            raise ImageError("Could not encode the cleaned video.")
        job.update(state="done", seconds=round(cleaned / fps, 1), output=output)
    except InterruptedError:
        job.update(state="stopped", message="Stopped.")
    except ImageError as error:
        job.update(state="error", message=str(error))
    except (subprocess.SubprocessError, OSError, ValueError, KeyError) as error:
        print(f"Video job failed: {type(error).__name__}: {error}", flush=True)
        job.update(state="error", message="Could not process this clip. Try a playable MP4, MOV or WebM.")
    finally:
        for process in job.pop("processes", []):
            if process.poll() is None:
                process.kill()
        source.unlink(missing_ok=True)
        job["finished"] = time.time()
        RUNNING.release()


def check_selection(selection):
    width, height = selection.get("width"), selection.get("height")
    if not all(type(n) is int and 0 < n <= 8192 for n in (width, height)) or width * height > MAX_PIXELS:
        raise ImageError("The video preview has unsupported dimensions.")
    areas = selection.get("areas")
    if not isinstance(areas, list) or not 1 <= len(areas) <= 8:
        raise ImageError("Draw a box around the captions first.")
    for area in areas:
        if not isinstance(area, dict) or not all(type(area.get(k)) is int for k in ("x", "y", "w", "h")) \
                or not isinstance(area.get("t"), (int, float)):
            raise ImageError("A caption box is invalid.")
        if area["x"] < 0 or area["y"] < 0 or area["w"] < 8 or area["h"] < 8 \
                or area["x"] + area["w"] > width or area["y"] + area["h"] > height:
            raise ImageError("A caption box is outside the frame.")
    if selection.get("quality") not in {"fast", "best"}:
        raise ImageError("Choose Fast or Best quality.")


def expire():
    now = time.time()
    with JOBS_LOCK:
        for key, job in list(JOBS.items()):
            if "finished" in job and now - job["finished"] > TTL:
                shutil.rmtree(job["dir"], ignore_errors=True)
                del JOBS[key]


def start_request(handler, size):
    """POST /api/video/start (multipart: video + selection JSON). Answers {"job": id} straight away."""
    from werkzeug.exceptions import BadRequest, RequestEntityTooLarge
    from werkzeug.formparser import parse_form_data
    if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
        raise ImageError("Install FFmpeg to clean videos.")
    expire()
    env = {"REQUEST_METHOD": "POST", "CONTENT_TYPE": handler.headers["Content-Type"],
           "CONTENT_LENGTH": str(size), "wsgi.input": handler.rfile}
    try:
        _, form, files = parse_form_data(env, max_form_parts=2, silent=False)
    except (BadRequest, RequestEntityTooLarge, ValueError) as exc:
        raise ImageError("The upload is incomplete.") from exc
    try:
        if "video" not in files or "selection" not in form:
            raise ImageError("Choose a video and draw a box around the captions.")
        if len(form["selection"]) > MAX_SELECTION:
            raise ImageError("Too many caption boxes.")
        selection = json.loads(form["selection"])
        if not isinstance(selection, dict):
            raise ImageError("Draw a box around the captions first.")
        check_selection(selection)
        if not RUNNING.acquire(blocking=False):
            raise ImageError("Another video is being cleaned. Try again when it finishes.")
        directory = Path(mkdtemp(prefix="framecraft-video-"))
        try:
            files["video"].save(directory / "source")
        except BaseException:
            RUNNING.release()
            shutil.rmtree(directory, ignore_errors=True)
            raise
        job = {"id": uuid.uuid4().hex, "dir": directory, "selection": selection, "quality": selection["quality"],
               "state": "starting", "done": 0, "total": 0, "stop": False, "created": time.time()}
        with JOBS_LOCK:
            JOBS[job["id"]] = job
        threading.Thread(target=run_job, args=(job,), daemon=True).start()
        return {"job": job["id"]}
    finally:
        for _, upload in files.items(multi=True):
            upload.close()


def status(job_id):
    job = JOBS.get(job_id)
    return {key: job.get(key) for key in ("state", "done", "total", "message", "seconds")} if job else None


def stop(job_id):
    job = JOBS.get(job_id)
    if job and job["state"] in {"starting", "cleaning"}:
        job["stop"] = True
    return bool(job)


def output(job_id):
    job = JOBS.get(job_id)
    return job.get("output") if job and job["state"] == "done" else None
