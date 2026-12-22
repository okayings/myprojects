"""Bounded local stdio transport to the real MemOS Node core; no LLM credentials."""
from dataclasses import dataclass
import json
from pathlib import Path
from queue import Queue, Empty
import subprocess
from threading import Lock, Thread
from uuid import uuid4

from .asset_tools import sha256_file


@dataclass(frozen=True)
class MemosConfig:
    node: Path
    package_root: Path
    home: Path
    model_base: Path
    embedding_manifest: Path
    experience_db: Path
    source_stores: tuple[Path, ...] = ()
    timeout_s: int = 45

    @classmethod
    def load(cls, path):
        data = json.loads(Path(path).read_text(encoding="utf-8-sig"))
        values = {name: Path(data[name]).resolve() for name in (
            "node", "package_root", "home", "model_base", "embedding_manifest", "experience_db",
        )}
        config = cls(**values, source_stores=tuple(Path(p).resolve() for p in data.get("source_stores", [])),
                     timeout_s=data.get("timeout_s", 45))
        if not config.node.is_file() or not (config.package_root/"package.json").is_file():
            raise ValueError("Configured MemOS runtime/package is unavailable.")
        if not config.embedding_manifest.is_file() or not 1 <= config.timeout_s <= 60:
            raise ValueError("MemOS embedding configuration or timeout is invalid.")
        package = json.loads((config.package_root/"package.json").read_text(encoding="utf-8"))
        if (package.get("name"), package.get("version")) != ("@memtensor/memos-local-plugin", "2.0.16-beta.1"):
            raise ValueError("Unexpected MemOS package version.")
        return config

    def public(self):
        return {"backend":"memos-local", "version":"2.0.16-beta.1",
                "embedding_manifest_sha256":sha256_file(self.embedding_manifest),
                "experience_db_id":str(self.experience_db),
                "bridge_sha256":sha256_file(Path(__file__).with_name("memos_bridge.mjs"))}


class MemosBackend:
    name = "memos-local"

    def __init__(self, config: MemosConfig):
        self.config = config
        self.process = None
        self.lock = Lock()
        self.output = Queue()
        self.log = None

    def _start(self):
        self.config.home.mkdir(parents=True, exist_ok=True)
        path = self.config.home/"bridge-config.json"
        path.write_text(json.dumps({name:str(getattr(self.config,name)) for name in (
            "package_root", "home", "model_base", "embedding_manifest",
        )}), encoding="utf-8")
        self.log = (self.config.home/"bridge-stderr.log").open("a",encoding="utf-8")
        self.output = Queue()
        self.process = subprocess.Popen(
            [str(self.config.node), str(Path(__file__).with_name("memos_bridge.mjs")), str(path)],
            stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=self.log,text=True,encoding="utf-8",
            creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0),
        )
        process, queue = self.process, self.output
        def read():
            try:
                for line in process.stdout:
                    if len(line) <= 500000:
                        try:
                            message = json.loads(line)
                            if isinstance(message, dict) and "id" in message:
                                queue.put(message)
                        except ValueError: pass
            finally:
                queue.put(None)
        Thread(target=read,daemon=True).start()

    def _stop(self):
        if self.process:
            if self.process.poll() is None:
                self.process.terminate()
                try:self.process.wait(timeout=2)
                except subprocess.TimeoutExpired:self.process.kill();self.process.wait(timeout=2)
            self.process.stdin.close()
            self.process.stdout.close()
            self.process = None
        if self.log:
            self.log.close()
            self.log = None

    def _rpc(self, method, **arguments):
        import time
        with self.lock:
            if self.process is None or self.process.poll() is not None:
                self._stop()
                self._start()
            identifier = uuid4().hex
            try:
                self.process.stdin.write(json.dumps({"id":identifier,"method":method,**arguments})+"\n")
                self.process.stdin.flush()
                deadline=time.monotonic()+self.config.timeout_s
                while True:
                    result=self.output.get(timeout=max(0,deadline-time.monotonic()))
                    if result is None:
                        raise ValueError("MemOS bridge exited before acknowledging the request.")
                    if result.get("id") != identifier:
                        continue
                    if "error" in result:
                        raise ValueError("MemOS backend request failed; see the local bridge log.")
                    return result["result"]
            except Empty:
                self._stop()
                raise TimeoutError("MemOS backend timed out; write outcome may be uncertain.") from None
            except (BrokenPipeError, OSError):
                self._stop()
                raise ValueError("MemOS bridge transport failed.") from None

    def put(self, partition, memory_id, text):
        return self._rpc("put",partition=partition,memory_id=memory_id,text=text)

    def search(self, partition, query, limit=12):
        return self._rpc("search",partition=partition,query=query,limit=limit)

    def delete(self, partition, refs):
        return self._rpc("delete",partition=partition,refs=refs)

    def health(self, partition="0"*64):
        return self._rpc("health",partition=partition)

    def close(self):
        try:
            if self.process and self.process.poll() is None:
                self._rpc("close")
        finally:
            self._stop()
