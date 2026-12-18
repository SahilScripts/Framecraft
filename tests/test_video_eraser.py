import shutil
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

import cv2
import numpy as np

import video_eraser


def write_clip(path, frames, fps=10):
    h, w = frames[0].shape[:2]
    encoder = subprocess.Popen(["ffmpeg", "-v", "error", "-y", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{w}x{h}",
                                "-r", str(fps), "-i", "-", "-f", "lavfi", "-i", f"sine=duration={len(frames)/fps}",
                                "-c:v", "libx264", "-crf", "12", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest",
                                "-f", "mp4", str(path)], stdin=subprocess.PIPE)
    for frame in frames:
        encoder.stdin.write(frame.tobytes())
    encoder.stdin.close()
    assert encoder.wait() == 0


def read_clip(path, w, h):
    raw = subprocess.check_output(["ffmpeg", "-v", "error", "-i", str(path), "-f", "rawvideo", "-pix_fmt", "rgb24", "-"])
    return np.frombuffer(raw, np.uint8).reshape(-1, h, w, 3)


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg required")
class CaptionRemovalTests(unittest.TestCase):
    def test_captions_are_found_on_every_frame_and_other_frames_stay_untouched(self):
        w, h, fps = 480, 270, 10
        rng = np.random.default_rng(3)
        texture = cv2.GaussianBlur(rng.integers(40, 200, (h, w + 40, 3), np.uint8), (0, 0), 4)
        frames, captioned = [], []
        for index in range(30):
            frame = np.ascontiguousarray(texture[:, index:index + w])        # the background pans
            if 8 <= index < 22:                                               # two different captions
                text = "hello there friend" if index < 15 else "second line now"
                for colour, thickness in (((10, 10, 10), 6), ((255, 255, 255), 2)):
                    cv2.putText(frame, text, (70, 225), cv2.FONT_HERSHEY_SIMPLEX, 1.0, colour, thickness, cv2.LINE_AA)
                captioned.append(index)
            frames.append(frame)
        with tempfile.TemporaryDirectory() as temp:
            directory = Path(temp)
            write_clip(directory / "source", frames, fps)
            original = directory / "original.mp4"
            shutil.copy(directory / "source", original)
            selection = {"width": w, "height": h, "quality": "fast",
                         "areas": [{"x": 40, "y": 180, "w": 400, "h": 70, "t": 1.0}]}
            video_eraser.check_selection(selection)
            job = {"id": "t", "dir": directory, "selection": selection, "quality": "fast", "state": "starting",
                   "done": 0, "total": 0, "stop": False, "created": time.time()}
            video_eraser.RUNNING.acquire()
            video_eraser.run_job(job)
            self.assertEqual(job["state"], "done", job.get("message"))
            out, before = read_clip(job["output"], w, h), read_clip(original, w, h)
            self.assertEqual(len(out), 30)
            band = (slice(195, 235), slice(60, 420))
            for index in captioned:
                whites = (out[index][band] > 225).all(axis=2).sum()
                self.assertLess(whites, 25, f"caption left on frame {index}")
            for index in (0, 3, 26, 29):
                self.assertLess(np.abs(out[index].astype(int) - before[index].astype(int)).mean(), 2.5)

            def audio(path):
                return subprocess.check_output(["ffmpeg", "-v", "error", "-i", str(path), "-map", "0:a:0",
                                                "-c", "copy", "-f", "hash", "-"])
            self.assertEqual(audio(job["output"]), audio(original))


if __name__ == "__main__":
    unittest.main()
