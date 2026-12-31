"""Dominant Resource Fairness (DRF) batch job scheduler inspired by ``twosigma/Cook``.

Implements multi-resource fair scheduling (CPU, RAM, GPU) with priority
ordering, intelligent preemption to prevent head-of-line starvation under
capacity saturation, and deterministic virtual-tick execution.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Any


class JobStatus(str, Enum):
    WAITING = "waiting"
    RUNNING = "running"
    PREEMPTED = "preempted"
    COMPLETED = "completed"


@dataclass(frozen=True, slots=True)
class ResourcePool:
    """Cluster compute capacity across CPU cores, RAM (GB), and GPUs."""

    cpus: float = 32.0
    mem_gb: float = 128.0
    gpus: int = 8

    def __post_init__(self) -> None:
        if self.cpus <= 0 or self.mem_gb <= 0 or self.gpus <= 0:
            raise ValueError("Cluster capacity must be strictly positive across CPU, MEM, and GPU")


@dataclass(slots=True)
class CookJob:
    """A quantitative batch compute job managed by :class:`CookScheduler`."""

    job_id: str
    user: str
    name: str
    cpus: float
    mem_gb: float
    gpus: int = 0
    priority: int = 50
    duration_ticks: int = 4
    submitted_tick: int = 0
    remaining_ticks: int = 4
    status: JobStatus = JobStatus.WAITING
    started_tick: int | None = None
    finished_tick: int | None = None
    preempt_count: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "job_id": self.job_id,
            "user": self.user,
            "name": self.name,
            "cpus": self.cpus,
            "mem_gb": self.mem_gb,
            "gpus": self.gpus,
            "priority": self.priority,
            "duration_ticks": self.duration_ticks,
            "remaining_ticks": self.remaining_ticks,
            "status": self.status.value,
            "submitted_tick": self.submitted_tick,
            "started_tick": self.started_tick,
            "finished_tick": self.finished_tick,
            "preempt_count": self.preempt_count,
        }


@dataclass(frozen=True, slots=True)
class PreemptionEvent:
    """Recorded DRF preemption decision made by :class:`CookScheduler`."""

    tick: int
    preempted_job_id: str
    preempted_user: str
    preempted_user_drf: float
    incoming_job_id: str
    incoming_user: str
    incoming_user_drf: float

    def to_dict(self) -> dict[str, Any]:
        return {
            "tick": self.tick,
            "preempted_job_id": self.preempted_job_id,
            "preempted_user": self.preempted_user,
            "preempted_user_drf": round(self.preempted_user_drf, 4),
            "incoming_job_id": self.incoming_job_id,
            "incoming_user": self.incoming_user,
            "incoming_user_drf": round(self.incoming_user_drf, 4),
        }


class CookScheduler:
    """Multi-resource Dominant Resource Fairness (DRF) scheduler with preemption.

    Follows Two Sigma's Cook scheduler design:
    - Tracks each user's dominant share
      ``max(cpu_used / C, mem_used / M, gpu_used / G)``.
    - Dispatches waiting jobs belonging to the lowest-DRF-share user first
      (tie-broken by descending ``priority`` and FIFO submission order).
    - When an under-share user submits a job that cannot fit in free capacity,
      intelligently preempts lower-priority running jobs belonging to users with
      strictly higher DRF share (guaranteeing fairness without starving urgent
      research jobs while keeping utilization near 90%+).
    """

    def __init__(self, capacity: ResourcePool | None = None) -> None:
        self.capacity = capacity or ResourcePool()
        self.now_tick = 0
        self._seq = 0
        self._jobs: dict[str, CookJob] = {}
        self._order: list[str] = []
        self.preemptions: list[PreemptionEvent] = []

    @property
    def jobs(self) -> list[CookJob]:
        return [self._jobs[jid] for jid in self._order]

    def _running_jobs(self) -> list[CookJob]:
        return [j for j in self.jobs if j.status is JobStatus.RUNNING]

    def _waiting_jobs(self) -> list[CookJob]:
        return [j for j in self.jobs if j.status in (JobStatus.WAITING, JobStatus.PREEMPTED)]

    def used_resources(self) -> tuple[float, float, int]:
        running = self._running_jobs()
        return (
            sum(j.cpus for j in running),
            sum(j.mem_gb for j in running),
            sum(j.gpus for j in running),
        )

    def free_resources(self) -> tuple[float, float, int]:
        u_cpu, u_mem, u_gpu = self.used_resources()
        return (
            max(0.0, self.capacity.cpus - u_cpu),
            max(0.0, self.capacity.mem_gb - u_mem),
            max(0, self.capacity.gpus - u_gpu),
        )

    def user_usage(self, user: str) -> tuple[float, float, int]:
        running = [j for j in self._running_jobs() if j.user == user]
        return (
            sum(j.cpus for j in running),
            sum(j.mem_gb for j in running),
            sum(j.gpus for j in running),
        )

    def dominant_share(self, user: str) -> float:
        """Compute Dominant Resource Fairness share in ``[0.0, 1.0]`` for ``user``."""
        u_cpu, u_mem, u_gpu = self.user_usage(user)
        return max(
            u_cpu / self.capacity.cpus,
            u_mem / self.capacity.mem_gb,
            u_gpu / self.capacity.gpus,
        )

    def projected_dominant_share(self, job: CookJob) -> float:
        u_cpu, u_mem, u_gpu = self.user_usage(job.user)
        return max(
            (u_cpu + job.cpus) / self.capacity.cpus,
            (u_mem + job.mem_gb) / self.capacity.mem_gb,
            (u_gpu + job.gpus) / self.capacity.gpus,
        )

    def _fits(self, job: CookJob) -> bool:
        f_cpu, f_mem, f_gpu = self.free_resources()
        return job.cpus <= f_cpu + 1e-9 and job.mem_gb <= f_mem + 1e-9 and job.gpus <= f_gpu

    def submit(
        self,
        *,
        user: str,
        name: str,
        cpus: float,
        mem_gb: float,
        gpus: int = 0,
        priority: int = 50,
        duration_ticks: int = 4,
        auto_schedule: bool = True,
    ) -> CookJob:
        """Submit a new compute job into the Cook DRF queue."""
        clean_user = user.strip()[:24] or "quant"
        clean_name = name.strip()[:40] or "research-job"
        if cpus <= 0 or mem_gb <= 0 or gpus < 0:
            raise ValueError("Job resources must be positive (cpus>0, mem_gb>0, gpus>=0)")
        if cpus > self.capacity.cpus or mem_gb > self.capacity.mem_gb or gpus > self.capacity.gpus:
            raise ValueError("Job exceeds total cluster capacity")
        self._seq += 1
        jid = f"cook-{self._seq:03d}"
        dur = max(1, int(duration_ticks))
        job = CookJob(
            job_id=jid,
            user=clean_user,
            name=clean_name,
            cpus=float(cpus),
            mem_gb=float(mem_gb),
            gpus=int(gpus),
            priority=max(1, min(100, int(priority))),
            duration_ticks=dur,
            submitted_tick=self.now_tick,
            remaining_ticks=dur,
        )
        self._jobs[jid] = job
        self._order.append(jid)
        if auto_schedule:
            self.rebalance()
        return job

    def rebalance(self) -> list[PreemptionEvent]:
        """Dispatch waiting jobs by lowest DRF share, preempting over-share users if needed."""
        new_preemptions: list[PreemptionEvent] = []

        # Phase 1: Pack waiting jobs greedily by lowest current DRF share -> highest priority
        while True:
            waiting = self._waiting_jobs()
            if not waiting:
                break
            waiting.sort(
                key=lambda j: (self.dominant_share(j.user), -j.priority, j.submitted_tick, j.job_id)
            )
            dispatched = False
            for job in waiting:
                if self._fits(job):
                    job.status = JobStatus.RUNNING
                    if job.started_tick is None:
                        job.started_tick = self.now_tick
                    dispatched = True
                    break
            if not dispatched:
                break

        # Phase 2: Intelligent DRF Preemption for starving under-share users
        waiting = self._waiting_jobs()
        waiting.sort(
            key=lambda j: (self.dominant_share(j.user), -j.priority, j.submitted_tick, j.job_id)
        )
        for incoming in waiting:
            if self._fits(incoming):
                incoming.status = JobStatus.RUNNING
                if incoming.started_tick is None:
                    incoming.started_tick = self.now_tick
                continue

            inc_share = self.dominant_share(incoming.user)
            proj_inc_share = self.projected_dominant_share(incoming)
            # Candidate victims: running jobs from OTHER users with strictly higher DRF share
            # (and either strictly higher share even after incoming starts, or lower priority)
            victims = [
                r
                for r in self._running_jobs()
                if r.user != incoming.user
                and self.dominant_share(r.user) > inc_share + 1e-6
                and (
                    self.dominant_share(r.user) > proj_inc_share + 1e-6
                    or incoming.priority > r.priority
                )
            ]
            # Preempt highest-DRF-share user's lowest-priority job first
            victims.sort(
                key=lambda r: (-self.dominant_share(r.user), r.priority, -r.submitted_tick)
            )

            chosen: list[CookJob] = []
            f_cpu, f_mem, f_gpu = self.free_resources()
            for v in victims:
                chosen.append(v)
                f_cpu += v.cpus
                f_mem += v.mem_gb
                f_gpu += v.gpus
                if (
                    incoming.cpus <= f_cpu + 1e-9
                    and incoming.mem_gb <= f_mem + 1e-9
                    and incoming.gpus <= f_gpu
                ):
                    break
            else:
                # Even preempting all eligible victims cannot free enough resources
                continue

            for v in chosen:
                v_drf = self.dominant_share(v.user)
                v.status = JobStatus.PREEMPTED
                v.preempt_count += 1
                ev = PreemptionEvent(
                    tick=self.now_tick,
                    preempted_job_id=v.job_id,
                    preempted_user=v.user,
                    preempted_user_drf=v_drf,
                    incoming_job_id=incoming.job_id,
                    incoming_user=incoming.user,
                    incoming_user_drf=inc_share,
                )
                self.preemptions.append(ev)
                new_preemptions.append(ev)

            incoming.status = JobStatus.RUNNING
            if incoming.started_tick is None:
                incoming.started_tick = self.now_tick

        return new_preemptions

    def step(self, ticks: int = 1) -> int:
        """Advance virtual cluster clock by ``ticks``, completing finished jobs & rebalancing."""
        completed_now = 0
        for _ in range(max(1, ticks)):
            self.now_tick += 1
            for job in self._running_jobs():
                job.remaining_ticks -= 1
                if job.remaining_ticks <= 0:
                    job.remaining_ticks = 0
                    job.status = JobStatus.COMPLETED
                    job.finished_tick = self.now_tick
                    completed_now += 1
            self.rebalance()
        return completed_now

    def user_fairness_table(self) -> list[dict[str, Any]]:
        users = sorted({j.user for j in self.jobs})
        rows: list[dict[str, Any]] = []
        for u in users:
            u_cpu, u_mem, u_gpu = self.user_usage(u)
            drf = self.dominant_share(u)
            running_n = sum(1 for j in self._running_jobs() if j.user == u)
            waiting_n = sum(1 for j in self._waiting_jobs() if j.user == u)
            rows.append(
                {
                    "user": u,
                    "cpus": u_cpu,
                    "mem_gb": u_mem,
                    "gpus": u_gpu,
                    "drf_pct": round(drf * 100.0, 1),
                    "running": running_n,
                    "waiting": waiting_n,
                }
            )
        rows.sort(key=lambda r: -float(r["drf_pct"]))
        return rows

    def to_dict(self) -> dict[str, Any]:
        u_cpu, u_mem, u_gpu = self.used_resources()
        return {
            "now_tick": self.now_tick,
            "capacity": {
                "cpus": self.capacity.cpus,
                "mem_gb": self.capacity.mem_gb,
                "gpus": self.capacity.gpus,
            },
            "used": {"cpus": u_cpu, "mem_gb": u_mem, "gpus": u_gpu},
            "utilization": {
                "cpu_pct": round((u_cpu / self.capacity.cpus) * 100.0, 1),
                "mem_pct": round((u_mem / self.capacity.mem_gb) * 100.0, 1),
                "gpu_pct": round((u_gpu / self.capacity.gpus) * 100.0, 1),
            },
            "counts": {
                "running": len(self._running_jobs()),
                "waiting": len(self._waiting_jobs()),
                "completed": sum(1 for j in self.jobs if j.status is JobStatus.COMPLETED),
                "preemptions": len(self.preemptions),
            },
            "users": self.user_fairness_table(),
            "jobs": [j.to_dict() for j in self.jobs],
            "preemptions": [p.to_dict() for p in reversed(self.preemptions[-12:])],
        }


__all__ = [
    "CookJob",
    "CookScheduler",
    "JobStatus",
    "PreemptionEvent",
    "ResourcePool",
]
