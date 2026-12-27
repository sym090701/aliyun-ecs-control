"""Single-instance OCI recovery control. Disabled until explicitly configured."""
from __future__ import annotations

import fcntl
import json
import os
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path

RETRY_INTERVAL_SECONDS = 10


class OracleControl:
    def __init__(self, state_dir=None, client_factory=None, clock=time.time):
        self.root = Path(state_dir or os.environ.get("ORACLE_CONTROL_STATE_DIR", "/var/lib/aliyun-ecs-control"))
        self.config_path = Path(os.environ.get("ORACLE_CONTROL_CONFIG", "/etc/aliyun-ecs-oracle/config.json"))
        self.path = self.root / "oracle-retry.json"
        self.lock_path = self.root / "oracle-retry.lock"
        self.client_factory = client_factory
        self.clock = clock

    @contextmanager
    def locked(self):
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        fd = os.open(self.lock_path, os.O_CREAT | os.O_RDWR, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            yield
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
            os.close(fd)

    def _read(self):
        if not self.path.exists():
            return {"enabled": False, "last_attempt": 0, "last_result": "未启用", "attempts": 0}
        state = json.loads(self.path.read_text())
        if not isinstance(state, dict) or not isinstance(state.get("enabled"), bool):
            raise ValueError("Oracle 自动任务状态无效，已停止操作")
        return state

    def _save(self, state):
        fd, tmp = tempfile.mkstemp(prefix=".oracle-retry-", dir=self.root)
        try:
            with os.fdopen(fd, "w") as output:
                json.dump(state, output, ensure_ascii=False)
                output.flush()
                os.fsync(output.fileno())
            os.replace(tmp, self.path)
        finally:
            if os.path.exists(tmp):
                os.unlink(tmp)

    def _client(self):
        if not self.config_path.is_file():
            raise ValueError("尚未配置 Oracle API")
        config = json.loads(self.config_path.read_text())
        instance_id = config.pop("instance_id")
        if not instance_id.startswith("ocid1.instance."):
            raise ValueError("Oracle 实例标识无效")
        if self.client_factory:
            return self.client_factory(config), instance_id
        import oci
        oci.config.validate_config(config)
        return oci.core.ComputeClient(config, timeout=(10, 30), retry_strategy=oci.retry.NoneRetryStrategy()), instance_id

    def overview(self):
        with self.locked():
            state = self._read()
            if not self.config_path.is_file():
                return {"configured": False, **state}
            try:
                client, target = self._client()
                instance = client.get_instance(target).data
            except Exception:
                raise ValueError("Oracle 状态查询失败，请检查配置和网络") from None
            return {"configured": True, "name": instance.display_name, "status": instance.lifecycle_state,
                    "region": json.loads(self.config_path.read_text()).get("region"), **state}

    def enable(self, enabled):
        if not isinstance(enabled, bool):
            raise ValueError("enabled 必须是布尔值")
        with self.locked():
            state = self._read()
            if enabled:
                self._client()
            state.update(enabled=enabled, last_result="等待下一次检查" if enabled else "已暂停")
            self._save(state)
            return state

    def run(self, manual=False):
        with self.locked():
            state = self._read()
            if not manual and not state["enabled"]:
                return state
            now = self.clock()
            if not manual and now - float(state.get("last_attempt", 0)) < RETRY_INTERVAL_SECONDS:
                return state
            try:
                client, target = self._client()
                status = client.get_instance(target).data.lifecycle_state
                if status == "RUNNING":
                    state.update(enabled=False, last_result="实例已运行，自动重试已结束")
                elif status == "STARTING":
                    state.update(last_result="实例正在启动，等待确认")
                elif status == "STOPPED":
                    # Persist the attempt before sending to prevent rapid retries after a crash.
                    state.update(last_attempt=now, attempts=int(state.get("attempts", 0)) + 1,
                                 last_result="启动请求已提交，等待确认")
                    self._save(state)
                    client.instance_action(target, "START")
                    state.update(last_result="启动请求已接受，等待实例运行")
                else:
                    state.update(enabled=False, last_result="实例状态异常，自动重试已暂停：" + str(status))
            except Exception as exc:
                status_code = getattr(exc, "status", None)
                message = str(getattr(exc, "message", ""))
                if status_code == 500 and "out of host capacity" in message.lower():
                    state.update(last_attempt=now, last_result="宿主机容量不足，等待下次重试")
                else:
                    state.update(enabled=False, last_attempt=now,
                                 last_result="查询或启动失败，自动重试已暂停（HTTP %s）" % (status_code or "连接错误"))
            self._save(state)
            return state
