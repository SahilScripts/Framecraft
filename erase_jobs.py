"""Keep AI eraser results available while the browser polls or reconnects."""
import json
import logging
import threading
import time
from dataclasses import dataclass
from pathlib import Path

from imaging import ImageError


LOG = logging.getLogger("framecraft.erase")
TTL = 3600
MAX_PENDING = 20


class JobConflict(ImageError):
    status = 409


class QueueFull(ImageError):
    status = 503


@dataclass
class Job:
    signature: bytes
    status: int = 202
    error: str = ""
    finished: float = 0


class EraseJobs:
    def __init__(self, directory, progress=lambda key: {}):
        self.directory = directory
        self.progress = progress
        self.directory.mkdir()
        self.jobs = {}
        self.lock = threading.Lock()
        self.next_cleanup = 0

    def expire(self):
        now = time.monotonic()
        with self.lock:
            if now < self.next_cleanup:
                return
            self.next_cleanup = now + 30
            for key, job in list(self.jobs.items()):
                if job.finished and now - job.finished >= TTL:
                    (self.directory / key).unlink(missing_ok=True)
                    del self.jobs[key]

    def start(self, key, signature, filename, work, release_slot):
        """A new worker inherits the caller's slot. A duplicate leaves the slot with the caller."""
        with self.lock:
            if existing := self.jobs.get(key):
                if existing.signature != signature:
                    raise JobConflict("This edit reference belongs to a different upload.")
                return False
            if sum(job.status == 202 for job in self.jobs.values()) >= MAX_PENDING:
                raise QueueFull("The AI queue is full. Try again in a minute.")
            self.jobs[key] = Job(signature)
            worker = threading.Thread(target=self._run, args=(key, filename, work, release_slot),
                                      daemon=True, name="erase-" + key[:12])
            try:
                worker.start()
            except RuntimeError:
                del self.jobs[key]
                raise
        return True

    def _run(self, key, filename, work, release_slot):
        started = time.monotonic()
        path = self.directory / key
        status, detail = 500, "Framecraft could not complete this edit."
        try:
            LOG.info("AI edit started file=%r", Path(str(filename or "unnamed").replace("\\", "/")).name[:150])
            result = work()
            with path.open("w", encoding="utf-8") as output:
                json.dump(result, output, separators=(",", ":"))
            status, detail = 200, ""
        except ImageError as error:
            status, detail = getattr(error, "status", 422), str(error)
        except (KeyError, TypeError, ValueError):
            status, detail = 400, "The submitted image data was invalid."
        except Exception:
            LOG.exception("Unexpected AI edit failure")
        finally:
            LOG.log(logging.INFO if status == 200 else logging.WARNING,
                    "AI edit finished status=%d elapsed=%.1fs reason=%s",
                    status, time.monotonic() - started, detail or "success")
            with self.lock:
                job = self.jobs[key]
                job.status, job.error, job.finished = status, detail, time.monotonic()
            release_slot()

    def read(self, key):
        with self.lock:
            job = self.jobs.get(key)
            if not job:
                return {"error": "This edit has expired or was never received."}, 404
            if job.status == 202:
                return {"job": key, "state": "working", **self.progress(key)}, 202
            if job.status != 200:
                return {"job": key, "state": "failed", "error": job.error}, job.status
            source = (self.directory / key).open("rb")
        with source:
            return source.read(), 200
