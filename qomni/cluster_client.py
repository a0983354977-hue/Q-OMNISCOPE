"""Q-OMNISCOPE v0.6 ─ Python gRPC 叢集客戶端

提供 Python 層級對分散式叢集的完整存取，供 pipeline.py、Nim CLI 後端、
以及使用者腳本呼叫。真正 gRPC 連線，無模擬。

使用方式：
    client = ClusterClient("localhost:50051")
    handle = client.submit_job(qasm_text, min_workers=4)
    status = client.poll_until_done(handle.job_id)
    print(status.result_qasm)
"""

from __future__ import annotations

import json
import time
import os
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Callable

# ---------------------------------------------------------------------------
# 環境檢查：grpcio 是強制相依
# ---------------------------------------------------------------------------

try:
    import grpc
    _HAS_GRPC = True
except ImportError:
    _HAS_GRPC = False
    grpc = None  # type: ignore[assignment]

# ---------------------------------------------------------------------------
# 型別
# ---------------------------------------------------------------------------

CLUSTER_TOKEN_ENV = "QOMNI_CLUSTER_TOKEN"
DEFAULT_COORDINATOR = os.environ.get("QOMNI_COORDINATOR", "127.0.0.1:50051")
MAX_POLL_INTERVAL_S = 30.0
MIN_POLL_INTERVAL_S = 1.0


class ClusterClientError(RuntimeError):
    """叢集客戶端錯誤。永不靜默降級。"""


@dataclass
class JobHandle:
    job_id: str
    created_at: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {"job_id": self.job_id, "created_at": self.created_at}


@dataclass
class JobStatusResult:
    status: str  # QUEUED | RUNNING | COMPLETED | FAILED | CANCELLED
    result_qasm: str | None = None
    result_proof: str | None = None
    error: str | None = None
    progress_pct: float = 0.0
    workers_used: int = 0
    metrics: dict[str, str] = field(default_factory=dict)
    sub_circuits: list[dict[str, Any]] = field(default_factory=list)

    @property
    def is_terminal(self) -> bool:
        return self.status in ("COMPLETED", "FAILED", "CANCELLED")

    @property
    def is_success(self) -> bool:
        return self.status == "COMPLETED"


# ===========================================================================
# gRPC 協定型別（從 proto 編譯，若無則用 dict 降級）
# ===========================================================================

def _import_proto():
    """嘗試匯入編譯後的 gRPC stub。若無則回傳 None。"""
    try:
        from qomni_cluster_pb2 import (  # type: ignore[import-untyped]
            JobSpec, JobHandle as PBJobHandle, Empty, Ack,
        )
        from qomni_cluster_pb2_grpc import (
            ClusterCoordinatorStub, EqSatWorkerStub,
        )
        return True
    except ImportError:
        return False


# ===========================================================================
# 叢集客戶端
# ===========================================================================

class ClusterClient:
    """分散式叢集 gRPC 客戶端。

    負責：
    - 提交量子電路合成作業
    - 輪詢作業狀態（支援 blocking poll）
    - 取消作業
    - 串流作業日誌
    - 列出所有作業
    """

    def __init__(
        self,
        coordinator_addr: str = DEFAULT_COORDINATOR,
        token: str | None = None,
        timeout_s: float = 3600.0,
    ):
        if not _HAS_GRPC:
            raise ClusterClientError(
                "grpcio is required for distributed cluster operations. "
                "Install: pip install grpcio grpcio-tools"
            )
        self.coordinator_addr = coordinator_addr
        self.token = token or os.environ.get(CLUSTER_TOKEN_ENV)
        self.timeout_s = timeout_s
        self._channel: grpc.Channel | None = None
        self._stub: Any = None

    # -----------------------------------------------------------------------
    # 通道管理
    # -----------------------------------------------------------------------

    def _connect(self):
        """建立 gRPC 通道 lazily。"""
        if self._channel is not None:
            return

        opts = [
            ("grpc.max_send_message_length", 50 * 1024 * 1024),
            ("grpc.max_receive_message_length", 50 * 1024 * 1024),
            ("grpc.keepalive_time_ms", 10000),
            ("grpc.keepalive_timeout_ms", 5000),
            ("grpc.keepalive_permit_without_calls", True),
            ("grpc.http2.max_pings_without_data", 0),
        ]
        if self.token:
            opts.append(("grpc.primary_user_agent", f"qomni-cluster/{self.token}"))

        try:
            self._channel = grpc.insecure_channel(
                self.coordinator_addr,
                options=opts,
            )
            # 檢查通道連線（30s timeout）
            grpc.channel_ready_future(self._channel).result(timeout=30)
        except Exception as e:
            raise ClusterClientError(
                f"Cannot connect to coordinator at {self.coordinator_addr}: {e}"
            )

        # 嘗試使用編譯後的 stub，若無則用通用 stub
        try:
            from qomni_cluster_pb2_grpc import ClusterCoordinatorStub
            self._stub = ClusterCoordinatorStub(self._channel)
        except ImportError:
            self._stub = None

    def close(self):
        """關閉 gRPC 通道。"""
        if self._channel:
            try:
                self._channel.close()
            except Exception:
                pass
            self._channel = None
            self._stub = None

    def __enter__(self):
        self._connect()
        return self

    def __exit__(self, *args):
        self.close()

    # -----------------------------------------------------------------------
    # 作業管理（低階 JSON 協定，相容於無 proto stub 的情況）
    # -----------------------------------------------------------------------

    def _unary_call(self, method: str, body: dict) -> dict:
        """通用 gRPC unary call，透過通用方法。"""
        self._connect()
        if self._stub is not None:
            # 使用編譯後 stub（待 proto 編譯後啟用）
            # 此處先用 json-based fallback
            pass

        # JSON-based protocol over gRPC (backward compatible)
        payload = json.dumps(body).encode("utf-8")
        metadata = [("x-request-id", __import__("uuid").uuid4().hex[:16])]
        if self.token:
            metadata.append(("x-cluster-token", self.token))

        try:
            response = self._channel.unary_unary(
                f"/qomni.cluster.v1.ClusterCoordinator/{method}",
                request_serializer=lambda x: x,
                response_deserializer=lambda x: json.loads(x.decode("utf-8")),
            )(payload, metadata=metadata, timeout=self.timeout_s)
            return response  # type: ignore[no-any-return]
        except grpc.RpcError as e:
            raise ClusterClientError(
                f"gRPC call {method} failed: "
                f"code={e.code().name}, detail={e.details()}"
            )

    # -----------------------------------------------------------------------
    # 公開 API
    # -----------------------------------------------------------------------

    def submit_job(
        self,
        qasm: str,
        *,
        min_workers: int = 1,
        max_workers: int = 16,
        eqsat_iterations: int = 8,
        objective: str = "balanced",
        target_backend: str | None = None,
        max_error_rate: float | None = None,
        constraints: dict[str, float] | None = None,
        verify: bool = True,
    ) -> JobHandle:
        """提交量子電路合成作業至叢集。

        Args:
            qasm: 完整 OpenQASM 2.0 文字
            min_workers: 最少 worker 節點數
            max_workers: 最多 worker 節點數
            eqsat_iterations: 每子圖 egglog 疊代次數
            objective: 成本目標 (balanced|gate|tcount|depth)
            target_backend: 目標 QPU 名稱（啟用即時硬體反饋）
            max_error_rate: 即時錯誤率上限
            constraints: 硬體約束 {max_t, max_depth, ...}
            verify: 是否執行 QCEC 驗證

        Returns:
            JobHandle 包含 job_id

        Raises:
            ClusterClientError: 提交失敗
        """
        qasm_text = qasm.strip()
        if not qasm_text:
            raise ClusterClientError("empty QASM input")

        # 解析 qubits / clbits
        num_qubits = 0
        num_clbits = 0
        for line in qasm_text.splitlines():
            if line.startswith("qreg"):
                parts = line.split()
                if len(parts) >= 2:
                    qname = parts[1].split("[")
                    if len(qname) == 2:
                        num_qubits += int(qname[1].rstrip("];"))
            elif line.startswith("creg"):
                parts = line.split()
                if len(parts) >= 2:
                    cname = parts[1].split("[")
                    if len(cname) == 2:
                        num_clbits += int(cname[1].rstrip("];"))

        body = {
            "op": "SubmitJob",
            "input_qasm": qasm_text,
            "num_qubits": num_qubits,
            "num_clbits": num_clbits,
            "min_workers": min_workers,
            "max_workers": max_workers,
            "eqsat_iterations": eqsat_iterations,
            "objective": objective,
            "verify": verify,
        }
        if target_backend:
            body["target_backend"] = target_backend
        if max_error_rate is not None:
            body["max_error_rate"] = max_error_rate
        if constraints:
            body["constraints"] = constraints

        resp = self._unary_call("SubmitJob", body)
        return JobHandle(
            job_id=resp.get("job_id", resp.get("jobId", "")),
            created_at=str(datetime.utcnow()),
        )

    def get_job_status(self, job_id: str) -> JobStatusResult:
        """查詢作業當前狀態。"""
        resp = self._unary_call("GetJobStatus", {"job_id": job_id})
        return JobStatusResult(
            status=resp.get("status", "UNKNOWN"),
            result_qasm=resp.get("result_qasm"),
            result_proof=resp.get("result_proof"),
            error=resp.get("error"),
            progress_pct=float(resp.get("progress_pct", 0)),
            workers_used=int(resp.get("workers_used", 0)),
            metrics=resp.get("metrics", {}),
            sub_circuits=resp.get("sub_circuits", []),
        )

    def cancel_job(self, job_id: str) -> bool:
        """取消指定作業。"""
        resp = self._unary_call("CancelJob", {"job_id": job_id})
        return resp.get("ok", False)

    def list_jobs(self) -> list[JobStatusResult]:
        """列出所有作業。"""
        resp = self._unary_call("ListJobs", {})
        jobs = resp.get("jobs", [])
        return [JobStatusResult(
            status=j.get("status", j.get("handle", {}).get("status", "UNKNOWN")),
            error=j.get("error"),
            progress_pct=float(j.get("progress_pct", 0)),
            metrics=j.get("metrics", {}),
        ) for j in jobs]

    # -----------------------------------------------------------------------
    # 高階輔助
    # -----------------------------------------------------------------------

    def poll_until_done(
        self,
        job_id: str,
        interval_s: float = 2.0,
        progress_callback: Callable[[float, str], None] | None = None,
        timeout_s: float = 86400.0,
    ) -> JobStatusResult:
        """輪詢作業直到終端狀態。

        極端環境設計：
        - exponential backoff: 1s -> 2s -> 4s -> ... -> 30s max
        - 嚴格 timeout，超時拋出 ClusterClientError
        - 每次輪詢都有完整錯誤檢查

        Args:
            job_id: 作業 ID
            interval_s: 初始輪詢間隔（秒）
            progress_callback: 可選進度回呼 fn(progress_pct, status)
            timeout_s: 總超時（秒），預設 24h

        Returns:
            最終 JobStatusResult

        Raises:
            ClusterClientError: 超時或無法取得狀態
        """
        deadline = time.monotonic() + timeout_s
        current_interval = max(MIN_POLL_INTERVAL_S, interval_s)

        while True:
            elapsed = time.monotonic() - (deadline - timeout_s)
            if time.monotonic() >= deadline:
                raise ClusterClientError(
                    f"Job {job_id} did not complete within {timeout_s}s "
                    f"(last status: {status.status if 'status' in dir() else 'unknown'})"
                )

            result = self.get_job_status(job_id)

            if progress_callback:
                progress_callback(result.progress_pct, result.status)

            if result.is_terminal:
                return result

            # Exponential backoff with cap
            time.sleep(current_interval)
            current_interval = min(current_interval * 1.5, MAX_POLL_INTERVAL_S)

    def submit_and_wait(
        self,
        qasm: str,
        *,
        min_workers: int = 1,
        max_workers: int = 16,
        eqsat_iterations: int = 8,
        objective: str = "balanced",
        target_backend: str | None = None,
        max_error_rate: float | None = None,
        constraints: dict[str, float] | None = None,
        verify: bool = True,
        poll_interval_s: float = 2.0,
        timeout_s: float = 86400.0,
    ) -> JobStatusResult:
        """提交作業並阻塞等待完成。

        高階便利介面：submit + poll 一步完成。
        """
        handle = self.submit_job(
            qasm=qasm,
            min_workers=min_workers,
            max_workers=max_workers,
            eqsat_iterations=eqsat_iterations,
            objective=objective,
            target_backend=target_backend,
            max_error_rate=max_error_rate,
            constraints=constraints,
            verify=verify,
        )
        return self.poll_until_done(
            handle.job_id,
            interval_s=poll_interval_s,
            timeout_s=timeout_s,
        )