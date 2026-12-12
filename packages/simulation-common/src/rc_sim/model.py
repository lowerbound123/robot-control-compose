"""Engine-neutral ACOne kinematics. Native vectors always use named 8+8 order."""

import math
import time
from xml.etree import ElementTree as ET

import numpy as np

from rc_connector_sdk.actions import ARMS, TargetRejected, validate_arm_targets

JOINTS = tuple(f"{arm}_joint{i + offset}" for arm, offset in zip(ARMS, (0, 10)) for i in range(1, 9))
CAMERAS = ("head", "left_wrist", "right_wrist")


def vector(value, n=3):
    a = np.asarray(value, dtype=float)
    if a.shape != (n,) or not np.isfinite(a).all():
        raise ValueError(f"expected {n} finite values")
    return a


def rotation(axis, angle):
    x, y, z = axis
    skew = np.array([[0, -z, y], [z, 0, -x], [-y, x, 0]])
    return np.eye(3) + math.sin(angle) * skew + (1 - math.cos(angle)) * (skew @ skew)


def xyz_matrix(angles):
    x, y, z = angles
    return rotation((0, 0, 1), z) @ rotation((0, 1, 0), y) @ rotation((1, 0, 0), x)


def euler(m):
    c = math.hypot(m[0, 0], m[1, 0])
    y = math.atan2(-m[2, 0], c)
    if c < 1e-9:
        return [math.atan2(-m[1, 2], m[1, 1]), y, 0.0]
    return [math.atan2(m[2, 1], m[2, 2]), y, math.atan2(m[1, 0], m[0, 0])]


def rotation_error(m):
    axis = np.array([m[2, 1] - m[1, 2], m[0, 2] - m[2, 0], m[1, 0] - m[0, 1]]) * 0.5
    sine = np.linalg.norm(axis)
    cosine = (np.trace(m) - 1) / 2
    if sine < 1e-8:
        if cosine > 0:
            return axis
        direction = np.linalg.eigh(m + m.T)[1][:, -1]
        return direction * math.copysign(math.pi, axis @ direction)
    return axis * (math.atan2(sine, cosine) / sine)


def read_chain(path):
    root = ET.parse(path).getroot()
    joints = {j.get("name"): j for j in root.findall("joint")}
    if set(joints) != set(JOINTS) or len(root.findall("joint")) != len(JOINTS):
        raise ValueError("expected exactly 16 named ACOne joints")
    rows = []
    for index, name in enumerate(JOINTS):
        j = joints[name]
        k = index % 8
        origin, limits = j.find("origin"), j.find("limit")
        parent = "base_link" if k == 0 else rows[index - 1 if k < 7 else index - 2]["link"]
        if j.get("type") != ("revolute" if k < 6 else "prismatic") or j.find("parent").get("link") != parent:
            raise ValueError(f"wrong joint chain: {name}")
        axis = vector(j.find("axis").get("xyz").split())
        low, high, effort = vector([limits.get(s) for s in ("lower", "upper", "effort")])
        if abs(np.linalg.norm(axis) - 1) > 1e-5 or low >= high or effort <= 0:
            raise ValueError(f"invalid axis or limits: {name}")
        rows.append(
            dict(
                name=name,
                link=j.find("child").get("link"),
                axis=axis.tolist(),
                xyz=vector(origin.get("xyz").split()).tolist(),
                rpy=vector(origin.get("rpy", "0 0 0").split()).tolist(),
                lower=low,
                upper=high,
                effort=effort,
            )
        )
    if len({r["link"] for r in rows}) != 16:
        raise ValueError("duplicate links")
    return rows


class Arm:
    def __init__(self, name, joints, calibration):
        self.name = name
        self.offsets = [(vector(j["xyz"]), xyz_matrix(j["rpy"]), vector(j["axis"])) for j in joints[:6]]
        self.lo, self.hi = [vector([j[k] for j in joints], 8) for k in ("lower", "upper")]
        self.tcp = vector(calibration["tcp"])
        self.tool = xyz_matrix(vector(calibration.get("tool_rpy", [0] * 3)))
        self.base = vector(calibration.get("base_offset", [0] * 3))
        self.origin = xyz_matrix(vector(calibration.get("base_rpy", [0] * 3)))
        self.open, self.closed = vector(calibration["gripper"], 2)
        self.finger_zero = vector(calibration.get("closed_m", self.lo[6:]), 2)
        self.stroke = vector(calibration.get("open_m", self.hi[6:]), 2) - self.finger_zero
        if self.open == self.closed or np.any(self.stroke == 0):
            raise ValueError("zero gripper range")
        for x in (self.finger_zero, self.finger_zero + self.stroke):
            if np.any(x < self.lo[6:]) or np.any(x > self.hi[6:]):
                raise ValueError("finger calibration outside limits")

    def _chain(self, q):
        p, R = self.base, self.origin
        axes, centers = [], []
        for angle, (offset, frame, axis) in zip(q, self.offsets):
            p = p + R @ offset
            R = R @ frame
            centers.append(p)
            axes.append(R @ axis)
            R = R @ rotation(axis, angle)
        return p + R @ self.tcp, R @ self.tool, np.array(centers), np.array(axes)

    def fk(self, q):
        p, R, _, _ = self._chain(q)
        return [*p, *euler(R)]

    def ik(self, pose, seed):
        goal = xyz_matrix(pose[3:6])
        lo, hi = self.lo[:6], self.hi[:6]
        q = np.clip(seed[:6], lo, hi)
        deadline = time.monotonic() + 0.25
        for _ in range(80):
            if time.monotonic() >= deadline:
                raise TimeoutError("IK computation timed out")
            p, R, centers, axes = self._chain(q)
            offset, angle = pose[:3] - p, rotation_error(goal @ R.T)
            if np.linalg.norm(offset) < 0.0002 and np.linalg.norm(angle) < 0.002:
                return q
            J = np.vstack((np.cross(axes, p - centers).T, axes.T * 0.25))
            error = np.r_[offset, angle * 0.25]
            step = np.linalg.solve(J.T @ J + np.eye(6) * 1e-5, J.T @ error)
            step /= max(1.0, np.max(np.abs(step)) / 0.18)
            q = np.clip(q + step, lo, hi)
        raise TargetRejected(
            "unreachable",
            self.name,
            f"{self.name} IK residual {np.linalg.norm(offset):.5g} m, {np.linalg.norm(angle):.5g} rad",
        )

    def command(self, target, seed):
        values = vector(target["values"], 7)
        q = values[:6] if target["mode"] == "qpos" else self.ik(values, seed)
        if (q < self.lo[:6] - 1e-6).any() or (q > self.hi[:6] + 1e-6).any():
            raise TargetRejected("joint_limit", self.name, f"{self.name} joint limit exceeded")
        fraction = (values[6] - self.closed) / (self.open - self.closed)
        if not -1e-6 <= fraction <= 1.000001:
            raise TargetRejected("gripper_limit", self.name, f"{self.name} gripper out of range")
        return np.r_[
            np.clip(q, self.lo[:6], self.hi[:6]), self.finger_zero + self.stroke * np.clip(fraction, 0, 1)
        ]

    def observe(self, q, v, effort):
        # Generalized effort is conjugate to the RC gripper coordinate, not motor current.
        scale = self.open - self.closed
        opening = (q[6:] - self.finger_zero) / self.stroke
        g = self.closed + opening.mean() * scale
        return dict(
            qpos=[*q[:6], g],
            qvel=[*v[:6], (v[6:] / self.stroke).mean() * scale],
            effort=[*effort[:6], effort[6:] @ self.stroke / scale],
            eef=[*self.fk(q), g],
            finger_skew=float(np.ptp(opening)),
        )


class RobotSpec:
    def __init__(self, spec):
        if tuple(j["name"] for j in spec["joints"]) != JOINTS:
            raise ValueError("invalid joint order")
        self.arms = {
            name: Arm(name, spec["joints"][i * 8 : i * 8 + 8], spec[name]) for i, name in enumerate(ARMS)
        }

    def prepare(self, targets, measured):
        validated = validate_arm_targets(targets)
        # No engine callback until both arms have been solved successfully.
        return {
            arm: self.arms[arm].command(validated[arm], measured[i * 8 : i * 8 + 8])
            for i, arm in enumerate(ARMS)
            if arm in validated
        }

    def feedback(self, positions, velocities, efforts):
        vectors = [vector(x, 16).reshape(2, 8) for x in (positions, velocities, efforts)]
        rows = [arm.observe(*row) for arm, row in zip(self.arms.values(), zip(*vectors))]
        state = {
            key: np.array([r[key] for r in rows]).ravel().tolist()
            for key in ("qpos", "qvel", "effort", "eef")
        }
        state["finger_skew"] = {name: row["finger_skew"] for name, row in zip(ARMS, rows)}
        return state
