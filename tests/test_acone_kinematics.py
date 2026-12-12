import numpy as np
import pytest

from rc_connector_sdk.actions import TargetRejected
from rc_sim.model import RobotSpec, rotation_error, xyz_matrix, euler
from simulation_helpers import geometry


def test_known_zero_pose_and_fingers(tmp_path):
    model = RobotSpec(geometry(tmp_path))
    for name, y in [("left", 0.2), ("right", -0.2)]:
        arm = model.arms[name]
        assert arm.fk([0.0] * 6) == pytest.approx([0.645, y, 0, 0, 0, 0])
        q = arm.command({"mode": "qpos", "values": [0.0] * 6 + [-3.4]}, np.zeros(8))
        assert list(q[6:]) == pytest.approx([0.044, 0.044])
        assert arm.observe(q, np.zeros(8), np.zeros(8))["qpos"][6] == pytest.approx(-3.4)
        q[-1] = 0
        assert arm.observe(q, np.zeros(8), np.zeros(8))["finger_skew"] == 1


def test_ik_recovers_new_pose_and_rejects_outliers(tmp_path):
    model = RobotSpec(geometry(tmp_path))
    arm = model.arms["right"]
    q = np.array([0.2, 0.8, 0.4, -0.1, 0.3, 0.35])
    desired = arm.fk(q)
    measured = arm.fk(arm.ik(np.array(desired), q + 0.025))
    assert np.linalg.norm(np.subtract(desired[:3], measured[:3])) < 0.0002
    assert np.linalg.norm(rotation_error(xyz_matrix(desired[3:]) @ xyz_matrix(measured[3:]).T)) < 0.002
    for cmd, code in [([4] + [0] * 6, "joint_limit"), ([0] * 6 + [-5], "gripper_limit")]:
        with pytest.raises(TargetRejected) as exc:
            arm.command({"mode": "qpos", "values": cmd}, q)
        assert exc.value.detail["code"] == code
    with pytest.raises(TargetRejected, match="residual"):
        arm.ik(np.ones(6) * 50, q)


@pytest.mark.parametrize("pitch", [1.2, np.pi / 2, -np.pi / 2])
def test_rotation_conventions(pitch):
    a = xyz_matrix([0.42, pitch, np.pi - 0.0001])
    assert np.allclose(xyz_matrix(euler(a)), a)
    alternate = xyz_matrix([0.42, pitch, -np.pi + 0.0001])
    assert np.linalg.norm(rotation_error(a @ alternate.T)) == pytest.approx(0.0002)
